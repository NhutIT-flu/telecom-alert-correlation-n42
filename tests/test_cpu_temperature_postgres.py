"""Real Storage v2 tests using disposable TimescaleDB databases."""

import json
import os
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from tests.test_postgres_correlation_integration import isolated_db as _db
from tests.test_worker_retry import poller
from tests.test_cpu_temperature import DEFINITION, DEVICE, T0


@pytest.fixture
def db():
    for conn in _db.__wrapped__():
        with conn, conn.cursor() as c:
            c.execute((Path(__file__).parents[1] / "docker/migrations/20261210_n42_65_evidence_roles.sql").read_text())
        yield conn


def seed(db, number, second, value, *, sensor="die0", received=None, fields=None, scope="live"):
    received_at = T0 + timedelta(seconds=received if received is not None else second + 1)
    attributes = {
        "component_id": "RP0/CPU0",
        "sensor_id": sensor,
        "component_type": "cpu",
        "metric": "temperature",
        "temperature_value": value,
        "temperature_unit": "C",
        **(fields or {}),
    }
    raw = str(uuid4())
    with db, db.cursor() as c:
        c.execute("INSERT INTO devices(id,hostname) VALUES (%s,'cpu-lab') ON CONFLICT DO NOTHING", (str(DEVICE),))
        c.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
                     activated_at,alert_severity,definition) VALUES (%s,'cpu_high_temperature','1','CPU lab',
                     'cpu_high_temperature','1',true,%s,3,%s::jsonb) ON CONFLICT DO NOTHING""",
            (str(UUID(int=66)), T0 - timedelta(seconds=1), json.dumps(DEFINITION)),
        )
        c.execute(
            """INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source,correlation_scope,parse_status)
                     VALUES (%s,'synthetic CPU',%s,'api',%s,'pending')""",
            (raw, received_at, scope),
        )
        c.execute(
            """INSERT INTO events(id,received_at,creator_raw_id,event_time,time_status,device_id,event_type,
                     correlation_scope,normalization_status,attributes,source_metadata)
                     VALUES (%s,%s,%s,%s,'parsed',%s,'cpu_temperature_observation',%s,'success',%s::jsonb,%s::jsonb)""",
            (
                str(UUID(int=number)),
                received_at,
                raw,
                T0 + timedelta(seconds=second),
                str(DEVICE),
                scope,
                json.dumps(attributes),
                json.dumps({"normalization_schema_version": 1, "parser_revision": "cpu-test-v1"}),
            ),
        )
        c.execute(
            "UPDATE raw_syslogs SET parse_status='success',event_id=%s,event_received_at=%s WHERE raw_id=%s",
            (str(UUID(int=number)), received_at, raw),
        )


def rows(db, query):
    with db, db.cursor() as c:
        c.execute(query)
        return c.fetchall()


def run(engine):
    return engine.run_once(T0 + timedelta(seconds=300))


def test_full_lifecycle_retry_and_restart(db):
    for i, value in enumerate([79.9, 80, 80.1, 85, 79, 75], 1):
        seed(db, i, i, value)
    engine = poller(db)
    assert run(engine) == 6
    assert rows(db, "SELECT signal_status,event_count,evidence->>'high_observation_count' FROM alerts") == [
        ("recovered", 4, "2")
    ]
    assert run(engine) == 0
    engine.worker.cache.clear()
    seed(db, 7, 7, 90)
    assert run(engine) == 1
    assert rows(db, "SELECT signal_status,event_count,evidence->>'episode_count' FROM alerts") == [("active", 5, "2")]
    assert rows(db, "SELECT state_payload->>'active',checkpoint_version FROM rule_group_states") == [("true", 7)]


def test_group_isolation_and_invalid_values(db):
    seed(db, 1, 1, 85)
    seed(db, 2, 2, 70, sensor="die1")
    seed(db, 3, 3, 70, fields={"temperature_unit": "F"})
    seed(db, 4, 4, 99, fields={"metric": "utilization"})
    engine = poller(db)
    assert run(engine) == 4
    assert rows(db, "SELECT signal_status,group_values->>'sensor_id' FROM alerts") == [("active", "die0")]
    assert rows(db, "SELECT count(*) FROM rule_group_states") == [(2,)]
    assert rows(db, "SELECT correlation_details->'rule_dispositions'->0->>'kind' FROM events ORDER BY received_at") == [
        ("APPLY",),
        ("APPLY",),
        ("INVALID_FOR_RULE",),
        ("NOT_APPLICABLE",),
    ]


def test_late_rebuild_preserves_latest_signal_and_adds_historical_episode(db):
    seed(db, 1, 10, 70)
    engine = poller(db)
    assert run(engine) == 1
    seed(db, 2, 5, 85, received=20)
    assert run(engine) == 1
    assert rows(db, "SELECT signal_status,event_count,evidence->>'episode_count' FROM alerts") == [
        ("recovered", 2, "1")
    ]
    assert rows(
        db, "SELECT correlation_details->'rebuilds' FROM events WHERE id='00000000-0000-0000-0000-000000000002'"
    )
    seed(db, 3, 7, 90, received=21)
    assert run(engine) == 1
    assert rows(db, "SELECT signal_status,event_count,evidence->>'high_observation_count' FROM alerts") == [
        ("recovered", 3, "2")
    ]


def test_same_timestamp_conflict_blocks_group_but_other_sensor_progresses(db):
    seed(db, 1, 5, 85)
    engine = poller(db)
    assert run(engine) == 1
    seed(db, 2, 5, 70, received=20)
    seed(db, 3, 6, 70, received=21)
    seed(db, 4, 7, 90, sensor="die1", received=22)
    run(engine)
    assert rows(db, "SELECT signal_status FROM alerts WHERE group_values->>'sensor_id'='die0'") == [("active",)]
    assert rows(db, "SELECT signal_status FROM alerts WHERE group_values->>'sensor_id'='die1'") == [("active",)]
    assert rows(db, "SELECT correlation_status FROM events ORDER BY received_at") == [
        ("processed",),
        ("pending",),
        ("pending",),
        ("processed",),
    ]
    metrics = engine.metrics.snapshot(engine.store, engine.worker)
    assert metrics["cache"]["observations"] > 0
    assert metrics["input_contract"]["guards"]["group_guard_targets"] == 1
    assert metrics["input_contract"]["guards"]["samples"][0]["sensor_id"] == "die0"


def test_transaction_failure_does_not_publish_partial_alert_or_cache(db, monkeypatch):
    seed(db, 1, 1, 85)
    engine = poller(db)
    original = engine.store._write_checkpoint

    def fail(*args):
        raise ValueError("injected CPU checkpoint failure")

    monkeypatch.setattr(engine.store, "_write_checkpoint", fail)
    with pytest.raises(Exception):
        run(engine)
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]
    assert rows(db, "SELECT count(*) FROM alert_events") == [(0,)]
    assert rows(db, "SELECT count(*) FROM rule_group_states") == [(0,)]
    assert not engine.worker.cache
    monkeypatch.setattr(engine.store, "_write_checkpoint", original)


def test_normalizer_to_storage_poller_and_real_alert_api(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.store.normalization import NormalizationStore
    from tests.test_cpu_temperature_mapping import mapped

    seed(db, 99, 0, 70)
    writer = NormalizationStore(connection=db)
    for i, value in enumerate([85, 90, 75], 1):
        raw, result = mapped(str(value), second=i)
        receipt = writer.append_raw(raw, raw_id=uuid4(), scope="live")
        writer.finalize(receipt, result)
        writer.finalize(receipt, result)
    engine = poller(db)
    assert run(engine) == 4
    from psycopg2.extensions import make_dsn

    monkeypatch.setenv("N42_DATABASE_DSN", make_dsn(os.environ["N42_TEST_DB_DSN"], dbname=db.info.dbname))
    monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
    client = TestClient(create_app())
    response = client.get("/api/v1/alerts?rule_key=cpu_high_temperature")
    assert response.status_code == 200
    alert = response.json()["items"][0]
    assert alert["signal_status"] == "recovered"
    assert alert["evidence"]["peak_temperature"] == 90
    assert alert["evidence"]["high_observation_count"] == 2
    events = client.get(f"/api/v1/alerts/{alert['id']}/events").json()["items"]
    assert len(events) == 3
    assert {x["relation_type"] for x in events} == {"trigger", "recovery"}
    history = client.get(f"/api/v1/alerts/{alert['id']}/history").json()["items"]
    assert any(x["reason_code"] == "CPU_TEMPERATURE_RECOVERED" for x in history)


def test_closed_alert_immutable_and_next_episode_uses_fresh_checkpoint(db):
    seed(db, 1, 1, 85)
    seed(db, 2, 2, 70)
    engine = poller(db)
    assert run(engine) == 2
    alert_id, version = rows(db, "SELECT id,state_version FROM alerts")[0]
    engine.store.lifecycle.close(alert_id, actor="cpu-test", authorize=lambda *_: True, expected_version=version)
    seed(db, 3, 3, 85)
    assert run(engine) == 1
    seed(db, 4, 2, 99, received=20)
    assert run(engine) == 1
    assert rows(db, "SELECT workflow_status,signal_status FROM alerts ORDER BY first_seen") == [
        ("closed", "recovered"),
        ("new", "active"),
    ]
    seed(db, 5, 4, 70)
    assert run(engine) == 1
    seed(db, 6, 3, 85, received=30)
    assert run(engine) == 1
    assert rows(db, "SELECT signal_status FROM alerts WHERE workflow_status='new'") == [("recovered",)]


def test_late_history_gap_is_detected_from_checkpoint_count(db):
    seed(db, 1, 5, 70)
    engine = poller(db)
    assert run(engine) == 1
    # Simulate a checkpoint attesting two applied observations but only one
    # retained fact. Do not disable the production raw/checkpoint FK protections.
    with db, db.cursor() as c:
        c.execute("UPDATE rule_group_states SET state_payload=jsonb_set(state_payload,'{observation_count}','2')")
    seed(db, 2, 3, 85, received=20)
    run(engine)
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]
    assert rows(
        db, "SELECT correlation_details->'rebuild'->>'reason_code' FROM events WHERE correlation_status='pending'"
    ) == [("CPU_HISTORY_INCOMPLETE_OR_LIMIT",)]


def test_publish_validate_immutable_and_disable(db):
    from tools.cpu_temperature_rule import publish, disable
    from copy import deepcopy

    publish(db, DEFINITION, version="1", severity=3, actor="cpu-test", reason="test rollout")
    assert rows(db, "SELECT enabled FROM rules") == [(True,)]
    disable(db, actor="cpu-test", reason="test rollback")
    assert rows(db, "SELECT enabled FROM rules") == [(False,)]
    with pytest.raises(ValueError, match="immutable"):
        changed = deepcopy(DEFINITION)
        changed["parameters"]["trigger_threshold"] = 100.0
        publish(db, changed, version="1", severity=3, actor="cpu-test", reason="invalid mutation")


def test_revision_change_and_disable_do_not_orphan_existing_incident(db):
    from copy import deepcopy

    seed(db, 1, 1, 85)
    engine = poller(db)
    assert run(engine) == 1
    changed = deepcopy(DEFINITION)
    changed["parameters"]["trigger_threshold"] = 95.0
    with db, db.cursor() as c:
        c.execute("UPDATE rules SET enabled=false")
        c.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
                    activated_at,alert_severity,definition) VALUES (%s,'cpu_high_temperature','2','CPU v2',
                    'cpu_high_temperature','1',true,%s,3,%s::jsonb)""",
            (str(uuid4()), T0, json.dumps(changed)),
        )
    seed(db, 2, 2, 70)
    seed(db, 3, 3, 85, sensor="die1")
    assert run(engine) == 2
    assert rows(db, "SELECT rule_version,signal_status FROM alerts") == [("1", "recovered")]
    with db, db.cursor() as c:
        c.execute("UPDATE rules SET enabled=false")
    seed(db, 4, 4, 85)
    seed(db, 5, 5, 99, sensor="die1")
    assert run(engine) == 2
    assert rows(db, "SELECT rule_version,signal_status FROM alerts") == [("1", "active")]


