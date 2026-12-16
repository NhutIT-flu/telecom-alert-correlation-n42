"""SSE and REST catch-up for committed normalized events (N42-51)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.api.sse import StreamSlotLimiter, build_sse_response, get_store_dsn, parse_utc_datetime
from app.schemas.event_contract import EventCatchUpResponse
from app.store import event_stream as stream_store
from app.store.event_read import EventStoreUnavailable
from app.store.event_stream import StreamCursorExpired

router = APIRouter(prefix="/v1/events", tags=["Events"])
_limiter = StreamSlotLimiter()


def _parse_event_filters(
    from_time: str,
    to_time: Optional[str],
    hostname: Optional[str],
    vendor: Optional[str],
    severity: Optional[int],
) -> dict[str, Any]:
    start: datetime = parse_utc_datetime(from_time)
    end: Optional[datetime] = parse_utc_datetime(to_time) if to_time is not None else None
    if end is not None and start > end:
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_TIME_RANGE", "message": "'from' must be less than or equal to 'to'"},
        )
    normalized_vendor = vendor.strip().lower() or None if vendor is not None else None
    return {
        "start": start,
        "end": end,
        "hostname": hostname,
        "vendor": normalized_vendor,
        "severity": severity,
    }


def _decode_event_cursor(raw_cursor: str, filter_hash: str) -> int:
    try:
        return stream_store.decode(raw_cursor, filter_hash)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_CURSOR", "message": "Invalid or filter-mismatched stream cursor"},
        ) from None


def catch_up(
    from_time: str,
    to_time: Optional[str] = None,
    hostname: Optional[str] = None,
    vendor: Optional[str] = None,
    severity: Optional[int] = None,
    after: str = "",
    limit: int = 100,
) -> EventCatchUpResponse:
    """REST catch-up cho các event đã commit sau `after` (phạm vi live)."""
    filters = _parse_event_filters(from_time, to_time, hostname, vendor, severity)
    fh = stream_store.fingerprint(**filters)
    position = _decode_event_cursor(after, fh)
    dsn = get_store_dsn("EVENT_STORE_UNAVAILABLE")
    try:
        items, more, watermark = stream_store.read(dsn, **filters, after=position, limit=limit)
    except StreamCursorExpired:
        raise HTTPException(
            status_code=410,
            detail={"code": "CURSOR_EXPIRED", "message": "Stream cursor expired past outbox retention"},
        ) from None
    except EventStoreUnavailable:
        raise HTTPException(
            status_code=503,
            detail={"code": "EVENT_STORE_UNAVAILABLE", "message": "Event store is unavailable"},
        ) from None

    next_seq = items[-1][1] if more and items else watermark
    return EventCatchUpResponse(
        items=[view for view, _ in items],
        next_after=stream_store.encode(next_seq, fh),
        has_more=more,
    )


@router.get(
    "/stream",
    summary="Luồng SSE phát Event đã chuẩn hóa và commit",
)
async def event_stream(
    request: Request,
    from_time: Annotated[str, Query(alias="from")],
    to_time: Annotated[Optional[str], Query(alias="to")] = None,
    hostname: Annotated[Optional[str], Query()] = None,
    vendor: Annotated[Optional[str], Query()] = None,
    severity: Annotated[Optional[int], Query(ge=0, le=7)] = None,
    after: Annotated[Optional[str], Query()] = None,
    last_event_id: Annotated[Optional[str], Header()] = None,
) -> StreamingResponse:
    """Mở kết nối SSE theo dõi các event chuẩn hóa mới trong phạm vi live."""
    filters = _parse_event_filters(from_time, to_time, hostname, vendor, severity)
    fh = stream_store.fingerprint(**filters)
    resume_token = last_event_id if last_event_id is not None else after
    position = _decode_event_cursor(resume_token, fh) if resume_token is not None else 0
    dsn = get_store_dsn("EVENT_STORE_UNAVAILABLE")

    try:
        _, _, watermark = await asyncio.to_thread(
            stream_store.read,
            dsn,
            **filters,
            after=position,
            limit=1,
            check_expiry=bool(resume_token),
        )
    except StreamCursorExpired:
        raise HTTPException(
            status_code=410,
            detail={"code": "CURSOR_EXPIRED", "message": "Stream cursor expired past outbox retention"},
        ) from None
    except EventStoreUnavailable:
        raise HTTPException(
            status_code=503,
            detail={"code": "EVENT_STORE_UNAVAILABLE", "message": "Event store is unavailable"},
        ) from None

    initial_position = position if resume_token else watermark
    return await build_sse_response(
        request=request,
        limiter=_limiter,
        initial_position=initial_position,
        encode_cursor=lambda seq: stream_store.encode(seq, fh),
        read_page=lambda seq: stream_store.read(dsn, **filters, after=seq, limit=100),
        serialize_item=lambda view: view.model_dump(mode="json"),
        event_name="events",
        oversized_code="OVERSIZED_EVENT",
    )
