"""Lab read API: every raw syslog receipt linked to one normalized event.

An event ``(id, received_at)`` has exactly one creator receipt (``parse_status``
``success``/``partial``) and may have additional receipts that were folded into
it (``reused``). The list endpoint for events intentionally never returns raw
payloads; this opt-in endpoint is the drill-down used after selecting an event.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime
import os
from typing import Any, List, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict
import psycopg2
from psycopg2.extras import RealDictCursor

from app.schemas.event_contract import _parse_timezone_aware_datetime
from app.schemas.rule_read import decode_cursor, encode_cursor

router = APIRouter(prefix="/v1/events", tags=["Events"])


class EventRawView(BaseModel):
    """Một biên nhận raw syslog gắn với sự kiện đã chuẩn hóa."""

    model_config = ConfigDict(extra="forbid")

    raw_id: UUID
    received_at: datetime
    ingest_source: str
    parse_status: str
    parse_error: Optional[str] = None
    is_creator: bool
    source_ip: Optional[str] = None
    auth_method: Optional[str] = None
    payload_encoding: Literal["utf-8", "base64"]
    raw_payload: str
    payload_text: str
    payload_truncated: bool = False
    original_payload_size: Optional[int] = None


class EventRawListResponse(BaseModel):
    """Danh sách raw của một sự kiện, phân trang theo con trỏ (received_at, raw_id) tăng dần."""

    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    event_received_at: datetime
    total: int
    items: List[EventRawView]
    has_more: bool
    next_cursor: Optional[str] = None


class EventRawStoreUnavailable(RuntimeError):
    """Raised when the raw receipt store cannot be read."""


def _dsn() -> str:
    value = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL")
    if not value:
        raise EventRawStoreUnavailable()
    return value


def read_event_raws(
    event_id: UUID,
    received_at: datetime,
    after: Optional[tuple[datetime, UUID]],
    limit: int,
) -> Optional[dict[str, Any]]:
    """Đọc raw của một event trong một snapshot; trả None khi event không tồn tại ở scope live."""
    try:
        with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
            connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
            with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SET LOCAL statement_timeout='3s'")
                cursor.execute(
                    """SELECT creator_raw_id FROM public.events
                       WHERE id=%s::uuid AND received_at=%s AND correlation_scope='live'""",
                    (str(event_id), received_at),
                )
                event = cursor.fetchone()
                if event is None:
                    return None
                locator = (str(event_id), received_at)
                cursor.execute(
                    """SELECT count(*) AS total FROM public.raw_syslogs
                       WHERE event_id=%s::uuid AND event_received_at=%s AND correlation_scope='live'""",
                    locator,
                )
                total = int(cursor.fetchone()["total"])
                boundary = ""
                params: list[Any] = list(locator)
                if after is not None:
                    boundary = " AND (received_at,raw_id)>(%s,%s::uuid)"
                    params.extend([after[0], str(after[1])])
                cursor.execute(
                    """SELECT raw_id,raw_payload,received_at,ingest_source,parse_status,
                              parse_error,source_metadata
                       FROM public.raw_syslogs
                       WHERE event_id=%s::uuid AND event_received_at=%s AND correlation_scope='live'"""
                    + boundary
                    + " ORDER BY received_at ASC,raw_id ASC LIMIT %s",
                    (*params, limit + 1),
                )
                rows = [dict(row) for row in cursor.fetchall()]
                return {"creator_raw_id": event["creator_raw_id"], "total": total, "rows": rows}
    except psycopg2.Error:
        raise EventRawStoreUnavailable() from None


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"code": "EVENT_STORE_UNAVAILABLE", "message": "Event store is unavailable"},
    )


def _payload_text(stored: str, encoding: str) -> str:
    if encoding != "base64":
        return stored
    try:
        return base64.b64decode(stored, validate=True).decode("utf-8", errors="replace")
    except (binascii.Error, ValueError):
        return stored


def _row_to_view(row: Mapping[str, Any], creator_raw_id: Any) -> EventRawView:
    metadata = row.get("source_metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    encoding = "base64" if metadata.get("payload_encoding") == "base64" else "utf-8"
    stored = row.get("raw_payload") or ""
    size = metadata.get("original_payload_size")
    source_ip = metadata.get("source_ip")
    auth_method = metadata.get("auth_method")
    return EventRawView(
        raw_id=row["raw_id"],
        received_at=row["received_at"],
        ingest_source=row["ingest_source"],
        parse_status=row["parse_status"],
        parse_error=row.get("parse_error"),
        is_creator=str(row["raw_id"]) == str(creator_raw_id),
        source_ip=source_ip if isinstance(source_ip, str) else None,
        auth_method=auth_method if isinstance(auth_method, str) else None,
        payload_encoding=encoding,
        raw_payload=stored,
        payload_text=_payload_text(stored, encoding),
        payload_truncated=metadata.get("payload_truncated") is True,
        original_payload_size=size if isinstance(size, int) and not isinstance(size, bool) else None,
    )


@router.get(
    "/{event_id}/raws",
    response_model=EventRawListResponse,
    summary="Lấy toàn bộ raw syslog gắn với một sự kiện theo locator (id, received_at)",
)
def list_event_raws(
    event_id: UUID,
    received_at: str = Query(..., description="Thời điểm hệ thống nhận sự kiện (UTC), thuộc khóa (id, received_at)"),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: Optional[str] = Query(default=None),
) -> EventRawListResponse:
    try:
        event_received_at = _parse_timezone_aware_datetime(received_at)
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_UTC_TIME"}) from None

    scope = f"event-raws:{event_id}:{event_received_at.isoformat()}"
    after = None
    try:
        keys = decode_cursor(cursor, scope, 2)
        if keys is not None:
            after = (_parse_timezone_aware_datetime(keys[0]), UUID(keys[1]))
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_CURSOR"}) from None

    try:
        result = read_event_raws(event_id, event_received_at, after, limit)
    except EventRawStoreUnavailable:
        raise _unavailable() from None
    if result is None:
        raise HTTPException(404, detail={"code": "EVENT_NOT_FOUND", "message": "Event not found"})

    rows = result["rows"]
    page = [_row_to_view(row, result["creator_raw_id"]) for row in rows[:limit]]
    has_more = len(rows) > limit
    next_cursor = (
        encode_cursor(scope, [page[-1].received_at.isoformat(), str(page[-1].raw_id)]) if has_more and page else None
    )
    return EventRawListResponse(
        event_id=event_id,
        event_received_at=event_received_at,
        total=result["total"],
        items=page,
        has_more=has_more,
        next_cursor=next_cursor,
    )
