"""PostgreSQL BGP integration. Enabled publications exist only in isolated test DBs."""

import json
import os
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4
import pytest
import psycopg2
from tests.test_postgres_correlation_integration import isolated_db as _db, DEVICE, RULE, T0
from tests.test_worker_retry import poller
from app.services.rule_registry import RuleRegistry, default_registrations

DEFINITION = {
    "subscribed_event_types": ["bgp_session_observation", "bgp_session_diagnostic"],
    "group_by": ["device_id", "routing_instance", "peer_ip"],
    "parameters": {"hold_down_seconds": 30},
    "recovery": {"mode": "observed_state", "state": "ESTABLISHED"},
}
MIGRATION = Path(__file__).parents[1] / "docker/migrations/20261210_n42_65_evidence_roles.sql"
ALERT_STREAM_MIGRATION = Path(__file__).parents[1] / "docker/migrations/20261215_n42_alert_stream.sql"


@pytest.fixture
def db():
    for conn in _db.__wrapped__():
        with conn, conn.cursor() as c:
            c.execute(MIGRATION.read_text(encoding="utf-8-sig"))
        yield conn


def seed(db, number, seconds, state="DOWN", *, received=None, diagnostic=None, fields_override=None):
    fields = {"peer_ip": "192.0.2.10", "routing_instance": "VRF-A", "session_state": state}
    kind = "bgp_session_observation"
    metadata = {"normalization_schema_version": 1, "parser_revision": "synthetic-bgp-test"}
    metadata.update(bgp_profile="lab-adjchange-v1", bgp_profile_verified=True)
    if diagnostic is not None:
        kind = "bgp_session_diagnostic"
        fields = {
            "peer_ip": "192.0.2.10",
            "routing_instance": "VRF-A",
            "related_event_id": str(UUID(int=diagnostic)),
            "related_event_received_at": (T0 + timedelta(seconds=1)).isoformat(),
            "down_reason": "hold_timer_expired",
        }
        metadata["bgp_diagnostic_link_verified"] = True
    fields.update(fields_override or {})
    received_at = T0 + timedelta(seconds=seconds + 1 if received is None else received)
    raw_id = uuid4()
    with db, db.cursor() as c:
        c.execute("INSERT INTO devices(id,hostname) VALUES (%s,'bgp-lab') ON CONFLICT DO NOTHING", (str(DEVICE),))
        c.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
            activated_at,alert_severity,definition) VALUES (%s,'bgp_peer_down','1','BGP lab',
            'bgp_peer_down','1',true,%s,3,%s::jsonb) ON CONFLICT DO NOTHING""",
            (str(RULE), T0 - timedelta(seconds=1), json.dumps(DEFINITION)),
        )
        c.execute(
            """INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source,correlation_scope,parse_status)
            VALUES (%s,'synthetic BGP',%s,'api','live','pending')""",
            (str(raw_id), received_at),
        )
        c.execute(
            """INSERT INTO events(id,received_at,creator_raw_id,event_time,time_status,device_id,event_type,
            correlation_scope,normalization_status,attributes,source_metadata)
            VALUES (%s,%s,%s,%s,'parsed',%s,%s,'live','success',%s::jsonb,%s::jsonb)""",
            (
                str(UUID(int=number)),
                received_at,
                str(raw_id),
                T0 + timedelta(seconds=seconds),
                str(DEVICE),
                kind,
                json.dumps(fields),
                json.dumps(metadata),
            ),
        )
        c.execute(
            """UPDATE raw_syslogs SET parse_status='success',event_id=%s,event_received_at=%s
            WHERE raw_id=%s""",
            (str(UUID(int=number)), received_at, str(raw_id)),
        )


def engine(db):
    result = poller(db)
    bindings = tuple(
        replace(x, activation_supported=True) if x.handler_key == "bgp_peer_down" else x
        for x in default_registrations()
    )
    result.store._rule_registry = RuleRegistry(bindings)
    return result


def rows(db, query):
    with db, db.cursor() as c:
        c.execute(query)
        return c.fetchall()


def test_bgp_alert_and_ack_are_published_to_realtime_stream(db, monkeypatch):
    from app.store import alert_stream
    from app.main import create_app
    from fastapi.testclient import TestClient

    parameters = psycopg2.extensions.parse_dsn(os.environ["N42_TEST_DB_DSN"])
    parameters["dbname"] = db.get_dsn_parameters()["dbname"]
    test_dsn = psycopg2.extensions.make_dsn(**parameters)

    with db, db.cursor() as cursor:
        cursor.execute(ALERT_STREAM_MIGRATION.read_text(encoding="utf-8-sig"))
    alert_stream.acquire_stream_lease(test_dsn, owner_token="isolated-bgp-test")
    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    worker.run_once(T0 + timedelta(seconds=40))

    alert_id, active_version = rows(db, "SELECT id,state_version FROM alerts WHERE rule_key='bgp_peer_down'")[0]
    initial, more, watermark = alert_stream.read(test_dsn, after=0)
    assert not more
    assert initial[-1][0]["id"] == str(alert_id)
    assert initial[-1][0]["rule_key"] == "bgp_peer_down"
    assert initial[-1][0]["state_version"] == active_version
    assert initial[-1][0]["signal_status"] == "active"

    worker.store.lifecycle.acknowledge(alert_id, actor="lab", authorize=lambda *args: True)
    updated, more, next_watermark = alert_stream.read(test_dsn, after=watermark)
    assert not more
    assert next_watermark > watermark
    assert len(updated) == 1
    assert updated[0][0]["id"] == str(alert_id)
    assert updated[0][0]["state_version"] == active_version + 1
    assert updated[0][0]["workflow_status"] == "acknowledged"

    monkeypatch.setenv("N42_DATABASE_DSN", test_dsn)
    monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    response = TestClient(create_app()).get("/api/v1/alerts/changes", params={"after": alert_stream.encode(watermark)})
    assert response.status_code == 200
    assert response.json()["items"] == [updated[0][0]]


@pytest.mark.parametrize("recovery", [29, 30])
def test_boundary_no_alert(db, recovery):
    seed(db, 1, 0)
    seed(db, 2, recovery, "ESTABLISHED")
    worker = engine(db)
    assert worker.run_once(T0 + timedelta(seconds=40)) == 2
    worker.run_once(T0 + timedelta(seconds=45))
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]
    assert rows(db, "SELECT correlation_status FROM events ORDER BY event_time") == [("processed",), ("processed",)]


def test_backlog_preserves_activation_then_recovery(db):
    seed(db, 1, 0)
    seed(db, 2, 31, "ESTABLISHED")
    worker = engine(db)
    assert worker.run_once(T0 + timedelta(seconds=40)) == 2
    assert rows(db, "SELECT signal_status,event_count,severity FROM alerts") == [("recovered", 2, 3)]
    history = rows(
        db,
        """SELECT effective_at,after_state->>'signal_status' FROM alert_state_history
        WHERE before_state->>'signal_status' IS DISTINCT FROM after_state->>'signal_status'
        ORDER BY recorded_at,state_version""",
    )
    assert [(stamp - T0, signal) for stamp, signal in history[:2]] == [
        (timedelta(seconds=30), "active"),
        (timedelta(seconds=31), "recovered"),
    ]
    assert sorted(rows(db, "SELECT relation_type FROM alert_events")) == [("recovery",), ("trigger",)]


def test_many_downs_timer_roles_and_restore(db):
    for n, t in enumerate((0, 10, 20), 1):
        seed(db, n, t)
    worker = engine(db)
    assert worker.run_once(T0 + timedelta(seconds=25)) == 3
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]
    assert worker.run_once(T0 + timedelta(seconds=40)) == 0
    assert rows(db, "SELECT signal_status,event_count FROM alerts") == [("active", 3)]
    assert sorted(rows(db, "SELECT relation_type FROM alert_events")) == [
        ("supporting_down",),
        ("supporting_down",),
        ("trigger",),
    ]
    assert rows(db, "SELECT current_trigger_count,current_evidence_count FROM alert_evidence_counts") == [(1, 3)]
    worker.run_once(T0 + timedelta(seconds=50))
    assert rows(db, "SELECT count(*) FROM alert_state_history") == [(2,)]
    state = next(iter(worker.worker.cache.values()))
    assert worker.store.load_checkpoint(next(iter(worker.worker.cache))) == state


def test_late_established_resolves_review_and_preserves_ack(db):
    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    worker.run_once(T0 + timedelta(seconds=40))
    alert_id = rows(db, "SELECT id FROM alerts")[0][0]
    worker.store.lifecycle.acknowledge(alert_id, actor="lab", authorize=lambda *args: True)
    seed(db, 2, 20, "ESTABLISHED", received=45)
    assert worker.run_once(T0 + timedelta(seconds=50)) == 1
    assert rows(db, "SELECT signal_status,workflow_status,evidence_review_required FROM alerts") == [
        ("recovered", "acknowledged", False)
    ]
    assert rows(
        db, "SELECT count(*) FROM alert_state_history WHERE reason_code='EVIDENCE_REVIEW_RESOLVED_ESTABLISHED'"
    ) == [(1,)]
    assert rows(
        db, "SELECT effective_at FROM alert_state_history WHERE reason_code='EVIDENCE_REVIEW_RESOLVED_ESTABLISHED'"
    )[0][0] >= T0 + timedelta(seconds=30)
    version = rows(db, "SELECT state_version FROM alerts")[0][0]
    worker.store.lifecycle.close(alert_id, actor="lab", authorize=lambda *args: True, expected_version=version)
    assert rows(db, "SELECT workflow_status FROM alerts") == [("closed",)]


def test_diagnostic_does_not_reactivate_recovered(db):
    seed(db, 1, 0)
    seed(db, 2, 31, "ESTABLISHED")
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=40))
    seed(db, 3, 32, diagnostic=1)
    assert worker.run_once(T0 + timedelta(seconds=50)) == 1
    assert rows(db, "SELECT signal_status,event_count FROM alerts") == [("recovered", 3)]
    assert rows(db, "SELECT relation_type FROM alert_events WHERE event_id='00000000-0000-0000-0000-000000000003'") == [
        ("supporting_reason",)
    ]


def test_recurrence_keeps_ack_and_closed_alert_is_immutable(db):
    seed(db, 1, 0)
    seed(db, 2, 31, "ESTABLISHED")
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=40))
    old_id = rows(db, "SELECT id FROM alerts")[0][0]
    writer = worker.store.lifecycle
    writer.acknowledge(old_id, actor="lab", authorize=lambda *args: True)
    seed(db, 3, 50)
    worker.run_once(T0 + timedelta(seconds=55))
    worker.run_once(T0 + timedelta(seconds=85))
    assert rows(db, "SELECT id,signal_status,workflow_status FROM alerts") == [(old_id, "active", "acknowledged")]
    version = rows(db, "SELECT state_version FROM alerts")[0][0]
    with pytest.raises(ValueError, match="recovered"):
        writer.close(old_id, actor="lab", authorize=lambda *args: True, expected_version=version)
    seed(db, 4, 90, "ESTABLISHED")
    worker.run_once(T0 + timedelta(seconds=95))
    version = rows(db, "SELECT state_version FROM alerts")[0][0]
    writer.close(old_id, actor="lab", authorize=lambda *args: True, expected_version=version)
    before = rows(db, "SELECT * FROM alerts")[0]
    seed(db, 5, 100)
    worker.run_once(T0 + timedelta(seconds=105))
    worker.run_once(T0 + timedelta(seconds=135))
    assert rows(db, "SELECT count(*) FROM alerts") == [(2,)]
    assert rows(db, "SELECT * FROM alerts WHERE workflow_status='closed'")[0] == before


def test_batch_failure_rolls_back_timer_alert_checkpoint_and_cache(db, monkeypatch):
    from app.models.correlation_batch import BatchFailed

    seed(db, 1, 0)
    seed(db, 2, 31, "ESTABLISHED")
    worker = engine(db)
    record = worker.store.lifecycle.record

    def fail(*args, **kwargs):
        raise ValueError("injected audit failure")

    monkeypatch.setattr(worker.store.lifecycle, "record", fail)
    with pytest.raises(BatchFailed):
        worker.run_once(T0 + timedelta(seconds=40))
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]
    assert rows(db, "SELECT count(*) FROM rule_group_states") == [(0,)]
    assert worker.worker.cache == {}
    monkeypatch.setattr(worker.store.lifecycle, "record", record)
    worker.batch.repository.requeue_failed(
        actor="lab", reason="audit failure fixed", request_id=uuid4(), authorize=lambda *args: True
    )
    assert worker.run_once(T0 + timedelta(seconds=45)) == 2
    assert rows(db, "SELECT count(*),sum(event_count) FROM alerts") == [(1, 2)]
    worker.run_once(T0 + timedelta(seconds=50))
    assert rows(db, "SELECT count(*),sum(event_count) FROM alerts") == [(1, 2)]


def test_partial_input_guard_blocks_activation(db):
    seed(db, 1, 0)
    # A malformed Established could hide recovery; classify it before the timer deadline.
    seed(db, 2, 20, "INVALID")
    worker = engine(db)
    assert worker.run_once(T0 + timedelta(seconds=40)) == 2
    worker.run_once(T0 + timedelta(seconds=50))
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]
    assert (
        rows(
            db,
            """SELECT correlation_details->'guards'->0->>'reason_code' FROM events
        WHERE id='00000000-0000-0000-0000-000000000002'""",
        )
        == [("INVALID_SESSION_STATE",)]
    )


@pytest.mark.parametrize(
    "message",
    [
        "VRF blue neighbor 192.0.2.2 Up",
        "VRF blue neighbor 192.0.2.2 Established trailing-unknown",
    ],
)
def test_mapped_ambiguous_recovery_guard_survives_processing_and_restart(db, message):
    from tests.test_bgp_normalization_mapping import mapped

    seed(db, 1, 0, fields_override={"routing_instance": "blue", "peer_ip": "192.0.2.2"})
    seed(db, 2, 20)
    result = mapped(message)
    with db, db.cursor() as cursor:
        cursor.execute(
            "UPDATE raw_syslogs SET parse_status='partial' WHERE event_id=%s",
            (str(UUID(int=2)),),
        )
        cursor.execute(
            """UPDATE events SET attributes=%s::jsonb,source_metadata=%s::jsonb,
            normalization_status='partial',event_type=%s WHERE id=%s""",
            (
                json.dumps(result.event_row["attributes"]),
                json.dumps(result.event_row["source_metadata"]),
                result.event_row["event_type"],
                str(UUID(int=2)),
            ),
        )
    worker = engine(db)
    assert worker.run_once(T0 + timedelta(seconds=40)) == 2
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]
    assert rows(db, "SELECT correlation_status FROM events WHERE id='00000000-0000-0000-0000-000000000002'") == [
        ("processed",)
    ]
    assert rows(
        db,
        "SELECT correlation_details->'guards'->0->>'scope_kind' FROM events "
        "WHERE id='00000000-0000-0000-0000-000000000002'",
    ) == [("group",)]
    # A fresh store/worker must honor persisted guards even after input is processed.
    restarted = engine(db)
    restarted.run_once(T0 + timedelta(seconds=80))
    seed(db, 3, 85, fields_override={"routing_instance": "blue", "peer_ip": "192.0.2.2"})
    restarted.run_once(T0 + timedelta(seconds=120))
    restarted.run_once(T0 + timedelta(seconds=125))
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]


def test_revoking_device_profile_blocks_existing_deadline(db, monkeypatch):
    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    monkeypatch.delenv("N42_BGP_LAB_DEVICE_IDS", raising=False)
    worker.run_once(T0 + timedelta(seconds=40))
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]


def test_deadline_requires_proven_profile_on_exact_start_locator(db):
    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    with db, db.cursor() as cursor:
        cursor.execute(
            "UPDATE events SET source_metadata=source_metadata - 'bgp_profile_verified' WHERE id=%s",
            (str(UUID(int=1)),),
        )
    # A different accepted observation must not certify the original checkpoint anchor.
    seed(db, 2, 10)
    worker.run_once(T0 + timedelta(seconds=15))
    worker.run_once(T0 + timedelta(seconds=40))
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]


def test_draft_remains_unpublished_with_no_runtime_candidate(db):
    seed(db, 1, 0)
    # Test fixture publications are isolated; production default registry requires disabled draft.
    with db, db.cursor() as c:
        # Create a fresh draft identity rather than editing an immutable publication.
        c.execute("UPDATE rules SET enabled=false")
        c.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
            alert_severity,definition) VALUES
            (%s,'bgp_peer_down_draft','1','draft','bgp_peer_down','1',false,3,%s::jsonb)""",
            (str(uuid4()), json.dumps(DEFINITION)),
        )
    worker = engine(db)
    assert worker.run_once(T0 + timedelta(seconds=40)) == 1
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]


