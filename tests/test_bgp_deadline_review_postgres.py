"""Acceptance regressions for BGP deadline publication and scheduler fairness."""

import json
from datetime import timedelta
from uuid import uuid4

import pytest

from tests.test_bgp_postgres import DEFINITION, db as _bgp_db, engine, rows, seed
from tests.test_postgres_correlation_integration import T0


@pytest.fixture
def db():
    yield from _bgp_db.__wrapped__()


def test_rejected_replacement_keeps_accepted_candidate_and_deadline(db):
    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    assert rows(db, "SELECT next_check_at FROM rule_group_states") == [(T0 + timedelta(seconds=30),)]

    invalid = json.loads(json.dumps(DEFINITION))
    invalid["parameters"]["hold_down_seconds"] = 0
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false WHERE version='1'")
        cursor.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,
            enabled,activated_at,alert_severity,definition) VALUES (%s,'bgp_peer_down','2','invalid',
            'bgp_peer_down','1',true,%s,3,%s::jsonb)""",
            (str(uuid4()), T0 + timedelta(seconds=5), json.dumps(invalid)),
        )
    snapshot = worker.store.load_rule_registry(refresh=True)
    assert snapshot.by_id(worker.store._rule_ids[("bgp_peer_down", "1", "1")]).enabled
    assert rows(db, "SELECT next_check_at FROM rule_group_states") == [(T0 + timedelta(seconds=30),)]

    worker.run_once(T0 + timedelta(seconds=40))
    worker.run_once(T0 + timedelta(seconds=45))
    assert rows(db, "SELECT count(*),min(signal_status) FROM alerts") == [(1, "active")]
    assert rows(db, "SELECT state_payload->>'phase',next_check_at FROM rule_group_states") == [("ACTIVE", None)]


def test_guarded_deadlines_do_not_starve_an_independent_peer(db):
    for number in range(1, 102):
        seed(db, number, 0, fields_override={"peer_ip": f"192.0.2.{number}"})
    worker = engine(db)
    for _ in range(3):
        worker.run_once(T0 + timedelta(seconds=5))
    assert rows(db, "SELECT count(*) FROM rule_group_states") == [(101,)]
    with db, db.cursor() as cursor:
        cursor.execute("""UPDATE events SET correlation_details=jsonb_build_object('guards',jsonb_build_array(
              jsonb_build_object('kind','BLOCKED_FOR_QUIET','scope_kind','group',
                'device_id',device_id::text,'routing_instance',attributes->>'routing_instance',
                'peer_ip',attributes->>'peer_ip')))
              WHERE (attributes->>'peer_ip') <> '192.0.2.101'""")
    worker.run_once(T0 + timedelta(seconds=40))
    worker.run_once(T0 + timedelta(seconds=45))
    assert rows(db, "SELECT count(*),min((evidence->>'activation_effective_at')::timestamptz) FROM alerts") == [
        (1, T0 + timedelta(seconds=30))
    ]
    assert rows(db, "SELECT group_values->>'peer_ip' FROM alerts") == [("192.0.2.101",)]
    assert rows(db, "SELECT count(*) FROM rule_group_states WHERE state_payload->>'phase'='WAITING'") == [(100,)]
