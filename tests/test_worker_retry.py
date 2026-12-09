"""Atomic multi-event/multi-rule worksets on disposable PostgreSQL databases."""

from datetime import timedelta
from dataclasses import replace
import json
from uuid import UUID

import pytest

from app.handlers.link_flap import LinkFlapHandler
from app.store.postgres_correlation import PostgresCorrelationStore
from app.workers.correlation_poller import CorrelationPoller
from app.workers.correlation_batch import BatchFailed
from app.services.source_coverage import CoverageSnapshot, CutoffDecision
from tests.test_postgres_correlation_integration import (
    isolated_db as _isolated_db,
    seed_rule_and_event,
    add_registry_rule,
    T0,
)


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


@pytest.fixture
def recorded_queries(isolated_db):
    import psycopg2.extensions

    calls = []

    class RecordingCursor(psycopg2.extensions.cursor):
        def execute(self, query, *args, **kwargs):
            calls.append(query)
            return super().execute(query, *args, **kwargs)

    previous = isolated_db.cursor_factory
    isolated_db.cursor_factory = RecordingCursor
    try:
        yield calls
    finally:
        isolated_db.cursor_factory = previous


class SafeCoverage:
    def read(self, now):
        return CoverageSnapshot(now, now, True, False, False, True, 0, T0)


def poller(db, owner="batch-test", **options):
    store = PostgresCorrelationStore(db, scope="live", owner_instance_id=owner)
    store.acquire_owner()
    return CorrelationPoller(store, SafeCoverage(), **options)


def seed_stream(db, count=6):
    return [
        seed_rule_and_event(db, number=i + 1, seconds=i, state="UP" if i % 2 == 0 else "DOWN") for i in range(count)
    ]


def test_hundred_input_claim_uses_bounded_postgres_round_trips(isolated_db, recorded_queries):
    seed_stream(isolated_db, 100)
    engine = poller(isolated_db)
    receipt, _ = engine.batch.prepare(
        engine.store.load_rule_registry(), CutoffDecision(T0 + timedelta(seconds=130), True, safe_since=T0), True, 100
    )
    recorded_queries.clear()
    claimed = engine.batch.repository.claim(receipt)
    assert len(claimed["inputs"]) == 100
    assert len(recorded_queries) <= 7


def test_timer_reads_barrier_and_receipt_in_one_postgres_round_trip(isolated_db, recorded_queries):
    seed_stream(isolated_db, 1)
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=30)) == 1
    recorded_queries.clear()
    with isolated_db.cursor() as cursor:
        assert (
            engine.store._recover_due_alerts(cursor, CutoffDecision(T0 + timedelta(seconds=30), True, safe_since=T0))
            == 0
        )
    assert len(recorded_queries) == 2
    isolated_db.commit()


@pytest.mark.parametrize(
    "change,reason",
    [
        ("metadata", "changed after claim"),
        ("status", "no longer pending"),
        ("missing", "locator is missing"),
        ("duplicate", "duplicate"),
    ],
)
def test_bulk_claim_rejects_changed_workset_without_partial_receipt(isolated_db, change, reason):
    seed_stream(isolated_db)
    engine = poller(isolated_db)
    snapshot = engine.store.load_rule_registry()
    decision = CutoffDecision(T0 + timedelta(seconds=30), True, safe_since=T0)
    receipt, _ = engine.batch.prepare(snapshot, decision, True, 100)
    entry = receipt["inputs"][-1]
    if change == "metadata":
        with isolated_db.cursor() as cursor:
            cursor.execute(
                """UPDATE events SET source_metadata=
                   jsonb_set(source_metadata,'{parser_revision}',%s::jsonb) WHERE id=%s""",
                ('"synthetic-changed"', entry["event_id"]),
            )
        isolated_db.commit()
    elif change == "status":
        with isolated_db.cursor() as cursor:
            cursor.execute("UPDATE events SET correlation_status='skipped' WHERE id=%s", (entry["event_id"],))
        isolated_db.commit()
    elif change == "missing":
        entry["received_at"] = (T0 + timedelta(seconds=999)).isoformat()
        receipt["event_locators"][-1]["received_at"] = entry["received_at"]
    else:
        receipt["inputs"][-1] = dict(receipt["inputs"][0])
        receipt["event_locators"][-1] = dict(receipt["event_locators"][0])
    with pytest.raises(BatchFailed, match=reason):
        engine.batch.repository.claim(receipt)
    assert not engine.worker.cache
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pipeline_runtime_status WHERE details ? 'inflight'")
        assert cursor.fetchone()[0] == 0
        for table in ("alerts", "rule_group_states", "alert_state_history"):
            cursor.execute(f"SELECT count(*) FROM {table}")
            assert cursor.fetchone()[0] == 0
    isolated_db.commit()


