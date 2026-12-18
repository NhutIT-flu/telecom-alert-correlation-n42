"""TimescaleDB Storage v2 integration tests for N42-51 SSE & REST catch-up streams.

Always spins up an ephemeral, isolated TimescaleDB container using Docker so tests
never mutate or prune outbox rows on a shared `N42_DATABASE_DSN`. Skips cleanly
when Docker is unavailable.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import socket
import subprocess
import time
from typing import Iterator
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg2
import pytest

from app.api import event_stream
from app.api.sse import StreamSlotLimiter
from app.main import create_app
from app.services.cisco_parser import parse_cisco_syslog
from app.store import alert_stream as alert_store, event_stream as event_store
from app.store.batch_writer import TimescaleBatchEventStore, map_alert_event_to_storage_v2
from app.store.event_stream import StreamCursorExpired

ROOT = Path(__file__).resolve().parents[1]
DOCKER_DIR = ROOT / "docker"
FIXTURES = ROOT / "tests" / "fixtures" / "contract_v1" / "event_view_ios_xr.json"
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
def timescaledb_dsn() -> Iterator[str]:
    if not _docker_available():
        pytest.skip("Docker Engine is required for isolated TimescaleDB stream integration tests")

    port = _find_free_port()
    container = f"n42-stream-it-{uuid4().hex[:8]}"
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
        _docker("exec", container, "mkdir", "-p", "/opt/n42")
        _docker("cp", str(DOCKER_DIR / "migrations"), f"{container}:/opt/n42/migrations")
        _docker("cp", str(DOCKER_DIR / "default-rules.sql"), f"{container}:/opt/n42/default-rules.sql")
        _docker("cp", str(DOCKER_DIR / "init-db.sql"), f"{container}:/opt/n42/init-db.sql")
        _docker("cp", str(DOCKER_DIR / "init-app-role.sh"), f"{container}:/opt/n42/init-app-role.sh")
        _docker(
            "exec",
            container,
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "n42",
            "-d",
            "n42",
            "-f",
            "/opt/n42/init-db.sql",
        )
        for migration_file in (
            "/opt/n42/migrations/20261215_n42_004_event_stream.sql",
            "/opt/n42/migrations/20261215_n42_alert_stream.sql",
        ):
            _docker(
                "exec",
                container,
                "psql",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "n42",
                "-d",
                "n42",
                "-f",
                migration_file,
            )
        _docker(
            "exec",
            "-e",
            "POSTGRES_USER=n42",
            "-e",
            "POSTGRES_DB=n42",
            "-e",
            "N42_APP_USER=n42_app",
            "-e",
            "N42_APP_PASSWORD=n42_app_test_password",
            container,
            "sh",
            "/opt/n42/init-app-role.sh",
        )
        yield "postgresql://n42_app:n42_app_test_password@127.0.0.1:" + str(port) + "/n42"
    finally:
        _docker("rm", "-f", container, check=False)


def test_event_stream_end_to_end_with_ios_xr_samples(timescaledb_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", timescaledb_dsn)
    monkeypatch.setattr(event_stream, "_limiter", StreamSlotLimiter())

    fixture = json.loads(FIXTURES.read_text(encoding="utf-8"))
    rec_base = datetime(2026, 12, 16, 6, 0, 0, tzinfo=timezone.utc)
    store = TimescaleBatchEventStore()
    items = []
    for idx, sample in enumerate(fixture["samples"]):
        parsed = parse_cisco_syslog(
            sample["raw_message"],
            source_ip=fixture["context"]["source_ip"],
            received_at=rec_base + timedelta(seconds=idx),
        )
        items.append(map_alert_event_to_storage_v2(parsed, ingest_source="udp", correlation_scope="live"))

    with psycopg2.connect(timescaledb_dsn) as conn:
        result = store.persist_batch(conn, [items[0]])
        with conn.cursor() as cur:
            # Verify duplicate/retry locators do NOT advance event_stream_counter.last_sequence
            cur.execute("SELECT last_sequence FROM public.event_stream_counter WHERE correlation_scope = 'live';")
            seq_before = cur.fetchone()[0]
            inserted_dups = event_store.record_outbox_events(cur, [(items[0].event_id, items[0].received_at)])
            cur.execute("SELECT last_sequence FROM public.event_stream_counter WHERE correlation_scope = 'live';")
            seq_after = cur.fetchone()[0]
            assert inserted_dups == 0
            assert seq_after == seq_before
            # Verify n42_app still cannot DELETE business tables (events / raw_syslogs)
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute("DELETE FROM public.events WHERE false;")
        conn.rollback()
    assert result.newly_committed_events == 1

    client = TestClient(create_app())
    start = datetime(2026, 11, 13, 0, 0, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 31, 0, 0, 0, tzinfo=timezone.utc)
    fh = event_store.fingerprint(start, None, None, "cisco", None)

    # Initial REST snapshot returns X-Stream-Cursor from same REPEATABLE READ snapshot
    initial_snapshot = client.get(
        "/api/v1/events",
        params={"from": start.isoformat(), "to": end.isoformat(), "vendor": "cisco"},
    )
    assert initial_snapshot.status_code == 200
    assert [ev["state"] for ev in initial_snapshot.json()["items"]] == ["DOWN"]
    snapshot_stream_cursor = initial_snapshot.headers["X-Stream-Cursor"]
    assert event_store.decode(snapshot_stream_cursor, fh) == 1

    # Commit XR-002 after initial REST snapshot; SSE starting at X-Stream-Cursor must not miss it
    with psycopg2.connect(timescaledb_dsn) as conn:
        result_2 = store.persist_batch(conn, [items[1]])
    assert result_2.newly_committed_events == 1

    # REST catch-up from cursor 0 returns XR-001 (DOWN) then XR-002 (UP) in commit order
    catchup = client.get(
        "/api/v1/events",
        params={"from": start.isoformat(), "vendor": "cisco", "after": event_store.encode(0, fh)},
    )
    assert catchup.status_code == 200
    body = catchup.json()
    assert [ev["state"] for ev in body["items"]] == ["DOWN", "UP"]
    assert body["has_more"] is False

    # Reconnect from X-Stream-Cursor delivers XR-002 (UP) without gap
    reconnect = client.get(
        "/api/v1/events",
        params={"from": start.isoformat(), "vendor": "cisco", "after": snapshot_stream_cursor},
    )
    assert reconnect.status_code == 200
    assert [ev["state"] for ev in reconnect.json()["items"]] == ["UP"]

    # SSE stream delivers same committed sequence over text/event-stream
    class _Req:
        def __init__(self) -> None:
            self._n = 0

        async def is_disconnected(self) -> bool:
            self._n += 1
            return self._n > 2

    async def read_sse() -> str:
        resp = await event_stream.event_stream(
            _Req(),
            from_time=start.isoformat(),
            vendor="cisco",
            after=event_store.encode(0, fh),
            last_event_id=None,
        )
        it = resp.body_iterator
        await anext(it)  # ready
        frame = await anext(it)
        await it.aclose()
        return frame

    sse_frame = asyncio.run(read_sse())
    sse_payload = json.loads(sse_frame.split("data: ", 1)[1])
    assert [ev["id"] for ev in sse_payload["items"]] == [ev["id"] for ev in body["items"]]

    # Pruning older outbox rows expires cursor 0 -> 410 CURSOR_EXPIRED while retaining sequence 2
    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE public.event_stream_outbox SET recorded_at = %s WHERE publish_sequence = 1;",
                (datetime.now(timezone.utc) - timedelta(days=2),),
            )
        conn.commit()
    removed = event_store.prune(timescaledb_dsn, before=datetime.now(timezone.utc) - timedelta(days=1))
    assert removed == 1
    expired_resp = client.get(
        "/api/v1/events/stream",
        params={"from": start.isoformat(), "vendor": "cisco", "after": event_store.encode(0, fh)},
    )
    assert expired_resp.status_code == 410
    assert expired_resp.json()["detail"]["code"] == "CURSOR_EXPIRED"

    # Cursor ahead of DB watermark (e.g. after DB reset) must also expire cleanly -> 410
    future_resp = client.get(
        "/api/v1/events",
        params={"from": start.isoformat(), "vendor": "cisco", "after": event_store.encode(9999, fh)},
    )
    assert future_resp.status_code == 410
    assert future_resp.json()["detail"]["code"] == "CURSOR_EXPIRED"


def test_alert_stream_trigger_filters_and_expiry(timescaledb_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_DATABASE_DSN", timescaledb_dsn)
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "false")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")

    alert_id = str(uuid4())
    now = datetime(2026, 12, 16, 6, 10, 0, tzinfo=timezone.utc)
    fixture = json.loads(FIXTURES.read_text(encoding="utf-8"))
    parsed = parse_cisco_syslog(
        fixture["samples"][0]["raw_message"],
        source_ip=fixture["context"]["source_ip"],
        received_at=now,
    )
    batch_store = TimescaleBatchEventStore()
    batch_item = map_alert_event_to_storage_v2(parsed, ingest_source="udp", correlation_scope="live")
    # While N42_ENABLE_ALERT_STREAM=false, trigger must NOT write rows into alert_stream_outbox
    with TestClient(create_app()):
        with psycopg2.connect(timescaledb_dsn) as conn:
            persist_res = batch_store.persist_batch(conn, [batch_item])
            event_id, event_received_at, _ = persist_res.persisted_locators[0]
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO public.rules
                        (rule_key, version, name, handler_key, handler_revision, alert_severity,
                         enabled, definition, activated_at)
                    VALUES ('link_flap', '1', 'Link Flap', 'link_flap', '1', 3, true, '{}'::jsonb, now())
                    ON CONFLICT (rule_key, version) DO NOTHING;
                    """)
                cur.execute(
                    """
                    INSERT INTO public.alerts (
                        id, incident_name, rule_key, rule_version, correlation_scope, group_values,
                        hostname, root_cause_type, severity, signal_status, workflow_status,
                        first_seen, last_seen, event_count, summary
                    ) VALUES (
                        %s::uuid, 'Cisco Link Flap', 'link_flap', '1', 'live',
                        '{"device":"192.0.2.10","interface":"TenGigE0/1/0/4"}'::jsonb,
                        '192.0.2.10', 'link_flap', 3, 'active', 'new',
                        %s, %s, 1, 'Link flap detected'
                    );
                    """,
                    (alert_id, now, now),
                )
                cur.execute(
                    """
                    INSERT INTO public.alert_events (
                        alert_id, event_id, event_received_at, correlation_scope, relation_type, evidence_active
                    ) VALUES (
                        %s::uuid, %s::uuid, %s, 'live', 'correlated', true
                    );
                    """,
                    (alert_id, str(event_id), event_received_at),
                )
                cur.execute(
                    """
                    INSERT INTO public.alert_state_history (
                        alert_id, state_version, effective_at, actor, decision_source,
                        reason_code, before_state, after_state
                    ) VALUES (
                        %s::uuid, 1, %s, 'rule-worker', 'syslog', 'THRESHOLD_REACHED',
                        '{}'::jsonb, '{"signal_status":"active","workflow_status":"new"}'::jsonb
                    );
                    """,
                    (alert_id, now),
                )
                cur.execute("SELECT count(*) FROM public.alert_stream_outbox;")
                assert cur.fetchone()[0] == 0
            conn.commit()

    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    with TestClient(create_app()) as client:
        # Secondary process starting/stopping with N42_ENABLE_ALERT_STREAM=false must NOT disable active stream
        with monkeypatch.context() as mp:
            mp.setenv("N42_ENABLE_ALERT_STREAM", "false")
            with TestClient(create_app()):
                pass

        # Replay alert (correlation_scope='replay:run1') must NOT increment live last_sequence
        replay_alert_id = str(uuid4())
        replay_parsed = parse_cisco_syslog(
            fixture["samples"][1]["raw_message"],
            source_ip=fixture["context"]["source_ip"],
            received_at=now + timedelta(seconds=1),
        )
        replay_item = map_alert_event_to_storage_v2(replay_parsed, ingest_source="udp", correlation_scope="replay:run1")
        with psycopg2.connect(timescaledb_dsn) as conn:
            replay_persist = batch_store.persist_batch(conn, [replay_item])
            replay_ev_id, replay_ev_rec, _ = replay_persist.persisted_locators[0]
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT last_sequence, enabled FROM public.alert_stream_counter WHERE correlation_scope = 'live';"
                )
                seq_before_replay, enabled_after_secondary = cur.fetchone()
                assert enabled_after_secondary is True
                assert seq_before_replay == 0
                cur.execute(
                    """
                    INSERT INTO public.alerts (
                        id, incident_name, rule_key, rule_version, correlation_scope, group_values,
                        hostname, root_cause_type, severity, signal_status, workflow_status,
                        first_seen, last_seen, event_count, summary
                    ) VALUES (
                        %s::uuid, 'Replay Link Flap', 'link_flap', '1', 'replay:run1',
                        '{"device":"192.0.2.10","interface":"TenGigE0/1/0/4"}'::jsonb,
                        '192.0.2.10', 'link_flap', 3, 'active', 'new',
                        %s, %s, 1, 'Replay alert'
                    );
                    """,
                    (replay_alert_id, now, now),
                )
                cur.execute(
                    """
                    INSERT INTO public.alert_events (
                        alert_id, event_id, event_received_at, correlation_scope, relation_type, evidence_active
                    ) VALUES (
                        %s::uuid, %s::uuid, %s, 'replay:run1', 'correlated', true
                    );
                    """,
                    (replay_alert_id, str(replay_ev_id), replay_ev_rec),
                )
                cur.execute(
                    """
                    INSERT INTO public.alert_state_history (
                        alert_id, state_version, effective_at, actor, decision_source,
                        reason_code, before_state, after_state
                    ) VALUES (
                        %s::uuid, 1, %s, 'replay-worker', 'syslog', 'THRESHOLD_REACHED',
                        '{}'::jsonb, '{"signal_status":"active","workflow_status":"new"}'::jsonb
                    );
                    """,
                    (replay_alert_id, now),
                )
                cur.execute("SELECT last_sequence FROM public.alert_stream_counter WHERE correlation_scope = 'live';")
                assert cur.fetchone()[0] == 0
                cur.execute("SELECT count(*) FROM public.alert_stream_outbox;")
                assert cur.fetchone()[0] == 0
            conn.commit()

        # Catch-up from encode(0) must NOT falsely return 410 CURSOR_EXPIRED after replay alert
        empty_resp = client.get("/api/v1/alerts/changes", params={"after": alert_store.encode(0)})
        assert empty_resp.status_code == 200
        assert empty_resp.json()["items"] == []

        with psycopg2.connect(timescaledb_dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.alerts
                    SET workflow_status = 'acknowledged'
                    WHERE id = %s::uuid;
                    """,
                    (alert_id,),
                )
                cur.execute(
                    """
                    INSERT INTO public.alert_state_history (
                        alert_id, state_version, effective_at, actor, decision_source,
                        reason_code, before_state, after_state
                    ) VALUES (
                        %s::uuid, 2, %s, 'operator', NULL, 'OPERATOR_ACK',
                        '{"workflow_status":"new"}'::jsonb, '{"workflow_status":"acknowledged"}'::jsonb
                    );
                    """,
                    (alert_id, now + timedelta(seconds=5)),
                )
            conn.commit()

        ack_fh = alert_store.fingerprint(None, None, "192.0.2.10", "link_flap", "active", "acknowledged")
        resp = client.get(
            "/api/v1/alerts/changes",
            params={
                "after": alert_store.encode(0, ack_fh),
                "hostname": "192.0.2.10",
                "rule_key": "link_flap",
                "signal_status": "active",
                "workflow_status": "acknowledged",
            },
        )
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == alert_id
        assert items[0]["state_version"] == 2
        assert items[0]["workflow_status"] == "acknowledged"
        assert items[0]["severity"] == 3

        with psycopg2.connect(timescaledb_dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE public.alert_stream_outbox SET recorded_at = %s WHERE publish_sequence = 1;",
                    (datetime.now(timezone.utc) - timedelta(days=2),),
                )
            conn.commit()
        removed = alert_store.prune(timescaledb_dsn, before=datetime.now(timezone.utc) - timedelta(days=1))
        assert removed == 1
        with pytest.raises(StreamCursorExpired):
            alert_store.read(timescaledb_dsn, after=0, check_expiry=True)

    # Turning flag back off disables trigger writes cleanly
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "false")
    with TestClient(create_app()):
        with psycopg2.connect(timescaledb_dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.alerts
                    SET signal_status = 'recovered', workflow_status = 'closed'
                    WHERE id = %s::uuid;
                    """,
                    (alert_id,),
                )
                cur.execute(
                    """
                    INSERT INTO public.alert_state_history (
                        alert_id, state_version, effective_at, actor, decision_source,
                        reason_code, before_state, after_state
                    ) VALUES (
                        %s::uuid, 3, %s, 'operator', NULL, 'OPERATOR_CLOSE',
                        '{"workflow_status":"acknowledged"}'::jsonb, '{"workflow_status":"closed"}'::jsonb
                    );
                    """,
                    (alert_id, now + timedelta(seconds=10)),
                )
                cur.execute("SELECT count(*) FROM public.alert_stream_outbox;")
                assert cur.fetchone()[0] == 0
            conn.commit()
