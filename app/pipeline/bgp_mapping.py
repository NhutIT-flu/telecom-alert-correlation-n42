"""Conservative adapter for the explicit BGP ADJCHANGE lab fixture profile."""

import ipaddress
import os
import re

from app.models.event import Event

_LAB_ADJCHANGE = re.compile(
    r"VRF (?P<instance>[A-Za-z0-9_.:-]{1,255}) neighbor " r"(?P<peer>\S+) (?P<state>Down|Established)"
)
_XRV_ADJCHANGE = re.compile(
    r"neighbor (?P<peer>\S+) (?P<state>Down|Up)"
    r"(?: - (?P<reason>[^\r\n]{1,255}?))?"
    r" \(VRF: (?P<instance>[A-Za-z0-9_.:-]{1,255})\) \(AS: (?P<asn>[0-9]{1,10})\)"
)


def map_bgp_observation(event: Event) -> dict[str, str | int] | None:
    """Map only an unambiguous lab observation; never infer a default VRF or state."""
    if event.vendor != "cisco" or event.category != "routing":
        return None
    xrv = event.mnemonic == "ROUTING-BGP-5-ADJCHANGE"
    if event.mnemonic not in ("BGP-5-ADJCHANGE", "ROUTING-BGP-5-ADJCHANGE"):
        return None
    match = (_XRV_ADJCHANGE if xrv else _LAB_ADJCHANGE).fullmatch(event.message.strip())
    if match is None:
        return None
    peer = match.group("peer")
    try:
        if str(ipaddress.ip_address(peer)) != peer:
            return None
    except ValueError:
        return None
    fields = {
        "routing_instance": match.group("instance"),
        "peer_ip": peer,
        "session_state": "DOWN" if match.group("state") == "Down" else "ESTABLISHED",
    }
    if xrv:
        asn = int(match.group("asn"))
        if not 1 <= asn <= 4294967295:
            return None
        if match.group("state") == "Up":
            # Enable only after the deployed XRv profile has verified Up semantics.
            if match.group("reason") or os.getenv("N42_BGP_XRV_UP_CONFIRMED", "false").lower() != "true":
                return None
        fields["peer_as"] = asn
        if match.group("state") == "Down":
            reason = match.group("reason")
            fields["down_reason"] = "administrative_shutdown" if reason == "Admin. shutdown" else "unknown"
            if reason:
                fields["reason_raw"] = reason
    return fields
