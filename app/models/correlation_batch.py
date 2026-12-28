"""Durable batch helpers; receipts contain references and hashes, never raw logs."""

import hashlib
import json
from dataclasses import dataclass
from uuid import UUID

from app.models.normalized_event import NormalizedEvent
from app.services.rule_dispatcher import RuleCandidate
from app.services.sliding_window import GroupKey, canonical_rule_version

MAX_RECEIPT_BYTES = 1_048_576
# Two VARCHAR(100) owners can occupy 2,400 escaped JSON bytes; leave room for failure context and counters too.
RECEIPT_METADATA_RESERVE_BYTES = 4096


def receipt_json(value) -> str:
    """Use the same UTF-8 JSON representation for receipt admission, persistence and restore."""
    return json.dumps(value, separators=(",", ":"))


class BatchFailed(RuntimeError):
    """A durable failure barrier requires authorized recovery."""


class BatchShutdown(RuntimeError):
    """Rollback at the shutdown grace boundary; preserve work for restart."""


class BatchOwnerChanged(RuntimeError):
    """A committed CLOSE invalidated the planned revision; replan pending input."""


class BatchDeferred(RuntimeError):
    def __init__(self, event, rule_id, group, reason_code):
        super().__init__(reason_code)
        self.event, self.rule_id, self.group, self.reason_code = event, rule_id, group, reason_code


@dataclass(frozen=True)
class PlannedInput:
    event: NormalizedEvent
    candidates: tuple[RuleCandidate, ...]


def locator(event: NormalizedEvent) -> dict:
    return {"event_id": str(event.event_id), "received_at": event.received_at.isoformat()}


def fingerprint(event: NormalizedEvent) -> str:
    encoded = json.dumps(event.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def group_for(candidate: RuleCandidate, event: NormalizedEvent) -> GroupKey:
    rule = candidate.rule
    version = canonical_rule_version(rule.version)
    if rule.handler_key in ("bgp_peer_down", "ip_conflict"):
        from app.services.handler_contract import GroupIdentity

        return GroupIdentity(
            rule.rule_key,
            version,
            rule.handler_revision,
            event.correlation_scope,
            tuple(
                (name, str(event.device_id) if name == "device_id" else str(event.fields[name]))
                for name in rule.group_by
            ),
        )
    return GroupKey(
        rule.rule_key,
        version,
        rule.handler_revision,
        event.correlation_scope,
        event.device_id,
        event.fields["interface_name"],
    )


def input_guard(event: NormalizedEvent, rule_id: UUID | str, reason_code: str) -> dict:
    name = event.fields.get("interface_name")
    known_name = isinstance(name, str) and bool(name.strip())
    bgp = event.event_type in ("bgp_session_observation", "bgp_session_diagnostic")
    instance, peer = event.fields.get("routing_instance"), event.fields.get("peer_ip")
    known_bgp = bgp and all(isinstance(x, str) and x.strip() for x in (instance, peer))
    ip_group = {
        name: str(event.fields[name])
        for name in ("vrf", "vlan_id", "duplicate_ip")
        if event.fields.get(name) is not None
    }
    from ipaddress import IPv4Address

    try:
        valid_ip = str(IPv4Address(event.fields.get("duplicate_ip"))) == event.fields.get("duplicate_ip")
    except (ValueError, TypeError):
        valid_ip = False
    known_ip = (
        event.event_type == "ip_conflict_observation"
        and len(ip_group) == 3
        and valid_ip
        and isinstance(event.fields.get("vrf"), str)
        and bool(event.fields["vrf"].strip())
        and type(event.fields.get("vlan_id")) is int
        and 1 <= event.fields["vlan_id"] <= 4094
    )
    return {
        **(ip_group if known_ip else {}),
        **({"routing_instance": instance, "peer_ip": peer} if known_bgp else {}),
        "kind": "BLOCKED_FOR_QUIET",
        "rule_id": str(rule_id),
        "reason_code": reason_code,
        "scope_kind": (
            "group"
            if event.device_id and (known_name or known_bgp or known_ip)
            else ("device" if event.device_id else "scope")
        ),
        "device_id": str(event.device_id) if event.device_id else None,
        "interface_name": name if known_name else None,
        "causal_event_id": str(event.event_id),
        "causal_event_received_at": event.received_at.isoformat(),
        "raised_at": event.received_at.isoformat(),
        "released_at": None,
    }
