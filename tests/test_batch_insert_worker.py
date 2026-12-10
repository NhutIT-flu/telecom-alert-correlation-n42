"""Unit test cho BatchInsertWorker và TimescaleBatchEventStore (N42-31)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import pytest

from app.models.raw_event import RawEvent
from app.store.batch_writer import map_alert_event_to_storage_v2
from app.workers.batch_insert import BatchInsertWorker, BatchWriterConfig


class FakeStorageV2Database:
    """Mô phỏng trạng thái DB Storage v2 trong bộ nhớ để kiểm tra giao dịch, mất kết nối và commit không rõ."""

    def __init__(self) -> None:
        self.raw_syslogs: Dict[str, Dict[str, Any]] = {}
        self.events: Dict[Tuple[str, datetime], Dict[str, Any]] = {}
        self.fail_on_commit_call: Optional[int] = None
        self.ambiguous_commit_on_call: Optional[int] = None
        self.commit_calls = 0
        self.rollback_calls = 0


class FakeCursor:
    def __init__(self, db: FakeStorageV2Database, conn: "FakeConnection") -> None:
        self.db = db
        self.conn = conn
        self._rows: List[Tuple[Any, ...]] = []

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        normalized = " ".join(sql.split())
        if normalized.startswith(
            "SELECT raw_id::text, parse_status, event_id::text, event_received_at FROM public.raw_syslogs"
        ):
            raw_ids = params[0]
            self._rows = []
            for rid in raw_ids:
                row = self.conn.staged_raw.get(rid) or self.db.raw_syslogs.get(rid)
                if row is not None:
                    self._rows.append(
                        (
                            rid,
                            row["parse_status"],
                            row["event_id"],
                            row["event_received_at"],
                        )
                    )
            return
        raise AssertionError(f"Unexpected SQL in FakeCursor.execute: {normalized}")

    def execute_values_hook(self, sql: str, argslist: List[Tuple[Any, ...]]) -> None:
        normalized = " ".join(sql.split())
        if normalized.startswith("INSERT INTO public.raw_syslogs"):
            for row in argslist:
                rid = row[0]
                if rid not in self.db.raw_syslogs and rid not in self.conn.staged_raw:
                    self.conn.staged_raw[rid] = {
                        "raw_id": rid,
                        "raw_payload": row[1],
                        "received_at": row[2],
                        "ingest_source": row[3],
                        "correlation_scope": row[4],
                        "source_metadata": row[5],
                        "processing_metadata": row[6],
                        "parse_status": row[7],
                        "parse_error": None,
                        "event_id": None,
                        "event_received_at": None,
                    }
            return

        if normalized.startswith("INSERT INTO public.events"):
            for row in argslist:
                key = (row[0], row[1])
                if key in self.db.events or key in self.conn.staged_events:
                    raise RuntimeError(f"duplicate key value violates unique constraint pk_events_v2: {key}")
                self.conn.staged_events[key] = {
                    "id": row[0],
                    "received_at": row[1],
                    "creator_raw_id": row[2],
                    "source_ip": row[13],
                    "hostname": row[14],
                    "vendor": row[17],
                    "message": row[20],
                }
            return

        if normalized.startswith("UPDATE public.raw_syslogs AS r SET parse_status = v.parse_status"):
            for rid, parse_status, event_id, event_received_at in argslist:
                target = self.conn.staged_raw.get(rid) or dict(self.db.raw_syslogs[rid])
                if target["parse_status"] == "pending":
                    target["parse_status"] = parse_status
                    target["event_id"] = event_id
                    target["event_received_at"] = event_received_at
                    self.conn.staged_raw[rid] = target
            return

        if normalized.startswith("UPDATE public.raw_syslogs AS r SET parse_status = 'failed'"):
            for rid, parse_error in argslist:
                target = self.conn.staged_raw.get(rid) or dict(self.db.raw_syslogs[rid])
                if target["parse_status"] == "pending":
                    target["parse_status"] = "failed"
                    target["parse_error"] = parse_error
                    self.conn.staged_raw[rid] = target
            return

        raise AssertionError(f"Unexpected SQL in FakeCursor.execute_values: {normalized}")

    def fetchall(self) -> List[Tuple[Any, ...]]:
        return list(self._rows)


class FakeConnection:
    def __init__(self, db: FakeStorageV2Database) -> None:
        self.db = db
        self.autocommit = False
        self.closed = 0
        self.staged_raw: Dict[str, Dict[str, Any]] = {}
        self.staged_events: Dict[Tuple[str, datetime], Dict[str, Any]] = {}

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.db, self)

    def commit(self) -> None:
        self.db.commit_calls += 1
        call_no = self.db.commit_calls
        if self.db.fail_on_commit_call == call_no:
            raise ConnectionError("Simulated DB connection lost before commit")
        self.db.raw_syslogs.update(self.staged_raw)
        self.db.events.update(self.staged_events)
        self.staged_raw.clear()
        self.staged_events.clear()
        if self.db.ambiguous_commit_on_call == call_no:
            raise ConnectionError("Simulated ambiguous commit: DB committed but ACK lost")

    def rollback(self) -> None:
        self.db.rollback_calls += 1
        self.staged_raw.clear()
        self.staged_events.clear()

    def close(self) -> None:
        self.closed = 1


@pytest.fixture(autouse=True)
def patch_execute_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chuyển execute_values sang hook của FakeCursor khi chạy unit test với FakeConnection."""
    import app.store.batch_writer as bw

    real_execute_values = bw.execute_values

    def _dispatch(cur: Any, sql: str, argslist: Any, **kwargs: Any) -> Any:
        if isinstance(cur, FakeCursor):
            cur.execute_values_hook(sql, list(argslist))
            return None
        return real_execute_values(cur, sql, argslist, **kwargs)

    monkeypatch.setattr(bw, "execute_values", _dispatch)


