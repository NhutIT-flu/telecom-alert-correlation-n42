"""Kiểm thử tích hợp toàn vẹn dữ liệu khi DB gián đoạn và phục hồi (N42-55).

Tập trung vào đường ghi Storage v2 của BE2:
- NormalizationRuntime + NormalizationStore: degraded khi mất DB, phục hồi,
  rollback/commit-unknown trên finalize, hàng đợi đầy (QueueFull), shutdown_uncommitted,
  phục hồi raw_syslogs pending và đối soát từng ID theo manifest cố định.
- BatchInsertWorker (N42-31): ngắt DB / rollback khi đang ghi lô, mất phản hồi sau COMMIT
  (commit-unknown), hàng đợi đầy khi DB gián đoạn & dừng tiến trình RAM, phục hồi
  raw_syslogs pending theo correlation_scope.
- TC-INT-003: luồng UDP -> NormalizationRuntime -> TimescaleDB -> restart app -> REST API.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import secrets
import socket
import subprocess
import time
from typing import Any, Optional
import uuid

from fastapi.testclient import TestClient
import psycopg2
from psycopg2.extras import RealDictCursor, register_uuid
import pytest

from app.main import create_app
from app.models.raw_event import RawEvent
from app.pipeline.contracts import IngressEnvelope
from app.pipeline.runtime import NormalizationRuntime
from app.store.normalization import NormalizationStore
from app.workers.batch_insert import BatchInsertWorker, BatchWriterConfig
from tests.test_batch_insert_timescaledb_integration import timescaledb_dsn as _timescaledb_dsn
from tests.test_timescaledb_integration import docker_available

pytestmark = pytest.mark.skipif(not docker_available(), reason="Requires Docker Engine")

T0 = datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def db_dsn():
    yield from _timescaledb_dsn.__wrapped__()


def _cisco_raw_event(index: int, *, state: str = "Down", marker: Optional[str] = None) -> RawEvent:
    ts = T0 + timedelta(seconds=index)
    suffix = f" [{marker}]" if marker else f" [seq={index:04d}]"
    payload = (
        f"LC/0/1/CPU0:Dec 22 10:00:{index:02d}.100 +00: ifmgr[193]: "
        f"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/{index % 16}, "
        f"changed state to {state}{suffix}"
    ).encode("utf-8")
    return RawEvent(
        payload=payload,
        source_ip=f"192.0.2.{10 + (index % 200)}",
        received_at=ts,
        channel="udp",
    )


class _FaultyCursorProxy:
    def __init__(self, real_cursor: Any, wrapper: "_FaultyConnectionProxy") -> None:
        self._cur = real_cursor
        self._wrapper = wrapper

    def execute(self, query: Any, vars: Any = None) -> Any:  # noqa: A002
        if self._wrapper.fail_on_events_insert and "INSERT INTO public.events" in str(query):
            self._wrapper.fail_on_events_insert = False
            raise psycopg2.OperationalError("simulated DB outage during batch insert")
        return self._cur.execute(query, vars)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cur, name)

    def __enter__(self) -> "_FaultyCursorProxy":
        self._cur.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return self._cur.__exit__(exc_type, exc, tb)


class _FaultyConnectionProxy:
    """Bọc connection psycopg2 thật để tiêm lỗi ngắt kết nối hoặc mất phản hồi sau COMMIT."""

    def __init__(
        self,
        real_conn: Any,
        *,
        fail_on_events_insert: bool = False,
        fail_after_tx2_commit: bool = False,
        always_fail_on_query: bool = False,
    ) -> None:
        self._conn = real_conn
        self.fail_on_events_insert = fail_on_events_insert
        self.fail_after_tx2_commit = fail_after_tx2_commit
        self.always_fail_on_query = always_fail_on_query
        self._commit_count = 0

    def cursor(self, *args: Any, **kwargs: Any) -> Any:
        if self.always_fail_on_query:
            raise psycopg2.OperationalError("simulated DB outage")
        return _FaultyCursorProxy(self._conn.cursor(*args, **kwargs), self)

    def commit(self) -> None:
        self._conn.commit()
        self._commit_count += 1
        if self.fail_after_tx2_commit and self._commit_count == 2:
            self.fail_after_tx2_commit = False
            raise psycopg2.OperationalError("lost connection immediately after COMMIT")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def _fetch_integrity_snapshot(dsn: str, *, scope: str = "live") -> dict[str, Any]:
    with psycopg2.connect(dsn) as conn:
        register_uuid(conn_or_curs=conn)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT raw_id, received_at, raw_payload, parse_status,
                       event_id, event_received_at, correlation_scope
                FROM public.raw_syslogs
                WHERE correlation_scope = %s
                ORDER BY received_at ASC, raw_id ASC;
                """,
                (scope,),
            )
            raw_rows = list(cur.fetchall())

            cur.execute(
                """
                SELECT id, received_at, creator_raw_id, correlation_scope
                FROM public.events
                WHERE correlation_scope = %s
                ORDER BY received_at ASC, id ASC;
                """,
                (scope,),
            )
            event_rows = list(cur.fetchall())

    return {"raw_rows": raw_rows, "event_rows": event_rows}


