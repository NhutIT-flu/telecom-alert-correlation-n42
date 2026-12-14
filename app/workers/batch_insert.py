"""Worker ghi cảnh báo theo lô từ hàng đợi vào TimescaleDB Storage v2 (N42-31).

Cung cấp:
- Gom lô theo kích thước (batch_size) hoặc thời gian chờ (flush_interval_seconds).
- Chỉ tăng bộ đếm persisted sau khi transaction DB commit thành công.
- Thử lại có giới hạn và đối soát ID chống trùng khi mất kết nối / commit không rõ.
- Dừng an toàn (graceful shutdown), cố gắng xả dữ liệu còn lại và công bố giới hạn RAM nếu còn tồn.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple, cast
from uuid import UUID

import psycopg2

from app.models.raw_event import RawEvent
from app.receiver.consumer import normalize_raw_event
from app.store.batch_writer import (
    FINALIZED_RAW_STATUSES,
    BatchPersistResult,
    PendingRawRecord,
    StorageV2BatchItem,
    TimescaleBatchEventStore,
    close_db_connection_quietly,
    map_alert_event_to_storage_v2,
    open_db_connection,
)

logger = logging.getLogger(__name__)

ConnectionFactory = Callable[[str], Any]
DeadLetterSink = Callable[["DeadLetterRecord"], Any]
DEFAULT_DEAD_LETTER_FALLBACK_PATH = "logs/n42_batch_dead_letters.jsonl"


@dataclass(frozen=True)
class BatchWriterConfig:
    """Cấu hình cho tiến trình ghi cảnh báo theo lô (N42-31)."""

    dsn: str
    batch_size: int = 100
    flush_interval_seconds: float = 1.0
    max_retries: int = 3
    retry_backoff_seconds: float = 0.5
    correlation_scope: str = "live"
    shutdown_timeout_seconds: float = 10.0
    max_tracked_locators: int = 10_000
    max_buffer_size: Optional[int] = None
    dead_letter_fallback_path: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.dsn or not self.dsn.strip():
            raise ValueError("dsn không được để trống")
        if self.batch_size < 1:
            raise ValueError(f"batch_size phải >= 1, nhận được: {self.batch_size}")
        if self.flush_interval_seconds <= 0:
            raise ValueError(f"flush_interval_seconds phải > 0, nhận được: {self.flush_interval_seconds}")
        if self.max_retries < 0:
            raise ValueError(f"max_retries phải >= 0, nhận được: {self.max_retries}")
        if self.retry_backoff_seconds < 0:
            raise ValueError(f"retry_backoff_seconds phải >= 0, nhận được: {self.retry_backoff_seconds}")
        if self.shutdown_timeout_seconds < 0:
            raise ValueError(f"shutdown_timeout_seconds phải >= 0, nhận được: {self.shutdown_timeout_seconds}")
        if self.max_tracked_locators < 0:
            raise ValueError(f"max_tracked_locators phải >= 0, nhận được: {self.max_tracked_locators}")
        if self.max_buffer_size is not None and self.max_buffer_size < self.batch_size:
            raise ValueError(f"max_buffer_size ({self.max_buffer_size}) phải >= batch_size ({self.batch_size})")
        if self.dead_letter_fallback_path is not None and not self.dead_letter_fallback_path.strip():
            raise ValueError("dead_letter_fallback_path không được để trống")

    @property
    def effective_max_buffer_size(self) -> int:
        if self.max_buffer_size is not None:
            return self.max_buffer_size
        return max(self.batch_size * 10, 1000)


@dataclass
class BatchWriterMetrics:
    """Bộ đếm trạng thái và đối soát của BatchInsertWorker."""

    received_total: int = 0
    normalized_total: int = 0
    fallback_total: int = 0
    persisted_total: int = 0
    failed_events_total: int = 0
    batches_committed_total: int = 0
    batches_failed_total: int = 0
    retried_batches_total: int = 0
    reconciled_duplicates_total: int = 0
    recovered_pending_total: int = 0
    dead_letter_events_total: int = 0
    unpersisted_dead_letter_total: int = 0
    acknowledged_unpersisted_dead_letter_total: int = 0
    ram_quarantine_full: bool = False
    commit_unknown_on_shutdown_total: int = 0
    in_memory_pending: int = 0
    unpersisted_on_shutdown_total: int = 0
    unpersisted_queue_on_shutdown_total: int = 0
    unpersisted_on_shutdown_ids: Tuple[Tuple[Optional[str], str], ...] = field(default_factory=tuple)
    commit_unknown_on_shutdown_ids: Tuple[Tuple[Optional[str], str], ...] = field(default_factory=tuple)

    def snapshot(self) -> Dict[str, Any]:
        """Trả về bản sao bộ đếm hiện tại phục vụ giám sát và kiểm chứng."""
        return {
            "received_total": self.received_total,
            "normalized_total": self.normalized_total,
            "fallback_total": self.fallback_total,
            "persisted_total": self.persisted_total,
            "failed_events_total": self.failed_events_total,
            "batches_committed_total": self.batches_committed_total,
            "batches_failed_total": self.batches_failed_total,
            "retried_batches_total": self.retried_batches_total,
            "reconciled_duplicates_total": self.reconciled_duplicates_total,
            "recovered_pending_total": self.recovered_pending_total,
            "dead_letter_events_total": self.dead_letter_events_total,
            "unpersisted_dead_letter_total": self.unpersisted_dead_letter_total,
            "acknowledged_unpersisted_dead_letter_total": self.acknowledged_unpersisted_dead_letter_total,
            "ram_quarantine_full": self.ram_quarantine_full,
            "commit_unknown_on_shutdown_total": self.commit_unknown_on_shutdown_total,
            "in_memory_pending": self.in_memory_pending,
            "unpersisted_on_shutdown_total": self.unpersisted_on_shutdown_total,
            "unpersisted_queue_on_shutdown_total": self.unpersisted_queue_on_shutdown_total,
            "unpersisted_on_shutdown_ids": list(self.unpersisted_on_shutdown_ids),
            "commit_unknown_on_shutdown_ids": list(self.commit_unknown_on_shutdown_ids),
        }


@dataclass(frozen=True)
class ShutdownReport:
    """Báo cáo trạng thái RAM khi BatchInsertWorker dừng."""

    flushed_batches: int
    unpersisted_count: int
    unpersisted_ids: Tuple[Tuple[Optional[str], str], ...]
    metrics: Dict[str, Any]
    unpersisted_in_buffer_count: int = 0
    unpersisted_in_queue_count: int = 0
    unpersisted_dead_letter_count: int = 0
    unpersisted_dead_letter_ids: Tuple[Tuple[Optional[str], str], ...] = ()
    commit_unknown_count: int = 0
    commit_unknown_ids: Tuple[Tuple[Optional[str], str], ...] = ()


@dataclass(frozen=True)
class DeadLetterRecord:
    """Bản ghi cách ly có thể truy vết khi bản tin gặp lỗi dữ liệu cố định."""

    raw_id: UUID
    raw_payload: str
    reason: str
    received_at: datetime
    ingest_source: str
    source_metadata: Dict[str, Any]
    quarantined_at: datetime
    storage: str


def _is_permanent_data_error(exc: Exception) -> bool:
    """Lỗi dữ liệu hoặc ràng buộc cố định của bản ghi (cần cô lập và đánh dấu failed trong DB)."""
    permanent_types: Tuple[type[BaseException], ...] = (
        ValueError,
        TypeError,
        psycopg2.DataError,
        psycopg2.IntegrityError,
    )
    return isinstance(exc, permanent_types)


def _is_operational_db_error(exc: Exception) -> bool:
    """Lỗi vận hành (quyền, migration, cú pháp SQL): giữ dữ liệu pending để chờ xử lý."""
    return isinstance(exc, psycopg2.ProgrammingError)


class BatchInsertWorker:
    """Tiến trình nền rút RawEvent từ queue, chuẩn hóa và ghi theo lô vào TimescaleDB."""

    def __init__(
        self,
        queue: asyncio.Queue[RawEvent],
        config: BatchWriterConfig,
        *,
        store: Optional[TimescaleBatchEventStore] = None,
        connection_factory: Optional[ConnectionFactory] = None,
        source_timezone: Optional[tzinfo] = None,
        dead_letter_sink: Optional[DeadLetterSink] = None,
    ) -> None:
        self.queue = queue
        self.config = config
        self.store = store or TimescaleBatchEventStore()
        self._connection_factory: ConnectionFactory = connection_factory or open_db_connection
        self.source_timezone = source_timezone
        self._dead_letter_sink = dead_letter_sink
        self._sink_lock = threading.Lock()
        self.metrics = BatchWriterMetrics()

        self._persisted_locators: Deque[Tuple[UUID, datetime, UUID]] = deque(
            maxlen=config.max_tracked_locators if config.max_tracked_locators > 0 else 0
        )
        self._dead_letter_ids: Deque[Tuple[Optional[str], str]] = deque(
            maxlen=config.max_tracked_locators if config.max_tracked_locators > 0 else 0
        )
        self._dead_letter_records: Deque[DeadLetterRecord] = deque(
            maxlen=config.max_tracked_locators if config.max_tracked_locators > 0 else 0
        )
        self._unpersisted_dead_letters: Dict[UUID, DeadLetterRecord] = {}
        self._unpersisted_dead_batch_items: Dict[UUID, StorageV2BatchItem] = {}
        self._isolation_evidence: Dict[UUID, Tuple[str, str]] = {}
        self._quarantine_overflow_pending: bool = False
        self._recovery_event = asyncio.Event()
        self._counted_failed_raw_ids: set[UUID] = set()
        self._has_pending_raw_backlog: bool = True
        self._buffer: List[StorageV2BatchItem] = []
        self._conn: Optional[Any] = None
        self._inflight_future: Optional[asyncio.Future[Any]] = None
        self._inflight_batch: Optional[List[StorageV2BatchItem]] = None
        self._inflight_kind: Optional[str] = None
        self._inflight_source: Optional[str] = None
        self._pending_commit_futures: Dict[UUID, asyncio.Future[Any]] = {}
        self._db_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False
        self.last_error: Optional[str] = None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def is_quarantine_full(self) -> bool:
        """Cho biết bộ đệm cách ly RAM đang đầy và worker tạm dừng rút thêm dữ liệu."""
        return self.metrics.ram_quarantine_full

    @property
    def persisted_locators(self) -> Tuple[Tuple[UUID, datetime, UUID], ...]:
        """Trả về danh sách locator (event_id, received_at, creator_raw_id) đã commit gần nhất."""
        return tuple(self._persisted_locators)

    @property
    def dead_letter_records(self) -> Tuple[DeadLetterRecord, ...]:
        """Trả về danh sách bản ghi cách ly có thể truy vết (raw_id, raw_payload, lý do)."""
        return tuple(self._dead_letter_records)

    @property
    def unpersisted_dead_letters(self) -> Tuple[DeadLetterRecord, ...]:
        """Trả về các bản ghi lỗi cố định đang giữ tạm trong RAM (chưa lưu bền vững lên DB)."""
        return tuple(self._unpersisted_dead_letters.values())

    def get_dead_letter_record(self, raw_id: UUID) -> Optional[DeadLetterRecord]:
        """Truy xuất bản ghi cách ly theo raw_id (ưu tiên bản giữ tạm trong RAM rồi đến deque)."""
        if raw_id in self._unpersisted_dead_letters:
            return self._unpersisted_dead_letters[raw_id]
        for rec in self._dead_letter_records:
            if rec.raw_id == raw_id:
                return rec
        return None

    async def start(self) -> None:
        """Khởi động vòng lặp rút queue và ghi lô."""
        if self._running:
            return
        self._stop_event.clear()
        self._running = True
        self._task = asyncio.create_task(self._run_loop(), name="n42-batch-insert-worker")
        logger.info(
            "BatchInsertWorker đã khởi động (batch_size=%d, flush_interval=%.2fs, max_retries=%d, scope=%s)",
            self.config.batch_size,
            self.config.flush_interval_seconds,
            self.config.max_retries,
            self.config.correlation_scope,
        )

    async def stop(self) -> ShutdownReport:
        """Dừng worker an toàn theo một deadline thống nhất, giữ quyền sở hữu kết nối nếu lượt ghi đang chạy."""
        if not self._running and self._task is None and not self._buffer and self._inflight_future is None:
            return ShutdownReport(
                flushed_batches=0,
                unpersisted_count=0,
                unpersisted_ids=(),
                metrics=self.metrics.snapshot(),
            )

        deadline = time.monotonic() + self.config.shutdown_timeout_seconds
        self._stop_event.set()

        if self._task is not None:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                await asyncio.wait_for(self._task, timeout=remaining)
            except asyncio.TimeoutError:
                logger.warning(
                    "Hết thời gian chờ BatchInsertWorker dừng (%.2fs), hủy task nền",
                    self.config.shutdown_timeout_seconds,
                )
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
            finally:
                self._task = None

        self._running = False

        commit_unknown_ids: Tuple[Tuple[Optional[str], str], ...] = ()
        inflight_raw_ids: set[UUID] = set()
        flushed_batches = 0

        # Nếu còn thao tác DB đang chạy trên thread, chờ nốt phần deadline còn lại mà không mở lượt ghi thứ 2
        if self._inflight_future is not None:
            remaining = max(0.0, deadline - time.monotonic())
            if not self._inflight_future.done() and remaining > 0:
                try:
                    await asyncio.wait_for(asyncio.shield(self._inflight_future), timeout=remaining)
                except (asyncio.TimeoutError, Exception):
                    pass

            if self._inflight_future is not None and self._inflight_future.done():
                # Thread đã kết thúc kịp deadline: thu nhận kết quả nếu chưa được áp dụng
                if not self._inflight_future.cancelled() and self._inflight_future.exception() is None:
                    result = self._inflight_future.result()
                    if self._inflight_kind == "recover_dead_letters" and isinstance(result, tuple) and len(result) == 2:
                        recovered_to_db, reconciled_results = result
                        self._apply_dead_letter_recovery_result(recovered_to_db, reconciled_results)
                    elif (
                        self._inflight_kind == "isolate_permanent_errors"
                        and isinstance(result, tuple)
                        and len(result) == 4
                    ):
                        persisted_list, confirmed_failed, memory_quarantined, _unresolved = result
                        resolved_ids = self._apply_isolation_result(
                            persisted_list, confirmed_failed, memory_quarantined
                        )
                        if resolved_ids:
                            for rid in resolved_ids:
                                self._counted_failed_raw_ids.discard(rid)
                            self._buffer = [it for it in self._buffer if it.raw_id not in resolved_ids]
                    elif isinstance(result, BatchPersistResult) and self._inflight_batch is not None:
                        inflight_ids = {it.raw_id for it in self._inflight_batch}
                        if self._inflight_source == "recover_pending":
                            before_persisted = self.metrics.persisted_total
                            self._apply_committed_result(result)
                            persisted_delta = self.metrics.persisted_total - before_persisted
                            if persisted_delta > 0:
                                self.metrics.recovered_pending_total += persisted_delta
                            flushed_batches += 1
                        elif any(it.raw_id in inflight_ids for it in self._buffer):
                            self._apply_committed_result(result)
                            self._buffer = [it for it in self._buffer if it.raw_id not in inflight_ids]
                            flushed_batches += 1
                self._inflight_future = None
                self._inflight_batch = None
                self._inflight_kind = None
                self._inflight_source = None
            elif self._inflight_future is not None:
                # Hết deadline nhưng thread vẫn đang chạy COMMIT: giữ quyền sở hữu kết nối cho thread đó
                inflight_raw_ids, commit_unknown_ids = self._register_late_inflight_commit()

        # Chỉ flush phần còn lại nếu không có giao dịch đang treo và vẫn còn thời gian trong deadline
        if not commit_unknown_ids and time.monotonic() < deadline:
            flushed_batches += await self._drain_and_flush_on_shutdown(deadline=deadline)
            # Kiểm tra nếu chính lượt flush cuối bị treo quá deadline
            if self._inflight_future is not None and not self._inflight_future.done():
                inflight_raw_ids, commit_unknown_ids = self._register_late_inflight_commit()

        if not commit_unknown_ids:
            close_db_connection_quietly(self._conn)
            self._conn = None

        remaining_buffer = [it for it in self._buffer if it.raw_id not in inflight_raw_ids]
        unpersisted_ids = tuple(
            (str(item.event_id) if item.event_id is not None else None, str(item.raw_id)) for item in remaining_buffer
        )
        unpersisted_in_buffer_count = len(unpersisted_ids)
        unpersisted_in_queue_count = self.queue.qsize()
        unpersisted_dead_letter_ids = tuple(
            (None, str(rid)) for rid in self._unpersisted_dead_letters if rid not in inflight_raw_ids
        )
        unpersisted_dead_letter_count = len(unpersisted_dead_letter_ids)
        unpersisted_count = unpersisted_in_buffer_count + unpersisted_in_queue_count + unpersisted_dead_letter_count
        commit_unknown_count = len(commit_unknown_ids)

        self.metrics.in_memory_pending = unpersisted_in_buffer_count
        self.metrics.unpersisted_on_shutdown_total = unpersisted_count
        self.metrics.unpersisted_queue_on_shutdown_total = unpersisted_in_queue_count
        self.metrics.unpersisted_dead_letter_total = unpersisted_dead_letter_count
        self.metrics.unpersisted_on_shutdown_ids = unpersisted_ids
        self.metrics.commit_unknown_on_shutdown_total = commit_unknown_count
        self.metrics.commit_unknown_on_shutdown_ids = commit_unknown_ids

        if unpersisted_count > 0 or commit_unknown_count > 0:
            logger.warning(
                "BatchInsertWorker dừng khi còn dữ liệu chưa xác nhận "
                "(buffer=%d, queue=%d, ram_dead_letter=%d, commit_unknown=%d)",
                unpersisted_in_buffer_count,
                unpersisted_in_queue_count,
                unpersisted_dead_letter_count,
                commit_unknown_count,
            )
        else:
            logger.info(
                "BatchInsertWorker đã dừng sạch (persisted_total=%d, fallback_total=%d, failed_events_total=%d)",
                self.metrics.persisted_total,
                self.metrics.fallback_total,
                self.metrics.failed_events_total,
            )

        return ShutdownReport(
            flushed_batches=flushed_batches,
            unpersisted_count=unpersisted_count,
            unpersisted_ids=unpersisted_ids,
            metrics=self.metrics.snapshot(),
            unpersisted_in_buffer_count=unpersisted_in_buffer_count,
            unpersisted_in_queue_count=unpersisted_in_queue_count,
            unpersisted_dead_letter_count=unpersisted_dead_letter_count,
            unpersisted_dead_letter_ids=unpersisted_dead_letter_ids,
            commit_unknown_count=commit_unknown_count,
            commit_unknown_ids=commit_unknown_ids,
        )

    def _prepare_item(self, raw: RawEvent, *, raw_id: Optional[UUID] = None) -> StorageV2BatchItem:
        """Chuẩn hóa RawEvent (dùng source_ip động từ BE1) và ánh xạ sang Storage v2."""
        self.metrics.received_total += 1
        event = normalize_raw_event(raw, source_timezone=self.source_timezone)
        ingest_source = "udp" if raw.channel == "tcp" else raw.channel
        item = map_alert_event_to_storage_v2(
            event,
            ingest_source=ingest_source,
            correlation_scope=self.config.correlation_scope,
            raw_id=raw_id,
        )
        if item.event_row is not None:
            self.metrics.normalized_total += 1
        return item

    def _fetch_pending_raw_sync(self, limit: int) -> List[PendingRawRecord]:
        if self._conn is None or getattr(self._conn, "closed", 0):
            self._conn = self._connection_factory(self.config.dsn)
        return self.store.fetch_pending_raw_syslogs(
            self._conn,
            correlation_scope=self.config.correlation_scope,
            limit=limit,
        )

    async def recover_pending_raw(self, *, max_batches: Optional[int] = None) -> int:
        """Phục hồi các bản ghi raw_syslogs còn pending (chưa ghi events) sau khi worker restart."""
        recovered = 0
        batches_done = 0
        while max_batches is None or batches_done < max_batches:
            if self._stop_event.is_set():
                break
            try:
                async with self._db_lock:
                    pending_rows = await asyncio.to_thread(self._fetch_pending_raw_sync, self.config.batch_size)
            except Exception as exc:
                self.last_error = str(exc)
                close_db_connection_quietly(self._conn)
                self._conn = None
                self._has_pending_raw_backlog = True
                logger.warning("Không thể đọc raw_syslogs pending khi phục hồi: %s", exc)
                break

            if not pending_rows:
                self._has_pending_raw_backlog = False
                break

            batch_items: List[StorageV2BatchItem] = []
            for rec in pending_rows:
                channel = cast(Any, rec.ingest_source if rec.ingest_source in ("udp", "api", "file") else "udp")
                raw = RawEvent(
                    payload=rec.raw_payload.encode("utf-8"),
                    source_ip=rec.source_ip,
                    received_at=rec.received_at,
                    channel=channel,
                )
                batch_items.append(self._prepare_item(raw, raw_id=rec.raw_id))

            before_persisted = self.metrics.persisted_total
            committed, resolved_ids = await self._persist_with_retry(batch_items, inflight_source="recover_pending")
            persisted_delta = self.metrics.persisted_total - before_persisted
            if persisted_delta > 0:
                recovered += persisted_delta
                self.metrics.recovered_pending_total += persisted_delta
            if not committed and len(resolved_ids) < len(batch_items):
                self._has_pending_raw_backlog = True
                break
            batches_done += 1
            if len(pending_rows) < self.config.batch_size:
                self._has_pending_raw_backlog = False
                break
        return recovered

    async def _wait_for_recovery_or_stop(self, timeout: float) -> None:
        """Chờ hết nhịp hoặc có tín hiệu giải phóng vùng cách ly RAM / dừng worker."""
        if self._stop_event.is_set():
            return
        if self._recovery_event.is_set():
            self._recovery_event.clear()
            return
        stop_task = asyncio.create_task(self._stop_event.wait())
        recovery_task = asyncio.create_task(self._recovery_event.wait())
        try:
            done, pending = await asyncio.wait(
                {stop_task, recovery_task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if recovery_task in done and not recovery_task.cancelled():
                self._recovery_event.clear()
        except Exception:
            for task in (stop_task, recovery_task):
                if not task.done():
                    task.cancel()
            raise

    def _has_durable_dead_letter_sink(self) -> bool:
        """Cho biết worker có nơi lưu cách ly bền vững ngoài DB (callback hoặc file JSONL) hay không."""
        return self._dead_letter_sink is not None or bool(self.config.dead_letter_fallback_path)

    def _write_dead_letter_jsonl_sync(self, record: DeadLetterRecord) -> None:
        """Ghi bền vững một bản ghi dead-letter ra file JSONL và ép đồng bộ xuống đĩa."""
        path_str = self.config.dead_letter_fallback_path
        if not path_str:
            raise RuntimeError("dead_letter_fallback_path chưa được cấu hình")
        target = Path(path_str)
        payload = {
            "raw_id": str(record.raw_id),
            "raw_payload": record.raw_payload,
            "reason": record.reason,
            "received_at": record.received_at.isoformat(),
            "ingest_source": record.ingest_source,
            "source_metadata": record.source_metadata,
            "quarantined_at": record.quarantined_at.isoformat(),
            "storage": "file_jsonl",
        }
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._sink_lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())

    def _persist_dead_letter_to_sink_sync(self, record: DeadLetterRecord) -> Tuple[bool, str]:
        """Lưu bản ghi cách ly ra sink bền vững ngoài DB; trả về (thành công, tên kho lưu)."""
        if self._dead_letter_sink is not None:
            ok = self._dead_letter_sink(record)
            return (ok is not False), "durable_sink"
        self._write_dead_letter_jsonl_sync(record)
        return True, "file_jsonl"

    def acknowledge_unpersisted_dead_letters(
        self,
        raw_ids: Optional[Sequence[UUID]] = None,
        *,
        storage: str = "manual_acknowledged",
    ) -> Tuple[DeadLetterRecord, ...]:
        """Xác nhận đã lưu bền vững và giải phóng các bản ghi giữ tạm trong RAM khỏi vùng cách ly."""
        if raw_ids is None:
            target_ids = list(self._unpersisted_dead_letters.keys())
        else:
            target_ids = [rid for rid in raw_ids if rid in self._unpersisted_dead_letters]

        acked: List[DeadLetterRecord] = []
        for rid in target_ids:
            rec = self._unpersisted_dead_letters.pop(rid, None)
            self._unpersisted_dead_batch_items.pop(rid, None)
            if rec is not None:
                archived = DeadLetterRecord(
                    raw_id=rec.raw_id,
                    raw_payload=rec.raw_payload,
                    reason=rec.reason,
                    received_at=rec.received_at,
                    ingest_source=rec.ingest_source,
                    source_metadata=dict(rec.source_metadata),
                    quarantined_at=rec.quarantined_at,
                    storage=storage,
                )
                acked.append(archived)
                if self.config.max_tracked_locators > 0:
                    self._dead_letter_ids.append((None, str(rec.raw_id)))
                    self._dead_letter_records.append(archived)

        if acked:
            self.metrics.acknowledged_unpersisted_dead_letter_total += len(acked)
            self.metrics.unpersisted_dead_letter_total = len(self._unpersisted_dead_letters)
            if len(self._unpersisted_dead_letters) < self.config.effective_max_buffer_size:
                self.metrics.ram_quarantine_full = False
                self._recovery_event.set()
        return tuple(acked)

    def drain_unpersisted_dead_letters(
        self,
        persist_fn: Callable[[DeadLetterRecord], Any],
        raw_ids: Optional[Sequence[UUID]] = None,
        *,
        storage: str = "manual_acknowledged",
    ) -> Tuple[DeadLetterRecord, ...]:
        """Thu hồi 2 pha: gọi persist_fn lưu bằng chứng trước, chỉ xóa khỏi RAM và xác nhận khi lưu thành công."""
        if raw_ids is None:
            target_ids = list(self._unpersisted_dead_letters.keys())
        else:
            target_ids = [rid for rid in raw_ids if rid in self._unpersisted_dead_letters]

        saved_ids: List[UUID] = []
        try:
            for rid in target_ids:
                rec = self.get_dead_letter_record(rid)
                if rec is None or rid not in self._unpersisted_dead_letters:
                    continue
                result = persist_fn(rec)
                if result is False:
                    break
                saved_ids.append(rid)
        finally:
            acked = self.acknowledge_unpersisted_dead_letters(saved_ids, storage=storage) if saved_ids else ()
        return acked

    def _recover_unpersisted_dead_letters_sync(
        self,
        pending_items: List[Tuple[StorageV2BatchItem, str]],
    ) -> Tuple[List[StorageV2BatchItem], List[BatchPersistResult]]:
        """Thử ghi lại các bản ghi đang giữ tạm trong RAM lên DB raw_syslogs."""
        conn = self._ensure_conn()
        recovered_to_db: List[StorageV2BatchItem] = []
        reconciled_results: List[BatchPersistResult] = []
        for item, reason in pending_items:
            try:
                q_status = self.store.quarantine_raw_syslog(conn, item, reason)
                if q_status == "failed":
                    self._isolation_evidence[item.raw_id] = (reason, "db_raw_syslogs")
                    recovered_to_db.append(item)
                else:
                    recheck = self.store.get_raw_syslogs_states(conn, [item.raw_id]).get(item.raw_id)
                    if recheck is not None:
                        self._reconcile_existing_raw_state(item, recheck, reason, reconciled_results, recovered_to_db)
            except Exception as exc:
                if _is_permanent_data_error(exc):
                    continue
                if self._conn is conn:
                    self._conn = None
                close_db_connection_quietly(conn)
                break
        return recovered_to_db, reconciled_results

    def _apply_dead_letter_recovery_result(
        self,
        recovered_to_db: List[StorageV2BatchItem],
        reconciled_results: List[BatchPersistResult],
    ) -> int:
        """Áp dụng kết quả phục hồi dead-letter từ DB vào bộ đệm RAM và bộ đếm một cách idempotent."""
        recovered_count = 0
        newly_confirmed_dead_letters: List[StorageV2BatchItem] = []
        for item in recovered_to_db:
            popped = self._unpersisted_dead_letters.pop(item.raw_id, None)
            self._unpersisted_dead_batch_items.pop(item.raw_id, None)
            if popped is not None:
                newly_confirmed_dead_letters.append(item)
                recovered_count += 1
        for res in reconciled_results:
            self._apply_committed_result(res)
            for _eid, _rec, raw_id in res.persisted_locators:
                if self._unpersisted_dead_letters.pop(raw_id, None) is not None:
                    recovered_count += 1
                self._unpersisted_dead_batch_items.pop(raw_id, None)
            for raw_id in res.failed_raw_ids:
                if self._unpersisted_dead_letters.pop(raw_id, None) is not None:
                    recovered_count += 1
                self._unpersisted_dead_batch_items.pop(raw_id, None)

        if newly_confirmed_dead_letters:
            self._record_dead_letter(newly_confirmed_dead_letters)
            self.metrics.batches_failed_total += 1
            self.metrics.failed_events_total += len(newly_confirmed_dead_letters)

        self.metrics.unpersisted_dead_letter_total = len(self._unpersisted_dead_letters)
        if len(self._unpersisted_dead_letters) < self.config.effective_max_buffer_size:
            if self.metrics.ram_quarantine_full:
                self.metrics.ram_quarantine_full = False
                self._recovery_event.set()
        return recovered_count

    async def _offload_unpersisted_dead_letters_to_sink(self) -> int:
        """Chuyển các bản ghi cách ly RAM sang nơi lưu bền vững ngoài DB; chỉ xóa khỏi RAM sau khi ghi thành công."""
        if not self._unpersisted_dead_letters or not self._has_durable_dead_letter_sink():
            return 0
        offloaded = 0
        records = list(self._unpersisted_dead_letters.values())
        for rec in records:
            if self._stop_event.is_set():
                break
            try:
                ok, storage_label = await asyncio.to_thread(self._persist_dead_letter_to_sink_sync, rec)
            except Exception as exc:
                self.last_error = str(exc)
                logger.error("Ghi bản ghi cách ly raw_id=%s sang nơi lưu bền vững thất bại: %s", rec.raw_id, exc)
                break
            if not ok:
                self.last_error = "Dead-letter sink từ chối lưu bản ghi cách ly"
                logger.error("Dead-letter sink từ chối lưu raw_id=%s; giữ nguyên trong RAM", rec.raw_id)
                break
            self.acknowledge_unpersisted_dead_letters([rec.raw_id], storage=storage_label)
            offloaded += 1
        return offloaded

    async def recover_unpersisted_dead_letters(self) -> int:
        """Cố gắng lưu bền vững các bản ghi giữ tạm trong RAM lên DB hoặc sink ngoài DB và giải phóng chỗ."""
        if not self._unpersisted_dead_letters:
            return 0
        recovered_count = 0
        snapshot = [
            (item, self._unpersisted_dead_letters[rid].reason)
            for rid, item in self._unpersisted_dead_batch_items.items()
            if rid in self._unpersisted_dead_letters
        ]
        if snapshot:
            async with self._db_lock:
                try:
                    recovered_to_db, reconciled_results = await self._run_db_call(
                        self._recover_unpersisted_dead_letters_sync,
                        snapshot,
                        batch_for_tracking=[item for item, _ in snapshot],
                        inflight_kind="recover_dead_letters",
                    )
                    recovered_count += self._apply_dead_letter_recovery_result(recovered_to_db, reconciled_results)
                except Exception as exc:
                    self.last_error = str(exc)
                    close_db_connection_quietly(self._conn)
                    self._conn = None

        if self._unpersisted_dead_letters and self._has_durable_dead_letter_sink() and not self._stop_event.is_set():
            recovered_count += await self._offload_unpersisted_dead_letters_to_sink()
        return recovered_count

    def _register_late_inflight_commit(self) -> Tuple[set[UUID], Tuple[Tuple[Optional[str], str], ...]]:
        """Giữ quyền sở hữu kết nối và theo dõi future COMMIT còn chạy quá deadline."""
        inflight_raw_ids: set[UUID] = set()
        commit_unknown_ids: Tuple[Tuple[Optional[str], str], ...] = ()
        inflight_fut = self._inflight_future
        if inflight_fut is None:
            return inflight_raw_ids, commit_unknown_ids
        if self._inflight_batch:
            inflight_raw_ids = {it.raw_id for it in self._inflight_batch}
            commit_unknown_ids = tuple(
                (str(item.event_id) if item.event_id is not None else None, str(item.raw_id))
                for item in self._inflight_batch
            )
            for rid in inflight_raw_ids:
                self._pending_commit_futures[rid] = inflight_fut
        owned_conn = self._conn
        self._conn = None

        def _cleanup_late_conn(fut: asyncio.Future[Any]) -> None:
            try:
                fut.exception()
            except Exception:
                pass
            close_db_connection_quietly(owned_conn)

        inflight_fut.add_done_callback(_cleanup_late_conn)
        return inflight_raw_ids, commit_unknown_ids

    def _reconcile_commit_unknown_sync(
        self,
        raw_ids: List[UUID],
    ) -> Dict[UUID, Tuple[str, Optional[UUID], Optional[datetime]]]:
        conn = self._ensure_conn()
        return self.store.get_raw_syslogs_states(conn, raw_ids)

    async def reconcile_commit_unknown(
        self,
        raw_ids: Optional[Sequence[UUID]] = None,
        *,
        wait_timeout: float = 0.0,
    ) -> Dict[UUID, str]:
        """Đối soát lại các raw_id chưa rõ kết quả COMMIT sau khi lượt ghi DB cũ kết thúc.

        Nếu lượt ghi cũ cho một raw_id vẫn đang chạy (chưa kết thúc sau wait_timeout nếu > 0),
        giữ nguyên raw_id ở trạng thái ``commit_unknown`` thay vì kết luận rollback quá sớm.
        """
        if wait_timeout < 0:
            raise ValueError(f"wait_timeout phải >= 0, nhận được: {wait_timeout}")
        if raw_ids is None:
            target_ids = [UUID(rid_str) for _eid, rid_str in self.metrics.commit_unknown_on_shutdown_ids]
        else:
            target_ids = list(raw_ids)
        if not target_ids:
            return {}

        def _get_pending_future(rid: UUID) -> Optional[asyncio.Future[Any]]:
            fut = self._pending_commit_futures.get(rid)
            if fut is not None:
                return fut
            if (
                self._inflight_future is not None
                and self._inflight_batch is not None
                and any(it.raw_id == rid for it in self._inflight_batch)
            ):
                return self._inflight_future
            return None

        if wait_timeout > 0:
            waiting_futs = {
                fut for rid in target_ids if (fut := _get_pending_future(rid)) is not None and not fut.done()
            }
            if waiting_futs:
                await asyncio.wait(waiting_futs, timeout=wait_timeout)

        outcomes: Dict[UUID, str] = {}
        ready_ids: List[UUID] = []
        for rid in target_ids:
            fut = _get_pending_future(rid)
            if fut is not None and not fut.done():
                outcomes[rid] = "commit_unknown"
                continue
            self._pending_commit_futures.pop(rid, None)
            ready_ids.append(rid)

        if self._inflight_future is not None and self._inflight_future.done():
            self._inflight_future = None
            self._inflight_batch = None
            self._inflight_kind = None
            self._inflight_source = None

        if not ready_ids:
            return outcomes

        async with self._db_lock:
            states = await asyncio.to_thread(self._reconcile_commit_unknown_sync, ready_ids)
            if not self._running:
                close_db_connection_quietly(self._conn)
                self._conn = None

        confirmed_dead_items: List[StorageV2BatchItem] = []
        reconciled_results: List[BatchPersistResult] = []
        reconciled_buffer_ids: set[UUID] = set()

        for rid in ready_ids:
            state = states.get(rid)
            if state is None:
                outcomes[rid] = "rolled_back"
                continue
            status, existing_event_id, existing_received_at = state
            if status == "pending":
                outcomes[rid] = "pending"
                continue
            if status == "failed":
                outcomes[rid] = "failed"
                if rid in self._unpersisted_dead_letters:
                    rec = self._unpersisted_dead_letters[rid]
                    item = self._unpersisted_dead_batch_items.get(rid)
                    if item is not None:
                        self._isolation_evidence[rid] = (rec.reason, "db_raw_syslogs")
                        confirmed_dead_items.append(item)
                else:
                    buf_item = next((it for it in self._buffer if it.raw_id == rid), None)
                    if buf_item is not None:
                        self._isolation_evidence.setdefault(rid, ("permanent_data_error", "db_raw_syslogs"))
                        self._record_dead_letter([buf_item])
                        self.metrics.batches_failed_total += 1
                        self.metrics.failed_events_total += 1
                        reconciled_buffer_ids.add(rid)
                continue
            if status in FINALIZED_RAW_STATUSES:
                outcomes[rid] = status
                in_dead_letters = rid in self._unpersisted_dead_letters
                in_buffer = any(it.raw_id == rid for it in self._buffer)
                if in_dead_letters or in_buffer:
                    locators = (
                        ((existing_event_id, existing_received_at, rid),)
                        if existing_event_id is not None and existing_received_at is not None
                        else ()
                    )
                    reconciled_results.append(
                        BatchPersistResult(
                            persisted_locators=locators,
                            failed_raw_ids=(),
                            newly_committed_events=0,
                            newly_committed_fallbacks=0,
                            reconciled_duplicates=1,
                        )
                    )
                    if in_buffer:
                        reconciled_buffer_ids.add(rid)
            else:
                outcomes[rid] = status

        if confirmed_dead_items or reconciled_results:
            self._apply_dead_letter_recovery_result(confirmed_dead_items, reconciled_results)

        if reconciled_buffer_ids:
            self._buffer = [it for it in self._buffer if it.raw_id not in reconciled_buffer_ids]
            self.metrics.in_memory_pending = len(self._buffer)

        self.metrics.unpersisted_dead_letter_total = len(self._unpersisted_dead_letters)
        return outcomes

    async def _run_loop(self) -> None:
        """Vòng lặp chính: phục hồi raw pending liên tục khi còn backlog, gom lô và xả xuống DB."""
        try:
            while not self._stop_event.is_set():
                if self._unpersisted_dead_letters:
                    await self.recover_unpersisted_dead_letters()
                if self._has_pending_raw_backlog and not self.metrics.ram_quarantine_full:
                    await self.recover_pending_raw(max_batches=1)
                if not self.metrics.ram_quarantine_full:
                    await self._collect_batch()
                if self._buffer and not self.metrics.ram_quarantine_full:
                    flushed = await self._flush_buffer_batches()
                    if flushed == 0 and self._buffer and not self._stop_event.is_set():
                        # Tránh vòng lặp CPU khi DB lỗi tạm thời hoặc vùng cách ly RAM đầy
                        await self._wait_for_recovery_or_stop(self.config.flush_interval_seconds)
                elif self.metrics.ram_quarantine_full and not self._stop_event.is_set():
                    await self._wait_for_recovery_or_stop(self.config.flush_interval_seconds)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            logger.exception("Lỗi không mong muốn trong vòng lặp BatchInsertWorker: %s", exc)
        finally:
            self._running = False

    async def _collect_batch(self) -> None:
        """Gom tối đa batch_size phần tử hoặc cho tới khi hết flush_interval_seconds, tôn trọng max_buffer_size."""
        if self.metrics.ram_quarantine_full:
            return
        max_buf = self.config.effective_max_buffer_size
        if len(self._buffer) >= max_buf:
            return
        deadline = time.monotonic() + self.config.flush_interval_seconds
        target_len = min(self.config.batch_size, max_buf)
        while len(self._buffer) < target_len and not self._stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            get_task = asyncio.create_task(self.queue.get())
            stop_task = asyncio.create_task(self._stop_event.wait())
            try:
                done, pending = await asyncio.wait(
                    {get_task, stop_task},
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                if get_task not in done or get_task.cancelled():
                    break
                raw = get_task.result()
            except Exception:
                for task in (get_task, stop_task):
                    if not task.done():
                        task.cancel()
                raise
            try:
                item = self._prepare_item(raw)
                self._buffer.append(item)
                self.metrics.in_memory_pending = len(self._buffer)
            finally:
                self.queue.task_done()

    async def _drain_and_flush_on_shutdown(self, *, deadline: Optional[float] = None) -> int:
        """Rút phần tử còn nằm trong queue lúc shutdown (trong giới hạn RAM/deadline) và cố gắng ghi lô cuối."""
        if self.metrics.ram_quarantine_full:
            return 0
        max_buf = self.config.effective_max_buffer_size
        while len(self._buffer) < max_buf:
            try:
                raw = self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            try:
                item = self._prepare_item(raw)
                self._buffer.append(item)
                self.metrics.in_memory_pending = len(self._buffer)
            finally:
                self.queue.task_done()

        if not self._buffer:
            return 0
        return await self._flush_buffer_batches(deadline=deadline)

    def _record_dead_letter(self, batch: List[StorageV2BatchItem]) -> None:
        """Cách ly lô lỗi cố định (không retry lại) sau khi đã xác nhận lưu bền vững trên DB."""
        self.metrics.dead_letter_events_total += len(batch)
        now = datetime.now(timezone.utc)
        for item in batch:
            reason, storage = self._isolation_evidence.pop(item.raw_id, ("permanent_data_error", "db_raw_syslogs"))
            if self.config.max_tracked_locators > 0:
                self._dead_letter_ids.append(
                    (str(item.event_id) if item.event_id is not None else None, str(item.raw_id))
                )
                raw_row = item.raw_row
                self._dead_letter_records.append(
                    DeadLetterRecord(
                        raw_id=item.raw_id,
                        raw_payload=str(raw_row.get("raw_payload", "")),
                        reason=reason,
                        received_at=item.received_at,
                        ingest_source=str(raw_row.get("ingest_source", "udp")),
                        source_metadata=dict(raw_row.get("source_metadata") or {}),
                        quarantined_at=now,
                        storage=storage,
                    )
                )

    def _record_unpersisted_dead_letters(self, batch: List[StorageV2BatchItem]) -> None:
        """Giữ tạm bản ghi lỗi cố định trong RAM khi DB không thể lưu, báo rõ chưa lưu bền vững."""
        now = datetime.now(timezone.utc)
        for item in batch:
            reason, storage = self._isolation_evidence.pop(item.raw_id, ("permanent_data_error", "memory_unpersisted"))
            raw_row = item.raw_row
            self._unpersisted_dead_batch_items[item.raw_id] = item
            self._unpersisted_dead_letters[item.raw_id] = DeadLetterRecord(
                raw_id=item.raw_id,
                raw_payload=str(raw_row.get("raw_payload", "")),
                reason=reason,
                received_at=item.received_at,
                ingest_source=str(raw_row.get("ingest_source", "udp")),
                source_metadata=dict(raw_row.get("source_metadata") or {}),
                quarantined_at=now,
                storage=storage,
            )
        self.metrics.unpersisted_dead_letter_total = len(self._unpersisted_dead_letters)

    async def _flush_buffer_batches(self, *, deadline: Optional[float] = None) -> int:
        """Xả toàn bộ buffer hiện tại theo từng lô kích thước tối đa batch_size."""
        flushed_batches = 0
        while self._buffer:
            if deadline is not None and time.monotonic() >= deadline:
                break
            batch = self._buffer[: self.config.batch_size]
            committed_whole, resolved_ids = await self._persist_with_retry(batch, deadline=deadline)
            if resolved_ids:
                for rid in resolved_ids:
                    self._counted_failed_raw_ids.discard(rid)
                self._buffer = [it for it in self._buffer if it.raw_id not in resolved_ids]
                self.metrics.in_memory_pending = len(self._buffer)
            if committed_whole:
                flushed_batches += 1
            elif len(resolved_ids) < len(batch):
                # Còn phần tử chưa xác nhận hoặc DB đang lỗi -> dừng xả để giữ lại trong buffer
                break
        return flushed_batches

    def _ensure_conn(self) -> Any:
        if self._conn is None or getattr(self._conn, "closed", 0):
            self._conn = self._connection_factory(self.config.dsn)
        return self._conn

    def _persist_batch_sync(self, batch: List[StorageV2BatchItem]) -> BatchPersistResult:
        """Thực thi ghi lô đồng bộ trên một kết nối DB; mở kết nối nếu chưa có."""
        conn = self._ensure_conn()
        return self.store.persist_batch(conn, batch)

    def _reconcile_existing_raw_state(
        self,
        item: StorageV2BatchItem,
        state: Tuple[str, Optional[UUID], Optional[datetime]],
        reason: str,
        persisted_results: List[BatchPersistResult],
        confirmed_failed_items: List[StorageV2BatchItem],
    ) -> bool:
        """Đối soát trạng thái đã có của raw_id trên DB; trả về True nếu bản ghi đã được giải quyết."""
        status, existing_event_id, existing_received_at = state
        if status == "failed":
            self._isolation_evidence[item.raw_id] = (reason, "db_raw_syslogs")
            confirmed_failed_items.append(item)
            return True
        if status in FINALIZED_RAW_STATUSES:
            locators = (
                ((existing_event_id, existing_received_at, item.raw_id),)
                if existing_event_id is not None and existing_received_at is not None
                else ()
            )
            persisted_results.append(
                BatchPersistResult(
                    persisted_locators=locators,
                    failed_raw_ids=(),
                    newly_committed_events=0,
                    newly_committed_fallbacks=0,
                    reconciled_duplicates=1,
                )
            )
            return True
        return False

    def _quarantine_permanent_error_item_sync(
        self,
        conn: Any,
        item: StorageV2BatchItem,
        exc: Exception,
        persisted_results: List[BatchPersistResult],
        confirmed_failed_items: List[StorageV2BatchItem],
        memory_quarantined_items: List[StorageV2BatchItem],
    ) -> bool:
        """Xác nhận trạng thái hoặc cách ly bản ghi lỗi cố định; trả về True nếu đã có nơi lưu theo dõi."""
        reason = (str(exc) or "").strip() or "permanent_data_error"
        try:
            updated = self.store.mark_raw_syslogs_failed(conn, [(item.raw_id, reason)])
            if updated == 1:
                self._isolation_evidence[item.raw_id] = (reason, "db_raw_syslogs")
                confirmed_failed_items.append(item)
                return True

            states = self.store.get_raw_syslogs_states(conn, [item.raw_id])
            existing = states.get(item.raw_id)
            if existing is not None:
                resolved = self._reconcile_existing_raw_state(
                    item, existing, reason, persisted_results, confirmed_failed_items
                )
                if not resolved:
                    logger.warning(
                        "mark_raw_syslogs_failed tác động %s dòng nhưng raw_id=%s vẫn pending; giữ lại để đối soát",
                        updated,
                        item.raw_id,
                    )
                return resolved

            # DB chưa có raw_id và lỗi đã xác định là lỗi dữ liệu cố định -> cách ly vào raw_syslogs hoặc RAM
            try:
                q_status = self.store.quarantine_raw_syslog(conn, item, reason)
                if q_status == "failed":
                    self._isolation_evidence[item.raw_id] = (reason, "db_raw_syslogs")
                    confirmed_failed_items.append(item)
                    return True
                recheck = self.store.get_raw_syslogs_states(conn, [item.raw_id]).get(item.raw_id)
                if recheck is not None:
                    return self._reconcile_existing_raw_state(
                        item, recheck, reason, persisted_results, confirmed_failed_items
                    )
                return False
            except Exception as q_exc:
                if _is_permanent_data_error(q_exc):
                    if len(self._unpersisted_dead_letters) + len(memory_quarantined_items) >= (
                        self.config.effective_max_buffer_size
                    ):
                        logger.error(
                            "Bộ đệm giữ tạm RAM đã đầy (%d/%d); tạm dừng nhận thêm và giữ raw_id=%s ở đầu buffer "
                            "chờ giải phóng/phục hồi",
                            len(self._unpersisted_dead_letters) + len(memory_quarantined_items),
                            self.config.effective_max_buffer_size,
                            item.raw_id,
                        )
                        self._quarantine_overflow_pending = True
                        return False
                    logger.error(
                        "Không thể lưu raw_id=%s vào raw_syslogs do lỗi dữ liệu cố định (%s); "
                        "giữ tạm trong RAM chưa lưu bền vững (lý do gốc: %s)",
                        item.raw_id,
                        q_exc,
                        reason,
                    )
                    self._isolation_evidence[item.raw_id] = (reason, "memory_unpersisted")
                    memory_quarantined_items.append(item)
                    return True
                if self._conn is conn:
                    self._conn = None
                close_db_connection_quietly(conn)
                return False
        except Exception:
            if self._conn is conn:
                self._conn = None
            close_db_connection_quietly(conn)
            return False

    def _isolate_and_mark_permanent_errors_sync(
        self,
        batch: List[StorageV2BatchItem],
        initial_exc: Exception,
    ) -> Tuple[List[BatchPersistResult], List[StorageV2BatchItem], List[StorageV2BatchItem], List[StorageV2BatchItem]]:
        """Cô lập từng bản ghi lỗi dữ liệu cố định và phân tách rõ đã lưu DB hay giữ tạm trong RAM.

        Trả về (persisted_results, confirmed_failed_items, memory_quarantined_items, unresolved_items).
        """
        conn = self._ensure_conn()
        self._quarantine_overflow_pending = False
        persisted_results: List[BatchPersistResult] = []
        confirmed_failed_items: List[StorageV2BatchItem] = []
        memory_quarantined_items: List[StorageV2BatchItem] = []
        unresolved_items: List[StorageV2BatchItem] = []

        if len(batch) == 1:
            item = batch[0]
            if not self._quarantine_permanent_error_item_sync(
                conn, item, initial_exc, persisted_results, confirmed_failed_items, memory_quarantined_items
            ):
                unresolved_items.append(item)
            return persisted_results, confirmed_failed_items, memory_quarantined_items, unresolved_items

        for idx, item in enumerate(batch):
            try:
                res = self.store.persist_batch(conn, [item])
                persisted_results.append(res)
            except Exception as item_exc:
                if _is_permanent_data_error(item_exc):
                    if not self._quarantine_permanent_error_item_sync(
                        conn, item, item_exc, persisted_results, confirmed_failed_items, memory_quarantined_items
                    ):
                        unresolved_items.extend(batch[idx:])
                        break
                else:
                    if self._conn is conn:
                        self._conn = None
                    close_db_connection_quietly(conn)
                    unresolved_items.extend(batch[idx:])
                    break

        return persisted_results, confirmed_failed_items, memory_quarantined_items, unresolved_items

    async def _run_db_call(
        self,
        fn: Callable[..., Any],
        *args: Any,
        batch_for_tracking: Optional[List[StorageV2BatchItem]] = None,
        deadline: Optional[float] = None,
        inflight_kind: Optional[str] = None,
        inflight_source: Optional[str] = None,
    ) -> Any:
        """Chạy thao tác DB trên thread riêng, tôn trọng deadline và giữ quyền sở hữu kết nối nếu quá hạn."""
        if deadline is not None and time.monotonic() >= deadline:
            raise asyncio.TimeoutError("Shutdown deadline exceeded before DB call")
        self._inflight_batch = batch_for_tracking
        self._inflight_kind = inflight_kind
        self._inflight_source = inflight_source
        fut = asyncio.ensure_future(asyncio.to_thread(fn, *args))
        self._inflight_future = fut
        try:
            if deadline is not None:
                remaining = max(0.0, deadline - time.monotonic())
                return await asyncio.wait_for(asyncio.shield(fut), timeout=remaining)
            return await asyncio.shield(fut)
        finally:
            if fut.done():
                self._inflight_future = None
                self._inflight_batch = None
                self._inflight_kind = None
                self._inflight_source = None

    def _apply_isolation_result(
        self,
        persisted_list: List[BatchPersistResult],
        confirmed_failed: List[StorageV2BatchItem],
        memory_quarantined: List[StorageV2BatchItem],
    ) -> set[UUID]:
        """Áp dụng kết quả cô lập lỗi dữ liệu cố định vào metrics và vùng cách ly."""
        resolved_ids: set[UUID] = set()
        for res in persisted_list:
            self._apply_committed_result(res)
            for _eid, _rec, raw_id in res.persisted_locators:
                resolved_ids.add(raw_id)
            for raw_id in res.failed_raw_ids:
                resolved_ids.add(raw_id)
        if confirmed_failed:
            self._record_dead_letter(confirmed_failed)
            self.metrics.batches_failed_total += 1
            self.metrics.failed_events_total += len(confirmed_failed)
            for it in confirmed_failed:
                resolved_ids.add(it.raw_id)
        if memory_quarantined:
            self._record_unpersisted_dead_letters(memory_quarantined)
            for it in memory_quarantined:
                resolved_ids.add(it.raw_id)
        if self._quarantine_overflow_pending:
            self.metrics.ram_quarantine_full = True
            self.last_error = "RAM quarantine buffer is full; waiting for recovery or drain"
            self._quarantine_overflow_pending = False
        return resolved_ids

    async def _persist_with_retry(
        self,
        batch: List[StorageV2BatchItem],
        *,
        deadline: Optional[float] = None,
        inflight_source: Optional[str] = None,
    ) -> Tuple[bool, set[UUID]]:
        """Ghi một lô với cơ chế retry và đối soát ID.

        Trả về (committed_whole_batch, resolved_raw_ids):
        - committed_whole_batch=True khi toàn bộ lô đã commit thành công.
        - resolved_raw_ids chứa các raw_id đã commit thành công hoặc đã xác nhận lưu failed trên DB.
        """
        async with self._db_lock:
            attempts = self.config.max_retries + 1
            for attempt in range(attempts):
                if deadline is not None and time.monotonic() >= deadline:
                    return False, set()
                try:
                    result = await self._run_db_call(
                        self._persist_batch_sync,
                        batch,
                        batch_for_tracking=batch,
                        deadline=deadline,
                        inflight_kind="persist_batch",
                        inflight_source=inflight_source,
                    )
                    self._apply_committed_result(result)
                    self.last_error = None
                    return True, {it.raw_id for it in batch}
                except asyncio.TimeoutError:
                    self.last_error = "Shutdown deadline exceeded while DB write in flight"
                    return False, set()
                except Exception as exc:
                    self.last_error = str(exc)
                    if _is_permanent_data_error(exc):
                        logger.error(
                            "Ghi lô gặp lỗi dữ liệu cố định (cô lập bản ghi lỗi, size=%d): %s",
                            len(batch),
                            exc,
                        )
                        try:
                            persisted_list, confirmed_failed, memory_quarantined, _unresolved = await self._run_db_call(
                                self._isolate_and_mark_permanent_errors_sync,
                                batch,
                                exc,
                                batch_for_tracking=batch,
                                deadline=deadline,
                                inflight_kind="isolate_permanent_errors",
                                inflight_source=inflight_source,
                            )
                            resolved_ids = self._apply_isolation_result(
                                persisted_list, confirmed_failed, memory_quarantined
                            )
                            return False, resolved_ids
                        except asyncio.TimeoutError:
                            self.last_error = "Shutdown deadline exceeded during error isolation"
                            return False, set()
                        except Exception as iso_exc:
                            self.last_error = str(iso_exc)
                            close_db_connection_quietly(self._conn)
                            self._conn = None
                            return False, set()

                    close_db_connection_quietly(self._conn)
                    self._conn = None
                    if _is_operational_db_error(exc):
                        logger.error(
                            "Lỗi vận hành/SQL/quyền khi ghi DB (giữ dữ liệu chờ xử lý, size=%d): %s",
                            len(batch),
                            exc,
                        )
                        return False, set()

                    if attempt < self.config.max_retries:
                        self.metrics.retried_batches_total += 1
                        backoff = self.config.retry_backoff_seconds * (2**attempt)
                        logger.warning(
                            "Ghi lô thất bại (lần %d/%d, size=%d): %s. Thử lại sau %.2fs",
                            attempt + 1,
                            attempts,
                            len(batch),
                            exc,
                            backoff,
                        )
                        if backoff > 0:
                            if deadline is not None:
                                remaining = deadline - time.monotonic()
                                if remaining <= 0:
                                    return False, set()
                                backoff = min(backoff, remaining)
                            await asyncio.sleep(backoff)
                    else:
                        new_failed = [it.raw_id for it in batch if it.raw_id not in self._counted_failed_raw_ids]
                        if new_failed:
                            self._counted_failed_raw_ids.update(new_failed)
                            self.metrics.batches_failed_total += 1
                            self.metrics.failed_events_total += len(new_failed)
                        logger.error(
                            "Ghi lô thất bại sau %d lần thử (size=%d): %s",
                            attempts,
                            len(batch),
                            exc,
                        )
            return False, set()

    def _apply_committed_result(self, result: BatchPersistResult) -> None:
        """Chỉ cập nhật bộ đếm và danh sách locator sau khi giao dịch DB đã commit."""
        self.metrics.batches_committed_total += 1
        self.metrics.persisted_total += len(result.persisted_locators)
        self.metrics.fallback_total += len(result.failed_raw_ids)
        self.metrics.reconciled_duplicates_total += result.reconciled_duplicates
        if self.config.max_tracked_locators > 0:
            for locator in result.persisted_locators:
                self._persisted_locators.append(locator)
