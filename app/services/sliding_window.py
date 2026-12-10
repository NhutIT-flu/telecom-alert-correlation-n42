"""Pure LinkFlap transition window over a complete source-time history slice.

The scheduler supplies committed observations and a baseline. This module does not
claim that RAM holds all history, commit results, or resolve source ordering.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID


class HistoryIncomplete(ValueError):
    """The caller cannot prove the baseline needed to count transitions."""


class AmbiguousOrdering(ValueError):
    """Conflicting observations have one timestamp without a verified sequence."""


@dataclass(frozen=True)
class GroupKey:
    rule_key: str
    config_version: int | str
    handler_revision: str
    correlation_scope: str
    device_id: UUID
    interface_name: str


def canonical_rule_version(value: int | str) -> int | str:
    """Keep opaque/zero-prefixed database revisions distinct from numeric ones."""
    if isinstance(value, str) and value.isdecimal() and str(int(value)) == value:
        return int(value)
    return value


@dataclass(frozen=True)
class Observation:
    group_key: GroupKey
    event_id: UUID
    event_time: datetime
    interface_state: Literal["UP", "DOWN"]
    received_at: datetime | None = None


@dataclass(frozen=True)
class WindowEvaluation:
    transition_event_ids: tuple[UUID, ...]
    count: int
    threshold_met: bool


@dataclass(frozen=True)
class AffectedEndpoint:
    event_time: datetime
    evaluation: WindowEvaluation


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timezone.utc.utcoffset(value):
        raise ValueError("source timestamps must be timezone-aware UTC")


def evaluate_link_flap_window(
    observations: list[Observation],
    *,
    group_key: GroupKey,
    as_of: datetime,
    window_seconds: int,
    min_transitions: int,
    history_complete: bool,
    transition_floor: datetime | None = None,
) -> WindowEvaluation:
    """Count UP↔DOWN transitions in ``(as_of-window_seconds, as_of]``.

    ``history_complete`` means the caller provided the necessary baseline and all
    observations through ``as_of``. A late event is evaluated by replaying the
    complete affected slice, including same-state observations.
    """
    if not history_complete:
        raise HistoryIncomplete("baseline or observations are incomplete")
    if type(window_seconds) is not int or window_seconds <= 0:
        raise ValueError("window_seconds must be a positive integer")
    if type(min_transitions) is not int or min_transitions <= 0:
        raise ValueError("min_transitions must be a positive integer")
    _require_utc(as_of)
    if transition_floor is not None:
        _require_utc(transition_floor)
        if transition_floor > as_of:
            raise ValueError("transition floor is after evaluation time")

    unique: dict[UUID, Observation] = {}
    for item in observations:
        _require_utc(item.event_time)
        if item.group_key != group_key:
            raise ValueError("observation belongs to a different group")
        if item.interface_state not in ("UP", "DOWN"):
            raise ValueError("invalid interface state")
        prior = unique.get(item.event_id)
        if prior is not None and prior != item:
            raise ValueError("conflicting duplicate event_id")
        unique[item.event_id] = item

    ordered = sorted((item for item in unique.values() if item.event_time <= as_of), key=lambda item: item.event_time)
    start = as_of - timedelta(seconds=window_seconds)
    if transition_floor is not None:
        start = max(start, transition_floor)
    previous_state: str | None = None
    previous_time: datetime | None = None
    transition_ids: list[UUID] = []
    for item in ordered:
        if previous_time == item.event_time and previous_state != item.interface_state:
            raise AmbiguousOrdering("conflicting states at the same source timestamp")
        if previous_state is not None and item.interface_state != previous_state and item.event_time > start:
            transition_ids.append(item.event_id)
        previous_state, previous_time = item.interface_state, item.event_time
    return WindowEvaluation(tuple(transition_ids), len(transition_ids), len(transition_ids) >= min_transitions)


def episode_history(
    observations: tuple[Observation, ...], boundary: datetime | None, *, baseline_pruned: bool = False
) -> list[Observation]:
    """Use the recovery baseline until a newer retained baseline replaces it."""
    if boundary is None:
        return list(observations)
    _require_utc(boundary)
    baseline = max(
        (item for item in observations if item.event_time <= boundary), key=lambda item: item.event_time, default=None
    )
    if baseline is None:
        if baseline_pruned and observations and all(item.event_time > boundary for item in observations):
            return list(observations)
        raise HistoryIncomplete("episode boundary has no prior baseline")
    return [baseline, *(item for item in observations if item.event_time > boundary)]


def rebuild_affected_endpoints(
    observations: list[Observation],
    *,
    group_key: GroupKey,
    late_event_time: datetime,
    frontier: datetime,
    window_seconds: int,
    min_transitions: int,
    history_complete: bool,
) -> tuple[AffectedEndpoint, ...]:
    """Re-evaluate every affected source-time endpoint from complete history."""
    if not history_complete:
        raise HistoryIncomplete("late rebuild needs complete affected history")
    _require_utc(late_event_time)
    _require_utc(frontier)
    if late_event_time > frontier:
        raise ValueError("late event must be at or before the frontier")
    endpoints = sorted({item.event_time for item in observations if late_event_time <= item.event_time <= frontier})
    return tuple(
        AffectedEndpoint(
            endpoint,
            evaluate_link_flap_window(
                observations,
                group_key=group_key,
                as_of=endpoint,
                window_seconds=window_seconds,
                min_transitions=min_transitions,
                history_complete=True,
            ),
        )
        for endpoint in endpoints
    )