def test_bulk_claim_holds_all_event_locks_until_receipt_commit(isolated_db, monkeypatch):
    import os
    import psycopg2

    locators = seed_stream(isolated_db)
    engine = poller(isolated_db)
    receipt, _ = engine.batch.prepare(
        engine.store.load_rule_registry(), CutoffDecision(T0 + timedelta(seconds=30), True, safe_since=T0), True, 100
    )
    params = psycopg2.extensions.parse_dsn(os.environ["N42_TEST_DB_DSN"])
    params["dbname"] = isolated_db.get_dsn_parameters()["dbname"]
    other = psycopg2.connect(**params)
    original = engine.batch.repository._save_receipt

    def save_after_check(cursor, receipt, status):
        with other.cursor() as competing:
            with pytest.raises(psycopg2.errors.LockNotAvailable):
                competing.execute(
                    "SELECT id FROM events WHERE id=%s AND received_at=%s FOR UPDATE NOWAIT",
                    (str(locators[-1][0]), locators[-1][1]),
                )
        other.rollback()
        return original(cursor, receipt, status)

    monkeypatch.setattr(engine.batch.repository, "_save_receipt", save_after_check)
    try:
        engine.batch.repository.claim(receipt)
        with other.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM events WHERE id=%s AND received_at=%s FOR UPDATE NOWAIT",
                (str(locators[-1][0]), locators[-1][1]),
            )
            assert cursor.fetchone() is not None
        other.rollback()
    finally:
        other.close()


def test_durable_receipt_still_rejects_input_changed_before_evaluation(isolated_db):
    seed_stream(isolated_db)
    engine = poller(isolated_db)
    receipt, _ = engine.batch.prepare(
        engine.store.load_rule_registry(), CutoffDecision(T0 + timedelta(seconds=30), True, safe_since=T0), True, 100
    )
    engine.batch.repository.claim(receipt)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "UPDATE events SET attributes=jsonb_set(attributes,'{interface_state}','\"UP\"') WHERE id=%s",
            (receipt["inputs"][-1]["event_id"],),
        )
    isolated_db.commit()
    with pytest.raises(BatchFailed, match="changed after claim"):
        engine.run_once(T0 + timedelta(seconds=30))
    assert not engine.worker.cache
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM events WHERE correlation_status='processed'")
        assert cursor.fetchone()[0] == 0
    isolated_db.commit()


