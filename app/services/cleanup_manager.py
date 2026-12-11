"""Separate cache eviction from pruning observations or deleting durable state."""

from collections.abc import Callable, MutableMapping
from collections.abc import Hashable
from typing import Protocol, TypeVar


class VersionedState(Protocol):
    @property
    def version(self) -> int: ...


GroupT = TypeVar("GroupT", bound=Hashable)
StateT = TypeVar("StateT", bound=VersionedState)


class CacheCapacityExceeded(RuntimeError):
    """No safe eviction is possible; the incoming event must stay pending."""


def make_cache_room(
    cache: MutableMapping[GroupT, StateT],
    *,
    capacity: int,
    can_evict_algorithm: Callable[[GroupT, StateT], bool],
    can_evict: Callable[[GroupT, int], bool],
) -> int:
    """Evict only expired algorithm state with durable lifecycle/idle approval.

    The store checks pending work, checkpoint generation and lifecycle under the
    single worker owner. No checkpoint, event or evidence is deleted here.
    """
    if len(cache) < capacity:
        return 0
    for group, checkpoint in list(cache.items()):
        if not can_evict_algorithm(group, checkpoint):
            continue
        if not can_evict(group, checkpoint.version):
            continue
        # An approval for a previous generation must not remove an updated entry.
        if cache.get(group) is not checkpoint:
            continue
        del cache[group]
        return 1
    raise CacheCapacityExceeded("cache full: no idle, checkpointed group is safe to evict")
