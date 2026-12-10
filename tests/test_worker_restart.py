"""N42-37 crash boundaries using a transactional store fake, not a DB claim."""

from datetime import datetime, timedelta, timezone
from uuid import UUID
from uuid import uuid4

import pytest

from app.models.normalized_event import NormalizedEvent
from app.services.correlation_input import InputDecision
from app.services.sliding_window import GroupKey, HistoryIncomplete, Observation, WindowEvaluation
from app.services.cleanup_manager import CacheCapacityExceeded
from app.workers.correlation import Checkpoint, CorrelationWorker, LateRebuildRequired

T0 = datetime(2026, 12, 7, tzinfo=timezone.utc)
DEVICE = UUID("00000000-0000-4000-8000-000000000001")
GROUP = GroupKey("interface_link_flap", 1, "1", "live", DEVICE, "Gi0/0")


def event(number: int, seconds: int, state: str) -> NormalizedEvent:
    return NormalizedEvent.model_validate(
        {
            "event_id": UUID(int=number),
            "event_type": "interface_state_change",
            "event_time": T0 + timedelta(seconds=seconds),
            "time_status": "parsed",
            "received_at": T0 + timedelta(seconds=seconds + 1),
            "device_id": DEVICE,
            "correlation_scope": "live",
            "fields": {"interface_name": "Gi0/0", "interface_state": state, "interface_layer": "physical"},
            "normalization_schema_version": 1,
            "parser_revision": "synthetic-v1",
        }
    )


class TransactionalStoreFake:
    def __init__(self, events: list[NormalizedEvent]) -> None:
        self.events = {(item.event_id, item.received_at): item for item in events}
        self.completed: set[tuple[UUID, datetime]] = set()
        self.checkpoints: dict[GroupKey, Checkpoint] = {}
        self.results: list[WindowEvaluation] = []
        self.fail_commit = False
        self.inflight: dict[tuple[UUID, datetime], UUID] = {}
        self.deferred: dict[tuple[UUID, datetime], str] = {}
        self.evictable: set[GroupKey] = set()

    def can_evict_group(self, group: GroupKey, expected_version: int, *, source_cutoff: datetime) -> bool:
        return group in self.evictable and self.checkpoints[group].version == expected_version

    def load_pending_event(self, event_id: UUID, received_at: datetime) -> NormalizedEvent | None:
        locator = (event_id, received_at)
        return None if locator in self.completed else self.events[locator]

    def load_checkpoint(self, group_key: GroupKey) -> Checkpoint:
        return self.checkpoints.get(group_key, Checkpoint(0, (), True))

    def claim_event(self, group_key: GroupKey, item: NormalizedEvent) -> UUID:
        locator = (item.event_id, item.received_at)
        return self.inflight.setdefault(locator, uuid4())

    def has_alert_history(self, group_key: GroupKey) -> bool:
        return False

    def defer_rebuild(self, group_key: GroupKey, item: NormalizedEvent, batch_id: UUID, reason_code: str) -> None:
        locator = (item.event_id, item.received_at)
        assert self.inflight[locator] == batch_id
        self.deferred[locator] = reason_code
        del self.inflight[locator]

    def finalize_input(
        self,
        item: NormalizedEvent,
        decision: InputDecision,
        *,
        rule_key: str,
        config_version: int,
        handler_revision: str,
    ) -> None:
        self.completed.add((item.event_id, item.received_at))

    def commit_result(
        self,
        *,
        group_key: GroupKey,
        expected_version: int,
        batch_id: UUID,
        event: NormalizedEvent,
        checkpoint: Checkpoint,
        evaluation: WindowEvaluation,
    ) -> None:
        if self.fail_commit:
            raise OSError("simulated transaction rollback")
        assert self.load_checkpoint(group_key).version == expected_version
        locator = (event.event_id, event.received_at)
        assert locator not in self.completed
        assert self.inflight[locator] == batch_id
        self.checkpoints[group_key] = checkpoint
        self.results.append(evaluation)
        self.completed.add(locator)
        del self.inflight[locator]


