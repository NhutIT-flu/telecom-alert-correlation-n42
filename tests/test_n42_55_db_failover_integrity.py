"""Kiểm thử tích hợp toàn vẹn dữ liệu khi DB gián đoạn và phục hồi (N42-55).

Tập trung vào đường ghi Storage v2 của BE2:
- BatchInsertWorker (N42-31): ngắt DB / rollback khi đang ghi lô, mất phản hồi sau COMMIT
  (commit-unknown), hàng đợi đầy khi DB gián đoạn & dừng tiến trình RAM, phục hồi
  raw_syslogs pending theo correlation_scope, đối soát raw_id / (id, received_at) / creator_raw_id.
- NormalizationRuntime: chuyển trạng thái degraded khi mất DB và tự phục hồi trên Storage v2.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import time
from typing import Any
import uuid

import psycopg2
from psycopg2.extras import RealDictCursor, register_uuid
import pytest

from app.models.raw_event import RawEvent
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


def _cisco_raw_event(index: int, *, state: str = "Down") -> RawEvent:
    ts = T0 + timedelta(seconds=index)
    payload = (
        f"LC/0/1/CPU0:Dec 22 10:00:{index:02d}.100 +00: ifmgr[193]: "
        f"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/{index}, changed state to {state}"
    ).encode("utf-8")
    return RawEvent(
        payload=payload,
        source_ip=f"192.0.2.{10 + index}",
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
                SELECT raw_id, received_at, parse_status, event_id, event_received_at, correlation_scope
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


@pytest.mark.asyncio
async def test_n42_55_batch_worker_outage_rollback_and_recovery_reconciles_ids(
    db_dsn: str,
) -> None:
    """Ngắt kết nối DB khi đang ghi lô (rollback), phục hồi kết nối và đối soát ID."""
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

    total_events = 6
    for idx in range(total_events):
        await queue.put(_cisco_raw_event(idx, state="Down" if idx % 2 == 0 else "Up"))

    await worker.start()
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and worker.metrics.persisted_total < total_events:
        await asyncio.sleep(0.05)
    report = await worker.stop()

    assert attempt_counter["count"] >= 2
    assert report.unpersisted_count == 0
    assert worker.metrics.persisted_total == total_events
    assert worker.metrics.failed_events_total == 0

    snap = _fetch_integrity_snapshot(db_dsn, scope="live")
    assert len(snap["raw_rows"]) == total_events
    assert len(snap["event_rows"]) == total_events

    raw_by_id = {row["raw_id"]: row for row in snap["raw_rows"]}
    event_locators = {(row["id"], row["received_at"]): row for row in snap["event_rows"]}
    assert len(event_locators) == total_events

    for event_id, received_at, creator_raw_id in worker.persisted_locators:
        ev = event_locators[(event_id, received_at)]
        raw = raw_by_id[creator_raw_id]
        assert ev["creator_raw_id"] == raw["raw_id"]
        assert ev["correlation_scope"] == "live"
        assert raw["parse_status"] in ("success", "partial")
        assert raw["event_id"] == event_id
        assert raw["event_received_at"] == received_at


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

    # Đối soát trực tiếp trên DB: chỉ có đúng 2 raw_syslogs và 2 events, không trùng
    snap = _fetch_integrity_snapshot(db_dsn, scope="live")
    assert len(snap["raw_rows"]) == 2
    assert len(snap["event_rows"]) == 2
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

    # Đẩy 6 bản tin vượt quá max_buffer_size=4 trong khi DB gián đoạn
    for idx in range(6):
        await queue1.put(_cisco_raw_event(idx, state="Down" if idx % 2 == 0 else "Up"))

    await worker1.start()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and worker1.metrics.received_total < 4:
        await asyncio.sleep(0.05)

    report = await worker1.stop()

    # Kiểm chứng dữ liệu chưa bền vững được báo cáo minh bạch khi tiến trình RAM dừng
    assert worker1.metrics.persisted_total == 0
    assert report.unpersisted_count == 6
    assert report.unpersisted_in_buffer_count + report.unpersisted_in_queue_count == 6
    assert len(report.unpersisted_ids) == report.unpersisted_in_buffer_count

    # DB chưa có bản ghi nào vì outage xảy ra trước khi append raw_syslogs
    snap_during_outage = _fetch_integrity_snapshot(db_dsn, scope="live")
    assert len(snap_during_outage["raw_rows"]) == 0
    assert len(snap_during_outage["event_rows"]) == 0

    # Giả lập DB phục hồi và các raw chưa commit được replay/chèn lại dưới dạng pending
    outage_state["down"] = False
    pending_ids = [uuid.uuid4() for _ in range(4)]
    with psycopg2.connect(db_dsn) as conn:
        with conn.cursor() as cur:
            for idx, raw_id in enumerate(pending_ids):
                ev = _cisco_raw_event(idx)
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
    while time.monotonic() < deadline and worker2.metrics.recovered_pending_total < len(pending_ids):
        await asyncio.sleep(0.05)
    report2 = await worker2.stop()

    assert report2.unpersisted_count == 0
    assert worker2.metrics.recovered_pending_total == len(pending_ids)
    assert worker2.metrics.persisted_total == len(pending_ids)

    snap_after = _fetch_integrity_snapshot(db_dsn, scope="live")
    assert len(snap_after["raw_rows"]) == len(pending_ids)
    assert len(snap_after["event_rows"]) == len(pending_ids)
    assert {row["raw_id"] for row in snap_after["raw_rows"]} == set(pending_ids)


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

    assert len(live_snap["raw_rows"]) == 1
    assert live_snap["raw_rows"][0]["raw_id"] == live_raw_id
    assert live_snap["raw_rows"][0]["parse_status"] == "success"
    assert len(live_snap["event_rows"]) == 1
    assert live_snap["event_rows"][0]["creator_raw_id"] == live_raw_id

    assert len(replay_snap["raw_rows"]) == 1
    assert replay_snap["raw_rows"][0]["raw_id"] == replay_raw_id
    assert replay_snap["raw_rows"][0]["parse_status"] == "pending"
    assert len(replay_snap["event_rows"]) == 0


@pytest.mark.asyncio
async def test_n42_55_normalization_runtime_degraded_and_recovery_storage_v2(
    db_dsn: str,
) -> None:
    """NormalizationRuntime trên Storage v2: ngắt DB -> degraded -> phục hồi -> đối soát ID."""

    class _FlakyNormalizationStore(NormalizationStore):
        def __init__(self, dsn: str) -> None:
            super().__init__(dsn=dsn)
            self.fail_append = True

        def append_raw(self, raw: Any, *, raw_id: uuid.UUID, scope: str) -> Any:
            if self.fail_append:
                self.fail_append = False
                raise psycopg2.OperationalError("simulated transient DB outage")
            return super().append_raw(raw, raw_id=raw_id, scope=scope)

    store = _FlakyNormalizationStore(db_dsn)
    runtime = NormalizationRuntime(store, scope="live", queue_size=32, retry_base=0.05)
    await runtime.start()

    raw1 = _cisco_raw_event(0, state="Down")
    raw2 = _cisco_raw_event(1, state="Up")
    await runtime.queue.put(raw1)
    await runtime.queue.put(raw2)

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and (
        runtime.metrics["normalized_success"] + runtime.metrics["normalized_partial"] < 2
    ):
        await asyncio.sleep(0.05)

    await runtime.stop(timeout=5.0)

    assert runtime.state == "stopped"
    assert runtime.metrics["raw_committed"] == 2
    assert runtime.metrics["normalized_success"] + runtime.metrics["normalized_partial"] == 2

    snap = _fetch_integrity_snapshot(db_dsn, scope="live")
    assert len(snap["raw_rows"]) == 2
    assert len(snap["event_rows"]) == 2
    for raw_row, ev_row in zip(snap["raw_rows"], snap["event_rows"]):
        assert raw_row["parse_status"] in ("success", "partial")
        assert ev_row["id"] == raw_row["raw_id"]
        assert ev_row["creator_raw_id"] == raw_row["raw_id"]
        assert ev_row["received_at"] == raw_row["received_at"]
        assert ev_row["correlation_scope"] == "live"
