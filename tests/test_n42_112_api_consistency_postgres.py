"""Cross-API consistency verification for events, alerts, evidence, and raws (N42-112).

Verifies on a real isolated TimescaleDB Storage v2 database that:
- `events` list/detail return exact `(id, received_at)` locators, handle nullable `event_time`,
  return `409 AMBIGUOUS_EVENT_LOCATOR` when `(id, event_timestamp)` matches multiple `received_at`
  rows without `received_at`, and disambiguate accurately when `received_at` is supplied
- `alerts` list/detail and `alert_events` evidence reconcile field-by-field with SQL queries on
  `(event_id, event_received_at, correlation_scope)` and stored `(rule_key, rule_version)` revisions
- Alert filters, tie-breaker pagination, defensive empty-evidence read, invalid cursors (422),
  malformed IDs, and valid non-existent IDs (404) behave per contract
- Multi-scope (`live` vs `replay:*`) is enforced consistently across all read endpoints
- `raw_payload` is never exposed on `/events` or `/alerts/{id}/events`, and `/events/{id}/raws`
  requires both `N42_ENABLE_RAW_READ_API=true` and `raw.read` permission in local auth mode
"""

from __future__ import annotations

from datetime import datetime, timezone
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
from psycopg2.extras import RealDictCursor
import pytest

from app.main import create_app
from app.security import local_auth

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_FRESH = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_fresh.sql"
MIGRATION_ROLES = ROOT / "docker" / "migrations" / "20261210_n42_65_evidence_roles.sql"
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


