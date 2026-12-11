"""Typed projection of a committed event for correlation (001 contract v1).

Construct this from committed events and verified source metadata. Parser output alone
does not establish device_id, interface_layer, scope or inferred-time evidence.
"""

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class NormalizedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    event_id: UUID
    event_type: str | None
    event_time: datetime | None
    time_status: Literal["parsed", "inferred", "unknown"]
    received_at: datetime
    device_id: UUID | None
    correlation_scope: str
    fields: dict[str, Any]
    normalization_schema_version: int = Field(gt=0)
    parser_revision: str = Field(min_length=1)
    source_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("event_time", "received_at")
    @classmethod
    def require_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() != timezone.utc.utcoffset(value)):
            raise ValueError("event timestamps must be UTC and timezone-aware")
        return value

    @field_validator("correlation_scope")
    @classmethod
    def require_scope(cls, value: str) -> str:
        if value == "live":
            return value
        if value.startswith("replay:"):
            UUID(value.removeprefix("replay:"))
            return value
        raise ValueError("correlation_scope must be live or replay:<UUID>")

    @model_validator(mode="after")
    def require_time_consistency(self) -> "NormalizedEvent":
        if (self.time_status == "unknown") != (self.event_time is None):
            raise ValueError("unknown time must have no event_time; parsed/inferred time must have one")
        if self.event_type is None and self.fields:
            raise ValueError("unknown event_type must have empty fields")
        return self
