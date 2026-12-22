import asyncio
from datetime import datetime, timezone
import time
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

from app.main import create_app
from app.pipeline.contracts import IngressEnvelope
from app.models.raw_event import RawEvent
from app.security import local_auth
from app.store.normalization import NormalizationStore
from tests.test_ingest_correlation_integration import lab_dsn
from tests.test_postgres_correlation_integration import isolated_db as _isolated_db


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def app_for(db, monkeypatch, udp=False):
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true" if udp else "false")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    monkeypatch.delenv("N42_SOURCE_INVENTORY", raising=False)
    return create_app(normalization_store_factory=lambda: NormalizationStore(lab_dsn(db)))


def register(client, hostname="router-a", **changes):
    response = client.post("/api/v1/devices", json={"hostname": hostname, "allowed_ips": ["127.0.0.1"], **changes})
    assert response.status_code == 201
    return response.json()


def message(hostname="router-a", state="down"):
    stamp = datetime.now(timezone.utc).isoformat()
    return f"<134>{stamp} {hostname} %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to {state}"


def test_admin_manages_udp_sources_and_updates_allowlist(isolated_db, monkeypatch):
    monkeypatch.setenv("N42_USER_AUTH_MODE", "local")
    monkeypatch.setenv("N42_USER_AUTH_ORIGIN", "https://n42.internal")
    monkeypatch.setenv("N42_UDP_ALLOWLIST_ENABLED", "true")
    actor = {
        "id": str(uuid4()),
        "permissions": local_auth.ROLES["admin"],
        "csrf_hash": local_auth._digest("csrf-token"),
    }
    monkeypatch.setattr(local_auth, "resolve", lambda token: actor if token == "session" else None)
    app = app_for(isolated_db, monkeypatch, udp=True)
    endpoint = "/api/v1/udp-sources"
    headers = {"Origin": "https://n42.internal", "X-CSRF-Token": "csrf-token"}
    first_ip, new_ip = "192.0.2.20", "192.0.2.21"
    with TestClient(app, base_url="https://n42.internal") as client:
        assert client.get(endpoint).status_code == 401
        client.cookies.set(local_auth.COOKIE_NAME, "session")
        payload = {"hostname": "udp-router", "allowed_ips": [first_ip]}
        assert client.post(endpoint, json={**payload, "channels": ["api"]}, headers=headers).status_code == 422
        response = client.post(endpoint, json=payload, headers=headers)
        assert response.status_code == 201, response.text
        source = response.json()
        assert set(source) == {"device_id", "hostname", "allowed_ips", "status"}
        assert client.get(endpoint).json() == [source]
        path = f"{endpoint}/{source['device_id']}"
        cache = app.state.device_registry_cache
        assert cache.authorize_udp(first_ip)
        assert not cache.authorize_udp(new_ip)
        assert client.post(endpoint, json={**payload, "hostname": "other"}, headers=headers).status_code == 409
        assert client.patch(path, json={"hostname": "changed"}, headers=headers).status_code == 422
        assert client.patch(path, json={"allowed_ips": [new_ip]}, headers=headers).status_code == 200
        assert not cache.authorize_udp(first_ip)
        assert cache.authorize_udp(new_ip)
        assert client.patch(path, json={"status": "disabled"}, headers=headers).status_code == 200
        assert not cache.authorize_udp(new_ip)
        assert client.patch(path, json={"status": "active"}, headers=headers).status_code == 200
        assert cache.authorize_udp(new_ip)
        assert not cache.snapshot.by_token_hash
        rotate = f"/api/v1/devices/{source['device_id']}/rotate-token"
        assert client.post(rotate, headers=headers).status_code == 403


def test_expired_registry_blocks_rest_and_udp_until_reload(isolated_db, monkeypatch):
    app = app_for(isolated_db, monkeypatch, udp=True)
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        device = register(client, channels=["api", "udp"])
        cache = app.state.device_registry_cache
        headers = {"X-Device-Token": device["device_token"]}
        body = {"raw_message": message()}
        cache._last_success_monotonic = time.monotonic() - cache.max_stale_seconds - 1
        assert client.post("/api/v1/events/ingest", json=body, headers=headers).status_code == 401
        protocol = app.state.syslog_receiver.protocol
        before = protocol.metrics.udp_received_total
        protocol.datagram_received(body["raw_message"].encode(), ("127.0.0.1", 5514))
        assert protocol.metrics.udp_received_total == before + 1
        assert cache.rejected.snapshot()[0]["reason"] == "registry_snapshot_expired"
        health = client.get("/api/pipeline/health")
        assert health.status_code == 503
        assert health.json()["device_registry"]["status"] == "expired"
        asyncio.run(cache.reload_from_db())
        assert client.post("/api/v1/events/ingest", json=body, headers=headers).status_code == 201