def test_cold_restart_on_new_connection_restores_durable_cpu_state(db):
    from contextlib import closing
    import psycopg2
    from psycopg2.extensions import make_dsn

    seed(db, 1, 1, 85)
    engine = poller(db)
    assert run(engine) == 1
    dsn = make_dsn(os.environ["N42_TEST_DB_DSN"], dbname=db.info.dbname)
    db.close()  # Simulate process loss, including advisory lock and all RAM state.
    with closing(psycopg2.connect(dsn)) as restarted:
        seed(restarted, 2, 2, 75)
        cold = poller(restarted, owner="cpu-restarted")
        assert not cold.worker.cache
        assert run(cold) == 1
        assert rows(restarted, "SELECT signal_status,event_count FROM alerts") == [("recovered", 2)]


def test_cpu_serialization_retry_is_atomic_and_does_not_double_count(db, monkeypatch):
    import psycopg2

    seed(db, 1, 1, 85)
    engine = poller(db)
    original = engine.store._write_checkpoint
    attempts = []

    def transient(*args):
        attempts.append(1)
        if len(attempts) == 1:
            raise psycopg2.errors.SerializationFailure("injected serialization retry")
        return original(*args)

    monkeypatch.setattr(engine.store, "_write_checkpoint", transient)
    engine.batch.retry_wait = lambda *_: None
    assert run(engine) == 1
    assert len(attempts) == 2
    assert rows(db, "SELECT event_count FROM alerts") == [(1,)]
    assert rows(db, "SELECT count(*) FROM alert_events") == [(1,)]
    assert rows(db, "SELECT checkpoint_version FROM rule_group_states") == [(1,)]


