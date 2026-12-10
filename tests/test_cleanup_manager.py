"""Eviction permission must not remove a newer cache generation."""

from uuid import UUID

import pytest

from app.services.cleanup_manager import CacheCapacityExceeded, make_cache_room
from app.services.sliding_window import GroupKey
from app.workers.correlation import Checkpoint


def test_generation_update_cancels_eviction_permission() -> None:
    group = GroupKey("interface_link_flap", 1, "1", "live", UUID(int=1), "Gi0/0")
    cache = {group: Checkpoint(1, (), True)}
    updated = Checkpoint(2, (), True)

    def approve_then_update(key, version):
        assert version == 1
        cache[key] = updated
        return True

    with pytest.raises(CacheCapacityExceeded):
        make_cache_room(
            cache,
            capacity=1,
            can_evict_algorithm=lambda key, state: True,
            can_evict=approve_then_update,
        )
    assert cache[group] is updated


def test_store_failure_keeps_cache_unchanged() -> None:
    group = GroupKey("interface_link_flap", 1, "1", "live", UUID(int=1), "Gi0/0")
    checkpoint = Checkpoint(1, (), True)
    cache = {group: checkpoint}

    def fail(key, version):
        raise OSError("checkpoint lookup failed")

    with pytest.raises(OSError):
        make_cache_room(
            cache,
            capacity=1,
            can_evict_algorithm=lambda key, state: True,
            can_evict=fail,
        )
    assert cache[group] is checkpoint


def test_cleanup_uses_each_handler_policy_without_assuming_interface_state():
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class OtherState:
        version: int
        waiting: bool

    hot = OtherState(1, True)
    cold = OtherState(2, False)
    cache = {"session-waiting": hot, "session-idle": cold}
    checked = []

    def durable_guard(group, generation):
        checked.append((group, generation))
        return True

    assert (
        make_cache_room(
            cache, capacity=2, can_evict_algorithm=lambda group, state: not state.waiting, can_evict=durable_guard
        )
        == 1
    )
    assert cache == {"session-waiting": hot}
    assert checked == [("session-idle", 2)]
