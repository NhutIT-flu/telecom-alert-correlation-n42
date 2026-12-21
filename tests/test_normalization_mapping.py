from datetime import datetime, timedelta, timezone
from uuid import UUID
import pytest

from app.models.raw_event import RawEvent
from app.pipeline.source_context import SourceContext
from app.pipeline.storage_mapping import map_normalized_event
from app.receiver.consumer import normalize_raw_event
from app.services.correlation_input import classify_link_flap_input
from app.store.correlation_events import project_pending_event

NOW = datetime(2026, 12, 14, 5, tzinfo=timezone.utc)
DEVICE = UUID("00000000-0000-4000-8000-000000000001")


def raw_event(payload=None):
    return RawEvent(
        payload=payload
        or b"<134>Dec 14 12:00:00 lab-sw %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down",
        source_ip="127.0.0.1",
        received_at=NOW,
        channel="udp",
    )


def trusted_context():
    return SourceContext(
        device_id=DEVICE,
        hostname="lab-sw",
        timezone_name="+07:00",
        reference="lab-inventory-v1",
        reference_year=2026,
        clock_margin_ms=10,
        verified_until=NOW + timedelta(hours=1),
    )


def test_link_mapping_has_proven_identity_layer_and_time():
    raw = raw_event()
    context = trusted_context()
    event = normalize_raw_event(raw, source_timezone=context.source_timezone)
    mapped = map_normalized_event(raw, event, context=context)
    row = dict(mapped.event_row, id=event.id, received_at=raw.received_at)
    projected = project_pending_event(row)
    assert projected.event_type == "interface_state_change"
    assert projected.device_id == DEVICE
    assert projected.fields == {
        "interface_name": "GigabitEthernet0/1",
        "interface_state": "DOWN",
        "interface_layer": "physical",
    }
    assert projected.event_time == NOW
    assert (
        classify_link_flap_input(
            projected,
            scope="live",
            source_cutoff=NOW + timedelta(seconds=1),
            time_verified=True,
        ).kind
        == "APPLY"
    )
    assert mapped.event_row["severity"] == 6  # PRI remains authoritative, not vendor severity 3.


def test_unverified_time_and_device_are_not_invented():
    raw = raw_event()
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=SourceContext())
    assert mapped.event_row["device_id"] is None
    assert mapped.event_row["event_time"] is None
    assert mapped.event_row["time_status"] == "unknown"
    assert mapped.status == "partial"
    assert "UNKNOWN_EVENT_TIME" in mapped.diagnostics


def test_fallback_has_no_event_and_preserves_reason():
    raw = raw_event(b"bad log")
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=SourceContext())
    assert mapped.status == "failed"
    assert mapped.event_row is None
    assert mapped.error == "missing_pri"


def test_unknown_type_has_empty_business_fields_and_parser_metadata():
    raw = raw_event(b"<134>Dec 14 12:00:00 lab-host kernel: informational")
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=SourceContext())
    row = mapped.event_row
    assert row["event_type"] is None
    assert row["attributes"] == {}
    assert row["source_metadata"]["normalization_schema_version"] == 1
    assert row["source_metadata"]["parser_revision"]


def test_host_mismatch_does_not_bless_identity_or_inference():
    raw = raw_event()
    context = SourceContext(device_id=DEVICE, hostname="another-device", reference="lab", reference_year=2026)
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=context)
    assert mapped.event_row["device_id"] is None
    assert mapped.event_row["time_status"] == "unknown"


def test_protocol_layer_is_distinct_from_physical():
    raw = raw_event(
        b"<134>Dec 14 12:00:00 lab-sw %LINEPROTO-5-UPDOWN: Line protocol on Interface Gi0/1, changed state to down"
    )
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=trusted_context())
    assert mapped.event_row["attributes"].get("interface_layer") == "protocol"


def test_oversized_storage_field_becomes_raw_failure_not_worker_failure():
    raw = raw_event(b"<134>Dec 14 12:00:00 " + b"x" * 300 + b" kernel: hello")
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=SourceContext())
    assert mapped.event_row is None
    assert mapped.status == "failed"
    assert mapped.error == "storage_field_too_long:hostname"


def test_logical_link_interface_is_not_assumed_physical():
    for name in ("Vlan10", "Loopback0", "Bundle-Ether1", "Port-channel10", "GigabitEthernet0/1.100"):
        raw = raw_event(f"<134>Dec 14 12:00:00 lab-sw %LINK-3-UPDOWN: Interface {name}, changed state to down".encode())
        mapped = map_normalized_event(raw, normalize_raw_event(raw), context=trusted_context())
        assert "interface_layer" not in mapped.event_row["attributes"]
        assert "AMBIGUOUS_INTERFACE_LAYER" in mapped.diagnostics


def test_inferred_time_requires_explicit_source_timezone():
    raw = raw_event()
    context = SourceContext(device_id=DEVICE, hostname="lab-sw", reference="lab", reference_year=2026)
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=context)
    assert mapped.event_row["event_time"] is None
    assert mapped.event_row["time_status"] == "unknown"


@pytest.mark.parametrize("value", ["", "   ", 7])
def test_blank_or_nonstring_inventory_timezone_is_rejected(value):
    with pytest.raises(ValueError, match="timezone_name"):
        SourceContext(timezone_name=value)