def test_evidence_roles_allow_zero_current_trigger_after_resolution(db):
    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    worker.run_once(T0 + timedelta(seconds=40))
    seed(db, 2, 20, "ESTABLISHED", received=45)
    worker.run_once(T0 + timedelta(seconds=50))
    assert rows(db, "SELECT event_count FROM alerts") == [(2,)]
    assert rows(db, "SELECT current_trigger_count FROM alert_evidence_counts") == [(0,)]
    assert rows(db, "SELECT evidence->>'current_trigger_count' FROM alerts") == [("0",)]
    assert rows(db, "SELECT relation_type,evidence_active FROM alert_events ORDER BY event_id") == [
        ("trigger", False),
        ("recovery", True),
    ]


def test_large_candidate_loads_history_without_losing_evidence(db):
    for n in range(1, 521):
        seed(db, n, (n - 1) / 100)
    worker = engine(db)
    assert worker.run_once(T0 + timedelta(seconds=20)) == 500
    assert worker.run_once(T0 + timedelta(seconds=20)) == 20
    worker.run_once(T0 + timedelta(seconds=40))
    assert rows(db, "SELECT event_count FROM alerts") == [(520,)]
    assert rows(db, "SELECT current_trigger_count,current_evidence_count FROM alert_evidence_counts") == [(1, 520)]
    assert rows(db, "SELECT evidence->>'down_report_count',evidence->>'qualified_episode_count' FROM alerts") == [
        ("520", "1")
    ]


