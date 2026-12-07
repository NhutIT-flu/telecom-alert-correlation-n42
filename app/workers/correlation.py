"""One-event correlation coordinator with an explicit durable commit boundary.

The store implementation must claim work and atomically commit the checkpoint,
result and exact event locator. This coordinator never publishes its candidate
state to cache before that commit succeeds.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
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
    episode_boundary: datetime | None = None
    episode_history_version: int | None = None


class LateRebuildRequired(ValueError):
    """A late event needs affected-endpoint replay, not a one-event append."""


class CorrelationStore(Protocol):
    def load_pending_event(self, event_id: UUID, received_at: datetime) -> NormalizedEvent | None:
        """Return only a committed pending event, or None if already completed."""

    def load_checkpoint(self, group_key: GroupKey) -> Checkpoint:
        """Load the current durable state and any history needed for rebuild."""

    def claim_event(self, group_key: GroupKey, event: NormalizedEvent) -> UUID:
        """Commit or reuse the durable work receipt before evaluation."""

    def finalize_input(
        self,
        event: NormalizedEvent,
        decision: InputDecision,
        *,
        rule_key: str,
        config_version: int,
        handler_revision: str,
    ) -> None:
        """Persist a non-APPLY disposition and any quiet guard atomically."""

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
    def __init__(self, store: CorrelationStore, *, max_cache_groups: int = 1024) -> None:
        if type(max_cache_groups) is not int or max_cache_groups <= 0:
            raise ValueError("max_cache_groups must be positive")
        self.store = store
        self.cache: dict[GroupKey, Checkpoint] = {}
        self.max_cache_groups = max_cache_groups
        self.cache_evictions = 0

    def cache_stats(self) -> dict[str, int]:
        return {
            "groups": len(self.cache),
            "observations": sum(len(item.observations) for item in self.cache.values()),
            "evictions": self.cache_evictions,
        }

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
            if decision.kind != "DEFER":
                self.store.finalize_input(
                    event, decision, rule_key=rule_key, config_version=config_version, handler_revision=handler_revision
                )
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
        retained = durable.observations + (observation,)
        earliest = event.event_time - timedelta(seconds=2 * window_seconds)
        first_kept = next((index for index, item in enumerate(retained) if item.event_time >= earliest), len(retained))
        retained = retained[max(0, first_kept - 1) :]
        candidate = Checkpoint(
            durable.version + 1,
            retained,
            durable.history_complete,
            durable.episode_boundary,
            durable.episode_history_version,
        )
        episode_observations = [
            item
            for item in candidate.observations
            if candidate.episode_boundary is None or item.event_time > candidate.episode_boundary
        ]
        result = evaluate_link_flap_window(
            episode_observations,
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
        if len(self.cache) > self.max_cache_groups:
            self.cache.pop(next(iter(self.cache)))
            self.cache_evictions += 1
        return result
