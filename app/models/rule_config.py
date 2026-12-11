"""Typed definition schema for database-published LinkFlap revisions."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

WindowSeconds = Annotated[int, Field(gt=0, le=86400)]
CountThreshold = Annotated[int, Field(gt=0, le=10000)]


class _ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LinkFlapParameters(_ConfigModel):
    window_seconds: WindowSeconds
    min_transitions: CountThreshold
    interface_layer: Literal["physical", "protocol"]


class LinkFlapRecovery(_ConfigModel):
    mode: Literal["quiet_period"]
    quiet_seconds: WindowSeconds


class LinkFlapDefinition(_ConfigModel):
    subscribed_event_types: list[Literal["interface_state_change"]] = Field(min_length=1, max_length=1)
    group_by: list[Literal["device_id", "interface_name"]] = Field(min_length=2, max_length=2)
    parameters: LinkFlapParameters
    recovery: LinkFlapRecovery

    @model_validator(mode="after")
    def validate_group_by(self) -> "LinkFlapDefinition":
        if self.group_by != ["device_id", "interface_name"]:
            raise ValueError("LinkFlap group_by must be [device_id, interface_name]")
        return self
