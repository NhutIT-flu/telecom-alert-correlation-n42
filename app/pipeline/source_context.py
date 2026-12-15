"""Trusted, local source inventory; request metadata cannot grant trust."""

from dataclasses import dataclass
from datetime import datetime, tzinfo
import ipaddress
import json
from pathlib import Path
from uuid import UUID

from app.models.raw_event import RawEvent
from app.receiver.consumer import parse_source_timezone


@dataclass(frozen=True)
class SourceContext:
    device_id: UUID | None = None
    hostname: str | None = None
    timezone_name: str | None = None
    reference: str = ""
    reference_year: int | None = None
    clock_margin_ms: int | None = None
    verified_until: datetime | None = None
    interface_layer: str | None = None

    def __post_init__(self):
        if self.timezone_name is not None and (
            not isinstance(self.timezone_name, str) or not self.timezone_name.strip()
        ):
            raise ValueError("timezone_name must be an explicit nonempty timezone")
        parse_source_timezone(self.timezone_name)
        if self.reference_year is not None and (
            type(self.reference_year) is not int or not 1 <= self.reference_year <= 9999
        ):
            raise ValueError("reference_year must be a valid year")
        if self.clock_margin_ms is not None and (type(self.clock_margin_ms) is not int or self.clock_margin_ms < 0):
            raise ValueError("clock_margin_ms must be a nonnegative integer")
        if self.verified_until is not None and self.verified_until.utcoffset() is None:
            raise ValueError("verified_until must be timezone-aware")
        if self.interface_layer not in (None, "physical", "protocol"):
            raise ValueError("invalid interface_layer")

    @property
    def source_timezone(self) -> tzinfo:
        return parse_source_timezone(self.timezone_name)

    def clock_valid(self, now: datetime) -> bool:
        return bool(
            self.reference
            and self.clock_margin_ms is not None
            and self.verified_until is not None
            and now < self.verified_until
        )

    def matches(self, hostname: str, source_ip: str) -> bool:
        # A missing hostname in a supported wire format falls back to transport IP.
        return self.device_id is not None and bool(self.reference) and hostname in (self.hostname, source_ip)


class SourceInventory:
    def __init__(self, entries=None, *, timezone_name="UTC"):
        self.entries = entries or {}
        self.default = SourceContext(timezone_name=timezone_name)

    @classmethod
    def from_file(cls, path: str | None, *, timezone_name="UTC"):
        if not path:
            return cls(timezone_name=timezone_name)
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("source inventory must be a list")
        entries = {}
        for original in data:
            item = dict(original)
            channel = item.pop("channel")
            if channel not in ("udp", "api", "file"):
                raise ValueError("unsupported inventory channel")
            source_ip = str(ipaddress.ip_address(item.pop("source_ip")))
            key = (channel, source_ip)
            if key in entries:
                raise ValueError("ambiguous inventory source")
            if item.get("device_id"):
                item["device_id"] = UUID(item["device_id"])
            if item.get("verified_until"):
                item["verified_until"] = datetime.fromisoformat(item["verified_until"])
            entries[key] = SourceContext(**item)
        return cls(entries, timezone_name=timezone_name)

    def resolve(self, raw: RawEvent) -> SourceContext:
        return self.entries.get((raw.channel, raw.source_ip), self.default)

    def clock_proof(self, now: datetime) -> tuple[bool, int]:
        contexts = list(self.entries.values())
        valid = bool(contexts) and all(context.clock_valid(now) for context in contexts)
        return valid, max((context.clock_margin_ms or 0 for context in contexts), default=0)
