"""Commit-ordered alert snapshots, filtered stream cursor and catch-up reads (N42-51)."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
from typing import Any, Optional, Union

import psycopg2
from psycopg2.extras import RealDictCursor

from app.store.event_read import EventStoreUnavailable
from app.store.event_stream import (
    StreamCursorExpired,
    decode as decode_sequence,
    encode as encode_sequence,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AlertRemoved:
    """Tín hiệu cho biết alert đã rời khỏi bộ lọc động hiện hành tại `state_version` tương ứng."""

    id: str
    state_version: int

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "state_version": self.state_version}


AlertStreamEntry = Union[dict[str, Any], AlertRemoved]


def _parse_iso_utc(raw: Any) -> Optional[datetime]:
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def matches_dynamic_filters(
    payload: dict[str, Any],
    *,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    signal_status: Optional[str] = None,
    workflow_status: Optional[str] = None,
) -> bool:
    """Kiểm tra snapshot alert có còn khớp các bộ lọc có thể đổi theo vòng đời hay không."""
    if signal_status is not None and payload.get("signal_status") != signal_status:
        return False
    if workflow_status is not None and payload.get("workflow_status") != workflow_status:
        return False
    if start is not None or end is not None:
        last_seen = _parse_iso_utc(payload.get("last_seen"))
        if last_seen is None:
            return False
        if start is not None and last_seen < start:
            return False
        if end is not None and last_seen >= end:
            return False
    return True


def fingerprint(
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    hostname: Optional[str] = None,
    rule_key: Optional[str] = None,
    signal_status: Optional[str] = None,
    workflow_status: Optional[str] = None,
) -> str:
    """Tính dấu vân tay bộ lọc alert để ràng buộc cursor theo đúng phạm vi truy vấn."""
    values = [
        "alerts:live:v1",
        start.isoformat() if start else None,
        end.isoformat() if end else None,
        hostname,
        rule_key,
        signal_status,
        workflow_status,
    ]
    return hashlib.sha256(json.dumps(values).encode("utf-8")).hexdigest()[:16]


def encode(sequence: int, filter_hash: Optional[str] = None) -> str:
    """Mã hóa (publish_sequence, filter_hash) thành cursor alert stream."""
    fh = filter_hash if filter_hash is not None else fingerprint()
    return encode_sequence(sequence, fh)


def decode(cursor: str, filter_hash: Optional[str] = None) -> int:
    """Giải mã và kiểm tra khớp filter_hash cho cursor alert stream."""
    fh = filter_hash if filter_hash is not None else fingerprint()
    return decode_sequence(cursor, fh)


def read(
    dsn: str,
    *,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    hostname: Optional[str] = None,
    rule_key: Optional[str] = None,
    signal_status: Optional[str] = None,
    workflow_status: Optional[str] = None,
    after: int = 0,
    limit: int = 100,
    check_expiry: bool = True,
) -> tuple[list[tuple[AlertStreamEntry, int]], bool, int]:
    """Đọc thay đổi alert đã commit sau `after`: snapshot khớp bộ lọc hoặc tín hiệu `AlertRemoved` khi rời bộ lọc."""
    conditions = ["o.correlation_scope = 'live'", "o.publish_sequence > %s"]
    params: list[Any] = [after]
    for expression, value in (
        ("o.payload->>'hostname' = %s", hostname),
        ("o.payload->>'rule_key' = %s", rule_key),
    ):
        if value is not None:
            conditions.append(expression)
            params.append(value)

    try:
        with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
            connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
            with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SET LOCAL statement_timeout='3s'")
                cursor.execute(
                    "SELECT o.publish_sequence, o.alert_id, o.state_version, o.payload FROM alert_stream_outbox o"
                    " WHERE " + " AND ".join(conditions) + " ORDER BY o.publish_sequence LIMIT %s",
                    (*params, limit + 1),
                )
                rows = cursor.fetchall()
                cursor.execute(
                    "SELECT c.last_sequence AS watermark,"
                    " COALESCE((SELECT min(o.publish_sequence) FROM alert_stream_outbox o"
                    " WHERE o.correlation_scope = 'live'), c.last_sequence + 1) AS oldest"
                    " FROM alert_stream_counter c WHERE c.correlation_scope = 'live'"
                )
                boundary = cursor.fetchone()
                watermark = int(boundary["watermark"]) if boundary else 0
                oldest = int(boundary["oldest"]) if boundary else 1
    except psycopg2.Error:
        raise EventStoreUnavailable() from None
    if check_expiry and (after < oldest - 1 or after > watermark):
        raise StreamCursorExpired()

    entries: list[tuple[AlertStreamEntry, int]] = []
    for row in rows[:limit]:
        payload = row["payload"]
        seq = int(row["publish_sequence"])
        if matches_dynamic_filters(
            payload,
            start=start,
            end=end,
            signal_status=signal_status,
            workflow_status=workflow_status,
        ):
            entries.append((payload, seq))
        else:
            entries.append(
                (
                    AlertRemoved(id=str(row["alert_id"]), state_version=int(row["state_version"])),
                    seq,
                )
            )
    return entries, len(rows) > limit, watermark


ALERT_STREAM_LEASE_SECONDS = 120


def acquire_stream_lease(dsn: str, *, owner_token: str, lease_seconds: int = ALERT_STREAM_LEASE_SECONDS) -> None:
    """Kích hoạt lease ghi outbox cho trigger alert_stream_outbox; fail-fast nếu thiếu schema migration."""
    try:
        with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
            with connection, connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout='3s'")
                cursor.execute(
                    """
                    INSERT INTO public.alert_stream_counter (
                        correlation_scope, last_sequence, enabled, enabled_until, owner_token
                    )
                    VALUES (
                        'live',
                        0,
                        true,
                        clock_timestamp() + make_interval(secs => %s),
                        %s
                    )
                    ON CONFLICT (correlation_scope) DO UPDATE SET
                        enabled = true,
                        enabled_until = clock_timestamp() + make_interval(secs => %s),
                        owner_token = %s;
                    """,
                    (lease_seconds, owner_token, lease_seconds, owner_token),
                )
    except (
        psycopg2.errors.UndefinedTable,
        psycopg2.errors.UndefinedColumn,
        psycopg2.errors.InsufficientPrivilege,
    ) as err:
        raise RuntimeError(
            "Alert stream schema missing or unmigrated; apply docker/migrations/20261215_n42_alert_stream.sql"
        ) from err
    except psycopg2.Error:
        logger.warning("Transient failure acquiring alert_stream_counter lease")


def renew_stream_lease(dsn: str, *, owner_token: str, lease_seconds: int = ALERT_STREAM_LEASE_SECONDS) -> None:
    """Gia hạn lease trigger alert_stream_outbox trong quá trình tiến trình stream đang hoạt động."""
    acquire_stream_lease(dsn, owner_token=owner_token, lease_seconds=lease_seconds)


def release_stream_lease(dsn: str, *, owner_token: str) -> None:
    """Chỉ nhả lease khi chính tiến trình giữ `owner_token` hiện tại dừng sạch."""
    try:
        with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
            with connection, connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout='3s'")
                cursor.execute(
                    """
                    UPDATE public.alert_stream_counter
                    SET enabled = false,
                        enabled_until = NULL,
                        owner_token = NULL
                    WHERE correlation_scope = 'live'
                      AND owner_token = %s;
                    """,
                    (owner_token,),
                )
    except psycopg2.Error:
        logger.warning("Failed to release alert_stream_counter lease cleanly")


def prune(dsn: str, *, before: datetime) -> int:
    """Dọn các locator cũ trong alert_stream_outbox; dữ liệu bảng alerts được giữ nguyên."""
    try:
        with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
            with connection, connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout='30s'")
                cursor.execute(
                    "WITH first_retained AS ("
                    " SELECT min(publish_sequence) AS sequence FROM alert_stream_outbox"
                    " WHERE correlation_scope = 'live' AND recorded_at >= %s)"
                    " DELETE FROM alert_stream_outbox WHERE correlation_scope = 'live'"
                    " AND recorded_at < %s"
                    " AND publish_sequence < COALESCE((SELECT sequence FROM first_retained), 9223372036854775807)",
                    (before, before),
                )
                return int(cursor.rowcount)
    except psycopg2.Error:
        raise EventStoreUnavailable() from None
