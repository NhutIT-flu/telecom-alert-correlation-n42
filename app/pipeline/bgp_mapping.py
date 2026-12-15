"""Conservative adapter for the explicit BGP ADJCHANGE lab fixture profile."""

import ipaddress
import re

from app.models.alert_event import AlertEvent


_LAB_ADJCHANGE = re.compile(
    r"VRF (?P<instance>[A-Za-z0-9_.:-]{1,255}) neighbor "
    r"(?P<peer>\S+) (?P<state>Down|Established)"
)


def map_bgp_observation(event: AlertEvent) -> dict[str, str] | None:
    """Map only an unambiguous lab observation; never infer a default VRF or state."""
    if event.vendor != "cisco" or event.category != "routing" or event.mnemonic != "BGP-5-ADJCHANGE":
        return None
    match = _LAB_ADJCHANGE.fullmatch(event.message.strip())
    if match is None:
        return None
    peer = match.group("peer")
    try:
        if str(ipaddress.ip_address(peer)) != peer:
            return None
    except ValueError:
        return None
    return {
        "routing_instance": match.group("instance"),
        "peer_ip": peer,
        "session_state": "DOWN" if match.group("state") == "Down" else "ESTABLISHED",
    }
