"""Every test owns a disposable database; no shared application tables are used."""

import json
from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from tests.test_postgres_correlation_integration import isolated_db as _db, T0, DEVICE, RULE
from tests.test_worker_retry import poller


def definition(scenario):
    return {
        "subscribed_event_types": ["signal_window_observation"],
        "group_by": ["device_id", "scenario", "profile", "subject"],
        "parameters": {
            "scenario": scenario,
            "threshold_count": 1 if scenario == "power_input_loss" else 3,
            "window_seconds": 30,
        },
        "recovery": {"mode": "quiet_period", "quiet_seconds": 120},
    }


@pytest.fixture
def db():
    yield from _db.__wrapped__()


def seed(db, number=1, seconds=0, scenario="power_input_loss", device=DEVICE, **fields):
    received = T0 + timedelta(seconds=seconds + 1)
    attrs = {
        "scenario": scenario,
        "profile": "fixture-v1",
        "subject": "0/PM0" if scenario == "power_input_loss" else "192.0.2.1",
        **fields,
    }
    meta = {
        "normalization_schema_version": 1,
        "parser_revision": "fixture",
        "signal_profile": "fixture-v1",
        "ingest_source": "file",
    }
    raw_id = str(uuid4())
    with db, db.cursor() as c:
        c.execute("INSERT INTO devices(id,hostname) VALUES (%s,%s) ON CONFLICT DO NOTHING", (str(device), str(device)))
        c.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
            activated_at,alert_severity,definition) VALUES (%s,%s,'1',%s,
            'signal_window','1',true,%s,4,%s::jsonb) ON CONFLICT DO NOTHING""",
            (
                str(RULE if scenario == "power_input_loss" else UUID(int=555)),
                scenario,
                scenario,
                T0 - timedelta(seconds=1),
                json.dumps(definition(scenario)),
            ),
        )
        c.execute(
            """INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source,correlation_scope,parse_status)
            VALUES (%s,'synthetic signal',%s,'file','live','pending')""",
            (raw_id, received),
        )
        c.execute(
            """INSERT INTO events(id,received_at,creator_raw_id,event_time,time_status,device_id,event_type,
            correlation_scope,normalization_status,attributes,source_metadata)
            VALUES (%s,%s,%s,%s,'parsed',%s,'signal_window_observation','live','success',%s::jsonb,%s::jsonb)""",
            (
                str(UUID(int=number)),
                received,
                raw_id,
                T0 + timedelta(seconds=seconds),
                str(device),
                json.dumps(attrs),
                json.dumps(meta),
            ),
        )
        c.execute(
            "UPDATE raw_syslogs SET parse_status='success',event_id=%s,event_received_at=%s WHERE raw_id=%s",
            (str(UUID(int=number)), received, raw_id),
        )


def rows(db, query):
    with db, db.cursor() as c:
        c.execute(query)
        return c.fetchall()


def test_power_and_flood(db):
    seed(db)
    seed(db, 2, 1, subject="0/PM1")
    seed(db, 3, 2, device=UUID(int=123))
    seed(db, 4, 3, subject=None)
    seed(db, 5, 4, "syn_flood")
    seed(db, 6, 5, "syn_flood")
    seed(db, 7, 6, "syn_flood", subject="192.0.2.2")
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=100)) == 7
    assert rows(db, "SELECT rule_key,event_count FROM alerts") == [("power_input_loss", 1)] * 3
    seed(db, 8, 7, "syn_flood")
    assert engine.run_once(T0 + timedelta(seconds=101)) == 1
    assert engine.run_once(T0 + timedelta(seconds=101)) == 0
    assert rows(db, "SELECT event_count FROM alerts WHERE rule_key='syn_flood'") == [(3,)]
    assert sorted(UUID(str(x[0])).int for x in rows(db, "SELECT event_id FROM alert_events")) == [1, 2, 3, 5, 6, 8]


def test_checkpoint_restart_and_quiet_timer(db):
    seed(db)
    engine = poller(db)
    # Prevent quiet while initially finalizing the input.
    assert engine.run_once(T0 + timedelta(seconds=100)) == 1
    assert rows(db, "SELECT signal_status FROM alerts") == [("active",)]
    engine.store.connection.rollback()
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=305))
    assert rows(db, "SELECT signal_status,workflow_status FROM alerts") == [("recovered", "new")]


def test_missing_subject_guard_blocks_quiet(db):
    seed(db)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    seed(db, 2, 50, subject=None)
    engine.run_once(T0 + timedelta(seconds=100))
    engine.run_once(T0 + timedelta(seconds=305))
    assert rows(db, "SELECT signal_status FROM alerts") == [("active",)]


def test_late_report_rebuilds_without_duplicate_evidence(db):
    seed(db, 1, 100)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=150))
    seed(db, 2, 50)
    assert engine.run_once(T0 + timedelta(seconds=150)) == 1
    assert rows(db, "SELECT event_count FROM alerts") == [(2,)]
    assert len(rows(db, "SELECT * FROM alert_events")) == 2


def test_flood_open_left_window_and_sustained_load(db):
    for i, second in enumerate([0, 15, 30], 1):
        seed(db, i, second, "syn_flood")
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=100)) == 3
    assert not rows(db, "SELECT id FROM alerts")
    for i in range(4, 10):
        seed(db, i, 30 + i, "syn_flood")
    assert engine.run_once(T0 + timedelta(seconds=120)) == 6
    assert rows(db, "SELECT event_count FROM alerts") == [(8,)]


def test_disabled_and_activation(db):
    from pathlib import Path

    sql = (Path(__file__).parents[1] / "docker/n42-45-drafts.sql").read_text()
    with db, db.cursor() as c:
        c.execute(sql)
        c.execute(sql)
        c.execute("SELECT enabled FROM rules")
        assert c.fetchall() == [(False,), (False,)]
        c.execute("UPDATE rules SET enabled=true,activated_at=%s", (T0 - timedelta(seconds=1),))
    seed(db)
    for i in range(2, 52):
        seed(db, i, 3, "syn_flood")
    # fixture-v1 labels: .1 positive at threshold, .2 negative at threshold - 1.
    for i in range(52, 101):
        seed(db, i, 4, "syn_flood", subject="192.0.2.2")
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=100)) == 100
    expected = {"192.0.2.1"}
    found = {r[0] for r in rows(db, "SELECT group_values->>'subject' FROM alerts WHERE rule_key='syn_flood'")}
    assert (len(found & expected), len(found - expected), len(expected - found)) == (1, 0, 0)
    evidence = rows(
        db, "SELECT event_id FROM alert_events JOIN alerts ON alerts.id=alert_id WHERE rule_key='syn_flood'"
    )
    assert sorted(UUID(str(x[0])).int for x in evidence) == list(range(2, 52))
    assert sorted(rows(db, "SELECT rule_key,event_count FROM alerts")) == [("power_input_loss", 1), ("syn_flood", 50)]


def test_late_flood_completes_window(db):
    seed(db, 1, 10, "syn_flood")
    seed(db, 2, 20, "syn_flood")
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    seed(db, 3, 15, "syn_flood")
    assert engine.run_once(T0 + timedelta(seconds=105)) == 1
    assert rows(db, "SELECT event_count FROM alerts") == [(3,)]


def test_repeated_id_across_receive_times(db):
    seed(db, 1, 0)
    seed(db, 1, 1)
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=100)) == 2
    seed(db, 1, 2)
    assert engine.run_once(T0 + timedelta(seconds=101)) == 1
    assert rows(db, "SELECT event_count FROM alerts") == [(1,)]
    assert len(rows(db, "SELECT * FROM alert_events")) == 1


def test_disabling_prevents_new_groups(db):
    seed(db)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    with db, db.cursor() as c:
        c.execute("UPDATE rules SET enabled=false WHERE rule_key='power_input_loss'")
    seed(db, 2, 10, subject="0/PM1")
    seed(db, 3, 11)
    engine.run_once(T0 + timedelta(seconds=120))
    assert rows(db, "SELECT group_values->>'subject',event_count FROM alerts") == [("0/PM0", 2)]
