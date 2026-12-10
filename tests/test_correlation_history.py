from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.services.correlation_history import resolve_history
from app.services.handler_contract import HistoryContext, HistoryPolicy, HistoryRequest
from app.handlers.link_flap import LinkFlapHandler
from tests.test_postgres_correlation_integration import T0, isolated_db as _isolated_db, psycopg2, seed_rule_and_event
from tests.test_worker_retry import poller


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def test_late_baseline_shift_invalidates_published_trigger_atomically(isolated_db, monkeypatch):
    for index, (seconds, state) in enumerate(
        [(0, "UP"), (10, "DOWN"), (20, "UP"), (30, "DOWN"), (40, "UP"), (61, "DOWN")], 1
    ):
        seed_rule_and_event(isolated_db, number=index, seconds=seconds, state=state)
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=64)) == 6
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT id, state_version FROM alerts")
        alert_id, version = cursor.fetchone()
        # Simulate restoring a compact hot checkpoint. Preceding applied
        # observations must be loaded from DB rather than appended twice.
        cursor.execute("""
            UPDATE rule_group_states SET state_payload=jsonb_set(state_payload,'{observations}',
                jsonb_build_array(state_payload->'observations'->5))
        """)
    writer = engine.store.lifecycle
    correct = writer.correct
    attempts = []

    def interrupt_first_attempt(cursor, *args, **kwargs):
        result = correct(cursor, *args, **kwargs)
        attempts.append(result)
        if len(attempts) == 1:
            raise psycopg2.errors.SerializationFailure("synthetic failure after correction")
        return result

    monkeypatch.setattr(writer, "correct", interrupt_first_attempt)
    seed_rule_and_event(isolated_db, number=7, seconds=1, state="DOWN", received_seconds=65)
    assert engine.run_once(T0 + timedelta(seconds=68)) == 1
    assert attempts == [version + 1, version + 1]
    assert engine.run_once(T0 + timedelta(seconds=68)) == 0
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT id,state_version,signal_status,evidence_review_required FROM alerts")
        assert cursor.fetchall() == [(alert_id, version + 1, "active", True)]
        cursor.execute("SELECT current_trigger_count FROM alert_evidence_counts WHERE alert_id=%s", (alert_id,))
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT decision_source,effective_at FROM alert_state_history ORDER BY state_version")
        assert cursor.fetchall() == [
            ("syslog", T0 + timedelta(seconds=61)),
            ("correction", T0 + timedelta(seconds=61)),
        ]
        cursor.execute(
            "SELECT correlation_status,correlation_details->'reconciliations'->0->>'status' FROM events"
            " WHERE id='00000000-0000-0000-0000-000000000007'"
        )
        assert cursor.fetchone() == ("processed", "CORRECTED")


def test_late_closed_conflict_does_not_change_closed_evidence(isolated_db):
    from app.services.result_committer import ResultCommitter

    for i in range(6):
        seed_rule_and_event(isolated_db, number=i + 1, seconds=i * 5, state="DOWN" if i % 2 else "UP")
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=28)) == 6
    assert engine.run_once(T0 + timedelta(seconds=90)) == 0
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT id,state_version FROM alerts")
        alert_id, version = cursor.fetchone()
    ResultCommitter(isolated_db, "live").close(
        alert_id, actor="lab-supervisor", authorize=lambda *_: True, expected_version=version
    )
    late, _ = seed_rule_and_event(isolated_db, number=7, seconds=20, state="DOWN", received_seconds=91)
    assert engine.run_once(T0 + timedelta(seconds=95)) == 1
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT id,state_version,workflow_status,event_count FROM alerts")
        assert cursor.fetchall() == [(alert_id, version + 1, "closed", 6)]
        cursor.execute(
            "SELECT correlation_details->'reconciliations'->0->>'status' FROM events WHERE id=%s", (str(late),)
        )
        assert cursor.fetchone()[0] == "CLOSED_CONFLICT"