def process(worker: CorrelationWorker, item: NormalizedEvent, **kwargs: object):
    return worker.process_link_flap(
        item.event_id,
        item.received_at,
        rule_key="interface_link_flap",
        config_version=1,
        handler_revision="1",
        scope="live",
        source_cutoff=T0 + timedelta(seconds=30),
        time_verified=True,
        window_seconds=60,
        min_transitions=5,
        **kwargs,
    )


def test_restart_after_commit_before_cache_swap_does_not_reapply_event() -> None:
    first, second = event(1, 0, "UP"), event(2, 5, "DOWN")
    store = TransactionalStoreFake([first, second])
    crashed_worker = CorrelationWorker(store)

    class CrashingCache(dict):
        def __setitem__(self, key: GroupKey, value: Checkpoint) -> None:
            raise RuntimeError("crash after commit")

    crashed_worker.cache = CrashingCache()
    with pytest.raises(RuntimeError, match="crash after commit"):
        process(crashed_worker, first)
    assert crashed_worker.cache == {}
    assert store.checkpoints[GROUP].version == 1
    assert (first.event_id, first.received_at) in store.completed

    restarted = CorrelationWorker(store)
    assert process(restarted, first) is None
    result = process(restarted, second)
    assert isinstance(result, WindowEvaluation) and result.count == 1
    assert store.checkpoints[GROUP].version == 2
    assert len(store.results) == 2


def test_failed_commit_keeps_event_pending_and_cache_unchanged() -> None:
    first = event(1, 0, "UP")
    store = TransactionalStoreFake([first])
    store.fail_commit = True
    worker = CorrelationWorker(store)
    with pytest.raises(OSError, match="rollback"):
        process(worker, first)
    assert not store.checkpoints and not store.completed and not worker.cache
    assert (first.event_id, first.received_at) in store.inflight
    store.fail_commit = False
    assert isinstance(process(CorrelationWorker(store), first), WindowEvaluation)
    assert store.checkpoints[GROUP].version == 1


def test_missing_history_fails_before_commit() -> None:
    item = event(2, 5, "DOWN")
    store = TransactionalStoreFake([item])
    store.checkpoints[GROUP] = Checkpoint(4, (), False)
    with pytest.raises(HistoryIncomplete):
        process(CorrelationWorker(store), item)
    assert store.checkpoints[GROUP].version == 4
    assert not store.completed


@pytest.mark.parametrize("later_observation", [False, True])
def test_ambiguous_ordering_defers_without_changing_committed_state(later_observation) -> None:
    baseline = event(1, 5, "UP")
    conflict = event(3, 5, "DOWN")
    known = [baseline] + ([event(2, 10, "UP")] if later_observation else [])
    store = TransactionalStoreFake(known + [conflict])
    worker = CorrelationWorker(store)
    for item in known:
        process(worker, item)
    committed = store.checkpoints[GROUP]
    cache = worker.cache.copy()
    for current in (worker, CorrelationWorker(store)):
        with pytest.raises(LateRebuildRequired, match="ambiguous"):
            process(current, conflict)
        assert store.deferred[(conflict.event_id, conflict.received_at)] == "HISTORY_ORDERING_AMBIGUOUS"
        assert store.checkpoints[GROUP] == committed
        assert (conflict.event_id, conflict.received_at) not in store.completed
        assert not store.inflight
    assert worker.cache == cache
    assert len(store.results) == len(known)


def test_late_event_without_alert_rebuilds_affected_endpoints() -> None:
    baseline, first, late = event(1, 0, "UP"), event(2, 10, "DOWN"), event(3, 5, "UP")
    store = TransactionalStoreFake([baseline, first, late])
    process(CorrelationWorker(store), baseline)
    process(CorrelationWorker(store), first)
    result = process(CorrelationWorker(store), late)
    assert result.count == 1 and not result.threshold_met
    assert store.checkpoints[GROUP].version == 3
    assert (late.event_id, late.received_at) in store.completed