def test_reactivation_serializes_with_stale_close(db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from tests.test_result_committer import peer, wait_for_row_lock
    from app.services.result_committer import ResultCommitter

    seed(db, 1, 0)
    seed(db, 2, 31, "ESTABLISHED")
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=40))
    alert_id, version = rows(db, "SELECT id,state_version FROM alerts")[0]
    seed(db, 3, 50)
    worker.run_once(T0 + timedelta(seconds=55))
    other = peer(db)
    contender = ResultCommitter(other, "live")
    record = worker.store.lifecycle.record
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = []

            def compete(cursor, target, generation, at, reason, *args, **kwargs):
                if reason == "BGP_DOWN_PERSISTENT":
                    pending.append(
                        pool.submit(
                            contender.close,
                            alert_id,
                            actor="lab",
                            authorize=lambda *args: True,
                            expected_version=version,
                        )
                    )
                    wait_for_row_lock(cursor, other.get_backend_pid())
                return record(cursor, target, generation, at, reason, *args, **kwargs)

            monkeypatch.setattr(worker.store.lifecycle, "record", compete)
            worker.run_once(T0 + timedelta(seconds=85))
            assert len(pending) == 1
            with pytest.raises(ValueError, match="recovered"):
                pending[0].result(timeout=5)
    finally:
        other.close()
    assert rows(db, "SELECT signal_status,workflow_status FROM alerts") == [("active", "new")]


