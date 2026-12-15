"""Durable, commit-ordered event stream cursor and catch-up reads."""

import base64
import binascii
from contextlib import closing
import hashlib
import json
from datetime import datetime

import psycopg2
from psycopg2.extras import RealDictCursor

from app.store.event_read import _EVENT_SELECT_COLUMNS, _row_to_event_view, EventStoreUnavailable


class StreamCursorExpired(Exception):
    """The requested sequence has already been removed from the outbox."""


def fingerprint(start, end, hostname, vendor, severity):
    values = [start.isoformat(), end.isoformat() if end else None, hostname, vendor, severity]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()[:16]


def encode(sequence, filter_hash):
    value = json.dumps([sequence, filter_hash], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def decode(value, filter_hash):
    try:
        if not value or len(value) > 256:
            raise ValueError()
        data = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
        if (
            not isinstance(data, list)
            or len(data) != 2
            or data[1] != filter_hash
            or type(data[0]) is not int
            or data[0] < 0
        ):
            raise ValueError()
        return data[0]
    except (ValueError, TypeError, UnicodeError, binascii.Error):
        raise ValueError("invalid stream cursor") from None


def read(dsn, *, start, end=None, hostname=None, vendor=None, severity=None, after=0, limit=100, check_expiry=True):
    conditions = ["o.publish_sequence>%s", "e.effective_ts>=%s"]
    params = [after, start]
    for expression, value in (
        ("e.effective_ts<=%s", end),
        ("e.hostname=%s", hostname),
        ("e.vendor=%s", vendor),
        ("e.severity=%s", severity),
    ):
        if value is not None:
            conditions.append(expression)
            params.append(value)
    try:
        with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
            # Both SELECTs must see the same committed outbox snapshot.
            connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
            with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SET LOCAL statement_timeout='3s'")
                cursor.execute(
                    "SELECT o.publish_sequence,"
                    + _EVENT_SELECT_COLUMNS
                    + " FROM event_stream_outbox o JOIN events e ON e.id=o.event_id"
                    " AND e.received_at=o.event_received_at"
                    " AND e.correlation_scope=o.correlation_scope"
                    " WHERE o.correlation_scope='live' AND "
                    + " AND ".join(conditions)
                    + " ORDER BY o.publish_sequence LIMIT %s",
                    (*params, limit + 1),
                )
                rows = cursor.fetchall()
                cursor.execute(
                    "SELECT c.last_sequence AS watermark,"
                    " COALESCE((SELECT min(o.publish_sequence) FROM event_stream_outbox o"
                    " WHERE o.correlation_scope='live'), c.last_sequence+1) AS oldest"
                    " FROM event_stream_counter c WHERE c.correlation_scope='live'"
                )
                boundary = cursor.fetchone()
                watermark = boundary["watermark"] if boundary else 0
                oldest = boundary["oldest"] if boundary else 1
    except psycopg2.Error:
        raise EventStoreUnavailable() from None
    if check_expiry and after < oldest - 1:
        raise StreamCursorExpired()
    page = rows[:limit]
    return [(_row_to_event_view(row), row["publish_sequence"]) for row in page], len(rows) > limit, watermark


def prune(dsn, *, before: datetime):
    """Remove old live outbox locators; the event rows remain intact."""
    try:
        with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
            with connection, connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout='30s'")
                cursor.execute(
                    "WITH first_retained AS ("
                    " SELECT min(publish_sequence) AS sequence FROM event_stream_outbox"
                    " WHERE correlation_scope='live' AND recorded_at >= %s)"
                    " DELETE FROM event_stream_outbox WHERE correlation_scope='live'"
                    " AND recorded_at < %s"
                    " AND publish_sequence < COALESCE((SELECT sequence FROM first_retained), 9223372036854775807)",
                    (before, before),
                )
                return cursor.rowcount
    except psycopg2.Error:
        raise EventStoreUnavailable() from None