def test_late_event_that_changes_threshold_waits_for_alert_reconciliation() -> None:
    known = [
        event(index + 1, seconds, state)
        for index, (seconds, state) in enumerate(
            [(0, "UP"), (10, "DOWN"), (20, "UP"), (40, "DOWN"), (50, "UP"), (60, "UP")]
        )
    ]
    late = event(7, 55, "DOWN")
    store = TransactionalStoreFake(known + [late])
    worker = CorrelationWorker(store)
    for item in known:
        worker.process_link_flap(
            item.event_id,
            item.received_at,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=70),
            time_verified=True,
            window_seconds=60,
            min_transitions=5,
        )
    with pytest.raises(LateRebuildRequired, match="threshold"):
        worker.process_link_flap(
            late.event_id,
            late.received_at,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=70),
            time_verified=True,
            window_seconds=60,
            min_transitions=5,
        )
    assert (late.event_id, late.received_at) not in store.completed
    assert store.deferred[(late.event_id, late.received_at)] == "LATE_THRESHOLD_RECONCILIATION"
    assert (late.event_id, late.received_at) not in store.inflight


def test_event_at_recovered_boundary_is_deferred_for_episode_reconciliation() -> None:
    prior, boundary_event = event(1, 5, "DOWN"), event(2, 65, "UP")
    store = TransactionalStoreFake([prior, boundary_event])
    store.checkpoints[GROUP] = Checkpoint(
        1,
        (Observation(GROUP, prior.event_id, prior.event_time, "DOWN", prior.received_at),),
        True,
        T0 + timedelta(seconds=65),
    )
    with pytest.raises(LateRebuildRequired, match="episode boundary"):
        CorrelationWorker(store).process_link_flap(
            boundary_event.event_id,
            boundary_event.received_at,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=70),
            time_verified=True,
            window_seconds=60,
            min_transitions=5,
        )
    assert store.deferred[(boundary_event.event_id, boundary_event.received_at)] == "LATE_EPISODE_BOUNDARY"
    assert store.checkpoints[GROUP].version == 1


def test_unfinalized_event_stays_pending_without_checkpoint() -> None:
    item = event(1, 5, "DOWN")
    store = TransactionalStoreFake([item])
    result = CorrelationWorker(store).process_link_flap(
        item.event_id,
        item.received_at,
        rule_key="interface_link_flap",
        config_version=1,
        handler_revision="1",
        scope="live",
        source_cutoff=T0,
        time_verified=True,
        window_seconds=60,
        min_transitions=5,
    )
    assert result == InputDecision("DEFER", "NOT_FINALIZED_YET")
    assert not store.completed and not store.checkpoints


def test_long_stream_retains_bounded_hot_history_and_baseline() -> None:
    items = [event(index + 1, index, "UP" if index % 2 == 0 else "DOWN") for index in range(500)]
    store = TransactionalStoreFake(items)
    worker = CorrelationWorker(store)
    for item in items:
        worker.process_link_flap(
            item.event_id,
            item.received_at,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=600),
            time_verified=True,
            window_seconds=60,
            min_transitions=5,
        )
    retained = store.checkpoints[GROUP].observations
    assert len(retained) <= 122
    assert retained[0].event_time <= T0 + timedelta(seconds=379)
    assert retained[-1].event_time == T0 + timedelta(seconds=499)


def test_recovered_episode_replaces_old_boundary_baseline_after_prune() -> None:
    prior = event(1, 5, "DOWN")
    items = [event(index + 2, 100 + index, "UP" if index % 2 == 0 else "DOWN") for index in range(300)]
    store = TransactionalStoreFake([prior, *items])
    store.checkpoints[GROUP] = Checkpoint(
        1,
        (Observation(GROUP, prior.event_id, prior.event_time, "DOWN", prior.received_at),),
        True,
        T0 + timedelta(seconds=65),
    )
    worker = CorrelationWorker(store)
    for item in items:
        worker.process_link_flap(
            item.event_id,
            item.received_at,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=500),
            time_verified=True,
            window_seconds=60,
            min_transitions=1000,
        )
    retained = store.checkpoints[GROUP].observations
    assert retained[0].event_id != prior.event_id
    assert store.checkpoints[GROUP].boundary_baseline_pruned
    assert retained[-1].event_time == T0 + timedelta(seconds=399)
    assert len(retained) <= 122