@pytest.fixture(scope="module")
def timescaledb_server_dsn() -> Iterator[str]:
    base_dsn = os.getenv("N42_TEST_DB_DSN")
    if base_dsn:
        yield base_dsn
        return
    if not _docker_available():
        pytest.skip("Neither N42_TEST_DB_DSN nor Docker is available for N42-112 TimescaleDB consistency tests")

    port = _find_free_port()
    container = f"n42-112-consistency-{uuid4().hex[:8]}"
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
    db_name = f"n42_112_test_{uuid4().hex[:10]}"
    admin_conn = psycopg2.connect(timescaledb_server_dsn)
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    with admin_conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{db_name}"')
    admin_conn.close()

    test_dsn = make_dsn(timescaledb_server_dsn, dbname=db_name)
    try:
        with psycopg2.connect(test_dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(MIGRATION_FRESH.read_text(encoding="utf-8"))
                cur.execute(MIGRATION_ROLES.read_text(encoding="utf-8"))
                cur.execute(MIGRATION_EVENTS_IDX.read_text(encoding="utf-8"))
            conn.commit()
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
    raw_id: UUID,
    received_at: datetime,
    event_time: datetime | None,
    time_status: str,
    device_id: UUID,
    hostname: str,
    correlation_scope: str,
    raw_payload: str,
    severity: int | None = 3,
    state: str = "DOWN",
    message: str | None = None,
) -> UUID:
    msg = message or f"Interface TenGigE0/1/0/4 changed state to {state}"
    cur.execute(
        """
        INSERT INTO public.raw_syslogs (
            raw_id, raw_payload, received_at, ingest_source,
            correlation_scope, source_metadata, parse_status
        )
        VALUES (%s::uuid, %s, %s, 'udp', %s::public.n42_correlation_scope, %s::jsonb, 'pending')
        """,
        (str(raw_id), raw_payload, received_at, correlation_scope, json.dumps({"source_ip": "192.0.2.10"})),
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
            %s::uuid, %s, %s::uuid, %s, %s,
            %s::uuid, 'interface_state_change', %s::public.n42_correlation_scope, 'success',
            %s::jsonb, %s::jsonb, '192.0.2.10', %s,
            23, %s, 'cisco', 'ifmgr', 'PKT_INFRA-LINK-3-UPDOWN', 'interface_status', %s
        )
        """,
        (
            str(event_id),
            received_at,
            str(raw_id),
            event_time,
            time_status,
            str(device_id),
            correlation_scope,
            json.dumps({"interface_name": "TenGigE0/1/0/4", "interface_state": state}),
            json.dumps({"source_ip": "192.0.2.10"}),
            hostname,
            severity,
            msg,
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


def _seed_consistency_dataset(dsn: str) -> dict[str, object]:
    """Fixed deterministic dataset covering tie timestamps, ambiguous locators, null event_time,
    multiple rule revisions, multi/empty evidence, and two correlation scopes."""
    t_tie = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
    t_older = datetime(2026, 12, 24, 9, 55, 0, tzinfo=timezone.utc)
    t_ambig_ev = datetime(2026, 12, 24, 9, 50, 0, tzinfo=timezone.utc)
    t_ambig_rx1 = datetime(2026, 12, 24, 9, 50, 1, tzinfo=timezone.utc)
    t_ambig_rx2 = datetime(2026, 12, 24, 9, 50, 2, tzinfo=timezone.utc)
    t_replay = datetime(2026, 12, 24, 10, 5, 0, tzinfo=timezone.utc)

    ev_tie_low = UUID("11111111-1111-4111-8111-111111111111")
    ev_tie_high = UUID("22222222-2222-4222-8222-222222222222")
    ev_null_time = UUID("33333333-3333-4333-8333-333333333333")
    ev_replay = UUID("44444444-4444-4444-8444-444444444444")
    ev_ambig = UUID("55555555-5555-4555-8555-555555555555")

    raw_tie_low = UUID("01111111-1111-4111-8111-111111111111")
    raw_tie_high = UUID("02222222-2222-4222-8222-222222222222")
    raw_null = UUID("03333333-3333-4333-8333-333333333333")
    raw_replay = UUID("04444444-4444-4444-8444-444444444444")
    raw_ambig_1 = UUID("05555555-5555-4555-8555-555555555551")
    raw_ambig_2 = UUID("05555555-5555-4555-8555-555555555552")

    alert_tie_low = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    alert_tie_high = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
    alert_empty = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
    alert_replay = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")

    device_r1 = UUID("99999999-9999-4999-8999-999999999999")
    device_r2 = UUID("88888888-8888-4888-8888-888888888888")

    with psycopg2.connect(dsn) as conn:
        with conn.cursor() as cur:
            for dev_id, host in ((device_r1, "r1-consistency"), (device_r2, "r2-consistency")):
                cur.execute(
                    "INSERT INTO public.devices (id, hostname, source_metadata) " "VALUES (%s::uuid, %s, '{}'::jsonb)",
                    (str(dev_id), host),
                )

            # Two distinct rule revisions to verify alert detail / list revision traceability
            for r_key, r_ver, r_name, h_key, h_rev, sev in (
                ("link_flap", "v2-consistency", "Link Flap", "link_flap", "rev-2", 3),
                ("bgp_peer_down", "v1-baseline", "BGP Peer Down", "bgp_peer_down", "rev-1", 2),
            ):
                cur.execute(
                    """
                    INSERT INTO public.rules (
                        id, rule_key, version, name, handler_key, handler_revision,
                        alert_severity, enabled, definition, activated_at
                    )
                    VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, true, '{}'::jsonb, %s)
                    """,
                    (str(uuid4()), r_key, r_ver, r_name, h_key, h_rev, sev, t_ambig_ev),
                )

            _insert_raw_and_event(
                cur,
                event_id=ev_tie_low,
                raw_id=raw_tie_low,
                received_at=t_tie,
                event_time=t_tie,
                time_status="parsed",
                device_id=device_r1,
                hostname="r1-consistency",
                correlation_scope="live",
                raw_payload="<187>r1-consistency SECRET_RAW_TIE_LOW",
                severity=3,
                state="DOWN",
            )
            _insert_raw_and_event(
                cur,
                event_id=ev_tie_high,
                raw_id=raw_tie_high,
                received_at=t_tie,
                event_time=t_tie,
                time_status="parsed",
                device_id=device_r1,
                hostname="r1-consistency",
                correlation_scope="live",
                raw_payload="<187>r1-consistency SECRET_RAW_TIE_HIGH",
                severity=3,
                state="UP",
            )
            _insert_raw_and_event(
                cur,
                event_id=ev_null_time,
                raw_id=raw_null,
                received_at=t_older,
                event_time=None,
                time_status="unknown",
                device_id=device_r1,
                hostname="r1-consistency",
                correlation_scope="live",
                raw_payload="r1-consistency SECRET_RAW_NULL_TIME",
                severity=None,
                state="DOWN",
            )
            # Two live events sharing (id=ev_ambig, event_time=09:50:00Z) with distinct received_at
            _insert_raw_and_event(
                cur,
                event_id=ev_ambig,
                raw_id=raw_ambig_1,
                received_at=t_ambig_rx1,
                event_time=t_ambig_ev,
                time_status="parsed",
                device_id=device_r2,
                hostname="r2-consistency",
                correlation_scope="live",
                raw_payload="<186>r2-consistency SECRET_RAW_AMBIG_RX1",
                severity=2,
                state="DOWN",
                message="Ambiguous locator delivery rx1 DOWN",
            )
            _insert_raw_and_event(
                cur,
                event_id=ev_ambig,
                raw_id=raw_ambig_2,
                received_at=t_ambig_rx2,
                event_time=t_ambig_ev,
                time_status="parsed",
                device_id=device_r2,
                hostname="r2-consistency",
                correlation_scope="live",
                raw_payload="<186>r2-consistency SECRET_RAW_AMBIG_RX2",
                severity=2,
                state="UP",
                message="Ambiguous locator delivery rx2 UP",
            )
            _insert_raw_and_event(
                cur,
                event_id=ev_replay,
                raw_id=raw_replay,
                received_at=t_replay,
                event_time=t_replay,
                time_status="parsed",
                device_id=device_r1,
                hostname="r1-consistency",
                correlation_scope="replay:n42-112",
                raw_payload="<187>r1-consistency SECRET_RAW_REPLAY",
                severity=2,
                state="DOWN",
            )

            # Alert 1 (tie last_seen=t_tie, higher UUID, rule link_flap@v2-consistency): 3 evidence events
            cur.execute(
                """
                INSERT INTO public.alerts (
                    id, incident_name, rule_key, rule_version, correlation_scope,
                    group_values, hostname, root_cause_type, severity,
                    signal_status, workflow_status, first_seen, last_seen,
                    event_count, summary, evidence_review_required
                )
                VALUES (
                    %s::uuid, 'Link flap high', 'link_flap', 'v2-consistency', 'live',
                    '{"interface_name": "TenGigE0/1/0/4", "slot": "high"}'::jsonb,
                    'r1-consistency', 'link_flap', 3, 'active', 'new', %s, %s,
                    3, 'Multi-evidence tie test', false
                )
                """,
                (str(alert_tie_high), t_older, t_tie),
            )
            for eid, ts, rel in (
                (ev_tie_high, t_tie, "trigger"),
                (ev_tie_low, t_tie, "correlated"),
                (ev_null_time, t_older, "supporting_down"),
            ):
                cur.execute(
                    """
                    INSERT INTO public.alert_events (
                        alert_id, event_id, event_received_at, correlation_scope,
                        relation_type, matched_at, evidence_active
                    )
                    VALUES (%s::uuid, %s::uuid, %s, 'live', %s, %s, true)
                    """,
                    (str(alert_tie_high), str(eid), ts, rel, ts),
                )

            # Alert 2 (tie last_seen=t_tie, lower UUID, rule bgp_peer_down@v1-baseline, host r2-consistency):
            # Links ONLY (ev_ambig, t_ambig_rx2) to prove composite locator join does not mix up t_ambig_rx1
            cur.execute(
                """
                INSERT INTO public.alerts (
                    id, incident_name, rule_key, rule_version, correlation_scope,
                    group_values, hostname, root_cause_type, severity,
                    signal_status, workflow_status, first_seen, last_seen,
                    event_count, summary, evidence_review_required
                )
                VALUES (
                    %s::uuid, 'BGP peer flap low', 'bgp_peer_down', 'v1-baseline', 'live',
                    '{"peer_ip": "192.0.2.254", "slot": "low"}'::jsonb,
                    'r2-consistency', 'bgp_peer_down', 2, 'recovered', 'acknowledged', %s, %s,
                    1, 'Disambiguated evidence locator test', false
                )
                """,
                (str(alert_tie_low), t_ambig_rx2, t_tie),
            )
            cur.execute(
                """
                INSERT INTO public.alert_events (
                    alert_id, event_id, event_received_at, correlation_scope,
                    relation_type, matched_at, evidence_active
                )
                VALUES (%s::uuid, %s::uuid, %s, 'live', 'correlated', %s, true)
                """,
                (str(alert_tie_low), str(ev_ambig), t_ambig_rx2, t_ambig_rx2),
            )

            # Alert 3: Replay scope (must be invisible to all live APIs)
            cur.execute(
                """
                INSERT INTO public.alerts (
                    id, incident_name, rule_key, rule_version, correlation_scope,
                    group_values, hostname, root_cause_type, severity,
                    signal_status, workflow_status, first_seen, last_seen,
                    event_count, summary, evidence_review_required
                )
                VALUES (
                    %s::uuid, 'Replay alert', 'link_flap', 'v2-consistency', 'replay:n42-112',
                    '{"interface_name": "TenGigE0/1/0/4"}'::jsonb,
                    'r1-consistency', 'link_flap', 2, 'active', 'new', %s, %s,
                    1, 'Hidden replay scope', false
                )
                """,
                (str(alert_replay), t_replay, t_replay),
            )
            cur.execute(
                """
                INSERT INTO public.alert_events (
                    alert_id, event_id, event_received_at, correlation_scope,
                    relation_type, matched_at, evidence_active
                )
                VALUES (%s::uuid, %s::uuid, %s, 'replay:n42-112', 'correlated', %s, true)
                """,
                (str(alert_replay), str(ev_replay), t_replay, t_replay),
            )
        conn.commit()

        # Alert 4 (defensive read fixture for inconsistent/legacy empty-evidence state):
        # Storage v2 enforces ck_alert_event_count_from_alert on normal writes; we temporarily
        # disable that trigger during fixture setup solely to verify defensive API read behavior.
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
                    %s::uuid, 'Empty evidence alert', 'link_flap', 'v2-consistency', 'live',
                    '{"interface_name": "Gi0/0/9"}'::jsonb,
                    'r1-consistency', 'link_flap', 5, 'active', 'new', %s, %s,
                    1, 'Inconsistent zero-evidence row defensive read test', true
                )
                """,
                (str(alert_empty), t_older, t_older),
            )
            cur.execute("ALTER TABLE public.alerts ENABLE TRIGGER ck_alert_event_count_from_alert")
        conn.commit()

    return {
        "t_tie": t_tie,
        "t_older": t_older,
        "t_ambig_ev": t_ambig_ev,
        "t_ambig_rx1": t_ambig_rx1,
        "t_ambig_rx2": t_ambig_rx2,
        "t_replay": t_replay,
        "ev_tie_low": ev_tie_low,
        "ev_tie_high": ev_tie_high,
        "ev_null_time": ev_null_time,
        "ev_ambig": ev_ambig,
        "ev_replay": ev_replay,
        "raw_tie_low": raw_tie_low,
        "raw_tie_high": raw_tie_high,
        "raw_null": raw_null,
        "raw_ambig_1": raw_ambig_1,
        "raw_ambig_2": raw_ambig_2,
        "raw_replay": raw_replay,
        "alert_tie_low": alert_tie_low,
        "alert_tie_high": alert_tie_high,
        "alert_empty": alert_empty,
        "alert_replay": alert_replay,
    }


