"""Schema for the draft N42-17 correlation rule file."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationInfo, field_validator, model_validator

NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
EventField = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")]
WindowSeconds = Annotated[int, Field(gt=0, le=86400)]
CountThreshold = Annotated[int, Field(gt=0, le=10000)]
IncidentSeverity = Literal["CRITICAL", "MAJOR", "MINOR", "WARNING", "INFO"]


class _ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class RuleCount(_ConfigModel):
    mode: Literal["distinct", "state_changes"]
    field: EventField


class RuleAction(_ConfigModel):
    create_incident: bool
    incident_severity: IncidentSeverity
    title: NonEmptyText = Field(max_length=200)


class CorrelationRule(_ConfigModel):
    rule_id: NonEmptyText = Field(max_length=128)
    name: NonEmptyText = Field(max_length=120)
    description: NonEmptyText | None = Field(default=None, max_length=1000)
    enabled: bool = False
    window_seconds: WindowSeconds
    threshold: CountThreshold
    group_by: list[EventField] = Field(min_length=1)
    match: dict[EventField, NonEmptyText] = Field(min_length=1)
    count: RuleCount | None = None
    action: RuleAction

    @model_validator(mode="after")
    def validate_enabled_fields(self, info: ValidationInfo) -> "CorrelationRule":
        if self.enabled:
            supported = (info.context or {}).get("supported_event_fields")
            if supported is None:
                raise ValueError("enabled rules require supported_event_fields from the producer contract")
            required = set(self.group_by) | set(self.match)
            if self.count is not None:
                required.add(self.count.field)
            missing = required - set(supported)
            if missing:
                raise ValueError(f"enabled rule references unsupported event fields: {', '.join(sorted(missing))}")
        return self

    @field_validator("group_by")
    @classmethod
    def validate_group_fields(cls, fields: list[str]) -> list[str]:
        if len(fields) != len(set(fields)):
            raise ValueError("group_by fields must be unique")
        return fields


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


class LinkFlapRule(_ConfigModel):
    rule_key: Literal["interface_link_flap"]
    version: Annotated[int, Field(gt=0)]
    name: NonEmptyText = Field(max_length=120)
    handler_key: Literal["link_flap"]
    handler_revision: NonEmptyText
    enabled: bool
    alert_severity: Annotated[int, Field(ge=0, le=7)]
    definition: LinkFlapDefinition

    @model_validator(mode="after")
    def validate_enabled_contract(self, info: ValidationInfo) -> "LinkFlapRule":
        if self.enabled:
            supported = (info.context or {}).get("supported_event_fields")
            required = {"device_id", "interface_name", "interface_state", "interface_layer", "event_time"}
            if supported is None or not required <= set(supported):
                raise ValueError("enabled LinkFlap needs a verified producer field contract")
        return self


class RuleConfiguration(_ConfigModel):
    version: NonEmptyText = Field(max_length=64)
    rules: list[CorrelationRule | LinkFlapRule] = Field(min_length=1)

    @field_validator("rules")
    @classmethod
    def validate_rule_ids(cls, rules: list[CorrelationRule | LinkFlapRule]) -> list[CorrelationRule | LinkFlapRule]:
        rule_ids = [rule.rule_id if isinstance(rule, CorrelationRule) else rule.rule_key for rule in rules]
        if len(rule_ids) != len(set(rule_ids)):
            raise ValueError("rule_id values must be unique")
        return rules