def test_ack_id_is_committed_event_locator(isolated_db, monkeypatch):
    from pathlib import Path
    from app.store.event_read import EventReadStore
    from app.schemas.event_contract import EventListQuery

    migration = Path(__file__).resolve().parents[1] / "docker/migrations/20261213_n42_67_events_query_index.sql"
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute(migration.read_text(encoding="utf-8"))
    with TestClient(app_for(isolated_db, monkeypatch), client=("127.0.0.1", 1)) as client:
        device = register(client)
        response = client.post(
            "/api/v1/events/ingest",
            json={"raw_message": message()},
            headers={"X-Device-Token": device["device_token"]},
        )
        assert response.status_code == 201
        ack = response.json()
        wait_for_events(isolated_db, 1)
        reader = EventReadStore(lab_dsn(isolated_db))
        now = datetime.now(timezone.utc)
        result = reader.list_events(
            EventListQuery(**{"from": "2026-01-01T00:00:00Z", "to": now.isoformat(), "vendor": "CISCO"})
        )
        assert len(result.items) == 1
        event = result.items[0]
        assert str(event.id) == ack["event_id"]
        assert (event.interface, event.state, event.vendor_severity) == ("GigabitEthernet0/1", "DOWN", 3)
        detail = reader.get_event_by_locator(event.id, event.event_timestamp, event.received_at)
        assert detail == event


def wait_for_events(db, count):
    for _ in range(200):
        with db, db.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM events")
            if cursor.fetchone()[0] == count:
                return
        time.sleep(0.01)
    pytest.fail("durable event count not reached")


def test_device_vendor_filter_normalizes_case_and_whitespace(isolated_db, monkeypatch):
    with TestClient(app_for(isolated_db, monkeypatch), client=("127.0.0.1", 1)) as client:
        device = register(client, vendor="cisco")
        register(client, "router-b", allowed_ips=["127.0.0.2"], vendor="juniper")
        for vendor in ("cisco", "CISCO", " CiScO "):
            response = client.get("/api/v1/devices", params={"vendor": vendor})
            assert response.status_code == 200
            assert response.json()["total"] == 1
            assert response.json()["items"][0]["device_id"] == device["device_id"]
        assert client.get("/api/v1/devices", params={"vendor": "huawei"}).json()["total"] == 0
        assert client.get("/api/v1/devices", params={"vendor": " "}).json()["total"] == 2


