"""Strict versioned IP-conflict definition; observed reports are not device remediation."""

from typing import Literal
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class IpConflictParameters(StrictModel):
    window_seconds: int = Field(gt=0, le=86400)
    threshold_count: int = Field(gt=0, le=512)


class IpConflictRecovery(StrictModel):
    mode: Literal["quiet_period"]
    quiet_seconds: int = Field(gt=0, le=86400)


class IpConflictDefinition(StrictModel):
    subscribed_event_types: list[str]
    group_by: list[str]
    parameters: IpConflictParameters
    recovery: IpConflictRecovery

    @model_validator(mode="after")
    def contract(self):
        if self.subscribed_event_types != ["ip_conflict_observation"]:
            raise ValueError("invalid IP conflict subscription")
        if self.group_by != ["device_id", "vrf", "vlan_id", "duplicate_ip"]:
            raise ValueError("invalid IP conflict grouping")
        if self.recovery.quiet_seconds < self.parameters.window_seconds:
            raise ValueError("quiet period must cover the detection window")
        return self


class IpConflictLocator(StrictModel):
    event_id: UUID
    received_at: datetime


class IpConflictObservation(StrictModel):
    locator: IpConflictLocator
    event_time: datetime
    mac_address: str | None = None


class IpConflictState(StrictModel):
    version: int = Field(default=0, ge=0)
    phase: Literal["IDLE", "ACTIVE", "RECOVERED"] = "IDLE"
    observations: tuple[IpConflictObservation, ...] = ()
    last_time: datetime | None = None
    last_locator: IpConflictLocator | None = None
    activation_effective_at: datetime | None = None
    episode_started_at: datetime | None = None
    recovered_at: datetime | None = None
    deadline: datetime | None = None
    episode_event_count: int = Field(default=0, ge=0)
    last_closed_alert_id: str | None = None

    @model_validator(mode="after")
    def consistent(self):
        from app.models.normalized_event import NormalizedEvent

        for stamp in (
            self.last_time,
            self.activation_effective_at,
            self.episode_started_at,
            self.recovered_at,
            self.deadline,
        ):
            NormalizedEvent.require_utc(stamp)
        for row in self.observations:
            NormalizedEvent.require_utc(row.event_time)
            NormalizedEvent.require_utc(row.locator.received_at)
        if len(self.observations) > 512 or len({r.locator for r in self.observations}) != len(self.observations):
            raise ValueError("invalid IP conflict observation cache")
        if self.last_time is not None and self.last_locator is None:
            raise ValueError("last time requires a locator")
        if self.phase == "ACTIVE" and any(
            x is None for x in (self.last_time, self.deadline, self.activation_effective_at, self.episode_started_at)
        ):
            raise ValueError("active episode requires activation, input and deadline")
        if self.phase != "ACTIVE" and self.deadline is not None:
            raise ValueError("only active episode may have deadline")
        return self
