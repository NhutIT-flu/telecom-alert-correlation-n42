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
from datetime import datetime, tzinfo
import logging
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple, cast
from uuid import UUID

from app.models.raw_event import RawEvent
from app.receiver.consumer import normalize_raw_event
from app.store.batch_writer import (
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
    in_memory_pending: int = 0
    unpersisted_on_shutdown_total: int = 0
    unpersisted_on_shutdown_ids: Tuple[Tuple[Optional[str], str], ...] = field(default_factory=tuple)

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
            "in_memory_pending": self.in_memory_pending,
            "unpersisted_on_shutdown_total": self.unpersisted_on_shutdown_total,
            "unpersisted_on_shutdown_ids": list(self.unpersisted_on_shutdown_ids),
        }


@dataclass(frozen=True)
class ShutdownReport:
    """Báo cáo trạng thái RAM khi BatchInsertWorker dừng."""

    flushed_batches: int
    unpersisted_count: int
    unpersisted_ids: Tuple[Tuple[Optional[str], str], ...]
    metrics: Dict[str, Any]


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
    ) -> None:
        self.queue = queue
        self.config = config
        self.store = store or TimescaleBatchEventStore()
        self._connection_factory: ConnectionFactory = connection_factory or open_db_connection
        self.source_timezone = source_timezone
        self.metrics = BatchWriterMetrics()

        self._persisted_locators: Deque[Tuple[UUID, datetime, UUID]] = deque(
            maxlen=config.max_tracked_locators if config.max_tracked_locators > 0 else 0
        )
        self._buffer: List[StorageV2BatchItem] = []
        self._conn: Optional[Any] = None
        self._db_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False
        self.last_error: Optional[str] = None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def persisted_locators(self) -> Tuple[Tuple[UUID, datetime, UUID], ...]:
        """Trả về danh sách locator (event_id, received_at, creator_raw_id) đã commit gần nhất."""
        return tuple(self._persisted_locators)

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
        """Dừng worker an toàn: rút nốt queue, cố gắng xả lô và công bố dữ liệu còn trong RAM nếu lỗi."""
        if not self._running and self._task is None and not self._buffer:
            return ShutdownReport(
                flushed_batches=0,
                unpersisted_count=0,
                unpersisted_ids=(),
                metrics=self.metrics.snapshot(),
            )

        self._stop_event.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=self.config.shutdown_timeout_seconds)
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
        flushed_batches = await self._drain_and_flush_on_shutdown()
        close_db_connection_quietly(self._conn)
        self._conn = None

        unpersisted_ids = tuple(
            (str(item.event_id) if item.event_id is not None else None, str(item.raw_id)) for item in self._buffer
        )
        unpersisted_count = len(unpersisted_ids)
        self.metrics.in_memory_pending = unpersisted_count
        self.metrics.unpersisted_on_shutdown_total = unpersisted_count
        self.metrics.unpersisted_on_shutdown_ids = unpersisted_ids

        if unpersisted_count > 0:
            logger.warning(
                "BatchInsertWorker dừng khi vẫn còn %d bản ghi trong RAM chưa ghi được xuống DB: %s",
                unpersisted_count,
                unpersisted_ids[:20],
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

    async def recover_pending_raw(self, *, max_batches: int = 10) -> int:
        """Phục hồi các bản ghi raw_syslogs còn pending (chưa ghi events) sau khi worker restart."""
        recovered = 0
        for _ in range(max_batches):
            if self._stop_event.is_set():
                break
            try:
                async with self._db_lock:
                    pending_rows = await asyncio.to_thread(self._fetch_pending_raw_sync, self.config.batch_size)
            except Exception as exc:
                self.last_error = str(exc)
                close_db_connection_quietly(self._conn)
                self._conn = None
                logger.warning("Không thể đọc raw_syslogs pending khi khởi động lại: %s", exc)
                break

            if not pending_rows:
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

            ok = await self._persist_with_retry(batch_items)
            if not ok:
                break
            recovered += len(batch_items)
            self.metrics.recovered_pending_total += len(batch_items)
            if len(pending_rows) < self.config.batch_size:
                break
        return recovered

    async def _run_loop(self) -> None:
        """Vòng lặp chính: phục hồi raw pending khi khởi động, gom lô và xả xuống DB."""
        try:
            await self.recover_pending_raw()
            while not self._stop_event.is_set():
                await self._collect_batch()
                if self._buffer:
                    flushed = await self._flush_buffer_batches()
                    if flushed == 0 and self._buffer and not self._stop_event.is_set():
                        # Tránh vòng lặp CPU khi DB lỗi; chờ một nhịp trước khi thử lại
                        try:
                            await asyncio.wait_for(
                                self._stop_event.wait(),
                                timeout=self.config.flush_interval_seconds,
                            )
                        except asyncio.TimeoutError:
                            pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            logger.exception("Lỗi không mong muốn trong vòng lặp BatchInsertWorker: %s", exc)
        finally:
            self._running = False

    async def _collect_batch(self) -> None:
        """Gom tối đa batch_size phần tử hoặc cho tới khi hết flush_interval_seconds, tôn trọng max_buffer_size."""
        max_buf = self.config.effective_max_buffer_size
        if len(self._buffer) >= max_buf:
            return
        deadline = time.monotonic() + self.config.flush_interval_seconds
        target_len = min(self.config.batch_size, max_buf)
        while len(self._buffer) < target_len and not self._stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                raw = await asyncio.wait_for(self.queue.get(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            try:
                item = self._prepare_item(raw)
                self._buffer.append(item)
                self.metrics.in_memory_pending = len(self._buffer)
            finally:
                self.queue.task_done()

    async def _drain_and_flush_on_shutdown(self) -> int:
        """Rút phần tử còn nằm trong queue lúc shutdown (trong giới hạn RAM) và cố gắng ghi lô cuối."""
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
        return await self._flush_buffer_batches()

    async def _flush_buffer_batches(self) -> int:
        """Xả toàn bộ buffer hiện tại theo từng lô kích thước tối đa batch_size."""
        flushed_batches = 0
        while self._buffer:
            batch = self._buffer[: self.config.batch_size]
            success = await self._persist_with_retry(batch)
            if not success:
                break
            del self._buffer[: len(batch)]
            self.metrics.in_memory_pending = len(self._buffer)
            flushed_batches += 1
        return flushed_batches

    def _persist_batch_sync(self, batch: List[StorageV2BatchItem]) -> BatchPersistResult:
        """Thực thi ghi lô đồng bộ trên một kết nối DB; mở kết nối nếu chưa có."""
        if self._conn is None or getattr(self._conn, "closed", 0):
            self._conn = self._connection_factory(self.config.dsn)
        return self.store.persist_batch(self._conn, batch)

    async def _persist_with_retry(self, batch: List[StorageV2BatchItem]) -> bool:
        """Ghi một lô với cơ chế retry và đối soát ID; chỉ cập nhật persisted_total sau commit."""
        async with self._db_lock:
            attempts = self.config.max_retries + 1
            for attempt in range(attempts):
                try:
                    result = await asyncio.to_thread(self._persist_batch_sync, batch)
                    self._apply_committed_result(result)
                    self.last_error = None
                    return True
                except Exception as exc:
                    self.last_error = str(exc)
                    close_db_connection_quietly(self._conn)
                    self._conn = None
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
                            await asyncio.sleep(backoff)
                    else:
                        self.metrics.batches_failed_total += 1
                        self.metrics.failed_events_total += len(batch)
                        logger.error(
                            "Ghi lô thất bại sau %d lần thử (size=%d): %s",
                            attempts,
                            len(batch),
                            exc,
                        )
            return False

    def _apply_committed_result(self, result: BatchPersistResult) -> None:
        """Chỉ cập nhật bộ đếm và danh sách locator sau khi giao dịch DB đã commit."""
        self.metrics.batches_committed_total += 1
        self.metrics.persisted_total += len(result.persisted_locators)
        self.metrics.fallback_total += len(result.failed_raw_ids)
        self.metrics.reconciled_duplicates_total += result.reconciled_duplicates
        if self.config.max_tracked_locators > 0:
            for locator in result.persisted_locators:
                self._persisted_locators.append(locator)
