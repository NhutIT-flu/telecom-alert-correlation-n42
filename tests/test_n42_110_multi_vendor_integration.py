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
            "expected_scope": "live",
            "payload_sha256": "sha-c1",
        },
        {
            "case_id": "J-OK-1",
            "source_type": "fixture",
            "source_ip": JUNIPER_IP,
            "expected_status": "success",
            "expected_device_id": juniper_id,
            "expected_scope": "live",
            "payload_sha256": "sha-j1",
        },
        {
            "case_id": "J-PARTIAL-1",
            "source_type": "fixture",
            "source_ip": JUNIPER_IP,
            "expected_status": "partial",
            "expected_device_id": juniper_id,
            "expected_scope": "live",
            "payload_sha256": "sha-jp1",
        },
        {
            "case_id": "C-FAIL-1",
            "source_type": "fixture",
            "source_ip": CISCO_IP,
            "expected_status": "failed",
            "expected_device_id": cisco_id,
            "expected_scope": "live",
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
            "normalization_status": "success",
            "event_locator": {"id": "r-c1", "received_at": "2026-12-23T10:00:00+00:00"},
            "creator_raw_id_matches": True,
            "device_id": cisco_id,
            "correlation_scope": "live",
            "raw_api_drilldown_ok": True,
        },
        {
            "source_type": "fixture",
            "raw_id": "r-j1",
            "raw_sha256": "sha-j1",
            "raw_source_ip": JUNIPER_IP,
            "parse_status": "success",
            "normalization_status": "success",
            "event_locator": {"id": "r-j1", "received_at": "2026-12-23T10:00:01+00:00"},
            "creator_raw_id_matches": True,
            "device_id": juniper_id,
            "correlation_scope": "live",
            "raw_api_drilldown_ok": True,
        },
        {
            "source_type": "fixture",
            "raw_id": "r-jp1",
            "raw_sha256": "sha-jp1",
            "raw_source_ip": JUNIPER_IP,
            "parse_status": "success",
            "normalization_status": "partial",
            "event_locator": {"id": "r-jp1", "received_at": "2026-12-23T10:00:02+00:00"},
            "creator_raw_id_matches": True,
            "device_id": juniper_id,
            "correlation_scope": "live",
            "raw_api_drilldown_ok": True,
        },
        {
            "source_type": "fixture",
            "raw_id": "r-cf1",
            "raw_sha256": "sha-cf1",
            "raw_source_ip": CISCO_IP,
            "parse_status": "failed",
            "normalization_status": None,
            "event_locator": None,
            "creator_raw_id_matches": None,
            "device_id": None,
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
    errs = verify_reconciliation("pnetlab", 200, {"state": "running"}, empty, devices=pnetlab_devices)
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
        {"udp_auth": {"rejected_unregistered_ip": 0}},
        broken_fixture,
        sent_cases=sent_cases,
        health_before={"udp_auth": {"rejected_unregistered_ip": 0}},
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
            {"udp_auth": {"rejected_unregistered_ip": 1}},
            ok_reconciled,
            sent_cases=sent_cases,
            health_before={"udp_auth": {"rejected_unregistered_ip": 0}},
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
        {"udp_auth": {"rejected_unregistered_ip": 1}},
        tampered,
        sent_cases=sent_cases,
        health_before={"udp_auth": {"rejected_unregistered_ip": 0}},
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
        {"udp_auth": {"rejected_unregistered_ip": 2}},
        reconciled,
        sent_cases=sent_cases,
        health_before={"udp_auth": {"rejected_unregistered_ip": 2}},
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
        {"udp_auth": {"rejected_unregistered_ip": 3}},
        leaked,
        sent_cases=sent_cases,
        health_before={"udp_auth": {"rejected_unregistered_ip": 2}},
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
        {"udp_auth": {"rejected_unregistered_ip": 1}},
        bad,
        sent_cases=sent_cases,
        health_before={"udp_auth": {"rejected_unregistered_ip": 0}},
    )
    assert any("C-OK-1" in e and "expected device_id" in e for e in errs)
    assert any("J-OK-1" in e and "expected correlation_scope" in e for e in errs)


def test_runner_pnetlab_fails_on_missing_source_or_wrong_device_mapping():
    """Lead review #2: pnetlab mode must FAIL when a required source is missing or device_id is mis-mapped."""
    from tools.n42_110_multi_vendor_runner import build_pnetlab_summary, verify_reconciliation

    devices = {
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
    cisco_only = {
        "counts": {
            "raw_total": 1,
            "pending": 0,
            "success": 1,
            "partial": 0,
            "failed": 0,
            "events_total": 1,
            "raw_api_verified": 1,
        },
        "records": [
            {
                "source_type": "real_pnetlab",
                "raw_id": "r-xrv-1",
                "raw_source_ip": "127.0.0.1",
                "parse_status": "success",
                "normalization_status": "success",
                "event_locator": {"id": "r-xrv-1", "received_at": "2026-12-23T11:06:57+00:00"},
                "creator_raw_id_matches": True,
                "device_id": "dev-cisco",
                "hostname": "n42-11-xrv",
                "vendor": "cisco",
                "event_type": "interface_state_change",
                "correlation_scope": "live",
                "interface_name": "GigabitEthernet0/0/0/0",
                "interface_state": "DOWN",
                "interface_layer": "physical",
                "raw_api_drilldown_ok": True,
            }
        ],
    }
    # 1. Cisco only -> missing Juniper -> MUST FAIL
    errs_missing = verify_reconciliation("pnetlab", 200, {"state": "running"}, cisco_only, devices=devices)
    assert any("missing required source 'juniper_primary'" in e for e in errs_missing)

    # 2. Both sources present, but Cisco IP mapped to Juniper device_id -> MUST FAIL
    mismapped = {
        "counts": {
            "raw_total": 2,
            "pending": 0,
            "success": 1,
            "partial": 0,
            "failed": 1,
            "events_total": 1,
            "raw_api_verified": 1,
        },
        "records": [
            {**cisco_only["records"][0], "device_id": "dev-juniper"},
            {
                "source_type": "real_pnetlab",
                "raw_id": "r-jvrr-1",
                "raw_source_ip": "127.0.0.2",
                "parse_status": "failed",
                "normalization_status": None,
                "event_locator": None,
                "creator_raw_id_matches": None,
                "device_id": None,
                "event_type": None,
                "correlation_scope": "live",
                "raw_api_drilldown_ok": None,
            },
        ],
    }
    errs_map = verify_reconciliation("pnetlab", 200, {"state": "running"}, mismapped, devices=devices)
    assert any("device mapping mismatch" in e and "dev-juniper" in e for e in errs_map)

    # 3. Both sources present and correctly mapped -> PASS + summary splits Cisco real / Juniper real / Juniper fixture
    valid_both = {
        "counts": dict(mismapped["counts"]),
        "records": [cisco_only["records"][0], mismapped["records"][1]],
    }
    assert verify_reconciliation("pnetlab", 200, {"state": "running"}, valid_both, devices=devices) == []
    summary = build_pnetlab_summary(devices, valid_both["records"])
    assert summary["cisco_real_link_up_down"]["count"] == 1
    assert summary["cisco_real_link_up_down"]["source_type"] == "real_pnetlab"
    assert summary["juniper_real_raw"]["raw_total"] == 1
    assert summary["juniper_real_raw"]["interface_state_change_events"] == 0
    assert summary["juniper_fixture_link_up_down"]["source_type"] == "fixture"
