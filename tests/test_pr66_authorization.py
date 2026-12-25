"""PR66 review regressions using real PostgreSQL accounts, cookies and writes."""

from datetime import timedelta
from pathlib import Path
import re

from fastapi.testclient import TestClient
import pytest

from app.main import create_app
from app.schemas.device_registry import DeviceCreateRequest
from app.security import local_auth
from app.store.device_registry import DeviceRegistryStore
from tests.test_device_auth_channels import app_for
from tests.test_ingest_correlation_integration import lab_dsn
from tests.test_postgres_correlation_integration import T0, isolated_db as _isolated_db
from tests.test_result_committer import active_alert as _active_alert


@pytest.fixture
def isolated_db(monkeypatch):
    for db in _isolated_db.__wrapped__():
        migration = Path(__file__).resolve().parents[1] / "docker/migrations/20261215_n42_user_auth.sql"
        with db, db.cursor() as cursor:
            cursor.execute(migration.read_text(encoding="utf-8"))
        monkeypatch.setenv("N42_DATABASE_DSN", lab_dsn(db))
        monkeypatch.setenv("N42_USER_AUTH_MODE", "local")
        monkeypatch.setenv("N42_USER_AUTH_ORIGIN", "https://n42.internal")
        monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
        monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
        monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
        yield db


@pytest.fixture
def active_alert(isolated_db):
    return _active_alert.__wrapped__(isolated_db)


def login(client, role):
    user_id = local_auth.create_user("review-" + role, role, "review-password-long-123", (role,))
    response = client.post(
        "/api/auth/login",
        json={"username": "review-" + role, "password": "review-password-long-123"},
        headers={"Origin": "https://n42.internal"},
    )
    assert response.status_code == 200, response.text
    return user_id, {"Origin": "https://n42.internal", "X-CSRF-Token": client.cookies["n42_csrf"]}


def rows(db, table):
    # Tables are constants supplied by these tests, never request data.
    with db, db.cursor() as cursor:
        cursor.execute(f"SELECT row_to_json(t)::text FROM {table} t ORDER BY row_to_json(t)::text")
        return cursor.fetchall()


def test_admin_ack_and_close_endpoints_commit_actor_history(isolated_db, active_alert):
    engine, _, alert_id, version = active_alert
    with TestClient(create_app(), base_url="https://n42.internal") as client:
        user_id, headers = login(client, "admin")
        path = f"/api/v1/alerts/{alert_id}"
        ack = client.post(path + "/ack", json={"expected_version": version}, headers=headers)
        assert ack.status_code == 200, ack.text
        assert ack.json()["workflow_status"] == "acknowledged"
        assert ack.json()["state_version"] == version + 1
        assert engine.run_once(T0 + timedelta(seconds=90)) == 0
        current = client.get(path).json()
        assert current["signal_status"] == "recovered"
        close = client.post(path + "/close", json={"expected_version": current["state_version"]}, headers=headers)
        assert close.status_code == 200, close.text
        assert close.json()["workflow_status"] == "closed"
        assert close.json()["state_version"] == current["state_version"] + 1
        with isolated_db, isolated_db.cursor() as cursor:
            cursor.execute(
                """SELECT reason_code,actor FROM alert_state_history WHERE alert_id=%s
                   AND reason_code IN ('OPERATOR_ACKNOWLEDGED','OPERATOR_CLOSED') ORDER BY state_version""",
                (str(alert_id),),
            )
            assert cursor.fetchall() == [("OPERATOR_ACKNOWLEDGED", user_id), ("OPERATOR_CLOSED", user_id)]


@pytest.mark.parametrize("action", ["ack", "close"])
def test_viewer_alert_action_denial_preserves_alert_and_evidence(isolated_db, active_alert, action):
    engine, _, alert_id, _ = active_alert
    if action == "close":
        assert engine.run_once(T0 + timedelta(seconds=90)) == 0
    tables = ("alerts", "alert_state_history", "alert_events")
    with TestClient(create_app(), base_url="https://n42.internal") as client:
        _, headers = login(client, "viewer")
        before = {table: rows(isolated_db, table) for table in tables}
        alert = client.get(f"/api/v1/alerts/{alert_id}").json()
        response = client.post(
            f"/api/v1/alerts/{alert_id}/{action}", json={"expected_version": alert["state_version"]}, headers=headers
        )
        assert response.status_code == 403
        assert response.json() == {"detail": {"code": "FORBIDDEN"}}
        assert before == {table: rows(isolated_db, table) for table in tables}


