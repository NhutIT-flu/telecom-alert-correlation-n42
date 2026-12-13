"""Atomic late BGP workset replay; all publications use disposable test databases."""

from datetime import timedelta
from uuid import UUID

import pytest

from tests.test_bgp_postgres import db as _db, engine, rows, seed, T0


@pytest.fixture
def db():
    yield from _db.__wrapped__()


LATE_IDS = "('00000000-0000-0000-0000-000000000005','00000000-0000-0000-0000-000000000006')"


def recovered_worker(db):
    for number, stamp, state in ((1, 0, "DOWN"), (2, 31, "ESTABLISHED"), (3, 100, "DOWN"), (4, 131, "ESTABLISHED")):
        seed(db, number, stamp, state)
    worker = engine(db)
    assert worker.run_once(T0 + timedelta(seconds=140)) == 4
    return worker


def late_pair(db):
    seed(db, 5, 50, "DOWN", received=145)
    seed(db, 6, 81, "ESTABLISHED", received=146)


def assert_pair_pending(db):
    assert rows(db, f"SELECT correlation_status FROM events WHERE id IN {LATE_IDS}") == [("pending",), ("pending",)]


def test_two_late_observations_rebuild_once_atomically(db):
    worker = recovered_worker(db)
    late_pair(db)
    assert worker.run_once(T0 + timedelta(seconds=150)) == 2
    assert rows(db, f"SELECT correlation_status FROM events WHERE id IN {LATE_IDS}") == [("processed",), ("processed",)]
    assert rows(db, "SELECT signal_status,event_count FROM alerts") == [("recovered", 6)]
    assert rows(db, "SELECT last_event_id FROM rule_group_states") == [(str(UUID(int=6)),)]
    before = rows(db, "SELECT count(*) FROM alert_state_history")
    worker.run_once(T0 + timedelta(seconds=155))
    assert rows(db, "SELECT count(*) FROM alert_state_history") == before


def test_retry_generated_guards_release_only_with_successful_rebuild(db):
    worker = recovered_worker(db)
    late_pair(db)
    # A one-row frozen receipt cannot certify the other pending observation.
    worker.batch_max_events = 1
    assert worker.run_once(T0 + timedelta(seconds=150)) == 0
    assert_pair_pending(db)
    assert rows(
        db,
        "SELECT correlation_details->'rebuild'->>'reason_code' FROM events "
        "WHERE id='00000000-0000-0000-0000-000000000005'",
    ) == [("HISTORY_COVERAGE_UNPROVEN",)]
    worker.batch_max_events = 500
    assert worker.run_once(T0 + timedelta(seconds=155)) == 2, rows(
        db, "SELECT id,correlation_details FROM events WHERE correlation_status='pending'"
    )
    assert rows(db, f"SELECT correlation_status FROM events WHERE id IN {LATE_IDS}") == [("processed",), ("processed",)]
    assert rows(
        db,
        "SELECT count(*) FROM events e CROSS JOIN LATERAL "
        "jsonb_array_elements(e.correlation_details->'guards') g "
        "WHERE g->>'kind'='BLOCKED_FOR_QUIET' AND g->>'released_at' IS NULL",
    ) == [(0,)]


def test_genuine_input_guard_blocks_late_bundle(db):
    worker = recovered_worker(db)
    seed(db, 7, 70, "INVALID", received=141)
    assert worker.run_once(T0 + timedelta(seconds=144)) == 1
    before = rows(db, "SELECT checkpoint_version,state_payload FROM rule_group_states")
    late_pair(db)
    assert worker.run_once(T0 + timedelta(seconds=150)) == 0
    assert_pair_pending(db)
    assert rows(db, "SELECT checkpoint_version,state_payload FROM rule_group_states") == before
    assert rows(
        db,
        "SELECT correlation_details->'guards'->0->>'released_at' FROM events "
        "WHERE id='00000000-0000-0000-0000-000000000007'",
    ) == [(None,)]
    assert rows(db, "SELECT event_count,signal_status FROM alerts") == [(4, "recovered")]


