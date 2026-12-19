"""Contract checks for the opt-in event raw drill-down API."""

import base64
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api import event_raws
from app.main import create_app

RECEIVED = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)
RECEIVED_Q = "2026-12-15T08:00:00Z"


def client(monkeypatch, enabled=True):
    monkeypatch.setenv("N42_ENABLE_RAW_READ_API", "true" if enabled else "false")
    return TestClient(create_app())


def raw_row(raw_id, received_at, payload, status="success", metadata=None):
    return {
        "raw_id": raw_id,
        "raw_payload": payload,
        "received_at": received_at,
        "ingest_source": "udp",
        "parse_status": status,
        "parse_error": None,
        "source_metadata": metadata if metadata is not None else {"source_ip": "192.0.2.10"},
    }


def fake_store(monkeypatch, result, calls=None):
    def read(event_id, received_at, after, limit):
        if calls is not None:
            calls.append({"event_id": event_id, "received_at": received_at, "after": after, "limit": limit})
        return result

    monkeypatch.setattr(event_raws, "read_event_raws", read)


def test_route_is_disabled_by_default(monkeypatch):
    fake_store(monkeypatch, None)
    api = client(monkeypatch, enabled=False)
    response = api.get(f"/api/v1/events/{uuid4()}/raws", params={"received_at": RECEIVED_Q})
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_returns_creator_and_reused_receipts_with_decoded_payload(monkeypatch):
    event_id, creator, reused = uuid4(), uuid4(), uuid4()
    binary = b"<134>bad \xff byte"
    calls = []
    fake_store(
        monkeypatch,
        {
            "creator_raw_id": creator,
            "total": 2,
            "rows": [
                raw_row(creator, RECEIVED, "<134>Dec 15 15:00:00 r1 %LINK-3-UPDOWN: down"),
                raw_row(
                    reused,
                    RECEIVED + timedelta(seconds=3),
                    base64.b64encode(binary).decode("ascii"),
                    status="reused",
                    metadata={
                        "source_ip": "192.0.2.11",
                        "payload_encoding": "base64",
                        "payload_truncated": True,
                        "original_payload_size": 70000,
                        "auth_method": "device_token",
                    },
                ),
            ],
        },
        calls,
    )
    response = client(monkeypatch).get(f"/api/v1/events/{event_id}/raws", params={"received_at": RECEIVED_Q})
    assert response.status_code == 200
    body = response.json()
    assert body["event_id"] == str(event_id)
    assert body["total"] == 2 and body["has_more"] is False and body["next_cursor"] is None
    first, second = body["items"]
    assert first["is_creator"] is True and first["payload_encoding"] == "utf-8"
    assert first["payload_text"] == first["raw_payload"]
    assert second["is_creator"] is False and second["parse_status"] == "reused"
    assert second["payload_encoding"] == "base64"
    assert second["payload_text"] == binary.decode("utf-8", errors="replace")
    assert second["payload_truncated"] is True and second["original_payload_size"] == 70000
    assert second["source_ip"] == "192.0.2.11" and second["auth_method"] == "device_token"
    assert calls[0]["received_at"] == RECEIVED and calls[0]["after"] is None and calls[0]["limit"] == 50


def test_cursor_pagination_is_bound_to_event_locator(monkeypatch):
    event_id, creator, reused = uuid4(), uuid4(), uuid4()
    later = RECEIVED + timedelta(seconds=1)
    calls = []
    fake_store(
        monkeypatch,
        {
            "creator_raw_id": creator,
            "total": 2,
            "rows": [raw_row(creator, RECEIVED, "a"), raw_row(reused, later, "b", status="reused")],
        },
        calls,
    )
    api = client(monkeypatch)
    url = f"/api/v1/events/{event_id}/raws"
    first = api.get(url, params={"received_at": RECEIVED_Q, "limit": 1}).json()
    assert first["has_more"] is True and len(first["items"]) == 1 and first["next_cursor"]

    second = api.get(url, params={"received_at": RECEIVED_Q, "limit": 1, "cursor": first["next_cursor"]})
    assert second.status_code == 200
    assert calls[-1]["after"] == (RECEIVED, creator)

    other_event = api.get(
        f"/api/v1/events/{uuid4()}/raws", params={"received_at": RECEIVED_Q, "cursor": first["next_cursor"]}
    )
    assert other_event.status_code == 422 and other_event.json()["detail"]["code"] == "INVALID_CURSOR"
    other_time = api.get(url, params={"received_at": "2026-12-15T08:00:01Z", "cursor": first["next_cursor"]})
    assert other_time.status_code == 422


def test_rejects_invalid_inputs(monkeypatch):
    fake_store(monkeypatch, {"creator_raw_id": uuid4(), "total": 0, "rows": []})
    api = client(monkeypatch)
    url = f"/api/v1/events/{uuid4()}/raws"
    assert api.get(url).status_code == 422
    for value in ("2026-12-15T08:00:00", "not-a-time"):
        response = api.get(url, params={"received_at": value})
        assert response.status_code == 422 and response.json()["detail"]["code"] == "INVALID_UTC_TIME"
    assert api.get(url, params={"received_at": RECEIVED_Q, "cursor": "broken"}).status_code == 422
    assert api.get(url, params={"received_at": RECEIVED_Q, "limit": 0}).status_code == 422
    assert api.get(url, params={"received_at": RECEIVED_Q, "limit": 201}).status_code == 422
    assert api.get("/api/v1/events/not-a-uuid/raws", params={"received_at": RECEIVED_Q}).status_code == 422


def test_missing_event_and_store_failure(monkeypatch):
    fake_store(monkeypatch, None)
    api = client(monkeypatch)
    url = f"/api/v1/events/{uuid4()}/raws"
    response = api.get(url, params={"received_at": RECEIVED_Q})
    assert response.status_code == 404 and response.json()["detail"]["code"] == "EVENT_NOT_FOUND"

    def unavailable(*_):
        raise event_raws.EventRawStoreUnavailable()

    monkeypatch.setattr(event_raws, "read_event_raws", unavailable)
    response = api.get(url, params={"received_at": RECEIVED_Q})
    assert response.status_code == 503 and response.json()["detail"]["code"] == "EVENT_STORE_UNAVAILABLE"


def test_missing_dsn_maps_to_unavailable(monkeypatch):
    monkeypatch.delenv("N42_DATABASE_DSN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    response = client(monkeypatch).get(f"/api/v1/events/{uuid4()}/raws", params={"received_at": RECEIVED_Q})
    assert response.status_code == 503
