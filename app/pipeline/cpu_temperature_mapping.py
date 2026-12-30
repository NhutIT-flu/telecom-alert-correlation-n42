"""Explicit collector and documented Cisco CPU sensor message profiles.

A collector can publish measured CPU temperatures in this documented syslog
envelope. Inventory identity/time checks remain in storage_mapping. Native alarms
without numeric CPU sensor observations are deliberately not translated.
"""

import math
import re

PROFILE = "n42-cpu-observation-v1"
NATIVE_PROFILE = "cisco-envmon-system-cpu-v1"
# Cisco IOS XE System Message Guide 17.10.x, ENVMON CPU_WARNING_OVERTEMP
# (CGS2520): this message names one system CPU temperature sensor, not a
# card/core index. Preserve that identity instead of inventing a physical slot.
_CISCO_CPU = re.compile(
    r"Warning: CPU temperature (?P<value>[0-9]{1,6})C exceeds threshold (?P<threshold>[0-9]{1,6})C\."
    r"(?: Please resolve system cooling immediately to prevent system damage\.?)?"
)
_OBSERVATION = re.compile(
    r"CPU component=(?P<component>[A-Za-z0-9_./:-]{1,255}) "
    r"sensor=(?P<sensor>[A-Za-z0-9_./:-]{1,255}) "
    r"temperature=(?P<value>-?[0-9]{1,6}(?:\.[0-9]{1,6})?) C"
    r"(?: threshold=(?P<threshold>-?[0-9]{1,6}(?:\.[0-9]{1,6})?) C)?"
)


def is_cpu_profile(event):
    return event.vendor == "cisco" and event.mnemonic in (
        "N42TEMP-5-CPU_OBSERVATION",
        "ENVMON-1-CPU_WARNING_OVERTEMP",
    )


def profile_for(event):
    return NATIVE_PROFILE if event.mnemonic == "ENVMON-1-CPU_WARNING_OVERTEMP" else PROFILE


def map_cpu_observation(event):
    if not is_cpu_profile(event):
        return None
    if profile_for(event) == NATIVE_PROFILE:
        match = _CISCO_CPU.fullmatch(event.message.strip())
        if match is None:
            return None
        return {
            "component_id": "system",
            "sensor_id": "cpu-temperature",
            "component_type": "cpu",
            "metric": "temperature",
            "temperature_value": float(match["value"]),
            "temperature_unit": "C",
            "reported_threshold_value": float(match["threshold"]),
            "reported_threshold_unit": "C",
        }
    match = _OBSERVATION.fullmatch(event.message.strip())
    if match is None:
        return None
    value = float(match["value"])
    if not math.isfinite(value):
        return None
    fields = {
        "component_id": match["component"],
        "sensor_id": match["sensor"],
        "component_type": "cpu",
        "metric": "temperature",
        "temperature_value": value,
        "temperature_unit": "C",
    }
    if match["threshold"] is not None:
        fields.update(reported_threshold_value=float(match["threshold"]), reported_threshold_unit="C")
    return fields
