"""Local human authentication; PostgreSQL tests need N42_TEST_DB_DSN."""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg2
from psycopg2 import sql
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.security import local_auth

MIGRATION = Path(__file__).resolve().parents[1] / "docker" / "migrations" / "20261215_n42_user_auth.sql"


@pytest.fixture
def auth_db(monkeypatch):
    dsn = os.getenv("N42_TEST_DB_DSN")
    if not dsn:
        pytest.skip("N42_TEST_DB_DSN is required")
    name = f"n42_auth_test_{uuid4().hex[:12]}"
    admin = psycopg2.connect(dsn)
    admin.autocommit = True
    try:
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        params = psycopg2.extensions.parse_dsn(dsn)
        params["dbname"] = name
        db = psycopg2.connect(**params)
        with db.cursor() as cursor:
            cursor.execute(MIGRATION.read_text(encoding="utf-8"))
        db.commit()
        db.close()
        monkeypatch.setenv("N42_DATABASE_DSN", psycopg2.extensions.make_dsn(**params))
        yield
    finally:
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
        admin.close()


def test_login_session_roles_and_logout(auth_db):
    user_id = local_auth.create_user("noc-operator", "NOC Operator", "long-test-password-123", ("operator",))
    assert local_auth.login("noc-operator", "wrong-password") is None
    result = local_auth.login("NOC-OPERATOR", "long-test-password-123")
    assert result is not None
    token, csrf, user = result
    assert user["id"] == user_id
    actor = local_auth.resolve(token)
    assert local_auth.has_permission(actor, "alert.ack")
    assert not local_auth.has_permission(actor, "device.manage")
    assert local_auth.csrf_valid(actor, csrf)
    assert not local_auth.csrf_valid(actor, "wrong")
    local_auth.logout(token, actor)
    assert local_auth.resolve(token) is None


def test_role_change_invalidates_session(auth_db):
    user_id = local_auth.create_user("noc-viewer", "NOC Viewer", "long-test-password-123", ("viewer",))
    token, _, _ = local_auth.login("noc-viewer", "long-test-password-123")
    assert local_auth.resolve(token) is not None
    with psycopg2.connect(os.environ["N42_DATABASE_DSN"]) as connection, connection.cursor() as cursor:
        cursor.execute("UPDATE n42_users SET authz_version=authz_version+1 WHERE id=%s", (user_id,))
    assert local_auth.resolve(token) is None


def test_provision_activation_and_disable(auth_db):
    admin_id = local_auth.create_user("noc-admin", "Admin", "long-test-password-123", ("admin",))
    user_id, temporary = local_auth.provision_user("noc-new", "New User", ("viewer",), admin_id)
    assert local_auth.login("noc-new", temporary) is None
    assert not local_auth.activate_user("noc-new", "wrong", "new-long-password-123")
    assert local_auth.activate_user("noc-new", temporary, "new-long-password-123")
    token, _, _ = local_auth.login("noc-new", "new-long-password-123")
    assert local_auth.resolve(token) is not None
    local_auth.set_user_roles(user_id, ("operator",), admin_id)
    assert local_auth.resolve(token) is None


def test_list_users_includes_current_roles(auth_db):
    user_id = local_auth.create_user("listed-user", "Listed User", "long-test-password-123", ("viewer",))
    users = local_auth.list_users()
    listed = next(user for user in users if user["id"] == user_id)
    assert listed["username"] == "listed-user"
    assert listed["roles"] == ["viewer"]
    assert listed["status"] == "active"


def test_login_lockout_and_password_change_revokes_all_sessions(auth_db):
    user_id = local_auth.create_user("noc-shift", "NOC Shift", "long-test-password-123", ("operator",))
    for _ in range(5):
        assert local_auth.login("noc-shift", "wrong-password") is None
    assert local_auth.login("noc-shift", "long-test-password-123") is None
    with psycopg2.connect(os.environ["N42_DATABASE_DSN"]) as connection, connection.cursor() as cursor:
        cursor.execute("UPDATE n42_users SET locked_until=now()-interval '1 second' WHERE id=%s", (user_id,))
    token_a, _, _ = local_auth.login("noc-shift", "long-test-password-123")
    token_b, _, _ = local_auth.login("noc-shift", "long-test-password-123")
    actor = local_auth.resolve(token_a)
    assert local_auth.change_password(actor, "wrong-password", "another-long-password-123") is False
    assert local_auth.change_password(actor, "long-test-password-123", "another-long-password-123") is True
    assert local_auth.resolve(token_a) is None
    assert local_auth.resolve(token_b) is None
    assert local_auth.login("noc-shift", "long-test-password-123") is None
    assert local_auth.login("noc-shift", "another-long-password-123") is not None


