"""Event query API endpoints (N42-67, aligned with N42-62 OpenAPI v1.0.0)."""

from __future__ import annotations

import os
from typing import Annotated, Optional, Union
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import ValidationError

from app.api.event_stream import catch_up as catch_up_events
from app.store import event_stream as event_stream_store
from app.schemas.event_contract import (
    EventCatchUpResponse,
    EventListQuery,
    EventListResponse,
    EventLocatorQuery,
    EventView,
    _parse_timezone_aware_datetime,
)
from app.store.event_read import (
    AmbiguousEventLocatorError,
    CursorFilterMismatchError,
    EventReader,
    EventReadStore,
    EventStoreUnavailable,
    compute_filter_hash,
    decode_event_cursor,
)

router = APIRouter(prefix="/v1/events", tags=["Events"])


def _is_event_stream_enabled() -> bool:
    return os.getenv("N42_ENABLE_EVENT_STREAM", "false").lower() in ("true", "1", "yes")


def _guard_event_stream_catch_up(after: Optional[str] = Query(default=None)) -> None:
    if after is not None and not _is_event_stream_enabled():
        raise HTTPException(
            status_code=404,
            detail={"code": "EVENT_STREAM_DISABLED", "message": "Event stream catch-up is disabled"},
        )


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"code": "EVENT_STORE_UNAVAILABLE", "message": "Event store is unavailable"},
    )


def _validation_detail(exc: ValidationError) -> list[dict[str, object]]:
    return [{"loc": list(err["loc"]), "msg": err["msg"], "type": err["type"]} for err in exc.errors()]


def event_store() -> EventReader:
    dsn = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL")
    if not dsn:
        raise _unavailable()
    return EventReadStore(dsn)


Store = Annotated[EventReader, Depends(event_store)]


@router.get(
    "",
    response_model=Union[EventListResponse, EventCatchUpResponse],
    response_model_exclude_unset=True,
    summary="Truy vấn danh sách sự kiện phân trang theo Cursor hoặc catch-up stream",
)
def list_events(
    _stream_guard: Annotated[None, Depends(_guard_event_stream_catch_up)],
    store: Store,
    response: Response,
    from_time: str = Query(
        ...,
        alias="from",
        description="Mốc thời gian bắt đầu (ISO-8601 bắt buộc có múi giờ UTC, from <= to)",
    ),
    to_time: Optional[str] = Query(
        default=None,
        alias="to",
        description="Mốc thời gian kết thúc (UTC; bắt buộc với phân trang lịch sử, tùy chọn khi dùng after)",
    ),
    hostname: Optional[str] = Query(default=None),
    severity: Optional[int] = Query(default=None, ge=0, le=7),
    vendor: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    cursor: Optional[str] = Query(default=None),
    after: Optional[str] = Query(default=None),
) -> Union[EventListResponse, EventCatchUpResponse]:
    """Truy vấn danh sách sự kiện đã chuẩn hóa (`correlation_scope='live'`) theo bộ lọc và con trỏ."""
    if after is not None:
        if not _is_event_stream_enabled():
            raise HTTPException(
                status_code=404,
                detail={"code": "EVENT_STREAM_DISABLED", "message": "Event stream catch-up is disabled"},
            )
        if cursor is not None:
            raise HTTPException(
                status_code=422,
                detail={"code": "CURSOR_CONFLICT", "message": "Cannot combine 'after' and 'cursor'"},
            )
        return catch_up_events(from_time, to_time, hostname, vendor, severity, after, limit)
    if to_time is None:
        raise HTTPException(
            status_code=422,
            detail=[{"loc": ["query", "to"], "msg": "Field required", "type": "missing"}],
        )
    try:
        query = EventListQuery.model_validate(
            {
                "from": from_time,
                "to": to_time,
                "hostname": hostname,
                "severity": severity,
                "vendor": vendor,
                "limit": limit,
                "cursor": cursor,
            }
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_validation_detail(exc)) from None

    after = None
    if query.cursor is not None:
        expected_fh = compute_filter_hash(query)
        try:
            after = decode_event_cursor(query.cursor, expected_filter_hash=expected_fh)
        except CursorFilterMismatchError:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "CURSOR_FILTER_MISMATCH",
                    "message": "Pagination cursor does not match current query filters",
                },
            ) from None
        except ValueError:
            raise HTTPException(
                status_code=422,
                detail={"code": "INVALID_CURSOR", "message": "Invalid pagination cursor"},
            ) from None

    try:
        if after is None and _is_event_stream_enabled() and isinstance(store, EventReadStore):
            result, stream_watermark = store.list_events_with_watermark(query, after=None)
            if stream_watermark is not None:
                normalized_vendor = query.vendor.strip().lower() or None if query.vendor is not None else None
                live_fh = event_stream_store.fingerprint(
                    query.from_time,
                    None,
                    query.hostname,
                    normalized_vendor,
                    query.severity,
                )
                response.headers["X-Stream-Cursor"] = event_stream_store.encode(stream_watermark, live_fh)
            return result
        return store.list_events(query, after=after)
    except EventStoreUnavailable:
        raise _unavailable() from None


@router.get(
    "/{id:uuid}",
    response_model=EventView,
    summary="Lấy chi tiết đúng một sự kiện theo cặp khóa (id, event_timestamp)",
)
def get_event_by_locator(
    id: UUID,
    store: Store,
    event_timestamp: str = Query(
        ...,
        description="Thời điểm xảy ra sự kiện (UTC) khớp cặp locator (id, event_timestamp)",
    ),
    received_at: Optional[str] = Query(
        default=None,
        description="Thời điểm hệ thống nhận (UTC), dùng để phân biệt khi nhiều dòng trùng (id, event_timestamp)",
    ),
) -> EventView:
    """Lấy đúng một sự kiện trong phạm vi `correlation_scope='live'` theo locator."""
    try:
        locator = EventLocatorQuery.model_validate({"event_timestamp": event_timestamp})
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_validation_detail(exc)) from None

    parsed_received_at = None
    if received_at is not None:
        try:
            parsed_received_at = _parse_timezone_aware_datetime(received_at)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=[{"loc": ["query", "received_at"], "msg": str(exc), "type": "value_error"}],
            ) from None

    try:
        event = store.get_event_by_locator(id, locator.event_timestamp, received_at=parsed_received_at)
    except AmbiguousEventLocatorError:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "AMBIGUOUS_EVENT_LOCATOR",
                "message": "Multiple events match (id, event_timestamp); provide received_at",
            },
        ) from None
    except EventStoreUnavailable:
        raise _unavailable() from None

    if event is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "EVENT_NOT_FOUND", "message": "Event not found"},
        )
    return event
