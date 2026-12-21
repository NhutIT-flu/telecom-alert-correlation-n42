"""PostgreSQL/TimescaleDB integration tests for Alert/Incident Read API (N42-46)."""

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

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_FRESH = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_fresh.sql"
MIGRATION_EVENTS_IDX = ROOT / "docker" / "migrations" / "20261213_n42_67_events_query_index.sql"


@pytest.fixture()
def timescaledb_dsn():
    """Tạo DB tạm trên TimescaleDB/PostgreSQL, áp schema Storage v2 để kiểm chứng N42-46."""
    base_dsn = os.getenv("N42_TEST_DB_DSN")
    if not base_dsn:
        pytest.skip("Set N42_TEST_DB_DSN to run TimescaleDB alert read integration tests")

    db_name = f"n42_alert_read_test_{uuid4().hex[:10]}"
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


def test_alert_read_endpoints_against_timescaledb_enforce_scope_and_omit_raw(timescaledb_dsn, monkeypatch) -> None:
    monkeypatch.setenv("N42_DATABASE_DSN", timescaledb_dsn)
    monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
    monkeypatch.setenv("N42_USER_AUTH_MODE", "prototype")

    t0 = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=1)
    t2 = t0 + timedelta(minutes=2)

    live_alert_with_ev = uuid4()
    live_alert_empty = uuid4()
    replay_alert = uuid4()

    ev_live_1 = uuid4()
    ev_live_2 = uuid4()
    ev_replay = uuid4()
    raw_1, raw_2, raw_replay = uuid4(), uuid4(), uuid4()
    device_id = uuid4()

    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO devices (id, hostname, vendor) VALUES (%s, %s, %s)",
                (str(device_id), "r1-edge", "cisco"),
            )
            cur.execute(
                """
                INSERT INTO rules (id, rule_key, version, name, rule_type, spec, activation_state)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
                """,
                (str(uuid4()), "link-flap", 1, "LinkFlap", "link_flap", "{}", "active"),
            )
            for rid, scope, ts in (
                (raw_1, "live", t0),
                (raw_2, "live", t1),
                (raw_replay, "replay", t2),
            ):
                cur.execute(
                    """
                    INSERT INTO raw_syslogs (
                        raw_id, received_at, source_ip, ingest_source, raw_payload,
                        payload_sha256, normalization_status, correlation_scope
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        str(rid),
                        ts,
                        "192.0.2.10",
                        "udp",
                        "RAW_SECRET_PAYLOAD_DO_NOT_EXPOSE",
                        f"sha-{rid}",
                        "success",
                        scope,
                    ),
                )
            for eid, rid, scope, ts in (
                (ev_live_1, raw_1, "live", t0),
                (ev_live_2, raw_2, "live", t1),
                (ev_replay, raw_replay, "replay", t2),
            ):
                cur.execute(
                    """
                    INSERT INTO events (
                        id, raw_id, received_at, event_time, time_status, source_ip,
                        hostname, device_id, vendor, severity, event_type, message,
                        attributes, normalization_status, correlation_scope
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                    """,
                    (
                        str(eid),
                        str(rid),
                        ts,
                        ts,
                        "parsed",
                        "192.0.2.10",
                        "r1-edge",
                        str(device_id),
                        "cisco",
                        3,
                        "interface_state_change",
                        "Interface down/up",
                        json.dumps({"interface": "TenGigE0/1/0/4", "state": "DOWN"}),
                        "success",
                        scope,
                    ),
                )
            for aid, scope, last_seen, count in (
                (live_alert_with_ev, "live", t1, 2),
                (live_alert_empty, "live", t0, 0),
                (replay_alert, "replay", t2, 1),
            ):
                cur.execute(
                    """
                    INSERT INTO alerts (
                        id, incident_name, rule_key, rule_version, group_key, group_values,
                        hostname, severity, signal_status, workflow_status, state_version,
                        first_seen, last_seen, event_count, correlation_scope
                    ) VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        str(aid),
                        "LinkFlap",
                        "link-flap",
                        1,
                        f"r1-edge|{aid}",
                        json.dumps({"interface": "TenGigE0/1/0/4"}),
                        "r1-edge",
                        "MAJOR",
                        "active",
                        "new",
                        1,
                        t0,
                        last_seen,
                        count,
                        scope,
                    ),
                )
            for aid, eid, ts, scope in (
                (live_alert_with_ev, ev_live_1, t0, "live"),
                (live_alert_with_ev, ev_live_2, t1, "live"),
                (replay_alert, ev_replay, t2, "replay"),
            ):
                cur.execute(
                    """
                    INSERT INTO alert_events (
                        alert_id, event_id, event_received_at, relation_type,
                        evidence_active, matched_at, correlation_scope
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (str(aid), str(eid), ts, "evidence", True, ts, scope),
                )
        conn.commit()

    api = TestClient(create_app())

    # 1. List alerts returns only live alerts, paginated cleanly
    p1 = api.get("/api/v1/alerts?limit=1")
    assert p1.status_code == 200
    assert p1.json()["has_more"] is True
    assert p1.json()["items"][0]["id"] == str(live_alert_with_ev)

    p2 = api.get("/api/v1/alerts", params={"limit": 1, "cursor": p1.json()["next_cursor"]})
    assert p2.status_code == 200
    assert p2.json()["has_more"] is False
    assert p2.json()["items"][0]["id"] == str(live_alert_empty)

    # 2. Replay alert is hidden (404)
    assert api.get(f"/api/v1/alerts/{replay_alert}").status_code == 404
    assert api.get(f"/api/v1/alerts/{replay_alert}/events").status_code == 404

    # 3. Evidence events omit raw_payload and paginate deterministically
    ev_p1 = api.get(f"/api/v1/alerts/{live_alert_with_ev}/events?limit=1")
    assert ev_p1.status_code == 200
    assert ev_p1.json()["has_more"] is True
    assert ev_p1.json()["items"][0]["event_id"] == str(ev_live_2)
    assert "raw_payload" not in ev_p1.json()["items"][0]

    ev_p2 = api.get(
        f"/api/v1/alerts/{live_alert_with_ev}/events",
        params={"limit": 1, "cursor": ev_p1.json()["next_cursor"]},
    )
    assert ev_p2.status_code == 200
    assert ev_p2.json()["has_more"] is False
    assert ev_p2.json()["items"][0]["event_id"] == str(ev_live_1)
    assert "raw_payload" not in ev_p2.json()["items"][0]

    # 4. Alert without evidence returns empty items
    empty_ev = api.get(f"/api/v1/alerts/{live_alert_empty}/events")
    assert empty_ev.status_code == 200
    assert empty_ev.json() == {"items": [], "has_more": False, "next_cursor": None}
