"""Integration & performance tests for Event Query API against TimescaleDB Storage v2 (N42-67).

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
from psycopg2.extras import execute_values
import pytest

from app.main import create_app
from app.schemas.event_contract import EventListQuery
from app.store.database import apply_init_ddl
from app.store.event_read import EventReadStore, compute_filter_hash, decode_event_cursor

ROOT = Path(__file__).resolve().parents[1]
DDL_PATH = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_fresh.sql"
INDEX_DDL_PATH = ROOT / "docker" / "migrations" / "20261213_n42_67_events_query_index.sql"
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
            apply_init_ddl(conn, INDEX_DDL_PATH)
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
    shared_id = "10000000-0000-0000-0000-000000000003"

    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            # Two rows with identical (id, event_time) differing only in received_at (PK (id, received_at))
            _seed_event(
                cur,
                event_id=shared_id,
                received_at=t_same + timedelta(seconds=5),
                event_time=t_same,
                time_status="parsed",
                attributes={"vendor_severity": 3, "interface": "Gi0/0/1", "state": "DOWN"},
            )
            _seed_event(
                cur,
                event_id=shared_id,
                received_at=t_same + timedelta(seconds=1),
                event_time=t_same,
                time_status="parsed",
                attributes={"vendor_severity": 3, "interface": "Gi0/0/1", "state": "UP"},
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

    p1 = client.get(
        "/api/v1/events",
        params={"from": "2026-12-11T09:00:00Z", "to": "2026-12-11T11:00:00Z", "limit": 2},
    )
    assert p1.status_code == 200
    p1_data = p1.json()
    assert p1_data["has_more"] is True
    assert [(i["id"], i["received_at"]) for i in p1_data["items"]] == [
        (shared_id, "2026-12-11T10:00:05Z"),
        ("10000000-0000-0000-0000-000000000002", "2026-12-11T10:00:02Z"),
    ]
    assert "raw_payload" not in p1_data["items"][0]

    # Cursor mismatch when filter changes -> 422 CURSOR_FILTER_MISMATCH
    mismatch = client.get(
        "/api/v1/events",
        params={
            "from": "2026-12-11T09:00:00Z",
            "to": "2026-12-11T11:00:00Z",
            "hostname": "linux-01",
            "limit": 2,
            "cursor": p1_data["next_cursor"],
        },
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["detail"]["code"] == "CURSOR_FILTER_MISMATCH"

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
    assert [(i["id"], i["received_at"]) for i in p2_data["items"]] == [
        (shared_id, "2026-12-11T10:00:01Z"),
        ("10000000-0000-0000-0000-000000000001", "2026-12-11T09:55:00Z"),
    ]
    assert p2_data["items"][1]["timestamp_origin"] == "RECEIVED_FALLBACK"
    assert p2_data["items"][1]["severity_label"] == "UNKNOWN"

    # Locator without received_at on ambiguous (id, event_timestamp) -> 409 Conflict
    ambig = client.get(
        f"/api/v1/events/{shared_id}",
        params={"event_timestamp": "2026-12-11T10:00:00Z"},
    )
    assert ambig.status_code == 409
    assert ambig.json()["detail"]["code"] == "AMBIGUOUS_EVENT_LOCATOR"

    # Locator with received_at disambiguates exact row -> 200
    loc_ok = client.get(
        f"/api/v1/events/{shared_id}",
        params={"event_timestamp": "2026-12-11T10:00:00Z", "received_at": "2026-12-11T10:00:01Z"},
    )
    assert loc_ok.status_code == 200
    assert loc_ok.json()["state"] == "UP"

    loc_replay = client.get(
        "/api/v1/events/10000000-0000-0000-0000-000000000099",
        params={"event_timestamp": "2026-12-11T10:00:00Z"},
    )
    assert loc_replay.status_code == 404


def test_events_query_performance_benchmark_timescaledb(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measure multi-chunk query latency & BEFORE/AFTER EXPLAIN plans across 5,000 rows (TC-PERF-008)."""
    total_rows = 5000
    base_ts = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)

    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            raw_rows = []
            event_rows = []
            raw_update_rows = []
            for idx in range(total_rows):
                ev_id = str(uuid.uuid4())
                raw_id = str(uuid.uuid4())
                # 1-minute spacing spans ~3.47 days -> 4+ distinct 1-day TimescaleDB chunks
                rec_at = base_ts + timedelta(minutes=idx)
                is_fallback = idx % 10 == 0
                ev_time = None if is_fallback else rec_at
                t_status = "unknown" if is_fallback else "parsed"
                norm_status = "partial" if is_fallback else "success"
                host = f"r-perf-{idx % 20:02d}"
                raw_rows.append((raw_id, f"<187>perf log {idx}", rec_at, "udp", "live", "pending"))
                event_rows.append(
                    (
                        ev_id,
                        rec_at,
                        raw_id,
                        ev_time,
                        t_status,
                        "live",
                        norm_status,
                        "pending",
                        "{}",
                        "192.0.2.50",
                        host,
                        23,
                        idx % 8,
                        "cisco",
                        "LINK",
                        "UPDOWN",
                        "interface_status",
                        f"Perf message {idx}",
                    )
                )
                raw_update_rows.append((norm_status, ev_id, rec_at, raw_id))

            execute_values(
                cur,
                """
                INSERT INTO public.raw_syslogs (
                    raw_id, raw_payload, received_at, ingest_source, correlation_scope, parse_status
                ) VALUES %s
                """,
                raw_rows,
                page_size=1000,
            )
            execute_values(
                cur,
                """
                INSERT INTO public.events (
                    id, received_at, creator_raw_id, event_time, time_status,
                    correlation_scope, normalization_status, correlation_status,
                    attributes, source_ip, hostname, facility, severity,
                    vendor, program, mnemonic, category, message
                ) VALUES %s
                """,
                event_rows,
                page_size=1000,
            )
            execute_values(
                cur,
                """
                UPDATE public.raw_syslogs AS r
                SET parse_status = v.norm_status,
                    event_id = v.ev_id::uuid,
                    event_received_at = v.rec_at
                FROM (VALUES %s) AS v(norm_status, ev_id, rec_at, raw_id)
                WHERE r.raw_id = v.raw_id::uuid
                """,
                raw_update_rows,
                page_size=1000,
            )
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("ANALYZE public.events;")
            cur.execute("SELECT version(), extversion FROM pg_extension WHERE extname = 'timescaledb';")
            pg_version, ts_version = cur.fetchone()
            cur.execute("""
                SELECT chunk_name
                FROM timescaledb_information.chunks
                WHERE hypertable_schema = 'public' AND hypertable_name = 'events'
                ORDER BY range_start;
                """)
            chunk_names = [row[0] for row in cur.fetchall()]
            assert len(chunk_names) >= 4

    monkeypatch.setenv("N42_DATABASE_DSN", timescaledb_dsn)
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    client = TestClient(create_app())

    query_from = "2026-12-01T00:00:00Z"
    query_to = "2026-12-05T00:00:00Z"

    store = EventReadStore(timescaledb_dsn)
    q_page1 = EventListQuery.model_validate({"from": query_from, "to": query_to, "limit": 50})
    q_filtered = EventListQuery.model_validate(
        {"from": query_from, "to": query_to, "hostname": "r-perf-05", "limit": 50}
    )

    # Capture BEFORE plans (previous bf44edb COALESCE SQL without effective_ts index)
    before_plans: dict[str, str] = {}
    before_select = """
        SELECT e.id, e.received_at, e.event_time, COALESCE(e.event_time, e.received_at) AS effective_ts,
               e.time_status, e.normalization_status, e.source_ip, e.hostname, e.facility,
               e.severity, e.vendor, e.program, e.mnemonic, e.category, e.message, e.attributes
        FROM public.events e
        WHERE e.correlation_scope = 'live'
          AND COALESCE(e.event_time, e.received_at) >= %s
          AND COALESCE(e.event_time, e.received_at) <= %s
    """

    t0 = time.perf_counter()
    page1 = client.get("/api/v1/events", params={"from": query_from, "to": query_to, "limit": 50})
    p1_ms = (time.perf_counter() - t0) * 1000
    assert page1.status_code == 200
    p1_items = page1.json()["items"]
    assert len(p1_items) == 50

    t1 = time.perf_counter()
    page2 = client.get(
        "/api/v1/events",
        params={"from": query_from, "to": query_to, "limit": 50, "cursor": page1.json()["next_cursor"]},
    )
    p2_ms = (time.perf_counter() - t1) * 1000
    assert page2.status_code == 200
    p2_items = page2.json()["items"]
    assert len(p2_items) == 50

    # Verify strict ordering, zero duplicates/gaps, and RECEIVED_FALLBACK presence across pages
    combined = p1_items + p2_items
    keys = [(item["id"], item["received_at"]) for item in combined]
    assert len(keys) == len(set(keys)) == 100
    sort_tuples = [(item["event_timestamp"], item["received_at"], item["id"]) for item in combined]
    assert sort_tuples == sorted(sort_tuples, reverse=True)
    assert any(item["timestamp_origin"] == "RECEIVED_FALLBACK" for item in combined)

    t2 = time.perf_counter()
    filtered = client.get(
        "/api/v1/events",
        params={"from": query_from, "to": query_to, "hostname": "r-perf-05", "limit": 50},
    )
    flt_ms = (time.perf_counter() - t2) * 1000
    assert filtered.status_code == 200
    assert len(filtered.json()["items"]) == 50

    cursor_p2 = decode_event_cursor(
        page1.json()["next_cursor"],
        expected_filter_hash=compute_filter_hash(q_page1),
    )
    after_plans: dict[str, str] = {}
    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"EXPLAIN (ANALYZE, BUFFERS)\n{before_select}\n"
                "ORDER BY COALESCE(e.event_time, e.received_at) DESC, e.received_at DESC, e.id DESC LIMIT 51",
                (query_from, query_to),
            )
            before_plans["page1"] = "\n".join(row[0] for row in cur.fetchall())
            cur.execute(
                f"EXPLAIN (ANALYZE, BUFFERS)\n{before_select}\n"
                "AND (COALESCE(e.event_time, e.received_at), e.received_at, e.id) < (%s, %s, %s::uuid)\n"
                "ORDER BY COALESCE(e.event_time, e.received_at) DESC, e.received_at DESC, e.id DESC LIMIT 51",
                (query_from, query_to, cursor_p2.effective_ts, cursor_p2.received_at, str(cursor_p2.event_id)),
            )
            before_plans["page2_cursor"] = "\n".join(row[0] for row in cur.fetchall())

            for label, q_obj, after_obj in [
                ("page1", q_page1, None),
                ("page2_cursor", q_page1, cursor_p2),
                ("hostname_filter", q_filtered, None),
            ]:
                exact_sql, exact_params = store._build_list_query(q_obj, after=after_obj)
                cur.execute(f"EXPLAIN (ANALYZE, BUFFERS)\n{exact_sql}", exact_params)
                after_plans[label] = "\n".join(row[0] for row in cur.fetchall())

    assert "Merge Append" in after_plans["page1"]
    assert "idx_events_live_effective_ts_v2" in after_plans["page1"]
    assert "Sort Method:" not in after_plans["page1"]
    assert "Merge Append" in after_plans["page2_cursor"]
    assert "idx_events_live_effective_ts_v2" in after_plans["page2_cursor"]
    assert "Sort Method:" not in after_plans["page2_cursor"]
    assert "Index Scan" in after_plans["hostname_filter"] or "Merge Append" in after_plans["hostname_filter"]
    assert "idx_events_live_hostname_effective_ts_v2" in after_plans["hostname_filter"]

    print(
        f"\n[N42-67 PERF] pg={pg_version.split()[1]} timescaledb={ts_version} "
        f"chunks={len(chunk_names)} ({','.join(chunk_names)}) rows={total_rows} "
        f"page1_ms={p1_ms:.2f} page2_ms={p2_ms:.2f} hostname_filter_ms={flt_ms:.2f}\n"
        f"[BEFORE page1]\n{before_plans['page1']}\n"
        f"[AFTER page1]\n{after_plans['page1']}\n"
        f"[BEFORE page2_cursor]\n{before_plans['page2_cursor']}\n"
        f"[AFTER page2_cursor]\n{after_plans['page2_cursor']}\n"
        f"[AFTER hostname_filter]\n{after_plans['hostname_filter']}"
    )
    assert p1_ms < 2000.0
    assert p2_ms < 2000.0
    assert flt_ms < 2000.0


