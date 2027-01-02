"""N42-110: Concurrent Cisco IOS XR + Juniper vMX/vJunos UDP integration tests.

Verifies raw-first pipeline and Storage v2 locator reconciliation across:
1. Concurrent Cisco IOS XR + Juniper vMX/vJunos UP/DOWN (including same interface name
   on both devices without cross-device mixing).
2. Missing metadata (missing ifName, unverified device clock) -> partial + diagnostics.
3. Malformed logs (invalid PRI, malformed header, zero-byte) -> failed raw, does not
   block subsequent valid messages.
4. Unregistered UDP source -> rejected by UDP allowlist, zero committed rows.

Database-backed tests require ``N42_TEST_DB_DSN`` pointing to a TimescaleDB/PostgreSQL
instance; the in-memory concurrency test always runs in CI.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import socket
import sys
import time
from uuid import UUID

from fastapi.testclient import TestClient
from psycopg2.extras import RealDictCursor
import pytest

from app.main import create_app
from app.pipeline.source_context import SourceContext, SourceInventory
from app.store.normalization import NormalizationStore
from tests.test_ingest_correlation_integration import lab_dsn
from tests.test_normalization_runtime import MemoryStore
from tests.test_postgres_correlation_integration import isolated_db as _isolated_db

CISCO_IP = "127.0.0.1"
JUNIPER_IP = "127.0.0.2"
UNREGISTERED_IP = "127.0.0.3"

CISCO_HOST = "xrv"
JUNIPER_HOST = "JVRR"
SHARED_INTERFACE = "GigabitEthernet0/0/0/0"

# Valid samples (Cisco IOS XR + Juniper vMX/vJunos, including shared port name & JVRR em1)
CISCO_DOWN_SHARED = (
    "<187>xrv LC/0/0/CPU0:Dec 23 14:00:01.100 +07: ifmgr[193]: "
    "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Down"
)
CISCO_UP_SHARED = (
    "<187>xrv LC/0/0/CPU0:Dec 23 14:00:05.200 +07: ifmgr[193]: "
    "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Up"
)
JUNIPER_DOWN_EM1 = (
    "<132>Dec 23 14:00:02.150 2026 +07:00 JVRR mib2d[11256]: "
    "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 501, ifAdminStatus up(1), ifOperStatus down(2), ifName em1"
)
JUNIPER_UP_EM1 = (
    "<133>Dec 23 14:00:06.250 2026 +07:00 JVRR mib2d[11256]: "
    "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 501, ifAdminStatus up(1), ifOperStatus up(1), ifName em1"
)
# Same port name as Cisco (GigabitEthernet0/0/0/0) on Juniper to prove no cross-device mixing
JUNIPER_DOWN_SHARED = (
    "<132>Dec 23 14:00:03.300 2026 +07:00 JVRR mib2d[11256]: "
    "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 502, ifAdminStatus down(2), ifOperStatus down(2), "
    "ifName GigabitEthernet0/0/0/0"
)
JUNIPER_UP_SHARED = (
    "<133>Dec 23 14:00:07.400 2026 +07:00 JVRR mib2d[11256]: "
    "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 502, ifAdminStatus up(1), ifOperStatus up(1), "
    "ifName GigabitEthernet0/0/0/0"
)

# Missing metadata samples
JUNIPER_MISSING_IFNAME = (
    "<132>Dec 23 14:01:00.000 2026 +07:00 JVRR mib2d[11256]: "
    "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 503, ifAdminStatus up(1), ifOperStatus down(2)"
)
CISCO_NO_TZ_UNVERIFIED = (
    "xrv-unverified LC/0/0/CPU0:Dec 23 14:01:05.000 : ifmgr[193]: "
    "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/1, changed state to Down"
)

# Malformed samples
MALFORMED_INVALID_PRI = (
    "<199>xrv LC/0/0/CPU0:Dec 23 14:02:00.000 +07: ifmgr[193]: "
    "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Down"
)
MALFORMED_GARBAGE = "<<<not-a-valid-syslog-payload>>>"


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def _send_udp(source_ip: str, target_port: int, payload: bytes) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((source_ip, 0))
        sock.sendto(payload, ("127.0.0.1", target_port))


def _app_for_db(db, monkeypatch):
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    monkeypatch.setenv("N42_ENABLE_NORMALIZATION", "true")
    monkeypatch.setenv("N42_ENABLE_BATCH_WRITER", "false")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "0.0.0.0")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    monkeypatch.setenv("N42_ENABLE_RAW_READ_API", "true")
    monkeypatch.setenv("N42_UDP_ALLOWLIST_ENABLED", "true")
    monkeypatch.setenv("N42_REQUIRE_REST_DEVICE_AUTH", "true")
    monkeypatch.delenv("N42_SOURCE_INVENTORY", raising=False)
    dsn = lab_dsn(db)
    monkeypatch.setenv("DATABASE_URL", dsn)
    return create_app(normalization_store_factory=lambda: NormalizationStore(dsn))


def _register_device(
    client: TestClient,
    *,
    hostname: str,
    vendor: str,
    allowed_ip: str,
    clock_verified: bool = True,
    interface_layer: str | None = "physical",
) -> dict:
    payload = {
        "hostname": hostname,
        "vendor": vendor,
        "allowed_ips": [allowed_ip],
        "channels": ["udp"],
        "timezone_name": "+07:00",
        "reference_year": 2026,
        "clock_verified": clock_verified,
        "interface_layer": interface_layer,
    }
    resp = client.post("/api/v1/devices", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _wait_for_raws(db, expected_count: int, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with db, db.cursor() as cur:
            cur.execute("SELECT count(*) FROM public.raw_syslogs WHERE parse_status <> 'pending'")
            if cur.fetchone()[0] >= expected_count:
                return
        time.sleep(0.05)
    pytest.fail(f"Timed out waiting for {expected_count} finalized raw_syslogs rows")


def test_inmemory_concurrent_cisco_and_juniper_same_port_not_mixed(monkeypatch):
    """Fast CI test (no external DB) verifying concurrent Cisco + Juniper UDP separation."""
    cisco_id = UUID("11111111-1111-4111-8111-111111111101")
    juniper_id = UUID("22222222-2222-4222-8222-222222222202")
    verified_until = datetime(2028, 1, 1, tzinfo=timezone.utc)
    inventory = SourceInventory(
        entries={
            ("udp", CISCO_IP): SourceContext(
                device_id=cisco_id,
                hostname=CISCO_HOST,
                timezone_name="+07:00",
                reference="n42-110-lab-cisco",
                reference_year=2026,
                clock_margin_ms=500,
                verified_until=verified_until,
                interface_layer="physical",
            ),
            ("udp", JUNIPER_IP): SourceContext(
                device_id=juniper_id,
                hostname=JUNIPER_HOST,
                timezone_name="+07:00",
                reference="n42-110-lab-juniper",
                reference_year=2026,
                clock_margin_ms=500,
                verified_until=verified_until,
                interface_layer="physical",
            ),
        }
    )
    store = MemoryStore()
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "0.0.0.0")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app) as client:
        app.state.normalization_runtime.inventory = inventory
        port = app.state.syslog_receiver.bound_port

        def send_cisco():
            _send_udp(CISCO_IP, port, CISCO_DOWN_SHARED.encode("utf-8"))
            _send_udp(CISCO_IP, port, CISCO_UP_SHARED.encode("utf-8"))

        def send_juniper():
            _send_udp(JUNIPER_IP, port, JUNIPER_DOWN_SHARED.encode("utf-8"))
            _send_udp(JUNIPER_IP, port, JUNIPER_UP_SHARED.encode("utf-8"))

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(send_cisco)
            f2 = pool.submit(send_juniper)
            f1.result()
            f2.result()

        for _ in range(200):
            if len(store.events) == 4:
                break
            time.sleep(0.02)

        assert len(store.events) == 4
        health = client.get("/api/pipeline/health").json()
        assert health["raw_committed"] == 4
        assert health["normalized_success"] == 4
        assert health["normalized_partial"] == 0
        assert health["normalized_failed"] == 0

        events = [mapped.event_row for mapped in store.events.values()]
        cisco_events = [e for e in events if e["device_id"] == cisco_id]
        juniper_events = [e for e in events if e["device_id"] == juniper_id]
        assert len(cisco_events) == 2
        assert len(juniper_events) == 2

        for ev in cisco_events:
            assert ev["source_ip"] == CISCO_IP
            assert ev["hostname"] == CISCO_HOST
            assert ev["vendor"] == "cisco"
            assert ev["correlation_scope"] == "live"
            assert ev["attributes"]["interface_name"] == SHARED_INTERFACE
            assert ev["attributes"]["interface_layer"] == "physical"
            assert ev["event_time"] is not None

        for ev in juniper_events:
            assert ev["source_ip"] == JUNIPER_IP
            assert ev["hostname"] == JUNIPER_HOST
            assert ev["vendor"] == "juniper"
            assert ev["correlation_scope"] == "live"
            assert ev["attributes"]["interface_name"] == SHARED_INTERFACE
            assert ev["attributes"]["interface_layer"] == "physical"
            assert ev["event_time"] is not None
            assert ev["source_metadata"]["parser_details"]["if_admin_status"] in ("UP", "DOWN")

        assert {e["attributes"]["interface_state"] for e in cisco_events} == {"DOWN", "UP"}
        assert {e["attributes"]["interface_state"] for e in juniper_events} == {"DOWN", "UP"}


def test_db_concurrent_cisco_and_juniper_reconciliation_and_no_port_mixing(isolated_db, monkeypatch):
    """TimescaleDB Storage v2 E2E: concurrent Cisco + Juniper UDP, same port name, locator drill-down."""
    app = _app_for_db(isolated_db, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        cisco_dev = _register_device(client, hostname=CISCO_HOST, vendor="cisco", allowed_ip=CISCO_IP)
        juniper_dev = _register_device(client, hostname=JUNIPER_HOST, vendor="juniper", allowed_ip=JUNIPER_IP)
        port = app.state.syslog_receiver.bound_port

        cisco_msgs = [CISCO_DOWN_SHARED, CISCO_UP_SHARED]
        juniper_msgs = [JUNIPER_DOWN_EM1, JUNIPER_UP_EM1, JUNIPER_DOWN_SHARED, JUNIPER_UP_SHARED]

        def send_batch(src_ip: str, messages: list[str]) -> None:
            for msg in messages:
                _send_udp(src_ip, port, msg.encode("utf-8"))
                time.sleep(0.01)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(send_batch, CISCO_IP, cisco_msgs)
            f2 = pool.submit(send_batch, JUNIPER_IP, juniper_msgs)
            f1.result()
            f2.result()

        expected_total = len(cisco_msgs) + len(juniper_msgs)
        _wait_for_raws(isolated_db, expected_total)

        health = client.get("/api/pipeline/health").json()
        assert health["raw_committed"] == expected_total
        assert health["normalized_success"] == expected_total
        assert health["normalized_partial"] == 0
        assert health["normalized_failed"] == 0
        assert health["udp_auth"]["allowlist_enabled"] is True
        assert health["udp_auth"]["rejected_unregistered_ip"] == 0

        with isolated_db, isolated_db.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT r.raw_id, r.raw_payload, r.parse_status, r.parse_error,
                       r.received_at AS raw_received_at, r.event_id, r.event_received_at,
                       r.correlation_scope AS raw_scope,
                       e.id AS ev_id, e.received_at AS ev_received_at, e.creator_raw_id,
                       e.event_time, e.time_status, e.device_id, e.source_ip, e.hostname,
                       e.vendor, e.correlation_scope AS ev_scope, e.normalization_status,
                       e.attributes, e.source_metadata
                FROM public.raw_syslogs r
                JOIN public.events e
                  ON e.id = r.event_id
                 AND e.received_at = r.event_received_at
                ORDER BY e.received_at ASC
                """)
            rows = cur.fetchall()

        assert len(rows) == expected_total
        expected_hashes = {hashlib.sha256(m.encode("utf-8")).hexdigest() for m in (*cisco_msgs, *juniper_msgs)}
        actual_hashes = {hashlib.sha256(r["raw_payload"].encode("utf-8")).hexdigest() for r in rows}
        assert actual_hashes == expected_hashes

        for row in rows:
            assert row["parse_status"] == "success"
            assert row["parse_error"] is None
            assert row["normalization_status"] == "success"
            assert row["raw_id"] == row["ev_id"] == row["creator_raw_id"]
            assert row["raw_received_at"] == row["ev_received_at"]
            assert row["raw_scope"] == row["ev_scope"] == "live"
            assert row["event_time"] is not None
            assert row["attributes"]["interface_layer"] == "physical"

            # Verify raw drill-down API using Storage v2 locator (id, received_at)
            drill = client.get(
                f"/api/v1/events/{row['ev_id']}/raws",
                params={"received_at": row["ev_received_at"].isoformat()},
            )
            assert drill.status_code == 200, drill.text
            body = drill.json()
            assert body["total"] == 1
            assert body["items"][0]["raw_id"] == str(row["raw_id"])
            assert body["items"][0]["is_creator"] is True
            assert body["items"][0]["raw_payload"] == row["raw_payload"]

        # Verify same interface name (GigabitEthernet0/0/0/0) is isolated by device_id & source_ip
        shared_rows = [r for r in rows if r["attributes"]["interface_name"] == SHARED_INTERFACE]
        assert len(shared_rows) == 4
        cisco_shared = [r for r in shared_rows if str(r["device_id"]) == cisco_dev["device_id"]]
        juniper_shared = [r for r in shared_rows if str(r["device_id"]) == juniper_dev["device_id"]]
        assert len(cisco_shared) == 2
        assert len(juniper_shared) == 2
        assert {r["source_ip"] for r in cisco_shared} == {CISCO_IP}
        assert {r["vendor"] for r in cisco_shared} == {"cisco"}
        assert {r["attributes"]["interface_state"] for r in cisco_shared} == {"DOWN", "UP"}
        assert {r["source_ip"] for r in juniper_shared} == {JUNIPER_IP}
        assert {r["vendor"] for r in juniper_shared} == {"juniper"}
        assert {r["attributes"]["interface_state"] for r in juniper_shared} == {"DOWN", "UP"}

        # Verify JVRR em1 events carry physical layer and separate ifAdminStatus
        em1_rows = [r for r in rows if r["attributes"]["interface_name"] == "em1"]
        assert len(em1_rows) == 2
        assert all(str(r["device_id"]) == juniper_dev["device_id"] for r in em1_rows)
        assert {r["attributes"]["interface_state"] for r in em1_rows} == {"DOWN", "UP"}
        assert all(r["source_metadata"]["parser_details"]["if_admin_status"] == "UP" for r in em1_rows)


