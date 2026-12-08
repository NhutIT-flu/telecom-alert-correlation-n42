"""Periodic LinkFlap recovery worker backed by verified coverage status."""

import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from app.services.source_coverage import REORDER_DELAY, CoverageSnapshot, advance_source_cutoff, upstream_receipt_blocks
from app.services.source_coverage import utc_instant
from app.store.coverage import read_coverage_row, stamp_for
from app.store.postgres_correlation import PostgresCorrelationStore

logger = logging.getLogger(__name__)


class PostgresCoverageReader:
    def __init__(self, connection: Any, *, scope: str, component: str, heartbeat_seconds: int = 3) -> None:
        if component == "correlation" or type(heartbeat_seconds) is not int or heartbeat_seconds <= 0:
            raise ValueError("upstream component and positive heartbeat age required")
        self.connection = connection
        self.scope = scope
        self.component = component
        self.heartbeat_seconds = heartbeat_seconds

    def read(self, now_utc: datetime) -> CoverageSnapshot:
        if now_utc.utcoffset() != timedelta(0):
            raise ValueError("coverage clock must be UTC")
        with self.connection, self.connection.cursor() as cursor:
            row = read_coverage_row(cursor, self.component, self.scope)
        heartbeat, started, status, details, _ = row if row is not None else (None, None, None, {}, 0)
        safe = utc_instant(details.get("safe_received_through"))
        safe_since = utc_instant(details.get("safe_since"))
        floor = utc_instant(details.get("safe_since_floor"))
        gap = utc_instant(details.get("gap_observed_at"))
        inconsistent = (
            status != "running"
            or ("gap_pending" in details and type(details["gap_pending"]) is not bool)
            or ("safe_since_floor" in details and floor is None)
            or (floor is not None and (safe_since is None or safe_since < floor))
            or (details.get("gap_observed_at") is not None and (gap is None or safe_since is None or safe_since < gap))
        )
        fresh = (
            started is not None
            and safe_since is not None
            and started <= safe_since <= now_utc
            and heartbeat is not None
            and timedelta(0) <= now_utc - heartbeat <= timedelta(seconds=self.heartbeat_seconds)
        )
        return CoverageSnapshot(
            now_utc=now_utc,
            safe_received_through=safe,
            heartbeat_fresh=fresh,
            backlog_at_or_before_cutoff=details.get("backlog_at_or_before_cutoff") is not False,
            unresolved_gap=details.get("unresolved_gap") is not False
            or details.get("gap_pending") is True
            or inconsistent,
            clock_verified=details.get("clock_verified") is True,
            clock_margin_ms=details.get("clock_margin_ms"),
            safe_since=safe_since,
            gap_epoch=details.get("gap_epoch", 0),
            upstream_inflight=upstream_receipt_blocks(details.get("inflight"), now_utc - REORDER_DELAY),
            stamp=stamp_for(self.scope, self.component, row) if row else None,
        )


class RecoveryTimer:
    def __init__(self, store: PostgresCorrelationStore, coverage: PostgresCoverageReader) -> None:
        self.store = store
        self.coverage = coverage
        self.previous_cutoff: datetime | None = None

    def run_once(self, now_utc: datetime | None = None) -> int:
        now = now_utc or datetime.now(timezone.utc)
        decision = advance_source_cutoff(self.coverage.read(now), self.previous_cutoff)
        if decision.timer_allowed:
            self.previous_cutoff = decision.source_cutoff
        return self.store.recover_due_alerts(decision)

    def run_forever(self, *, poll_seconds: float = 1.0) -> None:
        if poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        while True:
            count = self.run_once()
            if count:
                logger.info("recovered %s LinkFlap alerts", count)
            time.sleep(poll_seconds)


def main() -> None:
    import psycopg2

    dsn = os.environ["N42_DATABASE_DSN"]
    scope = os.environ.get("N42_CORRELATION_SCOPE", "live")
    component = os.environ["N42_COVERAGE_COMPONENT"]
    poll_seconds = float(os.environ.get("N42_RECOVERY_POLL_SECONDS", "1"))
    logging.basicConfig(level=logging.INFO)
    with psycopg2.connect(dsn) as connection:
        store = PostgresCorrelationStore(
            connection, scope=scope, owner_instance_id=f"recovery-{uuid4()}", owner_lock_key=38
        )
        store.acquire_owner()
        RecoveryTimer(store, PostgresCoverageReader(connection, scope=scope, component=component)).run_forever(
            poll_seconds=poll_seconds
        )


if __name__ == "__main__":
    main()
