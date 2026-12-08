"""Immutable LinkFlap evaluator. State is per group, never on the handler."""

from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import ClassVar

from pydantic import TypeAdapter

from app.models.correlation_state import Checkpoint
from app.models.normalized_event import NormalizedEvent
from app.models.rule_config import LinkFlapDefinition
from app.services.handler_contract import (
    EvaluationContext,
    EvictionDecision,
    HistoryContext,
    HandlerMetadata,
    HistoryPolicy,
    HistoryRequest,
    PruneResult,
    RuleResult,
    SafeHandlerDefaults,
)
from app.services.sliding_window import (
    AmbiguousOrdering,
    GroupKey,
    HistoryIncomplete,
    Observation,
    episode_history,
    evaluate_link_flap_window,
    rebuild_affected_endpoints,
)
from app.services.source_scheduler import deadline_precedes_event

STATE_SCHEMA = TypeAdapter(Checkpoint)


@dataclass(frozen=True)
class LinkFlapReplay:
    evaluation_status: ClassVar[str] = "READY"
    state: Checkpoint
    first_positive: Observation | None
    last_positive: Observation | None
    evidence: tuple[Observation, ...]
    next_check_at: datetime | None


@dataclass(frozen=True)
class LinkFlapHandler(SafeHandlerDefaults[Checkpoint]):
    window_seconds: int = 60
    min_transitions: int = 5
    quiet_seconds: int = 60
    interface_layer: str = "physical"

    def __post_init__(self):
        for value, limit in ((self.window_seconds, 86400), (self.min_transitions, 10000), (self.quiet_seconds, 86400)):
            if type(value) is not int or not 1 <= value <= limit:
                raise ValueError("invalid LinkFlap parameter")
        if self.interface_layer not in ("physical", "protocol"):
            raise ValueError("invalid interface layer")

    @property
    def metadata(self) -> HandlerMetadata:
        return HandlerMetadata(
            handler_key="link_flap",
            handler_revision="1",
            supported_event_types=("interface_state_change",),
            required_fields=("device_id", "interface_name", "interface_state", "interface_layer", "event_time"),
            required_group_fields=("device_id", "interface_name"),
            parameter_schema=LinkFlapDefinition,
            state_schema=STATE_SCHEMA,
            state_schema_version=1,
            supported_outcomes=("flap_stopped_up", "flap_stopped_down"),
            history_policy=HistoryPolicy(self.window_seconds, self.window_seconds),
            state_validator=self._check_state,
            result_validator=self._check_result,
        )

    def _check_state(self, state: Checkpoint, context: EvaluationContext) -> None:
        if not isinstance(context.group_key, GroupKey):
            raise ValueError("LinkFlap requires interface group identity")
        if context.group_key.handler_revision != self.metadata.handler_revision:
            raise ValueError("unsupported handler revision")
        if not isinstance(state, Checkpoint):
            raise ValueError("invalid LinkFlap state schema")
        if any(item.group_key != context.group_key for item in state.observations):
            raise ValueError("observation belongs to a different group")

    def initialize(self, context: EvaluationContext) -> Checkpoint:
        state = Checkpoint(0, (), True)
        self._check_state(state, context)
        return state

    def _check_result(self, result: RuleResult, original: Checkpoint, context: EvaluationContext) -> None:
        observations = {item.event_id: item for item in original.observations + result.new_state.observations}
        if any(event_id not in observations for event_id in result.evidence_ids):
            raise ValueError("handler evidence is not a known group observation")
        if result.effective_at is not None:
            if any(observations[event_id].event_time > result.effective_at for event_id in result.evidence_ids):
                raise ValueError("handler evidence is after the decision")
        floor = self._transition_floor(original, context)
        if (
            floor is not None
            and result.decision == "ACTIVATE"
            and any(observations[event_id].event_time <= floor for event_id in result.evidence_ids)
        ):
            raise ValueError("activation evidence precedes the revision or episode boundary")

    @staticmethod
    def _transition_floor(state, context):
        return max(
            (t for t in (state.episode_boundary, state.handoff_floor, context.activation_floor) if t is not None),
            default=None,
        )

    def on_event(self, event: NormalizedEvent, state: Checkpoint, context: EvaluationContext) -> RuleResult[Checkpoint]:
        self._check_state(state, context)
        group = context.group_key
        if (
            event.device_id != group.device_id
            or event.correlation_scope != group.correlation_scope
            or event.fields.get("interface_name") != group.interface_name
        ):
            raise ValueError("event belongs to a different group")
        if (
            event.event_type != "interface_state_change"
            or event.event_time is None
            or event.fields.get("interface_layer") != self.interface_layer
            or event.fields.get("interface_state") not in ("UP", "DOWN")
            or event.event_time > context.source_cutoff
        ):
            raise ValueError("handler received ineligible event")
        if not state.history_complete:
            raise HistoryIncomplete("baseline or observations are incomplete")
        if (state.episode_boundary is not None and event.event_time <= state.episode_boundary) or (
            state.observations and event.event_time < state.observations[-1].event_time
        ):
            if context.mode == "rebuild" and state.episode_boundary is None and state.history_complete:
                return self._rebuild_unpublished(event, state, context)
            frontier = max(
                event.event_time,
                state.observations[-1].event_time if state.observations else event.event_time,
                state.episode_boundary or event.event_time,
            )
            return RuleResult(
                new_state=None,
                evaluation_status="NEEDS_HISTORY",
                reason_code="LATE_HISTORY_REQUIRED",
                history_request=HistoryRequest(event.event_time - timedelta(seconds=self.window_seconds), frontier),
            )
        observation = Observation(
            group, event.event_id, event.event_time, event.fields["interface_state"], event.received_at
        )
        prior = next((item for item in state.observations if item.event_id == event.event_id), None)
        if prior is not None and prior != observation:
            raise ValueError("conflicting duplicate event locator")
        last_transition = state.last_transition_at
        floor = self._transition_floor(state, context)
        if floor is not None and last_transition is not None and last_transition <= floor:
            last_transition = None
        if (
            prior is None
            and state.observations
            and observation.interface_state != state.observations[-1].interface_state
            and (floor is None or observation.event_time > floor)
            and (not context.coverage_epoch or state.observations[-1].event_time >= context.safe_since)
        ):
            last_transition = observation.event_time
        candidate = replace(
            state,
            observations=state.observations + ((observation,) if prior is None else ()),
            last_transition_at=last_transition,
        )
        candidate = self.prune(candidate, replace(context, evaluation_time=event.event_time)).new_state
        observations = episode_history(
            candidate.observations, candidate.episode_boundary, baseline_pruned=candidate.boundary_baseline_pruned
        )
        if context.coverage_epoch:
            observations = [item for item in observations if item.event_time >= context.safe_since]
        evaluation = evaluate_link_flap_window(
            observations,
            group_key=group,
            as_of=event.event_time,
            window_seconds=self.window_seconds,
            min_transitions=self.min_transitions,
            history_complete=candidate.history_complete,
            transition_floor=min(floor, event.event_time) if floor is not None else None,
        )
        quiet_anchor = (
            max(last_transition, context.safe_since) if last_transition and context.coverage_epoch else last_transition
        )
        return RuleResult(
            new_state=candidate,
            decision="ACTIVATE" if evaluation.threshold_met else "NONE",
            evidence_ids=evaluation.transition_event_ids,
            reason_code="LINK_FLAP_THRESHOLD" if evaluation.threshold_met else "LINK_FLAP_TRACKING",
            effective_at=event.event_time if evaluation.threshold_met else None,
            next_check_at=(quiet_anchor + timedelta(seconds=self.quiet_seconds) if quiet_anchor is not None else None),
        )

    def _rebuild_unpublished(self, event, state, context) -> RuleResult[Checkpoint]:
        """Local replay only; published alerts still require engine reconciliation."""
        observation = Observation(
            context.group_key, event.event_id, event.event_time, event.fields["interface_state"], event.received_at
        )
        rebuilt = tuple(sorted(state.observations + (observation,), key=lambda item: item.event_time))
        frontier = rebuilt[-1].event_time
        affected = rebuild_affected_endpoints(
            list(rebuilt),
            group_key=context.group_key,
            late_event_time=event.event_time,
            frontier=frontier,
            window_seconds=self.window_seconds,
            min_transitions=self.min_transitions,
            history_complete=state.history_complete,
        )
        if any(item.evaluation.threshold_met for item in affected):
            return RuleResult(
                new_state=None,
                evaluation_status="NEEDS_HISTORY",
                reason_code="LATE_THRESHOLD_RECONCILIATION",
                history_request=HistoryRequest(event.event_time - timedelta(seconds=self.window_seconds), frontier),
            )
        last_transition = next(
            (
                rebuilt[index].event_time
                for index in range(len(rebuilt) - 1, 0, -1)
                if rebuilt[index].interface_state != rebuilt[index - 1].interface_state
            ),
            None,
        )
        return RuleResult(
            new_state=replace(state, observations=rebuilt, last_transition_at=last_transition),
            evidence_ids=affected[-1].evaluation.transition_event_ids,
            reason_code="LATE_UNPUBLISHED_REBUILT",
            next_check_at=last_transition + timedelta(seconds=self.quiet_seconds) if last_transition else None,
        )

    def replay_history(self, event, state, context, *, active_before_input=False):
        """Rebuild from a bounded, proven baseline and visit all affected endpoints."""
        history: HistoryContext = context.history
        if history.completeness != "complete":
            raise HistoryIncomplete(history.reason_code)
        group = context.group_key
        facts = ((history.baseline,) if history.baseline else ()) + history.observations
        if context.coverage_epoch:
            facts = tuple(fact for fact in facts if fact.event_time >= context.safe_since)
        rebuilt = [
            Observation(group, fact.event_id, fact.event_time, dict(fact.fields)["interface_state"], fact.received_at)
            for fact in facts
        ]
        rebuilt.append(
            Observation(group, event.event_id, event.event_time, event.fields["interface_state"], event.received_at)
        )
        if len({item.event_id for item in rebuilt}) != len(rebuilt):
            raise AmbiguousOrdering("conflicting source event identities")
        rebuilt.sort(key=lambda item: (item.event_time, item.event_id))
        active, deadline = active_before_input, None
        transitions, spans = deque(), []
        first_positive = last_positive = None
        floor = self._transition_floor(state, context)
        original_transition = state.last_transition_at
        last_transition = (
            original_transition
            if original_transition
            and original_transition < rebuilt[0].event_time
            and (floor is None or original_transition > floor)
            else None
        )
        previous = None
        for index, item in enumerate(rebuilt):
            if previous and item.event_time == previous.event_time and item.interface_state != previous.interface_state:
                raise AmbiguousOrdering("conflicting source-time states")
            if active and item.event_time >= event.event_time and deadline_precedes_event(deadline, item.event_time):
                # A replay through this deadline needs historical coverage and
                # a lifecycle boundary, not just the current upstream snapshot.
                raise HistoryIncomplete("HISTORY_QUIET_BOUNDARY_UNPROVEN")
            if (
                previous
                and item.interface_state != previous.interface_state
                and (floor is None or item.event_time > floor)
            ):
                transitions.append(index)
                last_transition = item.event_time
                deadline = max(last_transition, context.safe_since) + timedelta(seconds=self.quiet_seconds)
            previous = item
            start = item.event_time - timedelta(seconds=self.window_seconds)
            while transitions and rebuilt[transitions[0]].event_time <= start:
                transitions.popleft()
            if item.event_time >= event.event_time and len(transitions) >= self.min_transitions:
                first_positive = first_positive or item
                last_positive = item
                active = True
                span = (transitions[0] - 1, index)
                if spans and span[0] <= spans[-1][1] + 1:
                    spans[-1] = (spans[-1][0], span[1])
                else:
                    spans.append(span)
        candidate = replace(
            state,
            observations=tuple(rebuilt),
            last_transition_at=last_transition,
            boundary_baseline_pruned=(
                state.episode_boundary is not None and rebuilt[0].event_time > state.episode_boundary
            ),
        )
        candidate = self.prune(candidate, replace(context, evaluation_time=rebuilt[-1].event_time)).new_state
        self._check_state(candidate, context)
        quiet_anchor = (
            max(last_transition, context.safe_since) if last_transition and context.coverage_epoch else last_transition
        )
        return LinkFlapReplay(
            candidate,
            first_positive,
            last_positive,
            tuple(rebuilt[index] for start, end in spans for index in range(start, end + 1)),
            quiet_anchor + timedelta(seconds=self.quiet_seconds) if quiet_anchor else None,
        )

    def on_time(self, state: Checkpoint, context: EvaluationContext) -> RuleResult[Checkpoint]:
        self._check_state(state, context)
        if not context.signal_active or context.safe_since is None:
            return RuleResult(new_state=state, reason_code="QUIET_NOT_PROVEN")
        if not state.history_complete:
            return RuleResult(new_state=None, evaluation_status="INCOMPLETE", reason_code="HISTORY_INCOMPLETE")
        if not state.observations or state.last_transition_at is None:
            raise ValueError("active quiet recovery requires transition and final observation")
        floor = self._transition_floor(state, context)
        if floor is not None and state.last_transition_at <= floor:
            return RuleResult(new_state=state, reason_code="EPISODE_ALREADY_RECOVERED")
        deadline = max(state.last_transition_at, context.safe_since) + timedelta(seconds=self.quiet_seconds)
        if not context.timer_allowed or deadline > context.source_cutoff:
            return RuleResult(new_state=state, next_check_at=deadline, reason_code="QUIET_NOT_DUE")
        final = next((item for item in reversed(state.observations) if item.event_time <= deadline), None)
        if final is None:
            return RuleResult(new_state=None, evaluation_status="INCOMPLETE", reason_code="TIMER_EVIDENCE_MISSING")
        return RuleResult(
            new_state=replace(
                state, episode_boundary=deadline, episode_history_version=None, boundary_baseline_pruned=False
            ),
            decision="RECOVER",
            evidence_ids=(final.event_id,),
            effective_at=deadline,
            reason_code="LINK_FLAP_QUIET_PERIOD",
            outcome="flap_stopped_up" if final.interface_state == "UP" else "flap_stopped_down",
        )

    def prune(self, state: Checkpoint, context: EvaluationContext) -> PruneResult[Checkpoint]:
        self._check_state(state, context)
        if not state.history_complete:
            return PruneResult(new_state=state, reason_code="HISTORY_INCOMPLETE")
        complete = state.observations
        earliest = (context.evaluation_time or context.source_cutoff) - timedelta(seconds=2 * self.window_seconds)
        first_kept = next((index for index, item in enumerate(complete) if item.event_time >= earliest), len(complete))
        retained_start = max(0, first_kept - 1)
        retained = complete[retained_start:]
        baseline_pruned = state.boundary_baseline_pruned
        if state.episode_boundary is not None and not baseline_pruned:
            first_post_boundary = next(
                (index for index, item in enumerate(complete) if item.event_time > state.episode_boundary),
                len(complete),
            )
            if retained_start > first_post_boundary:
                baseline_pruned = True
        if state.episode_boundary is not None and not baseline_pruned:
            baseline = next((item for item in reversed(complete) if item.event_time <= state.episode_boundary), None)
            if baseline is None:
                raise HistoryIncomplete("recovered episode has no boundary baseline")
            if baseline not in retained:
                retained = (baseline,) + retained
        return PruneResult(
            new_state=replace(state, observations=retained, boundary_baseline_pruned=baseline_pruned),
            removed_items=len(complete) - len(retained),
            reason_code="HOT_HISTORY_PRUNED",
        )

    def can_evict(self, state: Checkpoint, context: EvaluationContext) -> EvictionDecision:
        self._check_state(state, context)
        if context.signal_active:
            return EvictionDecision(False, "ACTIVE_EPISODE")
        if not state.history_complete:
            return EvictionDecision(False, "HISTORY_INCOMPLETE")
        floor = context.source_cutoff - timedelta(seconds=2 * self.window_seconds)
        if any(item.event_time >= floor for item in state.observations):
            return EvictionDecision(False, "HOT_OBSERVATIONS")
        if state.last_transition_at is not None and state.last_transition_at >= floor:
            return EvictionDecision(False, "HOT_TRANSITION")
        return EvictionDecision(True, "ALGORITHM_COLD_CHECK_DURABLE_GUARDS")
