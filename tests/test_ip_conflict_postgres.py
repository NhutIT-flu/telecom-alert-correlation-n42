"""Every test owns a disposable database; no shared application tables are used."""

import json
from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from tests.test_postgres_correlation_integration import isolated_db as _db, T0, DEVICE, RULE
from tests.test_worker_retry import poller
from tests.test_ip_conflict_definition import definition


@pytest.fixture
def db():
    yield from _db.__wrapped__()


def seed(db, number=1, seconds=0, **fields):
    received = T0 + timedelta(seconds=seconds + 1)
    attrs = {"vrf": "default", "vlan_id": 100, "duplicate_ip": "10.10.5.100", "mac_address": None, **fields}
    meta = {
        "normalization_schema_version": 1,
        "parser_revision": "fixture",
        "network_domain_version": "lab-1",
        "network_domain_reference": "synthetic",
    }
    raw_id = str(uuid4())
    with db, db.cursor() as c:
        c.execute("INSERT INTO devices(id,hostname) VALUES (%s,'nexus-fixture') ON CONFLICT DO NOTHING", (str(DEVICE),))
        c.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
            activated_at,alert_severity,definition) VALUES (%s,'ip_conflict','1','IP Conflict',
            'ip_conflict','1',true,%s,4,%s::jsonb) ON CONFLICT DO NOTHING""",
            (str(RULE), T0 - timedelta(seconds=1), json.dumps(definition())),
        )
        c.execute(
            """INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source,correlation_scope,parse_status)
            VALUES (%s,'synthetic DUPADDR',%s,'api','live','pending')""",
            (raw_id, received),
        )
        c.execute(
            """INSERT INTO events(id,received_at,creator_raw_id,event_time,time_status,device_id,event_type,
            correlation_scope,normalization_status,attributes,source_metadata)
            VALUES (%s,%s,%s,%s,'parsed',%s,'ip_conflict_observation','live','success',%s::jsonb,%s::jsonb)""",
            (
                str(UUID(int=number)),
                received,
                raw_id,
                T0 + timedelta(seconds=seconds),
                str(DEVICE),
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


def test_first_report_retry_and_network_isolation(db):
    seed(db)
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=100)) == 1
    assert rows(db, "SELECT event_count,group_values FROM alerts")[0][0] == 1
    assert engine.run_once(T0 + timedelta(seconds=100)) == 0
    seed(db, 2, 10, mac_address="aabbccdd1234")
    seed(db, 3, 10, vlan_id=200)
    seed(db, 4, 10, vrf="other")
    assert engine.run_once(T0 + timedelta(seconds=100)) == 3
    assert sorted(x[0] for x in rows(db, "SELECT event_count FROM alerts")) == [1, 1, 2]
    assert len(rows(db, "SELECT * FROM alert_events")) == 4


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


def test_missing_domain_guard_blocks_quiet(db):
    seed(db)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    seed(db, 2, 50, vrf=None)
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


def test_late_historical_report_does_not_leave_recovered_alert_active(db):
    seed(db, 1, 100)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=150))
    engine.run_once(T0 + timedelta(seconds=405))
    seed(db, 2, 50)
    engine.run_once(T0 + timedelta(seconds=405))
    assert rows(db, "SELECT event_count,signal_status FROM alerts") == [(2, "recovered")]


def test_new_report_at_quiet_deadline_precedes_timer(db):
    seed(db)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    seed(db, 2, 300)
    engine.run_once(T0 + timedelta(seconds=305))
    assert rows(db, "SELECT event_count,signal_status FROM alerts") == [(2, "active")]
    assert rows(db, "SELECT 1 FROM alert_state_history WHERE reason_code='IP_CONFLICT_REPORTS_QUIET'") == []


def test_atomic_rollback_when_checkpoint_write_fails(db, monkeypatch):
    from app.models.correlation_batch import BatchFailed

    seed(db)
    engine = poller(db)

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic checkpoint failure")

    monkeypatch.setattr(engine.store, "_write_checkpoint", fail)
    with pytest.raises(BatchFailed):
        engine.run_once(T0 + timedelta(seconds=100))
    assert rows(db, "SELECT * FROM alerts") == []
    assert rows(db, "SELECT * FROM alert_events") == []


def test_delayed_report_inside_previous_quiet_period_corrects_same_episode(db):
    seed(db)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    engine.run_once(T0 + timedelta(seconds=305))
    seed(db, 2, 100)
    engine.run_once(T0 + timedelta(seconds=350))
    assert rows(db, "SELECT event_count,signal_status,evidence->>'episode_event_count' FROM alerts") == [
        (2, "active", "2")
    ]
    engine.run_once(T0 + timedelta(seconds=405))
    assert rows(db, "SELECT signal_status FROM alerts") == [("recovered",)]


def test_malformed_domain_guard_blocks_device_not_only_invalid_key(db):
    seed(db)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    seed(db, 2, 50, vlan_id=0, vrf="other")
    engine.run_once(T0 + timedelta(seconds=100))
    engine.run_once(T0 + timedelta(seconds=305))
    assert rows(db, "SELECT signal_status FROM alerts") == [("active",)]


def gap_coverage(safe_since):
    from tests.test_worker_retry import SafeCoverage
    from dataclasses import replace

    class Coverage(SafeCoverage):
        def read(self, now):
            return replace(super().read(now), safe_since=T0 + timedelta(seconds=safe_since), gap_epoch=1)

    return Coverage()


def test_report_after_gap_updates_active_episode_instead_of_deadlocking(db):
    seed(db)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    engine.coverage = gap_coverage(200)
    seed(db, 2, 350)
    assert engine.run_once(T0 + timedelta(seconds=400)) == 1
    assert rows(db, "SELECT event_count,signal_status FROM alerts") == [(2, "active")]


def test_guard_between_old_and_new_quiet_deadline_blocks_recovery(db):
    seed(db)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    engine.coverage = gap_coverage(200)
    seed(db, 2, 350, vrf=None)
    engine.run_once(T0 + timedelta(seconds=400))
    engine.run_once(T0 + timedelta(seconds=505))
    assert rows(db, "SELECT signal_status FROM alerts") == [("active",)]


def test_late_replay_same_uuid_preserves_full_locators_and_final_snapshot(db):
    seed(db, 1, 100)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=150))
    seed(db, 1, 50)
    assert engine.run_once(T0 + timedelta(seconds=150)) == 1
    assert rows(db, "SELECT event_count,evidence->>'episode_event_count',evidence->>'last_event_time' FROM alerts") == [
        (2, "2", (T0 + timedelta(seconds=100)).isoformat())
    ]
    assert rows(db, "SELECT count(*) FROM alert_events") == [(2,)]


def test_recurrence_preserves_ack_and_closed_alert_is_immutable(db):
    seed(db)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    old_id = rows(db, "SELECT id FROM alerts")[0][0]
    writer = engine.store.lifecycle
    writer.acknowledge(old_id, actor="lab", authorize=lambda *args: True)
    engine.run_once(T0 + timedelta(seconds=305))
    seed(db, 2, 400)
    engine.run_once(T0 + timedelta(seconds=450))
    assert rows(db, "SELECT id,signal_status,workflow_status FROM alerts") == [(old_id, "active", "acknowledged")]
    engine.run_once(T0 + timedelta(seconds=705))
    version = rows(db, "SELECT state_version FROM alerts")[0][0]
    writer.close(old_id, actor="lab", authorize=lambda *args: True, expected_version=version)
    before = rows(db, "SELECT * FROM alerts WHERE workflow_status='closed'")
    seed(db, 3, 800)
    engine.run_once(T0 + timedelta(seconds=850))
    assert rows(db, "SELECT * FROM alerts WHERE workflow_status='closed'") == before
    assert rows(db, "SELECT count(*) FROM alerts") == [(2,)]


def test_guard_from_other_valid_vlan_does_not_block_quiet(db):
    seed(db)
    engine = poller(db)
    engine.run_once(T0 + timedelta(seconds=100))
    seed(db, 2, 50, vlan_id=200)
    # A missing clock proof can affect its own valid key, not VLAN 100.
    with db, db.cursor() as c:
        c.execute("UPDATE events SET time_status='unknown',event_time=NULL WHERE id=%s", (str(UUID(int=2)),))
    engine.run_once(T0 + timedelta(seconds=100))
    engine.run_once(T0 + timedelta(seconds=305))
    assert rows(db, "SELECT signal_status FROM alerts") == [("recovered",)]


def test_restore_after_commit_reply_is_lost_does_not_duplicate(db, monkeypatch):
    import psycopg2
    from contextlib import contextmanager

    seed(db)
    engine = poller(db)
    repository = engine.batch.repository
    original = repository.transaction
    lost = []

    @contextmanager
    def commit_then_lose_reply(*args, **kwargs):
        with original(*args, **kwargs) as transaction:
            yield transaction
        if not lost:
            lost.append(True)
            raise psycopg2.OperationalError("synthetic lost commit reply")

    monkeypatch.setattr(repository, "transaction", commit_then_lose_reply)
    engine.batch.retry_wait = lambda seconds: None
    assert engine.run_once(T0 + timedelta(seconds=100)) == 1
    assert rows(db, "SELECT event_count FROM alerts") == [(1,)]
    assert rows(db, "SELECT count(*) FROM alert_events") == [(1,)]