def test_db_missing_metadata_malformed_and_unregistered_source(isolated_db, monkeypatch):
    """TimescaleDB Storage v2 E2E: missing metadata, malformed logs, zero-byte, and unregistered IP."""
    app = _app_for_db(isolated_db, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        _register_device(client, hostname=CISCO_HOST, vendor="cisco", allowed_ip=CISCO_IP, clock_verified=True)
        _register_device(client, hostname=JUNIPER_HOST, vendor="juniper", allowed_ip=JUNIPER_IP, clock_verified=True)
        _register_device(
            client,
            hostname="xrv-unverified",
            vendor="cisco",
            allowed_ip="127.0.0.4",
            clock_verified=False,
        )
        port = app.state.syslog_receiver.bound_port

        # 1. Unregistered IP -> must be rejected by UDP allowlist (not written to raw_syslogs)
        _send_udp(UNREGISTERED_IP, port, CISCO_DOWN_SHARED.encode("utf-8"))
        # 2. Zero-byte datagram from registered IP -> dropped at UDP receiver
        _send_udp(CISCO_IP, port, b"")
        # 3. Malformed logs from registered IP -> raw_syslogs.parse_status='failed', event_id IS NULL
        _send_udp(CISCO_IP, port, MALFORMED_INVALID_PRI.encode("utf-8"))
        _send_udp(CISCO_IP, port, MALFORMED_GARBAGE.encode("utf-8"))
        # 4. Missing metadata samples -> normalization_status='partial' with explicit diagnostics
        _send_udp(JUNIPER_IP, port, JUNIPER_MISSING_IFNAME.encode("utf-8"))
        _send_udp("127.0.0.4", port, CISCO_NO_TZ_UNVERIFIED.encode("utf-8"))
        # 5. Valid messages after errors -> must still succeed for both vendors
        _send_udp(CISCO_IP, port, CISCO_UP_SHARED.encode("utf-8"))
        _send_udp(JUNIPER_IP, port, JUNIPER_UP_EM1.encode("utf-8"))

        # Expected committed raws = 6 (2 malformed + 2 partial + 2 valid); unregistered & 0-byte excluded
        _wait_for_raws(isolated_db, 6)

        health = client.get("/api/pipeline/health").json()
        assert health["raw_committed"] == 6
        assert health["normalized_success"] == 2
        assert health["normalized_partial"] == 2
        assert health["normalized_failed"] == 2
        assert health["udp_auth"]["allowlist_enabled"] is True
        assert health["udp_auth"]["rejected_unregistered_ip"] == 1

        with isolated_db, isolated_db.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT raw_id, parse_status, parse_error, event_id, source_metadata->>'source_ip' AS source_ip
                FROM public.raw_syslogs
                ORDER BY received_at ASC
                """)
            raws = cur.fetchall()
            cur.execute("""
                SELECT id, source_ip, hostname, vendor, event_time, time_status,
                       normalization_status, source_metadata->'diagnostics' AS diagnostics
                FROM public.events
                ORDER BY received_at ASC
                """)
            events = cur.fetchall()

        assert len(raws) == 6
        assert all(r["source_ip"] != UNREGISTERED_IP for r in raws)
        failed_raws = [r for r in raws if r["parse_status"] == "failed"]
        assert len(failed_raws) == 2
        assert all(r["event_id"] is None for r in failed_raws)
        assert "invalid_pri" in {r["parse_error"] for r in failed_raws}

        assert len(events) == 4
        partial_events = [e for e in events if e["normalization_status"] == "partial"]
        success_events = [e for e in events if e["normalization_status"] == "success"]
        assert len(partial_events) == 2
        assert len(success_events) == 2

        juniper_partial = next(e for e in partial_events if e["vendor"] == "juniper")
        assert "MISSING_GROUP_FIELD" in juniper_partial["diagnostics"]
        assert "missing_interface_or_state" in juniper_partial["diagnostics"]

        cisco_partial = next(e for e in partial_events if e["vendor"] == "cisco")
        assert cisco_partial["event_time"] is None
        assert cisco_partial["time_status"] == "unknown"
        assert "UNKNOWN_EVENT_TIME" in cisco_partial["diagnostics"]
        assert "UNVERIFIED_DEVICE_CLOCK" in cisco_partial["diagnostics"]

        assert {e["vendor"] for e in success_events} == {"cisco", "juniper"}


def _make_fixture_sent_and_records():
    """Helper producing a valid 1-to-1 fixture sent_cases + reconciled payload for unit tests."""
    cisco_id = "11111111-1111-4111-8111-111111111101"
    juniper_id = "22222222-2222-4222-8222-222222222202"
    sent_cases = [
        {
            "case_id": "C-OK-1",
            "source_type": "fixture",
            "source_ip": CISCO_IP,
            "expected_status": "success",
            "expected_device_id": cisco_id,
            "expected_hostname": CISCO_HOST,
            "expected_scope": "live",
            "expected_vendor": "cisco",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": SHARED_INTERFACE,
            "expected_interface_state": "DOWN",
            "expected_interface_layer": "physical",
            "expected_event_time_present": True,
            "expected_event_time": "2026-12-23T07:00:01.100000+00:00",
            "expected_time_status": "inferred",
            "expected_diagnostics": [],
            "payload_sha256": "sha-c1",
        },
        {
            "case_id": "J-OK-1",
            "source_type": "fixture",
            "source_ip": JUNIPER_IP,
            "expected_status": "success",
            "expected_device_id": juniper_id,
            "expected_hostname": JUNIPER_HOST,
            "expected_scope": "live",
            "expected_vendor": "juniper",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": "em1",
            "expected_interface_state": "UP",
            "expected_if_admin_status": "UP",
            "expected_interface_layer": "physical",
            "expected_event_time_present": True,
            "expected_event_time": "2026-12-23T07:00:06.250000+00:00",
            "expected_time_status": "parsed",
            "expected_diagnostics": [],
            "payload_sha256": "sha-j1",
        },
        {
            "case_id": "J-PARTIAL-1",
            "source_type": "fixture",
            "source_ip": JUNIPER_IP,
            "expected_status": "partial",
            "expected_device_id": juniper_id,
            "expected_hostname": JUNIPER_HOST,
            "expected_scope": "live",
            "expected_vendor": "juniper",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": None,
            "expected_interface_state": None,
            "expected_interface_layer": "physical",
            "expected_event_time_present": True,
            "expected_event_time": "2026-12-23T07:01:00+00:00",
            "expected_time_status": "parsed",
            "expected_diagnostics": ["MISSING_GROUP_FIELD", "missing_interface_or_state"],
            "payload_sha256": "sha-jp1",
        },
        {
            "case_id": "C-FAIL-1",
            "source_type": "fixture",
            "source_ip": CISCO_IP,
            "expected_status": "failed",
            "expected_device_id": cisco_id,
            "expected_scope": "live",
            "expected_parse_error": "invalid_pri",
            "payload_sha256": "sha-cf1",
        },
        {
            "case_id": "UNREG-1",
            "source_type": "fixture",
            "source_ip": UNREGISTERED_IP,
            "expected_status": "rejected_unregistered_ip",
            "expected_device_id": None,
            "expected_scope": None,
            "payload_sha256": "sha-unreg",
        },
    ]
    records = [
        {
            "source_type": "fixture",
            "raw_id": "r-c1",
            "raw_sha256": "sha-c1",
            "raw_source_ip": CISCO_IP,
            "parse_status": "success",
            "parse_error": None,
            "normalization_status": "success",
            "event_locator": {"id": "r-c1", "received_at": "2026-12-23T10:00:00+00:00"},
            "creator_raw_id_matches": True,
            "event_time": "2026-12-23T07:00:01.100000+00:00",
            "time_status": "inferred",
            "device_id": cisco_id,
            "hostname": CISCO_HOST,
            "vendor": "cisco",
            "event_type": "interface_state_change",
            "interface_name": SHARED_INTERFACE,
            "interface_state": "DOWN",
            "if_admin_status": None,
            "interface_layer": "physical",
            "diagnostics": [],
            "correlation_scope": "live",
            "raw_api_drilldown_ok": True,
        },
        {
            "source_type": "fixture",
            "raw_id": "r-j1",
            "raw_sha256": "sha-j1",
            "raw_source_ip": JUNIPER_IP,
            "parse_status": "success",
            "parse_error": None,
            "normalization_status": "success",
            "event_locator": {"id": "r-j1", "received_at": "2026-12-23T10:00:01+00:00"},
            "creator_raw_id_matches": True,
            "event_time": "2026-12-23T07:00:06.250000+00:00",
            "time_status": "parsed",
            "device_id": juniper_id,
            "hostname": JUNIPER_HOST,
            "vendor": "juniper",
            "event_type": "interface_state_change",
            "interface_name": "em1",
            "interface_state": "UP",
            "if_admin_status": "UP",
            "interface_layer": "physical",
            "diagnostics": [],
            "correlation_scope": "live",
            "raw_api_drilldown_ok": True,
        },
        {
            "source_type": "fixture",
            "raw_id": "r-jp1",
            "raw_sha256": "sha-jp1",
            "raw_source_ip": JUNIPER_IP,
            "parse_status": "partial",
            "parse_error": "missing_interface_or_state",
            "normalization_status": "partial",
            "event_locator": {"id": "r-jp1", "received_at": "2026-12-23T10:00:02+00:00"},
            "creator_raw_id_matches": True,
            "event_time": "2026-12-23T07:01:00+00:00",
            "time_status": "parsed",
            "device_id": juniper_id,
            "hostname": JUNIPER_HOST,
            "vendor": "juniper",
            "event_type": "interface_state_change",
            "interface_name": None,
            "interface_state": None,
            "if_admin_status": "UP",
            "interface_layer": "physical",
            "diagnostics": ["MISSING_GROUP_FIELD", "missing_interface_or_state"],
            "correlation_scope": "live",
            "raw_api_drilldown_ok": True,
        },
        {
            "source_type": "fixture",
            "raw_id": "r-cf1",
            "raw_sha256": "sha-cf1",
            "raw_source_ip": CISCO_IP,
            "parse_status": "failed",
            "parse_error": "invalid_pri",
            "normalization_status": None,
            "event_locator": None,
            "creator_raw_id_matches": None,
            "event_time": None,
            "time_status": None,
            "device_id": None,
            "vendor": None,
            "event_type": None,
            "interface_name": None,
            "interface_state": None,
            "interface_layer": None,
            "diagnostics": None,
            "correlation_scope": "live",
            "raw_api_drilldown_ok": None,
        },
    ]
    reconciled = {
        "counts": {
            "raw_total": 4,
            "pending": 0,
            "success": 2,
            "partial": 1,
            "failed": 1,
            "events_total": 3,
            "raw_api_verified": 3,
            "unregistered_raw_rows": 0,
            "unregistered_event_rows": 0,
        },
        "records": records,
    }
    return sent_cases, reconciled


def _healthy_pipeline_health(*, rejected: int = 0) -> dict:
    return {
        "state": "running",
        "queue_depth": 0,
        "in_flight": False,
        "udp_auth": {"rejected_unregistered_ip": rejected},
    }


def test_runner_verification_fails_on_empty_pnetlab_404_raws_503_or_pending():
    """Guardrail unit tests for tools/n42_110_multi_vendor_runner.py exit-code checks."""
    from tools.n42_110_multi_vendor_runner import _device_diff_patch, verify_reconciliation

    pnetlab_devices = {
        "cisco_primary": {
            "device_id": "dev-cisco",
            "hostname": "n42-11-xrv",
            "vendor": "cisco",
            "allowed_ips": ["127.0.0.1", "192.168.79.171"],
        },
        "juniper_primary": {
            "device_id": "dev-juniper",
            "hostname": "n42-11-jvrr",
            "vendor": "juniper",
            "allowed_ips": ["127.0.0.2", "192.168.79.172"],
        },
    }

    # 1. pnetlab with 0 rows must fail (no silent green)
    empty = {
        "counts": {
            "raw_total": 0,
            "pending": 0,
            "success": 0,
            "partial": 0,
            "failed": 0,
            "events_total": 0,
            "raw_api_verified": 0,
        },
        "records": [],
    }
    errs = verify_reconciliation("pnetlab", 200, _healthy_pipeline_health(), empty, devices=pnetlab_devices)
    assert any("0 raw_syslogs" in e for e in errs)
    assert any("missing required source 'cisco_primary'" in e for e in errs)
    assert any("missing required source 'juniper_primary'" in e for e in errs)

    # 2. fixture with raw drill-down API disabled (0/3 verified), 503 health, or pending rows must fail
    sent_cases, ok_reconciled = _make_fixture_sent_and_records()
    broken_fixture = {
        "counts": {
            **ok_reconciled["counts"],
            "pending": 1,
            "raw_api_verified": 0,
        },
        "records": ok_reconciled["records"],
    }
    errs2 = verify_reconciliation(
        "fixture",
        503,
        _healthy_pipeline_health(rejected=0),
        broken_fixture,
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=0),
    )
    assert any("HTTP 503" in e for e in errs2)
    assert any("still pending" in e for e in errs2)
    assert any("0/3 events" in e for e in errs2)
    assert any("rejected_unregistered_ip delta>=1" in e for e in errs2)

    # 3. Healthy fixture reconciliation passes cleanly
    assert (
        verify_reconciliation(
            "fixture",
            200,
            _healthy_pipeline_health(rejected=1),
            ok_reconciled,
            sent_cases=sent_cases,
            health_before=_healthy_pipeline_health(rejected=0),
        )
        == []
    )

    # 4. 409 Conflict drift detection unions allowed_ips (never drops existing PNETLab IPs)
    existing = {
        "status": "active",
        "vendor": "cisco",
        "allowed_ips": ["127.0.0.1", "192.168.79.171"],
        "channels": ["udp"],
        "interface_layer": "physical",
        "time_policy": {"timezone_name": "UTC", "reference_year": 2026, "clock_verified": True},
    }
    subset_desired = {
        "status": "active",
        "vendor": "cisco",
        "allowed_ips": ["127.0.0.1"],
        "channels": ["udp"],
        "interface_layer": "physical",
        "timezone_name": "UTC",
        "reference_year": 2026,
        "clock_verified": True,
    }
    assert _device_diff_patch(existing, subset_desired) == {}

    new_ip_desired = {**subset_desired, "allowed_ips": ["127.0.0.5"], "timezone_name": "+07:00"}
    assert _device_diff_patch(existing, new_ip_desired) == {
        "allowed_ips": ["127.0.0.1", "192.168.79.171", "127.0.0.5"],
        "timezone_name": "+07:00",
    }


def test_runner_fixture_fails_on_missing_message_even_when_totals_match():
    """Lead review #1: missing a sent_case must FAIL even if another message keeps totals unchanged."""
    from tools.n42_110_multi_vendor_runner import verify_reconciliation

    sent_cases, reconciled = _make_fixture_sent_and_records()
    # Replace J-OK-1 with a duplicate of C-OK-1 -> raw_total=4, success=2 still match, but J-OK-1 is missing!
    tampered_records = [
        reconciled["records"][0],
        {**reconciled["records"][0], "raw_id": "r-c1-dup"},
        reconciled["records"][2],
        reconciled["records"][3],
    ]
    tampered = {"counts": dict(reconciled["counts"]), "records": tampered_records}
    errs = verify_reconciliation(
        "fixture",
        200,
        _healthy_pipeline_health(rejected=1),
        tampered,
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=0),
    )
    assert any("J-OK-1" in e and "missing DB record" in e for e in errs)
    assert any("unexpected extra DB record" in e for e in errs)