def test_oversized_handler_state_rolls_back_and_preserves_failure_barrier(isolated_db, monkeypatch):
    seed_stream(isolated_db)
    engine = poller(isolated_db)
    original = LinkFlapHandler.on_event

    def oversized(self, event, state, context):
        result = original(self, event, state, context)
        if event.event_id == UUID(int=6):
            observations = result.new_state.observations
            result = replace(
                result, new_state=replace(result.new_state, observations=observations[:1] * 3000 + observations[1:])
            )
        return result

    monkeypatch.setattr(LinkFlapHandler, "on_event", oversized)
    with pytest.raises(BatchFailed, match="failed") as failure:
        engine.run_once(T0 + timedelta(seconds=30))
    assert "payload budget" in str(failure.value.__cause__)
    assert not engine.worker.cache
    with isolated_db.cursor() as cursor:
        for table in ("alerts", "alert_events", "alert_state_history", "rule_group_states"):
            cursor.execute(f"SELECT count(*) FROM {table}")
            assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT correlation_status,count(*) FROM events GROUP BY correlation_status ORDER BY 1")
        assert cursor.fetchall() == [("failed", 1), ("pending", 5)]
    isolated_db.commit()
    monkeypatch.setattr(LinkFlapHandler, "on_event", original)
    with pytest.raises(BatchFailed):
        CorrelationPoller(engine.store, SafeCoverage()).run_once(T0 + timedelta(seconds=30))


def test_hundred_events_five_rules_commit_exactly_once(isolated_db):
    seed_stream(isolated_db, 100)
    for i in range(4):
        add_registry_rule(isolated_db, number=1000 + i, rule_key=f"synthetic_link_{i}")
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=130)) == 100
    assert engine.run_once(T0 + timedelta(seconds=130)) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT correlation_status,correlation_details FROM events")
        rows = cursor.fetchall()
        assert all(status == "processed" and len(details["rule_dispositions"]) == 5 for status, details in rows)
        assert sum(len(details["rule_dispositions"]) for _, details in rows) == 500
        cursor.execute("SELECT checkpoint_version FROM rule_group_states")
        assert cursor.fetchall() == [(100,)] * 5
        cursor.execute("SELECT event_count FROM alerts")
        assert cursor.fetchall() == [(100,)] * 5
        cursor.execute("SELECT details ? 'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone()[0] is False


def test_second_candidate_failure_rolls_back_everything_and_survives_restart(isolated_db, monkeypatch):
    seed_stream(isolated_db)
    add_registry_rule(isolated_db)
    engine = poller(isolated_db)
    original = LinkFlapHandler.on_event

    def fail_second(self, event, state, context):
        if context.group_key.rule_key == "second_link_flap" and event.event_id == UUID(int=6):
            raise RuntimeError("synthetic handler failure")
        return original(self, event, state, context)

    monkeypatch.setattr(LinkFlapHandler, "on_event", fail_second)
    with pytest.raises(BatchFailed):
        engine.run_once(T0 + timedelta(seconds=30))
    assert not engine.worker.cache
    metrics = engine.metrics.snapshot(engine.store, engine.worker)
    assert metrics["durable"]["processed"] == 0 and metrics["durable"]["pending"] == 5
    assert metrics["worker"]["events_evaluated_attempts"] == 6
    assert metrics["worker"].get("events_committed", 0) == 0
    assert metrics["worker"]["failed_batches"] == 1
    assert metrics["revision_errors"] == {str(UUID(int=38)): 1}
    with isolated_db.cursor() as cursor:
        for table in ("alerts", "alert_events", "alert_state_history", "rule_group_states"):
            cursor.execute(f"SELECT count(*) FROM {table}")
            assert cursor.fetchone()[0] == 0
        cursor.execute(
            "SELECT correlation_status,count(*) FROM events GROUP BY correlation_status ORDER BY correlation_status"
        )
        assert cursor.fetchall() == [("failed", 1), ("pending", 5)]
        cursor.execute(
            "SELECT details->'inflight'->>'state' FROM pipeline_runtime_status WHERE component='correlation'"
        )
        assert cursor.fetchone()[0] == "FAILED"
    monkeypatch.setattr(LinkFlapHandler, "on_event", original)
    # The failure barrier must not disappear merely by constructing another poller.
    with pytest.raises(BatchFailed):
        CorrelationPoller(engine.store, SafeCoverage()).run_once(T0 + timedelta(seconds=30))


def test_no_candidate_is_a_completed_nonmatch_not_a_stuck_event(isolated_db):
    locator = seed_rule_and_event(isolated_db)
    with isolated_db.cursor() as cursor:
        cursor.execute("UPDATE events SET event_type='unrelated',attributes='{}' WHERE id=%s", (str(locator[0]),))
    isolated_db.commit()
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=30)) == 1
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT correlation_status,correlation_details FROM events")
        status, details = cursor.fetchone()
        assert status == "processed" and details["rule_dispositions"] == []
        assert details["input_result"]["reason_code"] == "NO_CANDIDATE_RULE"
        assert details["input_result"]["detail_reason"] == "UNSUPPORTED_EVENT_TYPE"


