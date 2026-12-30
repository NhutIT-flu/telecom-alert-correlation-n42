"""Pure threshold/hysteresis handler. No IO, wall clock or lifecycle mutation."""

from pydantic import TypeAdapter

from app.models.cpu_temperature import CpuDefinition, CpuObservation, CpuState, EVENT_TYPE, GROUP_FIELDS
from app.services.handler_contract import (
    EvictionDecision,
    HandlerMetadata,
    HistoryPolicy,
    HistoryRequest,
    RuleResult,
    SafeHandlerDefaults,
)


class CpuHighTemperatureHandler(SafeHandlerDefaults):
    def __init__(self, definition: CpuDefinition):
        self.definition = definition
        self.metadata = HandlerMetadata(
            "cpu_high_temperature",
            "1",
            (EVENT_TYPE,),
            ("temperature_value", "temperature_unit", "component_type", "metric"),
            GROUP_FIELDS,
            CpuDefinition,
            TypeAdapter(CpuState),
            1,
            ("TEMPERATURE_NORMAL",),
            HistoryPolicy(None, None, requires_baseline=False, live_fact_history=True),
            self.validate_state,
            self.validate_result,
        )

    def initialize(self, context):
        return CpuState()

    @staticmethod
    def validate_state(state, context):
        CpuState.model_validate_json(state.model_dump_json())
        if state.last and state.last.event_time > context.source_cutoff:
            raise ValueError("CPU state exceeds finalized source time")

    @staticmethod
    def validate_result(result, original, context):
        if result.decision == "ACTIVATE" and not result.new_state.active:
            raise ValueError("CPU activation requires active state")
        if result.decision == "RECOVER" and (not original.active or result.new_state.active):
            raise ValueError("CPU recovery requires an active predecessor")

    def on_event(self, event, state, context):
        from app.services.cpu_temperature_input import classify_cpu_input

        decision = classify_cpu_input(
            event,
            scope=context.group_key.correlation_scope,
            source_cutoff=context.source_cutoff,
            time_verified=True,
        )
        if decision.kind != "APPLY":
            raise ValueError("invalid CPU handler input: " + str(decision.reason_code))
        values = dict(context.group_key.values)
        if any(
            values[name] != (str(event.device_id) if name == "device_id" else event.fields[name])
            for name in GROUP_FIELDS
        ):
            raise ValueError("CPU input belongs to another group")
        if context.activation_floor is not None and event.event_time < context.activation_floor:
            return RuleResult(new_state=state, reason_code="BEFORE_RULE_ACTIVATION")
        observation = CpuObservation.from_event(event)
        if state.last:
            if (state.last.event_id, state.last.received_at) == (event.event_id, event.received_at):
                if state.last != observation:
                    raise ValueError("CPU locator content changed")
                return RuleResult(new_state=state, reason_code="DUPLICATE_EVENT")
            if event.event_time < state.last.event_time:
                return RuleResult(
                    new_state=None,
                    evaluation_status="NEEDS_HISTORY",
                    reason_code="CPU_LATE_OBSERVATION",
                    history_request=HistoryRequest(
                        min(state.first.event_time, event.event_time), state.last.event_time, False
                    ),
                )
            if event.event_time == state.last.event_time and observation.value != state.last.value:
                return RuleResult(new_state=None, evaluation_status="INCOMPLETE", reason_code="CPU_ORDERING_AMBIGUOUS")
        high = observation.value > self.definition.parameters.trigger_threshold
        recovered = observation.value <= self.definition.recovery.threshold
        active = high or (state.active and not recovered)
        action = "ACTIVATE" if high and not state.active else "RECOVER" if state.active and recovered else "NONE"
        next_state = CpuState(
            version=state.version,
            active=active,
            observation_count=state.observation_count + 1,
            high_observation_count=state.high_observation_count + int(high),
            episode_count=state.episode_count + int(action == "ACTIVATE"),
            first=state.first or observation,
            last=observation,
            peak=max(state.peak, observation.value) if state.peak is not None else observation.value,
            last_closed_alert_id=state.last_closed_alert_id,
        )
        evidence = high or state.active
        return RuleResult(
            new_state=next_state,
            decision=action,
            evidence_ids=(event.event_id,) if evidence else (),
            effective_at=event.event_time if evidence else None,
            reason_code=(
                "CPU_TEMPERATURE_ACTIVATED"
                if action == "ACTIVATE"
                else (
                    "CPU_TEMPERATURE_RECOVERED"
                    if action == "RECOVER"
                    else "CPU_TEMPERATURE_HIGH" if high else "CPU_HYSTERESIS_HOLD" if state.active else "CPU_NORMAL"
                )
            ),
            outcome="TEMPERATURE_NORMAL" if action == "RECOVER" else None,
        )

    def can_evict(self, state, context):
        return EvictionDecision(not state.active, "CPU_STATE_DURABLE" if not state.active else "CPU_ACTIVE")
