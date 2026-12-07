"""Poll durable finalized events for the enabled LinkFlap rule revision."""

import logging
import os
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.services.correlation_input import InputDecision
from app.services.source_coverage import CutoffDecision, advance_source_cutoff
from app.store.postgres_correlation import PostgresCorrelationStore
from app.workers.correlation import CorrelationWorker, LateRebuildRequired
from app.workers.recovery_timer import PostgresCoverageReader

logger = logging.getLogger(__name__)


class CorrelationPoller:
    def __init__(
        self, store: PostgresCorrelationStore, coverage: PostgresCoverageReader, *, batch_max_events: int = 500
    ) -> None:
        if type(batch_max_events) is not int or batch_max_events <= 0:
            raise ValueError("batch_max_events must be positive")
        self.store = store
        self.coverage = coverage
        self.batch_max_events = batch_max_events
        self.worker = CorrelationWorker(store)
        self.previous_cutoff: datetime | None = None

    def run_once(self, now_utc: datetime | None = None) -> int:
        now = now_utc or datetime.now(timezone.utc)
        snapshot = self.coverage.read(now)
        decision = advance_source_cutoff(snapshot, self.previous_cutoff)
        if not decision.timer_allowed or decision.source_cutoff is None:
            return 0
        self.previous_cutoff = decision.source_cutoff
        configured = self.store.load_enabled_link_flap()
        if configured is None:
            return 0
        version, revision, definition = configured
        if definition.recovery.quiet_seconds != 60:
            raise RuntimeError("this worker revision only supports quiet_seconds=60")
        processed = 0
        previous_event_time: datetime | None = None
        for event_id, received_at, event_time in self.store.list_pending_finalized(
            source_cutoff=decision.source_cutoff, limit=self.batch_max_events
        ):
            if event_time is not None and event_time != previous_event_time:
                before_event = min(decision.source_cutoff, event_time - timedelta(microseconds=1))
                self.store.recover_due_alerts(CutoffDecision(before_event, True, safe_since=decision.safe_since))
            previous_event_time = event_time
            try:
                result = self.worker.process_link_flap(
                    event_id,
                    received_at,
                    rule_key="interface_link_flap",
                    config_version=version,
                    handler_revision=revision,
                    scope=self.store.scope,
                    source_cutoff=decision.source_cutoff,
                    time_verified=True,
                    window_seconds=definition.parameters.window_seconds,
                    min_transitions=definition.parameters.min_transitions,
                    interface_layer=definition.parameters.interface_layer,
                )
            except LateRebuildRequired as exc:
                logger.warning("deferred late LinkFlap event %s for rebuild: %s", event_id, exc)
                continue
            if result is not None and (not isinstance(result, InputDecision) or result.kind != "DEFER"):
                processed += 1
        return processed

    def run_forever(self, *, poll_seconds: float = 0.2) -> None:
        if poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        while True:
            count = self.run_once()
            if count:
                logger.info("processed %s correlation events", count)
                continue
            time.sleep(poll_seconds)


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
        CorrelationPoller(store, PostgresCoverageReader(connection, scope=scope, component=component)).run_forever(
            poll_seconds=poll_seconds
        )


if __name__ == "__main__":
    main()
