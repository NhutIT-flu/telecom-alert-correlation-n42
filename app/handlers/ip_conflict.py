"""Pure IP conflict evaluator; a quiet observation interval is not remediation."""

from datetime import timedelta

from pydantic import TypeAdapter

from app.models.ip_conflict_rule import IpConflictDefinition, IpConflictLocator, IpConflictObservation, IpConflictState
from app.services.handler_contract import (
    EvictionDecision,
    GroupIdentity,
    HandlerMetadata,
    HistoryPolicy,
    HistoryRequest,
    PruneResult,
    RuleResult,
)


class IpConflictHandler:
    def __init__(self, definition: IpConflictDefinition):
        self.definition = definition.model_copy(deep=True)

    @property
    def metadata(self):
        horizon = self.definition.recovery.quiet_seconds
        return HandlerMetadata(
            "ip_conflict",
            "1",
            ("ip_conflict_observation",),
            ("device_id", "vrf", "vlan_id", "duplicate_ip", "event_time"),
            ("device_id", "vrf", "vlan_id", "duplicate_ip"),
            IpConflictDefinition,
            TypeAdapter(IpConflictState),
            1,
            ("duplicate_reports_quiet",),
            HistoryPolicy(horizon, horizon, requires_baseline=False),
            self._check_state,
            self._check_result,
        )

    def _check_state(self, state, context):
        if not isinstance(context.group_key, GroupIdentity) or context.group_key.rule_key != "ip_conflict":
            raise ValueError("IP conflict group identity required")
        if context.group_key.handler_revision != "1" or not isinstance(state, IpConflictState):
            raise ValueError("invalid IP conflict state/revision")
        IpConflictState.model_validate(state.model_dump())

    def _check_result(self, result, original, context):
        state = result.new_state
        if result.decision == "ACTIVATE" and state.phase != "ACTIVE":
            raise ValueError("activation requires active state")
        if result.decision == "RECOVER" and (state.phase != "RECOVERED" or not context.timer_allowed):
            raise ValueError("recovery requires proven quiet interval")

    def initialize(self, context):
        state = IpConflictState()
        self._check_state(state, context)
        return state

    def on_event(self, event, state, context):
        self._check_state(state, context)
        values = dict(context.group_key.values)
        actual = {
            "device_id": str(event.device_id),
            **{k: str(event.fields.get(k)) for k in ("vrf", "vlan_id", "duplicate_ip")},
        }
        if actual != values or event.correlation_scope != context.group_key.correlation_scope:
            raise ValueError("event belongs to a different IP conflict group")
        if event.event_type != "ip_conflict_observation" or event.event_time is None:
            raise ValueError("invalid IP conflict observation")
        if event.event_time > context.source_cutoff:
            raise ValueError("event exceeds finalized cutoff")
        ref = IpConflictLocator(event_id=event.event_id, received_at=event.received_at)
        if any(row.locator == ref for row in state.observations):
            return RuleResult(state, reason_code="DUPLICATE_LOCATOR", next_check_at=state.deadline)
        if state.last_time is not None and event.event_time < state.last_time:
            request = HistoryRequest(event.event_time, state.last_time, requires_baseline=False)
            return RuleResult(
                None, evaluation_status="NEEDS_HISTORY", reason_code="LATE_IP_CONFLICT", history_request=request
            )
        # The runtime applies an intervening RECOVER only when quiet is proven.
        # Otherwise a new positive report continues the conservative active episode.
        if context.activation_floor is not None and event.event_time < context.activation_floor:
            return RuleResult(None, evaluation_status="INCOMPLETE", reason_code="PRE_HANDOFF")
        quiet = self.definition.recovery.quiet_seconds
        window = self.definition.parameters.window_seconds
        row = IpConflictObservation(
            locator=ref, event_time=event.event_time, mac_address=event.fields.get("mac_address")
        )
        observations = tuple(
            r for r in state.observations if r.event_time > event.event_time - timedelta(seconds=window)
        )
        if state.phase == "RECOVERED":
            observations = ()
        if len(observations) >= 512:
            return RuleResult(None, evaluation_status="INCOMPLETE", reason_code="IP_OBSERVATION_BUDGET")
        observations = (*observations, row)
        active = state.phase == "ACTIVE"
        qualified = len(observations) >= self.definition.parameters.threshold_count
        activate = not active and qualified
        count = state.episode_event_count + 1 if active else len(observations)
        data = dict(observations=observations, last_time=event.event_time, last_locator=ref, episode_event_count=count)
        if active or activate:
            data.update(phase="ACTIVE", deadline=event.event_time + timedelta(seconds=quiet))
        if activate:
            data.update(
                activation_effective_at=event.event_time,
                episode_started_at=observations[0].event_time,
                recovered_at=None,
            )
        state2 = state.model_copy(update=data)
        evidence = (
            tuple(dict.fromkeys(r.locator.event_id for r in observations))
            if activate
            else ((event.event_id,) if active else ())
        )
        return RuleResult(
            state2,
            decision="ACTIVATE" if activate else "NONE",
            evidence_ids=evidence,
            reason_code="IP_CONFLICT_DETECTED" if activate else "IP_CONFLICT_REPORT",
            effective_at=event.event_time if evidence else None,
            next_check_at=state2.deadline,
        )

    def on_time(self, state, context):
        self._check_state(state, context)
        if state.phase != "ACTIVE" or not context.timer_allowed or context.safe_since is None:
            return RuleResult(state, next_check_at=state.deadline, reason_code="QUIET_UNPROVEN")
        deadline = max(state.deadline, context.safe_since + timedelta(seconds=self.definition.recovery.quiet_seconds))
        if deadline > context.source_cutoff:
            return RuleResult(state, next_check_at=state.deadline, reason_code="QUIET_UNPROVEN")
        new = state.model_copy(update={"phase": "RECOVERED", "recovered_at": deadline, "deadline": None})
        return RuleResult(
            new,
            decision="RECOVER",
            evidence_ids=(state.last_locator.event_id,),
            reason_code="IP_CONFLICT_REPORTS_QUIET",
            effective_at=deadline,
            outcome="duplicate_reports_quiet",
        )

    def prune(self, state, context):
        self._check_state(state, context)
        return PruneResult(state)

    def can_evict(self, state, context):
        self._check_state(state, context)
        return EvictionDecision(state.phase != "ACTIVE" and state.deadline is None, "IP_CONFLICT_DURABLE_STATE")