def _assert_manifest_reconciled(
    snap: dict[str, Any],
    *,
    scope: str,
    expected_items: list[tuple[Optional[uuid.UUID], RawEvent]],
    require_event_id_match_raw_id: bool = False,
) -> None:
    """Đối soát từng bản tin trong manifest với raw_syslogs và events (không mất, không trùng)."""
    raw_rows = snap["raw_rows"]
    event_rows = snap["event_rows"]
    assert len(raw_rows) == len(expected_items)
    assert len(event_rows) == len(expected_items)

    raw_by_id = {row["raw_id"]: row for row in raw_rows}
    raw_by_payload = {row["raw_payload"]: row for row in raw_rows}
    event_by_creator = {row["creator_raw_id"]: row for row in event_rows}
    assert len(raw_by_id) == len(expected_items)
    assert len(event_by_creator) == len(expected_items)

    for expected_id, raw_ev in expected_items:
        payload_text = raw_ev.payload.decode("utf-8")
        if expected_id is not None:
            assert expected_id in raw_by_id
            raw_row = raw_by_id[expected_id]
        else:
            assert payload_text in raw_by_payload
            raw_row = raw_by_payload[payload_text]

        actual_raw_id = raw_row["raw_id"]
        assert raw_row["received_at"] == raw_ev.received_at
        assert raw_row["raw_payload"] == payload_text
        assert raw_row["correlation_scope"] == scope
        assert raw_row["parse_status"] in ("success", "partial")

        ev_row = event_by_creator[actual_raw_id]
        if expected_id is not None and require_event_id_match_raw_id:
            assert ev_row["id"] == expected_id
        assert ev_row["received_at"] == raw_ev.received_at
        assert ev_row["correlation_scope"] == scope
        assert raw_row["event_id"] == ev_row["id"]
        assert raw_row["event_received_at"] == ev_row["received_at"]


@pytest.mark.asyncio
async def test_n42_55_batch_worker_outage_rollback_and_recovery_reconciles_ids(
    db_dsn: str,
) -> None:
    """Ngắt kết nối DB khi đang ghi lô (rollback), phục hồi kết nối và đối soát từng ID."""
    attempt_counter = {"count": 0}

    def conn_factory(dsn: str) -> Any:
        attempt_counter["count"] += 1
        real_conn = psycopg2.connect(dsn)
        register_uuid(conn_or_curs=real_conn)
        if attempt_counter["count"] == 1:
            return _FaultyConnectionProxy(real_conn, fail_on_events_insert=True)
        return real_conn

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn=db_dsn,
            batch_size=3,
            flush_interval_seconds=0.1,
            max_retries=2,
            retry_backoff_seconds=0.05,
            correlation_scope="live",
        ),
        connection_factory=conn_factory,
    )

    manifest: list[tuple[Optional[uuid.UUID], RawEvent]] = []
    for idx in range(6):
        ev = _cisco_raw_event(idx, state="Down" if idx % 2 == 0 else "Up")
        manifest.append((None, ev))
        await queue.put(ev)

    await worker.start()
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and worker.metrics.persisted_total < len(manifest):
        await asyncio.sleep(0.05)
    report = await worker.stop()

    assert attempt_counter["count"] >= 2
    assert report.unpersisted_count == 0
    assert worker.metrics.persisted_total == len(manifest)
    assert worker.metrics.failed_events_total == 0

    snap = _fetch_integrity_snapshot(db_dsn, scope="live")
    _assert_manifest_reconciled(
        snap,
        scope="live",
        expected_items=manifest,
        require_event_id_match_raw_id=True,
    )


