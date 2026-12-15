"""Resumable SSE and REST catch-up for committed alert state changes."""

import asyncio
import json
import os

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.store import alert_stream as store
from app.store.event_read import EventStoreUnavailable
from app.store.event_stream import StreamCursorExpired

router = APIRouter(prefix="/v1/alerts", tags=["Alerts"])
_active_streams = 0
_stream_lock = asyncio.Lock()


def _dsn():
    dsn = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL")
    if not dsn:
        raise HTTPException(503, detail={"code": "ALERT_STORE_UNAVAILABLE"})
    return dsn


def _position(value):
    try:
        return store.decode(value)
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_CURSOR"}) from None


@router.get("/changes")
def catch_up(after: str, limit: int = Query(100, ge=1, le=500)):
    position = _position(after)
    try:
        items, more, watermark = store.read(_dsn(), after=position, limit=limit)
    except StreamCursorExpired:
        raise HTTPException(410, detail={"code": "CURSOR_EXPIRED"}) from None
    except EventStoreUnavailable:
        raise HTTPException(503, detail={"code": "ALERT_STORE_UNAVAILABLE"}) from None
    return {
        "items": [alert for alert, _ in items],
        "next_after": store.encode(items[-1][1] if more else watermark),
        "has_more": more,
    }


@router.get("/stream")
async def alert_stream(request: Request, after: str | None = None, last_event_id: str | None = Header(None)):
    position = _position(last_event_id or after) if last_event_id or after else 0
    dsn = _dsn()
    try:
        _, _, watermark = await asyncio.to_thread(
            store.read,
            dsn,
            after=position,
            limit=1,
            check_expiry=bool(last_event_id or after),
        )
    except StreamCursorExpired:
        raise HTTPException(410, detail={"code": "CURSOR_EXPIRED"}) from None
    except EventStoreUnavailable:
        raise HTTPException(503, detail={"code": "ALERT_STORE_UNAVAILABLE"}) from None
    if not last_event_id and not after:
        position = watermark

    global _active_streams
    async with _stream_lock:
        if _active_streams >= 20:
            raise HTTPException(429, detail={"code": "TOO_MANY_STREAMS"})
        _active_streams += 1

    async def frames():
        global _active_streams
        current = position
        try:
            yield "event: ready\ndata: " + json.dumps({"cursor": store.encode(current)}) + "\n\n"
            while not await request.is_disconnected():
                try:
                    items, more, watermark = await asyncio.to_thread(store.read, dsn, after=current, limit=100)
                except StreamCursorExpired:
                    yield 'event: reset\ndata: {"code":"CURSOR_EXPIRED"}\n\n'
                    return
                except EventStoreUnavailable:
                    return
                if items:
                    batch = []
                    batch_last = current
                    for alert, sequence in items:
                        if len(json.dumps({"items": [alert]}).encode()) > 65536:
                            yield 'event: reset\ndata: {"code":"OVERSIZED_ALERT"}\n\n'
                            return
                        if batch and len(json.dumps({"items": batch + [alert]}).encode()) > 65536:
                            yield (
                                "id: "
                                + store.encode(batch_last)
                                + "\nevent: alerts\ndata: "
                                + json.dumps({"items": batch, "count": len(batch)})
                                + "\n\n"
                            )
                            current = batch_last
                            batch = []
                        batch.append(alert)
                        batch_last = sequence
                    if batch:
                        yield (
                            "id: "
                            + store.encode(batch_last)
                            + "\nevent: alerts\ndata: "
                            + json.dumps({"items": batch, "count": len(batch)})
                            + "\n\n"
                        )
                        current = batch_last
                if not more and watermark > current:
                    current = watermark
                    yield (
                        "id: "
                        + store.encode(current)
                        + "\nevent: ready\ndata: "
                        + json.dumps({"cursor": store.encode(current)})
                        + "\n\n"
                    )
                if not items and not more:
                    yield ": keep-alive\n\n"
                    await asyncio.sleep(1)
        finally:
            async with _stream_lock:
                _active_streams -= 1

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