def test_runner_fixture_fails_on_stale_rejected_counter_or_unregistered_db_leak():
    """Lead review #1: stale rejected counter from prior run (delta=0) or DB leak must FAIL."""
    from tools.n42_110_multi_vendor_runner import verify_reconciliation

    sent_cases, reconciled = _make_fixture_sent_and_records()
    # Counter was already 2 before the run and remained 2 after -> delta = 0 -> FAIL
    errs_stale = verify_reconciliation(
        "fixture",
        200,
        _healthy_pipeline_health(rejected=2),
        reconciled,
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=2),
    )
    assert any("rejected_unregistered_ip delta>=1, got 0" in e for e in errs_stale)

    # Unregistered IP created a row in DB -> FAIL even if counter increased
    leaked = {
        "counts": {**reconciled["counts"], "unregistered_raw_rows": 1},
        "records": reconciled["records"],
    }
    errs_leak = verify_reconciliation(
        "fixture",
        200,
        _healthy_pipeline_health(rejected=3),
        leaked,
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=2),
    )
    assert any("unregistered source created DB rows" in e for e in errs_leak)


def test_runner_fixture_fails_on_wrong_device_id_or_scope():
    """Lead review #1: event with mismatched device_id or correlation_scope must FAIL."""
    from tools.n42_110_multi_vendor_runner import verify_reconciliation

    sent_cases, reconciled = _make_fixture_sent_and_records()
    bad_records = [dict(r) for r in reconciled["records"]]
    bad_records[0]["device_id"] = "99999999-9999-4999-8999-999999999999"
    bad_records[1]["correlation_scope"] = "replay"
    bad = {"counts": dict(reconciled["counts"]), "records": bad_records}
    errs = verify_reconciliation(
        "fixture",
        200,
        _healthy_pipeline_health(rejected=1),
        bad,
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=0),
    )
    assert any("C-OK-1" in e and "expected device_id" in e for e in errs)
    assert any("J-OK-1" in e and "expected correlation_scope" in e for e in errs)


