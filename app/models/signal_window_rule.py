"""Strict versioned Signal definition; observed reports are not device remediation."""

from typing import Literal
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class SignalParameters(StrictModel):
    scenario: Literal["power_input_loss", "syn_flood"]
    window_seconds: int = Field(gt=0, le=86400)
    threshold_count: int = Field(gt=0, le=512)


class SignalRecovery(StrictModel):
    mode: Literal["quiet_period"]
    quiet_seconds: int = Field(gt=0, le=86400)


class SignalDefinition(StrictModel):
    subscribed_event_types: list[str]
    group_by: list[str]
    parameters: SignalParameters
    recovery: SignalRecovery

    @model_validator(mode="after")
    def contract(self):
        if self.subscribed_event_types != ["signal_window_observation"]:
            raise ValueError("invalid signal subscription")
        if self.group_by != ["device_id", "scenario", "profile", "subject"]:
            raise ValueError("invalid signal grouping")
        if (self.parameters.scenario == "power_input_loss") != (self.parameters.threshold_count == 1):
            raise ValueError("power requires one report and flood requires multiple reports")
        if self.recovery.quiet_seconds < self.parameters.window_seconds:
            raise ValueError("quiet period must cover the detection window")
        return self


class SignalLocator(StrictModel):
    event_id: UUID
    received_at: datetime


class SignalObservation(StrictModel):
    locator: SignalLocator
    event_time: datetime


class SignalState(StrictModel):
    version: int = Field(default=0, ge=0)
    phase: Literal["IDLE", "ACTIVE", "RECOVERED"] = "IDLE"
    observations: tuple[SignalObservation, ...] = ()
    last_time: datetime | None = None
    last_locator: SignalLocator | None = None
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
            raise ValueError("invalid signal observation cache")
        if self.last_time is not None and self.last_locator is None:
            raise ValueError("last time requires a locator")
        if self.phase == "ACTIVE" and any(
            x is None for x in (self.last_time, self.deadline, self.activation_effective_at, self.episode_started_at)
        ):
            raise ValueError("active episode requires activation, input and deadline")
        if self.phase != "ACTIVE" and self.deadline is not None:
            raise ValueError("only active episode may have deadline")
        return self


def valid_subject(fields):
    import re
    from ipaddress import ip_address

    profile = fields.get("profile")
    subject = fields.get("subject")
    if not isinstance(profile, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,80}", profile):
        return False
    if not isinstance(subject, str):
        return False
    placeholders = {"unknown", "none", "null", "n/a", "unconfigured"}
    if subject.lower() in placeholders or profile.lower() in placeholders:
        return False
    if fields.get("scenario") == "power_input_loss":
        return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}", subject))
    if fields.get("scenario") != "syn_flood" or "%" in subject:
        return False
    try:
        return str(ip_address(subject)) == subject
    except ValueError:
        return False
