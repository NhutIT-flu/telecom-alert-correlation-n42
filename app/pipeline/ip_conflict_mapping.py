"""Trusted, immutable network-domain inventory and KB-04 projection. No implicit VRF."""

import ipaddress
import json
import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _Domain(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    device_id: str
    vlan_id: int = Field(ge=1, le=4094)
    vrf: str = Field(min_length=1, max_length=255)


class _Inventory(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: str = Field(min_length=1, max_length=100)
    reference: str = Field(min_length=1, max_length=255)
    entries: list[_Domain]


@dataclass(frozen=True)
class NetworkDomainSnapshot:
    version: str
    reference: str
    entries: Mapping

    def __post_init__(self):
        object.__setattr__(self, "entries", MappingProxyType(dict(self.entries)))


def load_network_domains(path: str | None) -> NetworkDomainSnapshot:
    if not path:
        return NetworkDomainSnapshot("unconfigured", "unconfigured", {})
    data = _Inventory.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))
    entries = {}
    if not data.version.strip() or not data.reference.strip():
        raise ValueError("network context version/reference must not be blank")
    for row in data.entries:
        key = (UUID(row.device_id), row.vlan_id)
        if key in entries or row.vrf != row.vrf.strip() or not row.vrf:
            raise ValueError("ambiguous or invalid network domain")
        entries[key] = row.vrf
    return NetworkDomainSnapshot(data.version, data.reference, entries)


def canonical_mac(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[0-9a-fA-F]{4}\.){2}[0-9a-fA-F]{4}|(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}|"
        r"(?:[0-9a-fA-F]{2}-){5}[0-9a-fA-F]{2}",
        value,
    ):
        return None
    return re.sub(r"[.:-]", "", value).lower()


def map_ip_conflict(event, *, device_id: UUID | None, domains: NetworkDomainSnapshot) -> tuple[dict, tuple[str, ...]]:
    fields, diagnostics = {}, []
    try:
        ip = ipaddress.ip_address(event.duplicate_ip)
        if ip.version != 4:
            diagnostics.append("UNSUPPORTED_IP_VERSION")
        else:
            fields["duplicate_ip"] = str(ip)
    except (ValueError, TypeError):
        diagnostics.append("INVALID_DUPLICATE_IP")
    match = re.fullmatch(r"Vlan([0-9]+)", event.interface or "", flags=re.IGNORECASE)
    if match and 1 <= int(match[1]) <= 4094:
        fields["vlan_id"] = int(match[1])
        vrf = domains.entries.get((device_id, fields["vlan_id"]))
        if vrf is not None:
            fields["vrf"] = vrf
        else:
            diagnostics.append("MISSING_NETWORK_DOMAIN")
    else:
        diagnostics.append("INVALID_VLAN")
    fields["mac_address"] = canonical_mac(event.mac_address)
    if fields["mac_address"] is None:
        diagnostics.append("INVALID_MAC" if event.mac_address or event.parse_error == "invalid_mac" else "MISSING_MAC")
    return fields, tuple(diagnostics)
