import json
from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

import pytest

from app.services.source_coverage import advance_source_cutoff
from app.store.postgres_correlation import PostgresCorrelationStore
from app.workers.correlation_poller import CorrelationPoller
from app.workers.coverage_publisher import CoverageProof, PostgresCoveragePublisher
from app.workers.recovery_timer import PostgresCoverageReader, RecoveryTimer
from tests.test_postgres_correlation_integration import DEVICE, T0, isolated_db as _isolated_db, seed_rule_and_event
from tests.test_result_committer import peer


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def publish(db, now, *, safe_since=0, gap=False, margin=0):
    writer = PostgresCoveragePublisher(db, scope="live")
    return writer.publish(CoverageProof(at(now - 3), True, gap, True, margin, at(safe_since)), now_utc=at(now))


def engine(db):
    store = PostgresCorrelationStore(db, scope="live", owner_instance_id="coverage-lab")
    store.acquire_owner()
    return CorrelationPoller(store, PostgresCoverageReader(db, scope="live", component="normalizer"))


def seed(db, times):
    for i, seconds in enumerate(times):
        seed_rule_and_event(db, number=i + 1, seconds=seconds, state="UP" if i % 2 == 0 else "DOWN")


def test_gap_survives_restart_and_stale_interval_cannot_authorize_quiet(isolated_db):
    db = isolated_db
    seed(db, [0, 4, 8, 12, 16, 20])
    assert publish(db, 23)
    poller = engine(db)
    assert poller.run_once(at(23)) == 6
    assert not publish(db, 30, gap=True)
    assert not publish(db, 90)  # An old safe_since cannot clear a known gap.
    with db, db.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(42,%s)", (poller.store.owner_lock_key,))
        assert cursor.fetchone()[0]
    restarted = engine(db)
    timer = RecoveryTimer(restarted.store, restarted.coverage)
    assert timer.run_once(at(90)) == 0
    assert publish(db, 103, safe_since=100)
    assert publish(db, 162, safe_since=100)
    assert timer.run_once(at(162)) == 0
    assert publish(db, 163, safe_since=100)
    assert timer.run_once(at(163)) == 1
    with db, db.cursor() as cursor:
        cursor.execute(
            "SELECT effective_at, after_state->'coverage' FROM alert_state_history WHERE decision_source='timer'"
        )
        assert cursor.fetchall() == [
            (
                at(160),
                {"gap_epoch": 1, "safe_since": at(100).isoformat(), "source_cutoff": at(160).isoformat()},
            )
        ]


def test_upstream_receipt_is_preserved_and_blocks_only_at_or_before_cutoff(isolated_db):
    db = isolated_db
    assert publish(db, 63)
    reader = PostgresCoverageReader(db, scope="live", component="normalizer")
    with db, db.cursor() as cursor:
        receipt = {
            "event_locators": [{"event_id": "00000000-0000-0000-0000-000000000101", "received_at": at(60).isoformat()}]
        }
        cursor.execute(
            "UPDATE pipeline_runtime_status SET details=details || %s::jsonb WHERE component='normalizer'",
            (json.dumps({"inflight": receipt}),),
        )
    assert not advance_source_cutoff(reader.read(at(63))).timer_allowed
    assert not publish(db, 63)
    with db, db.cursor() as cursor:
        cursor.execute("SELECT details->'inflight' FROM pipeline_runtime_status WHERE component='normalizer'")
        assert cursor.fetchone()[0] == receipt
        receipt["event_locators"][0]["received_at"] = at(61).isoformat()
        cursor.execute(
            "UPDATE pipeline_runtime_status SET details=details || %s::jsonb WHERE component='normalizer'",
            (json.dumps({"inflight": receipt}),),
        )
    assert publish(db, 63, margin=500)
    assert advance_source_cutoff(reader.read(at(63))).source_cutoff == at(59.5)