def test_live_and_replay_do_not_share_alerts_or_state(db):
    from app.store.postgres_correlation import PostgresCorrelationStore
    from app.workers.correlation_poller import CorrelationPoller
    from tests.test_worker_retry import SafeCoverage

    replay = "replay:" + str(uuid4())
    seed(db, 1, 1, 85)
    seed(db, 2, 2, 70)
    seed(db, 3, 3, 90, scope=replay)
    live = poller(db)
    assert run(live) == 2
    store = PostgresCorrelationStore(db, scope=replay, owner_instance_id="cpu-replay", owner_lock_key=66)
    store.acquire_owner()
    engine = CorrelationPoller(store, SafeCoverage())
    assert run(engine) == 1
    assert rows(db, "SELECT signal_status FROM alerts WHERE correlation_scope='live'") == [("recovered",)]
    assert rows(db, "SELECT signal_status FROM alerts WHERE correlation_scope<>'live'") == [("active",)]


def test_late_history_work_is_bounded(db, monkeypatch):
    import app.store.cpu_temperature_batch as adapter

    seed(db, 1, 5, 70)
    seed(db, 2, 10, 70)
    engine = poller(db)
    assert run(engine) == 2
    seed(db, 3, 7, 85, received=30)
    monkeypatch.setattr(adapter, "MAX_HISTORY", 1)
    run(engine)
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]
    assert rows(db, "SELECT checkpoint_version FROM rule_group_states") == [(2,)]


