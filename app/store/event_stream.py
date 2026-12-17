"""Durable, commit-ordered event stream cursor, outbox writer and catch-up reads (N42-51)."""

from __future__ import annotations

import base64
import binascii
from contextlib import closing
from datetime import datetime
import hashlib
import json
from typing import Any, Optional, Sequence
from uuid import UUID

import psycopg2
from psycopg2.extras import RealDictCursor, execute_values

from app.schemas.event_contract import EventView
from app.store.event_read import _EVENT_SELECT_COLUMNS, EventStoreUnavailable, _row_to_event_view

MAX_BIGINT = 9223372036854775807


class StreamCursorExpired(Exception):
    """Con trỏ stream nằm trước phần outbox còn lưu giữ."""


def fingerprint(
    start: datetime,
    end: Optional[datetime],
    hostname: Optional[str],
    vendor: Optional[str],
    severity: Optional[int],
) -> str:
    """Tính dấu vân tay bộ lọc để ràng buộc cursor đúng phạm vi truy vấn."""
    values = [start.isoformat(), end.isoformat() if end else None, hostname, vendor, severity]
    return hashlib.sha256(json.dumps(values).encode("utf-8")).hexdigest()[:16]


def encode(sequence: int, filter_hash: str) -> str:
    """Mã hóa (publish_sequence, filter_hash) thành cursor URL-safe Base64."""
    value = json.dumps([sequence, filter_hash], separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def decode(value: str, filter_hash: str) -> int:
    """Giải mã cursor stream và xác thực khớp filter_hash hiện hành."""
    try:
        if not value or len(value) > 256:
            raise ValueError()
        padded = value + "=" * (-len(value) % 4)
        data = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if (
            not isinstance(data, list)
            or len(data) != 2
            or data[1] != filter_hash
            or type(data[0]) is not int
            or data[0] < 0
            or data[0] > MAX_BIGINT
        ):
            raise ValueError()
        return data[0]
    except (ValueError, TypeError, UnicodeError, binascii.Error):
        raise ValueError("invalid stream cursor") from None


def record_outbox_events(cursor: Any, locators: Sequence[tuple[UUID, datetime]]) -> int:
    """Ghi locator các event vừa commit ở scope 'live' vào event_stream_outbox trong cùng transaction."""
    unique_locators = list(dict.fromkeys(locators))
    if not unique_locators:
        return 0
    cursor.execute("""
        SELECT last_sequence
        FROM public.event_stream_counter
        WHERE correlation_scope = 'live'
        FOR UPDATE;
        """)
    row = cursor.fetchone()
    if row is None:
        return 0
    current_sequence = int(row["last_sequence"] if isinstance(row, dict) else row[0])

    # Bỏ qua các locator đã tồn tại trong outbox để không làm nhảy cóc last_sequence khi retry.
    cursor.execute(
        """
        SELECT e.event_id::text, e.event_received_at
        FROM public.event_stream_outbox e
        WHERE e.correlation_scope = 'live'
          AND (e.event_id, e.event_received_at) IN %s;
        """,
        (tuple((str(event_id), received_at) for event_id, received_at in unique_locators),),
    )
    existing = {
        (
            str(existing_row["event_id"] if isinstance(existing_row, dict) else existing_row[0]),
            existing_row["event_received_at"] if isinstance(existing_row, dict) else existing_row[1],
        )
        for existing_row in cursor.fetchall()
    }
    new_locators = [
        (event_id, received_at)
        for event_id, received_at in unique_locators
        if (str(event_id), received_at) not in existing
    ]
    if not new_locators:
        return 0

    outbox_rows = [
        (current_sequence + offset, str(event_id), received_at, "live")
        for offset, (event_id, received_at) in enumerate(new_locators, start=1)
    ]
    execute_values(
        cursor,
        """
        INSERT INTO public.event_stream_outbox (publish_sequence, event_id, event_received_at, correlation_scope)
        VALUES %s
        ON CONFLICT (event_id, event_received_at, correlation_scope) DO NOTHING;
        """,
        outbox_rows,
        template="(%s, %s::uuid, %s, %s)",
    )
    cursor.execute(
        """
        UPDATE public.event_stream_counter
        SET last_sequence = %s
        WHERE correlation_scope = 'live';
        """,
        (current_sequence + len(outbox_rows),),
    )
    return len(outbox_rows)


def read(
    dsn: str,
    *,
    start: datetime,
    end: Optional[datetime] = None,
    hostname: Optional[str] = None,
    vendor: Optional[str] = None,
    severity: Optional[int] = None,
    after: int = 0,
    limit: int = 100,
    check_expiry: bool = True,
) -> tuple[list[tuple[EventView, int]], bool, int]:
    """Đọc các event đã commit sau `after` theo thứ tự publish_sequence tăng dần."""
    conditions = ["o.publish_sequence > %s", "e.effective_ts >= %s"]
    params: list[Any] = [after, start]
    for expression, value in (
        ("e.effective_ts <= %s", end),
        ("e.hostname = %s", hostname),
        ("e.vendor = %s", vendor),
        ("e.severity = %s", severity),
    ):
        if value is not None:
            conditions.append(expression)
            params.append(value)
    try:
        with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
            # Đọc nhất quán outbox + watermark trong cùng snapshot REPEATABLE READ.
            connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
            with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SET LOCAL statement_timeout='3s'")
                cursor.execute(
                    "SELECT o.publish_sequence, "
                    + _EVENT_SELECT_COLUMNS
                    + " FROM event_stream_outbox o JOIN events e ON e.id = o.event_id"
                    " AND e.received_at = o.event_received_at"
                    " AND e.correlation_scope = o.correlation_scope"
                    " WHERE o.correlation_scope = 'live' AND "
                    + " AND ".join(conditions)
                    + " ORDER BY o.publish_sequence LIMIT %s",
                    (*params, limit + 1),
                )
                rows = cursor.fetchall()
                cursor.execute(
                    "SELECT c.last_sequence AS watermark,"
                    " COALESCE((SELECT min(o.publish_sequence) FROM event_stream_outbox o"
                    " WHERE o.correlation_scope = 'live'), c.last_sequence + 1) AS oldest"
                    " FROM event_stream_counter c WHERE c.correlation_scope = 'live'"
                )
                boundary = cursor.fetchone()
                watermark = int(boundary["watermark"]) if boundary else 0
                oldest = int(boundary["oldest"]) if boundary else 1
    except psycopg2.Error:
        raise EventStoreUnavailable() from None
    if check_expiry and (after < oldest - 1 or after > watermark):
        raise StreamCursorExpired()
    page = rows[:limit]
    return [(_row_to_event_view(row), int(row["publish_sequence"])) for row in page], len(rows) > limit, watermark


def prune(dsn: str, *, before: datetime) -> int:
    """Dọn các locator cũ trong event_stream_outbox; dữ liệu bảng events được giữ nguyên."""
    try:
        with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
            with connection, connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout='30s'")
                cursor.execute(
                    "WITH first_retained AS ("
                    " SELECT min(publish_sequence) AS sequence FROM event_stream_outbox"
                    " WHERE correlation_scope = 'live' AND recorded_at >= %s)"
                    " DELETE FROM event_stream_outbox WHERE correlation_scope = 'live'"
                    " AND recorded_at < %s"
                    " AND publish_sequence < COALESCE((SELECT sequence FROM first_retained), 9223372036854775807)",
                    (before, before),
                )
                return int(cursor.rowcount)
    except psycopg2.Error:
        raise EventStoreUnavailable() from None
