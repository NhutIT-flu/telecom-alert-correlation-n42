"""Pure LinkFlap input decision; persistence of diagnostic/guard belongs to the worker."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from app.models.normalized_event import NormalizedEvent


@dataclass(frozen=True)
class InputDecision:
    kind: Literal["APPLY", "NOT_APPLICABLE", "INVALID_FOR_RULE", "DEFER"]
    reason_code: str | None = None


def has_source_time_evidence(event: NormalizedEvent, *, clock_verified: bool) -> bool:
    """Validate inference supplied by the trusted normalizer, never receive time.

    Parsed source time still requires the upstream clock check. Inferred time
    additionally requires a source timestamp and a unique, verified conversion
    whose resolved instant agrees with the committed event.
    """
    if clock_verified is not True or event.event_time is None:
        return False
    if event.time_status == "parsed":
        return True
    if event.time_status != "inferred":
        return False
    proof = event.source_metadata.get("time_inference")
    if not isinstance(proof, dict):
        return False
    for key in ("source_timestamp", "context_reference", "resolved_event_time"):
        if not isinstance(proof.get(key), str) or not proof[key].strip():
            return False
    if any(proof.get(key) is not True for key in ("context_verified", "unique_utc", "clock_check_passed")):
        return False
    components = proof.get("added_components")
    if not isinstance(components, list) or not components:
        return False
    if any(not isinstance(item, str) or item not in ("year", "timezone") for item in components):
        return False
    try:
        resolved = datetime.fromisoformat(proof["resolved_event_time"])
    except ValueError:
        return False
    return (
        resolved.tzinfo is not None
        and resolved.utcoffset() == timezone.utc.utcoffset(resolved)
        and resolved == event.event_time
    )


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

    if not has_source_time_evidence(event, clock_verified=time_verified):
        return InputDecision("INVALID_FOR_RULE", "UNKNOWN_EVENT_TIME")
    if event.event_time > source_cutoff:
        return InputDecision("DEFER", "NOT_FINALIZED_YET")
    return InputDecision("APPLY")


def classify_rule_input(event, rule, *, scope, source_cutoff, time_verified):
    """Per-candidate input validation for registered LinkFlap-family handlers.

    Extra required fields belong only to that candidate; an invalid candidate
    never short-circuits classification of another candidate in the workset.
    """
    from app.handlers.link_flap import LinkFlapHandler

    from app.handlers.bgp_peer_down import BgpPeerDownHandler
    from app.handlers.ip_conflict import IpConflictHandler

    if isinstance(rule.handler, IpConflictHandler):
        return classify_ip_conflict_input(event, scope=scope, source_cutoff=source_cutoff, time_verified=time_verified)

    if isinstance(rule.handler, BgpPeerDownHandler):
        return classify_bgp_input(event, scope=scope, source_cutoff=source_cutoff, time_verified=time_verified)
    if not isinstance(rule.handler, LinkFlapHandler):
        raise ValueError("registered handler requires an input/storage adapter")
    decision = classify_link_flap_input(
        event,
        scope=scope,
        source_cutoff=source_cutoff,
        time_verified=time_verified,
        interface_layer=rule.handler.interface_layer,
    )
    if decision.kind != "APPLY":
        return decision
    for name in rule.handler.metadata.required_fields:
        value = getattr(event, name) if name in ("device_id", "event_time") else event.fields.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            return InputDecision(
                "INVALID_FOR_RULE", "MISSING_TARGET_IP" if name == "target_ip" else "MISSING_GROUP_FIELD"
            )
        if name == "target_ip":
            from ipaddress import ip_address

            try:
                if not isinstance(value, str):
                    raise ValueError("target IP must be a string")
                ip_address(value)
            except ValueError:
                return InputDecision("INVALID_FOR_RULE", "INVALID_FIELD_VALUE")
    return decision


def classify_ip_conflict_input(event, *, scope, source_cutoff, time_verified):
    from ipaddress import ip_address

    if event.correlation_scope != scope or event.event_type != "ip_conflict_observation":
        return InputDecision("NOT_APPLICABLE", "UNSUPPORTED_EVENT_TYPE")
    if event.device_id is None:
        return InputDecision("INVALID_FOR_RULE", "MISSING_DEVICE")
    fields = event.fields
    vrf, vlan = fields.get("vrf"), fields.get("vlan_id")
    if not isinstance(vrf, str) or not vrf.strip():
        return InputDecision("INVALID_FOR_RULE", "MISSING_NETWORK_DOMAIN")
    if type(vlan) is not int or not 1 <= vlan <= 4094:
        return InputDecision("INVALID_FOR_RULE", "INVALID_VLAN")
    try:
        ip = ip_address(fields.get("duplicate_ip"))
    except (TypeError, ValueError):
        return InputDecision("INVALID_FOR_RULE", "INVALID_DUPLICATE_IP")
    if ip.version != 4:
        return InputDecision("INVALID_FOR_RULE", "UNSUPPORTED_IP_VERSION")
    if str(ip) != fields["duplicate_ip"]:
        return InputDecision("INVALID_FOR_RULE", "INVALID_DUPLICATE_IP")
    if not all(
        isinstance(event.source_metadata.get(name), str)
        and event.source_metadata[name].strip()
        and event.source_metadata[name] != "unconfigured"
        for name in ("network_domain_version", "network_domain_reference")
    ):
        return InputDecision("INVALID_FOR_RULE", "UNVERIFIED_NETWORK_DOMAIN")
    if not has_source_time_evidence(event, clock_verified=time_verified):
        return InputDecision("INVALID_FOR_RULE", "UNKNOWN_EVENT_TIME")
    if event.event_time > source_cutoff:
        return InputDecision("DEFER", "NOT_FINALIZED_YET")
    return InputDecision("APPLY")


def classify_bgp_input(event, *, scope, source_cutoff, time_verified):
    """Validate BGP observations separately from confirmed reason-only diagnostics."""
    from ipaddress import ip_address
    from uuid import UUID

    if event.correlation_scope != scope:
        return InputDecision("NOT_APPLICABLE", "OUT_OF_SCOPE")
    if event.event_type not in ("bgp_session_observation", "bgp_session_diagnostic"):
        return InputDecision("NOT_APPLICABLE", "UNSUPPORTED_EVENT_TYPE")
    fields = event.fields
    diagnostic = event.event_type == "bgp_session_diagnostic"
    if diagnostic and "session_state" in fields:
        return InputDecision("INVALID_FOR_RULE", "DIAGNOSTIC_MUST_NOT_OBSERVE_STATE")
    if diagnostic and not any(name in fields for name in ("related_event_id", "related_event_received_at")):
        return InputDecision("NOT_APPLICABLE", "UNLINKED_DIAGNOSTIC")
    if event.device_id is None:
        return InputDecision("INVALID_FOR_RULE", "MISSING_DEVICE")
    from app.services.bgp_profile import profile_proven

    if not profile_proven(event):
        return InputDecision("INVALID_FOR_RULE", "BGP_PROFILE_UNVERIFIED")
    instance = fields.get("routing_instance")
    if not isinstance(instance, str) or not instance.strip() or len(instance) > 255:
        return InputDecision("INVALID_FOR_RULE", "MISSING_GROUP_FIELD")
    try:
        peer = fields["peer_ip"]
        if not isinstance(peer, str) or str(ip_address(peer)) != peer:
            raise ValueError("noncanonical peer")
    except (KeyError, ValueError):
        return InputDecision("INVALID_FOR_RULE", "INVALID_PEER")
    if not bgp_peer_identity_supported(peer):
        return InputDecision("INVALID_FOR_RULE", "INSUFFICIENT_SESSION_IDENTITY")
    if "peer_as" in fields and (type(fields["peer_as"]) is not int or not 1 <= fields["peer_as"] <= 4294967295):
        return InputDecision("INVALID_FOR_RULE", "INVALID_PEER_AS")
    if "down_reason" in fields and fields["down_reason"] not in (
        "administrative_shutdown",
        "user_reset",
        "hold_timer_expired",
        "unknown",
    ):
        return InputDecision("INVALID_FOR_RULE", "INVALID_DOWN_REASON")
    if diagnostic:
        try:
            UUID(str(fields.get("related_event_id")))
            stamp = fields.get("related_event_received_at")
            stamp = datetime.fromisoformat(stamp) if isinstance(stamp, str) else stamp
            if not isinstance(stamp, datetime) or stamp.utcoffset() != timezone.utc.utcoffset(stamp):
                raise ValueError("invalid related locator")
        except (ValueError, TypeError):
            return InputDecision("INVALID_FOR_RULE", "INVALID_DIAGNOSTIC_LINK")
        if event.source_metadata.get("bgp_diagnostic_link_verified") is not True:
            return InputDecision("NOT_APPLICABLE", "DIAGNOSTIC_LINK_UNVERIFIED")
    elif fields.get("session_state") not in ("DOWN", "ESTABLISHED"):
        return InputDecision("INVALID_FOR_RULE", "INVALID_SESSION_STATE")
    if not has_source_time_evidence(event, clock_verified=time_verified):
        return InputDecision("INVALID_FOR_RULE", "UNKNOWN_EVENT_TIME")
    if event.event_time > source_cutoff:
        return InputDecision("DEFER", "NOT_FINALIZED_YET")
    return InputDecision("APPLY")


def bgp_peer_identity_supported(peer):
    """Revision1 has no local-endpoint key; link-local scopes are unsupported."""
    from ipaddress import ip_address

    address = ip_address(peer)
    mapped = getattr(address, "ipv4_mapped", None)
    return not (address.is_link_local or "%" in peer or (mapped is not None and mapped.is_link_local))