@pytest.mark.asyncio
async def test_n42_55_commit_unknown_after_commit_reconciles_without_duplicates(
    db_dsn: str,
) -> None:
    """Mất phản hồi ngay sau COMMIT (commit-unknown) phải đối soát ID, không tạo bản ghi trùng."""
    attempt_counter = {"count": 0}

    def conn_factory(dsn: str) -> Any:
        attempt_counter["count"] += 1
        real_conn = psycopg2.connect(dsn)
        register_uuid(conn_or_curs=real_conn)
        if attempt_counter["count"] == 1:
            return _FaultyConnectionProxy(real_conn, fail_after_tx2_commit=True)
        return real_conn

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn=db_dsn,
            batch_size=2,
            flush_interval_seconds=0.1,
            max_retries=2,
            retry_backoff_seconds=0.05,
            correlation_scope="live",
        ),
        connection_factory=conn_factory,
    )

    events = [_cisco_raw_event(0, state="Down"), _cisco_raw_event(1, state="Up")]
    manifest: list[tuple[Optional[uuid.UUID], RawEvent]] = [(None, ev) for ev in events]
    for ev in events:
        await queue.put(ev)

    await worker.start()
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and (
        worker.metrics.persisted_total < 2 or worker.metrics.reconciled_duplicates_total < 1
    ):
        await asyncio.sleep(0.05)
    report = await worker.stop()

    assert report.unpersisted_count == 0
    assert worker.metrics.persisted_total == 2
    assert worker.metrics.reconciled_duplicates_total >= 1

    snap = _fetch_integrity_snapshot(db_dsn, scope="live")
    _assert_manifest_reconciled(
        snap,
        scope="live",
        expected_items=manifest,
        require_event_id_match_raw_id=True,
    )
    raw_ids = [row["raw_id"] for row in snap["raw_rows"]]
    outcomes = await worker.reconcile_commit_unknown(raw_ids)
    assert all(status == "success" for status in outcomes.values())


@pytest.mark.asyncio
async def test_n42_55_queue_full_outage_shutdown_and_restart_pending_recovery(
    db_dsn: str,
) -> None:
    """Ca biên hàng đợi đầy (max_buffer_size nhỏ) khi DB gián đoạn, dừng RAM và phục hồi khi DB lên lại."""
    outage_state = {"down": True}

    def conn_factory(dsn: str) -> Any:
        if outage_state["down"]:
            raise psycopg2.OperationalError("simulated DB outage")
        real_conn = psycopg2.connect(dsn)
        register_uuid(conn_or_curs=real_conn)
        return real_conn

    queue1: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker1 = BatchInsertWorker(
        queue=queue1,
        config=BatchWriterConfig(
            dsn=db_dsn,
            batch_size=2,
            flush_interval_seconds=0.05,
            max_retries=1,
            retry_backoff_seconds=0.02,
            max_buffer_size=4,
            shutdown_timeout_seconds=1.0,
        ),
        connection_factory=conn_factory,
    )

    for idx in range(6):
        await queue1.put(_cisco_raw_event(idx, state="Down" if idx % 2 == 0 else "Up"))

    await worker1.start()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and worker1.metrics.received_total < 4:
        await asyncio.sleep(0.05)

    report = await worker1.stop()

    assert worker1.metrics.persisted_total == 0
    assert report.unpersisted_count == 6
    assert report.unpersisted_in_buffer_count + report.unpersisted_in_queue_count == 6
    assert len(report.unpersisted_ids) == report.unpersisted_in_buffer_count

    snap_during_outage = _fetch_integrity_snapshot(db_dsn, scope="live")
    assert len(snap_during_outage["raw_rows"]) == 0
    assert len(snap_during_outage["event_rows"]) == 0

    outage_state["down"] = False
    pending_manifest: list[tuple[Optional[uuid.UUID], RawEvent]] = []
    with psycopg2.connect(db_dsn) as conn:
        with conn.cursor() as cur:
            for idx in range(4):
                raw_id = uuid.uuid4()
                ev = _cisco_raw_event(idx)
                pending_manifest.append((raw_id, ev))
                cur.execute(
                    """
                    INSERT INTO public.raw_syslogs (
                        raw_id, raw_payload, received_at, ingest_source,
                        correlation_scope, source_metadata, processing_metadata, parse_status
                    )
                    VALUES (%s::uuid, %s, %s, 'udp', 'live', %s::jsonb, '{}'::jsonb, 'pending');
                    """,
                    (
                        str(raw_id),
                        ev.payload.decode("utf-8"),
                        ev.received_at,
                        json.dumps({"source_ip": ev.source_ip}),
                    ),
                )
        conn.commit()

    queue2: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker2 = BatchInsertWorker(
        queue=queue2,
        config=BatchWriterConfig(
            dsn=db_dsn,
            batch_size=2,
            flush_interval_seconds=0.05,
        ),
        connection_factory=conn_factory,
    )
    await worker2.start()
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and worker2.metrics.recovered_pending_total < len(pending_manifest):
        await asyncio.sleep(0.05)
    report2 = await worker2.stop()

    assert report2.unpersisted_count == 0
    assert worker2.metrics.recovered_pending_total == len(pending_manifest)
    assert worker2.metrics.persisted_total == len(pending_manifest)

    snap_after = _fetch_integrity_snapshot(db_dsn, scope="live")
    _assert_manifest_reconciled(snap_after, scope="live", expected_items=pending_manifest)


