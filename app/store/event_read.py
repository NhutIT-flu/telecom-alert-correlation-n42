"""Read-only TimescaleDB Storage v2 query store for Event API (N42-67).

Căn cứ:
  - docs/N42-62_DESIGN.md
  - docs/openapi-v1.yaml
  - docker/migrations/20261201_n42_storage_v2_fresh.sql
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Optional, Protocol
from uuid import UUID

import psycopg2
from psycopg2.extras import RealDictCursor

from app.schemas.event_contract import (
    SEVERITY_LABELS,
    EventListQuery,
    EventListResponse,
    EventView,
    encode_cursor,
)

_EVENT_SELECT_COLUMNS = """
    e.id,
    e.received_at,
    e.event_time,
    COALESCE(e.event_time, e.received_at) AS effective_ts,
    e.time_status,
    e.normalization_status,
    e.source_ip,
    e.hostname,
    e.facility,
    e.severity,
    e.vendor,
    e.program,
    e.mnemonic,
    e.category,
    e.message,
    e.attributes
"""


class EventStoreUnavailable(RuntimeError):
    """Raised when the TimescaleDB event store is unreachable or fails."""


class EventReader(Protocol):
    """Protocol for event query stores (real DB or test double)."""

    def list_events(
        self,
        query: EventListQuery,
        after: Optional[tuple[datetime, UUID]] = None,
    ) -> EventListResponse: ...

    def get_event_by_locator(
        self,
        event_id: UUID,
        event_timestamp: datetime,
    ) -> Optional[EventView]: ...


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _resolve_timestamp_origin(time_status: Optional[str], event_time: Optional[datetime]) -> str:
    if event_time is None or time_status == "unknown":
        return "RECEIVED_FALLBACK"
    if time_status == "inferred":
        return "INFERRED"
    return "PARSED"


def _resolve_parse_status(normalization_status: Optional[str], attrs: Mapping[str, Any]) -> str:
    raw_parse_status = attrs.get("parse_status")
    if isinstance(raw_parse_status, str) and raw_parse_status.strip():
        return raw_parse_status.strip()
    if normalization_status == "partial":
        return "partial"
    return "parsed"


def _row_to_event_view(row: Mapping[str, Any]) -> EventView:
    """Ánh xạ một dòng từ bảng `public.events` (Storage v2) sang DTO `EventView` (N42-62).

    Tuyệt đối không đọc hoặc trả về `raw_payload`.
    """
    received_at = _ensure_utc(row["received_at"])
    event_time = row.get("event_time")
    effective_ts = _ensure_utc(row["effective_ts"]) if row.get("effective_ts") is not None else received_at
    if event_time is not None:
        effective_ts = _ensure_utc(event_time)
    else:
        effective_ts = received_at

    attrs_raw = row.get("attributes")
    attrs: Mapping[str, Any] = attrs_raw if isinstance(attrs_raw, Mapping) else {}

    severity = row.get("severity")
    vendor_severity = attrs.get("vendor_severity")
    if not isinstance(vendor_severity, int) or isinstance(vendor_severity, bool) or not (0 <= vendor_severity <= 7):
        vendor_severity = None

    interface_val = attrs.get("interface")
    interface = interface_val.strip() if isinstance(interface_val, str) and interface_val.strip() else None

    state_val = attrs.get("state")
    state = state_val if state_val in ("UP", "DOWN") else None

    return EventView(
        id=row["id"] if isinstance(row["id"], UUID) else UUID(str(row["id"])),
        event_timestamp=effective_ts,
        received_at=received_at,
        source_ip=row.get("source_ip") or "",
        hostname=row.get("hostname") or "",
        facility=row.get("facility"),
        severity=severity,
        vendor_severity=vendor_severity,
        timestamp_origin=_resolve_timestamp_origin(row.get("time_status"), event_time),
        interface=interface,
        state=state,
        severity_label=SEVERITY_LABELS.get(severity, "UNKNOWN") if severity is not None else "UNKNOWN",
        vendor=row.get("vendor") or "unknown",
        program=row.get("program"),
        mnemonic=row.get("mnemonic"),
        category=row.get("category") or "unknown",
        message=row.get("message") or "",
        parse_status=_resolve_parse_status(row.get("normalization_status"), attrs),
    )


class EventReadStore:
    """Read-only repository truy vấn `public.events` trên TimescaleDB Storage v2."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def _query(self, statement: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        try:
            with closing(psycopg2.connect(self.dsn, connect_timeout=3)) as connection:
                connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
                with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute("SET LOCAL statement_timeout='3s'")
                    cursor.execute(statement, params)
                    return [dict(row) for row in cursor.fetchall()]
        except psycopg2.Error:
            raise EventStoreUnavailable() from None

    def list_events(
        self,
        query: EventListQuery,
        after: Optional[tuple[datetime, UUID]] = None,
    ) -> EventListResponse:
        conditions = [
            "e.correlation_scope = 'live'",
            "COALESCE(e.event_time, e.received_at) >= %s",
            "COALESCE(e.event_time, e.received_at) <= %s",
        ]
        params: list[Any] = [query.from_time, query.to_time]

        if query.hostname is not None:
            conditions.append("e.hostname = %s")
            params.append(query.hostname)

        if query.severity is not None:
            conditions.append("e.severity = %s")
            params.append(query.severity)

        if query.vendor is not None:
            conditions.append("e.vendor = %s")
            params.append(query.vendor)

        if after is not None:
            cursor_ts, cursor_id = after
            conditions.append("(COALESCE(e.event_time, e.received_at), e.id) < (%s, %s::uuid)")
            params.extend([cursor_ts, str(cursor_id)])

        where_clause = " AND ".join(conditions)
        sql = f"""
            SELECT {_EVENT_SELECT_COLUMNS}
            FROM public.events e
            WHERE {where_clause}
            ORDER BY COALESCE(e.event_time, e.received_at) DESC, e.id DESC
            LIMIT %s
        """
        params.append(query.limit + 1)

        rows = self._query(sql, tuple(params))
        has_more = len(rows) > query.limit
        page_rows = rows[: query.limit]
        items = [_row_to_event_view(row) for row in page_rows]
        next_cursor = encode_cursor(items[-1].event_timestamp, items[-1].id) if has_more and items else None

        return EventListResponse(
            items=items,
            next_cursor=next_cursor,
            has_more=has_more,
            total_matched=None,
        )

    def get_event_by_locator(
        self,
        event_id: UUID,
        event_timestamp: datetime,
    ) -> Optional[EventView]:
        sql = f"""
            SELECT {_EVENT_SELECT_COLUMNS}
            FROM public.events e
            WHERE e.id = %s::uuid
              AND COALESCE(e.event_time, e.received_at) = %s
              AND e.correlation_scope = 'live'
            LIMIT 1
        """
        rows = self._query(sql, (str(event_id), event_timestamp))
        if not rows:
            return None
        return _row_to_event_view(rows[0])