def test_events_query_cross_chunk_boundary_pagination(
    timescaledb_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify cursor pagination across a TimescaleDB chunk boundary without duplicates or gaps."""
    expected_rows: list[tuple[str, str]] = []
    boundary_null_ids: set[str] = set()

    with psycopg2.connect(timescaledb_dsn) as conn:
        with conn.cursor() as cur:
            # Chunk 1: 2026-11-10 (30 rows), including event_time IS NULL right at 23:59:59Z
            for i in range(30):
                ev_id = str(uuid.uuid4())
                rec_at = (
                    datetime(2026, 11, 10, 23, 59, 59, tzinfo=timezone.utc)
                    if i == 29
                    else datetime(2026, 11, 10, 12, i, 0, tzinfo=timezone.utc)
                )
                is_null = i == 29
                if is_null:
                    boundary_null_ids.add(ev_id)
                _seed_event(
                    cur,
                    event_id=ev_id,
                    received_at=rec_at,
                    event_time=None if is_null else rec_at,
                    time_status="unknown" if is_null else "parsed",
                    normalization_status="partial" if is_null else "success",
                )
                expected_rows.append((ev_id, rec_at.isoformat().replace("+00:00", "Z")))

            # Chunk 2: 2026-11-11 (30 rows), including event_time IS NULL right at 00:00:00Z
            for i in range(30):
                ev_id = str(uuid.uuid4())
                rec_at = (
                    datetime(2026, 11, 11, 0, 0, 0, tzinfo=timezone.utc)
                    if i == 0
                    else datetime(2026, 11, 11, 1, i, 0, tzinfo=timezone.utc)
                )
                is_null = i == 0
                if is_null:
                    boundary_null_ids.add(ev_id)
                _seed_event(
                    cur,
                    event_id=ev_id,
                    received_at=rec_at,
                    event_time=None if is_null else rec_at,
                    time_status="unknown" if is_null else "parsed",
                    normalization_status="partial" if is_null else "success",
                )
                expected_rows.append((ev_id, rec_at.isoformat().replace("+00:00", "Z")))
        conn.commit()

    expected_rows.sort(key=lambda item: (item[1], item[1], item[0]), reverse=True)
    assert len(expected_rows) == 60

    monkeypatch.setenv("N42_DATABASE_DSN", timescaledb_dsn)
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    client = TestClient(create_app())

    params = {"from": "2026-11-10T00:00:00Z", "to": "2026-11-11T23:59:59Z", "limit": 40}
    p1 = client.get("/api/v1/events", params=params)
    assert p1.status_code == 200
    p1_data = p1.json()
    assert p1_data["has_more"] is True
    assert len(p1_data["items"]) == 40

    p2 = client.get("/api/v1/events", params={**params, "cursor": p1_data["next_cursor"]})
    assert p2.status_code == 200
    p2_data = p2.json()
    assert p2_data["has_more"] is False
    assert p2_data["next_cursor"] is None
    assert len(p2_data["items"]) == 20

    actual_items = p1_data["items"] + p2_data["items"]
    actual_rows = [(item["id"], item["received_at"]) for item in actual_items]
    assert actual_rows == expected_rows

    fallback_items = [item for item in actual_items if item["id"] in boundary_null_ids]
    assert len(fallback_items) == 2
    assert all(item["timestamp_origin"] == "RECEIVED_FALLBACK" for item in fallback_items)
    assert all(item["event_timestamp"] == item["received_at"] for item in fallback_items)
