"""One-event correlation coordinator with an explicit durable commit boundary.

The store implementation must claim work and atomically commit the checkpoint,
result and exact event locator. This coordinator never publishes its candidate
state to cache before that commit succeeds.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.models.normalized_event import NormalizedEvent
from app.services.correlation_input import InputDecision, classify_link_flap_input
from app.services.sliding_window import GroupKey, Observation, WindowEvaluation, evaluate_link_flap_window


@dataclass(frozen=True)
class Checkpoint:
    version: int
    observations: tuple[Observation, ...]
    history_complete: bool


class LateRebuildRequired(ValueError):
    """A late event needs affected-endpoint replay, not a one-event append."""


class CorrelationStore(Protocol):
    def load_pending_event(self, event_id: UUID, received_at: datetime) -> NormalizedEvent | None:
        """Return only a committed pending event, or None if already completed."""

    def load_checkpoint(self, group_key: GroupKey) -> Checkpoint:
        """Load the current durable state and any history needed for rebuild."""

    def claim_event(self, group_key: GroupKey, event: NormalizedEvent) -> UUID:
        """Commit or reuse the durable work receipt before evaluation."""

    def commit_result(
        self,
        *,
        group_key: GroupKey,
        expected_version: int,
        batch_id: UUID,
        event: NormalizedEvent,
        checkpoint: Checkpoint,
        evaluation: WindowEvaluation,
    ) -> None:
        """Atomically store result, checkpoint and this exact event locator."""


class CorrelationWorker:
    def __init__(self, store: CorrelationStore) -> None:
        self.store = store
        self.cache: dict[GroupKey, Checkpoint] = {}

    def process_link_flap(
        self,
        event_id: UUID,
        received_at: datetime,
        *,
        rule_key: str,
        config_version: int,
        handler_revision: str,
        scope: str,
        source_cutoff: datetime,
        time_verified: bool,
        window_seconds: int,
        min_transitions: int,
    ) -> InputDecision | WindowEvaluation | None:
        """Evaluate one finalized event; None means its locator is already complete."""
        event = self.store.load_pending_event(event_id, received_at)
        if event is None:
            return None
        decision = classify_link_flap_input(
            event, scope=scope, source_cutoff=source_cutoff, time_verified=time_verified
        )
        if decision.kind != "APPLY":
            return decision
        if event.device_id is None or event.event_time is None:
            raise ValueError("APPLY requires device_id and event_time")
        group = GroupKey(
            rule_key, config_version, handler_revision, scope, event.device_id, event.fields["interface_name"]
        )
        batch_id = self.store.claim_event(group, event)
        durable = self.store.load_checkpoint(group)
        if any(item.event_time > event.event_time for item in durable.observations):
            raise LateRebuildRequired("late event requires affected-window rebuild")
        observation = Observation(
            group, event.event_id, event.event_time, event.fields["interface_state"], event.received_at
        )
        candidate = Checkpoint(durable.version + 1, durable.observations + (observation,), durable.history_complete)
        result = evaluate_link_flap_window(
            list(candidate.observations),
            group_key=group,
            as_of=event.event_time,
            window_seconds=window_seconds,
            min_transitions=min_transitions,
            history_complete=candidate.history_complete,
        )
        self.store.commit_result(
            group_key=group,
            expected_version=durable.version,
            batch_id=batch_id,
            event=event,
            checkpoint=candidate,
            evaluation=result,
        )
        self.cache[group] = candidate
        return result
