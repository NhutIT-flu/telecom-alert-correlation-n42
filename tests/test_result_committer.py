import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from tests.test_postgres_correlation_integration import T0, isolated_db as _isolated_db, psycopg2, seed_rule_and_event
from tests.test_worker_retry import poller, seed_stream


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


@pytest.fixture
def active_alert(isolated_db):
    from app.services.result_committer import ResultCommitter

    seed_stream(isolated_db)
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=30)) == 6
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT id, state_version FROM alerts")
        alert_id, version = cursor.fetchone()
    return engine, ResultCommitter(isolated_db, "live"), alert_id, version


def authorize(actor, action, scope):
    return (actor, scope) == ("lab-supervisor", "live") and action in ("ACK", "CLOSE")


def peer(db):
    params = psycopg2.extensions.parse_dsn(os.environ["N42_TEST_DB_DSN"])
    params["dbname"] = db.get_dsn_parameters()["dbname"]
    return psycopg2.connect(**params)


def wait_for_row_lock(cursor, pid):
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        cursor.execute("SELECT cardinality(pg_blocking_pids(%s))", (pid,))
        if cursor.fetchone()[0]:
            return
        time.sleep(0.01)
    pytest.fail("competing lifecycle write did not wait for the row lock")


def seed_recurrence(db):
    for i in range(6):
        seed_rule_and_event(db, number=100 + i, seconds=100 + i, state="DOWN" if i % 2 else "UP")


def test_close_rejects_a_signal_without_committed_recovery_history(isolated_db, active_alert):
    _, writer, alert_id, version = active_alert
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("UPDATE alerts SET signal_status='recovered'")
    with pytest.raises(ValueError, match="verified recovered"):
        writer.close(alert_id, actor="lab-supervisor", authorize=authorize, expected_version=version + 1)


def test_close_waits_for_reactivation_and_preserves_ack(isolated_db, active_alert, monkeypatch):
    engine, writer, alert_id, _ = active_alert
    writer.acknowledge(alert_id, actor="lab-supervisor", authorize=authorize)
    engine.run_once(T0 + timedelta(seconds=90))
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT state_version FROM alerts")
        recovered_version = cursor.fetchone()[0]
    seed_recurrence(isolated_db)
    lifecycle = engine.store.lifecycle
    record = lifecycle.record
    other = peer(isolated_db)
    contender = type(writer)(other, "live")
    pid = other.get_backend_pid()
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = []

            def start_close(cursor, target, version, at, reason, *args, **kwargs):
                if reason == "LINK_FLAP_REACTIVATED":
                    pending.append(
                        executor.submit(
                            contender.close,
                            alert_id,
                            actor="lab-supervisor",
                            authorize=authorize,
                            expected_version=recovered_version,
                        )
                    )
                    wait_for_row_lock(cursor, pid)
                return record(cursor, target, version, at, reason, *args, **kwargs)

            monkeypatch.setattr(lifecycle, "record", start_close)
            assert engine.run_once(T0 + timedelta(seconds=140)) == 6
            assert len(pending) == 1
            with pytest.raises(ValueError, match="recovered"):
                pending[0].result(timeout=5)
    finally:
        other.close()
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT id,signal_status,workflow_status FROM alerts")
        assert cursor.fetchall() == [(alert_id, "active", "acknowledged")]


def test_ack_waits_for_close_and_later_activation_creates_new_alert(isolated_db, active_alert, monkeypatch):
    engine, writer, alert_id, version = active_alert
    engine.run_once(T0 + timedelta(seconds=90))
    other = peer(isolated_db)
    contender = type(writer)(other, "live")
    pid = other.get_backend_pid()
    record = writer.record
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = []

            def start_ack(cursor, *args, **kwargs):
                pending.append(
                    executor.submit(contender.acknowledge, alert_id, actor="lab-supervisor", authorize=authorize)
                )
                wait_for_row_lock(cursor, pid)
                return record(cursor, *args, **kwargs)

            monkeypatch.setattr(writer, "record", start_ack)
            assert (
                writer.close(alert_id, actor="lab-supervisor", authorize=authorize, expected_version=version + 1)
                == version + 2
            )
            with pytest.raises(ValueError, match="immutable"):
                pending[0].result(timeout=5)
    finally:
        other.close()
    seed_recurrence(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=140)) == 6
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT id,state_version,signal_status,workflow_status FROM alerts ORDER BY created_at")
        closed, fresh = cursor.fetchall()
    assert closed == (alert_id, version + 2, "recovered", "closed")
    assert fresh[0] != alert_id and fresh[2:] == ("active", "new")