def test_rest_auth_crud_rotation_and_no_secret_in_read_responses(isolated_db, monkeypatch):
    app = app_for(isolated_db, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        body = {"raw_message": message()}
        assert client.post("/api/v1/events/ingest", json=body).status_code == 401
        assert client.post("/api/v1/events/ingest", json=body, headers={"X-Device-Token": "wrong"}).status_code == 401
        device = register(client)
        headers = {"X-Device-Token": device["device_token"]}
        path = "/api/v1/devices/" + device["device_id"]
        assert client.post("/api/v1/events/ingest", json=body, headers=headers).status_code == 201
        read = client.get(path)
        assert read.status_code == 200
        assert "device_token" not in read.json() and "token_sha256" not in read.text
        assert client.get("/api/v1/devices", params={"q": "router-"}).json()["total"] == 1
        assert client.patch(path, json={}).status_code == 400
        assert client.patch(path, json={"channels": ["file"]}).status_code == 200
        assert client.post("/api/v1/events/ingest", json=body, headers=headers).status_code == 403
        assert client.patch(path, json={"channels": ["api"]}).status_code == 200
        rotated = client.post(path + "/rotate-token")
        assert rotated.status_code == 200
        assert client.post("/api/v1/events/ingest", json=body, headers=headers).status_code == 401
        bearer = {"Authorization": "Bearer " + rotated.json()["device_token"]}
        assert client.post("/api/v1/events/ingest", json=body, headers=bearer).status_code == 201
        assert (
            client.post(
                "/api/v1/events/ingest", json=body, headers={**bearer, "X-Device-Token": "different"}
            ).status_code
            == 400
        )
        assert client.patch(path, json={"status": "disabled"}).status_code == 200
        assert client.post("/api/v1/events/ingest", json=body, headers=bearer).status_code == 403
        health = client.get("/api/pipeline/health").json()
        assert health["device_registry"]["disabled_devices"] == 1
        assert "token_sha256" not in str(health) and device["device_token"] not in str(health)


def test_udp_gate_and_hostname_mismatch_do_not_poison_coverage(isolated_db, monkeypatch):
    app = app_for(isolated_db, monkeypatch, udp=True)
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        device = register(client)
        protocol = app.state.syslog_receiver.protocol
        for i in range(100):
            protocol.datagram_received(b"unauthorized data", (f"10.10.0.{i}", 5514))
        assert protocol.metrics.udp_rejected_unregistered_ip == 100
        assert protocol.metrics.udp_queue_full_drops == 0
        assert len(app.state.device_registry_cache.rejected.snapshot()) == 50
        headers = {"X-Device-Token": device["device_token"]}
        assert (
            client.post(
                "/api/v1/events/ingest", json={"raw_message": message("wrong-host")}, headers=headers
            ).status_code
            == 201
        )
        wait_for_events(isolated_db, 1)
        with isolated_db, isolated_db.cursor() as cursor:
            cursor.execute("SELECT device_id,normalization_status,source_metadata FROM events")
            identity, status, metadata = cursor.fetchone()
            assert identity is None and status == "partial"
            assert "DEVICE_HOSTNAME_MISMATCH" in metadata["diagnostics"]
            cursor.execute("SELECT count(*) FROM raw_syslogs WHERE parse_status='failed'")
            assert cursor.fetchone()[0] == 0
        assert app.state.normalization_runtime.coverage.gap is False
        assert app.state.device_registry_cache.clock_proof(datetime.now(timezone.utc))[0] is True


def test_file_hostnames_and_bad_device_clock_are_isolated(isolated_db, monkeypatch):
    app = app_for(isolated_db, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        first = register(client, channels=["file"])
        second = register(client, "router-b", channels=["file"], clock_verified=False)
        content = "\n".join([message(), message("router-b"), message("unknown-router")]).encode()
        response = client.post("/api/v1/events/import-file", files={"file": ("multi.log", content)})
        assert response.json()["success"] == 3
        wait_for_events(isolated_db, 3)
        with isolated_db, isolated_db.cursor() as cursor:
            cursor.execute("SELECT hostname,device_id,time_status,source_metadata FROM events ORDER BY hostname")
            a, b, unknown = cursor.fetchall()
            assert str(a[1]) == first["device_id"] and a[2] == "parsed"
            assert str(b[1]) == second["device_id"] and b[2] == "unknown"
            assert "UNVERIFIED_DEVICE_CLOCK" in b[3]["diagnostics"]
            assert unknown[1] is None
        assert app.state.device_registry_cache.clock_proof(datetime.now(timezone.utc))[0] is True
        assert app.state.normalization_runtime.coverage.gap is False


def test_authenticated_receipt_provenance_survives_pending_recovery(isolated_db, monkeypatch):
    app = app_for(isolated_db, monkeypatch)
    # Commit a pending receipt directly, then start a fresh worker from the immutable provenance.
    from app.store.device_registry import DeviceRegistryStore
    from app.schemas.device_registry import DeviceCreateRequest

    registry = DeviceRegistryStore(connection=isolated_db)
    row, _ = registry.create(DeviceCreateRequest(hostname="router-a", channels=["api"]), "prototype-admin")
    raw = RawEvent(message().encode(), "127.0.0.1", datetime.now(timezone.utc), "api")
    store = NormalizationStore(connection=isolated_db)
    receipt = store.append_raw(IngressEnvelope(raw, UUID(str(row["id"])), "device_token"), raw_id=uuid4(), scope="live")
    loaded = store.load_pending("live", 1)[0]
    assert loaded.authenticated_device_id == receipt.authenticated_device_id
    with TestClient(app, client=("127.0.0.1", 1)):
        wait_for_events(isolated_db, 1)
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT device_id FROM events")
        assert str(cursor.fetchone()[0]) == str(row["id"])