def _make_cisco_raw(source_ip: str = "192.0.2.10", state: str = "Down") -> RawEvent:
    msg = (
        f"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
        f"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to {state}"
    )
    return RawEvent(
        payload=msg.encode("utf-8"),
        source_ip=source_ip,
        received_at=datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc),
        channel="udp",
    )


def _make_fallback_raw(source_ip: str = "192.0.2.99") -> RawEvent:
    return RawEvent(
        payload=b"\xff\xfe\xfd invalid utf8 payload",
        source_ip=source_ip,
        received_at=datetime(2026, 12, 10, 12, 0, 1, tzinfo=timezone.utc),
        channel="api",
    )


def test_batch_writer_config_validation() -> None:
    with pytest.raises(ValueError):
        BatchWriterConfig(dsn="")
    with pytest.raises(ValueError):
        BatchWriterConfig(dsn="postgresql://u:p@localhost/n42", batch_size=0)
    with pytest.raises(ValueError):
        BatchWriterConfig(dsn="postgresql://u:p@localhost/n42", flush_interval_seconds=0)
    with pytest.raises(ValueError):
        BatchWriterConfig(dsn="postgresql://u:p@localhost/n42", max_retries=-1)
    with pytest.raises(ValueError):
        BatchWriterConfig(dsn="postgresql://u:p@localhost/n42", retry_backoff_seconds=-0.1)


@pytest.mark.asyncio
async def test_empty_batch_does_not_hit_db() -> None:
    db = FakeStorageV2Database()
    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(dsn="postgresql://fake", batch_size=5, flush_interval_seconds=0.05),
        connection_factory=lambda _dsn: FakeConnection(db),
    )
    await worker.start()
    await asyncio.sleep(0.14)
    report = await worker.stop()

    assert db.commit_calls == 0
    assert report.unpersisted_count == 0
    assert worker.metrics.batches_committed_total == 0
    assert worker.metrics.persisted_total == 0


