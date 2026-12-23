from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID
import pytest
from pydantic import ValidationError
from app.handlers.bgp_peer_down import BgpPeerDownHandler
from app.models.bgp_rule import BgpParameters, BgpState
from app.models.normalized_event import NormalizedEvent
from app.services.handler_contract import EvaluationContext, GroupIdentity, validate_result

BASE = datetime(2026, 12, 3, tzinfo=timezone.utc)
DEVICE = UUID(int=1)
GROUP = GroupIdentity(
    "bgp_peer_down",
    "1",
    "1",
    "live",
    (("device_id", str(DEVICE)), ("routing_instance", "VRF-A"), ("peer_ip", "192.0.2.10")),
)


def context(at=100, **kwargs):
    return EvaluationContext(
        GROUP, BASE + timedelta(seconds=at), BASE + timedelta(seconds=at), timer_allowed=True, safe_since=BASE, **kwargs
    )


def event(at, state="DOWN", number=1):
    return NormalizedEvent(
        event_id=UUID(int=number),
        event_type="bgp_session_observation",
        event_time=BASE + timedelta(seconds=at),
        time_status="parsed",
        received_at=BASE + timedelta(seconds=at + 1),
        device_id=DEVICE,
        correlation_scope="live",
        fields={"peer_ip": "192.0.2.10", "routing_instance": "VRF-A", "session_state": state},
        normalization_schema_version=1,
        parser_revision="test",
        source_metadata={"bgp_profile": "lab-adjchange-v1", "bgp_profile_verified": True},
    )


@pytest.mark.parametrize("at", [29, 30])
def test_established_at_or_before_deadline(at):
    h = BgpPeerDownHandler()
    initial = h.initialize(context())
    waiting = h.on_event(event(0), initial, context())
    assert initial.phase == "UNKNOWN"
    result = h.on_event(event(at, "ESTABLISHED", 2), waiting.new_state, context())
    assert result.decision == "NONE"
    assert result.new_state.phase == "ESTABLISHED"


def test_activate_then_recover_and_validate():
    h = BgpPeerDownHandler()
    waiting = h.on_event(event(0), h.initialize(context()), context()).new_state
    active = h.on_time(waiting, context(30))
    validate_result(h.metadata, active, waiting, context(30))
    assert active.decision == "ACTIVATE" and active.effective_at == BASE + timedelta(seconds=30)
    assert h.on_time(active.new_state, context()).decision == "NONE"
    recovered = h.on_event(event(31, "ESTABLISHED", 2), active.new_state, context())
    validate_result(h.metadata, recovered, active.new_state, context())
    assert recovered.decision == "RECOVER"
    assert recovered.effective_at == BASE + timedelta(seconds=31)
    assert BgpState.model_validate_json(active.new_state.model_dump_json()) == active.new_state


def test_repeat_keeps_deadline_and_requires_full_evidence():
    h = BgpPeerDownHandler()
    waiting = h.on_event(event(0), h.initialize(context()), context()).new_state
    repeated = h.on_event(event(10, number=2), waiting, context()).new_state
    assert repeated.deadline == waiting.deadline
    assert repeated.down_report_count == 2
    assert h.on_time(repeated, context()).evidence_ids == (UUID(int=1), UUID(int=2))
    assert h.on_event(event(31, "ESTABLISHED", 3), waiting, context()).reason_code == "PROCESS_DEADLINE_BEFORE_EVENT"


def test_gap_requires_new_down():
    h = BgpPeerDownHandler()
    waiting = h.on_event(event(0), h.initialize(context()), context()).new_state
    ctx = replace(context(), safe_since=BASE + timedelta(seconds=40), coverage_epoch=1)
    uncertain = h.on_time(waiting, ctx)
    assert uncertain.new_state.phase == "UNCERTAIN" and uncertain.new_state.deadline is None
    fresh = h.on_event(event(50, number=2), uncertain.new_state, ctx)
    assert fresh.next_check_at == BASE + timedelta(seconds=80)


def test_unsafe_timer_duplicate_and_wrong_group():
    h = BgpPeerDownHandler()
    waiting = h.on_event(event(0), h.initialize(context()), context()).new_state
    assert h.on_time(waiting, replace(context(), timer_allowed=False)).decision == "NONE"
    assert h.on_event(event(0), waiting, context()).new_state == waiting
    bad = event(1, number=2).model_copy(update={"device_id": UUID(int=2)})
    assert h.on_event(bad, waiting, context()).evaluation_status == "INCOMPLETE"
    assert not h.can_evict(waiting, context()).allowed


@pytest.mark.parametrize("value", [True, 0, 86401, "30"])
def test_config_rejects_invalid_hold(value):
    with pytest.raises(ValidationError):
        BgpParameters(hold_down_seconds=value)