def test_runner_fixture_fails_on_corrupted_normalized_fields_and_missing_diagnostics():
    """Lead review #2 (round 2): wrong interface/vendor, missing state/event_time, or missing diagnostics MUST FAIL."""
    from tools.n42_110_multi_vendor_runner import verify_reconciliation

    sent_cases, reconciled = _make_fixture_sent_and_records()
    bad_records = [dict(r) for r in reconciled["records"]]
    # Mutate success case C-OK-1 exactly as TL tested: wrong interface, dropped state & event_time, wrong vendor
    bad_records[0]["interface_name"] = "GigabitEthernet0/0/0/99"
    bad_records[0]["interface_state"] = None
    bad_records[0]["event_time"] = None
    bad_records[0]["vendor"] = "juniper"
    # Mutate partial case J-PARTIAL-1: drop required diagnostic code
    bad_records[2]["diagnostics"] = ["MISSING_GROUP_FIELD"]
    # Mutate failed case C-FAIL-1: wrong parse_error
    bad_records[3]["parse_error"] = "unexpected_error"

    bad = {"counts": dict(reconciled["counts"]), "records": bad_records}
    errs = verify_reconciliation(
        "fixture",
        200,
        _healthy_pipeline_health(rejected=1),
        bad,
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=0),
    )
    assert any("C-OK-1" in e and "expected interface_name" in e for e in errs)
    assert any("C-OK-1" in e and "expected interface_state" in e for e in errs)
    assert any("C-OK-1" in e and "missing or invalid event_time" in e for e in errs)
    assert any("C-OK-1" in e and "expected vendor" in e for e in errs)
    assert any("J-PARTIAL-1" in e and "missing expected diagnostics" in e for e in errs)
    assert any("C-FAIL-1" in e and "expected parse_error" in e for e in errs)


def _make_pnetlab_devices():
    return {
        "cisco_primary": {
            "device_id": "dev-cisco",
            "hostname": "n42-11-xrv",
            "vendor": "cisco",
            "allowed_ips": ["127.0.0.1", "192.168.79.180"],
        },
        "juniper_primary": {
            "device_id": "dev-juniper",
            "hostname": "n42-11-jvrr",
            "vendor": "juniper",
            "allowed_ips": ["127.0.0.2", "192.168.79.172"],
        },
    }


def _make_pnetlab_cisco_event(raw_id: str, state: str) -> dict:
    return {
        "source_type": "real_pnetlab",
        "raw_id": raw_id,
        "raw_source_ip": "127.0.0.1",
        "parse_status": "success",
        "normalization_status": "success",
        "event_locator": {"id": raw_id, "received_at": "2026-12-24T08:53:33+00:00"},
        "creator_raw_id_matches": True,
        "event_time": "2026-12-24T08:47:51+00:00",
        "device_id": "dev-cisco",
        "hostname": "n42-11-xrv",
        "vendor": "cisco",
        "event_type": "interface_state_change",
        "correlation_scope": "live",
        "interface_name": SHARED_INTERFACE,
        "interface_state": state,
        "interface_layer": "physical",
        "raw_api_drilldown_ok": True,
    }


def _make_pnetlab_juniper_raw(raw_id: str = "r-jvrr-1") -> dict:
    return {
        "source_type": "real_pnetlab",
        "raw_id": raw_id,
        "raw_source_ip": "127.0.0.2",
        "parse_status": "failed",
        "normalization_status": None,
        "event_locator": None,
        "creator_raw_id_matches": None,
        "event_time": None,
        "device_id": None,
        "event_type": None,
        "correlation_scope": "live",
        "raw_api_drilldown_ok": None,
    }


def test_runner_pnetlab_fails_on_missing_source_or_wrong_device_mapping():
    """Lead review #2: pnetlab mode must FAIL when a required source is missing or device_id is mis-mapped."""
    from tools.n42_110_multi_vendor_runner import build_pnetlab_summary, verify_reconciliation

    devices = _make_pnetlab_devices()
    cisco_down = _make_pnetlab_cisco_event("r-xrv-down", "DOWN")
    cisco_up = _make_pnetlab_cisco_event("r-xrv-up", "UP")
    juniper_raw = _make_pnetlab_juniper_raw("r-jvrr-1")

    cisco_only = {
        "counts": {
            "raw_total": 2,
            "pending": 0,
            "success": 2,
            "partial": 0,
            "failed": 0,
            "events_total": 2,
            "raw_api_verified": 2,
        },
        "records": [cisco_down, cisco_up],
    }
    # 1. Cisco only -> missing Juniper -> MUST FAIL
    errs_missing = verify_reconciliation("pnetlab", 200, _healthy_pipeline_health(), cisco_only, devices=devices)
    assert any("missing required source 'juniper_primary'" in e for e in errs_missing)

    # 2. Both sources present, but Cisco IP mapped to Juniper device_id -> MUST FAIL
    mismapped = {
        "counts": {
            "raw_total": 3,
            "pending": 0,
            "success": 2,
            "partial": 0,
            "failed": 1,
            "events_total": 2,
            "raw_api_verified": 2,
        },
        "records": [{**cisco_down, "device_id": "dev-juniper"}, cisco_up, juniper_raw],
    }
    errs_map = verify_reconciliation("pnetlab", 200, _healthy_pipeline_health(), mismapped, devices=devices)
    assert any("device mapping mismatch" in e and "dev-juniper" in e for e in errs_map)

    # 3. Both sources present (Cisco UP + DOWN + Juniper real raw) -> PASS
    valid_both = {
        "counts": dict(mismapped["counts"]),
        "records": [cisco_down, cisco_up, juniper_raw],
    }
    assert verify_reconciliation("pnetlab", 200, _healthy_pipeline_health(), valid_both, devices=devices) == []
    summary = build_pnetlab_summary(devices, valid_both["records"])
    assert summary["cisco_real_link_up_down"]["count"] == 2
    assert summary["cisco_real_link_up_down"]["source_type"] == "real_pnetlab"
    assert summary["juniper_real_raw"]["raw_total"] == 1
    assert summary["juniper_real_raw"]["interface_state_change_events"] == 0
    assert summary["juniper_fixture_link_up_down"]["source_type"] == "fixture"


