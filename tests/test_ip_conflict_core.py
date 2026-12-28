from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from app.handlers.ip_conflict import IpConflictHandler
from app.models.ip_conflict_rule import IpConflictDefinition
from app.models.normalized_event import NormalizedEvent
from app.services.handler_contract import EvaluationContext, GroupIdentity, validate_result
from tests.test_ip_conflict_definition import definition

T0 = datetime(2026, 12, 27, tzinfo=timezone.utc)
GROUP = GroupIdentity(
    "ip_conflict",
    1,
    "1",
    "live",
    (("device_id", str(UUID(int=1))), ("vrf", "default"), ("vlan_id", "100"), ("duplicate_ip", "10.10.5.100")),
)


def event(number=1, seconds=0, **fields):
    return NormalizedEvent(
        event_id=UUID(int=number),
        event_type="ip_conflict_observation",
        event_time=T0 + timedelta(seconds=seconds),
        time_status="parsed",
        received_at=T0 + timedelta(seconds=number),
        device_id=UUID(int=1),
        correlation_scope="live",
        fields={"vrf": "default", "vlan_id": 100, "duplicate_ip": "10.10.5.100", "mac_address": None, **fields},
        normalization_schema_version=1,
        parser_revision="fixture",
        source_metadata={"network_domain_version": "lab-1", "network_domain_reference": "fixture"},
    )


def context(seconds=1000, **kwargs):
    return EvaluationContext(
        GROUP,
        T0 + timedelta(seconds=seconds),
        T0 + timedelta(seconds=1000),
        safe_since=T0 - timedelta(seconds=1),
        timer_allowed=True,
        **kwargs,
    )


def handler(**params):
    return IpConflictHandler(IpConflictDefinition.model_validate(definition(**params)))


def apply(h, state, row):
    result = h.on_event(row, state, context())
    validate_result(h.metadata, result, state, context())
    return result


def test_first_report_missing_mac_activates_and_retry_is_idempotent():
    h = handler()
    state = h.initialize(context())
    result = apply(h, state, event())
    assert result.decision == "ACTIVATE"
    assert result.effective_at == T0
    assert result.new_state.episode_event_count == 1
    retry = apply(h, result.new_state, event())
    assert retry.new_state.episode_event_count == 1
    assert retry.evidence_ids == ()


@pytest.mark.parametrize("seconds,positive", [(59.999, True), (60, False), (60.001, False)])
def test_window_left_open(seconds, positive):
    h = handler(threshold_count=2)
    first = apply(h, h.initialize(context()), event())
    result = apply(h, first.new_state, event(2, seconds))
    assert (result.decision == "ACTIVATE") is positive


def test_mac_change_same_episode_and_quiet_boundary_event_first():
    h = handler()
    a = apply(h, h.initialize(context()), event()).new_state
    b = apply(h, a, event(2, 300, mac_address="aabbccdd5678"))
    assert b.decision == "NONE"
    assert b.new_state.deadline == T0 + timedelta(seconds=600)
    assert b.new_state.episode_event_count == 2
    assert h.on_time(b.new_state, context(599)).decision == "NONE"
    result = h.on_time(b.new_state, context(600))
    validate_result(h.metadata, result, b.new_state, context(600))
    assert result.decision == "RECOVER"
    assert result.outcome == "duplicate_reports_quiet"


def test_gap_cannot_count_as_quiet():
    h = handler()
    state = apply(h, h.initialize(context()), event()).new_state
    assert h.on_time(state, replace(context(400), timer_allowed=False)).decision == "NONE"
    assert h.on_time(state, replace(context(400), safe_since=T0 + timedelta(seconds=200))).decision == "NONE"


def test_full_quiet_interval_after_gap_can_end_observed_episode():
    h = handler()
    state = apply(h, h.initialize(context()), event()).new_state
    result = h.on_time(state, replace(context(500), safe_since=T0 + timedelta(seconds=200)))
    assert result.decision == "RECOVER"
    assert result.effective_at == T0 + timedelta(seconds=500)


def test_same_uuid_different_received_at_is_a_distinct_locator():
    h = handler(threshold_count=2)
    a = apply(h, h.initialize(context()), event()).new_state
    row = event().model_copy(update={"received_at": T0 + timedelta(seconds=2)})
    result = apply(h, a, row)
    assert result.decision == "ACTIVATE"
    assert result.new_state.episode_event_count == 2


def test_late_report_requests_proven_history():
    h = handler()
    state = apply(h, h.initialize(context()), event(1, 100)).new_state
    result = h.on_event(event(2, 50), state, context())
    assert result.evaluation_status == "NEEDS_HISTORY"
    assert result.new_state is None


def test_mismatched_group_is_rejected():
    h = handler()
    with pytest.raises(ValueError):
        apply(h, h.initialize(context()), event(vrf="other"))