def test_history_index_migration_on_timescaledb_is_valid_and_repeatable(db):
    seed(db, 1, 1, 85)
    script = (Path(__file__).parents[1] / "docker/migrations/20261230_n42_66_cpu_history_index.sql").read_text()
    db.autocommit = True
    try:
        with db.cursor() as cursor:
            cursor.execute(script)
            cursor.execute(script)
            cursor.execute("SELECT indisvalid FROM pg_index WHERE indexrelid='idx_events_cpu_history_v1'::regclass")
            assert cursor.fetchone() == (True,)
    finally:
        db.autocommit = False


def test_one_hundred_high_observations_make_one_incident_with_bounded_checkpoint(db):
    for i in range(1, 101):
        seed(db, i, i, 85.0)
    engine = poller(db)
    assert run(engine) == 100
    assert rows(db, "SELECT count(*),sum(event_count) FROM alerts") == [(1, 100)]
    assert rows(db, "SELECT max(pg_column_size(state_payload))<2048 FROM rule_group_states") == [(True,)]
    assert engine.worker.cache_stats()["observations"] == 2


def test_native_cisco_alarm_and_measured_recovery_share_the_documented_sensor(db):
    from app.models.raw_event import RawEvent
    from app.pipeline.source_context import SourceContext
    from app.pipeline.storage_mapping import map_normalized_event
    from app.receiver.consumer import normalize_raw_event
    from app.store.normalization import NormalizationStore
    from tests.test_cpu_temperature_mapping import mapped

    seed(db, 99, 0, 70)
    raw = RawEvent(
        b"<185>Dec 7 00:00:01 cpu-lab %ENVMON-1-CPU_WARNING_OVERTEMP: "
        b"Warning: CPU temperature 85C exceeds threshold 80C.",
        "127.0.0.1",
        T0 + timedelta(seconds=2),
        "udp",
    )
    context = SourceContext(
        device_id=DEVICE,
        hostname="cpu-lab",
        timezone_name="UTC",
        reference="cisco-native-test-v1",
        reference_year=2026,
        clock_margin_ms=10,
        verified_until=T0 + timedelta(days=1),
    )
    writer = NormalizationStore(connection=db)
    receipt = writer.append_raw(raw, raw_id=uuid4(), scope="live")
    writer.finalize(receipt, map_normalized_event(raw, normalize_raw_event(raw), context=context))
    engine = poller(db)
    assert run(engine) == 2
    assert rows(db, "SELECT signal_status,group_values->>'component_id',group_values->>'sensor_id' FROM alerts") == [
        ("active", "system", "cpu-temperature")
    ]
    raw, result = mapped("75", component="system", sensor="cpu-temperature", second=3)
    receipt = writer.append_raw(raw, raw_id=uuid4(), scope="live")
    writer.finalize(receipt, result)
    assert run(engine) == 1
    assert rows(db, "SELECT signal_status,event_count FROM alerts") == [("recovered", 2)]