def test_transient_failure_retries_same_receipt_without_duplicate_history(isolated_db, monkeypatch):
    import psycopg2

    seed_stream(isolated_db)
    add_registry_rule(isolated_db)
    engine = poller(isolated_db)
    engine.batch.retry_wait = lambda seconds: None
    original = engine.store._commit_alert
    seen = []

    def fail_once(cursor, *args):
        seen.append(engine.batch.current_batch_id)
        original(cursor, *args)
        if len(seen) == 1:
            raise psycopg2.errors.SerializationFailure("synthetic retry")

    monkeypatch.setattr(engine.store, "_commit_alert", fail_once)
    assert engine.run_once(T0 + timedelta(seconds=30)) == 6
    assert len(set(seen)) == 1
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM alert_state_history")
        assert cursor.fetchone()[0] == 2
        cursor.execute("SELECT count(*) FROM alerts")
        assert cursor.fetchone()[0] == 2


def test_cache_publication_crash_after_commit_does_not_reapply_batch(isolated_db, monkeypatch):
    seed_stream(isolated_db)
    engine = poller(isolated_db)

    def crash(*args):
        raise RuntimeError("synthetic cache publication crash")

    monkeypatch.setattr(engine.batch, "publish_cache", crash)
    with pytest.raises(RuntimeError, match="cache publication"):
        engine.run_once(T0 + timedelta(seconds=30))
    restarted = CorrelationPoller(engine.store, SafeCoverage())
    assert restarted.run_once(T0 + timedelta(seconds=30)) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT checkpoint_version FROM rule_group_states")
        assert cursor.fetchone()[0] == 6
        cursor.execute("SELECT count(*) FROM alert_state_history")
        assert cursor.fetchone()[0] == 1


def test_receipt_restart_adopts_new_owner_and_preserves_old_registry(isolated_db):
    import os
    import psycopg2
    from app.services.source_coverage import CutoffDecision

    seed_stream(isolated_db)
    engine = poller(isolated_db, owner="owner-before-crash")
    snapshot = engine.store.load_rule_registry()
    decision = CutoffDecision(T0 + timedelta(seconds=27), True, safe_since=T0)
    receipt, _ = engine.batch.prepare(snapshot, decision, True, 500)
    receipt = engine.batch.repository.claim(receipt)
    original_id = receipt["batch_id"]
    params = psycopg2.extensions.parse_dsn(os.environ["N42_TEST_DB_DSN"])
    params["dbname"] = isolated_db.get_dsn_parameters()["dbname"]
    isolated_db.close()  # process death releases the session advisory lock
    connection = psycopg2.connect(**params)
    try:
        with connection.cursor() as cursor:
            cursor.execute("UPDATE rules SET enabled=false")
        connection.commit()
        add_registry_rule(connection, rule_key="interface_link_flap", version="2", threshold=2)
        restarted = poller(connection, owner="owner-after-crash")
        assert restarted.run_once(T0 + timedelta(seconds=40)) == 6
        with connection.cursor() as cursor:
            cursor.execute("SELECT rule_version FROM alerts")
            assert cursor.fetchall() == [("1",)]
            cursor.execute("SELECT DISTINCT correlation_details->>'batch_id' FROM events")
            assert cursor.fetchall() == [(original_id,)]
            cursor.execute("SELECT count(*) FROM alerts")
            assert cursor.fetchone()[0] == 1
    finally:
        connection.close()