def test_crash_after_commit_restores_bgp_checkpoint_without_duplicate(db, monkeypatch):
    from app.workers.correlation_poller import CorrelationPoller
    from tests.test_worker_retry import SafeCoverage

    seed(db, 1, 0)
    seed(db, 2, 31, "ESTABLISHED")
    worker = engine(db)

    def crash(*args):
        raise RuntimeError("injected cache crash")

    monkeypatch.setattr(worker.batch, "publish_cache", crash)
    with pytest.raises(RuntimeError, match="cache crash"):
        worker.run_once(T0 + timedelta(seconds=40))
    before = rows(db, "SELECT count(*) FROM alert_state_history")
    restarted = CorrelationPoller(worker.store, SafeCoverage())
    assert restarted.run_once(T0 + timedelta(seconds=45)) == 0
    assert rows(db, "SELECT count(*) FROM alert_state_history") == before
    assert rows(db, "SELECT event_count,signal_status FROM alerts") == [(2, "recovered")]


def test_disabled_candidate_cancels_deadline_with_durable_reason(db):
    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    with db, db.cursor() as c:
        c.execute("UPDATE rules SET enabled=false")
    worker.run_once(T0 + timedelta(seconds=40))
    assert rows(db, "SELECT next_check_at FROM rule_group_states") == [(None,)]
    assert rows(db, "SELECT state_payload->>'phase',state_payload->>'reason' FROM rule_group_states") == [
        ("UNCERTAIN", "BGP_REVISION_DISABLED")
    ]
    assert rows(db, "SELECT count(*) FROM alerts") == [(0,)]


