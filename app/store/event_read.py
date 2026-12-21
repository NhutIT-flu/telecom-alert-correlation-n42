"""Read-only TimescaleDB Storage v2 query store for Event API (N42-67).

Căn cứ:
  - docs/N42-62_DESIGN.md
  - docs/openapi-v1.yaml
  - docker/migrations/20261201_n42_storage_v2_fresh.sql
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Optional, Protocol
from uuid import UUID

import psycopg2
from psycopg2.extras import RealDictCursor

from app.schemas.event_contract import (
    SEVERITY_LABELS,
    EventListQuery,
    EventListResponse,
    EventView,
    _parse_timezone_aware_datetime,
)

_EVENT_SELECT_COLUMNS = """
    e.id,
    e.received_at,
    e.event_time,
    e.effective_ts,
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
    e.attributes,
    e.source_metadata
"""


class EventStoreUnavailable(RuntimeError):
    """Raised when the TimescaleDB event store is unreachable or fails."""


class CursorFilterMismatchError(ValueError):
    """Raised when a pagination cursor does not match the active query filters."""


class AmbiguousEventLocatorError(RuntimeError):
    """Raised when (id, event_timestamp) matches multiple rows differing by received_at."""


@dataclass(frozen=True)
class EventKeysetCursor:
    """Storage v2 keyset cursor bound to (effective_ts, received_at, id) and active filters."""

    effective_ts: datetime
    received_at: datetime
    event_id: UUID
    filter_hash: str


def compute_filter_hash(query: EventListQuery) -> str:
    """Compute a deterministic fingerprint for the active list query filters."""
    canonical = {
        "from": query.from_time.astimezone(timezone.utc).isoformat(),
        "to": query.to_time.astimezone(timezone.utc).isoformat(),
        "hostname": query.hostname,
        "severity": query.severity,
        "vendor": query.vendor,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def encode_event_cursor(
    effective_ts: datetime,
    received_at: datetime,
    event_id: UUID,
    filter_hash: str,
) -> str:
    """Encode Storage v2 keyset (effective_ts, received_at, id) and filter fingerprint."""
    if effective_ts.tzinfo is None or received_at.tzinfo is None:
        raise ValueError("Cursor timestamps must be timezone-aware")
    payload = json.dumps(
        {
            "ts": effective_ts.astimezone(timezone.utc).isoformat(),
            "rec": received_at.astimezone(timezone.utc).isoformat(),
            "id": str(event_id),
            "fh": filter_hash,
        },
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def decode_event_cursor(cursor_str: str, *, expected_filter_hash: str) -> EventKeysetCursor:
    """Decode and validate a Storage v2 pagination cursor against the active filters."""
    try:
        raw = base64.urlsafe_b64decode(cursor_str.encode("ascii")).decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Cursor payload must be an object")
        effective_ts = _parse_timezone_aware_datetime(data["ts"])
        received_at = _parse_timezone_aware_datetime(data["rec"])
        event_id = UUID(data["id"])
        filter_hash = data["fh"]
        if not isinstance(filter_hash, str) or not filter_hash:
            raise ValueError("Missing filter hash")
    except Exception as exc:
        raise ValueError(f"Invalid pagination cursor: {cursor_str}") from exc

    if filter_hash != expected_filter_hash:
        raise CursorFilterMismatchError("Pagination cursor does not match current query filters")

    return EventKeysetCursor(
        effective_ts=effective_ts,
        received_at=received_at,
        event_id=event_id,
        filter_hash=filter_hash,
    )


class EventReader(Protocol):
    """Protocol for event query stores (real DB or test double)."""

    def list_events(
        self,
        query: EventListQuery,
        after: Optional[EventKeysetCursor] = None,
    ) -> EventListResponse: ...

    def get_event_by_locator(
        self,
        event_id: UUID,
        event_timestamp: datetime,
        received_at: Optional[datetime] = None,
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
    if event_time is not None:
        effective_ts = _ensure_utc(event_time)
    else:
        effective_ts = received_at

    attrs_raw = row.get("attributes")
    attrs: Mapping[str, Any] = attrs_raw if isinstance(attrs_raw, Mapping) else {}
    metadata = row.get("source_metadata")
    details = metadata.get("parser_details", {}) if isinstance(metadata, Mapping) else {}
    if not isinstance(details, Mapping):
        details = {}

    severity = row.get("severity")
    vendor_severity = attrs.get("vendor_severity", details.get("vendor_severity"))
    if not isinstance(vendor_severity, int) or isinstance(vendor_severity, bool) or not (0 <= vendor_severity <= 7):
        vendor_severity = None

    interface_val = attrs.get("interface_name", attrs.get("interface"))
    interface = interface_val.strip() if isinstance(interface_val, str) and interface_val.strip() else None

    state_val = attrs.get("interface_state", attrs.get("state"))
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

    def _build_list_query(
        self,
        query: EventListQuery,
        after: Optional[EventKeysetCursor] = None,
    ) -> tuple[str, tuple[Any, ...]]:
        conditions = [
            "e.correlation_scope = 'live'",
            "e.effective_ts >= %s",
            "e.effective_ts < %s",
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
            conditions.append("(e.effective_ts, e.received_at, e.id) < (%s, %s, %s::uuid)")
            params.extend([after.effective_ts, after.received_at, str(after.event_id)])

        where_clause = " AND ".join(conditions)
        sql = f"""
            SELECT {_EVENT_SELECT_COLUMNS}
            FROM public.events e
            WHERE {where_clause}
            ORDER BY e.effective_ts DESC, e.received_at DESC, e.id DESC
            LIMIT %s
        """
        params.append(query.limit + 1)
        return sql, tuple(params)

    def _query_with_watermark(
        self, statement: str, params: tuple[Any, ...]
    ) -> tuple[list[dict[str, Any]], Optional[int]]:
        try:
            with closing(psycopg2.connect(self.dsn, connect_timeout=3)) as connection:
                connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
                with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute("SET LOCAL statement_timeout='3s'")
                    cursor.execute(statement, params)
                    rows = [dict(row) for row in cursor.fetchall()]
                    cursor.execute("""
                        SELECT CASE
                            WHEN to_regclass('public.event_stream_counter') IS NULL THEN NULL
                            ELSE (
                                SELECT c.last_sequence
                                FROM public.event_stream_counter c
                                WHERE c.correlation_scope = 'live'
                            )
                        END AS watermark
                        """)
                    boundary = cursor.fetchone()
                    watermark = (
                        int(boundary["watermark"]) if boundary and boundary.get("watermark") is not None else None
                    )
                    return rows, watermark
        except psycopg2.Error:
            raise EventStoreUnavailable() from None

    def _build_list_response(self, query: EventListQuery, rows: list[dict[str, Any]]) -> EventListResponse:
        has_more = len(rows) > query.limit
        page_rows = rows[: query.limit]
        items = [_row_to_event_view(row) for row in page_rows]
        filter_hash = compute_filter_hash(query)
        next_cursor = (
            encode_event_cursor(
                items[-1].event_timestamp,
                items[-1].received_at,
                items[-1].id,
                filter_hash,
            )
            if has_more and items
            else None
        )

        return EventListResponse(
            items=items,
            next_cursor=next_cursor,
            has_more=has_more,
            total_matched=None,
        )

    def list_events(
        self,
        query: EventListQuery,
        after: Optional[EventKeysetCursor] = None,
    ) -> EventListResponse:
        sql, params = self._build_list_query(query, after=after)
        rows = self._query(sql, params)
        return self._build_list_response(query, rows)

    def list_events_with_watermark(
        self,
        query: EventListQuery,
        after: Optional[EventKeysetCursor] = None,
    ) -> tuple[EventListResponse, Optional[int]]:
        """Đọc danh sách event kèm watermark outbox trong cùng snapshot REPEATABLE READ."""
        sql, params = self._build_list_query(query, after=after)
        rows, watermark = self._query_with_watermark(sql, params)
        return self._build_list_response(query, rows), watermark

    def get_event_by_locator(
        self,
        event_id: UUID,
        event_timestamp: datetime,
        received_at: Optional[datetime] = None,
    ) -> Optional[EventView]:
        if received_at is not None:
            sql = f"""
                SELECT {_EVENT_SELECT_COLUMNS}
                FROM public.events e
                WHERE e.id = %s::uuid
                  AND e.received_at = %s
                  AND e.effective_ts = %s
                  AND e.correlation_scope = 'live'
                LIMIT 1
            """
            rows = self._query(sql, (str(event_id), received_at, event_timestamp))
            return _row_to_event_view(rows[0]) if rows else None

        sql = f"""
            SELECT {_EVENT_SELECT_COLUMNS}
            FROM public.events e
            WHERE e.id = %s::uuid
              AND e.effective_ts = %s
              AND e.correlation_scope = 'live'
            ORDER BY e.received_at DESC
            LIMIT 2
        """
        rows = self._query(sql, (str(event_id), event_timestamp))
        if len(rows) > 1:
            raise AmbiguousEventLocatorError(
                "Multiple events share (id, event_timestamp); provide received_at to disambiguate"
            )
        return _row_to_event_view(rows[0]) if rows else None
