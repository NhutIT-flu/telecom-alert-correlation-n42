"""Synthetic cases from specs/001-correlation-input/contracts, without parser or DB."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.models.normalized_event import NormalizedEvent
from app.services.correlation_input import InputDecision, classify_link_flap_input
from app.store.correlation_events import project_pending_event
from app.services.source_coverage import CoverageSnapshot, CutoffDecision, advance_source_cutoff

TIME = datetime(2026, 11, 25, tzinfo=timezone.utc)
DEVICE = UUID("00000000-0000-4000-8000-000000000001")
EVENT = UUID("00000000-0000-4000-8000-000000000042")


def projection(**changes: object) -> NormalizedEvent:
    data: dict[str, object] = {
        "event_id": EVENT,
        "event_type": "interface_state_change",
        "event_time": TIME,
        "time_status": "parsed",
        "received_at": TIME + timedelta(seconds=1),
        "device_id": DEVICE,
        "correlation_scope": "live",
        "fields": {
            "interface_name": "GigabitEthernet0/0",
            "interface_state": "DOWN",
            "interface_layer": "physical",
        },
        "normalization_schema_version": 1,
        "parser_revision": "lab-cisco-v1",
    }
    data.update(changes)
    return NormalizedEvent.model_validate(data)


def decision(event: NormalizedEvent, *, verified: bool = True, cutoff: datetime = TIME) -> InputDecision:
    return classify_link_flap_input(event, scope="live", source_cutoff=cutoff, time_verified=verified)


def test_verified_event_applies_and_preserves_locator() -> None:
    event = projection()
    assert (event.event_id, event.received_at) == (EVENT, TIME + timedelta(seconds=1))
    assert decision(event) == InputDecision("APPLY")


def committed_row(**changes: object) -> dict[str, object]:
    event = projection()
    row: dict[str, object] = {
        "id": event.event_id,
        "received_at": event.received_at,
        "event_time": event.event_time,
        "time_status": event.time_status,
        "device_id": event.device_id,
        "event_type": event.event_type,
        "correlation_scope": event.correlation_scope,
        "normalization_status": "success",
        "correlation_status": "pending",
        "attributes": event.fields,
        "source_metadata": {"normalization_schema_version": 1, "parser_revision": "lab-cisco-v1"},
    }
    row.update(changes)
    return row


def test_projects_only_committed_pending_event_columns() -> None:
    event = project_pending_event(committed_row())
    assert event == projection(source_metadata=committed_row()["source_metadata"])
    assert decision(event) == InputDecision("APPLY")


@pytest.mark.parametrize(
    "changes",
    [
        {"normalization_status": "failed"},
        {"correlation_status": "processed"},
        {"source_metadata": {}},
        {"source_metadata": {"normalization_schema_version": 1}},
        {"attributes": ["not", "an", "object"]},
    ],
)
def test_rejects_unready_or_incomplete_stored_event(changes: dict[str, object]) -> None:
    with pytest.raises((ValueError, KeyError, ValidationError)):
        project_pending_event(committed_row(**changes))


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"device_id": None}, InputDecision("INVALID_FOR_RULE", "MISSING_DEVICE")),
        (
            {"fields": {"interface_layer": "physical", "interface_state": "DOWN"}},
            InputDecision("INVALID_FOR_RULE", "MISSING_GROUP_FIELD"),
        ),
        (
            {"fields": {"interface_name": "Gi0/0", "interface_state": "DOWN"}},
            InputDecision("INVALID_FOR_RULE", "AMBIGUOUS_INTERFACE_LAYER"),
        ),
        (
            {"fields": {"interface_name": "Gi0/0", "interface_state": "UNKNOWN", "interface_layer": "physical"}},
            InputDecision("INVALID_FOR_RULE", "INVALID_FIELD_VALUE"),
        ),
        ({"event_time": None, "time_status": "unknown"}, InputDecision("INVALID_FOR_RULE", "UNKNOWN_EVENT_TIME")),
        (
            {"correlation_scope": "replay:00000000-0000-4000-8000-000000000099"},
            InputDecision("NOT_APPLICABLE", "OUT_OF_SCOPE"),
        ),
        ({"event_type": None, "fields": {}}, InputDecision("NOT_APPLICABLE", "UNSUPPORTED_EVENT_TYPE")),
    ],
)
def test_rule_decisions_for_missing_or_unrelated_input(changes: dict[str, object], expected: InputDecision) -> None:
    assert decision(projection(**changes)) == expected


def test_protocol_layer_is_filtered_before_other_missing_fields() -> None:
    event = projection(device_id=None, fields={"interface_layer": "protocol"})
    assert decision(event) == InputDecision("NOT_APPLICABLE")


def inference_metadata() -> dict[str, object]:
    return {
        "time_inference": {
            "source_timestamp": "Nov 25 00:00:00",
            "added_components": ["year", "timezone"],
            "context_reference": "lab-inventory/device-clock-v1",
            "context_verified": True,
            "unique_utc": True,
            "clock_check_passed": True,
            "resolved_event_time": TIME.isoformat(),
        }
    }


def test_time_requires_verification_and_source_cutoff() -> None:
    event = projection(time_status="inferred", source_metadata=inference_metadata())
    assert decision(event, verified=False) == InputDecision("INVALID_FOR_RULE", "UNKNOWN_EVENT_TIME")
    assert decision(event, cutoff=TIME - timedelta(microseconds=1)) == InputDecision("DEFER", "NOT_FINALIZED_YET")
    assert decision(event, cutoff=TIME) == InputDecision("APPLY")
    with pytest.raises(ValueError, match="source_cutoff"):
        decision(event, cutoff=datetime(2026, 11, 25))


@pytest.mark.parametrize(
    "field",
    [
        "source_timestamp",
        "added_components",
        "context_reference",
        "context_verified",
        "unique_utc",
        "clock_check_passed",
        "resolved_event_time",
    ],
)
def test_inferred_time_requires_every_piece_of_evidence(field: str) -> None:
    metadata = inference_metadata()
    del metadata["time_inference"][field]
    assert decision(projection(time_status="inferred", source_metadata=metadata)) == InputDecision(
        "INVALID_FOR_RULE", "UNKNOWN_EVENT_TIME"
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"context_verified": "true"},
        {"unique_utc": False},
        {"clock_check_passed": False},
        {"source_timestamp": " "},
        {"added_components": []},
        {"context_reference": " "},
        {"resolved_event_time": (TIME + timedelta(seconds=1)).isoformat()},
        {"resolved_event_time": "2026-11-25T00:00:00"},
    ],
)
def test_inferred_time_rejects_unverified_or_conflicting_evidence(changes: dict[str, object]) -> None:
    metadata = inference_metadata()
    metadata["time_inference"].update(changes)
    assert decision(projection(time_status="inferred", source_metadata=metadata)).kind == "INVALID_FOR_RULE"


def test_missing_inference_evidence_is_not_replaced_by_received_time() -> None:
    assert decision(projection(time_status="inferred")).reason_code == "UNKNOWN_EVENT_TIME"


def test_projection_preserves_source_time_evidence() -> None:
    metadata = {"normalization_schema_version": 1, "parser_revision": "lab-cisco-v1", **inference_metadata()}
    projected = project_pending_event(committed_row(time_status="inferred", source_metadata=metadata))
    assert projected.source_metadata == metadata
    assert decision(projected).kind == "APPLY"


def coverage(**changes: object) -> CoverageSnapshot:
    data: dict[str, object] = {
        "now_utc": TIME + timedelta(minutes=1, seconds=3),
        "safe_received_through": TIME + timedelta(minutes=1),
        "heartbeat_fresh": True,
        "backlog_at_or_before_cutoff": False,
        "unresolved_gap": False,
        "clock_verified": True,
        "clock_margin_ms": 0,
    }
    data.update(changes)
    return CoverageSnapshot(**data)


def test_coverage_cutoff_applies_reorder_once_and_verified_margin() -> None:
    assert advance_source_cutoff(coverage()) == CutoffDecision(TIME + timedelta(minutes=1), True)
    assert advance_source_cutoff(coverage(clock_margin_ms=500)) == CutoffDecision(
        TIME + timedelta(minutes=1) - timedelta(milliseconds=500), True
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"safe_received_through": TIME + timedelta(seconds=59)},
        {"heartbeat_fresh": False},
        {"backlog_at_or_before_cutoff": True},
        {"unresolved_gap": True},
        {"clock_verified": False},
        {"clock_margin_ms": None},
        {"clock_margin_ms": -1},
        {"clock_margin_ms": True},
    ],
)
def test_unsafe_coverage_keeps_old_cutoff_but_blocks_timer(changes: dict[str, object]) -> None:
    old = TIME + timedelta(seconds=50)
    assert advance_source_cutoff(coverage(**changes), old) == CutoffDecision(old, False, "COVERAGE_UNSAFE")


@pytest.mark.parametrize(
    "changes",
    [
        {"event_time": TIME, "time_status": "unknown"},
        {"event_time": None, "time_status": "parsed"},
        {"received_at": datetime(2026, 11, 25)},
        {"correlation_scope": "replay:not-a-uuid"},
        {"normalization_schema_version": 0},
        {"event_type": None},
    ],
)
def test_rejects_broken_projection_shape(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        projection(**changes)
