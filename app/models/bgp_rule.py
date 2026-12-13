"""Versioned, disabled-by-default BGP core configuration and checkpoint."""

from datetime import datetime
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.models.normalized_event import NormalizedEvent


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class BgpParameters(StrictModel):
    hold_down_seconds: int = Field(default=30, ge=1, le=86400)


class BgpRecovery(StrictModel):
    mode: Literal["observed_state"] = "observed_state"
    state: Literal["ESTABLISHED"] = "ESTABLISHED"


class BgpDefinition(StrictModel):
    subscribed_event_types: list[str]
    group_by: list[str]
    parameters: BgpParameters
    recovery: BgpRecovery

    @model_validator(mode="after")
    def check_contract(self):
        if self.subscribed_event_types != ["bgp_session_observation", "bgp_session_diagnostic"]:
            raise ValueError("invalid BGP subscriptions")
        if self.group_by != ["device_id", "routing_instance", "peer_ip"]:
            raise ValueError("invalid BGP grouping")
        return self


class Locator(StrictModel):
    event_id: UUID
    received_at: datetime

    @model_validator(mode="after")
    def utc(self):
        NormalizedEvent.require_utc(self.received_at)
        return self


class BgpObservation(StrictModel):
    locator: Locator
    event_time: datetime
    session_state: Literal["DOWN", "ESTABLISHED"]

    @model_validator(mode="after")
    def utc(self):
        NormalizedEvent.require_utc(self.event_time)
        return self


class BgpState(StrictModel):
    version: int = Field(default=0, ge=0)
    observations: tuple[BgpObservation, ...] = ()
    supporting_reasons: tuple[Locator, ...] = ()
    qualified_episode_count: int = Field(default=0, ge=0)
    activation_effective_at: datetime | None = None
    evidence_review_required: bool = False
    last_closed_alert_id: str | None = None
    phase: Literal["UNKNOWN", "ESTABLISHED", "WAITING", "UNCERTAIN", "ACTIVE"] = "UNKNOWN"
    started_at: datetime | None = None
    deadline: datetime | None = None
    start_locator: Locator | None = None
    last_locator: Locator | None = None
    last_time: datetime | None = None
    last_state: Literal["DOWN", "ESTABLISHED"] | None = None
    coverage_epoch: int = Field(default=0, ge=0)
    down_report_count: int = Field(default=0, ge=0)
    reason: str | None = None
    history_required: bool = False
    history_anchor: datetime | None = None

    @model_validator(mode="after")
    def invariants(self):
        for value in (
            self.started_at,
            self.deadline,
            self.last_time,
            self.activation_effective_at,
            self.history_anchor,
        ):
            NormalizedEvent.require_utc(value)
        if len(self.observations) + len(self.supporting_reasons) > 512:
            raise ValueError("BGP checkpoint evidence cache limit exceeded")
        locators = [item.locator for item in self.observations] + list(self.supporting_reasons)
        if len({(item.event_id, item.received_at) for item in locators}) != len(locators):
            raise ValueError("duplicate BGP evidence locator")
        if self.phase == "WAITING":
            if self.started_at is None or self.deadline is None or self.start_locator is None:
                raise ValueError("waiting requires a candidate")
            if self.deadline <= self.started_at:
                raise ValueError("invalid candidate deadline")
        elif self.deadline is not None:
            raise ValueError("only waiting has a deadline")
        return self