@pytest.mark.asyncio
async def test_n42_55_restart_pending_recovery_respects_correlation_scope(
    db_dsn: str,
) -> None:
    """Phục hồi pending sau restart phải tách biệt theo correlation_scope (live vs replay)."""
    live_raw_id = uuid.uuid4()
    replay_raw_id = uuid.uuid4()
    replay_scope = "replay:n42-55-scope-test"
    ev_live = _cisco_raw_event(0, state="Down")
    ev_replay = _cisco_raw_event(1, state="Up")

    with psycopg2.connect(db_dsn) as conn:
        with conn.cursor() as cur:
            for raw_id, ev, scope in (
                (live_raw_id, ev_live, "live"),
                (replay_raw_id, ev_replay, replay_scope),
            ):
                cur.execute(
                    """
                    INSERT INTO public.raw_syslogs (
                        raw_id, raw_payload, received_at, ingest_source,
                        correlation_scope, source_metadata, processing_metadata, parse_status
                    )
                    VALUES (%s::uuid, %s, %s, 'udp', %s, %s::jsonb, '{}'::jsonb, 'pending');
                    """,
                    (
                        str(raw_id),
                        ev.payload.decode("utf-8"),
                        ev.received_at,
                        scope,
                        json.dumps({"source_ip": ev.source_ip}),
                    ),
                )
        conn.commit()

    worker = BatchInsertWorker(
        queue=asyncio.Queue(),
        config=BatchWriterConfig(
            dsn=db_dsn,
            batch_size=5,
            flush_interval_seconds=0.05,
            correlation_scope="live",
        ),
    )
    await worker.start()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and worker.metrics.recovered_pending_total < 1:
        await asyncio.sleep(0.05)
    await worker.stop()

    live_snap = _fetch_integrity_snapshot(db_dsn, scope="live")
    replay_snap = _fetch_integrity_snapshot(db_dsn, scope=replay_scope)

    _assert_manifest_reconciled(live_snap, scope="live", expected_items=[(live_raw_id, ev_live)])
    assert len(replay_snap["raw_rows"]) == 1
    assert replay_snap["raw_rows"][0]["raw_id"] == replay_raw_id
    assert replay_snap["raw_rows"][0]["parse_status"] == "pending"
    assert len(replay_snap["event_rows"]) == 0