def test_unclaimed_backlog_cannot_be_promoted_to_applied_history(db):
    worker = recovered_worker(db)
    late_pair(db)
    worker.batch_max_events = 1
    before = rows(db, "SELECT checkpoint_version,state_payload FROM rule_group_states")
    for stamp in (150, 155):
        assert worker.run_once(T0 + timedelta(seconds=stamp)) == 0
    assert_pair_pending(db)
    assert rows(db, "SELECT checkpoint_version,state_payload FROM rule_group_states") == before
    assert rows(db, "SELECT event_count,signal_status FROM alerts") == [(4, "recovered")]


def test_later_failure_rolls_back_staged_history_and_progress(db, monkeypatch):
    from app.models.correlation_batch import BatchFailed
    from app.store.correlation_batch import BatchTransaction

    worker = recovered_worker(db)
    late_pair(db)
    before = rows(db, "SELECT checkpoint_version,state_payload FROM rule_group_states")
    finish = BatchTransaction.finish_event

    def fail_second(transaction, event, *args, **kwargs):
        if event.event_id == UUID(int=6):
            raise ValueError("injected late-pair finalization failure")
        return finish(transaction, event, *args, **kwargs)

    monkeypatch.setattr(BatchTransaction, "finish_event", fail_second)
    with pytest.raises(BatchFailed):
        worker.run_once(T0 + timedelta(seconds=150))
    assert rows(db, "SELECT checkpoint_version,state_payload FROM rule_group_states") == before
    assert rows(db, "SELECT event_count,signal_status FROM alerts") == [(4, "recovered")]
    assert rows(db, f"SELECT count(*) FROM events WHERE id IN {LATE_IDS} " "AND correlation_status='processed'") == [
        (0,)
    ]


@pytest.mark.parametrize("second_state", ["ESTABLISHED", "DOWN"])
def test_equal_frontier_staged_observations_preserve_ordering_safety(db, second_state):
    seed(db, 1, 0, "DOWN")
    seed(db, 2, 31, "ESTABLISHED")
    worker = engine(db)
    assert worker.run_once(T0 + timedelta(seconds=40)) == 2
    seed(db, 5, 31, "ESTABLISHED", received=45)
    seed(db, 6, 31, second_state, received=46)
    before = rows(db, "SELECT checkpoint_version,state_payload FROM rule_group_states")
    applied = worker.run_once(T0 + timedelta(seconds=50))
    if second_state == "ESTABLISHED":
        assert applied == 2
        assert rows(db, f"SELECT correlation_status FROM events WHERE id IN {LATE_IDS}") == [
            ("processed",),
            ("processed",),
        ]
    else:
        assert applied == 0
        assert_pair_pending(db)
        assert rows(db, "SELECT checkpoint_version,state_payload FROM rule_group_states") == before
        assert rows(db, "SELECT event_count,signal_status FROM alerts") == [(2, "recovered")]
        assert rows(
            db,
            "SELECT correlation_details->'rebuild'->>'reason_code' FROM events "
            "WHERE id='00000000-0000-0000-0000-000000000005'",
        ) == [("HISTORY_ORDERING_AMBIGUOUS",)]


def test_blocked_diagnostic_is_not_automatically_reselected(db, monkeypatch):
    import app.store.bgp_batch as adapter
    from app.services.handler_contract import HistoryContext

    worker = recovered_worker(db)
    monkeypatch.setattr(
        adapter,
        "load_bgp_history",
        lambda cursor, rule, group, request, *args: HistoryContext(request, reason_code="HISTORY_COVERAGE_UNPROVEN"),
    )
    seed(db, 7, 50, diagnostic=1, received=145)
    assert worker.run_once(T0 + timedelta(seconds=150)) == 0
    seed(db, 8, 151, fields_override={"peer_ip": "192.0.2.11"})
    assert worker.run_once(T0 + timedelta(seconds=160)) == 1
    assert rows(
        db,
        "SELECT correlation_status,correlation_details->'guards'->0->>'released_at' FROM events "
        "WHERE id='00000000-0000-0000-0000-000000000007'",
    ) == [("pending", None)]
