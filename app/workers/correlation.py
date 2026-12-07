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
from app.services.sliding_window import (
    GroupKey,
    Observation,
    WindowEvaluation,
    episode_history,
    evaluate_link_flap_window,
    rebuild_affected_endpoints,
)


@dataclass(frozen=True)
class Checkpoint:
    version: int
    observations: tuple[Observation, ...]
    history_complete: bool
    episode_boundary: datetime | None = None
    episode_history_version: int | None = None
    boundary_baseline_pruned: bool = False
    last_transition_at: datetime | None = None


class LateRebuildRequired(ValueError):
    """A late event needs affected-endpoint replay, not a one-event append."""


class CorrelationStore(Protocol):
    def load_pending_event(self, event_id: UUID, received_at: datetime) -> NormalizedEvent | None:
        """Return only a committed pending event, or None if already completed."""

    def load_checkpoint(self, group_key: GroupKey) -> Checkpoint:
        """Load the current durable state and any history needed for rebuild."""

    def claim_event(self, group_key: GroupKey, event: NormalizedEvent) -> UUID:
        """Commit or reuse the durable work receipt before evaluation."""

    def has_alert_history(self, group_key: GroupKey) -> bool:
        """True if a late correction could affect a published alert."""

    def defer_rebuild(self, group_key: GroupKey, event: NormalizedEvent, batch_id: UUID, reason_code: str) -> None:
        """Persist a group guard and release this receipt without finalizing the event."""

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
        interface_layer: str = "physical",
    ) -> InputDecision | WindowEvaluation | None:
        """Evaluate one finalized event; None means its locator is already complete."""
        event = self.store.load_pending_event(event_id, received_at)
        if event is None:
            return None
        decision = classify_link_flap_input(
            event,
            scope=scope,
            source_cutoff=source_cutoff,
            time_verified=time_verified,
            interface_layer=interface_layer,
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
        observation = Observation(
            group, event.event_id, event.event_time, event.fields["interface_state"], event.received_at
        )
        if durable.episode_boundary is not None and event.event_time <= durable.episode_boundary:
            self.store.defer_rebuild(group, event, batch_id, "LATE_EPISODE_BOUNDARY")
            raise LateRebuildRequired("late event crosses a recovered episode boundary")
        late = any(item.event_time > event.event_time for item in durable.observations)
        if late:
            frontier = durable.observations[-1].event_time
            if (
                durable.episode_boundary is not None
                or self.store.has_alert_history(group)
                or event.event_time < frontier - timedelta(seconds=window_seconds)
                or event.event_time < durable.observations[0].event_time
            ):
                self.store.defer_rebuild(group, event, batch_id, "LATE_HISTORY_OR_ALERT")
                raise LateRebuildRequired("late event needs persisted history and alert reconciliation")
            rebuilt = tuple(sorted(durable.observations + (observation,), key=lambda item: item.event_time))
            affected = rebuild_affected_endpoints(
                list(rebuilt),
                group_key=group,
                late_event_time=event.event_time,
                frontier=frontier,
                window_seconds=window_seconds,
                min_transitions=min_transitions,
                history_complete=durable.history_complete,
            )
            if any(item.evaluation.threshold_met for item in affected):
                self.store.defer_rebuild(group, event, batch_id, "LATE_THRESHOLD_RECONCILIATION")
                raise LateRebuildRequired("late event changes a published threshold decision")
            last_transition = next(
                (
                    rebuilt[index].event_time
                    for index in range(len(rebuilt) - 1, 0, -1)
                    if rebuilt[index].interface_state != rebuilt[index - 1].interface_state
                ),
                None,
            )
            candidate = Checkpoint(durable.version + 1, rebuilt, True, last_transition_at=last_transition)
            result = affected[-1].evaluation
            self.store.commit_result(
                group_key=group,
                expected_version=durable.version,
                batch_id=batch_id,
                event=event,
                checkpoint=candidate,
                evaluation=result,
            )
            self._publish_cache(group, candidate)
            return result
        complete = durable.observations + (observation,)
        earliest = event.event_time - timedelta(seconds=2 * window_seconds)
        first_kept = next((index for index, item in enumerate(complete) if item.event_time >= earliest), len(complete))
        retained_start = max(0, first_kept - 1)
        retained = complete[retained_start:]
        baseline_pruned = durable.boundary_baseline_pruned
        if durable.episode_boundary is not None and not baseline_pruned:
            first_post_boundary = next(
                (index for index, item in enumerate(complete) if item.event_time > durable.episode_boundary),
                len(complete),
            )
            if retained_start > first_post_boundary:
                # The first post-recovery observation is gone. The retained predecessor
                # is now the window baseline; joining it to the old baseline invents an edge.
                baseline_pruned = True
        if durable.episode_boundary is not None and not baseline_pruned:
            boundary_baseline = next(
                (item for item in reversed(durable.observations) if item.event_time <= durable.episode_boundary),
                None,
            )
            if boundary_baseline is None:
                raise ValueError("recovered episode has no boundary baseline")
            if boundary_baseline not in retained:
                retained = (boundary_baseline,) + retained
        last_transition = durable.last_transition_at
        if durable.episode_boundary is not None and last_transition is not None:
            if last_transition <= durable.episode_boundary:
                last_transition = None
        if durable.observations and observation.interface_state != durable.observations[-1].interface_state:
            last_transition = observation.event_time
        candidate = Checkpoint(
            durable.version + 1,
            retained,
            durable.history_complete,
            durable.episode_boundary,
            durable.episode_history_version,
            baseline_pruned,
            last_transition,
        )
        episode_observations = episode_history(
            candidate.observations, candidate.episode_boundary, baseline_pruned=candidate.boundary_baseline_pruned
        )
        result = evaluate_link_flap_window(
            episode_observations,
            group_key=group,
            as_of=event.event_time,
            window_seconds=window_seconds,
            min_transitions=min_transitions,
            history_complete=candidate.history_complete,
            transition_floor=candidate.episode_boundary,
        )
        self.store.commit_result(
            group_key=group,
            expected_version=durable.version,
            batch_id=batch_id,
            event=event,
            checkpoint=candidate,
            evaluation=result,
        )
        self._publish_cache(group, candidate)
        return result

    def _publish_cache(self, group: GroupKey, candidate: Checkpoint) -> None:
        self.cache[group] = candidate
        if len(self.cache) > self.max_cache_groups:
            self.cache.pop(next(iter(self.cache)))
            self.cache_evictions += 1
