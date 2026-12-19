"""Small contract checks for the opt-in lab alert API."""

from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api import alerts, statistics
from app.main import create_app


def client(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
    return TestClient(create_app())


def test_alert_list_cursor_and_status_validation(monkeypatch):
    alert_id = uuid4()
    seen = datetime(2026, 12, 14, tzinfo=timezone.utc)
    monkeypatch.setattr(alerts, "_read", lambda *_: [{"id": alert_id, "last_seen": seen}])
    api = client(monkeypatch)
    response = api.get("/api/v1/alerts?limit=1")
    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == str(alert_id)
    assert api.get("/api/v1/alerts?signal_status=OPEN").status_code == 422
    assert api.get("/api/v1/alerts?cursor=broken").status_code == 422


def test_statistics_fills_empty_buckets(monkeypatch):
    point = datetime(2026, 12, 14, tzinfo=timezone.utc)
    monkeypatch.setenv("N42_DATABASE_DSN", "postgresql://test")
    monkeypatch.setattr(
        statistics.StatisticsReadStore,
        "_query",
        lambda *_: [
            {
                "bucket_ts": point,
                "critical_count": 0,
                "major_count": 0,
                "warning_count": 2,
                "info_count": 0,
                "debug_count": 0,
                "unknown_count": 0,
            }
        ],
    )

    api = client(monkeypatch)
    response = api.get(
        "/api/v1/statistics/events",
        params={"from": "2026-12-14T00:00:00Z", "to": "2026-12-14T02:00:00Z", "bucket": "1h"},
    )
    assert response.status_code == 200
    assert [item["total"] for item in response.json()["points"]] == [2, 0]
    assert response.json()["summary"]["WARNING"] == 2


def test_operator_action_requires_token(monkeypatch):
    monkeypatch.setenv("N42_LAB_OPERATOR_TOKEN", "test-only-token")
    api = client(monkeypatch)
    response = api.post(f"/api/v1/alerts/{uuid4()}/ack", json={"expected_version": 1})
    assert response.status_code == 401
