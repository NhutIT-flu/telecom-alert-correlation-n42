from datetime import timedelta

import pytest

from app.services.result_committer import ResultCommitter
from tests.test_postgres_correlation_integration import (
    T0,
    add_registry_rule,
    isolated_db as _isolated_db,
    seed_rule_and_event,
)
from tests.test_result_committer import peer
from tests.test_worker_retry import poller


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def switch_revision(db, *, activated_at, threshold=2):
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
    add_registry_rule(db, rule_key="interface_link_flap", version="2", threshold=threshold, activated_at=activated_at)


def read_alerts(db):
    with db, db.cursor() as cursor:
        cursor.execute(
            "SELECT id,rule_version,signal_status,workflow_status,state_version FROM alerts ORDER BY first_seen, id"
        )
        return cursor.fetchall()


def restart(db, previous):
    with db, db.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(42,%s)", (previous.store.owner_lock_key,))
        assert cursor.fetchone()[0]
    return poller(db, owner="revision-owner-restart")


def seed_alternating(db, times, *, first_number=1, interface="Gi0/0", first_state="UP"):
    for offset, seconds in enumerate(times):
        state = first_state if offset % 2 == 0 else ("DOWN" if first_state == "UP" else "UP")
        seed_rule_and_event(db, number=first_number + offset, seconds=seconds, state=state, interface_name=interface)


def test_recovered_cold_revision_remains_owner_until_close_and_then_hands_off(isolated_db):
    db = isolated_db
    seed_alternating(db, [0, 5, 10, 15, 20, 25])
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=28)) == 6
    assert engine.run_once(T0 + timedelta(seconds=90)) == 0
    old_id, _, _, _, _ = read_alerts(db)[0]
    switch_revision(db, activated_at=T0 + timedelta(seconds=90))
    engine = restart(db, engine)
    assert not engine.worker.cache
    seed_alternating(db, [95, 100, 105], first_number=20)
    assert engine.run_once(T0 + timedelta(seconds=109)) == 3
    assert read_alerts(db)[0][:4] == (old_id, "1", "recovered", "new")
    seed_alternating(db, [110, 115], first_number=23, first_state="DOWN")
    assert engine.run_once(T0 + timedelta(seconds=119)) == 2
    assert [row[:4] for row in read_alerts(db)] == [(old_id, "1", "active", "new")]
    assert engine.run_once(T0 + timedelta(seconds=180)) == 0
    closed_version = read_alerts(db)[0][-1]
    ResultCommitter(db, "live").close(
        old_id,
        actor="lab-supervisor",
        authorize=lambda *_: True,
        expected_version=closed_version,
    )
    # UP at 115 is available as one baseline after CLOSE.
    seed_alternating(db, [185, 190], first_number=30, first_state="DOWN")
    assert engine.run_once(T0 + timedelta(seconds=193)) == 2
    old, new = read_alerts(db)
    assert old == (old_id, "1", "recovered", "closed", closed_version + 1)
    assert new[0] != old_id and new[1:4] == ("2", "active", "new")


def test_revision_activation_timestamp_is_exclusive_and_allows_baseline(isolated_db):
    db = isolated_db
    seed_rule_and_event(db)
    switch_revision(db, activated_at=T0 + timedelta(seconds=20))
    seed_alternating(db, [5, 10, 15, 20, 21], first_number=10, interface="Gi0/1")
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=24)) == 6
    assert read_alerts(db) == []
    seed_rule_and_event(db, number=15, seconds=22, interface_name="Gi0/1", state="DOWN")
    assert engine.run_once(T0 + timedelta(seconds=25)) == 1
    assert read_alerts(db)[0][1:4] == ("2", "active", "new")
    with db, db.cursor() as cursor:
        cursor.execute("SELECT event_time FROM events JOIN alert_events ON events.id=event_id ORDER BY event_time")
        assert [row[0] for row in cursor.fetchall()] == [T0 + timedelta(seconds=sec) for sec in (20, 21, 22)]