def test_close_requires_db_recovery_and_preserves_ack_history(isolated_db, active_alert):
    engine, writer, alert_id, version = active_alert
    with pytest.raises(PermissionError):
        writer.close(alert_id, actor="lab-viewer", authorize=authorize, expected_version=version)
    with pytest.raises(ValueError, match="recovered"):
        writer.close(alert_id, actor="lab-supervisor", authorize=authorize, expected_version=version)
    assert writer.acknowledge(alert_id, actor="lab-supervisor", authorize=authorize) == version + 1
    assert engine.run_once(T0 + timedelta(seconds=90)) == 0
    with pytest.raises(ValueError, match="version"):
        writer.close(alert_id, actor="lab-supervisor", authorize=authorize, expected_version=version)
    close_args = dict(actor="lab-supervisor", authorize=authorize, expected_version=version + 2)
    assert writer.close(alert_id, **close_args) == version + 3
    assert writer.close(alert_id, **close_args) == version + 3
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT reason_code, actor, after_state FROM alert_state_history ORDER BY state_version")
        rows = cursor.fetchall()
    assert len(rows) == 4
    assert rows[-2][2]["workflow_status"] == "acknowledged"
    assert rows[-1][:2] == ("OPERATOR_CLOSED", "lab-supervisor")
    assert rows[-1][2]["signal_status"] == "recovered"


def test_correction_rolls_back_and_can_invalidate_all_evidence(isolated_db, active_alert):
    _, writer, alert_id, version = active_alert
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT event_id,event_received_at FROM alert_events ORDER BY event_received_at")
        evidence = tuple(cursor.fetchall())
        cursor.execute("SELECT rule_key,rule_version,group_values FROM alerts")
        rule_key, rule_version, group_values = cursor.fetchone()
    args = dict(
        rule_key=rule_key,
        rule_version=rule_version,
        group_values=group_values,
        expected_version=version,
        invalidated=evidence,
        effective_at=T0 + timedelta(seconds=6),
        reason="LAB_CORRECTION",
    )
    listener = peer(isolated_db)
    listener.autocommit = True
    try:
        with listener.cursor() as cursor:
            cursor.execute("LISTEN n42_alert_changed")
            with pytest.raises(RuntimeError, match="abort"):
                with isolated_db, isolated_db.cursor() as transaction:
                    writer.correct(transaction, alert_id, **args)
                    cursor.execute("SELECT 1")
                    assert listener.notifies == []
                    raise RuntimeError("abort")
            cursor.execute("SELECT 1")
            assert listener.notifies == []
            with isolated_db, isolated_db.cursor() as transaction:
                assert writer.correct(transaction, alert_id, **args) == version + 1
            cursor.execute("SELECT 1")
            assert [json.loads(notice.payload) for notice in listener.notifies] == [
                {"alert_id": alert_id, "correlation_scope": "live"}
            ]
    finally:
        listener.close()
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status,evidence_review_required,event_count FROM alerts")
        assert cursor.fetchone() == ("active", True, len(evidence))
        cursor.execute("SELECT current_trigger_count FROM alert_evidence_counts")
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT decision_source,changed_event_locators FROM alert_state_history ORDER BY state_version")
        rows = cursor.fetchall()
        assert len(rows) == 2 and rows[-1][0] == "correction" and len(rows[-1][1]) == len(evidence)
    with isolated_db, isolated_db.cursor() as cursor:
        assert writer.correct(cursor, alert_id, **args) == version + 1
