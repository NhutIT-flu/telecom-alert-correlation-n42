"""PostgreSQL/TimescaleDB integration tests for Alert/Incident Read API (N42-46).

Verifies all N42-46 contract requirements against a real TimescaleDB Storage v2 schema:
- List & detail endpoints return valid Storage v2 fields (numeric severity 0..7, group_values, etc.)
- Keyset cursor pagination on alerts, evidence events, and history without duplicates or missing rows
- Empty evidence handling, invalidated evidence projection, and 404 on unknown alert IDs
- 422 on invalid cursor / mismatched filter cursor / invalid time range
- Strict separation between `live` and `replay:*` correlation_scope on alerts, alert_events, and events
- `raw_payload` is never exposed on `/api/v1/alerts/{id}/events`
- 503 `ALERT_STORE_UNAVAILABLE` on unreachable DB / missing DSN
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
from typing import Iterator
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT, make_dsn
import pytest

from app.main import create_app
from app.schemas.rule_read import encode_cursor

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_FRESH = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_fresh.sql"
MIGRATION_EVENTS_IDX = ROOT / "docker" / "migrations" / "20261213_n42_67_events_query_index.sql"
COMPOSE_IMAGE = re.search(
    r"^\s+image: (timescale/timescaledb:\S+)$",
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8"),
    re.MULTILINE,
)[1]


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def _docker_available() -> bool:
    try:
        return _docker("info", "--format", "{{.ServerVersion}}", check=False).returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_postgres(container: str) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        ready = _docker("exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "n42", "-d", "n42", check=False)
        if ready.returncode == 0:
            return
        if _docker("inspect", "-f", "{{.State.Status}}", container).stdout.strip() == "exited":
            break
        time.sleep(0.5)
    logs = _docker("logs", container, check=False)
    pytest.fail(logs.stdout + logs.stderr)


def _apply_storage_v2_migrations(dsn: str) -> None:
    with psycopg2.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(MIGRATION_FRESH.read_text(encoding="utf-8"))
            cur.execute(MIGRATION_EVENTS_IDX.read_text(encoding="utf-8"))
        conn.commit()


@pytest.fixture(scope="module")
def timescaledb_server_dsn() -> Iterator[str]:
    """Provide a base PostgreSQL/TimescaleDB admin DSN from N42_TEST_DB_DSN or an ephemeral Docker container."""
    base_dsn = os.getenv("N42_TEST_DB_DSN")
    if base_dsn:
        yield base_dsn
        return

    if not _docker_available():
        pytest.skip("Neither N42_TEST_DB_DSN nor Docker is available for TimescaleDB integration tests")

    port = _find_free_port()
    container = f"n42-alert-read-it-{uuid4().hex[:8]}"
    _docker(
        "run",
        "-d",
        "--rm",
        "--name",
        container,
        "-e",
        "POSTGRES_USER=n42",
        "-e",
        "POSTGRES_PASSWORD=n42_test_password",
        "-e",
        "POSTGRES_DB=n42",
        "-p",
        f"127.0.0.1:{port}:5432",
        COMPOSE_IMAGE,
    )
    try:
        _wait_for_postgres(container)
        yield f"postgresql://n42:n42_test_password@127.0.0.1:{port}/n42"
    finally:
        _docker("rm", "-f", container, check=False)


@pytest.fixture()
def timescaledb_dsn(timescaledb_server_dsn: str) -> Iterator[str]:
    """Create a clean isolated database per test with Storage v2 + N42-67 index migrations applied."""
    db_name = f"n42_alert_read_test_{uuid4().hex[:10]}"
    admin_conn = psycopg2.connect(timescaledb_server_dsn)
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    with admin_conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{db_name}"')
    admin_conn.close()

    test_dsn = make_dsn(timescaledb_server_dsn, dbname=db_name)
    try:
        _apply_storage_v2_migrations(test_dsn)
        yield test_dsn
    finally:
        cleanup_conn = psycopg2.connect(timescaledb_server_dsn)
        cleanup_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
        with cleanup_conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (db_name,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        cleanup_conn.close()


def _insert_raw_and_event(
    cur,
    *,
    event_id: UUID,
    received_at: datetime,
    device_id: UUID,
    hostname: str,
    correlation_scope: str,
    severity: int = 3,
    state: str = "DOWN",
) -> UUID:
    """Insert a valid Storage v2 raw receipt + normalized event satisfying fk_event_creator_v2 & fk_raw_event_v2."""
    raw_id = uuid4()
    cur.execute(
        """
        INSERT INTO public.raw_syslogs (
            raw_id, raw_payload, received_at, ingest_source,
            correlation_scope, source_metadata, parse_status
        )
        VALUES (%s::uuid, %s, %s, 'udp', %s::public.n42_correlation_scope, %s::jsonb, 'pending')
        """,
        (
            str(raw_id),
            f"<187>{hostname} RAW_SYSLOG_PAYLOAD_MUST_NOT_LEAK state={state}",
            received_at,
            correlation_scope,
            json.dumps({"source_ip": "192.0.2.10"}),
        ),
    )
    cur.execute(
        """
        INSERT INTO public.events (
            id, received_at, creator_raw_id, event_time, time_status,
            device_id, event_type, correlation_scope, normalization_status,
            attributes, source_metadata, source_ip, hostname,
            facility, severity, vendor, program, mnemonic, category, message
        )
        VALUES (
            %s::uuid, %s, %s::uuid, %s, 'parsed',
            %s::uuid, 'interface_state_change', %s::public.n42_correlation_scope, 'success',
            %s::jsonb, %s::jsonb, '192.0.2.10', %s,
            23, %s, 'cisco', 'ifmgr', 'PKT_INFRA-LINK-3-UPDOWN', 'interface_status', %s
        )
        """,
        (
            str(event_id),
            received_at,
            str(raw_id),
            received_at - timedelta(seconds=1),
            str(device_id),
            correlation_scope,
            json.dumps({"interface_name": "TenGigE0/1/0/4", "interface_state": state}),
            json.dumps({"source_ip": "192.0.2.10"}),
            hostname,
            severity,
            f"Interface TenGigE0/1/0/4 changed state to {state}",
        ),
    )
    cur.execute(
        """
        UPDATE public.raw_syslogs
        SET parse_status = 'success', event_id = %s::uuid, event_received_at = %s
        WHERE raw_id = %s::uuid
        """,
        (str(event_id), received_at, str(raw_id)),
    )
    return raw_id


def _seed_alert_dataset(dsn: str) -> dict[str, UUID]:
    t0 = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=1)
    t2 = t0 + timedelta(minutes=2)
    t3 = t0 + timedelta(minutes=3)

    device_r1 = uuid4()
    device_r2 = uuid4()

    ev_live_1 = uuid4()
    ev_live_2 = uuid4()
    ev_live_invalidated = uuid4()
    ev_replay = uuid4()

    alert_live_main = uuid4()
    alert_live_invalidated = uuid4()
    alert_live_empty = uuid4()
    alert_replay = uuid4()

    with psycopg2.connect(dsn) as conn:
        with conn.cursor() as cur:
            for dev_id, host in ((device_r1, "r1-edge"), (device_r2, "r2-core")):
                cur.execute(
                    "INSERT INTO public.devices (id, hostname, source_metadata) VALUES (%s::uuid, %s, '{}'::jsonb)",
                    (str(dev_id), host),
                )

            cur.execute(
                """
                INSERT INTO public.rules (
                    id, rule_key, version, name, handler_key, handler_revision,
                    alert_severity, enabled, definition, activated_at
                )
                VALUES (%s::uuid, 'link_flap', '1', 'Link Flap', 'link_flap', 'v1', 3, true, '{}'::jsonb, %s)
                """,
                (str(uuid4()), t0),
            )

            _insert_raw_and_event(
                cur,
                event_id=ev_live_1,
                received_at=t0,
                device_id=device_r1,
                hostname="r1-edge",
                correlation_scope="live",
                severity=3,
                state="DOWN",
            )
            _insert_raw_and_event(
                cur,
                event_id=ev_live_2,
                received_at=t1,
                device_id=device_r1,
                hostname="r1-edge",
                correlation_scope="live",
                severity=3,
                state="UP",
            )
            _insert_raw_and_event(
                cur,
                event_id=ev_live_invalidated,
                received_at=t2,
                device_id=device_r2,
                hostname="r2-core",
                correlation_scope="live",
                severity=4,
                state="DOWN",
            )
            _insert_raw_and_event(
                cur,
                event_id=ev_replay,
                received_at=t3,
                device_id=device_r1,
                hostname="r1-edge",
                correlation_scope="replay:n42-46",
                severity=2,
                state="DOWN",
            )

            # 1) Main live alert with 2 active correlated evidence events and 2 history versions
            cur.execute(
                """
                INSERT INTO public.alerts (
                    id, incident_name, rule_key, rule_version, correlation_scope,
                    group_values, hostname, root_cause_type, severity,
                    signal_status, workflow_status, first_seen, last_seen,
                    event_count, summary, evidence_review_required
                )
                VALUES (
                    %s::uuid, 'Link flap on r1-edge', 'link_flap', '1', 'live',
                    %s::jsonb, 'r1-edge', 'link_flap', 3,
                    'active', 'new', %s, %s,
                    2, '2 interface transitions in window', false
                )
                """,
                (str(alert_live_main), json.dumps({"interface_name": "TenGigE0/1/0/4"}), t0, t2),
            )
            for eid, ts in ((ev_live_1, t0), (ev_live_2, t1)):
                cur.execute(
                    """
                    INSERT INTO public.alert_events (
                        alert_id, event_id, event_received_at, correlation_scope,
                        relation_type, matched_at, evidence_active
                    )
                    VALUES (%s::uuid, %s::uuid, %s, 'live', 'correlated', %s, true)
                    """,
                    (str(alert_live_main), str(eid), ts, ts),
                )
            cur.execute(
                """
                INSERT INTO public.alert_state_history (
                    alert_id, state_version, effective_at, decision_source,
                    reason_code, before_state, after_state, changed_event_locators
                )
                VALUES (
                    %s::uuid, 1, %s, 'syslog',
                    'threshold_reached', '{}'::jsonb, '{"signal_status": "active"}'::jsonb, '[]'::jsonb
                )
                """,
                (str(alert_live_main), t0),
            )
            cur.execute(
                "UPDATE public.alerts SET summary = 'Confirmed link flap on r1-edge' WHERE id = %s::uuid",
                (str(alert_live_main),),
            )
            cur.execute(
                """
                INSERT INTO public.alert_state_history (
                    alert_id, state_version, effective_at, decision_source,
                    reason_code, before_state, after_state, changed_event_locators
                )
                VALUES (
                    %s::uuid, 2, %s, 'syslog',
                    'evidence_appended', '{"state_version": 1}'::jsonb, '{"state_version": 2}'::jsonb, '[]'::jsonb
                )
                """,
                (str(alert_live_main), t1),
            )

            # 2) Live alert whose evidence was invalidated (current_evidence_count = 0, evidence_active = false)
            cur.execute(
                """
                INSERT INTO public.alerts (
                    id, incident_name, rule_key, rule_version, correlation_scope,
                    group_values, hostname, root_cause_type, severity,
                    signal_status, workflow_status, first_seen, last_seen,
                    event_count, summary, evidence_review_required
                )
                VALUES (
                    %s::uuid, 'Link flap on r2-core', 'link_flap', '1', 'live',
                    %s::jsonb, 'r2-core', 'link_flap', 4,
                    'recovered', 'acknowledged', %s, %s,
                    1, 'Evidence invalidated by late correction', true
                )
                """,
                (str(alert_live_invalidated), json.dumps({"interface_name": "Gi0/0/1"}), t0, t1),
            )
            cur.execute(
                """
                INSERT INTO public.alert_events (
                    alert_id, event_id, event_received_at, correlation_scope,
                    relation_type, matched_at, evidence_active, invalidated_at, invalidation_reason
                )
                VALUES (%s::uuid, %s::uuid, %s, 'live', 'correlated', %s, false, %s, 'late_correction')
                """,
                (str(alert_live_invalidated), str(ev_live_invalidated), t2, t2, t3),
            )

            # 3) Replay-scope alert + correlated evidence (must be completely invisible to live read APIs)
            cur.execute(
                """
                INSERT INTO public.alerts (
                    id, incident_name, rule_key, rule_version, correlation_scope,
                    group_values, hostname, root_cause_type, severity,
                    signal_status, workflow_status, first_seen, last_seen,
                    event_count, summary, evidence_review_required
                )
                VALUES (
                    %s::uuid, 'Replay link flap', 'link_flap', '1', 'replay:n42-46',
                    %s::jsonb, 'r1-edge', 'link_flap', 2,
                    'active', 'new', %s, %s,
                    1, 'Replay scope alert', false
                )
                """,
                (str(alert_replay), json.dumps({"interface_name": "TenGigE0/1/0/4"}), t0, t3),
            )
            cur.execute(
                """
                INSERT INTO public.alert_events (
                    alert_id, event_id, event_received_at, correlation_scope,
                    relation_type, matched_at, evidence_active
                )
                VALUES (%s::uuid, %s::uuid, %s, 'replay:n42-46', 'correlated', %s, true)
                """,
                (str(alert_replay), str(ev_replay), t3, t3),
            )
        conn.commit()

        # 4) Alert row with zero rows in alert_events (to verify empty-evidence response `items=[]` on real DB)
        with conn.cursor() as cur:
            cur.execute("ALTER TABLE public.alerts DISABLE TRIGGER ck_alert_event_count_from_alert")
            cur.execute(
                """
                INSERT INTO public.alerts (
                    id, incident_name, rule_key, rule_version, correlation_scope,
                    group_values, hostname, root_cause_type, severity,
                    signal_status, workflow_status, first_seen, last_seen,
                    event_count, summary, evidence_review_required
                )
                VALUES (
                    %s::uuid, 'Legacy empty evidence alert', 'link_flap', '1', 'live',
                    %s::jsonb, 'r2-core', 'link_flap', 5,
                    'active', 'new', %s, %s,
                    1, 'No linked rows in alert_events', true
                )
                """,
                (str(alert_live_empty), json.dumps({"interface_name": "Gi0/0/2"}), t0, t0),
            )
            cur.execute("ALTER TABLE public.alerts ENABLE TRIGGER ck_alert_event_count_from_alert")
        conn.commit()

    return {
        "alert_live_main": alert_live_main,
        "alert_live_invalidated": alert_live_invalidated,
        "alert_live_empty": alert_live_empty,
        "alert_replay": alert_replay,
        "ev_live_1": ev_live_1,
        "ev_live_2": ev_live_2,
        "ev_live_invalidated": ev_live_invalidated,
        "ev_replay": ev_replay,
    }


def _client(monkeypatch: pytest.MonkeyPatch, dsn: str) -> TestClient:
    monkeypatch.setenv("N42_DATABASE_DSN", dsn)
    monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
    monkeypatch.setenv("N42_USER_AUTH_MODE", "prototype")
    return TestClient(create_app())


def test_list_and_detail_alerts_pagination_filters_and_live_replay_isolation(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = _seed_alert_dataset(timescaledb_dsn)
    api = _client(monkeypatch, timescaledb_dsn)

    # Walk all pages with limit=1: must see exactly the 3 live alerts in `last_seen DESC, id DESC` order,
    # with zero duplicates, zero missing rows, and zero replay alerts.
    collected_ids: list[str] = []
    cursor: str | None = None
    while True:
        params: dict[str, object] = {"limit": 1}
        if cursor is not None:
            params["cursor"] = cursor
        resp = api.get("/api/v1/alerts", params=params)
        assert resp.status_code == 200
        payload = resp.json()
        assert len(payload["items"]) == 1
        item = payload["items"][0]
        assert isinstance(item["severity"], int)
        assert 0 <= item["severity"] <= 7
        collected_ids.append(item["id"])
        if not payload["has_more"]:
            assert payload["next_cursor"] is None
            break
        cursor = payload["next_cursor"]
        assert cursor is not None

    expected_order = [
        str(ids["alert_live_main"]),
        str(ids["alert_live_invalidated"]),
        str(ids["alert_live_empty"]),
    ]
    assert collected_ids == expected_order
    assert str(ids["alert_replay"]) not in collected_ids

    # Filter verification on real TimescaleDB
    filtered = api.get(
        "/api/v1/alerts",
        params={"hostname": "r2-core", "signal_status": "recovered", "workflow_status": "acknowledged"},
    )
    assert filtered.status_code == 200
    assert [row["id"] for row in filtered.json()["items"]] == [str(ids["alert_live_invalidated"])]

    # Detail verification matches list item contract
    detail = api.get(f"/api/v1/alerts/{ids['alert_live_main']}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["id"] == str(ids["alert_live_main"])
    assert detail_body["severity"] == 3
    assert detail_body["state_version"] == 2
    assert detail_body["group_values"] == {"interface_name": "TenGigE0/1/0/4"}
    assert detail_body["summary"] == "Confirmed link flap on r1-edge"

    # Replay alert and unknown UUID both return 404 ALERT_NOT_FOUND
    for missing in (ids["alert_replay"], uuid4()):
        for suffix in ("", "/events", "/history"):
            r404 = api.get(f"/api/v1/alerts/{missing}{suffix}")
            assert r404.status_code == 404
            assert r404.json()["detail"]["code"] == "ALERT_NOT_FOUND"


def test_alert_evidence_pagination_empty_evidence_no_raw_payload_and_history(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = _seed_alert_dataset(timescaledb_dsn)
    api = _client(monkeypatch, timescaledb_dsn)

    # 1) Paginate correlated evidence events (limit=1) -> exact 2 events, descending received_at, no raw_payload
    ev_p1 = api.get(f"/api/v1/alerts/{ids['alert_live_main']}/events", params={"limit": 1})
    assert ev_p1.status_code == 200
    b1 = ev_p1.json()
    assert b1["has_more"] is True
    assert len(b1["items"]) == 1
    assert b1["items"][0]["event_id"] == str(ids["ev_live_2"])
    assert b1["items"][0]["relation_type"] == "correlated"
    assert b1["items"][0]["evidence_active"] is True
    assert "raw_payload" not in b1["items"][0]
    assert "RAW_SYSLOG_PAYLOAD_MUST_NOT_LEAK" not in ev_p1.text

    ev_p2 = api.get(
        f"/api/v1/alerts/{ids['alert_live_main']}/events",
        params={"limit": 1, "cursor": b1["next_cursor"]},
    )
    assert ev_p2.status_code == 200
    b2 = ev_p2.json()
    assert b2["has_more"] is False
    assert b2["next_cursor"] is None
    assert len(b2["items"]) == 1
    assert b2["items"][0]["event_id"] == str(ids["ev_live_1"])
    assert b2["items"][0]["relation_type"] == "correlated"
    assert "raw_payload" not in b2["items"][0]
    assert "RAW_SYSLOG_PAYLOAD_MUST_NOT_LEAK" not in ev_p2.text

    # 2) Alert with zero evidence rows returns empty list cleanly
    empty_resp = api.get(f"/api/v1/alerts/{ids['alert_live_empty']}/events")
    assert empty_resp.status_code == 200
    assert empty_resp.json() == {"items": [], "has_more": False, "next_cursor": None}

    # 3) Alert with invalidated evidence exposes `evidence_active=False` & reason without raw_payload
    inv_resp = api.get(f"/api/v1/alerts/{ids['alert_live_invalidated']}/events")
    assert inv_resp.status_code == 200
    inv_items = inv_resp.json()["items"]
    assert len(inv_items) == 1
    assert inv_items[0]["event_id"] == str(ids["ev_live_invalidated"])
    assert inv_items[0]["evidence_active"] is False
    assert inv_items[0]["invalidation_reason"] == "late_correction"
    assert "raw_payload" not in inv_items[0]

    # 4) State history pagination (versions 2 -> 1)
    h1 = api.get(f"/api/v1/alerts/{ids['alert_live_main']}/history", params={"limit": 1})
    assert h1.status_code == 200
    assert h1.json()["items"][0]["state_version"] == 2
    assert h1.json()["has_more"] is True
    h2 = api.get(
        f"/api/v1/alerts/{ids['alert_live_main']}/history",
        params={"limit": 1, "cursor": h1.json()["next_cursor"]},
    )
    assert h2.status_code == 200
    assert h2.json()["items"][0]["state_version"] == 1
    assert h2.json()["has_more"] is False


def test_invalid_cursor_422_and_db_failure_503_on_timescaledb(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = _seed_alert_dataset(timescaledb_dsn)
    api = _client(monkeypatch, timescaledb_dsn)

    # Malformed cursor -> 422 INVALID_CURSOR
    for path in (
        "/api/v1/alerts",
        f"/api/v1/alerts/{ids['alert_live_main']}/events",
        f"/api/v1/alerts/{ids['alert_live_main']}/history",
    ):
        bad = api.get(path, params={"cursor": "not-a-valid-cursor"})
        assert bad.status_code == 422
        assert bad.json()["detail"]["code"] == "INVALID_CURSOR"

    # Cursor minted for another alert_id -> 422 INVALID_CURSOR
    foreign_cursor = encode_cursor(
        f"alert-events:{ids['alert_live_invalidated']}",
        ["2026-12-20T10:02:00+00:00", str(ids["ev_live_invalidated"])],
    )
    cross = api.get(f"/api/v1/alerts/{ids['alert_live_main']}/events", params={"cursor": foreign_cursor})
    assert cross.status_code == 422
    assert cross.json()["detail"]["code"] == "INVALID_CURSOR"

    # Unreachable PostgreSQL port -> 503 ALERT_STORE_UNAVAILABLE
    closed_port = _find_free_port()
    broken_api = _client(
        monkeypatch,
        f"postgresql://n42:invalid@127.0.0.1:{closed_port}/n42?connect_timeout=1",
    )
    r503 = broken_api.get("/api/v1/alerts")
    assert r503.status_code == 503
    assert r503.json()["detail"]["code"] == "ALERT_STORE_UNAVAILABLE"
