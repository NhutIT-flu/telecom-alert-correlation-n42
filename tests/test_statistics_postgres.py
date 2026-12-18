"""PostgreSQL/TimescaleDB integration tests for Event Statistics API (N42-39 / TC-DB-003)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT, make_dsn
import pytest

from app.main import create_app
from app.schemas.statistics_contract import StatisticsQuery
from app.store.event_read import EventReadStore
from app.schemas.event_contract import EventListQuery
from app.store.statistics_read import StatisticsReadStore

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_FRESH = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_fresh.sql"
MIGRATION_EVENTS_IDX = ROOT / "docker" / "migrations" / "20261213_n42_67_events_query_index.sql"


@pytest.fixture()
def timescaledb_dsn():
    """Tạo database tạm trên TimescaleDB/PostgreSQL, nạp schema Storage v2 + index N42-67."""
    base_dsn = os.getenv("N42_TEST_DB_DSN")
    if not base_dsn:
        pytest.skip("Set N42_TEST_DB_DSN to run TimescaleDB statistics integration tests")

    db_name = f"n42_stat_test_{uuid4().hex[:10]}"
    admin_conn = psycopg2.connect(base_dsn)
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    with admin_conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{db_name}"')
    admin_conn.close()

    test_dsn = make_dsn(base_dsn, dbname=db_name)
    try:
        with psycopg2.connect(test_dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(MIGRATION_FRESH.read_text(encoding="utf-8"))
                cur.execute(MIGRATION_EVENTS_IDX.read_text(encoding="utf-8"))
            conn.commit()
        yield test_dsn
    finally:
        cleanup_conn = psycopg2.connect(base_dsn)
        cleanup_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
        with cleanup_conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (db_name,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        cleanup_conn.close()


def _insert_event(
    cur,
    *,
    received_at: datetime,
    event_time: datetime | None,
    time_status: str,
    hostname: str = "r-core-01",
    vendor: str = "cisco",
    category: str = "interface_status",
    severity: int | None = 3,
    attributes: dict | None = None,
    correlation_scope: str = "live",
) -> None:
    raw_id = str(uuid4())
    event_id = str(uuid4())
    cur.execute(
        """
        INSERT INTO public.raw_syslogs (
            raw_id, raw_payload, received_at, ingest_source, correlation_scope, parse_status
        )
        VALUES (%s::uuid, %s, %s, 'udp', %s::public.n42_correlation_scope, 'pending')
        """,
        (raw_id, f"<189>test syslog {raw_id}", received_at, correlation_scope),
    )
    cur.execute(
        """
        INSERT INTO public.events (
            id, received_at, creator_raw_id, event_time, time_status,
            correlation_scope, normalization_status, attributes,
            source_ip, hostname, facility, severity, vendor, category, message
        )
        VALUES (
            %s::uuid, %s, %s::uuid, %s, %s,
            %s::public.n42_correlation_scope, 'success', %s::jsonb,
            '192.0.2.10', %s, 23, %s, %s, %s, 'test message'
        )
        """,
        (
            event_id,
            received_at,
            raw_id,
            event_time,
            time_status,
            correlation_scope,
            json.dumps(attributes or {}),
            hostname,
            severity,
            vendor,
            category,
        ),
    )
    cur.execute(
        """
        UPDATE public.raw_syslogs
        SET parse_status = 'success', event_id = %s::uuid, event_received_at = %s
        WHERE raw_id = %s::uuid
        """,
        (event_id, received_at, raw_id),
    )


def test_statistics_reconciles_with_timescaledb_and_event_list_boundary(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Đối chiếu tổng/bucket trên TimescaleDB thật và xác nhận biên [from, to) khớp với N42-67."""
    base = datetime(2026, 12, 16, 8, 0, 0, tzinfo=timezone.utc)
    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            # 1) Đúng biên from (08:00:00Z) -> thuộc bucket 08:00
            _insert_event(cur, received_at=base, event_time=base, time_status="parsed", severity=0)
            # 2) Bucket 08:00, ưu tiên attributes.normalized_severity='MAJOR'
            _insert_event(
                cur,
                received_at=base + timedelta(minutes=2),
                event_time=base + timedelta(minutes=2),
                time_status="parsed",
                severity=6,
                attributes={"normalized_severity": "MAJOR"},
            )
            # 3) Bucket 08:05 rỗng
            # 4) Bucket 08:10, event_time=NULL -> fallback received_at, severity=NULL -> UNKNOWN
            _insert_event(
                cur,
                received_at=base + timedelta(minutes=11),
                event_time=None,
                time_status="unknown",
                severity=None,
                hostname="sw-edge-02",
                vendor="juniper",
                category="bgp",
            )
            # 5) Đúng biên to (08:15:00Z) -> BỊ LOẠI ở cả N42-39 và N42-67
            _insert_event(
                cur,
                received_at=base + timedelta(minutes=15),
                event_time=base + timedelta(minutes=15),
                time_status="parsed",
                severity=1,
            )
            # 6) Scope replay -> BỊ LOẠI
            _insert_event(
                cur,
                received_at=base + timedelta(minutes=1),
                event_time=base + timedelta(minutes=1),
                time_status="parsed",
                severity=2,
                correlation_scope="replay:test",
            )
        conn.commit()

    monkeypatch.setenv("N42_DATABASE_DSN", timescaledb_dsn)
    app = create_app()
    client = TestClient(app)

    stat_resp = client.get(
        "/api/v1/statistics/events",
        params={"from": "2026-12-16T08:00:00Z", "to": "2026-12-16T08:15:00Z", "bucket": "5m"},
    )
    assert stat_resp.status_code == 200
    stat_data = stat_resp.json()

    assert len(stat_data["points"]) == 3
    assert stat_data["points"][0]["total"] == 2
    assert stat_data["points"][1]["total"] == 0
    assert stat_data["points"][2]["total"] == 1
    assert stat_data["summary"] == {
        "CRITICAL": 1,
        "MAJOR": 1,
        "WARNING": 0,
        "INFO": 0,
        "DEBUG": 0,
        "UNKNOWN": 1,
        "total": 3,
    }

    # Đối chiếu cùng khoảng [from, to) với N42-67 (GET /api/v1/events)
    list_store = EventReadStore(timescaledb_dsn)
    list_res = list_store.list_events(
        EventListQuery.model_validate({"from": "2026-12-16T08:00:00Z", "to": "2026-12-16T08:15:00Z", "limit": 100})
    )
    assert len(list_res.items) == stat_data["summary"]["total"] == 3

    # Đối chiếu trực tiếp với SQL COUNT(*) trên public.events
    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM public.events
                WHERE correlation_scope = 'live'
                  AND effective_ts >= %s
                  AND effective_ts < %s
                """,
                (base, base + timedelta(minutes=15)),
            )
            db_count = cur.fetchone()[0]
    assert db_count == stat_data["summary"]["total"] == 3

    # Kiểm tra lọc tùy chọn trên DB thật
    filtered = StatisticsReadStore(timescaledb_dsn).get_event_statistics(
        StatisticsQuery.model_validate(
            {
                "from": "2026-12-16T08:00:00Z",
                "to": "2026-12-16T08:15:00Z",
                "bucket": "5m",
                "hostname": "sw-edge-02",
                "vendor": "juniper",
                "category": "bgp",
                "severity": "UNKNOWN",
            }
        )
    )
    assert filtered.summary.total == 1
    assert filtered.summary.UNKNOWN == 1