def test_late_transition_disproves_committed_quiet_boundary(isolated_db):
    from app.services.result_committer import ResultCommitter

    for i in range(6):
        seed_rule_and_event(isolated_db, number=i + 1, seconds=i * 5, state="DOWN" if i % 2 else "UP")
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=28)) == 6
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT id FROM alerts")
        alert_id = cursor.fetchone()[0]
    ResultCommitter(isolated_db, "live").acknowledge(
        alert_id,
        actor="lab-supervisor",
        authorize=lambda *_: True,
    )
    assert engine.run_once(T0 + timedelta(seconds=90)) == 0
    seed_rule_and_event(isolated_db, number=7, seconds=80, state="UP", received_seconds=91)
    assert engine.run_once(T0 + timedelta(seconds=95)) == 1
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT id,signal_status,workflow_status FROM alerts")
        assert cursor.fetchall() == [(alert_id, "active", "acknowledged")]
        cursor.execute("SELECT state_payload->>'episode_boundary',next_check_at FROM rule_group_states")
        assert cursor.fetchone() == (None, T0 + timedelta(seconds=140))
        cursor.execute("SELECT reason_code,effective_at FROM alert_state_history ORDER BY state_version DESC LIMIT 1")
        assert cursor.fetchone() == ("LATE_LINK_FLAP_RECOVERY_REVOKED", T0 + timedelta(seconds=85))


def test_expanding_history_requests_stop_at_budget_or_no_progress():
    def needs(start):
        return SimpleNamespace(
            evaluation_status="NEEDS_HISTORY",
            history_request=HistoryRequest(start, T0 + timedelta(seconds=10)),
        )

    loaded = []

    def load(request):
        loaded.append(request)
        return HistoryContext(request, completeness="complete", reason_code="TEST_COMPLETE")

    policy = HistoryPolicy(60, 60, max_rounds=2)
    assert resolve_history(needs(T0), lambda _: needs(T0), load, policy).reason_code == "HISTORY_REQUEST_NO_PROGRESS"
    assert len(loaded) == 1
    loaded.clear()
    result = resolve_history(
        needs(T0),
        lambda context: needs(context.requested_range.start - timedelta(seconds=1)),
        load,
        policy,
    )
    assert result.reason_code == "HISTORY_ROUND_LIMIT"
    assert len(loaded) == 2


def test_history_budget_keeps_pending_guard_and_other_group_progresses(isolated_db, monkeypatch):
    original = LinkFlapHandler.metadata.fget

    def limited(handler):
        metadata = original(handler)
        return replace(metadata, history_policy=replace(metadata.history_policy, max_observations=2))

    monkeypatch.setattr(LinkFlapHandler, "metadata", property(limited))
    for i in range(4):
        seed_rule_and_event(isolated_db, number=i + 1, seconds=i * 10, state="DOWN" if i % 2 else "UP")
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=35)) == 4
    late, _ = seed_rule_and_event(isolated_db, number=5, seconds=15, state="DOWN", received_seconds=39)
    seed_rule_and_event(isolated_db, number=6, seconds=37, interface_name="Gi0/1")
    assert engine.run_once(T0 + timedelta(seconds=43)) == 1
    assert engine.run_once(T0 + timedelta(seconds=43)) == 0
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute(
            """SELECT correlation_status,correlation_details->'rebuild'->>'reason_code',
                      correlation_details->'guard'->>'kind' FROM events WHERE id=%s""",
            (str(late),),
        )
        assert cursor.fetchone() == ("pending", "HISTORY_OBSERVATION_LIMIT", "BLOCKED_FOR_QUIET")
        cursor.execute("SELECT checkpoint_version FROM rule_group_states ORDER BY checkpoint_version")
        assert cursor.fetchall() == [(1,), (4,)]
        cursor.execute("SELECT count(*) FROM alert_state_history")
        assert cursor.fetchone()[0] == 0


def test_late_outside_all_affected_windows_is_diagnostic_only(isolated_db):
    seed_rule_and_event(isolated_db, number=1, seconds=10)
    seed_rule_and_event(isolated_db, number=2, seconds=110)
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=113)) == 2
    late, _ = seed_rule_and_event(isolated_db, number=3, seconds=1, state="DOWN", received_seconds=136)
    assert engine.run_once(T0 + timedelta(seconds=140)) == 1
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT correlation_details->'reconciliations'->0->>'status' FROM events WHERE id=%s", (str(late),)
        )
        assert cursor.fetchone()[0] == "OUT_OF_HORIZON"
        cursor.execute("SELECT checkpoint_version FROM rule_group_states")
        assert cursor.fetchone()[0] == 2
