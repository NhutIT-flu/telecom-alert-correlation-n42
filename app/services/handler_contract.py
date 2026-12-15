"""Pure handler boundary. No database, lifecycle writer or notification callback."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable
from datetime import datetime
from typing import Generic, Literal, Protocol, TypeVar
from uuid import UUID

from pydantic import BaseModel, TypeAdapter

from app.models.normalized_event import NormalizedEvent
from app.services.sliding_window import GroupKey, _require_utc

StateT = TypeVar("StateT")


@dataclass(frozen=True)
class GroupIdentity:
    """Generic grouping for handlers other than the legacy interface GroupKey."""

    rule_key: str
    config_version: int | str
    handler_revision: str
    correlation_scope: str
    values: tuple[tuple[str, str], ...]

    def __post_init__(self):
        if not isinstance(self.values, tuple) or any(
            not isinstance(pair, tuple) or len(pair) != 2 or any(not isinstance(v, str) for v in pair)
            for pair in self.values
        ):
            raise ValueError("group values must be immutable typed identity pairs")


@dataclass(frozen=True)
class HistoryPolicy:
    horizon_seconds: int | None
    lookback_seconds: int | None
    requires_baseline: bool = True
    max_rounds: int = 3
    max_observations: int = 20_000
    query_timeout_seconds: int = 2
    live_fact_history: bool = False

    def __post_init__(self):
        if type(self.live_fact_history) is not bool:
            raise ValueError("invalid history scope policy")
        for value in (self.horizon_seconds, self.lookback_seconds):
            if value is None and self.live_fact_history:
                continue
            if type(value) is not int or value <= 0:
                raise ValueError("invalid history time limit")
        for value in (
            self.max_rounds,
            self.max_observations,
            self.query_timeout_seconds,
        ):
            if type(value) is not int or value <= 0:
                raise ValueError("invalid history policy limit")
        if type(self.requires_baseline) is not bool:
            raise ValueError("invalid history baseline policy")


@dataclass(frozen=True)
class HandlerMetadata:
    handler_key: str
    handler_revision: str
    supported_event_types: tuple[str, ...]
    required_fields: tuple[str, ...]
    required_group_fields: tuple[str, ...]
    parameter_schema: type[BaseModel]
    state_schema: TypeAdapter
    state_schema_version: int
    supported_outcomes: tuple[str, ...]
    history_policy: HistoryPolicy
    state_validator: Callable[[object, EvaluationContext], None]
    result_validator: Callable[[RuleResult, object, EvaluationContext], None]

    def __post_init__(self):
        if not self.handler_key or not self.handler_revision:
            raise ValueError("handler identity required")
        if type(self.state_schema_version) is not int or self.state_schema_version <= 0:
            raise ValueError("state schema version required")
        for values in (
            self.supported_event_types,
            self.required_fields,
            self.required_group_fields,
            self.supported_outcomes,
        ):
            if not isinstance(values, tuple) or any(not isinstance(value, str) or not value for value in values):
                raise ValueError("metadata must contain immutable field declarations")
        if not isinstance(self.parameter_schema, type) or not issubclass(self.parameter_schema, BaseModel):
            raise ValueError("parameter schema must be registered application code")
        if (
            not isinstance(self.state_schema, TypeAdapter)
            or not callable(self.state_validator)
            or not callable(self.result_validator)
        ):
            raise ValueError("state schema and validator required")


@dataclass(frozen=True)
class EvaluationContext:
    group_key: GroupKey | GroupIdentity
    source_cutoff: datetime
    now_utc: datetime
    mode: Literal["live", "rebuild"] = "live"
    timer_allowed: bool = False
    safe_since: datetime | None = None
    signal_active: bool = False
    evaluation_time: datetime | None = None
    history: HistoryContext | None = None
    activation_floor: datetime | None = None
    coverage_epoch: int = 0

    def __post_init__(self):
        if not isinstance(self.group_key, (GroupKey, GroupIdentity)) or self.mode not in ("live", "rebuild"):
            raise ValueError("invalid handler identity or evaluation mode")
        for value in (self.source_cutoff, self.now_utc, self.safe_since, self.evaluation_time, self.activation_floor):
            if value is not None:
                _require_utc(value)
        if type(self.timer_allowed) is not bool or type(self.signal_active) is not bool:
            raise ValueError("handler coverage/lifecycle flags must be booleans")
        if type(self.coverage_epoch) is not int or self.coverage_epoch < 0:
            raise ValueError("handler coverage epoch must be a nonnegative integer")
        if self.coverage_epoch and self.safe_since is None:
            raise ValueError("coverage epoch requires a certified observation start")
        if self.history is not None:
            if not isinstance(self.history, HistoryContext):
                raise ValueError("invalid history context")
            facts = self.history.observations + ((self.history.baseline,) if self.history.baseline else ())
            if any(item.group_key != self.group_key for item in facts):
                raise ValueError("history belongs to a different group")


@dataclass(frozen=True)
class HistoryRequest:
    start: datetime
    end: datetime
    requires_baseline: bool = True

    def __post_init__(self):
        _require_utc(self.start)
        _require_utc(self.end)
        if self.start > self.end:
            raise ValueError("history range is reversed")
        if type(self.requires_baseline) is not bool:
            raise ValueError("invalid history baseline requirement")


@dataclass(frozen=True)
class HistoryFact:
    group_key: GroupKey | GroupIdentity
    event_id: UUID
    received_at: datetime
    event_time: datetime
    fields: tuple[tuple[str, str | int | float | bool | None], ...]

    def __post_init__(self):
        _require_utc(self.received_at)
        _require_utc(self.event_time)
        if not isinstance(self.event_id, UUID) or not isinstance(self.group_key, (GroupKey, GroupIdentity)):
            raise ValueError("invalid history identity")
        if not isinstance(self.fields, tuple) or any(
            not isinstance(pair, tuple)
            or len(pair) != 2
            or not isinstance(pair[0], str)
            or type(pair[1]) not in (str, int, float, bool, type(None))
            for pair in self.fields
        ):
            raise ValueError("history fields must contain immutable scalar values")


@dataclass(frozen=True)
class HistoryContext:
    requested_range: HistoryRequest
    observations: tuple[HistoryFact, ...] = ()
    baseline: HistoryFact | None = None
    episode_boundaries: tuple[datetime, ...] = ()
    completeness: Literal["complete", "incomplete"] = "incomplete"
    reason_code: str = "HISTORY_NOT_LOADED"

    def __post_init__(self):
        if not isinstance(self.requested_range, HistoryRequest) or self.completeness not in ("complete", "incomplete"):
            raise ValueError("invalid history context")
        if not isinstance(self.observations, tuple) or any(
            not isinstance(item, HistoryFact) for item in self.observations
        ):
            raise ValueError("history observations must be immutable")
        if self.baseline is not None and not isinstance(self.baseline, HistoryFact):
            raise ValueError("invalid history baseline")
        if not isinstance(self.episode_boundaries, tuple):
            raise ValueError("episode boundaries must be immutable")
        for instant in self.episode_boundaries:
            _require_utc(instant)


@dataclass(frozen=True)
class RuleResult(Generic[StateT]):
    new_state: StateT | None
    decision: Literal["NONE", "ACTIVATE", "RECOVER"] = "NONE"
    evaluation_status: Literal["READY", "NEEDS_HISTORY", "INCOMPLETE"] = "READY"
    evidence_ids: tuple[UUID, ...] = ()
    reason_code: str = "NO_CHANGE"
    effective_at: datetime | None = None
    outcome: str | None = None
    next_check_at: datetime | None = None
    history_request: HistoryRequest | None = None


@dataclass(frozen=True)
class PruneResult(Generic[StateT]):
    new_state: StateT
    removed_items: int = 0
    reason_code: str = "RETAINED"


@dataclass(frozen=True)
class EvictionDecision:
    allowed: bool = False
    reason_code: str = "POLICY_NOT_DEFINED"


class Handler(Protocol[StateT]):
    metadata: HandlerMetadata

    def initialize(self, context: EvaluationContext) -> StateT: ...
    def on_event(self, event: NormalizedEvent, state: StateT, context: EvaluationContext) -> RuleResult[StateT]: ...
    def on_time(self, state: StateT, context: EvaluationContext) -> RuleResult[StateT]: ...
    def prune(self, state: StateT, context: EvaluationContext) -> PruneResult[StateT]: ...
    def can_evict(self, state: StateT, context: EvaluationContext) -> EvictionDecision: ...


class SafeHandlerDefaults(Generic[StateT]):
    """Optional operations must never invent a recovery or authorize eviction."""

    def on_time(self, state: StateT, context: EvaluationContext) -> RuleResult[StateT]:
        return RuleResult(new_state=state)

    def prune(self, state: StateT, context: EvaluationContext) -> PruneResult[StateT]:
        return PruneResult(new_state=state)

    def can_evict(self, state: StateT, context: EvaluationContext) -> EvictionDecision:
        return EvictionDecision()


def validate_result(metadata: HandlerMetadata, result: RuleResult, original, context: EvaluationContext) -> None:
    """Schema/algorithm failures are execution errors, never a successful NONE."""
    if not isinstance(result, RuleResult) or result.decision not in ("NONE", "ACTIVATE", "RECOVER"):
        raise ValueError("invalid handler decision")
    if result.evaluation_status not in ("READY", "NEEDS_HISTORY", "INCOMPLETE"):
        raise ValueError("invalid evaluation status")
    if not isinstance(result.reason_code, str) or not result.reason_code.strip():
        raise ValueError("handler reason required")
    if result.outcome is not None and result.outcome not in metadata.supported_outcomes:
        raise ValueError("unsupported outcome")
    if not isinstance(result.evidence_ids, tuple) or any(not isinstance(item, UUID) for item in result.evidence_ids):
        raise ValueError("invalid evidence ids")
    if len(set(result.evidence_ids)) != len(result.evidence_ids):
        raise ValueError("duplicate evidence ids")
    for instant in (result.effective_at, result.next_check_at):
        if instant is not None:
            _require_utc(instant)
    if result.effective_at is not None and result.effective_at > context.source_cutoff:
        raise ValueError("result exceeds finalized source time")
    if result.evaluation_status != "READY":
        if result.decision != "NONE" or result.new_state is not None:
            raise ValueError("incomplete results cannot publish state or decision")
        if result.evaluation_status == "NEEDS_HISTORY" and not isinstance(result.history_request, HistoryRequest):
            raise ValueError("history request required")
        return
    if result.history_request is not None or result.new_state is None:
        raise ValueError("READY requires state and no history request")
    metadata.state_schema.validate_python(result.new_state, strict=True)
    metadata.state_validator(result.new_state, context)
    metadata.result_validator(result, original, context)
    if getattr(result.new_state, "version", None) != getattr(original, "version", None):
        raise ValueError("handler changed engine checkpoint generation")
    if len(metadata.state_schema.dump_json(result.new_state)) > 262_144:
        raise ValueError("handler state payload budget exceeded")
    if result.decision != "NONE" and (result.effective_at is None or not result.evidence_ids):
        raise ValueError("decision requires effective time and real evidence")