def test_runner_pnetlab_fails_when_only_failed_raws_or_missing_cisco_up_down_or_bad_locator():
    """Lead review #2 (round 2): pnetlab with only failed raws (0 events) or missing UP/DOWN/port/scope MUST FAIL."""
    from tools.n42_110_multi_vendor_runner import verify_reconciliation

    devices = _make_pnetlab_devices()

    # 1. Both sources have 1 failed raw each, 0 events, no device_id -> MUST FAIL
    failed_only = {
        "counts": {
            "raw_total": 2,
            "pending": 0,
            "success": 0,
            "partial": 0,
            "failed": 2,
            "events_total": 0,
            "raw_api_verified": 0,
        },
        "records": [
            {**_make_pnetlab_juniper_raw("r-xrv-failed"), "raw_source_ip": "127.0.0.1"},
            _make_pnetlab_juniper_raw("r-jvrr-failed"),
        ],
    }
    errs_failed_only = verify_reconciliation("pnetlab", 200, _healthy_pipeline_health(), failed_only, devices=devices)
    assert any("missing verified Cisco DOWN event" in e for e in errs_failed_only)
    assert any("missing verified Cisco UP event" in e for e in errs_failed_only)

    # 2. Cisco has only DOWN (missing UP) -> MUST FAIL
    down_only = {
        "counts": {
            "raw_total": 2,
            "pending": 0,
            "success": 1,
            "partial": 0,
            "failed": 1,
            "events_total": 1,
            "raw_api_verified": 1,
        },
        "records": [_make_pnetlab_cisco_event("r-xrv-down", "DOWN"), _make_pnetlab_juniper_raw("r-jvrr-1")],
    }
    errs_down_only = verify_reconciliation("pnetlab", 200, _healthy_pipeline_health(), down_only, devices=devices)
    assert any("missing verified Cisco UP event" in e for e in errs_down_only)

    # 3. Cisco UP/DOWN exist, but wrong interface name, wrong scope, or failed drill-down -> MUST FAIL
    bad_events = {
        "counts": {
            "raw_total": 3,
            "pending": 0,
            "success": 2,
            "partial": 0,
            "failed": 1,
            "events_total": 2,
            "raw_api_verified": 1,
        },
        "records": [
            {**_make_pnetlab_cisco_event("r-xrv-down", "DOWN"), "interface_name": "GigabitEthernet0/0/0/9"},
            {
                **_make_pnetlab_cisco_event("r-xrv-up", "UP"),
                "correlation_scope": "replay",
                "raw_api_drilldown_ok": False,
            },
            _make_pnetlab_juniper_raw("r-jvrr-1"),
        ],
    }
    errs_bad = verify_reconciliation("pnetlab", 200, _healthy_pipeline_health(), bad_events, devices=devices)
    assert any("missing verified Cisco DOWN event" in e for e in errs_bad)
    assert any("missing verified Cisco UP event" in e for e in errs_bad)
    assert any("correlation_scope" in e for e in errs_bad)
    assert any("raw drill-down API" in e for e in errs_bad)


def test_runner_pnetlab_fails_closed_on_invalid_or_failed_fixture_manifest(tmp_path):
    """pnetlab mode must fail-closed when --fixture-manifest is missing or has verification_passed!=True."""
    import json

    from tools.n42_110_multi_vendor_runner import verify_reconciliation

    devices = _make_pnetlab_devices()
    valid_pnetlab = {
        "counts": {
            "raw_total": 3,
            "pending": 0,
            "success": 2,
            "partial": 0,
            "failed": 1,
            "events_total": 2,
            "raw_api_verified": 2,
        },
        "records": [
            _make_pnetlab_cisco_event("r-xrv-down", "DOWN"),
            _make_pnetlab_cisco_event("r-xrv-up", "UP"),
            _make_pnetlab_juniper_raw("r-jvrr-1"),
        ],
    }

    # 1. verification_passed=False -> MUST FAIL
    failed_manifest = tmp_path / "failed_manifest.json"
    failed_manifest.write_text(json.dumps({"mode": "fixture", "verification_passed": False}), encoding="utf-8")
    errs_false = verify_reconciliation(
        "pnetlab",
        200,
        _healthy_pipeline_health(),
        valid_pnetlab,
        devices=devices,
        fixture_manifest_path=str(failed_manifest),
    )
    assert any("verification_passed=False" in e for e in errs_false)

    # 2. Missing file -> MUST FAIL
    errs_missing = verify_reconciliation(
        "pnetlab",
        200,
        _healthy_pipeline_health(),
        valid_pnetlab,
        devices=devices,
        fixture_manifest_path=str(tmp_path / "does_not_exist.json"),
    )
    assert any("fixture manifest not found" in e for e in errs_missing)

    # 3. Hollow manifest with only mode + verification_passed=True (missing counts/drain/exit_code) -> MUST FAIL
    hollow_manifest = tmp_path / "hollow_manifest.json"
    hollow_manifest.write_text(json.dumps({"mode": "fixture", "verification_passed": True}), encoding="utf-8")
    errs_hollow = verify_reconciliation(
        "pnetlab",
        200,
        _healthy_pipeline_health(),
        valid_pnetlab,
        devices=devices,
        fixture_manifest_path=str(hollow_manifest),
    )
    assert any("verification_errors" in e for e in errs_hollow)
    assert any("exit_code" in e for e in errs_hollow)
    assert any("drain_status" in e for e in errs_hollow)
    assert any("reconciliation.counts" in e for e in errs_hollow)

    # 4. Complete valid fixture manifest -> PASS
    ok_manifest = tmp_path / "ok_manifest.json"
    ok_manifest.write_text(
        json.dumps(
            {
                "mode": "fixture",
                "verification_passed": True,
                "verification_errors": [],
                "exit_code": 0,
                "drain_status": {
                    "drained": True,
                    "timed_out": False,
                    "deadline_exceeded": False,
                    "timeout_seconds": 15.0,
                    "elapsed_seconds": 0.15,
                    "reason": None,
                },
                "reconciliation": {"counts": {"raw_total": 10}},
            }
        ),
        encoding="utf-8",
    )
    assert (
        verify_reconciliation(
            "pnetlab",
            200,
            _healthy_pipeline_health(),
            valid_pnetlab,
            devices=devices,
            fixture_manifest_path=str(ok_manifest),
        )
        == []
    )


def test_runner_fails_on_drain_timeout_or_nonzero_queue_depth_or_in_flight(monkeypatch):
    """Lead review round 3: HTTP 200 + DB pending=0 but queue_depth>0 or in_flight=True or drain timeout MUST FAIL."""
    import tools.n42_110_multi_vendor_runner as runner

    sent_cases, ok_reconciled = _make_fixture_sent_and_records()
    devices = _make_pnetlab_devices()
    valid_pnetlab = {
        "counts": {
            "raw_total": 3,
            "pending": 0,
            "success": 2,
            "partial": 0,
            "failed": 1,
            "events_total": 2,
            "raw_api_verified": 2,
        },
        "records": [
            _make_pnetlab_cisco_event("r-xrv-down", "DOWN"),
            _make_pnetlab_cisco_event("r-xrv-up", "UP"),
            _make_pnetlab_juniper_raw("r-jvrr-1"),
        ],
    }

    # 1. Exact TL repro: HTTP 200, DB pending=0, but queue_depth=12 and in_flight=True -> MUST FAIL in both modes
    busy_health = {
        "state": "running",
        "queue_depth": 12,
        "in_flight": True,
        "udp_auth": {"rejected_unregistered_ip": 1},
    }
    errs_fix = runner.verify_reconciliation(
        "fixture",
        200,
        busy_health,
        ok_reconciled,
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=0),
    )
    assert any("queue_depth=12" in e for e in errs_fix)
    assert any("in_flight=True" in e for e in errs_fix)

    errs_pnet = runner.verify_reconciliation("pnetlab", 200, busy_health, valid_pnetlab, devices=devices)
    assert any("queue_depth=12" in e for e in errs_pnet)
    assert any("in_flight=True" in e for e in errs_pnet)

    # 2. _wait_for_drain() timeout vs success explicit state
    class _FakeCursor:
        def __init__(self, row):
            self._row = row

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, *_args, **_kwargs):
            return None

        def fetchone(self):
            return self._row

    class _FakeConn:
        def __init__(self, row):
            self._row = row

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return _FakeCursor(self._row)

        def close(self):
            return None

    class _FakeClient:
        def __init__(self, status, payload):
            self._status = status
            self._payload = payload

        def request(self, _method, _path):
            return self._status, self._payload

    monkeypatch.setattr(runner.psycopg2, "connect", lambda _dsn: _FakeConn((0, 10)))

    # 2a. Timeout with HTTP 200, DB pending=0, queue_depth=12, in_flight=True
    st, hp, drain_timeout = runner._wait_for_drain(
        "postgresql://fake",
        _FakeClient(200, busy_health),
        datetime.now(timezone.utc),
        target_ips=[CISCO_IP],
        timeout_s=0.05,
        min_finalized=10,
    )
    assert st == 200
    assert drain_timeout["drained"] is False
    assert drain_timeout["timed_out"] is True
    assert "drain timeout" in drain_timeout["reason"]
    assert "queue_depth=12" in drain_timeout["reason"]
    assert "in_flight=True" in drain_timeout["reason"]

    errs_timeout = runner.verify_reconciliation(
        "fixture",
        st,
        hp,
        ok_reconciled,
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=0),
        drain_status=drain_timeout,
    )
    assert any("pipeline drain did not complete before timeout" in e for e in errs_timeout)
    assert any("queue_depth=12" in e for e in errs_timeout)
    assert any("in_flight=True" in e for e in errs_timeout)

    # 2b. Successful drain returns drained=True, timed_out=False, reason=None -> PASS
    st2, hp2, drain_ok = runner._wait_for_drain(
        "postgresql://fake",
        _FakeClient(200, _healthy_pipeline_health(rejected=1)),
        datetime.now(timezone.utc),
        target_ips=[CISCO_IP],
        timeout_s=0.5,
        min_finalized=10,
    )
    assert st2 == 200
    assert drain_ok["drained"] is True
    assert drain_ok["timed_out"] is False
    assert drain_ok["reason"] is None
    assert (
        runner.verify_reconciliation(
            "fixture",
            st2,
            hp2,
            ok_reconciled,
            sent_cases=sent_cases,
            health_before=_healthy_pipeline_health(rejected=0),
            drain_status=drain_ok,
        )
        == []
    )


