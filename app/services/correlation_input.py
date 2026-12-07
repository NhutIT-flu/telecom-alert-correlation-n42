"""Pure LinkFlap input decision; persistence of diagnostic/guard belongs to the worker."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from app.models.normalized_event import NormalizedEvent


@dataclass(frozen=True)
class InputDecision:
    kind: Literal["APPLY", "NOT_APPLICABLE", "INVALID_FOR_RULE", "DEFER"]
    reason_code: str | None = None


def classify_link_flap_input(
    event: NormalizedEvent,
    *,
    scope: str,
    source_cutoff: datetime,
    time_verified: bool,
    interface_layer: str = "physical",
) -> InputDecision:
    """Decide one candidate without inventing missing identity, layer or source time."""
    if source_cutoff.tzinfo is None or source_cutoff.utcoffset() != timezone.utc.utcoffset(source_cutoff):
        raise ValueError("source_cutoff must be timezone-aware UTC")
    if event.correlation_scope != scope:
        return InputDecision("NOT_APPLICABLE", "OUT_OF_SCOPE")
    if event.event_type != "interface_state_change":
        return InputDecision("NOT_APPLICABLE", "UNSUPPORTED_EVENT_TYPE")

    fields = event.fields
    layer = fields.get("interface_layer")
    if layer in ("physical", "protocol") and layer != interface_layer:
        return InputDecision("NOT_APPLICABLE")
    if layer not in ("physical", "protocol"):
        return InputDecision("INVALID_FOR_RULE", "AMBIGUOUS_INTERFACE_LAYER")

    if event.device_id is None:
        return InputDecision("INVALID_FOR_RULE", "MISSING_DEVICE")
    name = fields.get("interface_name")
    if not isinstance(name, str) or not name.strip():
        return InputDecision("INVALID_FOR_RULE", "MISSING_GROUP_FIELD")
    if fields.get("interface_state") not in ("UP", "DOWN"):
        return InputDecision("INVALID_FOR_RULE", "INVALID_FIELD_VALUE")

    if event.event_time is None or not time_verified:
        return InputDecision("INVALID_FOR_RULE", "UNKNOWN_EVENT_TIME")
    if event.event_time > source_cutoff:
        return InputDecision("DEFER", "NOT_FINALIZED_YET")
    return InputDecision("APPLY")