def _client(
    monkeypatch: pytest.MonkeyPatch,
    dsn: str,
    *,
    enable_raws: bool = True,
    auth_mode: str = "prototype",
) -> TestClient:
    monkeypatch.setenv("N42_DATABASE_DSN", dsn)
    monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
    monkeypatch.setenv("N42_ENABLE_RAW_READ_API", "true" if enable_raws else "false")
    monkeypatch.setenv("N42_USER_AUTH_MODE", auth_mode)
    if auth_mode == "local":
        monkeypatch.setenv("N42_USER_AUTH_ORIGIN", "https://lab.example.test")
    return TestClient(create_app())


def _fetch_sql_rows(dsn: str, query: str, params: tuple = ()) -> list[dict]:
    with psycopg2.connect(dsn) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query, params)
            return [dict(row) for row in cur.fetchall()]


def test_n42_112_events_pagination_nullable_time_and_ambiguous_locator(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = _seed_consistency_dataset(timescaledb_dsn)
    api = _client(monkeypatch, timescaledb_dsn, enable_raws=True)

    # 1. Paginate all live events with limit=1 and reconcile item-by-item with Storage v2 SQL
    ev_items: list[dict] = []
    ev_cursor: str | None = None
    while True:
        params: dict[str, object] = {
            "from": "2026-12-24T09:00:00Z",
            "to": "2026-12-24T11:00:00Z",
            "limit": 1,
        }
        if ev_cursor is not None:
            params["cursor"] = ev_cursor
        resp = api.get("/api/v1/events", params=params)
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["items"]) == 1
        assert "raw_payload" not in body["items"][0]
        assert "SECRET_RAW_" not in resp.text
        ev_items.append(body["items"][0])
        if not body["has_more"]:
            assert body["next_cursor"] is None
            break
        ev_cursor = body["next_cursor"]

    sql_events = _fetch_sql_rows(
        timescaledb_dsn,
        """
        SELECT id::text AS id, received_at, event_time, effective_ts,
               time_status, hostname, severity, message, attributes
        FROM public.events
        WHERE correlation_scope = 'live'
          AND effective_ts >= '2026-12-24T09:00:00Z'::timestamptz
          AND effective_ts < '2026-12-24T11:00:00Z'::timestamptz
        ORDER BY effective_ts DESC, received_at DESC, id DESC
        """,
    )
    assert len(ev_items) == len(sql_events) == 5
    for api_item, sql_row in zip(ev_items, sql_events):
        assert api_item["id"] == sql_row["id"]
        assert datetime.fromisoformat(api_item["received_at"]) == sql_row["received_at"]
        assert datetime.fromisoformat(api_item["event_timestamp"]) == sql_row["effective_ts"]
        assert api_item["hostname"] == sql_row["hostname"]
        assert api_item["severity"] == sql_row["severity"]
        assert api_item["message"] == sql_row["message"]
        assert api_item["state"] == sql_row["attributes"]["interface_state"]

    # Verify nullable event_time fallback contract
    null_item = ev_items[2]
    assert null_item["id"] == str(seed["ev_null_time"])
    assert null_item["timestamp_origin"] == "RECEIVED_FALLBACK"
    assert datetime.fromisoformat(null_item["event_timestamp"]) == seed["t_older"]
    assert datetime.fromisoformat(null_item["received_at"]) == seed["t_older"]

    # 2. Ambiguous (id, event_timestamp) with distinct received_at -> 409 without received_at, 200 with received_at
    ambig_resp = api.get(
        f"/api/v1/events/{seed['ev_ambig']}",
        params={"event_timestamp": "2026-12-24T09:50:00Z"},
    )
    assert ambig_resp.status_code == 409
    assert ambig_resp.json()["detail"]["code"] == "AMBIGUOUS_EVENT_LOCATOR"

    rx1_resp = api.get(
        f"/api/v1/events/{seed['ev_ambig']}",
        params={"event_timestamp": "2026-12-24T09:50:00Z", "received_at": "2026-12-24T09:50:01Z"},
    )
    assert rx1_resp.status_code == 200
    assert rx1_resp.json()["state"] == "DOWN"
    assert rx1_resp.json()["message"] == "Ambiguous locator delivery rx1 DOWN"
    assert datetime.fromisoformat(rx1_resp.json()["received_at"]) == seed["t_ambig_rx1"]
    assert "raw_payload" not in rx1_resp.json()

    rx2_resp = api.get(
        f"/api/v1/events/{seed['ev_ambig']}",
        params={"event_timestamp": "2026-12-24T09:50:00Z", "received_at": "2026-12-24T09:50:02Z"},
    )
    assert rx2_resp.status_code == 200
    assert rx2_resp.json()["state"] == "UP"
    assert rx2_resp.json()["message"] == "Ambiguous locator delivery rx2 UP"
    assert datetime.fromisoformat(rx2_resp.json()["received_at"]) == seed["t_ambig_rx2"]

    # Unique locators resolve without received_at
    for uid, ts in (
        (seed["ev_tie_high"], "2026-12-24T10:00:00Z"),
        (seed["ev_tie_low"], "2026-12-24T10:00:00Z"),
        (seed["ev_null_time"], "2026-12-24T09:55:00Z"),
    ):
        det = api.get(f"/api/v1/events/{uid}", params={"event_timestamp": ts})
        assert det.status_code == 200
        assert det.json()["id"] == str(uid)
        assert "raw_payload" not in det.json()


