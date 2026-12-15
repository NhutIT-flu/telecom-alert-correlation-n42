"""SSE of committed normalized events, with DB-backed catch-up."""

import asyncio
import json
import os
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.store import event_stream as stream_store
from app.store.event_stream import StreamCursorExpired
from app.store.event_read import EventStoreUnavailable
from app.security import local_auth

router = APIRouter(prefix="/v1/events", tags=["Events"])
_active_streams = 0
_stream_lock = asyncio.Lock()


def _filters(from_time, to_time, hostname, vendor, severity):
    try:
        start = datetime.fromisoformat(from_time.replace("Z", "+00:00"))
        end = datetime.fromisoformat(to_time.replace("Z", "+00:00")) if to_time else None
        if start.utcoffset() != timezone.utc.utcoffset(start) or (
            end and end.utcoffset() != timezone.utc.utcoffset(end)
        ):
            raise ValueError()
        if end and start > end:
            raise ValueError()
    except (ValueError, AttributeError):
        raise HTTPException(422, detail={"code": "INVALID_TIME_RANGE"}) from None
    vendor = vendor.strip().lower() or None if vendor is not None else None
    return dict(start=start, end=end, hostname=hostname, vendor=vendor, severity=severity)


def _dsn():
    dsn = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL")
    if not dsn:
        raise HTTPException(503, detail={"code": "EVENT_STORE_UNAVAILABLE"})
    return dsn


def catch_up(
    from_time: str = Query(alias="from"),
    to_time: str | None = Query(None, alias="to"),
    hostname: str | None = None,
    vendor: str | None = None,
    severity: int | None = Query(None, ge=0, le=7),
    after: str = "",
    limit: int = Query(100, ge=1, le=500),
):
    filters = _filters(from_time, to_time, hostname, vendor, severity)
    fh = stream_store.fingerprint(**filters)
    try:
        position = stream_store.decode(after, fh)
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_CURSOR"}) from None
    try:
        items, more, watermark = stream_store.read(_dsn(), **filters, after=position, limit=limit)
    except StreamCursorExpired:
        raise HTTPException(410, detail={"code": "CURSOR_EXPIRED"}) from None
    except EventStoreUnavailable:
        raise HTTPException(503, detail={"code": "EVENT_STORE_UNAVAILABLE"}) from None
    return {
        "items": [view.model_dump(mode="json") for view, _ in items],
        "next_after": stream_store.encode(items[-1][1] if more else watermark, fh),
        "has_more": more,
    }


@router.get("/stream")
async def event_stream(
    request: Request,
    from_time: str = Query(alias="from"),
    to_time: str | None = Query(None, alias="to"),
    hostname: str | None = None,
    vendor: str | None = None,
    severity: int | None = Query(None, ge=0, le=7),
    after: str | None = None,
    last_event_id: str | None = Header(None),
):
    filters = _filters(from_time, to_time, hostname, vendor, severity)
    fh = stream_store.fingerprint(**filters)
    try:
        position = stream_store.decode(last_event_id or after, fh) if last_event_id or after else 0
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_CURSOR"}) from None
    dsn = _dsn()
    try:
        _, _, watermark = await asyncio.to_thread(
            stream_store.read,
            dsn,
            **filters,
            after=position,
            limit=1,
            check_expiry=bool(last_event_id or after),
        )
    except StreamCursorExpired:
        raise HTTPException(410, detail={"code": "CURSOR_EXPIRED"}) from None
    except EventStoreUnavailable:
        raise HTTPException(503, detail={"code": "EVENT_STORE_UNAVAILABLE"}) from None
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
        auth_state = getattr(getattr(request, "app", None), "state", None)
        auth_token = (
            request.cookies.get(local_auth.cookie_settings()[0])
            if getattr(auth_state, "user_auth_mode", None) == "local"
            else None
        )
        next_auth_check = 0.0
        try:
            yield "event: ready\ndata: " + json.dumps({"cursor": stream_store.encode(current, fh)}) + "\n\n"
            while not await request.is_disconnected():
                if auth_token and time.monotonic() >= next_auth_check:
                    try:
                        actor = await asyncio.to_thread(local_auth.resolve, auth_token, touch=False)
                    except Exception:
                        return
                    if actor is None or not local_auth.has_permission(actor, "stream.read"):
                        yield 'event: reset\ndata: {"code":"AUTH_EXPIRED"}\n\n'
                        return
                    next_auth_check = time.monotonic() + 10
                try:
                    items, more, watermark = await asyncio.to_thread(
                        stream_store.read, dsn, **filters, after=current, limit=100
                    )
                except StreamCursorExpired:
                    yield "event: reset\ndata: " + json.dumps({"code": "CURSOR_EXPIRED"}) + "\n\n"
                    return
                except EventStoreUnavailable:
                    return
                if items:
                    batch = []
                    batch_last = current
                    for view, sequence in items:
                        item = view.model_dump(mode="json")
                        if len(json.dumps({"items": [item]}).encode()) > 65536:
                            yield "event: reset\ndata: " + json.dumps(
                                {"code": "OVERSIZED_EVENT", "after": stream_store.encode(current, fh)}
                            ) + "\n\n"
                            return
                        if batch and len(json.dumps({"items": batch + [item]}).encode()) > 65536:
                            payload = {"items": batch, "count": len(batch)}
                            yield "id: " + stream_store.encode(batch_last, fh) + "\nevent: events\ndata: " + json.dumps(
                                payload
                            ) + "\n\n"
                            batch = []
                            current = batch_last
                        batch.append(item)
                        batch_last = sequence
                    if batch:
                        payload = {"items": batch, "count": len(batch)}
                        yield "id: " + stream_store.encode(batch_last, fh) + "\nevent: events\ndata: " + json.dumps(
                            payload
                        ) + "\n\n"
                        current = batch_last
                if not more and watermark > current:
                    current = watermark
                    yield "id: " + stream_store.encode(current, fh) + "\nevent: ready\ndata: " + json.dumps(
                        {"cursor": stream_store.encode(current, fh)}
                    ) + "\n\n"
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
