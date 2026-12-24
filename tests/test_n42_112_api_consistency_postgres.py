"""Cross-API consistency verification for events, alerts, evidence, and raws (N42-112).

Verifies on a real isolated TimescaleDB Storage v2 database that:
- `events` list/detail return exact `(id, received_at)` locators and nullable `event_time`
- `alerts` and `alert_events` trace to the exact `events` locators and `rules` revisions
- Tie-breaker pagination (same timestamp, different IDs) never drops or duplicates items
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
    received_at: datetime,
    event_time: datetime | None,
    time_status: str,
    device_id: UUID,
    hostname: str,
    correlation_scope: str,
    raw_payload: str,
    severity: int | None = 3,
    state: str = "DOWN",
) -> UUID:
    raw_id = uuid4()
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


def _seed_consistency_dataset(dsn: str) -> dict[str, object]:
    """Fixed deterministic dataset covering tie timestamps, null event_time, multi/empty evidence, and two scopes."""
    t_tie = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
    t_older = datetime(2026, 12, 24, 9, 55, 0, tzinfo=timezone.utc)
    t_replay = datetime(2026, 12, 24, 10, 5, 0, tzinfo=timezone.utc)

    # Sort deterministic UUIDs so tie-breaker order is explicit
    ev_tie_low = UUID("11111111-1111-4111-8111-111111111111")
    ev_tie_high = UUID("22222222-2222-4222-8222-222222222222")
    ev_null_time = UUID("33333333-3333-4333-8333-333333333333")
    ev_replay = UUID("44444444-4444-4444-8444-444444444444")

    alert_tie_low = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    alert_tie_high = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
    alert_empty = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
    alert_replay = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")

    device_id = UUID("99999999-9999-4999-8999-999999999999")

    with psycopg2.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO public.devices (id, hostname, source_metadata) "
                "VALUES (%s::uuid, 'r1-consistency', '{}'::jsonb)",
                (str(device_id),),
            )
            cur.execute(
                """
                INSERT INTO public.rules (
                    id, rule_key, version, name, handler_key, handler_revision,
                    alert_severity, enabled, definition, activated_at
                )
                VALUES (
                    %s::uuid, 'link_flap', 'v2-consistency', 'Link Flap',
                    'link_flap', 'rev-2', 3, true, '{}'::jsonb, %s
                )
                """,
                (str(uuid4()), t_older),
            )

            raw_tie_low = _insert_raw_and_event(
                cur,
                event_id=ev_tie_low,
                received_at=t_tie,
                event_time=t_tie,
                time_status="parsed",
                device_id=device_id,
                hostname="r1-consistency",
                correlation_scope="live",
                raw_payload="<187>r1-consistency SECRET_RAW_TIE_LOW",
                severity=3,
                state="DOWN",
            )
            raw_tie_high = _insert_raw_and_event(
                cur,
                event_id=ev_tie_high,
                received_at=t_tie,
                event_time=t_tie,
                time_status="parsed",
                device_id=device_id,
                hostname="r1-consistency",
                correlation_scope="live",
                raw_payload="<187>r1-consistency SECRET_RAW_TIE_HIGH",
                severity=3,
                state="UP",
            )
            raw_null = _insert_raw_and_event(
                cur,
                event_id=ev_null_time,
                received_at=t_older,
                event_time=None,
                time_status="unknown",
                device_id=device_id,
                hostname="r1-consistency",
                correlation_scope="live",
                raw_payload="r1-consistency SECRET_RAW_NULL_TIME",
                severity=None,
                state="DOWN",
            )
            raw_replay = _insert_raw_and_event(
                cur,
                event_id=ev_replay,
                received_at=t_replay,
                event_time=t_replay,
                time_status="parsed",
                device_id=device_id,
                hostname="r1-consistency",
                correlation_scope="replay:n42-112",
                raw_payload="<187>r1-consistency SECRET_RAW_REPLAY",
                severity=2,
                state="DOWN",
            )

            # Alert 1 (tie last_seen=t_tie, higher UUID): 3 correlated evidence events (2 share t_tie + 1 older)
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

            # Alert 2 (tie last_seen=t_tie, lower UUID): 1 evidence event
            cur.execute(
                """
                INSERT INTO public.alerts (
                    id, incident_name, rule_key, rule_version, correlation_scope,
                    group_values, hostname, root_cause_type, severity,
                    signal_status, workflow_status, first_seen, last_seen,
                    event_count, summary, evidence_review_required
                )
                VALUES (
                    %s::uuid, 'Link flap low', 'link_flap', 'v2-consistency', 'live',
                    '{"interface_name": "TenGigE0/1/0/4", "slot": "low"}'::jsonb,
                    'r1-consistency', 'link_flap', 4, 'recovered', 'acknowledged', %s, %s,
                    1, 'Tie last_seen alert low', false
                )
                """,
                (str(alert_tie_low), t_tie, t_tie),
            )
            cur.execute(
                """
                INSERT INTO public.alert_events (
                    alert_id, event_id, event_received_at, correlation_scope,
                    relation_type, matched_at, evidence_active
                )
                VALUES (%s::uuid, %s::uuid, %s, 'live', 'correlated', %s, true)
                """,
                (str(alert_tie_low), str(ev_tie_low), t_tie, t_tie),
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

        # Alert 4: Live alert with zero evidence rows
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
                    1, 'Zero evidence rows', true
                )
                """,
                (str(alert_empty), t_older, t_older),
            )
            cur.execute("ALTER TABLE public.alerts ENABLE TRIGGER ck_alert_event_count_from_alert")
        conn.commit()

    return {
        "t_tie": t_tie,
        "t_older": t_older,
        "t_replay": t_replay,
        "ev_tie_low": ev_tie_low,
        "ev_tie_high": ev_tie_high,
        "ev_null_time": ev_null_time,
        "ev_replay": ev_replay,
        "raw_tie_low": raw_tie_low,
        "raw_tie_high": raw_tie_high,
        "raw_null": raw_null,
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


def test_n42_112_events_alerts_evidence_consistency_and_tie_pagination(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = _seed_consistency_dataset(timescaledb_dsn)
    api = _client(monkeypatch, timescaledb_dsn, enable_raws=True)

    # 1. Events list with limit=1 across tie timestamps + nullable event_time + scope isolation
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

    assert [item["id"] for item in ev_items] == [
        str(seed["ev_tie_high"]),
        str(seed["ev_tie_low"]),
        str(seed["ev_null_time"]),
    ]
    # Nullable event_time falls back to received_at with RECEIVED_FALLBACK
    null_item = ev_items[2]
    assert null_item["timestamp_origin"] == "RECEIVED_FALLBACK"
    assert datetime.fromisoformat(null_item["event_timestamp"]) == seed["t_older"]
    assert datetime.fromisoformat(null_item["received_at"]) == seed["t_older"]

    # Detail lookup by (id, event_timestamp) works for all live events and hides replay
    for item in ev_items:
        det = api.get(f"/api/v1/events/{item['id']}", params={"event_timestamp": item["event_timestamp"]})
        assert det.status_code == 200
        assert det.json()["id"] == item["id"]
        assert "raw_payload" not in det.json()

    assert (
        api.get(f"/api/v1/events/{seed['ev_replay']}", params={"event_timestamp": "2026-12-24T10:05:00Z"}).status_code
        == 404
    )
    assert (
        api.get(
            "/api/v1/events", params={"from": "2026-12-24T09:00:00Z", "to": "2026-12-24T11:00:00Z", "cursor": "bad"}
        ).status_code
        == 422
    )

    # 2. Alerts list with limit=1 across tie `last_seen` + empty alert + scope isolation
    al_items: list[dict] = []
    al_cursor: str | None = None
    while True:
        params = {"limit": 1}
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

    assert [item["id"] for item in al_items] == [
        str(seed["alert_tie_high"]),
        str(seed["alert_tie_low"]),
        str(seed["alert_empty"]),
    ]
    assert all(item["rule_key"] == "link_flap" and item["rule_version"] == "v2-consistency" for item in al_items)

    # 3. Alert evidence pagination across tie `event_received_at` -> traces back to exact events without raw_payload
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

    assert [item["event_id"] for item in linked_items] == [
        str(seed["ev_tie_high"]),
        str(seed["ev_tie_low"]),
        str(seed["ev_null_time"]),
    ]
    # Cross-check nullable event_time in evidence projection vs events table
    assert linked_items[2]["event_time"] is None
    assert datetime.fromisoformat(linked_items[2]["effective_ts"]) == seed["t_older"]

    # Empty evidence alert returns empty list; replay alert returns 404
    assert api.get(f"/api/v1/alerts/{seed['alert_empty']}/events").json() == {
        "items": [],
        "has_more": False,
        "next_cursor": None,
    }
    assert api.get(f"/api/v1/alerts/{seed['alert_replay']}").status_code == 404
    assert api.get(f"/api/v1/alerts/{seed['alert_replay']}/events").status_code == 404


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

    # 3. Granting `raw.read` returns exact raw_id and raw_payload for live event, and 404 for replay event
    actor["permissions"] = {"event.read", "alert.read", "raw.read"}
    raw_ok = api_local.get(
        f"/api/v1/events/{seed['ev_tie_high']}/raws",
        params={"received_at": "2026-12-24T10:00:00Z"},
    )
    assert raw_ok.status_code == 200
    raw_body = raw_ok.json()
    assert raw_body["total"] == 1
    assert raw_body["items"][0]["raw_id"] == str(seed["raw_tie_high"])
    assert raw_body["items"][0]["raw_payload"] == "<187>r1-consistency SECRET_RAW_TIE_HIGH"

    assert (
        api_local.get(
            f"/api/v1/events/{seed['ev_replay']}/raws",
            params={"received_at": "2026-12-24T10:05:00Z"},
        ).status_code
        == 404
    )
