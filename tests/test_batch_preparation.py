"""Preparation budgets and event identity costs without a database."""

from datetime import timedelta
from uuid import UUID

import pytest

from app.models.correlation_batch import fingerprint, receipt_json, RECEIPT_METADATA_RESERVE_BYTES
from app.services.cleanup_manager import CacheCapacityExceeded
from app.services.source_coverage import CutoffDecision
from app.workers.correlation import CorrelationWorker
from app.workers.correlation_batch import BatchExecutor
from tests.test_rule_registry import registry, rule_row
from tests.test_worker_restart import T0, TransactionalStoreFake, event


class PreparationStore(TransactionalStoreFake):
    scope = "live"
    owner_instance_id = "preparation-test"

    def pending_workset(self, snapshot, *, source_cutoff, limit):
        return [(item, {}) for item in list(self.events.values())[:limit]]


def prepare(monkeypatch, *, budget=None, count=100, rules=1):
    from app.workers import correlation_batch

    events = [event(i, i, "UP") for i in range(1, count + 1)]
    store = PreparationStore(events)
    engine = BatchExecutor(store, CorrelationWorker(store))
    snapshot = registry().load([rule_row(i, activated_at=T0) for i in range(1, rules + 1)], scope="live")
    decision = CutoffDecision(T0 + timedelta(seconds=1000), True, safe_since=T0)
    if budget is not None:
        monkeypatch.setattr(correlation_batch, "MAX_RECEIPT_BYTES", budget)
    return engine, snapshot, decision, events


@pytest.mark.parametrize("count,rules", [(100, 1), (500, 5)])
def test_preparation_hashes_each_input_once_without_changing_frozen_identities(monkeypatch, count, rules):
    from app.workers import correlation_batch

    engine, snapshot, decision, events = prepare(monkeypatch, count=count, rules=rules)
    calls = []

    def count_hash(item):
        calls.append(item.event_id)
        return fingerprint(item)

    monkeypatch.setattr(correlation_batch, "fingerprint", count_hash)
    receipt, _ = engine.prepare(snapshot, decision, True, count)
    assert len(calls) == len(events)
    assert [row["event_id"] for row in receipt["inputs"]] == [str(UUID(int=i)) for i in range(1, count + 1)]
    assert [row["event_hash"] for row in receipt["inputs"]] == [fingerprint(item) for item in events]
    assert receipt["event_locators"] == [
        {"event_id": str(item.event_id), "received_at": item.received_at.isoformat()} for item in events
    ]
    assert all(len(row["candidates"]) == rules for row in receipt["inputs"])


@pytest.mark.parametrize("remaining_bytes,expected_count", [(0, 3), (-1, 2)])
def test_preparation_accepts_exact_byte_budget_and_excludes_one_byte_over(monkeypatch, remaining_bytes, expected_count):
    from app.workers import correlation_batch

    engine, snapshot, decision, _ = prepare(monkeypatch, rules=5)
    engine.store.owner_instance_id = "synthetic-đ"
    reference, _ = engine.prepare(snapshot, decision, True, 3)
    budget = len(receipt_json(reference).encode()) + RECEIPT_METADATA_RESERVE_BYTES + remaining_bytes
    monkeypatch.setattr(correlation_batch, "MAX_RECEIPT_BYTES", budget)
    receipt, _ = engine.prepare(snapshot, decision, True, 100)
    assert len(receipt["inputs"]) == expected_count
    assert len(receipt_json(receipt).encode()) + RECEIPT_METADATA_RESERVE_BYTES <= budget


def test_preparation_stops_before_receipt_budget_and_leaves_remaining_inputs_pending(monkeypatch):
    engine, snapshot, decision, events = prepare(monkeypatch, budget=8192)
    receipt, _ = engine.prepare(snapshot, decision, True, 100)
    assert 0 < len(receipt["inputs"]) < 100
    assert len(receipt_json(receipt).encode()) + RECEIPT_METADATA_RESERVE_BYTES <= 8192
    next_event = events[len(receipt["inputs"])]
    next_input = dict(receipt["inputs"][-1], event_id=str(next_event.event_id), event_hash=fingerprint(next_event))
    next_input["received_at"] = next_event.received_at.isoformat()
    receipt["inputs"].append(next_input)
    receipt["event_locators"].append(
        {"event_id": str(next_event.event_id), "received_at": next_event.received_at.isoformat()}
    )
    assert len(receipt_json(receipt).encode()) + RECEIPT_METADATA_RESERVE_BYTES > 8192
    assert not engine.worker.cache and not engine.store.completed


def test_one_input_over_budget_does_not_claim_or_publish_state(monkeypatch):
    engine, snapshot, decision, _ = prepare(monkeypatch, budget=100)
    with pytest.raises(CacheCapacityExceeded):
        engine.prepare(snapshot, decision, True, 100)
    assert not engine.worker.cache and not engine.store.inflight


def test_preparation_leaves_room_for_owner_replacement_and_failure_metadata(monkeypatch):
    engine, snapshot, decision, _ = prepare(monkeypatch, budget=8192, rules=5)
    receipt, _ = engine.prepare(snapshot, decision, True, 100)
    receipt.update(
        owner_instance_id="\U0001f680" * 100,
        previous_owner_instance_id="\U0001f680" * 100,
        owner_adoptions=10,
        attempts=6,
        state="FAILED",
        failure_code="RETRIES_EXHAUSTED",
        failure_context={
            "phase": "handler",
            "event_locator": receipt["event_locators"][0],
            "rule_id": str(snapshot.rules[0].rule_id),
            "error_type": "OperationalError",
        },
    )
    engine.restore_snapshot(receipt, snapshot)
