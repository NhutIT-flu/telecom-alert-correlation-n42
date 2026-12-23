"""Synthetic lab profile tests; these fixtures are not a Cisco corpus."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from app.models.raw_event import RawEvent
from app.pipeline.source_context import SourceContext
from app.pipeline.storage_mapping import map_normalized_event
from app.receiver.consumer import normalize_raw_event
from app.services.correlation_input import classify_bgp_input
from app.store.correlation_events import project_pending_event

NOW = datetime(2026, 12, 14, 5, tzinfo=timezone.utc)
DEVICE = UUID("00000000-0000-4000-8000-000000000001")


def mapped(message: str, *, trusted: bool = True, second: int = 0):
    received_at = NOW + timedelta(seconds=second)
    raw = RawEvent(
        payload=(f"<189>Dec 14 12:00:{second:02d} lab-sw %BGP-5-ADJCHANGE: " + message).encode(),
        source_ip="127.0.0.1",
        received_at=received_at,
        channel="udp",
    )
    context = SourceContext(
        device_id=DEVICE if trusted else None,
        hostname="lab-sw",
        timezone_name="+07:00",
        reference="synthetic-inventory-v1",
        reference_year=2026,
        clock_margin_ms=10,
        verified_until=NOW + timedelta(hours=1),
    )
    return map_normalized_event(raw, normalize_raw_event(raw, source_timezone=context.source_timezone), context=context)


@pytest.mark.parametrize("state,expected", [("Down", "DOWN"), ("Established", "ESTABLISHED")])
def test_explicit_lab_bgp_observation_reaches_rule_input(state, expected):
    result = mapped(f"VRF blue neighbor 192.0.2.2 {state}")
    assert result.status == "success"
    assert result.event_row["event_type"] == "bgp_session_observation"
    assert result.event_row["attributes"] == {
        "routing_instance": "blue",
        "peer_ip": "192.0.2.2",
        "session_state": expected,
    }
    assert result.event_row["source_metadata"]["bgp_profile"] == "lab-adjchange-v1"
    event = project_pending_event(result.event_row)
    assert (
        classify_bgp_input(event, scope="live", source_cutoff=NOW + timedelta(seconds=1), time_verified=True).kind
        == "APPLY"
    )


@pytest.mark.parametrize(
    "message",
    [
        "neighbor 192.0.2.2 Down",
        "VRF blue neighbor 192.0.2.2 Up",
        "VRF blue neighbor bad-ip Down",
        "VRF blue neighbor 192.0.2.2 Down extra",
        "VRF blue neighbor 192.0.2.2 Established reason unknown",
    ],
)
def test_ambiguous_or_unrecognized_bgp_message_cannot_observe_session(message):
    result = mapped(message)
    assert result.status == "partial"
    assert result.event_row["event_type"] == "bgp_session_observation"
    assert "session_state" not in result.event_row["attributes"]
    assert "BGP_PROFILE_UNSUPPORTED" in result.diagnostics


def test_untrusted_device_does_not_gain_bgp_identity_or_source_time():
    result = mapped("VRF blue neighbor 192.0.2.2 Down", trusted=False)
    assert result.event_row["device_id"] is None
    assert result.event_row["event_time"] is None
    assert result.status == "partial"
    assert (
        classify_bgp_input(
            project_pending_event(result.event_row),
            scope="live",
            source_cutoff=NOW + timedelta(seconds=1),
            time_verified=False,
        ).kind
        == "INVALID_FOR_RULE"
    )


def test_mapped_down_can_activate_and_mapped_established_can_recover():
    from app.handlers.bgp_peer_down import BgpPeerDownHandler
    from app.services.handler_contract import EvaluationContext, GroupIdentity, validate_result

    down = project_pending_event(mapped("VRF blue neighbor 192.0.2.2 Down").event_row)
    established = project_pending_event(mapped("VRF blue neighbor 192.0.2.2 Established", second=31).event_row)
    group = GroupIdentity(
        "bgp_peer_down",
        "1",
        "1",
        "live",
        (("device_id", str(DEVICE)), ("routing_instance", "blue"), ("peer_ip", "192.0.2.2")),
    )
    handler = BgpPeerDownHandler(hold_down_seconds=30)
    context = EvaluationContext(
        group,
        NOW + timedelta(seconds=31),
        NOW + timedelta(seconds=31),
        timer_allowed=True,
        safe_since=NOW - timedelta(seconds=1),
    )
    waiting = handler.on_event(down, handler.initialize(context), context)
    assert waiting.new_state.phase == "WAITING"
    active = handler.on_time(waiting.new_state, context)
    validate_result(handler.metadata, active, waiting.new_state, context)
    assert active.decision == "ACTIVATE"
    recovered = handler.on_event(established, active.new_state, context)
    validate_result(handler.metadata, recovered, active.new_state, context)
    assert recovered.decision == "RECOVER"


def xrv_mapped(message):
    from app.models.event import Event

    raw = RawEvent(b"synthetic XRv fixture", "127.0.0.1", NOW, "udp")
    event = Event(
        received_at=NOW,
        event_timestamp=NOW,
        source_ip=raw.source_ip,
        hostname="lab-sw",
        vendor="cisco",
        category="routing",
        mnemonic="ROUTING-BGP-5-ADJCHANGE",
        message=message,
    )
    return map_normalized_event(raw, event, context=SourceContext())


def test_xrv_down_preserves_identity_and_reason():
    result = xrv_mapped("neighbor 192.0.2.2 Down - Admin. shutdown (VRF: default) (AS: 65002)")
    assert result.event_row["event_type"] == "bgp_session_observation"
    assert result.event_row["attributes"] == {
        "routing_instance": "default",
        "peer_ip": "192.0.2.2",
        "peer_as": 65002,
        "down_reason": "administrative_shutdown",
        "reason_raw": "Admin. shutdown",
    }
    assert result.event_row["source_metadata"]["bgp_profile"] == "cisco-xrv-adjchange-v1"
    assert not result.event_row["source_metadata"]["bgp_profile_verified"]
    assert "BGP_PROFILE_UNVERIFIED" in result.diagnostics


@pytest.mark.parametrize("state,expected", [("Down - Admin. shutdown", "DOWN"), ("Up", "ESTABLISHED")])
def test_xrv_udp_payload_normalizes_through_parser(state, expected, monkeypatch):
    monkeypatch.setenv("N42_BGP_XRV_UP_CONFIRMED", "true")
    raw = RawEvent(
        (
            "<189>lab-xr RP/0/0/CPU0:Dec 14 12:00:00.000 : bgp[200]: "
            f"%ROUTING-BGP-5-ADJCHANGE : neighbor 192.0.2.2 {state} (VRF: default) (AS: 65002)"
        ).encode(),
        "127.0.0.1",
        NOW,
        "udp",
    )
    context = SourceContext(timezone_name="+07:00")
    event = normalize_raw_event(raw, source_timezone=context.source_timezone)
    result = map_normalized_event(raw, event, context=context)
    assert result.event_row["event_type"] == "bgp_session_observation"
    assert "session_state" not in result.event_row["attributes"]
    assert "BGP_PROFILE_UNVERIFIED" in result.diagnostics


def test_xrv_up_requires_explicit_semantics_confirmation(monkeypatch):
    message = "neighbor 192.0.2.2 Up (VRF: default) (AS: 65002)"
    monkeypatch.delenv("N42_BGP_XRV_UP_CONFIRMED", raising=False)
    result = xrv_mapped(message)
    assert result.event_row["event_type"] == "bgp_session_observation"
    assert "BGP_PROFILE_UNSUPPORTED" in result.diagnostics
    monkeypatch.setenv("N42_BGP_XRV_UP_CONFIRMED", "true")
    assert "session_state" not in xrv_mapped(message).event_row["attributes"]


@pytest.mark.parametrize(
    "message",
    [
        "neighbor bad-ip Down (VRF: default) (AS: 65002)",
        "neighbor 192.0.2.2 Down (AS: 65002)",
        "neighbor 192.0.2.2 Down (VRF: default) (AS: 0)",
        "neighbor 192.0.2.2 Down (VRF: default) (AS: 4294967296)",
        "neighbor 192.0.2.2 Down (VRF: default) (AS: 65002) extra",
        "neighbor 192.0.2.2 Up - Admin. shutdown (VRF: default) (AS: 65002)",
    ],
)
def test_xrv_unsupported_profile_is_explicitly_partial(message, monkeypatch):
    monkeypatch.setenv("N42_BGP_XRV_UP_CONFIRMED", "true")
    result = xrv_mapped(message)
    assert result.status == "partial"
    assert result.event_row["event_type"] == "bgp_session_observation"
    assert "BGP_PROFILE_UNSUPPORTED" in result.diagnostics


def test_lab_profile_is_denied_without_explicit_device_acceptance(monkeypatch):
    monkeypatch.delenv("N42_BGP_LAB_DEVICE_IDS", raising=False)
    result = mapped("VRF blue neighbor 192.0.2.2 Down")
    assert result.status == "partial"
    assert "session_state" not in result.event_row["attributes"]
    assert (
        classify_bgp_input(
            project_pending_event(result.event_row),
            scope="live",
            source_cutoff=NOW + timedelta(seconds=1),
            time_verified=True,
        ).reason_code
        == "BGP_PROFILE_UNVERIFIED"
    )
