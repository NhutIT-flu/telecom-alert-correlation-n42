"""Project parser output onto the committed Storage v2/001 contract."""

from datetime import datetime, timezone
import re

from app.models.alert_event import AlertEvent
from app.models.raw_event import RawEvent
from app.pipeline.bgp_mapping import map_bgp_observation
from app.pipeline.contracts import MappedNormalization
from app.pipeline.source_context import SourceContext

PARSER_REVISION = "normalization-adapter-1"
PHYSICAL_INTERFACE = re.compile(
    r"(?:GigabitEthernet|TenGigabitEthernet|TenGigE|FastEthernet|Ethernet|HundredGigE|FortyGigE|Gi|Te|Fa|Eth|Hu|Fo)"
    r"[0-9]+(?:/[0-9]+)*",
    re.IGNORECASE,
)
SOURCE_TIMESTAMP = re.compile(
    r"(?:[A-Z][a-z]{2}\s+[0-9]{1,2}\s+[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?|[0-9]{4}-[0-9]{2}-[0-9]{2}T[^\s]+)"
)


def map_normalized_event(
    raw: RawEvent, event: AlertEvent, *, context: SourceContext, scope: str = "live"
) -> MappedNormalization:
    if event.parse_status == "fallback":
        return MappedNormalization("failed", event.parse_error or "fallback", None)
    diagnostics = []
    metadata = {
        "normalization_schema_version": 1,
        "parser_revision": PARSER_REVISION,
        "source_ip": raw.source_ip,
        "ingest_source": raw.channel,
        "parser_details": event.model_dump(mode="json", exclude={"id", "raw_payload", "message"}),
    }
    identity_known = context.matches(event.hostname, raw.source_ip)
    device_id = context.device_id if identity_known else None
    if not device_id:
        diagnostics.append("MISSING_DEVICE")
    event_time = None
    time_status = "unknown"
    if not event.timestamp_inferred and getattr(event, "timestamp_origin", None) == "PARSED":
        event_time, time_status = event.event_timestamp, "parsed"
    elif (
        identity_known
        and context.timezone_name is not None
        and context.reference_year == event.event_timestamp.astimezone(context.source_timezone).year
        and (
            context.unique_utc_for(event)
            if hasattr(context, "unique_utc_for")
            else isinstance(context.source_timezone, timezone)
        )
    ):
        timestamp = SOURCE_TIMESTAMP.search(event.raw_payload)
        if timestamp:
            event_time, time_status = event.event_timestamp, "inferred"
            metadata["time_inference"] = {
                "source_timestamp": timestamp.group(),
                "context_reference": context.reference,
                "resolved_event_time": event_time.isoformat(),
                "context_verified": True,
                "unique_utc": True,
                "clock_check_passed": context.clock_valid(raw.received_at),
                "added_components": ["year", "timezone"],
            }
    if time_status == "unknown":
        diagnostics.append("UNKNOWN_EVENT_TIME")
    if identity_known and hasattr(context, "is_clock_valid") and not context.is_clock_valid(datetime.now(timezone.utc)):
        event_time, time_status = None, "unknown"
        diagnostics.extend(["UNVERIFIED_DEVICE_CLOCK", "UNKNOWN_EVENT_TIME"])
        metadata.pop("time_inference", None)
    if context.device_id is not None and not identity_known:
        diagnostics.append("DEVICE_HOSTNAME_MISMATCH")
        metadata["expected_device_hostname"] = context.hostname

    fields = {}
    event_type = None
    from app.pipeline.cpu_temperature_mapping import is_cpu_profile, map_cpu_observation, profile_for

    if is_cpu_profile(event):
        observation = map_cpu_observation(event)
        if observation is None:
            diagnostics.append("CPU_PROFILE_UNSUPPORTED")
        else:
            event_type = "cpu_temperature_observation"
            fields.update(observation)
            metadata["cpu_temperature_profile"] = profile_for(event)
            metadata["parser_revision"] = "normalization-cpu-observation-1"
    elif event.category == "link_status":
        event_type = "interface_state_change"
        for old, new in (("interface", "interface_name"), ("state", "interface_state")):
            value = getattr(event, old, None)
            if value is not None:
                fields[new] = value
        mnemonic = event.mnemonic or ""
        layer = None
        if event.vendor == "cisco":
            if mnemonic.startswith("LINEPROTO-"):
                layer = "protocol"
            elif mnemonic.startswith(("LINK-", "PKT_INFRA-LINK-", "ETHPORT-")) and PHYSICAL_INTERFACE.fullmatch(
                fields.get("interface_name", "")
            ):
                layer = "physical"
        if layer is None and identity_known:
            if (
                event.vendor == "juniper"
                and re.fullmatch(r"DAEMON-[0-7]-SNMP_TRAP_LINK_(?:UP|DOWN)", event.mnemonic or "")
                and re.fullmatch(r"(?:ge|xe|et)-[0-9]+/[0-9]+/[0-9]+", fields.get("interface_name", ""))
            ):
                layer = "physical"
        if layer is None and identity_known:
            layer = context.interface_layer
        if layer:
            fields["interface_layer"] = layer
        else:
            diagnostics.append("AMBIGUOUS_INTERFACE_LAYER")
        if "interface_name" not in fields or "interface_state" not in fields:
            diagnostics.append("MISSING_GROUP_FIELD")
    elif event.vendor == "cisco" and event.mnemonic == "BGP-5-ADJCHANGE":
        observation = map_bgp_observation(event)
        if observation is None:
            diagnostics.append("BGP_PROFILE_UNSUPPORTED")
        else:
            event_type = "bgp_session_observation"
            fields.update(observation)
            metadata["bgp_profile"] = "lab-adjchange-v1"
    if event.parse_error:
        diagnostics.append(event.parse_error)
    status = "partial" if diagnostics or event.parse_status == "partial" else "success"
    diagnostics = list(dict.fromkeys(diagnostics))
    metadata["diagnostics"] = diagnostics
    row = {
        "id": event.id,
        "received_at": raw.received_at,
        "event_time": event_time,
        "time_status": time_status,
        "device_id": device_id,
        "event_type": event_type,
        "correlation_scope": scope,
        "normalization_status": status,
        "correlation_status": "pending",
        "attributes": fields,
        "source_metadata": metadata,
        "correlation_details": {},
        "source_ip": event.source_ip,
        "hostname": context.hostname if identity_known and event.hostname == raw.source_ip else event.hostname,
        "facility": event.facility,
        "severity": event.severity,
        "vendor": event.vendor,
        "program": event.program,
        "mnemonic": event.mnemonic,
        "category": event.category,
        "message": event.message,
    }
    for field, limit in (("hostname", 255), ("vendor", 30), ("program", 100), ("mnemonic", 100), ("category", 50)):
        if row[field] is not None and len(row[field]) > limit:
            return MappedNormalization("failed", "storage_field_too_long:" + field, None)
    return MappedNormalization(status, event.parse_error, row, tuple(diagnostics))
