import asyncio
import json

from fastapi.testclient import TestClient

from app.api import alert_stream
from app.main import create_app
from app.store.alert_stream import decode, encode
from app.store.event_stream import StreamCursorExpired


def client(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    return TestClient(create_app())


def test_cursor_and_catch_up(monkeypatch):
    api = client(monkeypatch)
    assert decode(encode(7)) == 7
    monkeypatch.setattr(
        alert_stream.store,
        "read",
        lambda *_args, **_kwargs: (
            [({"id": "alert-1", "state_version": 2}, 8)],
            False,
            8,
        ),
    )
    response = api.get("/api/v1/alerts/changes", params={"after": encode(7)})
    assert response.status_code == 200
    assert response.json() == {
        "items": [{"id": "alert-1", "state_version": 2}],
        "removed": [],
        "next_after": encode(8),
        "has_more": False,
    }
    assert api.get("/api/v1/alerts/changes", params={"after": "bad"}).status_code == 422
    assert api.get("/api/v1/alerts/stream", params={"after": "bad"}).status_code == 422


def test_expired_cursor_is_410(monkeypatch):
    api = client(monkeypatch)

    def expired(*_args, **_kwargs):
        raise StreamCursorExpired()

    monkeypatch.setattr(alert_stream.store, "read", expired)
    for path in ("/api/v1/alerts/changes", "/api/v1/alerts/stream"):
        response = api.get(path, params={"after": encode(0)})
        assert response.status_code == 410
        assert response.json()["detail"]["code"] == "CURSOR_EXPIRED"


def test_stream_sends_full_alert_snapshot_after_ready(monkeypatch):
    client(monkeypatch)
    alert = {"id": "alert-1", "state_version": 3, "workflow_status": "acknowledged"}
    monkeypatch.setattr(alert_stream.store, "read", lambda *_args, **_kwargs: ([(alert, 3)], False, 3))

    class Request:
        async def is_disconnected(self):
            return False

    async def collect():
        response = await alert_stream.alert_stream(Request(), after=encode(2), last_event_id=None)
        frames = response.body_iterator
        ready = await anext(frames)
        change = await anext(frames)
        await frames.aclose()
        return ready, change

    ready, change = asyncio.run(collect())
    assert "event: ready" in ready
    assert "id: " + encode(3) in change
    assert "event: alerts" in change
    assert json.loads(change.split("data: ", 1)[1])["items"] == [alert]


def test_last_event_id_reconnect_and_retention_reset(monkeypatch):
    client(monkeypatch)
    reads = []

    def read(*_args, **kwargs):
        reads.append(kwargs["after"])
        if len(reads) == 1:
            return [], False, 9
        raise StreamCursorExpired()

    monkeypatch.setattr(alert_stream.store, "read", read)

    class Request:
        cookies = {}

        async def is_disconnected(self):
            return False

    async def collect():
        response = await alert_stream.alert_stream(Request(), after=encode(1), last_event_id=encode(7))
        frames = response.body_iterator
        result = [await anext(frames), await anext(frames)]
        await frames.aclose()
        return result

    ready, reset = asyncio.run(collect())
    assert reads == [7, 7]
    assert "event: ready" in ready
    assert "CURSOR_EXPIRED" in reset