@pytest.mark.asyncio
async def test_partial_batch_flushes_on_timeout_with_dynamic_source_ip() -> None:
    db = FakeStorageV2Database()
    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(dsn="postgresql://fake", batch_size=10, flush_interval_seconds=0.05),
        connection_factory=lambda _dsn: FakeConnection(db),
    )
    await queue.put(_make_cisco_raw(source_ip="10.10.1.1", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.10.1.2", state="Up"))
    await queue.put(_make_fallback_raw(source_ip="10.10.1.3"))

    await worker.start()
    await asyncio.sleep(0.18)
    report = await worker.stop()

    assert report.unpersisted_count == 0
    assert worker.metrics.received_total == 3
    assert worker.metrics.persisted_total == 2
    assert worker.metrics.fallback_total == 1
    assert worker.metrics.batches_committed_total == 1
    assert len(db.raw_syslogs) == 3
    assert len(db.events) == 2
    source_ips = {ev["source_ip"] for ev in db.events.values()}
    assert source_ips == {"10.10.1.1", "10.10.1.2"}
    failed_raws = [r for r in db.raw_syslogs.values() if r["parse_status"] == "failed"]
    assert len(failed_raws) == 1
    assert len(worker.persisted_locators) == 2


@pytest.mark.asyncio
async def test_ambiguous_commit_reconciles_without_duplicate_events() -> None:
    db = FakeStorageV2Database()
    # Giao dịch 1 (commit #1) thành công; giao dịch 2 (commit #2) commit xuống DB nhưng mất ACK!
    db.ambiguous_commit_on_call = 2

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=2,
            flush_interval_seconds=0.05,
            max_retries=2,
            retry_backoff_seconds=0.01,
        ),
        connection_factory=lambda _dsn: FakeConnection(db),
    )
    await queue.put(_make_cisco_raw(source_ip="172.16.0.1"))
    await queue.put(_make_cisco_raw(source_ip="172.16.0.2"))

    await worker.start()
    await asyncio.sleep(0.2)
    report = await worker.stop()

    assert report.unpersisted_count == 0
    assert worker.metrics.retried_batches_total == 1
    assert worker.metrics.reconciled_duplicates_total == 2
    assert worker.metrics.persisted_total == 2
    assert len(db.events) == 2
    assert len(db.raw_syslogs) == 2


@pytest.mark.asyncio
async def test_persisted_counter_not_incremented_on_failure_and_shutdown_discloses_ram() -> None:
    def failing_factory(_dsn: str) -> Any:
        raise ConnectionError("DB is unreachable")

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://unreachable",
            batch_size=2,
            flush_interval_seconds=0.05,
            max_retries=1,
            retry_backoff_seconds=0.01,
        ),
        connection_factory=failing_factory,
    )
    await queue.put(_make_cisco_raw(source_ip="192.0.2.50"))
    await queue.put(_make_cisco_raw(source_ip="192.0.2.51"))

    await worker.start()
    await asyncio.sleep(0.15)
    report = await worker.stop()

    assert worker.metrics.persisted_total == 0
    assert worker.metrics.batches_committed_total == 0
    assert worker.metrics.batches_failed_total >= 1
    assert report.unpersisted_count == 2
    assert len(report.unpersisted_ids) == 2
    assert worker.metrics.unpersisted_on_shutdown_total == 2


def test_map_alert_event_to_storage_v2_rejects_invalid_ingest_source() -> None:
    from app.receiver.consumer import normalize_raw_event

    event = normalize_raw_event(_make_cisco_raw())
    with pytest.raises(ValueError):
        map_alert_event_to_storage_v2(event, ingest_source="tcp")


@pytest.mark.asyncio
async def test_full_batch_flushes_immediately_without_waiting_timeout() -> None:
    db = FakeStorageV2Database()
    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(dsn="postgresql://fake", batch_size=2, flush_interval_seconds=5.0),
        connection_factory=lambda _dsn: FakeConnection(db),
    )
    await queue.put(_make_cisco_raw(source_ip="10.0.0.1"))
    await queue.put(_make_cisco_raw(source_ip="10.0.0.2"))

    await worker.start()
    for _ in range(40):
        if worker.metrics.persisted_total >= 2:
            break
        await asyncio.sleep(0.02)
    report = await worker.stop()

    assert worker.metrics.persisted_total == 2
    assert worker.metrics.batches_committed_total == 1
    assert report.unpersisted_count == 0


@pytest.mark.asyncio
async def test_app_lifespan_starts_and_stops_batch_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient
    import app.main as main_mod

    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    monkeypatch.setenv("N42_ENABLE_BATCH_WRITER", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "postgresql://fake:fake@127.0.0.1:5432/n42")
    monkeypatch.setenv("N42_BATCH_SIZE", "5")
    monkeypatch.setenv("N42_BATCH_FLUSH_INTERVAL", "0.2")

    with TestClient(main_mod.app) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        assert hasattr(main_mod.app.state, "batch_writer")
        assert main_mod.app.state.batch_writer.is_running is True
    assert main_mod.app.state.batch_writer.is_running is False
