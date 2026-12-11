"""Integration tests for Event Query API against real TimescaleDB Storage v2 (N42-67).

Runs against `N42_DATABASE_DSN` if provided, or spins up an ephemeral TimescaleDB
container using Docker. Skips cleanly when neither DSN nor Docker is available.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from fastapi.testclient import TestClient
import psycopg2
import pytest

from app.main import create_app
from app.store.database import apply_init_ddl

ROOT = Path(__file__).resolve().parents[1]
DDL_PATH = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_fresh.sql"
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
    env_dsn = os.getenv("N42_DATABASE_DSN")
    if env_dsn:
        yield env_dsn
        return

    if not _docker_available():
        pytest.skip("Neither N42_DATABASE_DSN nor Docker is available for TimescaleDB integration tests")

    port = _find_free_port()
    container = f"n42-events-query-it-{uuid.uuid4().hex[:8]}"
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
        dsn = f"postgresql://n42:n42_test_password@127.0.0.1:{port}/n42"
        with psycopg2.connect(dsn) as conn:
            apply_init_ddl(conn, DDL_PATH)
        yield dsn
    finally:
        _docker("rm", "-f", container, check=False)


def _seed_event(
    cur,
    *,
    event_id: str,
    received_at: datetime,
    event_time: datetime | None,
    time_status: str,
    correlation_scope: str = "live",
    normalization_status: str = "success",
    hostname: str = "r-core-01",
    severity: int | None = 3,
    facility: int | None = 23,
    vendor: str = "cisco",
    attributes: dict | None = None,
) -> None:
    raw_id = str(uuid.uuid4())
    cur.execute(
        """
        INSERT INTO public.raw_syslogs (
            raw_id, raw_payload, received_at, ingest_source, correlation_scope, parse_status
        ) VALUES (%s::uuid, %s, %s, 'udp', %s, 'pending');
        """,
        (raw_id, f"<187>test raw for {event_id}", received_at, correlation_scope),
    )
    cur.execute(
        """
        INSERT INTO public.events (
            id, received_at, creator_raw_id, event_time, time_status,
            correlation_scope, normalization_status, correlation_status,
            attributes, source_ip, hostname, facility, severity,
            vendor, program, mnemonic, category, message
        ) VALUES (
            %s::uuid, %s, %s::uuid, %s, %s,
            %s, %s, 'pending',
            %s::jsonb, '192.0.2.10', %s, %s, %s,
            %s, 'LINK', 'UPDOWN', 'interface_status', %s
        );
        """,
        (
            event_id,
            received_at,
            raw_id,
            event_time,
            time_status,
            correlation_scope,
            normalization_status,
            json.dumps(attributes or {}),
            hostname,
            facility,
            severity,
            vendor,
            f"Event {event_id}",
        ),
    )
    cur.execute(
        """
        UPDATE public.raw_syslogs
        SET parse_status = %s,
            event_id = %s::uuid,
            event_received_at = %s
        WHERE raw_id = %s::uuid;
        """,
        (normalization_status, event_id, received_at, raw_id),
    )


def test_events_query_api_timescaledb_integration(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    t_same = datetime(2026, 12, 11, 10, 0, 0, tzinfo=timezone.utc)
    t_fallback_rec = datetime(2026, 12, 11, 9, 55, 0, tzinfo=timezone.utc)

    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            _seed_event(
                cur,
                event_id="10000000-0000-0000-0000-000000000003",
                received_at=t_same + timedelta(seconds=1),
                event_time=t_same,
                time_status="parsed",
                attributes={"vendor_severity": 3, "interface": "Gi0/0/1", "state": "DOWN"},
            )
            _seed_event(
                cur,
                event_id="10000000-0000-0000-0000-000000000002",
                received_at=t_same + timedelta(seconds=2),
                event_time=t_same,
                time_status="parsed",
            )
            _seed_event(
                cur,
                event_id="10000000-0000-0000-0000-000000000001",
                received_at=t_fallback_rec,
                event_time=None,
                time_status="unknown",
                normalization_status="partial",
                facility=None,
                severity=None,
                hostname="linux-01",
                vendor="linux",
            )
            _seed_event(
                cur,
                event_id="10000000-0000-0000-0000-000000000099",
                received_at=t_same,
                event_time=t_same,
                time_status="parsed",
                correlation_scope="replay:lab-01",
            )
        conn.commit()

    monkeypatch.setenv("N42_DATABASE_DSN", timescaledb_dsn)
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    client = TestClient(create_app())

    start = time.perf_counter()
    p1 = client.get(
        "/api/v1/events",
        params={"from": "2026-12-11T09:00:00Z", "to": "2026-12-11T11:00:00Z", "limit": 2},
    )
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert p1.status_code == 200
    assert elapsed_ms < 2000.0
    p1_data = p1.json()
    assert p1_data["has_more"] is True
    assert [i["id"] for i in p1_data["items"]] == [
        "10000000-0000-0000-0000-000000000003",
        "10000000-0000-0000-0000-000000000002",
    ]
    assert "raw_payload" not in p1_data["items"][0]

    p2 = client.get(
        "/api/v1/events",
        params={
            "from": "2026-12-11T09:00:00Z",
            "to": "2026-12-11T11:00:00Z",
            "limit": 2,
            "cursor": p1_data["next_cursor"],
        },
    )
    assert p2.status_code == 200
    p2_data = p2.json()
    assert p2_data["has_more"] is False
    assert p2_data["next_cursor"] is None
    assert [i["id"] for i in p2_data["items"]] == ["10000000-0000-0000-0000-000000000001"]
    assert p2_data["items"][0]["timestamp_origin"] == "RECEIVED_FALLBACK"
    assert p2_data["items"][0]["severity_label"] == "UNKNOWN"

    # Locator lookup for live event succeeds; replay event returns 404
    loc_ok = client.get(
        "/api/v1/events/10000000-0000-0000-0000-000000000003",
        params={"event_timestamp": "2026-12-11T10:00:00Z"},
    )
    assert loc_ok.status_code == 200
    assert loc_ok.json()["interface"] == "Gi0/0/1"

    loc_replay = client.get(
        "/api/v1/events/10000000-0000-0000-0000-000000000099",
        params={"event_timestamp": "2026-12-11T10:00:00Z"},
    )
    assert loc_replay.status_code == 404

