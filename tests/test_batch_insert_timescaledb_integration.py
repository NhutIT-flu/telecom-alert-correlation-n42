"""Kiểm thử tích hợp BatchInsertWorker với TimescaleDB Storage v2 thật (N42-31)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import socket
import time
import uuid
from pathlib import Path

from psycopg2.extras import RealDictCursor
import pytest

from app.models.raw_event import RawEvent
from app.store.correlation_events import project_pending_event
from app.workers.batch_insert import BatchInsertWorker, BatchWriterConfig
from tests.test_timescaledb_integration import SCHEMA, docker, docker_available, wait_for_postgres

pytestmark = pytest.mark.skipif(not docker_available(), reason="Requires Docker Engine")

ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def timescaledb_dsn():
    from tests.test_timescaledb_integration import IMAGE

    name = f"n42-batch-test-{uuid.uuid4().hex[:12]}"
    port = _free_port()
    docker(
        "run",
        "-d",
        "--name",
        name,
        "-p",
        f"127.0.0.1:{port}:5432",
        "-e",
        "POSTGRES_DB=n42",
        "-e",
        "POSTGRES_USER=n42",
        "-e",
        "POSTGRES_PASSWORD=n42_test_password",
        "--mount",
        f"type=bind,source={ROOT / 'docker' / 'migrations'},target=/opt/n42/migrations,readonly",
        IMAGE,
    )
    try:
        wait_for_postgres(name)
        apply = docker(
            "exec",
            name,
            "psql",
            "-X",
            "-U",
            "n42",
            "-d",
            "n42",
            "-v",
            "ON_ERROR_STOP=1",
            "-f",
            f"/opt/n42/migrations/{SCHEMA.name}",
            check=False,
        )
        assert apply.returncode == 0, apply.stderr
        yield f"postgresql://n42:n42_test_password@127.0.0.1:{port}/n42"
    finally:
        docker("rm", "-f", "-v", name, check=False)


@pytest.mark.asyncio
async def test_batch_insert_worker_end_to_end_timescaledb(timescaledb_dsn: str) -> None:
    import psycopg2

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(
            dsn=timescaledb_dsn,
            batch_size=2,
            flush_interval_seconds=0.1,
            max_retries=2,
            retry_backoff_seconds=0.05,
        ),
    )

    msg_down = (
        "LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
    ).encode("utf-8")
    msg_up = (
        "LC/0/1/CPU0:Nov 13 09:06:45.832 +07: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Up"
    ).encode("utf-8")

    await queue.put(
        RawEvent(
            payload=msg_down,
            source_ip="192.0.2.10",
            received_at=datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc),
            channel="udp",
        )
    )
    await queue.put(
        RawEvent(
            payload=msg_up,
            source_ip="192.0.2.11",
            received_at=datetime(2026, 12, 10, 12, 0, 1, tzinfo=timezone.utc),
            channel="udp",
        )
    )
    await queue.put(
        RawEvent(
            payload=b"\xff\xfe invalid",
            source_ip="192.0.2.12",
            received_at=datetime(2026, 12, 10, 12, 0, 2, tzinfo=timezone.utc),
            channel="api",
        )
    )

    await worker.start()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and (worker.metrics.persisted_total < 2 or worker.metrics.fallback_total < 1):
        await asyncio.sleep(0.05)
    report = await worker.stop()

    assert report.unpersisted_count == 0
    assert worker.metrics.persisted_total == 2
    assert worker.metrics.fallback_total == 1
    assert len(worker.persisted_locators) == 2

    with psycopg2.connect(timescaledb_dsn) as conn:
        from psycopg2.extras import register_uuid

        register_uuid(conn_or_curs=conn)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM public.events;")
            assert cur.fetchone()["cnt"] == 2
            cur.execute("SELECT COUNT(*) AS cnt FROM public.raw_syslogs WHERE parse_status = 'failed';")
            assert cur.fetchone()["cnt"] == 1
            for event_id, received_at, creator_raw_id in worker.persisted_locators:
                cur.execute(
                    """
                    SELECT e.*, r.raw_id, r.parse_status AS raw_parse_status
                    FROM public.events e
                    JOIN public.raw_syslogs r
                      ON r.raw_id = e.creator_raw_id
                     AND r.event_id = e.id
                     AND r.event_received_at = e.received_at
                    WHERE e.id = %s::uuid AND e.received_at = %s AND e.creator_raw_id = %s::uuid;
                    """,
                    (str(event_id), received_at, str(creator_raw_id)),
                )
                row = cur.fetchone()
                assert row is not None
                assert row["raw_parse_status"] in ("success", "partial")
                assert row["device_id"] is not None
                assert row["event_type"] == "interface_state_change"
                projected = project_pending_event(row)
                assert projected.device_id is not None
                assert projected.fields["interface_name"] == "TenGigE0/1/0/4"
                assert projected.fields["interface_state"] in ("UP", "DOWN")
                assert "interface_layer" not in projected.fields


@pytest.mark.asyncio
async def test_batch_insert_worker_restart_recovers_pending_raw_timescaledb(timescaledb_dsn: str) -> None:
    import json
    import psycopg2

    pending_raw_id = uuid.uuid4()
    received_at = datetime(2026, 12, 10, 12, 5, 0, tzinfo=timezone.utc)
    raw_msg = (
        "LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
    )
    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.raw_syslogs (
                    raw_id, raw_payload, received_at, ingest_source,
                    correlation_scope, source_metadata, processing_metadata, parse_status
                )
                VALUES (%s::uuid, %s, %s, 'udp', 'live', %s::jsonb, '{}'::jsonb, 'pending');
                """,
                (str(pending_raw_id), raw_msg, received_at, json.dumps({"source_ip": "192.0.2.77"})),
            )
        conn.commit()

    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(
        queue=queue,
        config=BatchWriterConfig(dsn=timescaledb_dsn, batch_size=5, flush_interval_seconds=0.1),
    )
    await worker.start()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and worker.metrics.recovered_pending_total < 1:
        await asyncio.sleep(0.05)
    report = await worker.stop()

    assert report.unpersisted_count == 0
    assert worker.metrics.recovered_pending_total == 1
    assert worker.metrics.persisted_total == 1
    with psycopg2.connect(timescaledb_dsn) as conn:
        from psycopg2.extras import register_uuid

        register_uuid(conn_or_curs=conn)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT parse_status, event_id FROM public.raw_syslogs WHERE raw_id = %s::uuid;",
                (str(pending_raw_id),),
            )
            raw_row = cur.fetchone()
            assert raw_row["parse_status"] == "success"
            assert raw_row["event_id"] is not None