def test_recovered_episode_prune_does_not_invent_transition() -> None:
    prior = event(1, 5, "DOWN")
    items = [event(index + 2, seconds, "UP") for index, seconds in enumerate((100, 150, 250, 350))]
    store = TransactionalStoreFake([prior, *items])
    store.checkpoints[GROUP] = Checkpoint(
        1,
        (Observation(GROUP, prior.event_id, prior.event_time, "DOWN", prior.received_at),),
        True,
        T0 + timedelta(seconds=65),
    )
    for index, item in enumerate(items):
        result = CorrelationWorker(store).process_link_flap(
            item.event_id,
            item.received_at,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=400),
            time_verified=True,
            window_seconds=60,
            min_transitions=5,
        )
        assert result.count == (1 if index < 2 else 0)
    checkpoint = store.checkpoints[GROUP]
    assert checkpoint.boundary_baseline_pruned
    assert [item.event_time for item in checkpoint.observations] == [
        T0 + timedelta(seconds=150),
        T0 + timedelta(seconds=250),
        T0 + timedelta(seconds=350),
    ]
    assert checkpoint.last_transition_at == T0 + timedelta(seconds=100)


def test_full_cache_keeps_hot_groups_and_new_event_pending() -> None:
    items = [
        event(index + 1, 0, "UP").model_copy(
            update={
                "fields": {"interface_name": f"Gi0/{index}", "interface_state": "UP", "interface_layer": "physical"}
            }
        )
        for index in range(3)
    ]
    store = TransactionalStoreFake(items)
    worker = CorrelationWorker(store, max_cache_groups=2)
    for item in items[:2]:
        process(worker, item)
    with pytest.raises(CacheCapacityExceeded):
        process(worker, items[2])
    assert worker.cache_stats() == {"groups": 2, "observations": 2, "evictions": 0}
    assert (items[2].event_id, items[2].received_at) not in store.completed
    assert not store.inflight


def test_idle_checkpoint_can_evict_and_reload_without_duplicate() -> None:
    first = event(1, 0, "UP")
    second = event(2, 200, "UP").model_copy(
        update={"fields": {"interface_name": "Gi0/1", "interface_state": "UP", "interface_layer": "physical"}}
    )
    store = TransactionalStoreFake([first, second])
    worker = CorrelationWorker(store, max_cache_groups=1)
    process(worker, first)
    store.evictable.add(GROUP)
    result = worker.process_link_flap(
        second.event_id,
        second.received_at,
        rule_key="interface_link_flap",
        config_version=1,
        handler_revision="1",
        scope="live",
        source_cutoff=T0 + timedelta(seconds=210),
        time_verified=True,
        window_seconds=60,
        min_transitions=5,
    )
    assert result.count == 0
    assert GROUP not in worker.cache
    assert store.checkpoints[GROUP].observations[0].event_id == first.event_id
    assert process(CorrelationWorker(store), first) is None
    assert len(store.results) == 2


def test_even_store_permission_cannot_evict_recent_algorithm_history() -> None:
    first = event(1, 0, "UP")
    second = event(2, 5, "DOWN").model_copy(
        update={"fields": {"interface_name": "Gi0/1", "interface_state": "DOWN", "interface_layer": "physical"}}
    )
    store = TransactionalStoreFake([first, second])
    store.evictable.add(GROUP)
    worker = CorrelationWorker(store, max_cache_groups=1)
    process(worker, first)
    with pytest.raises(CacheCapacityExceeded):
        process(worker, second)
    assert GROUP in worker.cache