@pytest.mark.asyncio
async def test_n42_55_normalization_runtime_degraded_and_recovery_storage_v2(
    db_dsn: str,
) -> None:
    """NormalizationRuntime trên Storage v2: ngắt DB -> degraded -> phục hồi -> đối soát từng ID."""
    observed_states: list[str] = []

    class _FlakyNormalizationStore(NormalizationStore):
        def __init__(self, dsn: str) -> None:
            super().__init__(dsn=dsn)
            self.fail_count = 2

        def append_raw(self, raw: Any, *, raw_id: uuid.UUID, scope: str) -> Any:
            if self.fail_count > 0:
                self.fail_count -= 1
                raise psycopg2.OperationalError("simulated transient DB outage")
            return super().append_raw(raw, raw_id=raw_id, scope=scope)

    store = _FlakyNormalizationStore(db_dsn)
    runtime = NormalizationRuntime(store, scope="live", queue_size=32, retry_base=0.05)
    await runtime.start()

    manifest: list[tuple[Optional[uuid.UUID], RawEvent]] = []
    for idx in range(3):
        rid = uuid.uuid4()
        ev = _cisco_raw_event(idx, state="Down" if idx % 2 == 0 else "Up")
        manifest.append((rid, ev))
        runtime.queue.put_nowait(IngressEnvelope(raw=ev, receipt_id=rid))

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and (
        runtime.metrics["normalized_success"] + runtime.metrics["normalized_partial"] < len(manifest)
    ):
        observed_states.append(runtime.state)
        await asyncio.sleep(0.02)

    await runtime.stop(timeout=5.0)

    assert "degraded" in observed_states
    assert runtime.state == "stopped"
    assert runtime.metrics["shutdown_uncommitted"] == 0
    assert runtime.metrics["raw_committed"] == len(manifest)
    assert runtime.metrics["normalized_success"] + runtime.metrics["normalized_partial"] == len(manifest)

    snap = _fetch_integrity_snapshot(db_dsn, scope="live")
    _assert_manifest_reconciled(
        snap,
        scope="live",
        expected_items=manifest,
        require_event_id_match_raw_id=True,
    )


@pytest.mark.asyncio
async def test_n42_55_normalization_runtime_rollback_commit_unknown_and_pending_recovery(
    db_dsn: str,
) -> None:
    """NormalizationRuntime: rollback khi finalize, mất phản hồi sau COMMIT và phục hồi pending sau restart."""
    fail_state = {"fail_finalize_once": True, "lost_after_commit_once": True}

    class _FaultInjectingNormalizationStore(NormalizationStore):
        def finalize(self, receipt: Any, mapped: Any) -> Any:
            if fail_state["fail_finalize_once"]:
                fail_state["fail_finalize_once"] = False
                raise psycopg2.OperationalError("simulated DB drop before finalize commit")
            result = super().finalize(receipt, mapped)
            if fail_state["lost_after_commit_once"]:
                fail_state["lost_after_commit_once"] = False
                raise psycopg2.OperationalError("simulated lost reply immediately after COMMIT")
            return result

    raw_id_1 = uuid.uuid4()
    raw_id_2 = uuid.uuid4()
    ev_1 = _cisco_raw_event(0, state="Down")
    ev_2 = _cisco_raw_event(1, state="Up")

    # Chèn 1 raw pending giả lập crash sau Tx1 trước khi restart runtime
    store_seed = NormalizationStore(dsn=db_dsn)
    store_seed.append_raw(ev_2, raw_id=raw_id_2, scope="live")
    store_seed.close()

    store = _FaultInjectingNormalizationStore(db_dsn)
    runtime = NormalizationRuntime(store, scope="live", queue_size=32, retry_base=0.05)
    await runtime.start()
    runtime.queue.put_nowait(IngressEnvelope(raw=ev_1, receipt_id=raw_id_1))

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and (
        runtime.metrics["normalized_success"] + runtime.metrics["normalized_partial"] < 2
    ):
        await asyncio.sleep(0.05)

    await runtime.stop(timeout=5.0)
    assert runtime.metrics["shutdown_uncommitted"] == 0

    snap = _fetch_integrity_snapshot(db_dsn, scope="live")
    _assert_manifest_reconciled(
        snap,
        scope="live",
        expected_items=[(raw_id_2, ev_2), (raw_id_1, ev_1)],
        require_event_id_match_raw_id=True,
    )