@pytest.mark.asyncio
async def test_batch_insert_worker_isolates_permanent_tx2_error_in_backlog_timescaledb(
    timescaledb_dsn: str,
) -> None:
    """Blocker 2: Tx1 commit raw, Tx2 gặp DataError ở đầu backlog, raw hợp lệ phía sau vẫn tạo 1 event."""
    import json
    import psycopg2

    bad_raw_id = uuid.uuid4()
    good_raw_id = uuid.uuid4()
    t1 = datetime(2026, 12, 10, 12, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 10, 12, 10, 1, tzinfo=timezone.utc)

    # program > 100 ký tự: qua Tx1 (TEXT), qua parser, nhưng vi phạm VARCHAR(100) ở Tx2 public.events
    long_program = "ifmgr_" + ("x" * 130)
    bad_msg = (
        f"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: {long_program}[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
    )
    good_msg = (
        "LC/0/1/CPU0:Nov 13 09:06:46.100 +07: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Up"
    )

    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.raw_syslogs (
                    raw_id, raw_payload, received_at, ingest_source,
                    correlation_scope, source_metadata, processing_metadata, parse_status
                )
                VALUES
                    (%s::uuid, %s, %s, 'udp', 'live', %s::jsonb, '{}'::jsonb, 'pending'),
                    (%s::uuid, %s, %s, 'udp', 'live', %s::jsonb, '{}'::jsonb, 'pending');
                """,
                (
                    str(bad_raw_id),
                    bad_msg,
                    t1,
                    json.dumps({"source_ip": "192.0.2.81"}),
                    str(good_raw_id),
                    good_msg,
                    t2,
                    json.dumps({"source_ip": "192.0.2.82"}),
                ),
            )
        conn.commit()

    # Lần chạy 1 (restart sau Tx1): batch_size=2 lấy cả raw lỗi và raw hợp lệ
    queue1: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker1 = BatchInsertWorker(
        queue=queue1,
        config=BatchWriterConfig(dsn=timescaledb_dsn, batch_size=2, flush_interval_seconds=0.1),
    )
    await worker1.start()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and (
        worker1.metrics.recovered_pending_total < 1 or worker1.metrics.dead_letter_events_total < 1
    ):
        await asyncio.sleep(0.05)
    report1 = await worker1.stop()

    assert report1.unpersisted_count == 0
    assert worker1.metrics.recovered_pending_total == 1
    assert worker1.metrics.dead_letter_events_total == 1
    assert worker1.metrics.persisted_total == 1

    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                (
                    "SELECT raw_id::text, parse_status, parse_error, event_id::text "
                    "FROM public.raw_syslogs WHERE raw_id = %s::uuid;"
                ),
                (str(bad_raw_id),),
            )
            bad_row = cur.fetchone()
            assert bad_row["parse_status"] == "failed"
            assert bad_row["parse_error"]
            assert bad_row["event_id"] is None

            cur.execute(
                "SELECT raw_id::text, parse_status, event_id::text FROM public.raw_syslogs WHERE raw_id = %s::uuid;",
                (str(good_raw_id),),
            )
            good_row = cur.fetchone()
            assert good_row["parse_status"] == "success"
            assert good_row["event_id"] is not None

            cur.execute("SELECT COUNT(*) AS cnt FROM public.events;")
            assert cur.fetchone()["cnt"] == 1

    # Lần chạy 2 (restart lại): không chọn lại raw lỗi, không nhân đôi raw hoặc event
    queue2: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker2 = BatchInsertWorker(
        queue=queue2,
        config=BatchWriterConfig(dsn=timescaledb_dsn, batch_size=2, flush_interval_seconds=0.1),
    )
    await worker2.start()
    await asyncio.sleep(0.25)
    report2 = await worker2.stop()

    assert report2.unpersisted_count == 0
    assert worker2.metrics.recovered_pending_total == 0
    assert worker2.metrics.persisted_total == 0
    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM public.raw_syslogs;")
            assert cur.fetchone()["cnt"] == 2
            cur.execute("SELECT COUNT(*) AS cnt FROM public.events;")
            assert cur.fetchone()["cnt"] == 1