def test_migration_preserves_link_flap_behavior(db):
    from tests.test_worker_retry import seed_stream

    seed_stream(db)
    worker = poller(db)
    assert worker.run_once(T0 + timedelta(seconds=30)) == 6
    assert rows(db, "SELECT event_count,root_cause_type FROM alerts") == [(6, "LINK_FLAP")]
    assert rows(db, "SELECT current_trigger_count FROM alert_evidence_counts") == [(6,)]


def test_review_blocks_close_and_incomplete_proof_cannot_resolve(db):
    from app.services.bgp_runtime import BgpExecution

    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    worker.run_once(T0 + timedelta(seconds=40))
    with db, db.cursor() as c:
        c.execute("UPDATE alerts SET evidence_review_required=true RETURNING id,state_version")
        alert_id, version = c.fetchone()
    with pytest.raises(ValueError, match="review"):
        worker.store.lifecycle.close(alert_id, actor="lab", authorize=lambda *args: True, expected_version=version)
    with pytest.raises(ValueError, match="proof"):
        with db, db.cursor() as c:
            worker.store.lifecycle.resolve_evidence_review(
                c,
                alert_id,
                expected_version=version,
                frontier=T0 + timedelta(seconds=40),
                evidence=(),
                proof=BgpExecution("INCOMPLETE", None),
            )
    assert rows(db, "SELECT signal_status,evidence_review_required FROM alerts") == [("active", True)]