def test_db_runner_wait_for_drain_timeout_and_success_on_timescaledb(isolated_db, monkeypatch):
    """TimescaleDB E2E: verify _wait_for_drain() distinguishes drain timeout vs clean drain on real DB."""
    import tools.n42_110_multi_vendor_runner as runner

    dsn = lab_dsn(isolated_db)
    since_utc = datetime.now(timezone.utc)

    class _StaticHealthClient:
        def __init__(self, status: int, body: dict):
            self._status = status
            self._body = body

        def request(self, _method: str, _path: str):
            return self._status, self._body

    # 1. Real TimescaleDB query (pending=0, finalized=0), HTTP 200, but queue_depth=12 & in_flight=True -> TIMEOUT
    st_to, hp_to, drain_to = runner._wait_for_drain(
        dsn,
        _StaticHealthClient(200, {"state": "running", "queue_depth": 12, "in_flight": True}),
        since_utc,
        target_ips=[CISCO_IP, JUNIPER_IP],
        timeout_s=0.05,
        min_finalized=0,
    )
    assert st_to == 200
    assert drain_to["drained"] is False
    assert drain_to["timed_out"] is True
    assert drain_to["pending_rows"] == 0
    assert "queue_depth=12" in drain_to["reason"]
    assert "in_flight=True" in drain_to["reason"]

    # 2. Real TimescaleDB query (pending=0), HTTP 200, queue_depth=0 & in_flight=False,
    #    but health returns AFTER deadline (0.15s > 0.10s) -> MUST TIMEOUT (drained=False, timed_out=True)
    class _SlowHealthyClient:
        def __init__(self, delay_s: float):
            self._delay_s = delay_s
            self.seen_timeouts: list[float] = []

        def request(self, _method: str, _path: str, *, timeout: float = 10.0):
            self.seen_timeouts.append(timeout)
            time.sleep(self._delay_s)
            return 200, _healthy_pipeline_health()

    slow_client = _SlowHealthyClient(delay_s=0.15)
    st_late, hp_late, drain_late = runner._wait_for_drain(
        dsn,
        slow_client,
        since_utc,
        target_ips=[CISCO_IP, JUNIPER_IP],
        timeout_s=0.10,
        min_finalized=0,
    )
    assert st_late == 200
    assert slow_client.seen_timeouts and slow_client.seen_timeouts[0] <= 0.10
    assert drain_late["drained"] is False
    assert drain_late["timed_out"] is True
    assert drain_late["deadline_exceeded"] is True
    assert drain_late["elapsed_seconds"] > 0.10
    assert "deadline exceeded" in drain_late["reason"]

    # 3. Real TimescaleDB query (pending=0), HTTP 200, queue_depth=0 & in_flight=False within deadline -> DRAINED
    st_ok, hp_ok, drain_ok = runner._wait_for_drain(
        dsn,
        _StaticHealthClient(200, _healthy_pipeline_health()),
        since_utc,
        target_ips=[CISCO_IP, JUNIPER_IP],
        timeout_s=1.0,
        min_finalized=0,
    )
    assert st_ok == 200
    assert drain_ok["drained"] is True
    assert drain_ok["timed_out"] is False
    assert drain_ok["deadline_exceeded"] is False
    assert drain_ok["reason"] is None


