"""Versioned device registry metadata; API views never contain token digests."""

from datetime import datetime, timezone
import ipaddress
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.receiver.consumer import parse_source_timezone

Channel = Literal["udp", "api", "file"]
Vendor = Literal["cisco", "juniper", "huawei", "fortinet", "linux", "generic"]
Year = Annotated[int, Field(strict=True, ge=1, le=9999)]
Margin = Annotated[int, Field(strict=True, ge=0, le=300000)]
Status = Literal["active", "disabled"]
Layer = Literal["physical", "protocol"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TimePolicy(StrictModel):
    timezone_name: str = "UTC"
    reference_year: Year | None = Field(default_factory=lambda: datetime.now(timezone.utc).year)
    clock_margin_ms: Margin = 500
    clock_verified: Annotated[bool, Field(strict=True)] = True
    verified_until: datetime | None = None

    @field_validator("timezone_name")
    @classmethod
    def valid_timezone(cls, value):
        if not value.strip():
            raise ValueError("timezone_name must be explicit")
        parse_source_timezone(value)
        return value.strip()

    @field_validator("verified_until")
    @classmethod
    def valid_expiry(cls, value):
        if value is not None:
            if value.utcoffset() is None:
                raise ValueError("verified_until must be timezone-aware")
            return value.astimezone(timezone.utc)
        return None


class DeviceCreateRequest(TimePolicy):
    hostname: str = Field(min_length=1, max_length=255)
    status: Status = "active"
    vendor: Vendor | None = None
    description: str | None = Field(default=None, max_length=500)
    allowed_ips: list[str] = Field(default_factory=list, max_length=32)
    channels: list[Channel] = Field(default_factory=lambda: ["udp", "api", "file"], min_length=1)
    interface_layer: Layer | None = None

    @field_validator("hostname")
    @classmethod
    def valid_hostname(cls, value):
        value = value.strip()
        if not value or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("hostname cannot contain whitespace or controls")
        try:
            ipaddress.ip_address(value)
        except ValueError:
            return value
        raise ValueError("hostname must not be an IP address")

    @field_validator("description")
    @classmethod
    def valid_description(cls, value):
        if value is not None and "\x00" in value:
            raise ValueError("description cannot contain NUL")
        return value

    @field_validator("allowed_ips")
    @classmethod
    def valid_ips(cls, values):
        return list(dict.fromkeys(str(ipaddress.ip_address(value.strip())) for value in values))

    @field_validator("channels")
    @classmethod
    def unique_channels(cls, values):
        return list(dict.fromkeys(values))

    @model_validator(mode="after")
    def udp_needs_ip(self):
        if "udp" in self.channels and not self.allowed_ips:
            raise ValueError("UDP devices require at least one allowed IP")
        return self

    def to_metadata(self, *, actor):
        now = datetime.now(timezone.utc)
        return DeviceSourceMetadata(
            status=self.status,
            vendor=self.vendor,
            description=self.description,
            allowed_ips=self.allowed_ips,
            channels=self.channels,
            time_policy=TimePolicy(**{name: getattr(self, name) for name in TimePolicy.model_fields}),
            interface_layer=self.interface_layer,
            updated_at=now,
            updated_by=actor,
        ).model_dump(mode="json")


class DeviceUpdateRequest(StrictModel):
    hostname: str | None = None
    status: Status | None = None
    vendor: Vendor | None = None
    description: str | None = None
    allowed_ips: list[str] | None = None
    channels: list[Channel] | None = None
    timezone_name: str | None = None
    reference_year: Year | None = None
    clock_margin_ms: Margin | None = None
    clock_verified: Annotated[bool, Field(strict=True)] | None = None
    verified_until: datetime | None = None
    interface_layer: Layer | None = None

    @model_validator(mode="after")
    def nonnullable_fields(self):
        nullable = {"vendor", "description", "reference_year", "verified_until", "interface_layer"}
        if any(getattr(self, key) is None for key in self.model_fields_set - nullable):
            raise ValueError("nonnullable device field cannot be null")
        return self


class DeviceAuth(StrictModel):
    token_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", repr=False)
    token_prefix: str | None = None
    rotated_at: datetime | None = None


class DeviceSourceMetadata(StrictModel):
    registry_schema_version: Literal[1] = 1
    status: Status = "active"
    vendor: Vendor | None = None
    description: str | None = Field(default=None, max_length=500)
    allowed_ips: list[str] = Field(default_factory=list)
    channels: list[Channel] = Field(default_factory=list)
    auth: DeviceAuth = Field(default_factory=DeviceAuth)
    time_policy: TimePolicy = Field(default_factory=TimePolicy)
    interface_layer: Layer | None = None
    reference: str = "device-registry-v1"
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_by: str = "prototype-admin"

    @model_validator(mode="after")
    def metadata_constraints(self):
        # Reuse the public boundary rules for DB/cache hydration as well.
        validated = DeviceCreateRequest(
            hostname="metadata-check",
            status=self.status,
            vendor=self.vendor,
            description=self.description,
            allowed_ips=self.allowed_ips,
            channels=self.channels,
            interface_layer=self.interface_layer,
            **self.time_policy.model_dump(),
        )
        self.allowed_ips = validated.allowed_ips
        self.channels = validated.channels
        return self


class DeviceResponse(StrictModel):
    device_id: UUID
    hostname: str
    status: Status
    vendor: Vendor | None
    description: str | None
    allowed_ips: list[str]
    channels: list[Channel]
    token_prefix: str | None
    time_policy: TimePolicy
    interface_layer: Layer | None
    created_at: datetime
    updated_at: datetime


class DeviceCreatedResponse(DeviceResponse):
    device_token: str = Field(repr=False)


class DeviceListResponse(StrictModel):
    items: list[DeviceResponse]
    total: int


class TokenRotatedResponse(StrictModel):
    device_id: UUID
    hostname: str
    token_prefix: str
    device_token: str = Field(repr=False)
    rotated_at: datetime
