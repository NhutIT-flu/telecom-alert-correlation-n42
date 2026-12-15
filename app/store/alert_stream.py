"""Commit-ordered alert snapshots and resumable stream reads."""

from contextlib import closing
from datetime import datetime

import psycopg2
from psycopg2.extras import RealDictCursor

from app.store.event_read import EventStoreUnavailable
from app.store.event_stream import StreamCursorExpired, decode as decode_sequence, encode as encode_sequence

CURSOR_SCOPE = "alerts:live:v1"


def encode(sequence: int) -> str:
    return encode_sequence(sequence, CURSOR_SCOPE)


def decode(cursor: str) -> int:
    return decode_sequence(cursor, CURSOR_SCOPE)


def read(dsn: str, *, after: int = 0, limit: int = 100, check_expiry: bool = True):
    try:
        with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
            connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
            with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SET LOCAL statement_timeout='3s'")
                cursor.execute(
                    "SELECT publish_sequence,payload FROM alert_stream_outbox"
                    " WHERE correlation_scope='live' AND publish_sequence>%s"
                    " ORDER BY publish_sequence LIMIT %s",
                    (after, limit + 1),
                )
                rows = cursor.fetchall()
                cursor.execute(
                    "SELECT c.last_sequence AS watermark,"
                    " COALESCE((SELECT min(o.publish_sequence) FROM alert_stream_outbox o"
                    " WHERE o.correlation_scope='live'),c.last_sequence+1) AS oldest"
                    " FROM alert_stream_counter c WHERE c.correlation_scope='live'"
                )
                boundary = cursor.fetchone()
                watermark = boundary["watermark"] if boundary else 0
                oldest = boundary["oldest"] if boundary else 1
    except psycopg2.Error:
        raise EventStoreUnavailable() from None
    if check_expiry and after < oldest - 1:
        raise StreamCursorExpired()
    return [(row["payload"], row["publish_sequence"]) for row in rows[:limit]], len(rows) > limit, watermark


def prune(dsn: str, *, before: datetime) -> int:
    try:
        with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
            with connection, connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout='30s'")
                cursor.execute(
                    "WITH first_retained AS ("
                    " SELECT min(publish_sequence) AS sequence FROM alert_stream_outbox"
                    " WHERE correlation_scope='live' AND recorded_at >= %s)"
                    " DELETE FROM alert_stream_outbox WHERE correlation_scope='live'"
                    " AND recorded_at < %s"
                    " AND publish_sequence < COALESCE((SELECT sequence FROM first_retained), 9223372036854775807)",
                    (before, before),
                )
                return cursor.rowcount
    except psycopg2.Error:
        raise EventStoreUnavailable() from None
