"""N42-37 source-time window cases from engine 002 and LinkFlap 003."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from app.services.sliding_window import (
    AmbiguousOrdering,
    GroupKey,
    HistoryIncomplete,
    Observation,
    rebuild_affected_endpoints,
    evaluate_link_flap_window,
)

T0 = datetime(2026, 12, 7, tzinfo=timezone.utc)
DEVICE = UUID("00000000-0000-4000-8000-000000000001")
GROUP = GroupKey("interface_link_flap", 1, "1", "live", DEVICE, "Gi0/0")


def obs(seconds: int, state: str, number: int, group: GroupKey = GROUP) -> Observation:
    return Observation(group, UUID(int=number), T0 + timedelta(seconds=seconds), state)


def evaluate(items: list[Observation], at: int, **options: object):
    return evaluate_link_flap_window(
        items,
        group_key=GROUP,
        as_of=T0 + timedelta(seconds=at),
        window_seconds=60,
        min_transitions=5,
        history_complete=True,
        **options,
    )


def test_boundary_excludes_exact_start_and_includes_end() -> None:
    just_inside = Observation(GROUP, UUID(int=4), T0 + timedelta(seconds=5, microseconds=1), "UP")
    items = [obs(0, "UP", 1), obs(5, "DOWN", 2), just_inside, obs(60, "UP", 3)]
    at_65 = evaluate(items, 65)
    assert at_65.transition_event_ids == (UUID(int=4),)
    assert at_65.count == 1
    at_60 = evaluate(items, 60)
    assert at_60.transition_event_ids == (UUID(int=2), UUID(int=4))
    assert evaluate(items, 59).transition_event_ids == (UUID(int=2), UUID(int=4))


def test_five_transition_window_excludes_left_at_60_and_61_seconds() -> None:
    def sequence(times: tuple[int, ...]) -> list[Observation]:
        return [obs(-1, "UP", 1)] + [
            obs(second, "DOWN" if index % 2 == 0 else "UP", index + 2) for index, second in enumerate(times)
        ]

    at_60 = sequence((0, 15, 30, 45, 60))
    at_61 = sequence((0, 15, 30, 45, 61))
    inside = sequence((1, 15, 30, 45, 60))
    assert evaluate(at_60, 60).count == 4
    assert evaluate(at_61, 61).count == 4
    assert evaluate(inside, 60).count == 5
    assert evaluate(inside, 60).threshold_met


def test_fifth_transition_activates_but_repeated_state_does_not_count() -> None:
    items = [
        obs(0, "UP", 1),
        obs(5, "DOWN", 2),
        obs(6, "DOWN", 3),
        obs(8, "UP", 4),
        obs(13, "DOWN", 5),
        obs(16, "UP", 6),
        obs(21, "DOWN", 7),
    ]
    assert not evaluate(items, 20).threshold_met
    result = evaluate(items, 21)
    assert result.count == 5 and result.threshold_met
    assert UUID(int=3) not in result.transition_event_ids


def test_groups_and_revisions_are_isolated() -> None:
    other = GroupKey("interface_link_flap", 2, "1", "live", DEVICE, "Gi0/0")
    assert (
        evaluate_link_flap_window(
            [obs(0, "DOWN", 3, other), obs(5, "UP", 4, other)],
            group_key=other,
            as_of=T0 + timedelta(seconds=5),
            window_seconds=60,
            min_transitions=5,
            history_complete=True,
        ).count
        == 1
    )
    assert evaluate([obs(0, "UP", 1), obs(5, "DOWN", 2)], 5).count == 1
    with pytest.raises(ValueError, match="different group"):
        evaluate([obs(0, "UP", 1), obs(5, "DOWN", 2, other)], 5)


def test_late_observation_rebuilds_affected_window() -> None:
    known = [
        obs(0, "UP", 1),
        obs(10, "DOWN", 2),
        obs(20, "UP", 3),
        obs(40, "DOWN", 4),
        obs(50, "UP", 5),
        obs(60, "UP", 6),
    ]
    assert evaluate(known, 60).count == 4
    corrected = evaluate(known + [obs(55, "DOWN", 7)], 60)
    assert corrected.count == 6 and corrected.threshold_met
    assert corrected.transition_event_ids[-2:] == (UUID(int=7), UUID(int=6))


def test_late_rebuild_checks_later_endpoints_not_only_arrival_time() -> None:
    known = [
        obs(0, "UP", 1),
        obs(10, "DOWN", 2),
        obs(20, "UP", 3),
        obs(40, "DOWN", 4),
        obs(50, "UP", 5),
        obs(60, "UP", 6),
    ]
    results = rebuild_affected_endpoints(
        known + [obs(55, "DOWN", 7)],
        group_key=GROUP,
        late_event_time=T0 + timedelta(seconds=55),
        frontier=T0 + timedelta(seconds=60),
        window_seconds=60,
        min_transitions=5,
        history_complete=True,
    )
    assert [(item.event_time, item.evaluation.count) for item in results] == [
        (T0 + timedelta(seconds=55), 5),
        (T0 + timedelta(seconds=60), 6),
    ]


def test_same_timestamp_conflict_requires_source_order() -> None:
    with pytest.raises(AmbiguousOrdering):
        evaluate([obs(0, "UP", 1), obs(5, "DOWN", 2), obs(5, "UP", 3)], 5)
    assert evaluate([obs(0, "UP", 1), obs(5, "DOWN", 2), obs(5, "DOWN", 3)], 5).count == 1


def test_duplicate_event_id_is_not_applied_twice() -> None:
    items = [obs(0, "UP", 1), obs(5, "DOWN", 2)]
    assert evaluate(items + [items[1]], 5).count == 1
    with pytest.raises(ValueError, match="conflicting duplicate"):
        evaluate(items + [obs(6, "UP", 2)], 6)


def test_missing_history_cannot_be_treated_as_empty_window() -> None:
    with pytest.raises(HistoryIncomplete):
        evaluate_link_flap_window(
            [obs(5, "DOWN", 2)],
            group_key=GROUP,
            as_of=T0 + timedelta(seconds=5),
            window_seconds=60,
            min_transitions=5,
            history_complete=False,
        )