@pytest.mark.parametrize("role", ["admin", "viewer"])
@pytest.mark.parametrize("changes", [{"allowed_ips": ["192.0.2.21"]}, {"status": "disabled"}])
def test_rejected_multi_channel_edit_preserves_db_token_and_cache(isolated_db, monkeypatch, role, changes):
    store = DeviceRegistryStore(lab_dsn(isolated_db))
    device, token = store.create(
        DeviceCreateRequest(hostname="mixed-source", allowed_ips=["192.0.2.20"], channels=["udp", "api"]),
        "review-setup",
    )
    monkeypatch.setenv("N42_UDP_ALLOWLIST_ENABLED", "true")
    with TestClient(app_for(isolated_db, monkeypatch), base_url="https://n42.internal") as client:
        _, headers = login(client, role)
        cache = client.app.state.device_registry_cache
        before = rows(isolated_db, "devices")
        old_snapshot = cache.snapshot
        response = client.patch(f"/api/v1/udp-sources/{device['id']}", json=changes, headers=headers)
        expected_status, code = (409, "UDP_SOURCE_ONLY") if role == "admin" else (403, "FORBIDDEN")
        assert response.status_code == expected_status, response.text
        assert response.json() == {"detail": {"code": code}}
        assert rows(isolated_db, "devices") == before
        assert cache.snapshot.by_id == old_snapshot.by_id
        assert cache.snapshot.by_token_hash == old_snapshot.by_token_hash
        assert cache.snapshot.by_active_udp_ip == old_snapshot.by_active_udp_ip
        assert str(cache.token_device(token).device_id) == str(device["id"])
        assert cache.authorize_udp("192.0.2.20")
        assert not cache.authorize_udp("192.0.2.21")
        rotate = client.post(f"/api/v1/devices/{device['id']}/rotate-token", headers=headers)
        assert rotate.status_code == 403
        assert rows(isolated_db, "devices") == before
        assert cache.snapshot.by_token_hash == old_snapshot.by_token_hash
        assert str(cache.token_device(token).device_id) == str(device["id"])


def test_viewer_cannot_register_udp_source_or_change_existing_source(isolated_db, monkeypatch):
    store = DeviceRegistryStore(lab_dsn(isolated_db))
    device = store.create_udp_source(
        DeviceCreateRequest(hostname="udp-source", allowed_ips=["192.0.2.20"], channels=["udp"]), "review-setup"
    )
    with TestClient(app_for(isolated_db, monkeypatch), base_url="https://n42.internal") as client:
        _, headers = login(client, "viewer")
        cache = client.app.state.device_registry_cache
        before = rows(isolated_db, "devices")
        snapshot = cache.snapshot
        requests = [
            client.post(
                "/api/v1/udp-sources", json={"hostname": "blocked", "allowed_ips": ["192.0.2.21"]}, headers=headers
            ),
            client.patch(f"/api/v1/udp-sources/{device['id']}", json={"status": "disabled"}, headers=headers),
        ]
        assert all(response.status_code == 403 for response in requests)
        assert rows(isolated_db, "devices") == before
        assert cache.snapshot.by_id == snapshot.by_id
        assert cache.snapshot.by_token_hash == snapshot.by_token_hash
        assert cache.snapshot.by_active_udp_ip == snapshot.by_active_udp_ip


@pytest.mark.parametrize("commit", [False, True])
def test_shared_demo_cleanup_runbook_preserves_selected_admin(isolated_db, commit):
    keep_id = local_auth.create_user("keep-admin", "Keep", "review-password-long-123", ("admin",))
    extra_id = local_auth.create_user("old-admin", "Old", "review-password-long-123", ("viewer",))
    # Simulate data created before the application single-admin guard existed.
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("INSERT INTO n42_user_roles(user_id,role) VALUES (%s,'admin')", (extra_id,))
    keep_token, _, _ = local_auth.login("keep-admin", "review-password-long-123")
    old_token, _, _ = local_auth.login("old-admin", "review-password-long-123")
    document = Path(__file__).resolve().parents[1] / "docs/runbooks/PR66_ADMIN_OPERATIONS.md"
    script = next(
        block
        for block in re.findall(r"```sql\n(.*?)\n```", document.read_text(encoding="utf-8"), re.S)
        if "pr66_keep_admin" in block
    )
    script = "\n".join(line for line in script.splitlines() if not line.startswith("\\"))
    script = script.replace(":'keep_admin'", "'" + keep_id + "'")
    if commit:
        script = script.replace("ROLLBACK;", "COMMIT;")
    with isolated_db.cursor() as cursor:
        cursor.execute(script)
    assert local_auth.resolve(keep_token)["roles"] == ["admin"]
    assert local_auth.login("keep-admin", "review-password-long-123") is not None
    assert (local_auth.resolve(old_token) is None) == commit
    assert (local_auth.login("old-admin", "review-password-long-123") is None) == commit
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT user_id FROM n42_user_roles WHERE role='admin' AND revoked_at IS NULL")
        assert {str(row[0]) for row in cursor.fetchall()} == ({keep_id} if commit else {keep_id, extra_id})
