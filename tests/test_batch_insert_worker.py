"""Unit test cho BatchInsertWorker và TimescaleBatchEventStore (N42-31)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import socket
import time
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

import pytest

from app.models.raw_event import RawEvent
from app.store.batch_writer import map_alert_event_to_storage_v2
from app.store.correlation_events import project_pending_event
from app.workers.batch_insert import DEFAULT_DEAD_LETTER_FALLBACK_PATH, BatchInsertWorker, BatchWriterConfig


class FakeStorageV2Database:
    """Mô phỏng trạng thái DB Storage v2 trong bộ nhớ để kiểm tra giao dịch, mất kết nối và commit không rõ."""

    def __init__(self) -> None:
        self.devices: Dict[str, str] = {}
        self.raw_syslogs: Dict[str, Dict[str, Any]] = {}
        self.events: Dict[Tuple[str, datetime], Dict[str, Any]] = {}
        self.fail_on_commit_call: Optional[int] = None
        self.fail_after_commit_call: Optional[int] = None
        self.ambiguous_commit_on_call: Optional[int] = None
        self.commit_calls = 0
        self.rollback_calls = 0


class FakeCursor:
    def __init__(self, db: FakeStorageV2Database, conn: "FakeConnection") -> None:
        self.db = db
        self.conn = conn
        self._rows: List[Tuple[Any, ...]] = []
        self.rowcount: int = -1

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
        if normalized.startswith("SELECT raw_id::text, raw_payload,"):
            scope, limit = params[0], params[1]
            pending = [
                row
                for row in self.db.raw_syslogs.values()
                if row["correlation_scope"] == scope and row["parse_status"] == "pending"
            ]
            pending.sort(key=lambda r: (r["received_at"], r["raw_id"]))
            self._rows = []
            for row in pending[:limit]:
                meta = row["source_metadata"]
                if isinstance(meta, str):
                    meta = json.loads(meta)
                self._rows.append(
                    (
                        row["raw_id"],
                        row["raw_payload"],
                        meta.get("source_ip", "0.0.0.0"),
                        row["received_at"],
                        row["ingest_source"],
                    )
                )
            return
        if normalized.startswith("SELECT hostname, id::text FROM public.devices"):
            hostnames = params[0]
            self._rows = []
            for h in hostnames:
                did = self.conn.staged_devices.get(h) or self.db.devices.get(h)
                if did is not None:
                    self._rows.append((h, did))
            return
        if normalized.startswith("INSERT INTO public.raw_syslogs"):
            rid, raw_payload, received_at, ingest_source, scope, src_meta, proc_meta, parse_error = params
            existing = self.conn.staged_raw.get(rid) or self.db.raw_syslogs.get(rid)
            self._rows = []
            if existing is None:
                self.conn.staged_raw[rid] = {
                    "raw_id": rid,
                    "raw_payload": raw_payload,
                    "received_at": received_at,
                    "ingest_source": ingest_source,
                    "correlation_scope": scope,
                    "source_metadata": src_meta,
                    "processing_metadata": proc_meta,
                    "parse_status": "failed",
                    "parse_error": parse_error,
                    "event_id": None,
                    "event_received_at": None,
                }
                self._rows.append(("failed",))
            elif existing["parse_status"] == "pending":
                updated = dict(existing)
                updated["parse_status"] = "failed"
                updated["parse_error"] = parse_error
                self.conn.staged_raw[rid] = updated
                self._rows.append(("failed",))
            return
        raise AssertionError(f"Unexpected SQL in FakeCursor.execute: {normalized}")

    def execute_values_hook(self, sql: str, argslist: List[Tuple[Any, ...]]) -> None:
        normalized = " ".join(sql.split())
        if normalized.startswith("INSERT INTO public.devices"):
            for hostname, _meta in argslist:
                if hostname not in self.db.devices and hostname not in self.conn.staged_devices:
                    self.conn.staged_devices[hostname] = str(uuid4())
            return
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
                    "event_time": row[3],
                    "time_status": row[4],
                    "device_id": row[5],
                    "event_type": row[6],
                    "correlation_scope": row[7],
                    "normalization_status": row[8],
                    "correlation_status": row[9],
                    "attributes": json.loads(row[10]),
                    "source_metadata": json.loads(row[11]),
                    "source_ip": row[13],
                    "hostname": row[14],
                    "vendor": row[17],
                    "message": row[21],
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
            updated_count = 0
            for rid, parse_error in argslist:
                existing = self.conn.staged_raw.get(rid) or self.db.raw_syslogs.get(rid)
                if existing is None:
                    continue
                target = dict(existing)
                if target["parse_status"] == "pending":
                    target["parse_status"] = "failed"
                    target["parse_error"] = parse_error
                    self.conn.staged_raw[rid] = target
                    updated_count += 1
            self.rowcount = updated_count
            return

        raise AssertionError(f"Unexpected SQL in FakeCursor.execute_values: {normalized}")

    def fetchall(self) -> List[Tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        return self._rows[0] if self._rows else None


class FakeConnection:
    def __init__(self, db: FakeStorageV2Database) -> None:
        self.db = db
        self.autocommit = False
        self.closed = 0
        self.staged_devices: Dict[str, str] = {}
        self.staged_raw: Dict[str, Dict[str, Any]] = {}
        self.staged_events: Dict[Tuple[str, datetime], Dict[str, Any]] = {}

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.db, self)

    def commit(self) -> None:
        self.db.commit_calls += 1
        call_no = self.db.commit_calls
        if self.db.fail_on_commit_call == call_no or (
            self.db.fail_after_commit_call is not None and call_no > self.db.fail_after_commit_call
        ):
            raise ConnectionError("Simulated DB connection lost before commit")
        self.db.devices.update(self.staged_devices)
        self.db.raw_syslogs.update(self.staged_raw)
        self.db.events.update(self.staged_events)
        self.staged_devices.clear()
        self.staged_raw.clear()
        self.staged_events.clear()
        if self.db.ambiguous_commit_on_call == call_no:
            raise ConnectionError("Simulated ambiguous commit: DB committed but ACK lost")

    def rollback(self) -> None:
        self.db.rollback_calls += 1
        self.staged_devices.clear()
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
    with pytest.raises(ValueError):
        BatchWriterConfig(dsn="postgresql://u:p@localhost/n42", dead_letter_fallback_path="   ")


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

    monkeypatch.setattr(main_mod, "bootstrap_rules_from_environment", lambda: None)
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
        assert main_mod.app.state.batch_writer.config.dead_letter_fallback_path == DEFAULT_DEAD_LETTER_FALLBACK_PATH
    assert main_mod.app.state.batch_writer.is_running is False


def test_correlation_contract_fields_and_project_pending_event() -> None:
    from app.receiver.consumer import normalize_raw_event

    db = FakeStorageV2Database()
    conn = FakeConnection(db)
    from app.store.batch_writer import TimescaleBatchEventStore

    event = normalize_raw_event(_make_cisco_raw(source_ip="10.20.30.40", state="Down"))
    item = map_alert_event_to_storage_v2(event, ingest_source="udp", correlation_scope="live")
    assert item.event_row is not None
    assert item.event_row["event_type"] == "interface_state_change"
    assert item.event_row["attributes"]["interface_name"] == "TenGigE0/1/0/4"
    assert item.event_row["attributes"]["interface_state"] == "DOWN"
    assert "interface_layer" not in item.event_row["attributes"]
    assert item.event_row["source_metadata"]["normalization_schema_version"] == 1
    assert item.event_row["source_metadata"]["parser_revision"]

    store = TimescaleBatchEventStore()
    store.persist_batch(conn, [item])
    stored = dict(next(iter(db.events.values())))
    assert stored["device_id"] is not None
    stored["id"] = UUID(str(stored["id"]))
    stored["device_id"] = UUID(str(stored["device_id"]))
    projected = project_pending_event(stored)
    assert projected.event_type == "interface_state_change"
    assert projected.device_id is not None
    assert projected.fields["interface_name"] == "TenGigE0/1/0/4"
    assert projected.fields["interface_state"] == "DOWN"


def test_received_fallback_timestamp_maps_to_unknown_time_status() -> None:
    from app.models.alert_event import CiscoAlertEvent
    from app.store.batch_writer import TimescaleBatchEventStore

    now_utc = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    event = CiscoAlertEvent(
        received_at=now_utc,
        event_timestamp=now_utc,
        timestamp_inferred=True,
        timestamp_origin="RECEIVED_FALLBACK",
        source_ip="10.20.30.41",
        hostname="router1",
        facility=16,
        severity=3,
        vendor="cisco",
        program="ifmgr",
        mnemonic="PKT_INFRA-LINK-3-UPDOWN",
        category="link",
        message="Interface TenGigE0/1/0/4, changed state to Down",
        raw_payload="raw",
        parse_status="partial",
        interface="TenGigE0/1/0/4",
        state="DOWN",
    )

    item = map_alert_event_to_storage_v2(event, ingest_source="udp", correlation_scope="live")
    assert item.event_row is not None
    assert item.event_row["time_status"] == "unknown"
    assert item.event_row["event_time"] is None

    db = FakeStorageV2Database()
    conn = FakeConnection(db)
    TimescaleBatchEventStore().persist_batch(conn, [item])
    stored = dict(next(iter(db.events.values())))
    stored["id"] = UUID(str(stored["id"]))
    stored["device_id"] = UUID(str(stored["device_id"]))
    projected = project_pending_event(stored)
    assert projected.time_status == "unknown"
    assert projected.event_time is None


def test_app_lifespan_rejects_conflicting_udp_consumer_and_batch_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "bootstrap_rules_from_environment", lambda: None)
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_UDP_CONSUMER", "true")
    monkeypatch.setenv("N42_ENABLE_BATCH_WRITER", "true")
    monkeypatch.setenv("N42_BATCH_WRITER_SOURCE", "udp")
    monkeypatch.setenv("N42_DATABASE_DSN", "postgresql://fake:fake@127.0.0.1:5432/n42")

    with pytest.raises(ValueError, match="N42_ENABLE_UDP_CONSUMER"):
        with TestClient(main_mod.app):
            pass


def test_app_lifespan_udp_receiver_to_batch_writer_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient
    import app.main as main_mod
    import app.workers.batch_insert as bi

    monkeypatch.setattr(main_mod, "bootstrap_rules_from_environment", lambda: None)
    db = FakeStorageV2Database()
    monkeypatch.setattr(bi, "open_db_connection", lambda _dsn: FakeConnection(db))

    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_UDP_CONSUMER", "false")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    monkeypatch.setenv("N42_ENABLE_BATCH_WRITER", "true")
    monkeypatch.setenv("N42_BATCH_WRITER_SOURCE", "udp")
    monkeypatch.setenv("N42_DATABASE_DSN", "postgresql://fake:fake@127.0.0.1:5432/n42")
    monkeypatch.setenv("N42_BATCH_SIZE", "2")
    monkeypatch.setenv("N42_BATCH_FLUSH_INTERVAL", "0.05")

    msg1 = (
        b"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
        b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
    )
    msg2 = (
        b"LC/0/1/CPU0:Nov 13 09:06:45.832 +07: ifmgr[193]: "
        b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Up"
    )

    with TestClient(main_mod.app) as client:
        port = main_mod.app.state.syslog_receiver.bound_port
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(msg1, ("127.0.0.1", port))
            sock.sendto(msg2, ("127.0.0.1", port))

        deadline = time.monotonic() + 3.0
        writer = main_mod.app.state.batch_writer
        while time.monotonic() < deadline and writer.metrics.persisted_total < 2:
            time.sleep(0.02)
        assert client.get("/api/health").status_code == 200

    assert len(db.raw_syslogs) == 2
    assert len(db.events) == 2
    assert main_mod.app.state.batch_writer.metrics.persisted_total == 2


@pytest.mark.asyncio
async def test_worker_restart_recovers_pending_raw_after_tx1_only_commit() -> None:
    db = FakeStorageV2Database()
    # Mô phỏng sự cố: Tx1 đã commit raw_syslogs (pending), Tx2 và các lần thử trước khi restart đều thất bại
    db.fail_after_commit_call = 1

    queue1: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker1 = BatchInsertWorker(
        queue=queue1,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=2,
            flush_interval_seconds=0.05,
            max_retries=0,
            retry_backoff_seconds=0.0,
        ),
        connection_factory=lambda _dsn: FakeConnection(db),
    )
    await queue1.put(_make_cisco_raw(source_ip="10.1.1.1", state="Down"))
    await queue1.put(_make_cisco_raw(source_ip="10.1.1.2", state="Up"))
    await worker1.start()
    await asyncio.sleep(0.15)
    await worker1.stop()

    assert len(db.raw_syslogs) == 2
    assert len(db.events) == 0
    assert all(r["parse_status"] == "pending" for r in db.raw_syslogs.values())

    # Khởi động worker mới (restart) với DB đã phục hồi
    db.fail_after_commit_call = None
    queue2: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker2 = BatchInsertWorker(
        queue=queue2,
        config=BatchWriterConfig(dsn="postgresql://fake", batch_size=2, flush_interval_seconds=0.05),
        connection_factory=lambda _dsn: FakeConnection(db),
    )
    await worker2.start()
    for _ in range(40):
        if worker2.metrics.recovered_pending_total >= 2:
            break
        await asyncio.sleep(0.02)
    report = await worker2.stop()

    assert report.unpersisted_count == 0
    assert worker2.metrics.recovered_pending_total == 2
    assert worker2.metrics.persisted_total == 2
    assert len(db.events) == 2
    assert all(r["parse_status"] in ("success", "partial") for r in db.raw_syslogs.values())


@pytest.mark.asyncio
async def test_queue_full_backpressure_when_db_down_with_bounded_buffer() -> None:
    def failing_factory(_dsn: str) -> Any:
        raise ConnectionError("DB is down")

    queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=3)
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://down",
            batch_size=2,
            flush_interval_seconds=0.05,
            max_retries=0,
            retry_backoff_seconds=0.0,
            max_buffer_size=2,
        ),
        connection_factory=failing_factory,
    )
    await queue.put(_make_cisco_raw(source_ip="192.0.2.1"))
    await queue.put(_make_cisco_raw(source_ip="192.0.2.2"))
    await worker.start()
    await asyncio.sleep(0.12)

    # Bộ đệm RAM đã chạm ngưỡng max_buffer_size=2, worker ngừng rút queue nên queue đầy ở 3
    for idx in range(3):
        queue.put_nowait(_make_cisco_raw(source_ip=f"192.0.2.{10 + idx}"))
    assert queue.full() is True
    with pytest.raises(asyncio.QueueFull):
        queue.put_nowait(_make_cisco_raw(source_ip="192.0.2.99"))

    report = await worker.stop()
    assert worker.metrics.persisted_total == 0
    assert report.unpersisted_in_buffer_count == 2
    assert report.unpersisted_in_queue_count == 3
    assert report.unpersisted_count == 5
    assert worker.metrics.unpersisted_on_shutdown_total == 5
    assert worker.metrics.unpersisted_queue_on_shutdown_total == 3
    assert queue.qsize() == 3


@pytest.mark.asyncio
async def test_permanent_error_batch_not_retried_and_does_not_block_next_batch() -> None:
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()

    class PoisonThenHealthyStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            if any(it.event_row and it.event_row["source_ip"] == "10.0.1.1" for it in items):
                # Giả lập Tx1 đã lưu raw nhưng Tx2 gặp lỗi dữ liệu cố định
                for it in items:
                    db.raw_syslogs.setdefault(
                        str(it.raw_id),
                        {
                            "raw_id": str(it.raw_id),
                            "raw_payload": it.raw_row["raw_payload"],
                            "received_at": it.received_at,
                            "ingest_source": it.raw_row["ingest_source"],
                            "correlation_scope": it.raw_row["correlation_scope"],
                            "source_metadata": it.raw_row["source_metadata"],
                            "processing_metadata": {},
                            "parse_status": "pending",
                            "parse_error": None,
                            "event_id": None,
                            "event_received_at": None,
                        },
                    )
                raise ValueError("Simulated permanent constraint error")
            return super().persist_batch(conn, items)

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=2,
            flush_interval_seconds=0.05,
            max_retries=3,
            retry_backoff_seconds=0.01,
        ),
        store=PoisonThenHealthyStore(),
        connection_factory=lambda _dsn: FakeConnection(db),
    )
    await queue.put(_make_cisco_raw(source_ip="10.0.1.1"))
    await queue.put(_make_cisco_raw(source_ip="10.0.1.2"))
    await queue.put(_make_cisco_raw(source_ip="10.0.1.3"))
    await queue.put(_make_cisco_raw(source_ip="10.0.1.4"))

    await worker.start()
    for _ in range(40):
        if worker.metrics.persisted_total >= 2:
            break
        await asyncio.sleep(0.02)
    report = await worker.stop()

    assert report.unpersisted_count == 0
    assert worker.metrics.retried_batches_total == 0
    assert worker.metrics.batches_failed_total == 1
    assert worker.metrics.failed_events_total == 1
    assert worker.metrics.dead_letter_events_total == 1
    assert worker.metrics.persisted_total == 3
    assert len(db.events) == 3


@pytest.mark.asyncio
async def test_recover_pending_raw_drains_large_backlog_even_if_db_down_at_startup() -> None:
    db = FakeStorageV2Database()
    # Tạo 24 bản ghi raw_syslogs pending (> 10 lô với batch_size=2)
    for idx in range(24):
        rid = str(uuid4())
        db.raw_syslogs[rid] = {
            "raw_id": rid,
            "raw_payload": (
                "LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
                "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
            ),
            "received_at": datetime(2026, 12, 10, 12, 0, idx, tzinfo=timezone.utc),
            "ingest_source": "udp",
            "correlation_scope": "live",
            "source_metadata": {"source_ip": f"10.2.0.{idx + 1}"},
            "processing_metadata": {},
            "parse_status": "pending",
            "parse_error": None,
            "event_id": None,
            "event_received_at": None,
        }

    db_available = False

    def flaky_factory(_dsn: str) -> Any:
        if not db_available:
            raise ConnectionError("DB still starting up")
        return FakeConnection(db)

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(dsn="postgresql://fake", batch_size=2, flush_interval_seconds=0.03),
        connection_factory=flaky_factory,
    )
    await worker.start()
    await asyncio.sleep(0.08)
    assert worker.metrics.recovered_pending_total == 0

    # DB lên sau khi worker đã khởi động
    db_available = True
    for _ in range(80):
        if worker.metrics.recovered_pending_total >= 24:
            break
        await asyncio.sleep(0.02)
    report = await worker.stop()

    assert report.unpersisted_count == 0
    assert worker.metrics.recovered_pending_total == 24
    assert worker.metrics.persisted_total == 24
    assert len(db.events) == 24


@pytest.mark.asyncio
async def test_shutdown_with_pending_commit_respects_deadline_and_avoids_duplicate_write() -> None:
    import threading

    db = FakeStorageV2Database()
    commit_started = threading.Event()
    release_commit = threading.Event()

    class BlockingCommitConnection(FakeConnection):
        def commit(self) -> None:
            if self.db.commit_calls + 1 == 2:
                # Giữ COMMIT giao dịch 2 ở trạng thái đang chờ
                commit_started.set()
                release_commit.wait(timeout=5.0)
            super().commit()

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=2,
            flush_interval_seconds=0.05,
            shutdown_timeout_seconds=0.12,
        ),
        connection_factory=lambda _dsn: BlockingCommitConnection(db),
    )
    await queue.put(_make_cisco_raw(source_ip="10.3.0.1", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.3.0.2", state="Up"))

    await worker.start()
    assert await asyncio.to_thread(commit_started.wait, 2.0)
    # Thêm 1 bản tin nữa vào queue sau khi lô đầu đã đi vào COMMIT
    await queue.put(_make_cisco_raw(source_ip="10.3.0.3", state="Down"))

    started_stop = time.monotonic()
    report = await worker.stop()
    elapsed = time.monotonic() - started_stop

    try:
        assert elapsed < 0.5
        # Tx1 đã commit (1), Tx2 đang kẹt trong commit(), không phát sinh lượt ghi thứ hai
        assert db.commit_calls == 1
        assert worker.metrics.persisted_total == 0
        assert report.commit_unknown_count == 2
        assert len(report.commit_unknown_ids) == 2
        assert report.unpersisted_in_queue_count == 1
        assert report.unpersisted_in_buffer_count == 0
        assert report.unpersisted_count == 1
    finally:
        release_commit.set()
        await asyncio.sleep(0.05)
    assert db.commit_calls == 2


@pytest.mark.asyncio
async def test_operational_programming_error_keeps_data_pending() -> None:
    import psycopg2
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()

    class OperationalErrorStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            raise psycopg2.ProgrammingError("permission denied for table events")

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(dsn="postgresql://fake", batch_size=2, flush_interval_seconds=0.05),
        store=OperationalErrorStore(),
        connection_factory=lambda _dsn: FakeConnection(db),
    )
    await queue.put(_make_cisco_raw(source_ip="10.4.0.1"))
    await queue.put(_make_cisco_raw(source_ip="10.4.0.2"))

    await worker.start()
    await asyncio.sleep(0.12)
    report = await worker.stop()

    assert worker.metrics.persisted_total == 0
    assert worker.metrics.dead_letter_events_total == 0
    assert report.unpersisted_in_buffer_count == 2


@pytest.mark.asyncio
async def test_shutdown_blocks_during_final_flush_commit_respects_deadline_and_reports_commit_unknown() -> None:
    import threading

    db = FakeStorageV2Database()
    commit_started = threading.Event()
    release_commit = threading.Event()

    class BlockingFinalFlushConnection(FakeConnection):
        def commit(self) -> None:
            if self.db.commit_calls + 1 == 2:
                commit_started.set()
                release_commit.wait(timeout=5.0)
            super().commit()

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=5,
            flush_interval_seconds=5.0,
            shutdown_timeout_seconds=0.15,
        ),
        connection_factory=lambda _dsn: BlockingFinalFlushConnection(db),
    )
    await worker.start()
    await asyncio.sleep(0.02)
    assert worker.metrics.in_memory_pending == 0

    final_flush_entered = asyncio.Event()
    orig_final_flush = worker._drain_and_flush_on_shutdown

    async def _spy_final_flush(*, deadline: Optional[float] = None) -> int:
        final_flush_entered.set()
        await queue.put(_make_cisco_raw(source_ip="10.5.0.1", state="Down"))
        await queue.put(_make_cisco_raw(source_ip="10.5.0.2", state="Up"))
        return await orig_final_flush(deadline=deadline)

    worker._drain_and_flush_on_shutdown = _spy_final_flush  # type: ignore[method-assign]

    started_stop = time.monotonic()
    report = await worker.stop()
    elapsed = time.monotonic() - started_stop

    try:
        assert final_flush_entered.is_set()
        assert commit_started.is_set()
        assert elapsed < 0.5
        assert db.commit_calls == 1
        assert worker.metrics.persisted_total == 0
        assert report.commit_unknown_count == 2
        assert len(report.commit_unknown_ids) == 2
        assert report.unpersisted_count == 0
    finally:
        release_commit.set()
        await asyncio.sleep(0.05)
    assert db.commit_calls == 2


@pytest.mark.asyncio
async def test_mark_raw_failed_error_does_not_report_quarantined_early_and_recovers() -> None:
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()
    bad_rid = str(uuid4())
    good_rid = str(uuid4())
    t1 = datetime(2026, 12, 11, 5, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 11, 5, 0, 1, tzinfo=timezone.utc)
    msg_template = (
        "LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
    )
    db.raw_syslogs[bad_rid] = {
        "raw_id": bad_rid,
        "raw_payload": msg_template,
        "received_at": t1,
        "ingest_source": "udp",
        "correlation_scope": "live",
        "source_metadata": {"source_ip": "10.6.0.1"},
        "processing_metadata": {},
        "parse_status": "pending",
        "parse_error": None,
        "event_id": None,
        "event_received_at": None,
    }
    db.raw_syslogs[good_rid] = {
        "raw_id": good_rid,
        "raw_payload": msg_template,
        "received_at": t2,
        "ingest_source": "udp",
        "correlation_scope": "live",
        "source_metadata": {"source_ip": "10.6.0.2"},
        "processing_metadata": {},
        "parse_status": "pending",
        "parse_error": None,
        "event_id": None,
        "event_received_at": None,
    }

    fail_mark = True

    class FlakyMarkFailedStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            if any(str(it.raw_id) == bad_rid for it in items):
                raise ValueError("Simulated permanent Tx2 DataError on bad_rid")
            return super().persist_batch(conn, items)

        def mark_raw_syslogs_failed(self, conn: Any, failed_items: Any) -> int:
            if fail_mark:
                raise ConnectionError("Simulated DB disconnect during mark_raw_syslogs_failed")
            for raw_id, reason in failed_items:
                row = db.raw_syslogs[str(raw_id)]
                row["parse_status"] = "failed"
                row["parse_error"] = reason
            return len(failed_items)

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=2,
            flush_interval_seconds=0.04,
            max_retries=0,
            retry_backoff_seconds=0.0,
        ),
        store=FlakyMarkFailedStore(),
        connection_factory=lambda _dsn: FakeConnection(db),
    )
    await worker.start()
    await asyncio.sleep(0.1)

    # Khi mark_raw_syslogs_failed lỗi: không báo cách ly sớm, bad_rid vẫn pending trên DB
    assert worker.metrics.dead_letter_events_total == 0
    assert db.raw_syslogs[bad_rid]["parse_status"] == "pending"

    # DB phục hồi: bad_rid được đánh dấu failed kèm lý do, good_rid tạo đúng 1 event
    fail_mark = False
    for _ in range(40):
        if worker.metrics.dead_letter_events_total >= 1 and worker.metrics.persisted_total >= 1:
            break
        await asyncio.sleep(0.02)
    report = await worker.stop()

    assert report.unpersisted_count == 0
    assert worker.metrics.dead_letter_events_total == 1
    assert worker.metrics.persisted_total == 1
    assert db.raw_syslogs[bad_rid]["parse_status"] == "failed"
    assert "Simulated permanent Tx2 DataError" in db.raw_syslogs[bad_rid]["parse_error"]
    assert db.raw_syslogs[good_rid]["parse_status"] == "success"
    assert len(db.events) == 1


@pytest.mark.asyncio
async def test_mark_raw_failed_zero_rows_does_not_report_quarantined() -> None:
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()

    class AlwaysPermanentDataErrorStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            raise ValueError("Simulated permanent DataError before raw commit")

        def quarantine_raw_syslog(self, conn: Any, item: Any, reason: str) -> str:
            raise ConnectionError("Simulated DB disconnect during quarantine")

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
        ),
        store=AlwaysPermanentDataErrorStore(),
        connection_factory=lambda _dsn: FakeConnection(db),
    )
    await queue.put(_make_cisco_raw(source_ip="10.6.0.99", state="Down"))
    await worker.start()
    await asyncio.sleep(0.1)

    assert worker.metrics.dead_letter_events_total == 0
    assert worker.metrics.failed_events_total == 0
    assert worker.metrics.in_memory_pending == 1

    report = await worker.stop()
    assert report.unpersisted_in_buffer_count == 1
    assert worker.metrics.dead_letter_events_total == 0


@pytest.mark.asyncio
async def test_permanent_error_before_tx1_quarantines_and_unblocks_subsequent_valid_event() -> None:
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()

    class BadFirstRawBeforeTx1Store(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            if any((it.raw_row["source_metadata"] or {}).get("source_ip") == "10.6.0.88" for it in items):
                raise ValueError("Simulated permanent DataError before Tx1")
            return super().persist_batch(conn, items)

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
        ),
        store=BadFirstRawBeforeTx1Store(),
        connection_factory=lambda _dsn: FakeConnection(db),
    )

    await queue.put(_make_cisco_raw(source_ip="10.6.0.88", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.0.89", state="Up"))
    await worker.start()

    for _ in range(40):
        if worker.metrics.dead_letter_events_total >= 1 and worker.metrics.persisted_total >= 1:
            break
        await asyncio.sleep(0.02)

    report = await worker.stop()

    assert report.unpersisted_count == 0
    assert worker.metrics.dead_letter_events_total == 1
    assert worker.metrics.failed_events_total == 1
    assert worker.metrics.persisted_total == 1
    assert len(db.events) == 1
    saved_event = next(iter(db.events.values()))
    assert saved_event["source_ip"] == "10.6.0.89"

    assert len(worker.dead_letter_records) == 1
    dlq = worker.dead_letter_records[0]
    assert "Simulated permanent DataError before Tx1" in dlq.reason
    assert dlq.raw_payload
    assert dlq.storage == "db_raw_syslogs"

    failed_rows = [r for r in db.raw_syslogs.values() if r["parse_status"] == "failed"]
    assert len(failed_rows) == 1
    assert failed_rows[0]["raw_id"] == str(dlq.raw_id)
    assert "Simulated permanent DataError before Tx1" in failed_rows[0]["parse_error"]


@pytest.mark.asyncio
async def test_quarantine_fallback_to_ram_with_zero_tracked_locators_unblocks_valid_event() -> None:
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()

    class UnpersistableBadRawStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            if any((it.raw_row["source_metadata"] or {}).get("source_ip") == "10.6.0.88" for it in items):
                raise ValueError("Simulated permanent DataError before Tx1")
            return super().persist_batch(conn, items)

        def quarantine_raw_syslog(self, conn: Any, item: Any, reason: str) -> str:
            raise ValueError("Simulated permanent DataError during DB quarantine")

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
            max_tracked_locators=0,
        ),
        store=UnpersistableBadRawStore(),
        connection_factory=lambda _dsn: FakeConnection(db),
    )

    await queue.put(_make_cisco_raw(source_ip="10.6.0.88", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.0.89", state="Up"))
    await worker.start()

    for _ in range(40):
        if worker.metrics.unpersisted_dead_letter_total >= 1 and worker.metrics.persisted_total >= 1:
            break
        await asyncio.sleep(0.02)

    report = await worker.stop()

    assert worker.metrics.dead_letter_events_total == 0
    assert worker.metrics.failed_events_total == 0
    assert worker.metrics.unpersisted_dead_letter_total == 1
    assert worker.metrics.persisted_total == 1
    assert worker._isolation_evidence == {}

    assert len(worker.unpersisted_dead_letters) == 1
    dlq = worker.unpersisted_dead_letters[0]
    assert dlq.storage == "memory_unpersisted"
    assert "Simulated permanent DataError before Tx1" in dlq.reason
    assert dlq.raw_payload
    assert worker.get_dead_letter_record(dlq.raw_id) == dlq

    assert report.unpersisted_dead_letter_count == 1
    assert report.unpersisted_count == 1
    assert report.unpersisted_dead_letter_ids == ((None, str(dlq.raw_id)),)

    assert len(db.events) == 1
    saved_event = next(iter(db.events.values()))
    assert saved_event["source_ip"] == "10.6.0.89"


@pytest.mark.asyncio
async def test_quarantine_fallback_to_ram_when_dead_letter_deque_full_keeps_traceability_and_unblocks() -> None:
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()

    class MixedQuarantineStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            bad_ips = {"10.6.0.70", "10.6.0.71", "10.6.0.72"}
            if any((it.raw_row["source_metadata"] or {}).get("source_ip") in bad_ips for it in items):
                raise ValueError("Simulated permanent DataError before Tx1")
            return super().persist_batch(conn, items)

        def quarantine_raw_syslog(self, conn: Any, item: Any, reason: str) -> str:
            if (item.raw_row["source_metadata"] or {}).get("source_ip") == "10.6.0.71":
                raise ValueError("Simulated permanent DataError during DB quarantine")
            return super().quarantine_raw_syslog(conn, item, reason)

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
            max_tracked_locators=1,
        ),
        store=MixedQuarantineStore(),
        connection_factory=lambda _dsn: FakeConnection(db),
    )

    await queue.put(_make_cisco_raw(source_ip="10.6.0.70", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.0.71", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.0.72", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.0.73", state="Up"))
    await worker.start()

    for _ in range(50):
        if (
            worker.metrics.dead_letter_events_total >= 2
            and worker.metrics.unpersisted_dead_letter_total >= 1
            and worker.metrics.persisted_total >= 1
        ):
            break
        await asyncio.sleep(0.02)

    report = await worker.stop()

    assert worker.metrics.dead_letter_events_total == 2
    assert worker.metrics.failed_events_total == 2
    assert worker.metrics.unpersisted_dead_letter_total == 1
    assert worker.metrics.persisted_total == 1
    assert worker._isolation_evidence == {}

    assert len(worker.dead_letter_records) == 1
    assert len(worker.unpersisted_dead_letters) == 1
    ram_dlq = worker.unpersisted_dead_letters[0]
    assert ram_dlq.storage == "memory_unpersisted"
    assert "Simulated permanent DataError before Tx1" in ram_dlq.reason
    assert worker.get_dead_letter_record(ram_dlq.raw_id) == ram_dlq

    assert report.unpersisted_dead_letter_count == 1
    assert report.unpersisted_count == 1
    assert report.unpersisted_dead_letter_ids == ((None, str(ram_dlq.raw_id)),)

    assert len(db.events) == 1
    saved_event = next(iter(db.events.values()))
    assert saved_event["source_ip"] == "10.6.0.73"


@pytest.mark.asyncio
async def test_ram_quarantine_full_backpressure_and_drain_recovery_unblocks_valid_event() -> None:
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()

    class AlwaysFailQuarantineForBadStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            bad_ips = {"10.6.0.81", "10.6.0.82"}
            if any((it.raw_row["source_metadata"] or {}).get("source_ip") in bad_ips for it in items):
                raise ValueError("Simulated permanent DataError before Tx1")
            return super().persist_batch(conn, items)

        def quarantine_raw_syslog(self, conn: Any, item: Any, reason: str) -> str:
            raise ValueError("Simulated permanent DataError during DB quarantine")

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            max_buffer_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
        ),
        store=AlwaysFailQuarantineForBadStore(),
        connection_factory=lambda _dsn: FakeConnection(db),
    )

    await queue.put(_make_cisco_raw(source_ip="10.6.0.81", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.0.82", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.0.83", state="Up"))
    await worker.start()

    for _ in range(50):
        if worker.is_quarantine_full:
            break
        await asyncio.sleep(0.02)

    assert worker.is_quarantine_full is True
    assert worker.metrics.ram_quarantine_full is True
    assert worker.metrics.dead_letter_events_total == 0
    assert worker.metrics.failed_events_total == 0
    assert worker.metrics.unpersisted_dead_letter_total == 1
    assert worker.metrics.in_memory_pending == 1
    assert queue.qsize() == 1
    assert worker.metrics.persisted_total == 0

    first_rec = worker.unpersisted_dead_letters[0]
    assert worker.get_dead_letter_record(first_rec.raw_id) == first_rec

    # Lần lưu bằng chứng đầu tiên thất bại: raw vẫn truy xuất được và bộ đếm xác nhận giữ nguyên
    def _failing_evidence_save(_rec: Any) -> None:
        raise OSError("Simulated evidence storage failure")

    with pytest.raises(OSError, match="Simulated evidence storage failure"):
        worker.drain_unpersisted_dead_letters(_failing_evidence_save)

    assert worker.is_quarantine_full is True
    assert worker.metrics.acknowledged_unpersisted_dead_letter_total == 0
    assert worker.metrics.unpersisted_dead_letter_total == 1
    assert worker.get_dead_letter_record(first_rec.raw_id) == first_rec

    # Lần lưu thành công qua thu hồi 2 pha: giải phóng chỗ, worker chạy tiếp và ghi đúng 1 event hợp lệ
    saved_evidence: List[Tuple[UUID, str, str]] = []

    def _succeeding_evidence_save(rec: Any) -> None:
        saved_evidence.append((rec.raw_id, rec.raw_payload, rec.reason))

    drained = worker.drain_unpersisted_dead_letters(_succeeding_evidence_save)
    assert len(drained) == 1
    assert len(saved_evidence) == 1
    assert drained[0].raw_id == first_rec.raw_id
    assert drained[0].storage == "manual_acknowledged"
    assert drained[0].raw_payload
    assert "Simulated permanent DataError before Tx1" in drained[0].reason
    assert worker.get_dead_letter_record(first_rec.raw_id) == drained[0]

    for _ in range(50):
        if worker.metrics.persisted_total >= 1:
            break
        await asyncio.sleep(0.02)

    report = await worker.stop()

    assert worker.metrics.ram_quarantine_full is False
    assert worker.metrics.dead_letter_events_total == 0
    assert worker.metrics.acknowledged_unpersisted_dead_letter_total == 1
    assert worker.metrics.unpersisted_dead_letter_total == 1
    assert worker.metrics.persisted_total == 1
    assert len(db.events) == 1
    saved_event = next(iter(db.events.values()))
    assert saved_event["source_ip"] == "10.6.0.83"

    assert report.unpersisted_in_buffer_count == 0
    assert report.unpersisted_in_queue_count == 0
    assert report.unpersisted_dead_letter_count == 1
    assert report.unpersisted_count == 1
    assert len(worker.unpersisted_dead_letters) == 1
    assert "Simulated permanent DataError before Tx1" in worker.unpersisted_dead_letters[0].reason


@pytest.mark.asyncio
async def test_ram_quarantine_full_recovers_to_db_and_unblocks_valid_event() -> None:
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()
    allow_db_quarantine = False

    class RecoverableQuarantineStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            bad_ips = {"10.6.0.91", "10.6.0.92"}
            if any((it.raw_row["source_metadata"] or {}).get("source_ip") in bad_ips for it in items):
                raise ValueError("Simulated permanent DataError before Tx1")
            return super().persist_batch(conn, items)

        def quarantine_raw_syslog(self, conn: Any, item: Any, reason: str) -> str:
            if not allow_db_quarantine:
                raise ValueError("Simulated temporary permanent-typed DB quarantine block")
            return super().quarantine_raw_syslog(conn, item, reason)

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            max_buffer_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
        ),
        store=RecoverableQuarantineStore(),
        connection_factory=lambda _dsn: FakeConnection(db),
    )

    await queue.put(_make_cisco_raw(source_ip="10.6.0.91", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.0.92", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.0.93", state="Up"))
    await worker.start()

    for _ in range(50):
        if worker.is_quarantine_full:
            break
        await asyncio.sleep(0.02)

    assert worker.is_quarantine_full is True
    assert worker.metrics.dead_letter_events_total == 0
    assert worker.metrics.unpersisted_dead_letter_total == 1
    assert worker.metrics.in_memory_pending == 1

    allow_db_quarantine = True
    for _ in range(50):
        if worker.metrics.dead_letter_events_total >= 2 and worker.metrics.persisted_total >= 1:
            break
        await asyncio.sleep(0.02)

    report = await worker.stop()

    assert worker.metrics.ram_quarantine_full is False
    assert worker.metrics.dead_letter_events_total == 2
    assert worker.metrics.failed_events_total == 2
    assert worker.metrics.unpersisted_dead_letter_total == 0
    assert worker.metrics.persisted_total == 1
    assert report.unpersisted_count == 0
    assert len(db.events) == 1
    saved_event = next(iter(db.events.values()))
    assert saved_event["source_ip"] == "10.6.0.93"
    failed_rows = [r for r in db.raw_syslogs.values() if r["parse_status"] == "failed"]
    assert len(failed_rows) == 2


def test_app_lifespan_ram_quarantine_full_jsonl_sink_failure_then_recovery_unblocks_valid_event(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from fastapi.testclient import TestClient
    import app.main as main_mod
    from app.store.batch_writer import TimescaleBatchEventStore
    import app.workers.batch_insert as bi

    monkeypatch.setattr(main_mod, "bootstrap_rules_from_environment", lambda: None)
    db = FakeStorageV2Database()

    class AlwaysFailQuarantineForBadStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            bad_ips = {"10.6.1.1", "10.6.1.2"}
            if any((it.raw_row["source_metadata"] or {}).get("source_ip") in bad_ips for it in items):
                raise ValueError("Simulated permanent DataError before Tx1")
            return super().persist_batch(conn, items)

        def quarantine_raw_syslog(self, conn: Any, item: Any, reason: str) -> str:
            raise ValueError("Simulated permanent DataError during DB quarantine")

    blocker = tmp_path / "dlq_slot"
    blocker.write_text("block directory creation", encoding="utf-8")
    dlq_path = blocker / "dead_letters.jsonl"

    monkeypatch.setattr(bi, "open_db_connection", lambda _dsn: FakeConnection(db))
    monkeypatch.setattr(bi, "TimescaleBatchEventStore", AlwaysFailQuarantineForBadStore)

    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_UDP_CONSUMER", "false")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    monkeypatch.setenv("N42_ENABLE_BATCH_WRITER", "true")
    monkeypatch.setenv("N42_BATCH_WRITER_SOURCE", "udp")
    monkeypatch.setenv("N42_DATABASE_DSN", "postgresql://fake:fake@127.0.0.1:5432/n42")
    monkeypatch.setenv("N42_BATCH_SIZE", "1")
    monkeypatch.setenv("N42_BATCH_MAX_BUFFER_SIZE", "1")
    monkeypatch.setenv("N42_BATCH_FLUSH_INTERVAL", "0.03")
    monkeypatch.setenv("N42_BATCH_MAX_RETRIES", "0")
    monkeypatch.setenv("N42_BATCH_RETRY_BACKOFF", "0")
    monkeypatch.setenv("N42_BATCH_DEAD_LETTER_FALLBACK_PATH", str(dlq_path))

    with TestClient(main_mod.app):
        writer = main_mod.app.state.batch_writer
        assert writer.config.dead_letter_fallback_path == str(dlq_path)

        writer.queue.put_nowait(_make_cisco_raw(source_ip="10.6.1.1", state="Down"))
        writer.queue.put_nowait(_make_cisco_raw(source_ip="10.6.1.2", state="Down"))
        writer.queue.put_nowait(_make_cisco_raw(source_ip="10.6.1.3", state="Up"))

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not writer.is_quarantine_full:
            time.sleep(0.02)

        assert writer.is_quarantine_full is True
        assert writer.metrics.acknowledged_unpersisted_dead_letter_total == 0
        assert writer.metrics.unpersisted_dead_letter_total == 1
        assert writer.metrics.persisted_total == 0
        assert writer.queue.qsize() == 1
        first_rec = writer.unpersisted_dead_letters[0]
        assert writer.get_dead_letter_record(first_rec.raw_id) == first_rec

        # Mở đường ghi sink bền vững: worker tự lưu JSONL, giải phóng chỗ và xử lý bản tin hợp lệ
        blocker.unlink()

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and (
            writer.metrics.acknowledged_unpersisted_dead_letter_total < 2 or writer.metrics.persisted_total < 1
        ):
            time.sleep(0.02)

    assert writer.metrics.ram_quarantine_full is False
    assert writer.metrics.acknowledged_unpersisted_dead_letter_total == 2
    assert writer.metrics.unpersisted_dead_letter_total == 0
    assert writer.metrics.persisted_total == 1
    assert len(db.events) == 1
    saved_event = next(iter(db.events.values()))
    assert saved_event["source_ip"] == "10.6.1.3"

    assert dlq_path.exists()
    lines = [json.loads(line) for line in dlq_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert {entry["source_metadata"]["source_ip"] for entry in lines} == {"10.6.1.1", "10.6.1.2"}
    assert all("Simulated permanent DataError before Tx1" in entry["reason"] for entry in lines)
    assert all(entry["storage"] == "file_jsonl" for entry in lines)


@pytest.mark.asyncio
async def test_shutdown_during_dead_letter_recovery_commit_unknown_and_reconcile_commit() -> None:
    import threading
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()
    allow_db_quarantine = False
    commit_started = threading.Event()
    release_commit = threading.Event()

    class BlockingRecoveryQuarantineStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            bad_ips = {"10.6.2.1", "10.6.2.2"}
            if any((it.raw_row["source_metadata"] or {}).get("source_ip") in bad_ips for it in items):
                raise ValueError("Simulated permanent DataError before Tx1")
            return super().persist_batch(conn, items)

        def quarantine_raw_syslog(self, conn: Any, item: Any, reason: str) -> str:
            if not allow_db_quarantine:
                raise ValueError("Simulated temporary DB quarantine block")
            return super().quarantine_raw_syslog(conn, item, reason)

    class BlockingRecoveryCommitConnection(FakeConnection):
        def commit(self) -> None:
            if any(row.get("parse_status") == "failed" for row in self.staged_raw.values()):
                commit_started.set()
                release_commit.wait(timeout=5.0)
            super().commit()

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            max_buffer_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
            shutdown_timeout_seconds=0.12,
        ),
        store=BlockingRecoveryQuarantineStore(),
        connection_factory=lambda _dsn: BlockingRecoveryCommitConnection(db),
    )

    await queue.put(_make_cisco_raw(source_ip="10.6.2.1", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.2.2", state="Down"))
    await queue.put(_make_cisco_raw(source_ip="10.6.2.3", state="Up"))
    await worker.start()

    for _ in range(50):
        if worker.is_quarantine_full:
            break
        await asyncio.sleep(0.02)

    assert worker.is_quarantine_full is True
    target_raw_id = worker.unpersisted_dead_letters[0].raw_id

    allow_db_quarantine = True
    assert await asyncio.to_thread(commit_started.wait, 2.0)

    started_stop = time.monotonic()
    report = await worker.stop()
    elapsed = time.monotonic() - started_stop

    try:
        assert elapsed < 0.5
        assert report.commit_unknown_count == 1
        assert len(report.commit_unknown_ids) == 1
        assert report.commit_unknown_ids[0][1] == str(target_raw_id)
        # Không đếm trùng raw_id đang chờ COMMIT vào nhóm giữ tạm trong RAM
        assert report.unpersisted_dead_letter_count == 0
        assert report.unpersisted_dead_letter_ids == ()
        assert report.unpersisted_in_buffer_count == 1
        assert report.unpersisted_in_queue_count == 1
        assert report.unpersisted_count == 2
        assert worker.metrics.dead_letter_events_total == 0

        # Gọi đối soát khi COMMIT cũ vẫn đang treo: không được kết luận rolled_back sớm
        outcomes_while_hanging = await worker.reconcile_commit_unknown([target_raw_id])
        assert outcomes_while_hanging == {target_raw_id: "commit_unknown"}
        outcomes_bounded_wait = await worker.reconcile_commit_unknown([target_raw_id], wait_timeout=0.02)
        assert outcomes_bounded_wait == {target_raw_id: "commit_unknown"}
        assert str(target_raw_id) not in db.raw_syslogs
        assert worker.metrics.dead_letter_events_total == 0
        assert worker.get_dead_letter_record(target_raw_id) is not None
    finally:
        release_commit.set()
        await asyncio.sleep(0.05)

    outcomes = await worker.reconcile_commit_unknown([target_raw_id])
    assert outcomes == {target_raw_id: "failed"}
    assert worker.metrics.dead_letter_events_total == 1
    assert worker.metrics.failed_events_total == 1
    assert worker.metrics.unpersisted_dead_letter_total == 0
    assert target_raw_id not in worker._unpersisted_dead_letters
    assert db.raw_syslogs[str(target_raw_id)]["parse_status"] == "failed"

    # Đối soát lại lần 2 phải idempotent, chỉ xác nhận cách ly đúng một lần
    outcomes_repeat = await worker.reconcile_commit_unknown([target_raw_id])
    assert outcomes_repeat == {target_raw_id: "failed"}
    assert worker.metrics.dead_letter_events_total == 1
    assert worker.metrics.failed_events_total == 1


@pytest.mark.asyncio
async def test_shutdown_during_dead_letter_recovery_commit_unknown_and_reconcile_rollback() -> None:
    import threading
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()
    allow_db_quarantine = False
    commit_started = threading.Event()
    release_commit = threading.Event()

    class BlockingRecoveryQuarantineStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            if any((it.raw_row["source_metadata"] or {}).get("source_ip") == "10.6.3.1" for it in items):
                raise ValueError("Simulated permanent DataError before Tx1")
            return super().persist_batch(conn, items)

        def quarantine_raw_syslog(self, conn: Any, item: Any, reason: str) -> str:
            if not allow_db_quarantine:
                raise ValueError("Simulated temporary DB quarantine block")
            return super().quarantine_raw_syslog(conn, item, reason)

    class RollbackRecoveryCommitConnection(FakeConnection):
        def commit(self) -> None:
            if any(row.get("parse_status") == "failed" for row in self.staged_raw.values()):
                commit_started.set()
                release_commit.wait(timeout=5.0)
                self.rollback()
                raise ConnectionError("Simulated rollback on late recovery commit")
            super().commit()

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            max_buffer_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
            shutdown_timeout_seconds=0.12,
        ),
        store=BlockingRecoveryQuarantineStore(),
        connection_factory=lambda _dsn: RollbackRecoveryCommitConnection(db),
    )

    await queue.put(_make_cisco_raw(source_ip="10.6.3.1", state="Down"))
    await worker.start()

    for _ in range(50):
        if worker.metrics.unpersisted_dead_letter_total == 1:
            break
        await asyncio.sleep(0.02)

    target_raw_id = worker.unpersisted_dead_letters[0].raw_id
    allow_db_quarantine = True
    assert await asyncio.to_thread(commit_started.wait, 2.0)

    started_stop = time.monotonic()
    report = await worker.stop()
    elapsed = time.monotonic() - started_stop

    try:
        assert elapsed < 0.5
        assert report.commit_unknown_count == 1
        assert report.commit_unknown_ids[0][1] == str(target_raw_id)
        assert report.unpersisted_dead_letter_count == 0
        assert report.unpersisted_count == 0

        # Trước khi lượt COMMIT kết thúc/rollback, đối soát phải giữ trạng thái commit_unknown
        outcomes_while_hanging = await worker.reconcile_commit_unknown([target_raw_id])
        assert outcomes_while_hanging == {target_raw_id: "commit_unknown"}
    finally:
        release_commit.set()
        await asyncio.sleep(0.05)

    outcomes = await worker.reconcile_commit_unknown([target_raw_id])
    assert outcomes == {target_raw_id: "rolled_back"}
    assert worker.metrics.dead_letter_events_total == 0
    assert worker.metrics.unpersisted_dead_letter_total == 1
    rec = worker.get_dead_letter_record(target_raw_id)
    assert rec is not None
    assert str(target_raw_id) not in db.raw_syslogs

    # Raw vẫn truy xuất được trong RAM để thu hồi / xử lý tiếp sau khi xác nhận rollback
    saved: List[UUID] = []
    drained = worker.drain_unpersisted_dead_letters(lambda r: saved.append(r.raw_id) is None, [target_raw_id])
    assert len(drained) == 1
    assert saved == [target_raw_id]
    assert worker.metrics.acknowledged_unpersisted_dead_letter_total == 1
    assert worker.metrics.unpersisted_dead_letter_total == 0


@pytest.mark.asyncio
async def test_shutdown_during_dead_letter_recovery_commits_within_deadline_updates_report() -> None:
    import threading
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()
    allow_db_quarantine = False
    commit_started = threading.Event()
    release_commit = threading.Event()

    class RecoverableStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            if any((it.raw_row["source_metadata"] or {}).get("source_ip") == "10.6.4.1" for it in items):
                raise ValueError("Simulated permanent DataError before Tx1")
            return super().persist_batch(conn, items)

        def quarantine_raw_syslog(self, conn: Any, item: Any, reason: str) -> str:
            if not allow_db_quarantine:
                raise ValueError("Simulated temporary DB quarantine block")
            return super().quarantine_raw_syslog(conn, item, reason)

    class TimelyRecoveryCommitConnection(FakeConnection):
        def commit(self) -> None:
            if any(row.get("parse_status") == "failed" for row in self.staged_raw.values()):
                commit_started.set()
                release_commit.wait(timeout=5.0)
            super().commit()

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            max_buffer_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
            shutdown_timeout_seconds=0.8,
        ),
        store=RecoverableStore(),
        connection_factory=lambda _dsn: TimelyRecoveryCommitConnection(db),
    )

    await queue.put(_make_cisco_raw(source_ip="10.6.4.1", state="Down"))
    await worker.start()

    for _ in range(50):
        if worker.metrics.unpersisted_dead_letter_total == 1:
            break
        await asyncio.sleep(0.02)

    target_raw_id = worker.unpersisted_dead_letters[0].raw_id
    allow_db_quarantine = True
    assert await asyncio.to_thread(commit_started.wait, 2.0)

    async def _release_soon() -> None:
        await asyncio.sleep(0.06)
        release_commit.set()

    releaser = asyncio.create_task(_release_soon())
    report = await worker.stop()
    await releaser

    assert report.commit_unknown_count == 0
    assert report.commit_unknown_ids == ()
    assert report.unpersisted_dead_letter_count == 0
    assert report.unpersisted_count == 0
    assert worker.metrics.dead_letter_events_total == 1
    assert worker.metrics.failed_events_total == 1
    assert worker.metrics.unpersisted_dead_letter_total == 0
    assert db.raw_syslogs[str(target_raw_id)]["parse_status"] == "failed"


@pytest.mark.asyncio
async def test_shutdown_applies_recovery_future_finishing_during_stop_wait() -> None:
    import threading
    from app.store.batch_writer import TimescaleBatchEventStore

    db = FakeStorageV2Database()
    allow_db_quarantine = False
    commit_started = threading.Event()
    release_commit = threading.Event()

    class RecoverableStore(TimescaleBatchEventStore):
        def persist_batch(self, conn: Any, items: Any) -> Any:
            if any((it.raw_row["source_metadata"] or {}).get("source_ip") == "10.6.5.1" for it in items):
                raise ValueError("Simulated permanent DataError before Tx1")
            return super().persist_batch(conn, items)

        def quarantine_raw_syslog(self, conn: Any, item: Any, reason: str) -> str:
            if not allow_db_quarantine:
                raise ValueError("Simulated temporary DB quarantine block")
            return super().quarantine_raw_syslog(conn, item, reason)

    class TimelyRecoveryCommitConnection(FakeConnection):
        def commit(self) -> None:
            if any(row.get("parse_status") == "failed" for row in self.staged_raw.values()):
                commit_started.set()
                release_commit.wait(timeout=5.0)
            super().commit()

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            max_buffer_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
            shutdown_timeout_seconds=0.8,
        ),
        store=RecoverableStore(),
        connection_factory=lambda _dsn: TimelyRecoveryCommitConnection(db),
    )

    await queue.put(_make_cisco_raw(source_ip="10.6.5.1", state="Down"))
    await worker.start()

    for _ in range(50):
        if worker.metrics.unpersisted_dead_letter_total == 1:
            break
        await asyncio.sleep(0.02)

    target_raw_id = worker.unpersisted_dead_letters[0].raw_id
    allow_db_quarantine = True
    assert await asyncio.to_thread(commit_started.wait, 2.0)

    # Mô phỏng trường hợp task nền đã bị hủy ngay trước khi thread phục hồi hoàn tất kịp deadline
    assert worker._task is not None
    worker._task.cancel()
    try:
        await worker._task
    except asyncio.CancelledError:
        pass
    worker._task = None
    assert worker._inflight_future is not None

    async def _release_soon() -> None:
        await asyncio.sleep(0.05)
        release_commit.set()

    releaser = asyncio.create_task(_release_soon())
    report = await worker.stop()
    await releaser

    assert report.commit_unknown_count == 0
    assert report.unpersisted_dead_letter_count == 0
    assert report.unpersisted_count == 0
    assert worker.metrics.dead_letter_events_total == 1
    assert worker.metrics.failed_events_total == 1
    assert db.raw_syslogs[str(target_raw_id)]["parse_status"] == "failed"


@pytest.mark.asyncio
async def test_reconcile_commit_unknown_bounded_wait_and_normal_batch_idempotency() -> None:
    import threading

    db = FakeStorageV2Database()
    commit_started = threading.Event()
    release_commit = threading.Event()

    class BlockingTx2Connection(FakeConnection):
        def commit(self) -> None:
            if self.db.commit_calls + 1 == 2:
                commit_started.set()
                release_commit.wait(timeout=5.0)
            super().commit()

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn="postgresql://fake",
            batch_size=1,
            flush_interval_seconds=0.03,
            max_retries=0,
            retry_backoff_seconds=0.0,
            shutdown_timeout_seconds=0.12,
        ),
        connection_factory=lambda _dsn: BlockingTx2Connection(db),
    )

    await queue.put(_make_cisco_raw(source_ip="10.6.6.1", state="Down"))
    await worker.start()
    assert await asyncio.to_thread(commit_started.wait, 2.0)

    report = await worker.stop()
    assert report.commit_unknown_count == 1
    target_raw_id = UUID(report.commit_unknown_ids[0][1])

    # Khi COMMIT vẫn đang chạy, wait_timeout=0 trả ngay commit_unknown
    assert await worker.reconcile_commit_unknown() == {target_raw_id: "commit_unknown"}

    async def _release_soon() -> None:
        await asyncio.sleep(0.05)
        release_commit.set()

    releaser = asyncio.create_task(_release_soon())
    try:
        outcomes = await worker.reconcile_commit_unknown(wait_timeout=1.5)
    finally:
        await releaser

    assert outcomes == {target_raw_id: "success"}
    assert worker.metrics.persisted_total == 1
    assert worker.metrics.batches_committed_total == 1
    assert len(db.events) == 1

    # Gọi đối soát lặp lại phải idempotent, không cộng dồn bộ đếm
    assert await worker.reconcile_commit_unknown([target_raw_id]) == {target_raw_id: "success"}
    assert worker.metrics.persisted_total == 1
    assert worker.metrics.batches_committed_total == 1
