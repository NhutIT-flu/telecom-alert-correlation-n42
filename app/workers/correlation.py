"""One-event correlation coordinator with an explicit durable commit boundary.

The store implementation must claim work and atomically commit the checkpoint,
result and exact event locator. This coordinator never publishes its candidate
state to cache before that commit succeeds.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Protocol
from uuid import UUID

from app.models.normalized_event import NormalizedEvent
from app.models.correlation_state import Checkpoint as Checkpoint
from app.handlers.link_flap import LinkFlapHandler
from app.services.cleanup_manager import make_cache_room
from app.services.handler_contract import EvaluationContext, validate_result
from app.services.correlation_input import InputDecision, classify_link_flap_input
from app.services.sliding_window import (
    AmbiguousOrdering,
    GroupKey,
    WindowEvaluation,
)


class LateRebuildRequired(ValueError):
    """A late event needs affected-endpoint replay, not a one-event append."""


class CorrelationStore(Protocol):
    def can_evict_group(self, group: GroupKey, expected_version: int, *, source_cutoff: datetime) -> bool:
        """Approve only idle durable generations without active alerts or work."""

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
        self.handlers: dict[tuple[str, int, str], LinkFlapHandler] = {}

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
        handler = LinkFlapHandler(window_seconds, min_transitions, interface_layer=interface_layer)
        handler_ref = (rule_key, config_version, handler_revision)
        if handler_ref in self.handlers and self.handlers[handler_ref] != handler:
            raise ValueError("handler configuration changed without a new revision")
        self.handlers.setdefault(handler_ref, handler)
        context = EvaluationContext(group, source_cutoff, datetime.now(timezone.utc), evaluation_time=event.event_time)
        if group not in self.cache:
            self.cache_evictions += make_cache_room(
                self.cache,
                capacity=self.max_cache_groups,
                can_evict_algorithm=lambda key, state: (
                    self.handlers[(key.rule_key, key.config_version, key.handler_revision)]
                    .can_evict(state, replace(context, group_key=key))
                    .allowed
                ),
                can_evict=lambda key, version: self.store.can_evict_group(key, version, source_cutoff=source_cutoff),
            )
        batch_id = self.store.claim_event(group, event)
        durable = self.store.load_checkpoint(group)
        if durable.version == 0:
            if durable != Checkpoint(0, (), True):
                raise RuntimeError("uninitialized checkpoint contains invalid state")
            durable = handler.initialize(context)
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
            context = replace(context, mode="rebuild")
        try:
            facts = handler.on_event(event.model_copy(deep=True), durable, context)
        except AmbiguousOrdering:
            self.store.defer_rebuild(group, event, batch_id, "HISTORY_ORDERING_AMBIGUOUS")
            raise LateRebuildRequired("ambiguous source ordering requires history reconciliation") from None
        validate_result(handler.metadata, facts, durable, context)
        if facts.evaluation_status != "READY":
            self.store.defer_rebuild(group, event, batch_id, facts.reason_code)
            raise LateRebuildRequired(facts.reason_code.lower().replace("_", " "))
        candidate = replace(facts.new_state, version=durable.version + 1)
        result = WindowEvaluation(facts.evidence_ids, len(facts.evidence_ids), facts.decision == "ACTIVATE")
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
