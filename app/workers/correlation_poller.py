"""Poll durable finalized events for the enabled LinkFlap rule revision."""

import logging
import json
import os
import signal
import time
import math
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4

from app.services.cleanup_manager import CacheCapacityExceeded
from app.services.source_coverage import advance_source_cutoff
from app.store.postgres_correlation import PostgresCorrelationStore
from app.workers.correlation import CorrelationWorker
from app.workers.correlation_batch import BatchExecutor
from app.workers.recovery_timer import PostgresCoverageReader
from app.workers.rule_health import instance_path

logger = logging.getLogger(__name__)


class CorrelationPoller:
    def __init__(
        self,
        store: PostgresCorrelationStore,
        coverage: PostgresCoverageReader,
        *,
        batch_max_events: int = 500,
        max_cache_groups: int = 1024,
    ) -> None:
        if type(batch_max_events) is not int or not 1 <= batch_max_events <= 500:
            raise ValueError("batch_max_events must be between 1 and 500")
        self.store = store
        self.coverage = coverage
        self.batch_max_events = batch_max_events
        self.worker = CorrelationWorker(store, max_cache_groups=max_cache_groups)
        self.batch = BatchExecutor(store, self.worker)
        self.metrics = self.batch.metrics
        self.stop_requested = False
        self.shutdown_deadline = None
        self.previous_cutoff: datetime | None = None
        self.worker_state = "starting"
        self.wait_reason = None

    def request_stop(self, *, grace_seconds=30):
        if not self.stop_requested:
            self.stop_requested = True
            self.shutdown_deadline = time.monotonic() + grace_seconds

    def run_once(self, now_utc: datetime | None = None) -> int:
        cpu_started = time.thread_time()
        try:
            return self._poll(now_utc)
        except Exception:
            self.metrics.counts["poll_errors"] += 1
            raise
        finally:
            self.metrics.thread_cpu_seconds += time.thread_time() - cpu_started

    def _poll(self, now_utc):
        if self.stop_requested:
            return 0
        self.batch.repository.existing()  # failed/ownership barriers precede pending work
        now = now_utc or datetime.now(timezone.utc)
        snapshot = self.coverage.read(now)
        decision = advance_source_cutoff(snapshot, self.previous_cutoff)
        if not decision.timer_allowed or decision.source_cutoff is None:
            self.worker_state, self.wait_reason = "waiting_coverage", decision.reason_code
            self.metrics.counts["coverage_blocked_polls"] += 1
            return 0
        self.previous_cutoff = decision.source_cutoff
        self.worker_state, self.wait_reason = "running", None

        def fresh_decision():
            current_now = now_utc if now_utc is not None else datetime.now(timezone.utc)
            return advance_source_cutoff(self.coverage.read(current_now), self.previous_cutoff)

        try:
            for _ in range(min(16, self.batch_max_events)):
                registry = self.store.load_rule_registry(refresh=True)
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
            self.metrics.counts["cache_pressure_polls"] += 1
            logger.warning("correlation cache capacity blocked; all unclaimed input remains pending")
            self._recover_timers(fresh_decision())
            return 0

    def _recover_timers(self, decision):
        # Idle/backpressured input must not starve timers. An inflight receipt or
        # pending event at/before a deadline still blocks the separate timer unit.
        touched = set()
        self.metrics.counts["idle_timer_recoveries"] += self.store.recover_due_alerts(decision, touched=touched)
        if touched:
            cache = self.worker.cache.copy()
            for group in touched & cache.keys():
                cache[group] = self.store.load_checkpoint(group)
            self.worker.cache = cache

    def run_forever(
        self, *, poll_seconds: float = 0.2, metrics_seconds: float = 0, heartbeat_seconds: float = 0
    ) -> None:
        if not all(math.isfinite(v) for v in (poll_seconds, metrics_seconds, heartbeat_seconds)) or (
            poll_seconds <= 0 or metrics_seconds < 0 or heartbeat_seconds < 0
        ):
            raise ValueError("invalid polling or metrics interval")
        next_report = time.monotonic() + metrics_seconds
        next_heartbeat = 0
        while not self.stop_requested:
            count = self.run_once()
            if heartbeat_seconds and time.monotonic() >= next_heartbeat:
                self.batch.repository.heartbeat(self.worker_state, self.wait_reason)
                next_heartbeat = time.monotonic() + heartbeat_seconds
            if metrics_seconds and time.monotonic() >= next_report:
                self._log_metrics()
                next_report = time.monotonic() + metrics_seconds
            if count:
                logger.info("processed %s correlation events", count)
                continue
            time.sleep(poll_seconds)
        self.batch.repository.stopped()
        if heartbeat_seconds:
            self.batch.repository.heartbeat("stopped")

    def _log_metrics(self):
        try:
            logger.info("correlation_metrics %s", json.dumps(self.metrics.snapshot(self.store, self.worker)))
        except Exception as error:
            logger.warning("correlation metrics unavailable: %s", type(error).__name__)


def main() -> None:
    import psycopg2

    dsn = os.environ["N42_DATABASE_DSN"]
    if not dsn.strip():
        raise ValueError("N42_DATABASE_DSN is required")
    scope = os.environ.get("N42_CORRELATION_SCOPE", "live")
    component = os.environ["N42_COVERAGE_COMPONENT"]
    poll_seconds = float(os.environ.get("N42_CORRELATION_POLL_SECONDS", "0.2"))
    metrics_seconds = float(os.environ.get("N42_CORRELATION_METRICS_SECONDS", "0"))
    cache_groups = int(os.environ.get("N42_CORRELATION_CACHE_GROUPS", "1024"))
    heartbeat_seconds = float(os.environ.get("N42_RULE_HEARTBEAT_SECONDS", "5"))
    if not math.isfinite(heartbeat_seconds) or heartbeat_seconds <= 0:
        raise ValueError("heartbeat interval must be finite and positive")
    owner = f"correlation-{uuid4()}"
    instance_path().write_text(owner, encoding="utf-8")
    logging.basicConfig(level=logging.INFO)
    # Store operations own transaction boundaries; this context only closes the session.
    with closing(psycopg2.connect(dsn)) as connection:
        from app.services.rule_bootstrap import bootstrap_default_rules

        bootstrap_default_rules(connection)
        store = PostgresCorrelationStore(connection, scope=scope, owner_instance_id=owner)
        store.acquire_owner()
        store.load_rule_registry()
        poller = CorrelationPoller(
            store,
            PostgresCoverageReader(connection, scope=scope, component=component),
            max_cache_groups=cache_groups,
        )
        signal.signal(signal.SIGTERM, lambda *_: poller.request_stop())
        signal.signal(signal.SIGINT, lambda *_: poller.request_stop())
        poller.batch.repository.heartbeat("starting")
        try:
            poller.run_forever(
                poll_seconds=poll_seconds, metrics_seconds=metrics_seconds, heartbeat_seconds=heartbeat_seconds
            )
        except Exception:
            if metrics_seconds:
                poller._log_metrics()
            raise


if __name__ == "__main__":
    main()