def test_db_reconcile_storage_v2_base64_payload_encoding_via_normalization_store(isolated_db):
    """Cross-module TimescaleDB E2E: NormalizationStore payload_encoding='base64' hashes original bytes in runner."""
    from uuid import uuid4

    from app.models.raw_event import RawEvent
    from app.pipeline.contracts import MappedNormalization
    import tools.n42_110_multi_vendor_runner as runner

    dsn = lab_dsn(isolated_db)
    raw_bytes = b"\xff\xfe\xfd<187>xrv raw-binary-test"
    now_dt = datetime.now(timezone.utc)
    raw_id = uuid4()

    store = NormalizationStore(dsn)
    try:
        receipt = store.append_raw(
            RawEvent(raw_bytes, CISCO_IP, now_dt, "udp"),
            raw_id=raw_id,
            scope="live",
        )
        store.finalize(
            receipt,
            MappedNormalization(
                status="failed",
                error="invalid_encoding",
                diagnostics=(),
                event_row=None,
            ),
        )
    finally:
        store.close()

    class _DummyClient:
        def request(self, _method: str, _path: str):
            return 200, {}

    reconciled = runner.reconcile_storage_v2(
        dsn,
        _DummyClient(),
        now_dt,
        target_ips=[CISCO_IP],
        target_device_ids=[],
    )
    matched = [r for r in reconciled["records"] if r["raw_id"] == str(raw_id)]
    assert len(matched) == 1
    rec = matched[0]
    assert rec["raw_encoding"] == "base64"
    assert rec["parse_status"] == "failed"
    assert rec["parse_error"] == "invalid_encoding"
    assert rec["raw_sha256"] == hashlib.sha256(raw_bytes).hexdigest()

    # M3a: Misrouted event from target_ips assigned to a 3rd device_id MUST still be visible in reconcile_storage_v2
    # M3b: Pending/committed rows from another correlation_scope ('replay:...') MUST NOT hang or pollute 'live'
    import psycopg2

    third_dev_id = uuid4()
    other_target_dev_id = uuid4()
    misrouted_raw_id = uuid4()
    replay_raw_id = uuid4()
    conn = psycopg2.connect(dsn)
    try:
        with conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.devices (id, hostname, source_metadata)
                VALUES (%s, 'other-rtr', '{"vendor": "cisco"}'::jsonb)
                """,
                (str(third_dev_id),),
            )
            cur.execute(
                """
                INSERT INTO public.raw_syslogs (
                    raw_id, raw_payload, received_at, ingest_source, correlation_scope,
                    source_metadata, parse_status
                ) VALUES (
                    %s, 'misrouted-msg', %s, 'udp', 'live',
                    '{"source_ip": "127.0.0.1", "payload_encoding": "utf-8"}'::jsonb,
                    'pending'
                )
                """,
                (str(misrouted_raw_id), now_dt),
            )
            cur.execute(
                """
                INSERT INTO public.events (
                    id, received_at, creator_raw_id, time_status, device_id, source_ip, hostname,
                    vendor, event_type, correlation_scope, normalization_status, attributes, source_metadata
                ) VALUES (
                    %s, %s, %s, 'unknown', %s, '127.0.0.1', 'other-rtr',
                    'cisco', 'interface_state_change', 'live', 'success', '{}'::jsonb, '{}'::jsonb
                )
                """,
                (str(misrouted_raw_id), now_dt, str(misrouted_raw_id), str(third_dev_id)),
            )
            cur.execute(
                """
                UPDATE public.raw_syslogs
                SET parse_status = 'success', event_id = %s, event_received_at = %s
                WHERE raw_id = %s
                """,
                (str(misrouted_raw_id), now_dt, str(misrouted_raw_id)),
            )
            cur.execute(
                """
                INSERT INTO public.raw_syslogs (
                    raw_id, raw_payload, received_at, ingest_source, correlation_scope,
                    source_metadata, parse_status
                ) VALUES (
                    %s, 'replay-pending-msg', %s, 'file', 'replay:other-job',
                    '{"source_ip": "127.0.0.1", "payload_encoding": "utf-8"}'::jsonb,
                    'pending'
                )
                """,
                (str(replay_raw_id), now_dt),
            )
    finally:
        conn.close()

    class _HealthyClient:
        def request(self, _method: str, _path: str, *, timeout: float = 10.0):
            return 200, _healthy_pipeline_health()

    _st, _hp, drain_live = runner._wait_for_drain(
        dsn,
        _HealthyClient(),
        now_dt,
        target_ips=[CISCO_IP],
        timeout_s=1.0,
        min_finalized=1,
        expected_scope="live",
    )
    assert drain_live["drained"] is True
    assert drain_live["pending_rows"] == 0

    rec_live = runner.reconcile_storage_v2(
        dsn,
        _DummyClient(),
        now_dt,
        target_ips=[CISCO_IP],
        target_device_ids=[str(other_target_dev_id)],
        expected_scope="live",
    )
    visible_ids = {r["raw_id"] for r in rec_live["records"]}
    assert str(misrouted_raw_id) in visible_ids
    assert str(replay_raw_id) not in visible_ids


def test_runner_fails_when_healthy_response_arrives_after_deadline(monkeypatch, tmp_path):
    """Lead review round 4: queue=0, in_flight=False, DB pending=0 returning AFTER --wait-seconds MUST FAIL (exit 1)."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import json
    import threading

    import tools.n42_110_multi_vendor_runner as runner

    sent_cases, ok_reconciled = _make_fixture_sent_and_records()
    db_calls: list[dict] = []

    class _FakeCursor:
        def __init__(self, row, delay_s: float = 0.0):
            self._row = row
            self._delay_s = delay_s

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, *_args, **_kwargs):
            if self._delay_s > 0:
                time.sleep(self._delay_s)

        def fetchone(self):
            return self._row

    class _FakeConn:
        def __init__(self, row, delay_s: float = 0.0):
            self._row = row
            self._delay_s = delay_s

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return _FakeCursor(self._row, delay_s=self._delay_s)

        def close(self):
            return None

    # 1. Slow health returns 200 + empty queue AFTER deadline (0.16s > 0.10s) -> drained=False, timed_out=True
    class _SlowHealthClient:
        def __init__(self):
            self.timeouts: list[float] = []

        def request(self, _method: str, _path: str, *, timeout: float = 10.0):
            self.timeouts.append(timeout)
            time.sleep(0.16)
            return 200, _healthy_pipeline_health(rejected=1)

    monkeypatch.setattr(runner.psycopg2, "connect", lambda _dsn, **kw: (db_calls.append(kw) or _FakeConn((0, 10))))
    slow_health = _SlowHealthClient()
    st_h, hp_h, drain_h = runner._wait_for_drain(
        "postgresql://fake",
        slow_health,
        datetime.now(timezone.utc),
        target_ips=[CISCO_IP],
        timeout_s=0.10,
        min_finalized=10,
    )
    assert st_h == 200
    assert slow_health.timeouts and slow_health.timeouts[0] <= 0.10
    assert drain_h["drained"] is False
    assert drain_h["timed_out"] is True
    assert drain_h["deadline_exceeded"] is True
    assert drain_h["elapsed_seconds"] > 0.10
    assert "deadline exceeded" in drain_h["reason"]
    assert (
        len(
            runner.verify_reconciliation(
                "fixture",
                st_h,
                hp_h,
                ok_reconciled,
                sent_cases=sent_cases,
                health_before=_healthy_pipeline_health(rejected=0),
                drain_status=drain_h,
            )
        )
        > 0
    )

    # 2. Fast health (200, queue=0) + slow DB query returning pending=0 AFTER deadline -> drained=False, timed_out=True
    class _FastHealthClient:
        def request(self, _method: str, _path: str, *, timeout: float = 10.0):
            assert timeout > 0
            return 200, _healthy_pipeline_health(rejected=1)

    db_calls.clear()
    monkeypatch.setattr(
        runner.psycopg2,
        "connect",
        lambda _dsn, **kw: (db_calls.append(kw) or _FakeConn((0, 10), delay_s=0.08)),
    )
    st_db, hp_db, drain_db = runner._wait_for_drain(
        "postgresql://fake",
        _FastHealthClient(),
        datetime.now(timezone.utc),
        target_ips=[CISCO_IP],
        timeout_s=0.10,
        min_finalized=10,
    )
    assert st_db == 200
    assert db_calls and db_calls[0].get("connect_timeout") == 1
    assert "statement_timeout=" in db_calls[0].get("options", "")
    assert drain_db["drained"] is False
    assert drain_db["timed_out"] is True
    assert drain_db["deadline_exceeded"] is True
    assert drain_db["pending_rows"] == 0
    assert "deadline exceeded" in drain_db["reason"]

    # 3. Real HTTP server slower than --wait-seconds: ApiClient bounds socket timeout by remaining budget
    class _DelayedHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            time.sleep(0.35)
            body = json.dumps(_healthy_pipeline_health()).encode("utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *_args):
            return None

    server = HTTPServer(("127.0.0.1", 0), _DelayedHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    try:
        real_client = runner.ApiClient(f"http://127.0.0.1:{port}")
        t0 = time.monotonic()
        _st_srv, _hp_srv, drain_srv = runner._wait_for_drain(
            "postgresql://fake",
            real_client,
            datetime.now(timezone.utc),
            target_ips=[CISCO_IP],
            timeout_s=0.10,
            min_finalized=0,
        )
        elapsed_srv = time.monotonic() - t0
    finally:
        thread.join(timeout=1.0)
        server.server_close()

    assert drain_srv["drained"] is False
    assert drain_srv["timed_out"] is True
    assert elapsed_srv < 0.30

    # 4. Defense-in-depth: verify_reconciliation rejects elapsed_seconds > timeout_seconds even if drained=True
    tampered_drain = {
        "drained": True,
        "timed_out": False,
        "deadline_exceeded": False,
        "timeout_seconds": 0.10,
        "elapsed_seconds": 0.26,
        "reason": None,
    }
    errs_tampered_drain = runner.verify_reconciliation(
        "fixture",
        200,
        _healthy_pipeline_health(rejected=1),
        ok_reconciled,
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=0),
        drain_status=tampered_drain,
    )
    assert any("pipeline drain did not complete before timeout" in e for e in errs_tampered_drain)

    # 5. End-to-end CLI main() exits with code 1 when healthy response arrives after --wait-seconds
    out_file = tmp_path / "late-timeout-report.json"
    devices = _make_pnetlab_devices()
    valid_pnetlab = {
        "counts": {
            "raw_total": 3,
            "pending": 0,
            "success": 2,
            "partial": 0,
            "failed": 1,
            "events_total": 2,
            "raw_api_verified": 2,
        },
        "records": [
            _make_pnetlab_cisco_event("r-xrv-down", "DOWN"),
            _make_pnetlab_cisco_event("r-xrv-up", "UP"),
            _make_pnetlab_juniper_raw("r-jvrr-1"),
        ],
    }
    monkeypatch.setattr(
        runner,
        "_ensure_device",
        lambda _client, spec: {
            **(devices["cisco_primary"] if spec["vendor"] == "cisco" else devices["juniper_primary"]),
            "channels": ["udp"],
            "interface_layer": "physical",
            "time_policy": {"timezone_name": "UTC", "reference_year": 2026, "clock_verified": True},
        },
    )
    monkeypatch.setattr(
        runner.ApiClient,
        "request",
        lambda _self, _method, _path, _payload=None, *, timeout=10.0: (
            time.sleep(0.15) or (200, _healthy_pipeline_health())
        ),
    )
    orig_reconcile = runner.reconcile_storage_v2
    monkeypatch.setattr(runner, "reconcile_storage_v2", lambda *_a, **_kw: valid_pnetlab)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "n42_110_multi_vendor_runner.py",
            "--mode",
            "pnetlab",
            "--db-dsn",
            "postgresql://fake",
            "--cisco-ip",
            "127.0.0.1",
            "--juniper-ip",
            "127.0.0.2",
            "--wait-seconds",
            "0.10",
            "--output",
            str(out_file),
        ],
    )
    rc = runner.main()
    assert rc == 1
    written = json.loads(out_file.read_text(encoding="utf-8"))
    assert written["verification_passed"] is False
    assert written["exit_code"] == 1
    assert written["drain_status"]["drained"] is False
    assert written["drain_status"]["timed_out"] is True
    assert written["drain_status"]["deadline_exceeded"] is True

    # 6. Truncated HTTP response (IncompleteRead) is caught cleanly in _wait_for_drain & reconcile_storage_v2
    import http.client

    class _IncompleteClient:
        def request(self, _method: str, _path: str, _payload=None, *, timeout: float = 10.0):
            raise http.client.IncompleteRead(b'{"partial": 1', 487)

    st_inc, hp_inc, drain_inc = runner._wait_for_drain(
        "postgresql://fake",
        _IncompleteClient(),
        datetime.now(timezone.utc),
        target_ips=[CISCO_IP],
        timeout_s=0.05,
        min_finalized=0,
    )
    assert st_inc == 0
    assert hp_inc == {}
    assert drain_inc["drained"] is False
    assert drain_inc["timed_out"] is True
    assert "IncompleteRead" in drain_inc["reason"]

    now_dt = datetime.now(timezone.utc)

    class _FakeReconcileCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, *_args, **_kwargs):
            return None

        def fetchall(self):
            return [
                {
                    "raw_id": "raw-inc-1",
                    "raw_payload": "msg",
                    "parse_status": "success",
                    "parse_error": None,
                    "ingest_source": "udp",
                    "raw_source_ip": CISCO_IP,
                    "raw_encoding": "utf-8",
                    "raw_received_at": now_dt,
                    "raw_scope": "live",
                    "event_id": "ev-inc-1",
                    "ev_id": "ev-inc-1",
                    "ev_received_at": now_dt,
                    "creator_raw_id": "raw-inc-1",
                    "event_time": now_dt,
                    "time_status": "parsed",
                    "device_id": "dev-1",
                    "hostname": "xrv",
                    "vendor": "cisco",
                    "event_type": "interface_state_change",
                    "ev_scope": "live",
                    "attributes": {
                        "interface_name": SHARED_INTERFACE,
                        "interface_state": "DOWN",
                        "interface_layer": "physical",
                    },
                    "normalization_status": "success",
                    "if_admin_status": None,
                    "diagnostics": [],
                }
            ]

    class _FakeReconcileConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self, **_kwargs):
            return _FakeReconcileCursor()

        def close(self):
            return None

    monkeypatch.setattr(runner, "reconcile_storage_v2", orig_reconcile)
    monkeypatch.setattr(runner.psycopg2, "connect", lambda _dsn, **_kw: _FakeReconcileConn())
    rec_inc = runner.reconcile_storage_v2(
        "postgresql://fake",
        _IncompleteClient(),
        now_dt,
        target_ips=[CISCO_IP],
        target_device_ids=["dev-1"],
    )
    assert rec_inc["counts"]["raw_api_verified"] == 0
    assert rec_inc["records"][0]["raw_api_drilldown_ok"] is False

    # 7. Sub-microsecond overshoot (elapsed=0.1000001 > timeout=0.1) preserves elapsed_seconds > timeout_seconds
    ticks = iter([100.0, 100.001, 100.002, 100.003, 100.1000001])
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(runner.psycopg2, "connect", lambda _dsn, **_kw: _FakeConn((0, 10)))
    _st_sub, _hp_sub, drain_sub = runner._wait_for_drain(
        "postgresql://fake",
        _FastHealthClient(),
        datetime.now(timezone.utc),
        target_ips=[CISCO_IP],
        timeout_s=0.10,
        min_finalized=10,
    )
    assert drain_sub["drained"] is False
    assert drain_sub["timed_out"] is True
    assert drain_sub["deadline_exceeded"] is True
    assert drain_sub["elapsed_seconds"] > drain_sub["timeout_seconds"]
    assert f"elapsed={drain_sub['elapsed_seconds']}s > timeout=0.1s" in drain_sub["reason"]


