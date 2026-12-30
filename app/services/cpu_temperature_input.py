"""Validate CPU-specific fields without interpreting free-text log messages."""

import math

from app.models.cpu_temperature import EVENT_TYPE
from app.services.correlation_input import InputDecision, has_source_time_evidence


def finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def classify_cpu_input(event, *, scope, source_cutoff, time_verified):
    if event.correlation_scope != scope:
        return InputDecision("NOT_APPLICABLE", "OUT_OF_SCOPE")
    if event.event_type != EVENT_TYPE:
        return InputDecision("NOT_APPLICABLE", "UNSUPPORTED_EVENT_TYPE")
    fields = event.fields
    if fields.get("component_type") is None or fields.get("metric") is None:
        return InputDecision("INVALID_FOR_RULE", "CPU_MISSING_METRIC_IDENTITY")
    if fields.get("component_type") != "cpu" or fields.get("metric") != "temperature":
        return InputDecision("NOT_APPLICABLE", "NOT_CPU_TEMPERATURE")
    if event.device_id is None:
        return InputDecision("INVALID_FOR_RULE", "MISSING_DEVICE")
    if any(
        not isinstance(fields.get(name), str)
        or not fields[name].strip()
        or fields[name] != fields[name].strip()
        or len(fields[name]) > 255
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in fields[name])
        for name in ("component_id", "sensor_id")
    ):
        return InputDecision("INVALID_FOR_RULE", "MISSING_GROUP_FIELD")
    if fields.get("temperature_unit") != "C":
        return InputDecision("INVALID_FOR_RULE", "CPU_INVALID_UNIT")
    value = fields.get("temperature_value")
    if not finite_number(value):
        return InputDecision("INVALID_FOR_RULE", "CPU_INVALID_VALUE")
    if "reported_threshold_value" in fields:
        threshold = fields["reported_threshold_value"]
        if not finite_number(threshold):
            return InputDecision("INVALID_FOR_RULE", "CPU_INVALID_REPORTED_THRESHOLD")
        if fields.get("reported_threshold_unit") != "C":
            return InputDecision("INVALID_FOR_RULE", "CPU_INVALID_UNIT")
    if not has_source_time_evidence(event, clock_verified=time_verified):
        return InputDecision("INVALID_FOR_RULE", "UNKNOWN_EVENT_TIME")
    if event.event_time > source_cutoff:
        return InputDecision("DEFER", "NOT_FINALIZED_YET")
    return InputDecision("APPLY")
