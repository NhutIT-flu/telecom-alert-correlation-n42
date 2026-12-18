"""Read-only TimescaleDB Storage v2 query store for Event Statistics API (N42-39).

Căn cứ:
  - docker/migrations/20261201_n42_storage_v2_fresh.sql
  - docker/migrations/20261213_n42_67_events_query_index.sql
  - app/store/event_read.py (N42-67)
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
from datetime import datetime, timedelta, timezone
import math
from typing import Any, Optional, Protocol

import psycopg2
from psycopg2.extras import RealDictCursor

from app.schemas.statistics_contract import (
    BUCKET_SECONDS,
    SEVERITY_ORDER,
    VALID_NORMALIZED_SEVERITIES,
    AlertStatisticsPoint,
    AlertStatisticsResponse,
    NormalizedSeverity,
    SeverityCounts,
    StatisticsQuery,
    StatisticsSummary,
)
from app.store.event_read import EventStoreUnavailable, _ensure_utc

_RESOLVED_SEVERITY_SQL = """
CASE
    WHEN e.attributes->>'normalized_severity' IN ('CRITICAL', 'MAJOR', 'WARNING', 'INFO', 'DEBUG', 'UNKNOWN')
        THEN e.attributes->>'normalized_severity'
    WHEN e.severity IN (0, 1, 2) THEN 'CRITICAL'
    WHEN e.severity = 3 THEN 'MAJOR'
    WHEN e.severity = 4 THEN 'WARNING'
    WHEN e.severity IN (5, 6) THEN 'INFO'
    WHEN e.severity = 7 THEN 'DEBUG'
    ELSE 'UNKNOWN'
END
""".strip()

_SYSLOG_TO_NORMALIZED: dict[int, NormalizedSeverity] = {
    0: "CRITICAL",
    1: "CRITICAL",
    2: "CRITICAL",
    3: "MAJOR",
    4: "WARNING",
    5: "INFO",
    6: "INFO",
    7: "DEBUG",
}


def resolve_event_severity(attributes: Any, severity: Optional[int]) -> NormalizedSeverity:
    """Ánh xạ mức độ sự kiện theo ưu tiên attributes.normalized_severity rồi fallback cột severity."""
    if isinstance(attributes, Mapping):
        raw_norm = attributes.get("normalized_severity")
        if isinstance(raw_norm, str) and raw_norm in VALID_NORMALIZED_SEVERITIES:
            return raw_norm  # type: ignore[return-value]
    if isinstance(severity, int) and not isinstance(severity, bool):
        return _SYSLOG_TO_NORMALIZED.get(severity, "UNKNOWN")
    return "UNKNOWN"


def build_statistics_response(
    query: StatisticsQuery,
    bucket_counts: Mapping[datetime, Mapping[str, int]],
) -> AlertStatisticsResponse:
    """Điền đầy đủ các bucket trong [from, to) và tổng hợp summary."""
    step_seconds = BUCKET_SECONDS[query.bucket]
    from_utc = query.from_time.astimezone(timezone.utc)
    to_utc = query.to_time.astimezone(timezone.utc)
    bucket_count = math.ceil((to_utc - from_utc).total_seconds() / step_seconds)

    points: list[AlertStatisticsPoint] = []
    summary_totals: dict[str, int] = {sev: 0 for sev in SEVERITY_ORDER}
    grand_total = 0

    for idx in range(bucket_count):
        cursor = from_utc + timedelta(seconds=idx * step_seconds)
        raw_counts = bucket_counts.get(cursor, {})
        counts_dict = {sev: int(raw_counts.get(sev, 0)) for sev in SEVERITY_ORDER}
        bucket_total = sum(counts_dict.values())

        points.append(
            AlertStatisticsPoint(
                timestamp=cursor,
                counts=SeverityCounts(**counts_dict),
                total=bucket_total,
            )
        )
        for sev in SEVERITY_ORDER:
            summary_totals[sev] += counts_dict[sev]
        grand_total += bucket_total

    return AlertStatisticsResponse(
        from_time=from_utc,
        to_time=to_utc,
        bucket=query.bucket,
        points=points,
        summary=StatisticsSummary(**summary_totals, total=grand_total),
    )


class StatisticsReader(Protocol):
    """Giao diện chỉ đọc phục vụ thống kê chuỗi thời gian trên bảng `events`."""

    def get_event_statistics(self, query: StatisticsQuery) -> AlertStatisticsResponse: ...


class StatisticsReadStore:
    """Read-only repository thống kê `public.events` trên TimescaleDB Storage v2."""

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

    def _build_statistics_query(self, query: StatisticsQuery) -> tuple[str, tuple[Any, ...]]:
        step_seconds = BUCKET_SECONDS[query.bucket]
        from_utc = query.from_time.astimezone(timezone.utc)
        to_utc = query.to_time.astimezone(timezone.utc)

        conditions = [
            "e.correlation_scope = 'live'",
            "e.effective_ts >= %s",
            "e.effective_ts < %s",
        ]
        params: list[Any] = [step_seconds, from_utc, from_utc, to_utc]

        if query.hostname is not None:
            conditions.append("e.hostname = %s")
            params.append(query.hostname)

        if query.vendor is not None:
            conditions.append("e.vendor = %s")
            params.append(query.vendor)

        if query.category is not None:
            conditions.append("e.category = %s")
            params.append(query.category)

        where_clause = " AND ".join(conditions)
        outer_where = ""
        if query.severity is not None:
            outer_where = "WHERE sev = %s"
            params.append(query.severity)

        sql = f"""
            WITH filtered AS (
                SELECT
                    date_bin(make_interval(secs => %s), e.effective_ts, %s) AS bucket_ts,
                    {_RESOLVED_SEVERITY_SQL} AS sev
                FROM public.events e
                WHERE {where_clause}
            )
            SELECT
                bucket_ts,
                COUNT(*) FILTER (WHERE sev = 'CRITICAL') AS critical_count,
                COUNT(*) FILTER (WHERE sev = 'MAJOR') AS major_count,
                COUNT(*) FILTER (WHERE sev = 'WARNING') AS warning_count,
                COUNT(*) FILTER (WHERE sev = 'INFO') AS info_count,
                COUNT(*) FILTER (WHERE sev = 'DEBUG') AS debug_count,
                COUNT(*) FILTER (WHERE sev = 'UNKNOWN') AS unknown_count
            FROM filtered
            {outer_where}
            GROUP BY bucket_ts
            ORDER BY bucket_ts ASC
        """
        return sql, tuple(params)

    def get_event_statistics(self, query: StatisticsQuery) -> AlertStatisticsResponse:
        sql, params = self._build_statistics_query(query)
        rows = self._query(sql, params)

        bucket_counts: dict[datetime, dict[str, int]] = {}
        for row in rows:
            bucket_ts = _ensure_utc(row["bucket_ts"])
            bucket_counts[bucket_ts] = {
                "CRITICAL": int(row["critical_count"]),
                "MAJOR": int(row["major_count"]),
                "WARNING": int(row["warning_count"]),
                "INFO": int(row["info_count"]),
                "DEBUG": int(row["debug_count"]),
                "UNKNOWN": int(row["unknown_count"]),
            }

        return build_statistics_response(query, bucket_counts)
