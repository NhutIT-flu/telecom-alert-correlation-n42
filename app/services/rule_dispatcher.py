"""Pure event fan-out; callers stage facts and own the atomic commit boundary."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TypeVar
from uuid import UUID

from app.models.normalized_event import NormalizedEvent
from app.services.rule_registry import RegisteredRule, RegistryError, RegistrySnapshot

ResultT = TypeVar("ResultT")


@dataclass(frozen=True)
class RuleCandidate:
    rule: RegisteredRule
    allow_new_group: bool

    @property
    def rule_id(self) -> UUID:
        return self.rule.rule_id


class RuleDispatcher:
    def __init__(self, snapshot: RegistrySnapshot):
        self.snapshot = snapshot

    def candidates(
        self, event: NormalizedEvent, *, owner_rule_ids: Mapping[str, UUID] | None = None
    ) -> tuple[RuleCandidate, ...]:
        if event.correlation_scope != self.snapshot.scope:
            return ()
        owners = owner_rule_ids or {}
        subscribed = self.snapshot.subscribed(event.event_type)
        keys = dict.fromkeys(rule.rule_key for rule in subscribed)
        result = []
        for key in keys:
            if key in owners:
                rule = self.snapshot.by_id(owners[key])
                if rule.rule_key != key:
                    raise RegistryError("owner revision belongs to a different logical rule")
                if event.event_type in rule.subscribed_event_types:
                    result.append(RuleCandidate(rule, False))
                continue
            enabled = [rule for rule in subscribed if rule.rule_key == key and rule.enabled]
            if len(enabled) > 1:
                raise RegistryError("ambiguous active revision")
            if enabled:
                result.append(RuleCandidate(enabled[0], True))
        return tuple(result)

    def dispatch(
        self,
        event: NormalizedEvent,
        visit: Callable[[RuleCandidate, NormalizedEvent], ResultT],
        *,
        owner_rule_ids: Mapping[str, UUID] | None = None,
    ) -> tuple[ResultT, ...]:
        """Visit all candidates once. A visitor stages facts; it must not commit per rule.

        Exceptions propagate so the worker can roll back the entire workset.
        Missing inputs are dispositions owned by the visitor, not dispatch errors.
        """
        return tuple(
            visit(candidate, event.model_copy(deep=True))
            for candidate in self.candidates(event, owner_rule_ids=owner_rule_ids)
        )
