"""Regressions for N42-51 boundary and blocked/disconnected ASGI sends."""

import asyncio

import pytest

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