def test_runner_hardening_base64_sha_orphan_raw_degraded_health_duplicate_ip_and_edge_cases(tmp_path):
    """Regression suite covering high/medium/low runner hardening edge cases."""
    import base64
    import json

    import tools.n42_110_multi_vendor_runner as runner

    # 1. Base64 raw_encoding SHA-256 hashes original datagram bytes (not base64 text)
    raw_bytes = b"\xff\xfe\xfd<187>non-utf8"
    b64_payload = base64.b64encode(raw_bytes).decode("ascii")
    assert runner._compute_raw_sha256(b64_payload, "base64") == hashlib.sha256(raw_bytes).hexdigest()

    # 2. HTTP 200 with state='degraded' or ready=False MUST FAIL
    sent_cases, ok_reconciled = _make_fixture_sent_and_records()
    degraded = {
        "state": "degraded",
        "ready": False,
        "queue_depth": 0,
        "in_flight": False,
        "udp_auth": {"rejected_unregistered_ip": 1},
    }
    errs_deg = runner.verify_reconciliation(
        "fixture",
        200,
        degraded,
        ok_reconciled,
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=0),
    )
    assert any("state='degraded'" in e for e in errs_deg)
    assert any("ready=False" in e for e in errs_deg)

    # 3. pnetlab orphan raw (parse_status='success' without joined event) MUST FAIL
    devices = _make_pnetlab_devices()
    orphan_raw = {
        "source_type": "real_pnetlab",
        "raw_id": "r-orphan",
        "raw_source_ip": "127.0.0.2",
        "parse_status": "success",
        "normalization_status": None,
        "event_locator": None,
        "creator_raw_id_matches": None,
        "event_time": None,
        "device_id": None,
        "correlation_scope": "live",
        "raw_api_drilldown_ok": None,
    }
    pnetlab_orphan = {
        "counts": {
            "raw_total": 3,
            "pending": 0,
            "success": 3,
            "partial": 0,
            "failed": 0,
            "events_total": 2,
            "raw_api_verified": 2,
        },
        "records": [
            _make_pnetlab_cisco_event("r-xrv-down", "DOWN"),
            _make_pnetlab_cisco_event("r-xrv-up", "UP"),
            orphan_raw,
        ],
    }
    errs_orphan = runner.verify_reconciliation(
        "pnetlab", 200, _healthy_pipeline_health(), pnetlab_orphan, devices=devices
    )
    assert any("r-orphan" in e and "missing or invalid event_locator" in e for e in errs_orphan)

    # 4. pnetlab tampered fixture manifest (verification_passed=True with errors or raw_total=0) -> FAIL
    tampered_manifest = tmp_path / "tampered.json"
    tampered_manifest.write_text(
        json.dumps(
            {
                "mode": "fixture",
                "verification_passed": True,
                "verification_errors": ["tampered error"],
                "reconciliation": {"counts": {"raw_total": 0}},
            }
        ),
        encoding="utf-8",
    )
    valid_pnetlab = {
        "counts": {
            "raw_total": 3,
            "pending": 0,
            "success": 2,
            "partial": 0,
            "failed": 1,
            "events_total": 2,
            "raw_api_verified": 2,
        },
        "records": [
            _make_pnetlab_cisco_event("r-xrv-down", "DOWN"),
            _make_pnetlab_cisco_event("r-xrv-up", "UP"),
            _make_pnetlab_juniper_raw("r-jvrr-1"),
        ],
    }
    errs_tampered = runner.verify_reconciliation(
        "pnetlab",
        200,
        _healthy_pipeline_health(),
        valid_pnetlab,
        devices=devices,
        fixture_manifest_path=str(tampered_manifest),
    )
    assert any("non-empty verification_errors" in e for e in errs_tampered)
    assert any("invalid raw_total=0" in e for e in errs_tampered)

    # 5. pnetlab duplicate allowed_ips across devices MUST FAIL
    dup_devices = {
        "cisco_primary": {**devices["cisco_primary"], "allowed_ips": ["127.0.0.1"]},
        "juniper_primary": {**devices["juniper_primary"], "allowed_ips": ["127.0.0.1", "127.0.0.2"]},
    }
    errs_dup = runner.verify_reconciliation(
        "pnetlab", 200, _healthy_pipeline_health(), valid_pnetlab, devices=dup_devices
    )
    assert any("duplicate allowed_ip '127.0.0.1'" in e for e in errs_dup)

    # 6. Fixture strictness: wrong hostname, wrong time_status, wrong if_admin_status, extra partial diagnostic -> FAIL
    mut_recs = [dict(r) for r in ok_reconciled["records"]]
    mut_recs[0]["hostname"] = "wrong-host"
    mut_recs[0]["time_status"] = "parsed"
    mut_recs[1]["if_admin_status"] = "DOWN"
    mut_recs[2]["diagnostics"] = ["MISSING_GROUP_FIELD", "missing_interface_or_state", "DEVICE_HOSTNAME_MISMATCH"]
    mut_recs[3]["correlation_scope"] = "replay"
    errs_strict = runner.verify_reconciliation(
        "fixture",
        200,
        _healthy_pipeline_health(rejected=1),
        {"counts": dict(ok_reconciled["counts"]), "records": mut_recs},
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=0),
    )
    assert any("expected hostname" in e for e in errs_strict)
    assert any("expected time_status" in e for e in errs_strict)
    assert any("expected if_admin_status" in e for e in errs_strict)
    assert any("unexpected extra diagnostics" in e for e in errs_strict)
    assert any("expected correlation_scope='live' for failed case" in e for e in errs_strict)

    # 6b. Duplicate diagnostics in partial case MUST FAIL (M5)
    dup_diag_recs = [dict(r) for r in ok_reconciled["records"]]
    dup_diag_recs[2]["diagnostics"] = ["MISSING_GROUP_FIELD", "MISSING_GROUP_FIELD", "missing_interface_or_state"]
    errs_dup_diag = runner.verify_reconciliation(
        "fixture",
        200,
        _healthy_pipeline_health(rejected=1),
        {"counts": dict(ok_reconciled["counts"]), "records": dup_diag_recs},
        sent_cases=sent_cases,
        health_before=_healthy_pipeline_health(rejected=0),
    )
    assert any("duplicate diagnostics" in e for e in errs_dup_diag)

    # 6c. Non-finite or negative drain_status timing fields (NaN, -5.0, inf) MUST FAIL (M4)
    for bad_drain in (
        {"drained": True, "timed_out": False, "elapsed_seconds": float("nan"), "timeout_seconds": 10.0},
        {"drained": True, "timed_out": False, "elapsed_seconds": -5.0, "timeout_seconds": 10.0},
        {"drained": True, "timed_out": False, "elapsed_seconds": 0.5, "timeout_seconds": float("inf")},
    ):
        errs_bad_drain = runner.verify_reconciliation(
            "fixture",
            200,
            _healthy_pipeline_health(rejected=1),
            ok_reconciled,
            sent_cases=sent_cases,
            health_before=_healthy_pipeline_health(rejected=0),
            drain_status=bad_drain,
        )
        assert any("invalid elapsed_seconds" in e or "invalid timeout_seconds" in e for e in errs_bad_drain)

    # 7. Input helpers: date-only ISO rejected, invalid IP rejected, binary file line count safe, NaN timeout rejected
    assert runner._is_valid_iso_timestamp("2026-12-23") is False
    assert runner._is_valid_iso_timestamp("2026-12-23T07:00:01+00:00") is True
    with pytest.raises(ValueError, match="invalid IP address"):
        runner._parse_ip_list("not-an-ip")
    bin_file = tmp_path / "binary.dat"
    bin_file.write_bytes(b"\xff\xfe\n\x00\x01\n")
    assert runner._count_nonempty_lines(bin_file) == 2
    with pytest.raises(ValueError, match="finite non-negative"):
        runner._wait_for_drain(
            "postgresql://fake", None, datetime.now(timezone.utc), target_ips=[], timeout_s=float("nan")
        )
