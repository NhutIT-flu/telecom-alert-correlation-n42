"""N42-66 threshold, contract and deterministic timeline tests."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from app.handlers.cpu_temperature import CpuHighTemperatureHandler
from app.models.cpu_temperature import CpuDefinition, CpuState
from app.models.normalized_event import NormalizedEvent
from app.services.cpu_temperature_input import classify_cpu_input
from app.services.handler_contract import EvaluationContext, GroupIdentity, validate_result
from app.services.rule_registry import RuleRegistry, default_registrations

T0 = datetime(2026, 12, 7, tzinfo=timezone.utc)
DEVICE = UUID(int=100)
DEFINITION = {
    "subscribed_event_types": ["cpu_temperature_observation"],
    "group_by": ["device_id", "component_id", "sensor_id"],
    "parameters": {
        "temperature_unit": "C",
        "threshold_source": "rule_config",
        "trigger_operator": "gt",
        "trigger_threshold": 80.0,
    },
    "recovery": {"mode": "observed_temperature", "operator": "lte", "threshold": 75.0},
}


def observation(number=1, second=0, value=85.0, **fields):
    return NormalizedEvent(
        event_id=UUID(int=number),
        received_at=T0 + timedelta(seconds=number + 1),
        event_time=T0 + timedelta(seconds=second),
        time_status="parsed",
        device_id=DEVICE,
        correlation_scope="live",
        event_type="cpu_temperature_observation",
        fields={
            "component_id": "RP0/CPU0",
            "sensor_id": "die0",
            "component_type": "cpu",
            "metric": "temperature",
            "temperature_value": value,
            "temperature_unit": "C",
            **fields,
        },
        normalization_schema_version=1,
        parser_revision="cpu-test-v1",
    )


def context(**kwargs):
    return EvaluationContext(
        GroupIdentity(
            "cpu_high_temperature",
            "1",
            "1",
            "live",
            (("device_id", str(DEVICE)), ("component_id", "RP0/CPU0"), ("sensor_id", "die0")),
        ),
        T0 + timedelta(seconds=1000),
        T0 + timedelta(seconds=1000),
        **kwargs,
    )


def handler():
    return CpuHighTemperatureHandler(CpuDefinition.model_validate(DEFINITION))


def publication(**updates):
    return {
        "id": UUID(int=66),
        "rule_key": "cpu_high_temperature",
        "version": "1",
        "name": "CPU lab",
        "handler_key": "cpu_high_temperature",
        "handler_revision": "1",
        "enabled": True,
        "activated_at": T0 - timedelta(seconds=1),
        "alert_severity": 3,
        "definition": deepcopy(DEFINITION),
        **updates,
    }


@pytest.mark.parametrize("value,active", [(79.9, False), (80.0, False), (80.1, True)])
def test_boundary(value, active):
    h, c = handler(), context()
    result = h.on_event(observation(value=value), CpuState(), c)
    validate_result(h.metadata, result, CpuState(), c)
    assert result.new_state.active is active
    assert (result.decision == "ACTIVATE") is active


def test_hysteresis_repeat_recovery_reactivation_and_no_silence_recovery():
    h, c, state = handler(), context(), CpuState()
    decisions = []
    for i, value in enumerate([85, 90, 80, 75.1, 75, 74, 85], 1):
        result = h.on_event(observation(i, i, value), state, c)
        validate_result(h.metadata, result, state, c)
        state = result.new_state
        decisions.append(result.decision)
    assert decisions == ["ACTIVATE", "NONE", "NONE", "NONE", "RECOVER", "NONE", "ACTIVATE"]
    assert state.high_observation_count == 3 and state.episode_count == 2 and state.peak == 90
    assert h.on_time(state, c).new_state == state
    assert not h.can_evict(state, c).allowed
    assert h.on_event(observation(7, 7, 85), state, c).new_state == state


@pytest.mark.parametrize(
    "fields,kind",
    [
        ({"temperature_unit": "F"}, "INVALID_FOR_RULE"),
        ({"temperature_unit": None}, "INVALID_FOR_RULE"),
        ({"temperature_value": "85"}, "INVALID_FOR_RULE"),
        ({"temperature_value": True}, "INVALID_FOR_RULE"),
        ({"temperature_value": float("nan")}, "INVALID_FOR_RULE"),
        ({"temperature_value": float("inf")}, "INVALID_FOR_RULE"),
        ({"component_id": ""}, "INVALID_FOR_RULE"),
        ({"sensor_id": None}, "INVALID_FOR_RULE"),
        ({"sensor_id": " die0"}, "INVALID_FOR_RULE"),
        ({"component_type": None}, "INVALID_FOR_RULE"),
        ({"metric": None}, "INVALID_FOR_RULE"),
        ({"temperature_value": 10**1000}, "INVALID_FOR_RULE"),
        ({"component_type": "chassis"}, "NOT_APPLICABLE"),
        ({"metric": "utilization"}, "NOT_APPLICABLE"),
        ({"reported_threshold_value": 90.0}, "INVALID_FOR_RULE"),
    ],
)
def test_invalid_and_other_measurements(fields, kind):
    e = observation(**fields)
    assert classify_cpu_input(e, scope="live", source_cutoff=context().source_cutoff, time_verified=True).kind == kind


def test_source_time_scope_and_device():
    e = observation()

    def classify(row, **kw):
        return classify_cpu_input(row, scope="live", source_cutoff=T0, **kw)

    assert classify(e, time_verified=False).reason_code == "UNKNOWN_EVENT_TIME"
    assert classify(e.model_copy(update={"device_id": None}), time_verified=True).reason_code == "MISSING_DEVICE"
    assert classify(observation(second=1), time_verified=True).kind == "DEFER"
    assert (
        classify(e.model_copy(update={"correlation_scope": "replay:" + str(UUID(int=1))}), time_verified=True).kind
        == "NOT_APPLICABLE"
    )


def test_late_requires_history_same_time_conflict_is_not_arbitrarily_ordered():
    h, c = handler(), context()
    state = h.on_event(observation(1, 10), CpuState(), c).new_state
    assert h.on_event(observation(2, 5, 70), state, c).evaluation_status == "NEEDS_HISTORY"
    assert h.on_event(observation(2, 10, 70), state, c).reason_code == "CPU_ORDERING_AMBIGUOUS"
    assert h.on_event(observation(2, 10, 85), state, c).new_state.observation_count == 2
    with pytest.raises(ValueError, match="another group"):
        h.on_event(observation(2, 11, sensor_id="die1"), state, c)


def test_registry_supports_publication_strict_config_and_immutable_revisions():
    registry = RuleRegistry(default_registrations())
    assert registry.load([publication()], scope="live").rules[0].handler_key == "cpu_high_temperature"
    changed = publication()
    changed["definition"]["parameters"]["trigger_threshold"] = 90.0
    with pytest.raises(ValueError):
        registry.load([changed], scope="live")
    for path, value in [("trigger_threshold", True), ("trigger_threshold", float("inf")), ("trigger_operator", "gte")]:
        invalid = deepcopy(DEFINITION)
        invalid["parameters"][path] = value
        with pytest.raises(ValueError):
            CpuDefinition.model_validate(invalid)
    invalid = deepcopy(DEFINITION)
    invalid["recovery"]["threshold"] = 80.0
    with pytest.raises(ValueError):
        CpuDefinition.model_validate(invalid)


def test_reported_threshold_does_not_override_configuration():
    e = observation(value=85, reported_threshold_value=90.0, reported_threshold_unit="C")
    assert handler().on_event(e, CpuState(), context()).decision == "ACTIVATE"