def test_late_down_adds_old_episode_evidence_without_reactivation(db):
    seed(db, 1, 0)
    seed(db, 2, 40, "ESTABLISHED")
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=45))
    seed(db, 3, 20, received=50)
    assert worker.run_once(T0 + timedelta(seconds=55)) == 1
    assert rows(db, "SELECT signal_status,event_count FROM alerts") == [("recovered", 3)]
    assert rows(db, "SELECT current_trigger_count FROM alert_evidence_counts") == [(1,)]
    assert rows(db, "SELECT relation_type FROM alert_events WHERE event_id='00000000-0000-0000-0000-000000000003'") == [
        ("supporting_down",)
    ]


def test_gap_cancels_old_candidate_and_requires_fresh_down(db):
    from app.services.source_coverage import CoverageSnapshot

    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))

    class NewEpoch:
        def read(self, now):
            return CoverageSnapshot(now, now, True, False, False, True, 0, T0 + timedelta(seconds=40), 1)

    worker.coverage = NewEpoch()
    worker.run_once(T0 + timedelta(seconds=45))
    assert rows(db, "SELECT state_payload->>'phase',next_check_at FROM rule_group_states") == [("UNCERTAIN", None)]
    seed(db, 2, 50)
    worker.run_once(T0 + timedelta(seconds=55))
    assert rows(db, "SELECT next_check_at FROM rule_group_states") == [(T0 + timedelta(seconds=80),)]
    worker.run_once(T0 + timedelta(seconds=85))
    assert rows(db, "SELECT first_seen,event_count FROM alerts") == [(T0 + timedelta(seconds=80), 1)]
