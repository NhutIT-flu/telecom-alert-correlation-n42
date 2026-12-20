"""N42-35: send the manifest over UDP and reconcile Storage v2 after commit."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
from uuid import uuid4

import psycopg2
from psycopg2.extras import RealDictCursor
import pytest

from app.main import create_app

FIXTURE = Path(__file__).parent / "parsers" / "fixtures" / "cisco_ios_xr.jsonl"
MANIFEST = {
    "XR-001": (123, "9a465cc03693411f526940a367f9dd2aef07fc446a0980b925c751ec8afbab60"),
    "XR-002": (121, "0d0b785e20e32640056f8d2aa6554f7cc4a806426c013da11b0af4818bfe8012"),
}
EXPECTED_MESSAGES = {
    "XR-001": "Interface TenGigE0/1/0/4, changed state to Down",
    "XR-002": "Interface TenGigE0/1/0/4, changed state to Up",
}
INVALID_CISCO_PRI = b"<199>LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: %PKT_INFRA-LINK-3-UPDOWN : bad"
LOOPBACK = "127.0.0.1"
FLUSH_DEADLINE_SECONDS = 15
CONNECTION_HINTS = {
    "no password supplied": "PostgreSQL requires a password; check the passfile for this role",
    "password authentication failed": "PostgreSQL rejected the credentials for this role",
    "no pg_hba.conf entry": "PostgreSQL has no matching client access rule for this connection",
    "could not translate host name": "the database hostname could not be resolved",
    "connection refused": "the database endpoint refused the TCP connection",
    "timeout expired": "the database connection timed out",
}


def _samples():
    samples = {}
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        sample = json.loads(line)
        sample_id = sample["case_id"]
        if sample_id in MANIFEST:
            assert sample_id not in samples, f"Duplicate fixture ID: {sample_id}"
            payload = sample["raw"].encode("utf-8")
            assert (len(payload), hashlib.sha256(payload).hexdigest()) == MANIFEST[sample_id]
            samples[sample_id] = (payload, sample["expected"])
    assert samples.keys() == MANIFEST.keys()
    return samples


def _db_identity(conn):
    with conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute("""
            SELECT current_database() AS db, current_user AS role,
                   pg_postmaster_start_time() AS server_started_at,
                   current_setting('server_version') AS postgresql,
                   (SELECT extversion FROM pg_extension WHERE extname = 'timescaledb') AS timescaledb,
                   (SELECT pg_get_constraintdef(oid) FROM pg_constraint
                    WHERE conrelid = to_regclass('public.events') AND contype = 'p') AS events_pk,
                   EXISTS (SELECT 1 FROM pg_constraint
                           WHERE conrelid = to_regclass('public.events')
                             AND conname = 'fk_event_creator_v2'
                             AND condeferrable AND condeferred) AS raw_creator_fk,
                   to_regclass('public.raw_syslogs') IS NOT NULL AS raw_exists
            """)
        return cursor.fetchone()


def _read_scope(conn, scope):
    # Both queries see the same committed snapshot. Every poll starts a fresh transaction.
    with conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute("SET LOCAL statement_timeout = '2s'")
        cursor.execute(
            """
            SELECT raw_id, raw_payload, parse_status, parse_error, ingest_source,
                   source_metadata->>'source_ip' AS source_ip, received_at, event_id, event_received_at
            FROM public.raw_syslogs WHERE correlation_scope = %s
            """,
            (scope,),
        )
        raw_rows = cursor.fetchall()
        cursor.execute(
            """
            SELECT id, received_at, creator_raw_id, event_time, time_status, device_id,
                   source_ip, hostname, vendor, program, mnemonic, category, facility, severity, message,
                   normalization_status, attributes
            FROM public.events WHERE correlation_scope = %s
            """,
            (scope,),
        )
        return raw_rows, cursor.fetchall()


def _report(kind, details):
    print(f"{kind} {json.dumps(details, default=str, ensure_ascii=False)}")


def _read_expected_device(reader):
    # The fixtures carry no hostname; the loopback sender's IP is the expected hostname.
    with reader, reader.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute("SET LOCAL statement_timeout = '2s'")
        cursor.execute("SELECT id, hostname FROM public.devices WHERE hostname = %s", (LOOPBACK,))
        devices = cursor.fetchall()
    assert len(devices) == 1, f"Expected one public.devices row for hostname {LOOPBACK}"
    return devices[0]


def _check_samples(samples, raw_rows, events, sent_at, observed_at, expected_device):
    raw_by_hash = {hashlib.sha256(row["raw_payload"].encode("utf-8")).hexdigest(): row for row in raw_rows}
    events_by_locator = {(event["id"], event["received_at"]): event for event in events}
    assert set(raw_by_hash) == {
        digest for _, digest in (MANIFEST[key] for key in samples)
    }, "Unexpected or duplicate raw payload"
    assert len(events_by_locator) == len(samples), "Duplicate event locator"
    matched_locators = set()

    for sample_id, (payload, fixture_expected) in samples.items():
        _, digest = MANIFEST[sample_id]
        raw = raw_by_hash[digest]
        locator = (raw["event_id"], raw["event_received_at"])
        assert locator in events_by_locator, f"{sample_id}: no committed event for {locator}"
        event = events_by_locator[locator]
        matched_locators.add(locator)
        source_time = datetime.fromisoformat(fixture_expected["event_timestamp"])
        # The payload has no year. The Cisco contract picks the nearest year to receipt.
        source_time = min(
            (source_time.replace(year=raw["received_at"].year + offset) for offset in (-1, 0, 1)),
            key=lambda candidate: (abs(candidate - raw["received_at"]), candidate),
        )
        common_fields = ("vendor", "program", "mnemonic", "category", "facility", "severity")
        attribute_fields = ("card_location", "vendor_severity", "normalized_severity", "severity_conflict")
        expected = {
            **{key: fixture_expected[key] for key in (*common_fields, *attribute_fields)},
            "raw_matches": True,
            "raw_sha256": digest,
            "raw_source_ip": LOOPBACK,
            "source_ip": LOOPBACK,
            "hostname": expected_device["hostname"],
            "device_id": expected_device["id"],
            "message": EXPECTED_MESSAGES[sample_id],
            "interface": fixture_expected["interface"],
            "state": fixture_expected["state"],
            "severity_source": "VENDOR",
            "parse_status": "success",
            "parse_error": None,
            "normalization_status": "success",
            "ingest_source": "udp",
            "event_time": source_time,
            "time_status": "inferred",
            "received_at_matches_raw": True,
            "received_within_send_to_read_window": True,
            "raw_creator_matches": True,
        }
        actual = {
            **{key: event[key] for key in common_fields},
            **{key: event["attributes"].get(key) for key in (*attribute_fields, "severity_source")},
            "raw_matches": raw["raw_payload"].encode("utf-8") == payload,
            "raw_sha256": hashlib.sha256(raw["raw_payload"].encode("utf-8")).hexdigest(),
            "raw_source_ip": raw["source_ip"],
            "source_ip": event["source_ip"],
            "hostname": event["hostname"],
            "device_id": event["device_id"],
            "message": event["message"],
            "interface": event["attributes"].get("interface_name"),
            "state": event["attributes"].get("interface_state"),
            "parse_status": raw["parse_status"],
            "parse_error": raw["parse_error"],
            "normalization_status": event["normalization_status"],
            "ingest_source": raw["ingest_source"],
            "event_time": event["event_time"],
            "time_status": event["time_status"],
            "received_at_matches_raw": event["received_at"] == raw["received_at"],
            "received_within_send_to_read_window": sent_at[sample_id] <= event["received_at"] <= observed_at,
            "raw_creator_matches": event["creator_raw_id"] == raw["raw_id"],
        }
        _report(
            sample_id,
            {
                "expected": expected,
                "actual": actual,
                "raw_id": raw["raw_id"],
                "event_id": event["id"],
                "received_at": event["received_at"],
                "sent_at": sent_at[sample_id],
                "observed_at": observed_at,
                "device_id": event["device_id"],
            },
        )
        assert actual == expected, f"{sample_id}: normalized/storage fields differ"
    assert matched_locators == events_by_locator.keys(), "Scope contains events that do not match the manifest"


@asynccontextmanager
async def _lab(monkeypatch, tmp_path, case):
    writer_dsn = os.getenv("N42_35_WRITER_DSN")
    reader_dsn = os.getenv("N42_35_READER_DSN")
    if not writer_dsn or not reader_dsn:
        pytest.skip("N42-35 requires N42_35_WRITER_DSN and N42_35_READER_DSN for the QA Storage v2 database")

    scope = f"replay:n42-35-{uuid4().hex}"
    sha = repository_sha()
    _report(
        "run",
        {
            "case": case,
            "sha": sha,
            "test_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "scope": scope,
            "manifest": "N42-74-v1",
            "expected_schema": "20261201_n42_storage_v2_fresh.sql",
        },
    )
    settings = {
        "N42_DATABASE_DSN": writer_dsn,
        "N42_ENABLE_UDP_RECEIVER": "true",
        "N42_ENABLE_UDP_CONSUMER": "false",
        "N42_ENABLE_FILE_TAILER": "false",
        "N42_UDP_HOST": LOOPBACK,
        "N42_UDP_PORT": "0",
        "N42_ENABLE_BATCH_WRITER": "true",
        "N42_BATCH_WRITER_SOURCE": "udp",
        "N42_BATCH_SIZE": "10",
        "N42_BATCH_FLUSH_INTERVAL": "1",
        "N42_BATCH_DEAD_LETTER_FALLBACK_PATH": str(tmp_path / "batch-dead-letter.jsonl"),
        "N42_SOURCE_TIMEZONE": "+07:00",
        "N42_CORRELATION_SCOPE": scope,
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)

    stage = "writer DB connection"
    try:
        with closing(psycopg2.connect(writer_dsn, connect_timeout=5)) as writer_probe:
            writer_identity = _db_identity(writer_probe)
        stage = "independent reader DB connection"
        with closing(psycopg2.connect(reader_dsn, connect_timeout=5)) as reader:
            reader.set_session(isolation_level="REPEATABLE READ", readonly=True)
            reader_identity = _db_identity(reader)
            _report("database", {"writer": writer_identity, "reader": reader_identity})
            assert reader_identity["db"] == writer_identity["db"]
            assert reader_identity["server_started_at"] == writer_identity["server_started_at"]
            assert reader_identity["timescaledb"] and reader_identity["raw_exists"]
            assert reader_identity["events_pk"] == "PRIMARY KEY (id, received_at)"
            assert reader_identity["raw_creator_fk"]
            with reader, reader.cursor() as cursor:
                cursor.execute("""
                    SELECT has_column_privilege(current_user, 'public.devices', 'id', 'SELECT'),
                           has_column_privilege(current_user, 'public.devices', 'hostname', 'SELECT')
                    """)
                assert all(
                    cursor.fetchone()
                ), f"Reader {reader_identity['role']} requires SELECT (id, hostname) on public.devices"
            stage = "preflight scope read"
            assert _read_scope(reader, scope) == ([], [])
            stage = "app and scope verification"
            yield reader, scope
    except psycopg2.Error as exc:
        detail = str(exc).casefold()
        hint = next((hint for fragment, hint in CONNECTION_HINTS.items() if fragment in detail), "no additional hint")
        raise pytest.fail.Exception(
            f"{scope}: {stage} failed ({type(exc).__name__}, SQLSTATE={exc.pgcode}); {hint}", pytrace=False
        ) from None


def _locators(events):
    return sorted((event["id"], event["received_at"], event["creator_raw_id"]) for event in events)


def _scope_result(scope, expected, sent, receiver_metrics, writer_metrics, raw_rows, events):
    actual = {
        "sent": sent,
        "received": receiver_metrics["udp_received_total"],
        "enqueued": receiver_metrics["udp_enqueued_total"],
        "empty_drops": receiver_metrics["udp_dropped_empty"],
        "parsed": writer_metrics["normalized_total"],
        "fallbacks": writer_metrics["fallback_total"],
        "writer_persisted": writer_metrics["persisted_total"],
        "raw_in_scope": len(raw_rows),
        "committed_events_in_scope": len(events),
    }
    _report(
        "last_scope_read",
        {
            "scope": scope,
            "expected": expected,
            "actual": actual,
            "receiver": receiver_metrics,
            "writer": writer_metrics,
            "raw_statuses": [(row["raw_id"], row["parse_status"], row["parse_error"]) for row in raw_rows],
            "event_locators": _locators(events),
        },
    )
    assert actual == expected, f"{scope}: stage or full-scope counts differ"


async def _exercise(app, reader, scope, samples, wire, *, invalid=False, empty_drop=False, late=False):
    receiver = app.state.syslog_receiver
    writer = app.state.batch_writer
    loop = asyncio.get_running_loop()
    sent_at = {}
    late_offset = None
    # In the late case the last datagram is sent inside the final 150 ms of the send window.
    send_window_end = loop.time() + 0.75 if late else None
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        for index, (sample_id, payload) in enumerate(wire):
            if late and index == len(wire) - 1:
                # The event loop may wake slightly early (notably on Windows), so
                # recheck the monotonic clock before sending the final datagram.
                while (remaining := send_window_end - loop.time()) > 0.15:
                    await asyncio.sleep(remaining - 0.15)
                late_offset = send_window_end - loop.time()
            sent_at[sample_id] = datetime.now(timezone.utc)
            assert sender.sendto(payload, (LOOPBACK, receiver.bound_port)) == len(payload)
    if late:
        _report("send_window", {"scope": scope, "seconds_before_close": late_offset})
        assert 0 < late_offset <= 0.15, f"{scope}: final datagram missed the end of the send window"
        await asyncio.sleep(max(0, send_window_end - loop.time()))
    if not wire:
        await asyncio.sleep(1.25)  # Observe one full configured flush interval.

    deadline = loop.time() + FLUSH_DEADLINE_SECONDS
    latest_counts = None
    while True:
        try:
            raw_rows, events = _read_scope(reader, scope)
        except psycopg2.Error:
            _report("last_successful_scope_read", {"scope": scope, "raw_and_event_counts": latest_counts})
            raise
        observed_at = datetime.now(timezone.utc)
        latest_counts = (len(raw_rows), len(events))
        receiver_metrics, writer_metrics = receiver.metrics.snapshot(), writer.metrics.snapshot()
        finished = (
            len(raw_rows) >= len(samples) + invalid
            and len(events) >= len(samples)
            and writer_metrics["persisted_total"] >= len(samples)
            and writer_metrics["fallback_total"] >= invalid
            and receiver_metrics["udp_dropped_empty"] >= empty_drop
        )
        if finished or loop.time() >= deadline:
            break
        await asyncio.sleep(0.1)

    expected = {
        "sent": len(wire),
        "received": len(wire),
        "enqueued": len(wire) - empty_drop,
        "empty_drops": int(empty_drop),
        "parsed": len(samples),
        "fallbacks": int(invalid),
        "writer_persisted": len(samples),
        "raw_in_scope": len(samples) + invalid,
        "committed_events_in_scope": len(samples),
    }
    _scope_result(scope, expected, len(sent_at), receiver_metrics, writer_metrics, raw_rows, events)
    if invalid:
        failed = [row for row in raw_rows if row["parse_status"] == "failed"]
        assert len(failed) == 1
        row = failed[0]
        expected_error = {"parse_error": "invalid_pri", "event_id": None, "event_received_at": None}
        actual_error = {key: row[key] for key in expected_error}
        _report("failed_raw", {"raw_id": row["raw_id"], "expected": expected_error, "actual": actual_error})
        assert row["raw_payload"].encode("utf-8") == INVALID_CISCO_PRI
        assert actual_error == expected_error
        raw_rows = [row for row in raw_rows if row["parse_status"] != "failed"]
    expected_device = _read_expected_device(reader) if samples else None
    _check_samples(samples, raw_rows, events, sent_at, observed_at, expected_device)
    return raw_rows, events


@pytest.mark.asyncio
async def test_n42_35_udp_to_db(monkeypatch, tmp_path):
    samples = _samples()
    async with _lab(monkeypatch, tmp_path, "main") as (reader, scope):
        app = create_app()
        async with app.router.lifespan_context(app):
            await _exercise(app, reader, scope, samples, [(key, payload) for key, (payload, _) in samples.items()])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "order"),
    [
        ("invalid_between_valid", ("XR-001", "invalid", "XR-002")),
        ("empty_set", ()),
        ("zero_byte", ("empty", "XR-001")),
        ("late_datagram", ("XR-001", "XR-002")),
    ],
    ids=("invalid_between_valid", "empty_set", "zero_byte", "late_datagram"),
)
async def test_n42_35_udp_edge_cases(monkeypatch, tmp_path, case, order):
    fixture_samples = _samples()
    samples = {key: fixture_samples[key] for key in order if key in fixture_samples}
    payloads = {key: payload for key, (payload, _) in samples.items()}
    payloads.update(invalid=INVALID_CISCO_PRI, empty=b"")
    async with _lab(monkeypatch, tmp_path, case) as (reader, scope):
        app = create_app()
        async with app.router.lifespan_context(app):
            await _exercise(
                app,
                reader,
                scope,
                samples,
                [(key, payloads[key]) for key in order],
                invalid="invalid" in order,
                empty_drop="empty" in order,
                late=case == "late_datagram",
            )


@pytest.mark.asyncio
async def test_n42_35_restart_preserves_committed_events(monkeypatch, tmp_path):
    samples = _samples()
    async with _lab(monkeypatch, tmp_path, "restart_tc_int_003") as (reader, scope):
        app = create_app()
        async with app.router.lifespan_context(app):
            raw_before, events_before = await _exercise(
                app, reader, scope, samples, [(key, payload) for key, (payload, _) in samples.items()]
            )
        assert not app.state.syslog_receiver.is_running

        restarted_app = create_app()
        async with restarted_app.router.lifespan_context(restarted_app):
            await asyncio.sleep(1.25)
            raw_after, events_after = _read_scope(reader, scope)
            expected = {"raw_count": 2, "locators": _locators(events_before), "received_after_restart": 0}
            actual = {
                "raw_count": len(raw_after),
                "locators": _locators(events_after),
                "received_after_restart": restarted_app.state.syslog_receiver.metrics.udp_received_total,
            }
            _report("restart_read", {"scope": scope, "expected": expected, "actual": actual})
            assert actual == expected
            assert sorted(row["raw_id"] for row in raw_after) == sorted(row["raw_id"] for row in raw_before)


def repository_sha():
    # Windows patch.dict can remove empty values from the native environment.
    # Pass Python's complete mapping so Git receives all indexed config values.
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=FIXTURE.parents[3], text=True, env=dict(os.environ)
    ).strip()


def test_repository_sha_preserves_empty_git_config():
    from unittest.mock import patch

    with patch.dict(
        os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": ""}
    ):
        sha = repository_sha()
    assert len(sha) == 40
    assert all(character in "0123456789abcdef" for character in sha)
