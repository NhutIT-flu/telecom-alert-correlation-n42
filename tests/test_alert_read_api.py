"""Unit and API contract tests for alert/incident read endpoints (N42-46)."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg2

from app.api import alerts
from app.main import create_app
from app.schemas.rule_read import encode_cursor
from app.security import local_auth


def _client(monkeypatch, *, dsn: str | None = "postgresql://test", auth_mode: str = "prototype") -> TestClient:
    monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
    monkeypatch.setenv("N42_USER_AUTH_MODE", auth_mode)
    if auth_mode == "local":
        monkeypatch.setenv("N42_USER_AUTH_ORIGIN", "https://lab.example.test")
    if dsn is None:
        monkeypatch.delenv("N42_DATABASE_DSN", raising=False)
        monkeypatch.delenv("DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("N42_DATABASE_DSN", dsn)
    return TestClient(create_app())


def test_list_alerts_filters_and_cursor_pagination(monkeypatch) -> None:
    captured: list[tuple[str, tuple]] = []
    seen_1 = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
    seen_2 = datetime(2026, 12, 20, 9, 0, 0, tzinfo=timezone.utc)
    id_1, id_2 = uuid4(), uuid4()

    def fake_read(sql: str, params: tuple = ()):
        captured.append((sql, params))
        return [
            {"id": id_1, "last_seen": seen_1, "incident_name": "LinkFlap"},
            {"id": id_2, "last_seen": seen_2, "incident_name": "LinkFlap"},
        ]

    monkeypatch.setattr(alerts, "_read", fake_read)
    api = _client(monkeypatch)

    resp = api.get(
        "/api/v1/alerts",
        params={
            "from": "2026-12-20T00:00:00Z",
            "to": "2026-12-20T12:00:00Z",
            "hostname": "r1-edge",
            "rule_key": "link-flap",
            "signal_status": "active",
            "workflow_status": "new",
            "limit": 1,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == str(id_1)
    assert body["has_more"] is True
    assert body["next_cursor"] is not None

    sql, _ = captured[0]
    assert "correlation_scope='live'" in sql

    # Page 2 using next_cursor with identical filters
    resp2 = api.get(
        "/api/v1/alerts",
        params={
            "from": "2026-12-20T00:00:00Z",
            "to": "2026-12-20T12:00:00Z",
            "hostname": "r1-edge",
            "rule_key": "link-flap",
            "signal_status": "active",
            "workflow_status": "new",
            "limit": 1,
            "cursor": body["next_cursor"],
        },
    )
    assert resp2.status_code == 200
    assert "(last_seen,id)<(%s,%s::uuid)" in captured[1][0]

    # Changing filter while reusing old cursor must be rejected with 422
    mismatch = api.get(
        "/api/v1/alerts",
        params={"hostname": "other-host", "cursor": body["next_cursor"]},
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["detail"]["code"] == "INVALID_CURSOR"


def test_get_alert_and_events_enforce_live_scope_and_omit_raw_payload(monkeypatch) -> None:
    alert_id = uuid4()
    ev_id = uuid4()
    ts = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
    captured_sql: list[str] = []

    def fake_read(sql: str, params: tuple = ()):
        captured_sql.append(sql)
        if "FROM alerts WHERE id=%s" in sql:
            return [{"id": alert_id, "incident_name": "LinkFlap", "severity": 3, "correlation_scope": "live"}]
        if "FROM alert_events ae" in sql:
            return [
                {
                    "event_id": ev_id,
                    "event_received_at": ts,
                    "relation_type": "correlated",
                    "evidence_active": True,
                    "matched_at": ts,
                    "invalidated_at": None,
                    "invalidation_reason": None,
                    "event_time": ts,
                    "effective_ts": ts,
                    "time_status": "parsed",
                    "source_ip": "192.0.2.10",
                    "hostname": "r1-edge",
                    "vendor": "cisco",
                    "facility": 23,
                    "severity": 3,
                    "program": "ifmgr",
                    "mnemonic": "LINK-3-UPDOWN",
                    "category": "interface",
                    "message": "Interface down",
                    "attributes": {"state": "DOWN"},
                    "normalization_status": "success",
                }
            ]
        return []

    monkeypatch.setattr(alerts, "_read", fake_read)
    api = _client(monkeypatch)

    detail = api.get(f"/api/v1/alerts/{alert_id}")
    assert detail.status_code == 200
    assert detail.json()["id"] == str(alert_id)

    ev_resp = api.get(f"/api/v1/alerts/{alert_id}/events")
    assert ev_resp.status_code == 200
    ev_body = ev_resp.json()
    assert len(ev_body["items"]) == 1
    assert "raw_payload" not in ev_body["items"][0]

    join_sql = captured_sql[-1]
    assert "e.correlation_scope=ae.correlation_scope" in join_sql
    assert "ae.correlation_scope='live'" in join_sql
    assert "raw_payload" not in join_sql


def test_alert_without_evidence_returns_empty_items(monkeypatch) -> None:
    alert_id = uuid4()

    def fake_read(sql: str, params: tuple = ()):
        if "FROM alerts WHERE id=%s" in sql:
            return [{"id": alert_id, "incident_name": "EmptyAlert"}]
        return []

    monkeypatch.setattr(alerts, "_read", fake_read)
    api = _client(monkeypatch)

    resp = api.get(f"/api/v1/alerts/{alert_id}/events")
    assert resp.status_code == 200
    assert resp.json() == {"items": [], "has_more": False, "next_cursor": None}


def test_alert_not_found_returns_404_across_read_endpoints(monkeypatch) -> None:
    monkeypatch.setattr(alerts, "_read", lambda *_: [])
    api = _client(monkeypatch)
    missing_id = uuid4()

    for path in (
        f"/api/v1/alerts/{missing_id}",
        f"/api/v1/alerts/{missing_id}/events",
        f"/api/v1/alerts/{missing_id}/history",
    ):
        resp = api.get(path)
        assert resp.status_code == 404
        assert resp.json()["detail"]["code"] == "ALERT_NOT_FOUND"


def test_alert_read_validation_errors_422(monkeypatch) -> None:
    alert_id = uuid4()
    monkeypatch.setattr(
        alerts,
        "_read",
        lambda sql, *_: [{"id": alert_id}] if "FROM alerts WHERE id=%s" in sql else [],
    )
    api = _client(monkeypatch)

    assert api.get("/api/v1/alerts?from=2026-12-20T10:00:00").status_code == 422
    assert api.get("/api/v1/alerts?from=2026-12-20T10:00:00%2B07:00").status_code == 422
    assert api.get("/api/v1/alerts?from=2026-12-20T10:00:00Z&to=2026-12-20T10:00:00Z").status_code == 422
    assert api.get("/api/v1/alerts?workflow_status=INVALID").status_code == 422

    wrong_alert_cursor = encode_cursor(f"alert-events:{uuid4()}", ["2026-12-20T10:00:00+00:00", str(uuid4())])
    assert api.get(f"/api/v1/alerts/{alert_id}/events", params={"cursor": wrong_alert_cursor}).status_code == 422

    bad_history_cursor = encode_cursor(f"alert-history:{alert_id}", ["0"])
    assert api.get(f"/api/v1/alerts/{alert_id}/history", params={"cursor": bad_history_cursor}).status_code == 422


def test_alert_read_store_unavailable_returns_503(monkeypatch) -> None:
    api_no_dsn = _client(monkeypatch, dsn=None)
    assert api_no_dsn.get("/api/v1/alerts").status_code == 503

    def raise_db(*_args, **_kwargs):
        raise psycopg2.OperationalError("connection refused")

    monkeypatch.setattr(alerts.psycopg2, "connect", raise_db)
    api_db_err = _client(monkeypatch, dsn="postgresql://test")
    resp = api_db_err.get("/api/v1/alerts")
    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "ALERT_STORE_UNAVAILABLE"


def test_alert_read_requires_login_and_alert_read_permission_in_local_auth_mode(monkeypatch) -> None:
    alert_id = uuid4()
    monkeypatch.setattr(alerts, "_read", lambda *_: [{"id": alert_id}])

    # Unauthenticated -> 401
    monkeypatch.setattr(local_auth, "resolve", lambda _token: None)
    api = _client(monkeypatch, auth_mode="local")
    assert api.get("/api/v1/alerts").status_code == 401

    # Authenticated without alert.read -> 403
    actor = {"id": "u-1", "authenticated_at": datetime.now(timezone.utc), "permissions": {"event.read"}}
    monkeypatch.setattr(local_auth, "resolve", lambda _token: actor)
    monkeypatch.setattr(local_auth, "has_permission", lambda a, perm: perm in a["permissions"])
    assert api.get("/api/v1/alerts").status_code == 403
    assert api.get(f"/api/v1/alerts/{alert_id}/events").status_code == 403

    # Authenticated with alert.read -> 200
    actor["permissions"] = {"alert.read"}
    assert api.get("/api/v1/alerts").status_code == 200
    assert api.get(f"/api/v1/alerts/{alert_id}/events").status_code == 200
