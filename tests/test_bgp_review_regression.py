"""Review regressions: newest activation proof, complete audit and linked reasons."""

from dataclasses import replace
from datetime import timedelta

import pytest

from app.handlers.bgp_peer_down import BgpPeerDownHandler
from app.models.bgp_rule import BgpState
from app.services.bgp_runtime import BgpRuntime
from app.services.bgp_history import replay_bgp
from tests.test_bgp_history_runtime import diagnostic, history
from tests.test_bgp_peer_down_core import BASE, context, event
from tests.test_bgp_postgres import db as bgp_db, seed, engine, rows, T0


@pytest.fixture
def db():
    yield from bgp_db.__wrapped__()


def test_invalidated_latest_activation_keeps_review_until_new_deadline(db):
    for number, at, status in [(1, 0, "DOWN"), (2, 40, "ESTABLISHED"), (3, 50, "DOWN")]:
        seed(db, number, at, status)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=60))
    worker.run_once(T0 + timedelta(seconds=90))
    seed(db, 6, 100, "DOWN")
    worker.run_once(T0 + timedelta(seconds=105))
    seed(db, 5, 70, "ESTABLISHED", received=106)
    worker.run_once(T0 + timedelta(seconds=110))
    assert rows(db, "SELECT signal_status,evidence_review_required FROM alerts") == [("active", True)]
    state = next(iter(worker.worker.cache.values()))
    assert state.phase == "WAITING" and state.last_state == "DOWN"
    assert state.activation_effective_at == T0 + timedelta(seconds=80)
    assert state.deadline == T0 + timedelta(seconds=130)
    alert_id, version = rows(db, "SELECT id,state_version FROM alerts")[0]
    with pytest.raises(ValueError):
        worker.store.lifecycle.close(
            alert_id, actor="synthetic-review", authorize=lambda *args: True, expected_version=version
        )
    # A new, independently qualified episode is legitimate positive proof.
    worker.run_once(T0 + timedelta(seconds=140))
    assert rows(db, "SELECT signal_status,evidence_review_required FROM alerts") == [("active", False)]
    assert rows(db, "SELECT id FROM alerts") == [(alert_id,)]


def test_invalidated_latest_activation_resolves_only_at_established_frontier(db):
    for number, at, status in [(1, 0, "DOWN"), (2, 40, "ESTABLISHED"), (3, 50, "DOWN")]:
        seed(db, number, at, status)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=60))
    worker.run_once(T0 + timedelta(seconds=90))
    seed(db, 6, 100, "DOWN")
    worker.run_once(T0 + timedelta(seconds=105))
    seed(db, 5, 70, "ESTABLISHED", received=106)
    worker.run_once(T0 + timedelta(seconds=110))
    seed(db, 7, 115, "ESTABLISHED")
    worker.run_once(T0 + timedelta(seconds=120))
    assert rows(db, "SELECT signal_status,evidence_review_required FROM alerts") == [("recovered", False)]
    resolution = rows(
        db, "SELECT effective_at FROM alert_state_history WHERE reason_code='EVIDENCE_REVIEW_RESOLVED_ESTABLISHED'"
    )
    assert len(resolution) == 1 and resolution[0][0] >= T0 + timedelta(seconds=115)


def test_late_new_episode_audits_effective_timeline_without_signal_flips(db, monkeypatch):
    for number, at, status in [(1, 0, "DOWN"), (2, 31, "ESTABLISHED"), (3, 100, "DOWN"), (4, 131, "ESTABLISHED")]:
        seed(db, number, at, status)
    worker = engine(db)
    # Simulate pre-fix NO_CHANGE records as they are originally appended.
    record = worker.store.lifecycle.record

    def legacy_record(*args, **kwargs):
        args = list(args)
        if args[4] == "BGP_SESSION_ESTABLISHED":
            args[4] = "NO_CHANGE"
        return record(*args, **kwargs)

    monkeypatch.setattr(worker.store.lifecycle, "record", legacy_record)
    worker.run_once(T0 + timedelta(seconds=140))
    monkeypatch.setattr(worker.store.lifecycle, "record", record)
    seed(db, 6, 81, "ESTABLISHED", received=144)
    worker.run_once(T0 + timedelta(seconds=146))
    with db, db.cursor() as cursor:
        cursor.execute("""
            CREATE FUNCTION reject_signal_flip() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.signal_status IS DISTINCT FROM OLD.signal_status THEN
                    RAISE EXCEPTION 'intermediate signal flip';
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER reject_signal_flip BEFORE UPDATE ON alerts
            FOR EACH ROW EXECUTE FUNCTION reject_signal_flip();
        """)
    captured = []
    apply = worker.store.lifecycle.apply_bgp

    def capture(cursor, *args):
        captured.append(args)
        return apply(cursor, *args)

    monkeypatch.setattr(worker.store.lifecycle, "apply_bgp", capture)
    seed(db, 5, 50, "DOWN", received=147)
    worker.run_once(T0 + timedelta(seconds=150))
    transitions = rows(
        db,
        """
        SELECT effective_at,after_state->>'signal_status' FROM alert_state_history
        WHERE before_state->>'signal_status' IS DISTINCT FROM after_state->>'signal_status'
    """,
    )
    assert (T0 + timedelta(seconds=80), "active") in transitions
    assert (T0 + timedelta(seconds=81), "recovered") in transitions
    for at, signal in [
        (30, "active"),
        (31, "recovered"),
        (80, "active"),
        (81, "recovered"),
        (130, "active"),
        (131, "recovered"),
    ]:
        assert transitions.count((T0 + timedelta(seconds=at), signal)) == 1
    assert rows(db, "SELECT signal_status,evidence->>'qualified_episode_count' FROM alerts") == [("recovered", "3")]
    before = rows(db, "SELECT count(*) FROM alert_state_history")
    assert len(captured) == 1
    with db, db.cursor() as cursor:
        apply(cursor, *captured[0])
    assert rows(db, "SELECT count(*) FROM alert_state_history") == before
    engine(db).run_once(T0 + timedelta(seconds=155))
    assert rows(db, "SELECT count(*) FROM alert_state_history") == before


@pytest.mark.parametrize("first_recovery,expected", [(30, False), (31, True), (40, True)])
def test_diagnostic_can_link_earlier_qualified_unclosed_episode(first_recovery, expected):
    runtime = BgpRuntime(BgpPeerDownHandler())
    state = BgpState()
    observations = [event(0), event(first_recovery, "ESTABLISHED", 2), event(50, number=3), event(90, "ESTABLISHED", 4)]
    for observation in observations:
        state = runtime.evaluate(state, context(), event=observation, clock_verified=True).state
    reason = diagnostic(number=5).model_copy(update={"event_time": BASE + timedelta(seconds=95)})
    execution = runtime.evaluate(
        state,
        context(),
        event=reason,
        clock_verified=True,
        load_history=lambda request: replace(history(observations, context()), requested_range=request),
    )
    supporting = [fact for fact in execution.facts if fact.role == "supporting_reason"]
    assert bool(supporting) is expected
    replay = replay_bgp(BgpPeerDownHandler(), BgpState(), context(), history(observations + [reason], context()))
    assert any(fact.role == "supporting_reason" for fact in replay.facts) is expected
    if supporting:
        assert supporting[0].decision == "NONE" and supporting[0].evidence[0].event_id == reason.event_id
    assert execution.state.phase == "ESTABLISHED"
    closed = runtime.evaluate(state, context(), event=reason, clock_verified=True, closed=True)
    assert closed.state == state and not closed.facts
