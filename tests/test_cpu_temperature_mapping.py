"""Documented collector profile; fixtures do not claim native vendor provenance."""

from datetime import timedelta

import pytest

from app.models.raw_event import RawEvent
from app.pipeline.source_context import SourceContext
from app.pipeline.storage_mapping import map_normalized_event
from app.receiver.consumer import normalize_raw_event
from tests.test_cpu_temperature import T0, DEVICE


def mapped(value="85.0", *, trusted=True, component="RP0/CPU0", sensor="die0", unit="C", suffix="", second=0):
    raw = RawEvent(
        (
            f"<189>Dec 7 00:00:{second:02d} cpu-lab %N42TEMP-5-CPU_OBSERVATION: "
            f"CPU component={component} sensor={sensor} temperature={value} {unit}{suffix}"
        ).encode(),
        "127.0.0.1",
        T0 + timedelta(seconds=second + 1),
        "udp",
    )
    context = SourceContext(
        device_id=DEVICE if trusted else None,
        hostname="cpu-lab",
        timezone_name="UTC",
        reference="cpu-lab-profile-v1",
        reference_year=2026,
        clock_margin_ms=10,
        verified_until=T0 + timedelta(days=1),
    )
    event = normalize_raw_event(raw, source_timezone=context.source_timezone)
    return raw, map_normalized_event(raw, event, context=context)


def test_collector_profile_preserves_numeric_measurement_and_reported_threshold():
    raw, result = mapped(suffix=" threshold=90 C")
    assert result.status == "success"
    assert result.event_row["event_type"] == "cpu_temperature_observation"
    assert result.event_row["attributes"]["temperature_value"] == 85.0
    assert result.event_row["attributes"]["reported_threshold_value"] == 90.0
    assert result.event_row["source_metadata"]["cpu_temperature_profile"] == "n42-cpu-observation-v1"
    assert result.event_row["event_time"] == T0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"value": "NaN"},
        {"value": "true"},
        {"unit": "%"},
        {"unit": "F"},
        {"component": ""},
        {"suffix": " unexpected"},
        {"value": "85 chassis"},
    ],
)
def test_unsupported_observation_is_diagnostic_not_cpu_measurement(kwargs):
    _, result = mapped(**kwargs)
    assert result.event_row["event_type"] is None
    assert result.event_row["attributes"] == {}
    assert "CPU_PROFILE_UNSUPPORTED" in result.diagnostics


def test_profile_does_not_grant_device_or_time_trust():
    _, result = mapped(trusted=False)
    assert result.event_row["device_id"] is None
    assert result.event_row["event_time"] is None


def test_documented_cisco_envmon_cpu_message_has_explicit_system_sensor_identity():
    # Documented Cisco template with independently selected numeric test values.
    from app.pipeline.cpu_temperature_mapping import map_cpu_observation, profile_for

    raw = RawEvent(
        b"<185>Dec 7 00:00:00 cpu-lab %ENVMON-1-CPU_WARNING_OVERTEMP: "
        b"Warning: CPU temperature 85C exceeds threshold 80C.",
        "127.0.0.1",
        T0,
        "udp",
    )
    event = normalize_raw_event(raw)
    fields = map_cpu_observation(event)
    assert fields["component_id"] == "system" and fields["sensor_id"] == "cpu-temperature"
    assert fields["temperature_value"] == 85 and fields["reported_threshold_value"] == 80
    assert profile_for(event) == "cisco-envmon-system-cpu-v1"
    context = SourceContext(
        device_id=DEVICE,
        hostname="cpu-lab",
        timezone_name="UTC",
        reference="cisco-envmon-fixture-v1",
        reference_year=2026,
        clock_margin_ms=10,
        verified_until=T0 + timedelta(days=1),
    )
    result = map_normalized_event(raw, event, context=context)
    assert result.status == "success"
    assert result.event_row["event_type"] == "cpu_temperature_observation"
    assert result.event_row["source_metadata"]["cpu_temperature_profile"] == "cisco-envmon-system-cpu-v1"


@pytest.mark.parametrize(
    "body",
    [
        "Warning: Chassis temperature 85C exceeds threshold 80C.",
        "Warning: CPU temperature 85F exceeds threshold 80F.",
        "Warning: CPU temperature NaNC exceeds threshold 80C.",
        "Warning: CPU utilization 85% exceeds threshold 80%.",
        "Warning: CPU temperature 85C exceeds threshold 80C. extra conflicting sensor",
    ],
)
def test_native_profile_rejects_unsupported_or_ambiguous_measurements(body):
    from app.pipeline.cpu_temperature_mapping import map_cpu_observation

    raw = RawEvent(
        ("<185>Dec 7 00:00:00 cpu-lab %ENVMON-1-CPU_WARNING_OVERTEMP: " + body).encode(),
        "127.0.0.1",
        T0,
        "udp",
    )
    assert map_cpu_observation(normalize_raw_event(raw)) is None