def test_proof_changed_after_fresh_read_keeps_claim_pending(isolated_db, monkeypatch):
    db = isolated_db
    seed(db, [0, 4, 8, 12, 16, 20])
    assert publish(db, 23)
    poller = engine(db)
    transaction = poller.batch.repository.transaction
    other = peer(db)
    try:

        @contextmanager
        def changed(receipt):
            with other, other.cursor() as cursor:
                cursor.execute(
                    """UPDATE pipeline_runtime_status SET details=jsonb_set(details,'{backlog_at_or_before_cutoff}',
                       'true'::jsonb) WHERE component='normalizer' AND correlation_scope='live'"""
                )
            with transaction(receipt) as active:
                yield active

        monkeypatch.setattr(poller.batch.repository, "transaction", changed)
        assert poller.run_once(at(23)) == 0
    finally:
        other.close()
    with db, db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM alerts")
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT count(*) FROM events WHERE correlation_status='pending'")
        assert cursor.fetchone()[0] == 6
        cursor.execute(
            "SELECT details->'inflight'->>'attempts' FROM pipeline_runtime_status WHERE component='correlation'"
        )
        assert cursor.fetchone()[0] == "0"
    monkeypatch.setattr(poller.batch.repository, "transaction", transaction)
    assert publish(db, 23)
    assert poller.run_once(at(23)) == 6


def test_first_post_gap_observation_cannot_join_old_flap_window(isolated_db):
    db = isolated_db
    seed(db, [0, 2, 4, 6, 8])
    assert publish(db, 11)
    poller = engine(db)
    assert poller.run_once(at(11)) == 5
    assert not publish(db, 20, gap=True)
    seed_rule_and_event(db, number=6, seconds=31, state="DOWN")
    assert publish(db, 34, safe_since=30)
    assert poller.run_once(at(34)) == 1
    with db, db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM alerts")
        assert cursor.fetchone()[0] == 0


def test_raw_backlog_holds_cutoff_and_normalized_event_at_deadline_runs_first(isolated_db):
    db = isolated_db
    seed(db, [0, 5, 10, 15, 20, 25])
    assert publish(db, 28)
    poller = engine(db)
    assert poller.run_once(at(28)) == 6
    raw_id, event_id = str(uuid4()), str(uuid4())
    with db, db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source)
               VALUES (%s,'synthetic',%s,'api')""",
            (raw_id, at(84)),
        )
    assert not publish(db, 88)
    assert poller.coverage.read(at(88)).safe_received_through == at(25)
    assert poller.run_once(at(88)) == 0
    with db, db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO events(id,received_at,creator_raw_id,event_time,time_status,device_id,
                    event_type,correlation_scope,normalization_status,attributes,source_metadata)
               VALUES (%s,%s,%s,%s,'parsed',%s,'interface_state_change','live','success',
                    '{"interface_name":"Gi0/0","interface_layer":"physical","interface_state":"UP"}',
                    '{"normalization_schema_version":1,"parser_revision":"synthetic-v1"}')""",
            (event_id, at(84), raw_id, at(85), str(DEVICE)),
        )
        cursor.execute(
            "UPDATE raw_syslogs SET parse_status='success',event_id=%s,event_received_at=%s WHERE raw_id=%s",
            (event_id, at(84), raw_id),
        )
    assert publish(db, 88)
    assert poller.run_once(at(88)) == 1
    assert poller.run_once(at(88)) == 0
    with db, db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchone()[0] == "active"
        cursor.execute("SELECT next_check_at FROM rule_group_states")
        assert cursor.fetchone()[0] == at(145)
        cursor.execute("SELECT count(*) FROM alert_state_history WHERE decision_source='timer'")
        assert cursor.fetchone()[0] == 0


def test_stale_timer_proof_cannot_commit_after_upstream_changes(isolated_db):
    db = isolated_db
    seed(db, [0, 5, 10, 15, 20, 25])
    assert publish(db, 28)
    poller = engine(db)
    assert poller.run_once(at(28)) == 6
    assert publish(db, 88)
    previous = advance_source_cutoff(poller.coverage.read(at(88)))
    assert previous.timer_allowed
    assert not publish(db, 88, gap=True)
    assert poller.store.recover_due_alerts(previous) == 0
    with db, db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchone()[0] == "active"


def test_legacy_row_reporting_gap_requires_fresh_interval_after_upgrade(isolated_db):
    db = isolated_db
    with db, db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO pipeline_runtime_status(component,correlation_scope,status,heartbeat_at,details)
               VALUES ('normalizer','live','unsafe',%s,%s::jsonb)""",
            (at(30), json.dumps({"unresolved_gap": True, "safe_received_through": at(27).isoformat()})),
        )
    assert not publish(db, 90)
    assert publish(db, 103, safe_since=100)
    reader = PostgresCoverageReader(db, scope="live", component="normalizer")
    decision = advance_source_cutoff(reader.read(at(103)))
    assert decision.timer_allowed and decision.gap_epoch == 1 and decision.safe_since == at(100)
