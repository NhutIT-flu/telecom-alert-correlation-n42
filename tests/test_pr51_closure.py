"""Regressions for PR51 closure: blocked sends, boundaries and admin default denial."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request
from app.api.admin_auth import require_admin_actor
from app.api.sse import StreamSlotLimiter, TimedStreamingResponse, _SlotBoundStream


@pytest.mark.asyncio
async def test_blocked_send_releases_slot():
    limiter = StreamSlotLimiter()
    await limiter.acquire()
    closed = asyncio.Event()

    async def frames():
        try:
            yield "event: ready\ndata: {}\n\n"
        finally:
            closed.set()

    async def send(message):
        if message["type"] == "http.response.body":
            await asyncio.Event().wait()

    response = TimedStreamingResponse(_SlotBoundStream(frames(), limiter), send_timeout=0.01)
    await asyncio.wait_for(response.stream_response(send), timeout=1)
    assert limiter.active_count == 0
    assert closed.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "peer,opt_in,allowed",
    [
        ("127.0.0.1", "false", False),
        ("192.0.2.10", "true", False),
        ("127.0.0.1", "true", True),
        ("::1", "true", True),
    ],
)
async def test_admin_requires_explicit_loopback_opt_in(monkeypatch, peer, opt_in, allowed):
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", opt_in)
    request = Request(
        {
            "type": "http",
            "client": (peer, 1234),
            "headers": [(b"x-forwarded-for", b"127.0.0.1")],
            "app": SimpleNamespace(state=SimpleNamespace(user_auth_mode="prototype")),
        }
    )
    if allowed:
        assert await require_admin_actor(request) == "prototype-admin"
    else:
        with pytest.raises(HTTPException) as error:
            await require_admin_actor(request)
        assert error.value.status_code == 403


def test_stream_upper_bound_is_exclusive(monkeypatch):
    from datetime import datetime, timezone
    from app.store import event_stream

    statements = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, sql, params=None):
            statements.append(sql)

        def fetchall(self):
            return []

        def fetchone(self):
            return {"watermark": 0, "oldest": 1}

    class Connection:
        def close(self):
            pass

        def set_session(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def cursor(self, **kwargs):
            return Cursor()

    monkeypatch.setattr(event_stream.psycopg2, "connect", lambda *a, **k: Connection())
    # Exercise the production query builder; expiry is irrelevant to the time predicate.
    event_stream.read(
        "dummy",
        start=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end=datetime(2026, 1, 2, tzinfo=timezone.utc),
        check_expiry=False,
    )
    query = next(sql for sql in statements if "JOIN events" in sql)
    assert "e.effective_ts < %s" in query
    assert "e.effective_ts <= %s" not in query


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/v1/devices"),
        ("post", "/api/v1/devices"),
        ("get", "/api/v1/devices/00000000-0000-4000-8000-000000000001"),
        ("patch", "/api/v1/devices/00000000-0000-4000-8000-000000000001"),
        ("post", "/api/v1/devices/00000000-0000-4000-8000-000000000001/rotate-token"),
        ("post", "/api/v1/events/import-file"),
    ],
)
def test_admin_routes_default_denied(monkeypatch, method, path):
    from fastapi.testclient import TestClient
    from app.main import create_app

    monkeypatch.delenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", raising=False)
    monkeypatch.setenv("N42_USER_AUTH_MODE", "prototype")
    client = TestClient(create_app(), client=("127.0.0.1", 1))
    kwargs = (
        {"files": {"file": ("lab.log", b"test")}} if path.endswith("import-file") else {"json": {"hostname": "lab"}}
    )
    response = getattr(client, method)(path, **kwargs) if method != "get" else client.get(path)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "ADMIN_AUTH_REQUIRED"


@pytest.mark.asyncio
async def test_asgi_disconnect_releases_stream_slot():
    limiter = StreamSlotLimiter()
    await limiter.acquire()
    sent = asyncio.Event()
    closed = asyncio.Event()

    async def frames():
        try:
            yield "event: ready\ndata: {}\n\n"
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def send(message):
        if message["type"] == "http.response.body":
            sent.set()

    async def receive():
        await sent.wait()
        return {"type": "http.disconnect"}

    response = TimedStreamingResponse(_SlotBoundStream(frames(), limiter), send_timeout=1)
    scope = {"type": "http", "asgi": {"spec_version": "2.3"}}
    await asyncio.wait_for(response(scope, receive, send), timeout=2)
    assert limiter.active_count == 0
    assert closed.is_set()