def test_n42_112_alerts_detail_revision_filters_and_evidence_sql_reconciliation(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = _seed_consistency_dataset(timescaledb_dsn)
    api = _client(monkeypatch, timescaledb_dsn, enable_raws=True)

    # 1. Alerts list pagination across tie `last_seen` reconciled against SQL
    al_items: list[dict] = []
    al_cursor: str | None = None
    while True:
        params: dict[str, object] = {"limit": 1}
        if al_cursor is not None:
            params["cursor"] = al_cursor
        resp = api.get("/api/v1/alerts", params=params)
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["items"]) == 1
        al_items.append(body["items"][0])
        if not body["has_more"]:
            assert body["next_cursor"] is None
            break
        al_cursor = body["next_cursor"]

    sql_alerts = _fetch_sql_rows(
        timescaledb_dsn,
        """
        SELECT a.id::text AS id, a.incident_name, a.rule_key, a.rule_version,
               a.group_values, a.hostname, a.severity, a.signal_status,
               a.workflow_status, a.state_version, a.first_seen, a.last_seen,
               a.event_count, a.summary, a.evidence_review_required
        FROM public.alerts a
        JOIN public.rules r ON r.rule_key = a.rule_key AND r.version = a.rule_version
        WHERE a.correlation_scope = 'live'
        ORDER BY a.last_seen DESC, a.id DESC
        """,
    )
    assert len(al_items) == len(sql_alerts) == 3
    assert [item["id"] for item in al_items] == [row["id"] for row in sql_alerts]

    # 2. Alert detail endpoint reconciled field-by-field with stored alerts + rules revision
    for sql_row in sql_alerts:
        detail_resp = api.get(f"/api/v1/alerts/{sql_row['id']}")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["id"] == sql_row["id"]
        assert detail["incident_name"] == sql_row["incident_name"]
        assert detail["rule_key"] == sql_row["rule_key"]
        assert detail["rule_version"] == sql_row["rule_version"]
        assert detail["group_values"] == sql_row["group_values"]
        assert detail["hostname"] == sql_row["hostname"]
        assert detail["severity"] == sql_row["severity"]
        assert detail["signal_status"] == sql_row["signal_status"]
        assert detail["workflow_status"] == sql_row["workflow_status"]
        assert detail["state_version"] == sql_row["state_version"]
        assert detail["event_count"] == sql_row["event_count"]
        assert detail["summary"] == sql_row["summary"]
        assert detail["evidence_review_required"] == sql_row["evidence_review_required"]

    # 3. Alert list filters reconciled with SQL
    filter_cases = [
        ({"hostname": "r2-consistency"}, [str(seed["alert_tie_low"])]),
        ({"rule_key": "bgp_peer_down"}, [str(seed["alert_tie_low"])]),
        ({"signal_status": "recovered", "workflow_status": "acknowledged"}, [str(seed["alert_tie_low"])]),
        (
            {"signal_status": "active", "hostname": "r1-consistency"},
            [str(seed["alert_tie_high"]), str(seed["alert_empty"])],
        ),
        ({"from": "2026-12-24T09:55:00Z", "to": "2026-12-24T10:00:00Z"}, [str(seed["alert_empty"])]),
    ]
    for filter_params, expected_ids in filter_cases:
        f_resp = api.get("/api/v1/alerts", params=filter_params)
        assert f_resp.status_code == 200
        assert [item["id"] for item in f_resp.json()["items"]] == expected_ids

    # 4. Evidence pagination reconciled item-by-item with SQL on (event_id, event_received_at, correlation_scope)
    linked_items: list[dict] = []
    ae_cursor: str | None = None
    while True:
        params = {"limit": 1}
        if ae_cursor is not None:
            params["cursor"] = ae_cursor
        resp = api.get(f"/api/v1/alerts/{seed['alert_tie_high']}/events", params=params)
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["items"]) == 1
        assert "raw_payload" not in body["items"][0]
        assert "SECRET_RAW_" not in resp.text
        linked_items.append(body["items"][0])
        if not body["has_more"]:
            assert body["next_cursor"] is None
            break
        ae_cursor = body["next_cursor"]

    sql_evidence_high = _fetch_sql_rows(
        timescaledb_dsn,
        """
        SELECT ae.event_id::text AS event_id, ae.event_received_at, ae.correlation_scope,
               ae.relation_type, ae.evidence_active, e.event_time,
               COALESCE(e.event_time, e.received_at) AS effective_ts,
               e.time_status, e.hostname, e.severity, e.message, e.attributes
        FROM public.alert_events ae
        JOIN public.events e
          ON e.id = ae.event_id
         AND e.received_at = ae.event_received_at
         AND e.correlation_scope = ae.correlation_scope
        WHERE ae.alert_id = %s::uuid
          AND ae.correlation_scope = 'live'
        ORDER BY ae.event_received_at DESC, ae.event_id DESC
        """,
        (str(seed["alert_tie_high"]),),
    )
    assert len(linked_items) == len(sql_evidence_high) == 3
    for api_ev, sql_ev in zip(linked_items, sql_evidence_high):
        assert api_ev["event_id"] == sql_ev["event_id"]
        assert datetime.fromisoformat(api_ev["event_received_at"]) == sql_ev["event_received_at"]
        assert api_ev["relation_type"] == sql_ev["relation_type"]
        assert api_ev["evidence_active"] == sql_ev["evidence_active"]
        if sql_ev["event_time"] is None:
            assert api_ev["event_time"] is None
        else:
            assert datetime.fromisoformat(api_ev["event_time"]) == sql_ev["event_time"]
        assert datetime.fromisoformat(api_ev["effective_ts"]) == sql_ev["effective_ts"]
        assert api_ev["hostname"] == sql_ev["hostname"]
        assert api_ev["severity"] == sql_ev["severity"]
        assert api_ev["message"] == sql_ev["message"]

    # Alert 2 links ONLY (ev_ambig, t_ambig_rx2) -> verify composite join does not leak t_ambig_rx1
    ambig_ev_resp = api.get(f"/api/v1/alerts/{seed['alert_tie_low']}/events")
    assert ambig_ev_resp.status_code == 200
    ambig_ev_items = ambig_ev_resp.json()["items"]
    assert len(ambig_ev_items) == 1
    assert ambig_ev_items[0]["event_id"] == str(seed["ev_ambig"])
    assert datetime.fromisoformat(ambig_ev_items[0]["event_received_at"]) == seed["t_ambig_rx2"]
    assert ambig_ev_items[0]["message"] == "Ambiguous locator delivery rx2 UP"
    assert ambig_ev_items[0]["attributes"]["interface_state"] == "UP"

    # Defensive read on inconsistent empty-evidence row returns 200 with empty items
    assert api.get(f"/api/v1/alerts/{seed['alert_empty']}/events").json() == {
        "items": [],
        "has_more": False,
        "next_cursor": None,
    }