def test_last_admin_cannot_be_removed(auth_db):
    admin_id = local_auth.create_user("sole-admin", "Sole Admin", "long-test-password-123", ("admin",))
    other_id = local_auth.create_user("second-admin", "Second Admin", "long-test-password-123", ("admin",))
    local_auth.set_user_roles(other_id, ("viewer",), admin_id)
    with pytest.raises(ValueError, match="last admin"):
        local_auth.set_user_roles(admin_id, ("viewer",), other_id)
    with pytest.raises(ValueError, match="last admin"):
        local_auth.disable_user(admin_id, other_id)


def test_app_role_cannot_rewrite_security_audit(auth_db):
    with psycopg2.connect(os.environ["N42_DATABASE_DSN"]) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname='n42_pipeline_app'")
        if cursor.fetchone() is None:
            pytest.skip("application role not present")
        cursor.execute("""SELECT has_table_privilege('n42_pipeline_app','n42_security_audit','INSERT'),
                      has_table_privilege('n42_pipeline_app','n42_security_audit','UPDATE'),
                      has_table_privilege('n42_pipeline_app','n42_security_audit','DELETE')""")
        assert cursor.fetchone() == (True, False, False)


def test_route_policy_rejects_missing_session_and_wrong_role(monkeypatch):
    monkeypatch.setenv("N42_USER_AUTH_MODE", "local")
    monkeypatch.setenv("N42_USER_AUTH_ORIGIN", "https://n42.internal")
    client = TestClient(create_app(), base_url="https://n42.internal")
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/v1/alerts", headers={"X-Device-Token": "device-secret"}).status_code == 401
    viewer = {
        "id": "1",
        "username": "viewer",
        "roles": ["viewer"],
        "permissions": local_auth.ROLES["viewer"],
        "csrf_hash": local_auth._digest("csrf"),
    }
    monkeypatch.setattr(local_auth, "resolve", lambda token: viewer)
    client.cookies.set(local_auth.COOKIE_NAME, "test", domain="n42.internal")
    assert client.get("/api/auth/me").status_code == 200
    assert client.get("/api/v1/users").status_code == 403
    assert client.get("/api/v1/devices").status_code == 403
    assert client.post("/api/v1/alerts/00000000-0000-0000-0000-000000000001/ack").status_code == 403
    stale_admin = {
        **viewer,
        "roles": ["admin"],
        "permissions": local_auth.ROLES["admin"],
        "authenticated_at": datetime.now(timezone.utc) - timedelta(minutes=6),
    }
    monkeypatch.setattr(local_auth, "resolve", lambda token: stale_admin)
    assert client.post("/api/v1/users", json={}, headers={"Origin": "https://n42.internal"}).status_code == 403


def test_login_cookie_and_csrf(auth_db, monkeypatch):
    local_auth.create_user("noc-login", "NOC Login", "long-test-password-123", ("operator",))
    monkeypatch.setenv("N42_USER_AUTH_MODE", "local")
    monkeypatch.setenv("N42_USER_AUTH_ORIGIN", "https://n42.internal")
    client = TestClient(create_app(), base_url="https://n42.internal")
    response = client.post(
        "/api/auth/login",
        json={"username": "noc-login", "password": "long-test-password-123"},
        headers={"Origin": "https://n42.internal"},
    )
    assert response.status_code == 200
    assert "httponly" in response.headers["set-cookie"].lower()
    assert client.get("/api/auth/me").status_code == 200
    assert client.post("/api/auth/logout", headers={"Origin": "https://n42.internal"}).status_code == 403
    response = client.post(
        "/api/auth/logout", headers={"Origin": "https://n42.internal", "X-CSRF-Token": client.cookies["n42_csrf"]}
    )
    assert response.status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_http_session_allowed_only_for_explicit_loopback_lab(auth_db, monkeypatch):
    local_auth.create_user("lab-operator", "Lab Operator", "long-test-password-123", ("operator",))
    monkeypatch.setenv("N42_USER_AUTH_MODE", "local")
    monkeypatch.setenv("N42_USER_AUTH_ALLOW_HTTP_LOOPBACK", "true")
    monkeypatch.setenv("N42_USER_AUTH_ORIGIN", "http://127.0.0.1:18081")
    client = TestClient(create_app(), base_url="http://127.0.0.1:18081")
    response = client.post(
        "/api/auth/login",
        json={"username": "lab-operator", "password": "long-test-password-123"},
        headers={"Origin": "http://127.0.0.1:18081"},
    )
    assert response.status_code == 200
    assert "n42_lab_session=" in response.headers["set-cookie"]
    assert client.get("/api/auth/me").status_code == 200
    monkeypatch.setenv("N42_USER_AUTH_ORIGIN", "http://0.0.0.0:18081")
    with pytest.raises(ValueError):
        create_app()
