"""Resumable SSE and REST catch-up for committed alert state changes (N42-51)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.api.sse import StreamSlotLimiter, build_sse_response, get_store_dsn, parse_utc_datetime
from app.store import alert_stream as store
from app.store.event_read import EventStoreUnavailable
from app.store.event_stream import StreamCursorExpired

router = APIRouter(prefix="/v1/alerts", tags=["Alerts"])
_limiter = StreamSlotLimiter()


def _parse_alert_filters(
    from_time: Optional[str],
    to_time: Optional[str],
    hostname: Optional[str],
    rule_key: Optional[str],
    signal_status: Optional[str],
    workflow_status: Optional[str],
) -> dict[str, Any]:
    start: Optional[datetime] = parse_utc_datetime(from_time) if from_time is not None else None
    end: Optional[datetime] = parse_utc_datetime(to_time) if to_time is not None else None
    if start is not None and end is not None and start >= end:
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_TIME_RANGE", "message": "'from' must be strictly less than 'to'"},
        )
    if signal_status not in (None, "active", "recovered") or workflow_status not in (
        None,
        "new",
        "acknowledged",
        "closed",
    ):
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_ALERT_STATUS", "message": "Invalid signal_status or workflow_status filter"},
        )
    return {
        "start": start,
        "end": end,
        "hostname": hostname,
        "rule_key": rule_key,
        "signal_status": signal_status,
        "workflow_status": workflow_status,
    }


def _decode_alert_cursor(raw_cursor: str, filter_hash: str) -> int:
    try:
        return store.decode(raw_cursor, filter_hash)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_CURSOR", "message": "Invalid or filter-mismatched alert stream cursor"},
        ) from None


@router.get(
    "/changes",
    summary="REST Catch-up thay đổi trạng thái Alert đã commit",
)
def catch_up(
    after: Annotated[str, Query()],
    from_time: Annotated[Optional[str], Query(alias="from")] = None,
    to_time: Annotated[Optional[str], Query(alias="to")] = None,
    hostname: Annotated[Optional[str], Query()] = None,
    rule_key: Annotated[Optional[str], Query()] = None,
    signal_status: Annotated[Optional[str], Query()] = None,
    workflow_status: Annotated[Optional[str], Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    """REST catch-up cho các snapshot alert đã commit sau `after` theo bộ lọc hiện hành."""
    filters = _parse_alert_filters(from_time, to_time, hostname, rule_key, signal_status, workflow_status)
    fh = store.fingerprint(**filters)
    position = _decode_alert_cursor(after, fh)
    dsn = get_store_dsn("ALERT_STORE_UNAVAILABLE")
    try:
        items, more, watermark = store.read(dsn, **filters, after=position, limit=limit)
    except StreamCursorExpired:
        raise HTTPException(
            status_code=410,
            detail={"code": "CURSOR_EXPIRED", "message": "Alert stream cursor expired past outbox retention"},
        ) from None
    except EventStoreUnavailable:
        raise HTTPException(
            status_code=503,
            detail={"code": "ALERT_STORE_UNAVAILABLE", "message": "Alert store is unavailable"},
        ) from None
    if position > watermark:
        raise HTTPException(
            status_code=410,
            detail={"code": "CURSOR_EXPIRED", "message": "Alert stream cursor expired past outbox retention"},
        )

    next_seq = items[-1][1] if more and items else watermark
    upserts: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    for entry, _ in items:
        if isinstance(entry, store.AlertRemoved):
            removed.append(entry.to_dict())
        else:
            upserts.append(entry)
    return {
        "items": upserts,
        "removed": removed,
        "next_after": store.encode(next_seq, fh),
        "has_more": more,
    }


@router.get(
    "/stream",
    summary="Luồng SSE phát snapshot Alert tương quan khi thay đổi trạng thái",
)
async def alert_stream(
    request: Request,
    from_time: Annotated[Optional[str], Query(alias="from")] = None,
    to_time: Annotated[Optional[str], Query(alias="to")] = None,
    hostname: Annotated[Optional[str], Query()] = None,
    rule_key: Annotated[Optional[str], Query()] = None,
    signal_status: Annotated[Optional[str], Query()] = None,
    workflow_status: Annotated[Optional[str], Query()] = None,
    after: Annotated[Optional[str], Query()] = None,
    last_event_id: Annotated[Optional[str], Header()] = None,
) -> StreamingResponse:
    """Mở kết nối SSE theo dõi thay đổi trạng thái alert mới trong phạm vi live."""
    filters = _parse_alert_filters(from_time, to_time, hostname, rule_key, signal_status, workflow_status)
    fh = store.fingerprint(**filters)
    resume_token = last_event_id if last_event_id is not None else after
    position = _decode_alert_cursor(resume_token, fh) if resume_token is not None else 0
    dsn = get_store_dsn("ALERT_STORE_UNAVAILABLE")

    return await build_sse_response(
        request=request,
        limiter=_limiter,
        resume_position=position if resume_token is not None else None,
        read_initial=lambda: store.read(
            dsn,
            **filters,
            after=position,
            limit=1,
            check_expiry=bool(resume_token),
        ),
        unavailable_code="ALERT_STORE_UNAVAILABLE",
        unavailable_message="Alert store is unavailable",
        expired_message="Alert stream cursor expired past outbox retention",
        encode_cursor=lambda seq: store.encode(seq, fh),
        read_page=lambda seq: store.read(dsn, **filters, after=seq, limit=100),
        serialize_item=lambda entry: entry.to_dict() if isinstance(entry, store.AlertRemoved) else entry,
        event_name="alerts",
        oversized_code="OVERSIZED_ALERT",
        include_removed=True,
        is_removed=lambda entry: isinstance(entry, store.AlertRemoved),
    )
