import asyncio
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.api import event_stream
from app.main import create_app
from app.store.event_stream import StreamCursorExpired, decode, encode, fingerprint


def test_stream_cursor_is_filter_bound():
    start = datetime(2026, 12, 15, tzinfo=timezone.utc)
    current = fingerprint(start, None, None, None, None)
    token = encode(42, current)
    assert decode(token, current) == 42
    try:
        decode(token, fingerprint(start, None, "another-host", None, None))
    except ValueError:
        pass
    else:
        raise AssertionError("cursor must be rejected for a different filter")


def test_catch_up_rejects_legacy_cursor_combination(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    client = TestClient(create_app())
    response = client.get("/api/v1/events", params={"from": "2026-12-15T00:00:00Z", "after": "bad", "cursor": "bad"})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "CURSOR_CONFLICT"


def test_catch_up_returns_next_after(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setattr(event_stream, "get_store_dsn", lambda *_args: "dummy")
    monkeypatch.setattr(event_stream.stream_store, "read", lambda *_args, **_kwargs: ([], False, 7))
    start = datetime(2026, 12, 15, tzinfo=timezone.utc)
    cursor = encode(6, fingerprint(start, None, None, None, None))
    response = TestClient(create_app()).get("/api/v1/events", params={"from": "2026-12-15T00:00:00Z", "after": cursor})
    assert response.status_code == 200
    assert response.json()["next_after"] == encode(7, fingerprint(start, None, None, None, None))


def test_catch_up_rejects_invalid_and_filter_mismatched_cursor(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    start = datetime(2026, 12, 15, tzinfo=timezone.utc)
    cursor = encode(1, fingerprint(start, None, "another-host", None, None))
    client = TestClient(create_app())
    for after in ("bad", cursor):
        response = client.get("/api/v1/events", params={"from": "2026-12-15T00:00:00Z", "after": after})
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "INVALID_CURSOR"


def test_stream_rejects_invalid_cursor_before_opening_connection(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    response = TestClient(create_app()).get(
        "/api/v1/events/stream", params={"from": "2026-12-15T00:00:00Z", "after": "bad"}
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "INVALID_CURSOR"


def test_expired_cursor_returns_410_before_stream_starts(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")

    def expired(*_args, **_kwargs):
        raise StreamCursorExpired()

    monkeypatch.setattr(event_stream.stream_store, "read", expired)
    start = datetime(2026, 12, 15, tzinfo=timezone.utc)
    cursor = encode(1, fingerprint(start, None, None, None, None))
    client = TestClient(create_app())
    for path in ("/api/v1/events", "/api/v1/events/stream"):
        response = client.get(path, params={"from": "2026-12-15T00:00:00Z", "after": cursor})
        assert response.status_code == 410
        assert response.json()["detail"]["code"] == "CURSOR_EXPIRED"


def test_last_event_id_reconnect_and_retention_reset(monkeypatch):
    monkeypatch.setattr(event_stream, "get_store_dsn", lambda *_args: "dummy")
    start = datetime(2026, 12, 15, tzinfo=timezone.utc)
    fh = fingerprint(start, None, None, None, None)
    reads = []

    def read(*_args, **kwargs):
        reads.append(kwargs["after"])
        if len(reads) == 1:
            return [], False, 9
        raise StreamCursorExpired()

    monkeypatch.setattr(event_stream.stream_store, "read", read)

    class Request:
        cookies = {}

        async def is_disconnected(self):
            return False

    async def collect():
        response = await event_stream.event_stream(
            Request(),
            "2026-12-15T00:00:00Z",
            to_time=None,
            severity=None,
            after=encode(1, fh),
            last_event_id=encode(7, fh),
        )
        frames = response.body_iterator
        result = [await anext(frames), await anext(frames)]
        await frames.aclose()
        return result

    ready, reset = asyncio.run(collect())
    assert reads == [7, 7]
    assert "event: ready" in ready
    assert "CURSOR_EXPIRED" in reset
