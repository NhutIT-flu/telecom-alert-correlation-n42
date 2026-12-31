"""Validate immutable, database-published revisions before exposing a snapshot.

This module never reads a YAML fallback, imports configured code or writes rules.
The PostgreSQL adapter supplies rows; factories are registered by application code.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.handlers.link_flap import LinkFlapHandler
from app.models.rule_config import LinkFlapDefinition
from app.services.handler_contract import Handler
from app.services.sliding_window import _require_utc


class RegistryError(ValueError):
    """Invalid publication or missing revision; never use default configuration."""


class _RuleRow(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    id: UUID
    rule_key: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    handler_key: str = Field(min_length=1, max_length=100)
    handler_revision: str = Field(min_length=1, max_length=100)
    enabled: bool
    activated_at: datetime | None
    alert_severity: int | None = Field(ge=0, le=7)
    definition: dict[str, Any]


@dataclass(frozen=True)
class HandlerRegistration:
    handler_key: str
    handler_revision: str
    definition_schema: type[BaseModel]
    build: Callable[[BaseModel], Handler]
    supports_recovery: bool = False
    activation_supported: bool = True


@dataclass(frozen=True)
class RegisteredRule:
    rule_id: UUID
    rule_key: str
    version: str
    name: str
    handler_key: str
    handler_revision: str
    alert_severity: int
    enabled: bool
    activated_at: datetime
    definition_json: str
    subscribed_event_types: tuple[str, ...]
    group_by: tuple[str, ...]
    handler: Handler

    @property
    def definition(self) -> dict:
        """Return an independent copy, never a writable snapshot reference."""
        return json.loads(self.definition_json)


@dataclass(frozen=True)
class DraftRule:
    rule_id: UUID
    rule_key: str
    version: str
    definition_json: str


@dataclass(frozen=True)
class RegistrySnapshot:
    scope: str
    rules: tuple[RegisteredRule, ...]
    drafts: tuple[DraftRule, ...] = ()
    _by_id: Mapping = field(init=False, repr=False, compare=False)
    _by_event: Mapping = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        by_event: dict[str, list[RegisteredRule]] = {}
        for rule in self.rules:
            for event_type in rule.subscribed_event_types:
                by_event.setdefault(event_type, []).append(rule)
        object.__setattr__(self, "_by_id", MappingProxyType({rule.rule_id: rule for rule in self.rules}))
        object.__setattr__(self, "_by_event", MappingProxyType({key: tuple(value) for key, value in by_event.items()}))

    def by_id(self, rule_id: UUID) -> RegisteredRule:
        try:
            return self._by_id[rule_id]
        except KeyError as exc:
            raise RegistryError(f"required published revision unavailable: {rule_id}") from exc

    def subscribed(self, event_type: str | None) -> tuple[RegisteredRule, ...]:
        return self._by_event.get(event_type, ())


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class RuleRegistry:
    def stage(self, rows, *, scope, required_rule_ids=()):
        """Isolate validation history until the store's owner checks also pass."""
        candidate = type(self)(self._bindings.values())
        candidate._seen = self._seen.copy()
        candidate._activated = self._activated.copy()
        candidate._contents = self._contents.copy()
        candidate.load(rows, scope=scope, required_rule_ids=required_rule_ids)
        return candidate

    def __init__(self, registrations: Iterable[HandlerRegistration]):
        bindings = {}
        for registration in registrations:
            key = (registration.handler_key, registration.handler_revision)
            if key in bindings:
                raise RegistryError(f"duplicate handler registration: {key}")
            bindings[key] = registration
        self._bindings = MappingProxyType(bindings)
        self._seen: dict[tuple[str, str], tuple[UUID, str]] = {}
        self._contents: dict[UUID, str] = {}
        self._activated: dict[UUID, datetime] = {}
        self.snapshot: RegistrySnapshot | None = None

    def load(self, rows: Iterable[Mapping], *, scope: str, required_rule_ids: Iterable[UUID] = ()) -> RegistrySnapshot:
        """Build everything in staging; failed validation leaves the prior snapshot intact."""
        try:
            if scope != "live":
                if not scope.startswith("replay:"):
                    raise RegistryError("invalid registry scope")
                UUID(scope.removeprefix("replay:"))
            required = frozenset(required_rule_ids)
            rules, drafts = [], []
            seen, activated = self._seen.copy(), self._activated.copy()
            contents = self._contents.copy()
            row_ids, identities, enabled_keys = {}, {}, set()
            for raw in rows:
                row = _RuleRow.model_validate(dict(raw))
                if any(
                    not value.strip()
                    for value in (row.rule_key, row.version, row.name, row.handler_key, row.handler_revision)
                ):
                    raise RegistryError("blank publication identity")
                if row.activated_at is not None:
                    _require_utc(row.activated_at)
                elif row.enabled:
                    raise RegistryError("enabled revision requires activated_at")
                envelope = row.model_dump(mode="json")
                duplicate_key = _canonical(envelope)
                if row.id in row_ids:
                    if row_ids[row.id] != duplicate_key:
                        raise RegistryError("conflicting rows for one revision id")
                    continue
                row_ids[row.id] = duplicate_key
                key = (row.rule_key, row.version)
                if key in identities and identities[key] != row.id:
                    raise RegistryError("conflicting ids for one rule/version")
                identities[key] = row.id
                binding = self._bindings.get((row.handler_key, row.handler_revision))
                if binding is not None and not binding.activation_supported:
                    binding.definition_schema.model_validate(row.definition)
                    if row.alert_severity != 3 or row.enabled or row.activated_at is not None:
                        raise RegistryError(
                            "BGP revision must remain an unpublished Major draft until runtime gates pass"
                        )
                # Drafts are retained for review, never made executable. A required
                # checkpoint/receipt revision must be published even if disabled.
                if not row.enabled and row.activated_at is None:
                    if row.id in activated:
                        raise RegistryError("published revision cannot become an unpublished draft")
                    if row.id in required:
                        raise RegistryError("required revision is only an unpublished draft")
                    drafts.append(DraftRule(row.id, row.rule_key, row.version, _canonical(row.definition)))
                    continue
                binding = self._bindings.get((row.handler_key, row.handler_revision))
                if binding is None:
                    raise RegistryError(f"unsupported handler: {row.handler_key}/{row.handler_revision}")
                definition = binding.definition_schema.model_validate(row.definition)
                data = definition.model_dump(mode="json")
                handler = binding.build(definition.model_copy(deep=True))
                metadata = handler.metadata
                if row.handler_key == "signal_window" and row.rule_key != handler.definition.parameters.scenario:
                    raise RegistryError("signal scenario must match rule key")
                if (metadata.handler_key, metadata.handler_revision) != (row.handler_key, row.handler_revision):
                    raise RegistryError("handler metadata does not match published revision")
                if metadata.parameter_schema is not binding.definition_schema:
                    raise RegistryError("handler parameter schema mismatch")
                if any(
                    not callable(getattr(handler, operation, None))
                    for operation in ("initialize", "on_event", "on_time", "prune", "can_evict")
                ):
                    raise RegistryError("handler does not implement its operation contract")
                subscriptions, groups = data.get("subscribed_event_types"), data.get("group_by")
                if (
                    not isinstance(subscriptions, list)
                    or not subscriptions
                    or any(
                        not isinstance(value, str) or value not in metadata.supported_event_types
                        for value in subscriptions
                    )
                ):
                    raise RegistryError("unsupported event subscription")
                if (
                    not isinstance(groups, list)
                    or not groups
                    or any(not isinstance(value, str) or not value.strip() for value in groups)
                    or len(set(groups)) != len(groups)
                    or not set(metadata.required_group_fields) <= set(groups)
                ):
                    raise RegistryError("invalid handler grouping")
                if not binding.supports_recovery or data.get("recovery") is None:
                    raise RegistryError("published executable revision requires supported recovery")
                if row.alert_severity is None:
                    raise RegistryError("published revision requires alert severity")
                immutable = {key: value for key, value in envelope.items() if key not in ("enabled", "activated_at")}
                digest = hashlib.sha256(_canonical(immutable).encode()).hexdigest()
                identity = (row.id, digest)
                if key in seen and seen[key] != identity:
                    raise RegistryError("published rule/version is immutable; create a new version")
                if row.id in contents and contents[row.id] != digest:
                    raise RegistryError("published revision identity/content is immutable")
                if row.id in activated and activated[row.id] != row.activated_at:
                    raise RegistryError("first activation timestamp is immutable")
                seen[key], activated[row.id] = identity, row.activated_at
                contents[row.id] = digest
                if row.enabled:
                    if row.rule_key in enabled_keys:
                        raise RegistryError("multiple enabled revisions for one logical rule")
                    enabled_keys.add(row.rule_key)
                rules.append(
                    RegisteredRule(
                        row.id,
                        row.rule_key,
                        row.version,
                        row.name,
                        row.handler_key,
                        row.handler_revision,
                        row.alert_severity,
                        row.enabled,
                        row.activated_at,
                        _canonical(data),
                        tuple(dict.fromkeys(subscriptions)),
                        tuple(groups),
                        handler,
                    )
                )
            executable = {rule.rule_id for rule in rules}
            if not required <= executable:
                raise RegistryError("required published revisions are missing")
            snapshot = RegistrySnapshot(scope, tuple(rules), tuple(drafts))
        except RegistryError:
            raise
        except (ValidationError, ValueError, TypeError, AttributeError) as exc:
            raise RegistryError("invalid rule snapshot or handler definition") from exc
        self._seen, self._activated, self.snapshot = seen, activated, snapshot
        self._contents = contents
        return snapshot


def _build_link_flap(definition: LinkFlapDefinition) -> LinkFlapHandler:
    return LinkFlapHandler(
        definition.parameters.window_seconds,
        definition.parameters.min_transitions,
        definition.recovery.quiet_seconds,
        definition.parameters.interface_layer,
    )


def default_registrations() -> tuple[HandlerRegistration, ...]:
    from app.handlers.signal_window import SignalHandler
    from app.models.signal_window_rule import SignalDefinition
    from app.handlers.bgp_peer_down import BgpPeerDownHandler
    from app.models.bgp_rule import BgpDefinition
    from app.services.bgp_profile import lab_devices

    return (
        HandlerRegistration("signal_window", "1", SignalDefinition, SignalHandler, supports_recovery=True),
        HandlerRegistration("link_flap", "1", LinkFlapDefinition, _build_link_flap, supports_recovery=True),
        HandlerRegistration(
            "bgp_peer_down",
            "1",
            BgpDefinition,
            lambda definition: BgpPeerDownHandler(definition.parameters.hold_down_seconds),
            supports_recovery=True,
            activation_supported=bool(lab_devices()),
        ),
    )