@pytest.mark.asyncio
async def test_n42_55_normalization_runtime_queue_full_rejected_and_shutdown_uncommitted(
    db_dsn: str,
) -> None:
    """NormalizationRuntime: hàng đợi đầy khi DB gián đoạn, đếm bản tin từ chối và shutdown_uncommitted."""

    class _OutageStore(NormalizationStore):
        def __init__(self, dsn: str) -> None:
            super().__init__(dsn=dsn)
            self.outage = False

        def append_raw(self, raw: Any, *, raw_id: uuid.UUID, scope: str) -> Any:
            if self.outage:
                raise psycopg2.OperationalError("simulated DB outage")
            return super().append_raw(raw, raw_id=raw_id, scope=scope)

    store = _OutageStore(db_dsn)
    runtime = NormalizationRuntime(store, scope="live", queue_size=2, retry_base=0.05)
    await runtime.start()

    # Kích hoạt DB outage sau khi runtime đã acquire owner
    store.outage = True
    accepted_ids: list[tuple[uuid.UUID, RawEvent]] = []
    rejected_ids: list[uuid.UUID] = []

    for idx in range(5):
        rid = uuid.uuid4()
        ev = _cisco_raw_event(idx, state="Down" if idx % 2 == 0 else "Up")
        try:
            runtime.queue.put_nowait(IngressEnvelope(raw=ev, receipt_id=rid))
            accepted_ids.append((rid, ev))
        except asyncio.QueueFull:
            rejected_ids.append(rid)
        if idx == 0:
            # Cho worker get() item đầu tiên và rơi vào trạng thái degraded
            await asyncio.sleep(0.05)

    assert len(rejected_ids) >= 2
    assert len(accepted_ids) + len(rejected_ids) == 5

    # Dừng runtime khi DB vẫn gián đoạn: phải công bố dữ liệu RAM chưa commit
    await runtime.stop(timeout=0.3)
    assert runtime.metrics["shutdown_uncommitted"] == len(accepted_ids)
    assert runtime.metrics["raw_committed"] == 0

    snap = _fetch_integrity_snapshot(db_dsn, scope="live")
    assert len(snap["raw_rows"]) == 0
    assert len(snap["event_rows"]) == 0


