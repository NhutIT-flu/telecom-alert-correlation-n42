"""Poll durable finalized events for the enabled LinkFlap rule revision."""

import logging
import os
import signal
import time
from datetime import datetime, timezone
from uuid import uuid4

from app.services.cleanup_manager import CacheCapacityExceeded
from app.services.source_coverage import advance_source_cutoff
from app.store.postgres_correlation import PostgresCorrelationStore
from app.workers.correlation import CorrelationWorker
from app.workers.correlation_batch import BatchExecutor
from app.workers.recovery_timer import PostgresCoverageReader

logger = logging.getLogger(__name__)


class CorrelationPoller:
    def __init__(
        self, store: PostgresCorrelationStore, coverage: PostgresCoverageReader, *, batch_max_events: int = 500
    ) -> None:
        if type(batch_max_events) is not int or not 1 <= batch_max_events <= 500:
            raise ValueError("batch_max_events must be between 1 and 500")
        self.store = store
        self.coverage = coverage
        self.batch_max_events = batch_max_events
        self.worker = CorrelationWorker(store)
        self.batch = BatchExecutor(store, self.worker)
        self.stop_requested = False
        self.shutdown_deadline = None
        self.previous_cutoff: datetime | None = None

    def request_stop(self, *, grace_seconds=30):
        if not self.stop_requested:
            self.stop_requested = True
            self.shutdown_deadline = time.monotonic() + grace_seconds

    def run_once(self, now_utc: datetime | None = None) -> int:
        if self.stop_requested:
            return 0
        self.batch.repository.existing()  # failed/ownership barriers precede pending work
        now = now_utc or datetime.now(timezone.utc)
        snapshot = self.coverage.read(now)
        decision = advance_source_cutoff(snapshot, self.previous_cutoff)
        if not decision.timer_allowed or decision.source_cutoff is None:
            return 0
        self.previous_cutoff = decision.source_cutoff
        registry = self.store.load_rule_registry()

        def fresh_decision():
            current_now = now_utc if now_utc is not None else datetime.now(timezone.utc)
            return advance_source_cutoff(self.coverage.read(current_now), self.previous_cutoff)

        try:
            for _ in range(min(16, self.batch_max_events)):
                processed = self.batch.run(
                    registry,
                    decision,
                    snapshot.clock_verified,
                    limit=self.batch_max_events,
                    fresh_decision=fresh_decision,
                    should_abort=lambda: self.shutdown_deadline is not None
                    and time.monotonic() >= self.shutdown_deadline,
                    stop_retry=lambda: self.stop_requested,
                )
                if not self.batch.last_deferred:
                    if processed == 0:
                        self._recover_timers(fresh_decision())
                    return processed
            self._recover_timers(fresh_decision())
            return 0
        except CacheCapacityExceeded:
            logger.warning("correlation cache capacity blocked; all unclaimed input remains pending")
            self._recover_timers(fresh_decision())
            return 0

    def _recover_timers(self, decision):
        # Idle/backpressured input must not starve timers. An inflight receipt or
        # pending event at/before a deadline still blocks the separate timer unit.
        touched = set()
        self.store.recover_due_alerts(decision, touched=touched)
        if touched:
            cache = self.worker.cache.copy()
            for group in touched & cache.keys():
                cache[group] = self.store.load_checkpoint(group)
            self.worker.cache = cache

    def run_forever(self, *, poll_seconds: float = 0.2) -> None:
        if poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        while not self.stop_requested:
            count = self.run_once()
            if count:
                logger.info("processed %s correlation events", count)
                continue
            time.sleep(poll_seconds)
        self.batch.repository.stopped()


def main() -> None:
    import psycopg2

    dsn = os.environ["N42_DATABASE_DSN"]
    scope = os.environ.get("N42_CORRELATION_SCOPE", "live")
    component = os.environ["N42_COVERAGE_COMPONENT"]
    poll_seconds = float(os.environ.get("N42_CORRELATION_POLL_SECONDS", "0.2"))
    logging.basicConfig(level=logging.INFO)
    with psycopg2.connect(dsn) as connection:
        store = PostgresCorrelationStore(connection, scope=scope, owner_instance_id=f"correlation-{uuid4()}")
        store.acquire_owner()
        store.load_rule_registry()
        poller = CorrelationPoller(store, PostgresCoverageReader(connection, scope=scope, component=component))
        signal.signal(signal.SIGTERM, lambda *_: poller.request_stop())
        signal.signal(signal.SIGINT, lambda *_: poller.request_stop())
        poller.run_forever(poll_seconds=poll_seconds)


if __name__ == "__main__":
    main()