def test_close_after_receipt_claim_replans_on_new_revision(isolated_db, monkeypatch):
    db = isolated_db
    seed_alternating(db, [0, 5, 10, 15, 20, 25])
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=28)) == 6
    assert engine.run_once(T0 + timedelta(seconds=90)) == 0
    old_id, _, _, _, version = read_alerts(db)[0]
    switch_revision(db, activated_at=T0 + timedelta(seconds=90), threshold=1)
    engine = restart(db, engine)
    first = seed_rule_and_event(db, number=30, seconds=95, state="UP")
    claim = engine.batch.repository.claim
    plans = []
    other = peer(db)
    try:

        def close_after_claim(proposal):
            receipt = claim(proposal)
            plans.append(receipt["inputs"][0]["candidates"][0])
            if len(plans) == 1:
                ResultCommitter(other, "live").close(
                    old_id,
                    actor="lab-supervisor",
                    authorize=lambda *_: True,
                    expected_version=version,
                )
            return receipt

        monkeypatch.setattr(engine.batch.repository, "claim", close_after_claim)
        assert engine.run_once(T0 + timedelta(seconds=98)) == 1
    finally:
        other.close()
    assert [item["allow_new_group"] for item in plans] == [False, True]
    assert plans[0]["rule_id"] != plans[1]["rule_id"]
    assert [row[1:4] for row in read_alerts(db)] == [("1", "recovered", "closed"), ("2", "active", "new")]
    assert engine.store.load_pending_event(*first) is None


def test_changed_layer_requires_mapping_while_old_alert_is_unclosed(isolated_db, caplog):
    db = isolated_db
    seed_alternating(db, [0, 5, 10, 15, 20, 25])
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=28)) == 6
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
        cursor.execute(
            """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,enabled,activated_at,
                                 alert_severity,definition)
               SELECT rule_key,'2',name,handler_key,handler_revision,true,%s,alert_severity,
                      jsonb_set(definition,'{parameters,interface_layer}','"protocol"')
               FROM rules WHERE version='1'""",
            (T0 + timedelta(seconds=29),),
        )
    engine = restart(db, engine)
    snapshot = engine.store.load_rule_registry()
    # The incompatible candidate stays rejected, but restart must retain the
    # durable accepted owner instead of stopping or adopting the changed layer.
    enabled = [rule for rule in snapshot.rules if rule.enabled]
    assert len(enabled) == 1
    assert enabled[0].version == "1"
    assert enabled[0].handler.interface_layer == "physical"
    assert "controlled owner migration" in caplog.text
    original = read_alerts(db)[0]
    seed_rule_and_event(db, number=7, seconds=35, state="UP")
    assert engine.run_once(T0 + timedelta(seconds=40)) == 1
    assert len(read_alerts(db)) == 1
    assert read_alerts(db)[0][:2] == original[:2]


def test_late_rebuild_does_not_turn_borrowed_baseline_into_trigger(isolated_db):
    db = isolated_db
    seed_rule_and_event(db, number=1, seconds=10, state="UP")
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=13)) == 1
    switch_revision(db, activated_at=T0 + timedelta(seconds=5), threshold=2)
    engine = restart(db, engine)
    seed_rule_and_event(db, number=2, seconds=15, state="DOWN")
    assert engine.run_once(T0 + timedelta(seconds=18)) == 1
    seed_rule_and_event(db, number=3, seconds=8, state="DOWN", received_seconds=19)
    assert engine.run_once(T0 + timedelta(seconds=22)) == 1
    assert read_alerts(db) == []
    seed_rule_and_event(db, number=4, seconds=12, state="DOWN", received_seconds=23)
    assert engine.run_once(T0 + timedelta(seconds=26)) == 1
    assert read_alerts(db) == []
    seed_rule_and_event(db, number=5, seconds=24, state="UP", received_seconds=25)
    assert engine.run_once(T0 + timedelta(seconds=27)) == 1
    assert read_alerts(db)[0][1] == "2"
    with db, db.cursor() as cursor:
        cursor.execute(
            "SELECT state_payload->>'handoff_floor' FROM rule_group_states JOIN rules ON rules.id=rule_id "
            "WHERE rules.version='2'"
        )
        assert cursor.fetchone()[0] == (T0 + timedelta(seconds=10)).isoformat()