def test_n42_55_tc_int_003_udp_to_db_restart_rest_api(
    db_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TC-INT-003: UDP -> NormalizationRuntime -> TimescaleDB -> restart app -> GET /api/v1/events."""
    migration_sql = (
        Path(__file__).resolve().parents[1] / "docker" / "migrations" / "20261213_n42_67_events_query_index.sql"
    ).read_text(encoding="utf-8")
    with psycopg2.connect(db_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)
        conn.commit()

    monkeypatch.setenv("N42_DATABASE_DSN", db_dsn)
    monkeypatch.setenv("N42_ENABLE_NORMALIZATION", "true")
    monkeypatch.setenv("N42_ENABLE_BATCH_WRITER", "false")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_UDP_ALLOWLIST_ENABLED", "false")
    monkeypatch.setenv("N42_ENABLE_DEVICE_REGISTRY", "false")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    monkeypatch.setenv("N42_ENABLE_CORRELATION", "false")

    total_messages = 20
    markers = [f"n42-55-int003-{idx:02d}" for idx in range(total_messages)]

    app1 = create_app()
    with TestClient(app1) as client1:
        health1 = client1.get("/api/health")
        assert health1.status_code == 200
        assert health1.json()["status"] == "UP"

        udp_receiver = app1.state.syslog_receiver
        assert udp_receiver is not None
        bound_port = udp_receiver.bound_port

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for idx, marker in enumerate(markers):
                msg = (
                    f"LC/0/1/CPU0:Dec 22 10:00:{idx:02d}.100 +00: ifmgr[193]: "
                    f"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/{idx % 8}, "
                    f"changed state to {'Down' if idx % 2 == 0 else 'Up'} [{marker}]"
                ).encode("utf-8")
                sock.sendto(msg, ("127.0.0.1", bound_port))
        finally:
            sock.close()

        pipeline = app1.state.normalization_runtime
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and (
            pipeline.metrics["normalized_success"] + pipeline.metrics["normalized_partial"] < total_messages
        ):
            time.sleep(0.05)
        assert pipeline.metrics["normalized_success"] + pipeline.metrics["normalized_partial"] == total_messages

    # Mô phỏng restart tiến trình app (tắt UDP/NormalizationRuntime, khởi tạo app mới nối cùng DB)
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    app2 = create_app()
    with TestClient(app2) as client2:
        health2 = client2.get("/api/health")
        assert health2.status_code == 200
        assert health2.json()["status"] == "UP"

        from_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        to_ts = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        resp = client2.get(
            "/api/v1/events",
            params={"from": from_ts, "to": to_ts, "limit": 100},
        )
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert len(items) == total_messages
        returned_messages = [item["message"] for item in items]
        for marker in markers:
            matches = [m for m in returned_messages if marker in m]
            assert len(matches) == 1


def _load_outage_drill_module() -> Any:
    drill_path = Path(__file__).resolve().parents[1] / "docs" / "evidence" / "N42-55" / "run_5min_outage_drill.py"
    spec = importlib.util.spec_from_file_location("n42_55_run_5min_outage_drill", drill_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _list_docker_containers_exact(name: str) -> list[str]:
    res = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name=^/{name}$", "--format", "{{.Names}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def test_n42_55_drill_cleanup_when_health_check_fails() -> None:
    """Tạo container thành công nhưng health check thất bại -> container thử nghiệm phải được dọn sạch."""
    drill = _load_outage_drill_module()
    name = f"n42-55-init-health-{uuid.uuid4().hex[:10]}"
    port = drill._free_port()
    lease = drill.ManagedContainerLease()

    try:
        with pytest.raises(TimeoutError):
            drill._start_managed_container(
                name,
                port,
                lease=lease,
                health_timeout_seconds=0.0,
            )
        assert lease.container_ref is None
        assert _list_docker_containers_exact(name) == []
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], check=False, capture_output=True)


def test_n42_55_drill_cleanup_when_storage_v2_migration_fails() -> None:
    """Tạo container thành công nhưng migration Storage v2 thất bại -> container thử nghiệm phải được dọn sạch."""
    drill = _load_outage_drill_module()
    name = f"n42-55-init-mig-{uuid.uuid4().hex[:10]}"
    port = drill._free_port()
    lease = drill.ManagedContainerLease()

    try:
        with pytest.raises(subprocess.CalledProcessError):
            drill._start_managed_container(
                name,
                port,
                lease=lease,
                migration_container_path="/opt/n42/migrations/nonexistent_storage_v2.sql",
            )
        assert lease.container_ref is None
        assert _list_docker_containers_exact(name) == []
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], check=False, capture_output=True)


def test_n42_55_drill_cleanup_when_tcp_connection_fails() -> None:
    """Tạo container và migration thành công nhưng kết nối TCP thất bại -> container thử nghiệm phải được dọn sạch."""
    drill = _load_outage_drill_module()
    name = f"n42-55-init-tcp-{uuid.uuid4().hex[:10]}"
    port = drill._free_port()
    lease = drill.ManagedContainerLease()

    def _failing_tcp_connect(*_args: Any, **_kwargs: Any) -> Any:
        raise psycopg2.OperationalError("simulated TCP connection failure during bootstrap")

    try:
        with pytest.raises(TimeoutError):
            drill._start_managed_container(
                name,
                port,
                lease=lease,
                tcp_timeout_seconds=0.3,
                tcp_connect_fn=_failing_tcp_connect,
            )
        assert lease.container_ref is None
        assert _list_docker_containers_exact(name) == []
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], check=False, capture_output=True)


@pytest.mark.asyncio
async def test_n42_55_drill_protects_existing_container_on_duplicate_name(tmp_path: Path) -> None:
    """Trùng tên với container đã tồn tại -> không được xóa nhầm container đang có."""
    from tests.test_timescaledb_integration import IMAGE

    drill = _load_outage_drill_module()
    existing_name = f"n42-55-existing-{uuid.uuid4().hex[:10]}"
    sentinel_secret = secrets.token_urlsafe(12)

    run_existing = subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            existing_name,
            "-e",
            "POSTGRES_DB=n42",
            "-e",
            "POSTGRES_USER=n42",
            "-e",
            f"POSTGRES_PASSWORD={sentinel_secret}",
            IMAGE,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    sentinel_id = run_existing.stdout.strip()
    assert sentinel_id

    try:
        with pytest.raises(subprocess.CalledProcessError):
            await drill.run_drill(
                pipeline="normalization",
                outage_seconds=1.0,
                container=existing_name,
                output_path=tmp_path / "should_not_be_created.json",
                managed_container=True,
            )

        # Container đã tồn tại phải còn nguyên vẹn với đúng container ID và đang chạy
        inspect_res = subprocess.run(
            ["docker", "inspect", "--format", "{{.Id}}|{{.State.Running}}", existing_name],
            check=True,
            capture_output=True,
            text=True,
        )
        inspected_id, is_running = inspect_res.stdout.strip().split("|", 1)
        assert inspected_id == sentinel_id
        assert is_running == "true"
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", sentinel_id], check=False, capture_output=True)
    assert _list_docker_containers_exact(existing_name) == []