def test_legacy_receipt_at_one_mib_survives_two_owner_replacements(isolated_db):
    import os
    from contextlib import closing
    import psycopg2
    from app.models.correlation_batch import MAX_RECEIPT_BYTES, fingerprint, locator
    from app.store.correlation_batch import pinned

    seed_stream(isolated_db, 450)
    for number in range(38, 67):
        add_registry_rule(isolated_db, number=number, rule_key=f"synthetic_{number}")
    # Protocol observations exercise all dispositions without allocating 30 hot groups per event.
    with isolated_db.cursor() as cursor:
        cursor.execute('UPDATE events SET attributes=attributes || \'{"interface_layer":"protocol"}\'::jsonb')
    isolated_db.commit()
    engine = poller(isolated_db, owner="a")
    snapshot = engine.store.load_rule_registry()
    decision = CutoffDecision(T0 + timedelta(seconds=1000), True, safe_since=T0)
    receipt = engine.batch._receipt(snapshot, [], decision, True, UUID(int=999999))
    receipt.update(owner_adoptions=9, previous_owner_instance_id="a")
    for item, _ in engine.store.pending_workset(snapshot, source_cutoff=decision.source_cutoff, limit=500):
        event_locator = locator(item)
        entry = {
            **event_locator,
            "event_hash": fingerprint(item),
            "candidates": [{"rule_id": str(rule.rule_id), "allow_new_group": True} for rule in snapshot.rules],
        }
        receipt["inputs"].append(entry)
        receipt["event_locators"].append(event_locator)
        if len(json.dumps(receipt).encode()) > MAX_RECEIPT_BYTES:
            receipt["inputs"].pop()
            receipt["event_locators"].pop()
            break
    # Equivalent UTC spellings approach the byte boundary without changing any locator or candidate.
    for entry, event_locator in zip(receipt["inputs"], receipt["event_locators"], strict=True):
        if len(json.dumps(receipt).encode()) + 14 <= MAX_RECEIPT_BYTES:
            value = entry["received_at"].replace("+00:00", ".000000+00:00")
            entry["received_at"] = event_locator["received_at"] = value
    assert 1_048_562 < len(json.dumps(receipt).encode()) <= 1_048_576
    frozen = pinned(receipt)
    # Persist the exact old-format receipt, as a worker from before this fix would.
    engine.batch.repository.claim(receipt)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "UPDATE pipeline_runtime_status SET details=jsonb_set(details,'{inflight}',%s::jsonb) "
            "WHERE component='correlation' AND correlation_scope='live'",
            (json.dumps(receipt),),
        )
    isolated_db.commit()
    params = psycopg2.extensions.parse_dsn(os.environ["N42_TEST_DB_DSN"])
    params["dbname"] = isolated_db.get_dsn_parameters()["dbname"]
    isolated_db.close()
    with closing(psycopg2.connect(**params)) as connection:
        adopted = poller(connection, owner="\U0001f680" * 100)
        receipt = adopted.batch.repository.claim(adopted.batch.repository.existing())
        receipt = adopted.batch.repository.start_attempt(receipt)
        assert pinned(receipt) == frozen
        assert receipt["owner_adoptions"] == 10
        assert len(json.dumps(receipt).encode()) > MAX_RECEIPT_BYTES
        adopted.batch.restore_snapshot(receipt, snapshot)
    with closing(psycopg2.connect(**params)) as connection:
        restarted = poller(connection, owner="\U0001f680" * 99 + "b")
        assert restarted.run_once(T0 + timedelta(seconds=1003)) == len(frozen["inputs"])
        with connection.cursor() as cursor:
            cursor.execute("SELECT correlation_status,count(*) FROM events GROUP BY correlation_status")
            assert dict(cursor.fetchall()) == {
                "processed": len(frozen["inputs"]),
                "pending": 450 - len(frozen["inputs"]),
            }
            cursor.execute(
                "SELECT DISTINCT correlation_details->>'batch_id' FROM events " "WHERE correlation_status='processed'"
            )
            assert cursor.fetchall() == [(frozen["batch_id"],)]
            cursor.execute("SELECT details->'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
            assert cursor.fetchone()[0] is None
            cursor.execute("SELECT count(*) FROM alerts")
            assert cursor.fetchone()[0] == 0


def test_oversized_receipt_cannot_be_persisted(isolated_db):
    from app.models.correlation_batch import MAX_RECEIPT_BYTES

    seed_stream(isolated_db)
    engine = poller(isolated_db)
    receipt, _ = engine.batch.prepare(
        engine.store.load_rule_registry(), CutoffDecision(T0 + timedelta(seconds=30), True, safe_since=T0), True, 100
    )
    receipt["oversized_metadata"] = "x" * MAX_RECEIPT_BYTES
    with pytest.raises(BatchFailed, match="receipt budget"):
        engine.batch.repository.claim(receipt)
    assert engine.batch.repository.existing() is None
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT DISTINCT correlation_status FROM events")
        assert cursor.fetchall() == [("pending",)]


def test_commit_response_loss_is_checked_before_retry(isolated_db):
    import psycopg2

    seed_stream(isolated_db)
    engine = poller(isolated_db)
    original_connection = engine.store.connection

    class LostCommitResponse:
        armed = True

        def __getattr__(self, name):
            return getattr(original_connection, name)

        def __enter__(self):
            original_connection.__enter__()
            return self

        def __exit__(self, kind, error, traceback):
            result = original_connection.__exit__(kind, error, traceback)
            if kind is None and self.armed:
                with original_connection.cursor() as cursor:
                    cursor.execute("SELECT count(*) FROM events WHERE correlation_status='processed'")
                    committed = cursor.fetchone()[0] == 6
                original_connection.commit()
                if committed:
                    self.armed = False
                    raise psycopg2.OperationalError("synthetic COMMIT response loss")
            return result

    engine.store.connection = LostCommitResponse()
    assert engine.run_once(T0 + timedelta(seconds=30)) == 6
    assert len(engine.worker.cache) == 1
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM alert_state_history")
        assert cursor.fetchone()[0] == 1
        cursor.execute("SELECT checkpoint_version FROM rule_group_states")
        assert cursor.fetchone()[0] == 6


def test_retry_exhaustion_records_failed_and_requeue_is_authorized_idempotent(isolated_db, monkeypatch):
    import psycopg2
    from uuid import uuid4

    seed_stream(isolated_db)
    engine = poller(isolated_db)
    delays = []
    engine.batch.retry_wait = delays.append
    original = engine.store._commit_alert
    calls = []

    def always_fail(*args):
        calls.append(1)
        raise psycopg2.errors.SerializationFailure("synthetic exhaustion")

    monkeypatch.setattr(engine.store, "_commit_alert", always_fail)
    with pytest.raises(BatchFailed):
        engine.run_once(T0 + timedelta(seconds=30))
    assert len(calls) == 6 and delays == [0.5, 1, 2, 4, 8]
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT details->'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        receipt = cursor.fetchone()[0]
        assert receipt["attempts"] == 6 and receipt["state"] == "FAILED"
    request = uuid4()
    kwargs = dict(actor="lab-operator", reason="test handler repaired", request_id=request)
    with pytest.raises(PermissionError):
        engine.batch.repository.requeue_failed(**kwargs)

    def authorize(actor, scope):
        return actor == "lab-operator" and scope == "live"

    first = engine.batch.repository.requeue_failed(**kwargs, authorize=authorize)
    assert engine.batch.repository.requeue_failed(**kwargs, authorize=authorize) == first
    monkeypatch.setattr(engine.store, "_commit_alert", original)
    assert engine.run_once(T0 + timedelta(seconds=30)) == 6
    assert engine.batch.repository.requeue_failed(**kwargs, authorize=authorize) == first
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT correlation_details->'recovery_audit',correlation_details->>'batch_id' FROM events")
        assert all(len(audit) == 1 and batch_id == receipt["batch_id"] for audit, batch_id in cursor.fetchall())


def test_shutdown_rollback_preserves_pending_receipt_and_empty_cache(isolated_db, monkeypatch):
    seed_stream(isolated_db)
    engine = poller(isolated_db)
    original = LinkFlapHandler.on_event

    def stop_after_first(self, event, state, context):
        result = original(self, event, state, context)
        engine.request_stop(grace_seconds=0)
        return result

    monkeypatch.setattr(LinkFlapHandler, "on_event", stop_after_first)
    assert engine.run_once(T0 + timedelta(seconds=30)) == 0
    assert not engine.worker.cache
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT DISTINCT correlation_status FROM events")
        assert cursor.fetchall() == [("pending",)]
        cursor.execute("SELECT status,details ? 'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone() == ("stopped", True)
        cursor.execute("SELECT count(*) FROM rule_group_states")
        assert cursor.fetchone()[0] == 0


def test_coverage_writer_cannot_overwrite_worker_receipt(isolated_db):
    from app.workers.coverage_publisher import PostgresCoveragePublisher

    with pytest.raises(ValueError, match="receipts"):
        PostgresCoveragePublisher(isolated_db, scope="live", component="correlation")


def test_missing_field_isolated_to_candidate_and_guard_does_not_block_other_rule(isolated_db):
    from dataclasses import dataclass, replace
    from app.models.rule_config import LinkFlapDefinition
    from app.services.rule_registry import HandlerRegistration, RuleRegistry, default_registrations
    from tests.test_postgres_correlation_integration import LINK_RULE_DEFINITION

    @dataclass(frozen=True)
    class NeedsTarget(LinkFlapHandler):
        @property
        def metadata(self):
            base = super().metadata
            return replace(base, handler_key="synthetic_target", required_fields=base.required_fields + ("target_ip",))

    seed_stream(isolated_db)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,
            enabled,activated_at,alert_severity,definition)
            VALUES (%s,'needs_target','1','synthetic target','synthetic_target','1',true,%s,4,%s::jsonb)""",
            (str(UUID(int=999)), T0, LINK_RULE_DEFINITION),
        )
    isolated_db.commit()
    engine = poller(isolated_db)
    binding = HandlerRegistration(
        "synthetic_target", "1", LinkFlapDefinition, lambda definition: NeedsTarget(), supports_recovery=True
    )
    engine.store._rule_registry = RuleRegistry(default_registrations() + (binding,))
    assert engine.run_once(T0 + timedelta(seconds=30)) == 6
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT correlation_details FROM events")
        for (details,) in cursor.fetchall():
            dispositions = {item["kind"] for item in details["rule_dispositions"]}
            assert dispositions == {"APPLY", "INVALID_FOR_RULE"}
            assert len(details["guards"]) == 1 and details["guards"][0]["rule_id"] == str(UUID(int=999))
        cursor.execute("SELECT count(*) FROM rule_group_states")
        assert cursor.fetchone()[0] == 1
    isolated_db.commit()
    assert engine.store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=70), True, safe_since=T0)) == 1


def test_owner_lock_loss_rolls_back_and_does_not_complete_input(isolated_db, monkeypatch):
    seed_stream(isolated_db)
    engine = poller(isolated_db)
    original = engine.store._commit_alert

    def lose_lock(cursor, *args):
        original(cursor, *args)
        cursor.execute("SELECT pg_advisory_unlock(42,37)")

    monkeypatch.setattr(engine.store, "_commit_alert", lose_lock)
    with pytest.raises(BatchFailed, match="ownership"):
        engine.run_once(T0 + timedelta(seconds=30))
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT DISTINCT correlation_status FROM events")
        assert cursor.fetchall() == [("pending",)]
        cursor.execute("SELECT count(*) FROM alerts")
        assert cursor.fetchone()[0] == 0


def test_timer_writes_rollback_with_later_candidate_failure(isolated_db, monkeypatch):
    from tests.test_postgres_correlation_integration import process

    seed_stream(isolated_db)
    engine = poller(isolated_db)
    # Existing active episode has a timer at 65, before the next input at 100.
    from app.workers.correlation import CorrelationWorker

    worker = CorrelationWorker(engine.store)
    for number in range(1, 7):
        item = engine.store.load_pending_event(UUID(int=number), T0 + timedelta(seconds=number))
        process(worker, (item.event_id, item.received_at))
    add_registry_rule(isolated_db)
    seed_rule_and_event(isolated_db, number=7, seconds=100, state="UP")
    original = LinkFlapHandler.on_event

    def fail_other(self, event, state, context):
        if context.group_key.rule_key == "second_link_flap":
            raise RuntimeError("synthetic failure after timer")
        return original(self, event, state, context)

    monkeypatch.setattr(LinkFlapHandler, "on_event", fail_other)
    with pytest.raises(BatchFailed):
        engine.run_once(T0 + timedelta(seconds=130))
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchall() == [("active",)]
        cursor.execute("SELECT count(*) FROM alert_state_history WHERE decision_source='timer'")
        assert cursor.fetchone()[0] == 0


def test_opaque_rule_version_survives_checkpoint_and_timer(isolated_db):
    seed_stream(isolated_db)
    add_registry_rule(isolated_db, rule_key="opaque_link", version="release-A")
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=30)) == 6
    assert engine.store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=70), True, safe_since=T0)) == 2
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT rule_version,signal_status FROM alerts ORDER BY rule_version")
        assert cursor.fetchall() == [("1", "recovered"), ("release-A", "recovered")]


def test_capacity_pressure_does_not_starve_quiet_timer(isolated_db):
    seed_stream(isolated_db)
    engine = poller(isolated_db)
    engine.worker.max_cache_groups = 1
    assert engine.run_once(T0 + timedelta(seconds=30)) == 6
    seed_rule_and_event(isolated_db, number=7, seconds=200, interface_name="Gi0/1")
    assert engine.run_once(T0 + timedelta(seconds=230)) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchone()[0] == "recovered"
        cursor.execute("UPDATE rule_group_states SET updated_at=now()-interval '120 seconds'")
    isolated_db.commit()
    assert engine.run_once(T0 + timedelta(seconds=230)) == 1
    assert {key.interface_name for key in engine.worker.cache} == {"Gi0/1"}


def test_cross_scope_snapshot_is_rejected_before_claim(isolated_db):
    from dataclasses import replace

    seed_stream(isolated_db, 1)
    engine = poller(isolated_db)
    snapshot = replace(engine.store.load_rule_registry(), scope="replay:00000000-0000-4000-8000-000000000099")
    with pytest.raises(BatchFailed, match="scope"):
        engine.batch.run(snapshot, CutoffDecision(T0 + timedelta(seconds=30), True, safe_since=T0), True)
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT correlation_status FROM events")
        assert cursor.fetchone()[0] == "pending"
        cursor.execute("SELECT count(*) FROM pipeline_runtime_status WHERE details ? 'inflight'")
        assert cursor.fetchone()[0] == 0


def test_stop_before_receiving_work_records_stopped_without_claim(isolated_db):
    engine = poller(isolated_db)
    engine.request_stop()
    engine.run_forever(poll_seconds=0.001)
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT status,details ? 'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone() == ("stopped", False)
