"""N42-66 strict rule contract and bounded restart checkpoint."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.normalized_event import NormalizedEvent

GROUP_FIELDS = ("device_id", "component_id", "sensor_id")
EVENT_TYPE = "cpu_temperature_observation"
FiniteNumber = Annotated[float, Field(allow_inf_nan=False)]


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class CpuParameters(StrictModel):
    temperature_unit: Literal["C"]
    threshold_source: Literal["rule_config"]
    trigger_operator: Literal["gt"]
    trigger_threshold: FiniteNumber


class CpuRecovery(StrictModel):
    mode: Literal["observed_temperature"]
    operator: Literal["lte"]
    threshold: FiniteNumber


class CpuDefinition(StrictModel):
    subscribed_event_types: list[str]
    group_by: list[str]
    parameters: CpuParameters
    recovery: CpuRecovery

    @model_validator(mode="after")
    def contract(self):
        if self.subscribed_event_types != [EVENT_TYPE] or self.group_by != list(GROUP_FIELDS):
            raise ValueError("invalid CPU event subscription or grouping")
        if self.recovery.threshold >= self.parameters.trigger_threshold:
            raise ValueError("CPU recovery threshold must be below trigger threshold")
        return self


class CpuObservation(StrictModel):
    event_id: UUID
    received_at: datetime
    event_time: datetime
    value: FiniteNumber

    @field_validator("received_at", "event_time")
    @classmethod
    def utc(cls, value):
        return NormalizedEvent.require_utc(value)

    @classmethod
    def from_event(cls, event):
        return cls(
            event_id=event.event_id,
            received_at=event.received_at,
            event_time=event.event_time,
            value=event.fields["temperature_value"],
        )

    def locator(self):
        return {"event_id": str(self.event_id), "received_at": self.received_at.isoformat()}


class CpuState(StrictModel):
    version: int = Field(default=0, ge=0)
    active: bool = False
    observation_count: int = Field(default=0, ge=0)
    high_observation_count: int = Field(default=0, ge=0)
    episode_count: int = Field(default=0, ge=0)
    first: CpuObservation | None = None
    last: CpuObservation | None = None
    peak: FiniteNumber | None = None
    last_closed_alert_id: str | None = None

    @property
    def observations(self):
        """Bounded evidence retained in RAM, for the shared cache metrics contract."""
        if self.first is None:
            return ()
        return (self.first,) if self.first == self.last else (self.first, self.last)

    @model_validator(mode="after")
    def invariants(self):
        if self.observation_count == 0:
            if self.first is not None or self.last is not None or self.active or self.peak is not None:
                raise ValueError("empty CPU checkpoint cannot contain observations")
        elif self.first is None or self.last is None or self.peak is None:
            raise ValueError("CPU checkpoint needs first/last/peak")
        elif self.first.event_time > self.last.event_time or self.peak < self.last.value:
            raise ValueError("invalid CPU observation bounds")
        if not 0 <= self.episode_count <= self.high_observation_count <= self.observation_count:
            raise ValueError("invalid CPU checkpoint counters")
        if self.active and self.episode_count == 0:
            raise ValueError("active CPU checkpoint needs an episode")
        return self