def test_n42_112_error_matrix_invalid_cursors_malformed_and_missing_ids(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = _seed_consistency_dataset(timescaledb_dsn)
    api = _client(monkeypatch, timescaledb_dsn, enable_raws=True)

    # 1. Invalid cursors on events, alerts, and alert evidence -> 422
    bad_ev = api.get(
        "/api/v1/events",
        params={"from": "2026-12-24T09:00:00Z", "to": "2026-12-24T11:00:00Z", "cursor": "bad-cursor"},
    )
    assert bad_ev.status_code == 422
    assert bad_ev.json()["detail"]["code"] == "INVALID_CURSOR"

    ev_page1 = api.get(
        "/api/v1/events",
        params={"from": "2026-12-24T09:00:00Z", "to": "2026-12-24T11:00:00Z", "limit": 1},
    ).json()
    ev_mismatch = api.get(
        "/api/v1/events",
        params={
            "from": "2026-12-24T09:00:00Z",
            "to": "2026-12-24T11:00:00Z",
            "hostname": "r2-consistency",
            "cursor": ev_page1["next_cursor"],
        },
    )
    assert ev_mismatch.status_code == 422
    assert ev_mismatch.json()["detail"]["code"] == "CURSOR_FILTER_MISMATCH"

    bad_al = api.get("/api/v1/alerts", params={"cursor": "bad-cursor"})
    assert bad_al.status_code == 422
    assert bad_al.json()["detail"]["code"] == "INVALID_CURSOR"

    al_page1 = api.get("/api/v1/alerts", params={"limit": 1}).json()
    al_mismatch = api.get(
        "/api/v1/alerts",
        params={"hostname": "r2-consistency", "cursor": al_page1["next_cursor"]},
    )
    assert al_mismatch.status_code == 422
    assert al_mismatch.json()["detail"]["code"] == "INVALID_CURSOR"

    bad_ae = api.get(f"/api/v1/alerts/{seed['alert_tie_high']}/events", params={"cursor": "bad-cursor"})
    assert bad_ae.status_code == 422
    assert bad_ae.json()["detail"]["code"] == "INVALID_CURSOR"

    ae_page1 = api.get(f"/api/v1/alerts/{seed['alert_tie_high']}/events", params={"limit": 1}).json()
    ae_cross = api.get(
        f"/api/v1/alerts/{seed['alert_tie_low']}/events",
        params={"cursor": ae_page1["next_cursor"]},
    )
    assert ae_cross.status_code == 422
    assert ae_cross.json()["detail"]["code"] == "INVALID_CURSOR"

    # 2. Malformed UUIDs: FastAPI UUID path annotations return 422; `/{id:uuid}` converter returns 404
    for path_422, q_params in (
        ("/api/v1/alerts/not-a-uuid", {}),
        ("/api/v1/alerts/not-a-uuid/events", {}),
        ("/api/v1/alerts/not-a-uuid/history", {}),
        ("/api/v1/events/not-a-uuid/raws", {"received_at": "2026-12-24T10:00:00Z"}),
    ):
        r422 = api.get(path_422, params=q_params)
        assert r422.status_code == 422
        assert r422.json()["detail"][0]["type"] == "uuid_parsing"

    r_ev_malformed = api.get(
        "/api/v1/events/not-a-uuid",
        params={"event_timestamp": "2026-12-24T10:00:00Z"},
    )
    assert r_ev_malformed.status_code == 404

    # 3. Valid non-existent UUID and replay-scope UUIDs -> 404 with contract error codes
    missing_id = UUID("ffffffff-ffff-4fff-8fff-ffffffffffff")
    for missing_ev, ts in (
        (missing_id, "2026-12-24T10:00:00Z"),
        (seed["ev_replay"], "2026-12-24T10:05:00Z"),
    ):
        ev_404 = api.get(f"/api/v1/events/{missing_ev}", params={"event_timestamp": ts})
        assert ev_404.status_code == 404
        assert ev_404.json()["detail"]["code"] == "EVENT_NOT_FOUND"

        raw_404 = api.get(f"/api/v1/events/{missing_ev}/raws", params={"received_at": ts})
        assert raw_404.status_code == 404
        assert raw_404.json()["detail"]["code"] == "EVENT_NOT_FOUND"

    for missing_al in (missing_id, seed["alert_replay"]):
        for suffix in ("", "/events", "/history"):
            al_404 = api.get(f"/api/v1/alerts/{missing_al}{suffix}")
            assert al_404.status_code == 404
            assert al_404.json()["detail"]["code"] == "ALERT_NOT_FOUND"


def test_n42_112_raw_payload_only_exposed_via_authorized_raws_endpoint(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = _seed_consistency_dataset(timescaledb_dsn)

    # 1. When N42_ENABLE_RAW_READ_API=false, /raws is disabled (404)
    api_no_raw = _client(monkeypatch, timescaledb_dsn, enable_raws=False)
    assert (
        api_no_raw.get(
            f"/api/v1/events/{seed['ev_tie_high']}/raws",
            params={"received_at": "2026-12-24T10:00:00Z"},
        ).status_code
        == 404
    )

    # 2. In local auth mode, user without `raw.read` can read /events and /alerts/*/events, but gets 403 on /raws
    api_local = _client(monkeypatch, timescaledb_dsn, enable_raws=True, auth_mode="local")
    actor = {
        "id": "qa-user",
        "authenticated_at": datetime.now(timezone.utc),
        "permissions": {"event.read", "alert.read"},
    }
    monkeypatch.setattr(local_auth, "resolve", lambda _token: actor)
    monkeypatch.setattr(local_auth, "has_permission", lambda a, perm: perm in a["permissions"])

    assert (
        api_local.get(
            "/api/v1/events",
            params={"from": "2026-12-24T09:00:00Z", "to": "2026-12-24T11:00:00Z"},
        ).status_code
        == 200
    )
    assert api_local.get(f"/api/v1/alerts/{seed['alert_tie_high']}/events").status_code == 200
    assert (
        api_local.get(
            f"/api/v1/events/{seed['ev_tie_high']}/raws",
            params={"received_at": "2026-12-24T10:00:00Z"},
        ).status_code
        == 403
    )

    # 3. Granting `raw.read` returns exact raw_id and raw_payload for each `(event_id, received_at)` locator
    actor["permissions"] = {"event.read", "alert.read", "raw.read"}
    for ev_id, rx_str, expected_raw_id, expected_payload in (
        (seed["ev_tie_high"], "2026-12-24T10:00:00Z", seed["raw_tie_high"], "<187>r1-consistency SECRET_RAW_TIE_HIGH"),
        (seed["ev_ambig"], "2026-12-24T09:50:01Z", seed["raw_ambig_1"], "<186>r2-consistency SECRET_RAW_AMBIG_RX1"),
        (seed["ev_ambig"], "2026-12-24T09:50:02Z", seed["raw_ambig_2"], "<186>r2-consistency SECRET_RAW_AMBIG_RX2"),
    ):
        raw_ok = api_local.get(
            f"/api/v1/events/{ev_id}/raws",
            params={"received_at": rx_str},
        )
        assert raw_ok.status_code == 200
        raw_body = raw_ok.json()
        assert raw_body["total"] == 1
        assert raw_body["items"][0]["raw_id"] == str(expected_raw_id)
        assert raw_body["items"][0]["raw_payload"] == expected_payload
        assert raw_body["items"][0]["is_creator"] is True

    assert (
        api_local.get(
            f"/api/v1/events/{seed['ev_replay']}/raws",
            params={"received_at": "2026-12-24T10:05:00Z"},
        ).status_code
        == 404
    )
