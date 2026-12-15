"""Rule-owned acceptance checks against the shared PostgreSQL transaction path."""

import pytest
from datetime import timedelta
from tests.test_bgp_postgres import db as _bgp_db, seed, engine, rows
from tests.test_postgres_correlation_integration import T0


@pytest.fixture
def db():
    yield from _bgp_db.__wrapped__()


def test_shifted_activation_corrects_roles_without_losing_positive_trigger(db):
    seed(db, 1, 10)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=15))
    worker.run_once(T0 + timedelta(seconds=45))
    seed(db, 2, 5, received=50)
    assert worker.run_once(T0 + timedelta(seconds=55)) == 1
    assert rows(db, "SELECT signal_status,evidence_review_required,event_count FROM alerts") == [("active", False, 2)]
    assert rows(db, "SELECT current_trigger_count,current_evidence_count FROM alert_evidence_counts") == [(1, 2)]
    assert rows(db, "SELECT relation_type FROM alert_events ORDER BY event_id") == [("supporting_down",), ("trigger",)]


def test_review_does_not_erase_fresh_candidate_or_stop_its_timer(db):
    seed(db, 1, 0)
    seed(db, 2, 40, "ESTABLISHED")
    seed(db, 3, 50)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=55))
    seed(db, 4, 20, "ESTABLISHED", received=60)
    assert worker.run_once(T0 + timedelta(seconds=65)) == 1
    assert rows(db, "SELECT state_payload->>'phase',next_check_at FROM rule_group_states") == [
        ("WAITING", T0 + timedelta(seconds=80))
    ]
    worker.run_once(T0 + timedelta(seconds=85))
    assert rows(db, "SELECT signal_status,evidence_review_required FROM alerts") == [("active", False)]


def test_replacement_publication_cancels_waiting_candidate_before_old_deadline(db):
    from uuid import uuid4
    import json
    from tests.test_bgp_postgres import DEFINITION

    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    replacement = uuid4()
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
        cursor.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,
            enabled,activated_at,alert_severity,definition) VALUES (%s,'bgp_peer_down','2','replacement',
            'bgp_peer_down','1',true,%s,3,%s::jsonb)""",
            (str(replacement), T0 + timedelta(seconds=5), json.dumps(DEFINITION)),
        )
    worker.store.load_rule_registry(refresh=True)
    assert rows(db, "SELECT next_check_at FROM rule_group_states") == [(None,)]
    assert rows(db, "SELECT state_payload->>'reason' FROM rule_group_states") == [("BGP_REVISION_REPLACED",)]
    cancelled = rows(db, "SELECT checkpoint_version FROM rule_group_states")
    worker.store.load_rule_registry(refresh=True)
    assert rows(db, "SELECT checkpoint_version FROM rule_group_states") == cancelled
    assert worker.run_once(T0 + timedelta(seconds=10)) == 0
    assert worker.worker.cache == {}
    seed(db, 2, 8)
    worker.run_once(T0 + timedelta(seconds=13))
    assert rows(db, "SELECT next_check_at FROM rule_group_states ORDER BY next_check_at NULLS FIRST") == [
        (None,),
        (T0 + timedelta(seconds=38),),
    ]


def test_recovered_old_revision_stays_owner_after_replacement(db):
    from uuid import uuid4
    import json
    from tests.test_bgp_postgres import DEFINITION

    seed(db, 1, 0)
    seed(db, 2, 31, "ESTABLISHED")
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=40))
    changed = json.loads(json.dumps(DEFINITION))
    changed["parameters"]["hold_down_seconds"] = 10
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
        cursor.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,
            enabled,activated_at,alert_severity,definition) VALUES (%s,'bgp_peer_down','2','replacement',
            'bgp_peer_down','1',true,%s,3,%s::jsonb)""",
            (str(uuid4()), T0 + timedelta(seconds=40), json.dumps(changed)),
        )
    seed(db, 3, 50)
    worker.run_once(T0 + timedelta(seconds=55))
    assert rows(db, "SELECT next_check_at FROM rule_group_states") == [(T0 + timedelta(seconds=80),)]
    worker.run_once(T0 + timedelta(seconds=85))
    assert rows(db, "SELECT rule_version,signal_status FROM alerts") == [("1", "active")]


def test_snapshot_preserves_session_deadline_effective_and_recorded_time(db):
    from datetime import datetime

    seed(db, 1, 0, fields_override={"down_reason": "user_reset", "reason_raw": "Operator reset source text"})
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    worker.run_once(T0 + timedelta(seconds=35))
    evidence = rows(db, "SELECT evidence FROM alerts")[0][0]
    assert evidence["start_reason"] == {"down_reason": "user_reset", "reason_raw": "Operator reset source text"}
    assert evidence["session"]["peer_ip"] == "192.0.2.10"
    assert evidence["rule_version"] == "1" and evidence["severity"] == 3
    assert datetime.fromisoformat(evidence["started_at"]) == T0
    assert datetime.fromisoformat(evidence["deadline"]) == T0 + timedelta(seconds=30)
    assert datetime.fromisoformat(evidence["activation_effective_at"]) == T0 + timedelta(seconds=30)
    assert datetime.fromisoformat(evidence["recorded_at"]).tzinfo is not None
    seed(db, 2, 40, "ESTABLISHED")
    worker.run_once(T0 + timedelta(seconds=45))
    evidence = rows(db, "SELECT evidence FROM alerts")[0][0]
    assert datetime.fromisoformat(evidence["recovery_effective_at"]) == T0 + timedelta(seconds=40)


def test_late_established_can_resolve_review_of_already_recovered_alert(db):
    seed(db, 1, 0)
    seed(db, 2, 40, "ESTABLISHED")
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=45))
    seed(db, 3, 20, "ESTABLISHED", received=50)
    worker.run_once(T0 + timedelta(seconds=55))
    assert rows(db, "SELECT signal_status,evidence_review_required FROM alerts") == [("recovered", False)]


def test_cold_bgp_reload_preserves_ack_and_repeated_timer_is_idempotent(db):
    seed(db, 1, 0)
    seed(db, 2, 40, "ESTABLISHED")
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=45))
    alert_id = rows(db, "SELECT id FROM alerts")[0][0]
    worker.store.lifecycle.acknowledge(alert_id, actor="lab", authorize=lambda *args: True)
    worker.worker.cache.clear()
    seed(db, 3, 50)
    worker.run_once(T0 + timedelta(seconds=55))
    worker.run_once(T0 + timedelta(seconds=85))
    before = rows(db, "SELECT id,signal_status,workflow_status,event_count,state_version FROM alerts")
    history_count = rows(db, "SELECT count(*) FROM alert_state_history")
    assert before[0][:3] == (alert_id, "active", "acknowledged")
    for _ in range(10):
        worker.run_once(T0 + timedelta(seconds=90))
    assert rows(db, "SELECT id,signal_status,workflow_status,event_count,state_version FROM alerts") == before
    assert rows(db, "SELECT count(*) FROM alert_state_history") == history_count


def test_late_recovery_with_fresh_waiting_candidate_recovers_old_signal(db):
    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    worker.run_once(T0 + timedelta(seconds=35))
    seed(db, 2, 100)
    worker.run_once(T0 + timedelta(seconds=105))
    seed(db, 3, 50, "ESTABLISHED", received=110)
    worker.run_once(T0 + timedelta(seconds=115))
    assert rows(db, "SELECT signal_status,evidence_review_required FROM alerts") == [("recovered", False)]
    assert rows(db, "SELECT next_check_at FROM rule_group_states") == [(T0 + timedelta(seconds=130),)]
    worker.run_once(T0 + timedelta(seconds=135))
    assert rows(db, "SELECT signal_status FROM alerts") == [("active",)]
    assert rows(db, "SELECT event_count FROM alerts") == [(3,)]
    assert rows(db, "SELECT count(*) FROM alert_events WHERE evidence_active") == [(3,)]


def test_cold_bgp_group_can_evict_and_reload_without_losing_owner(db):
    seed(db, 1, 0)
    seed(db, 2, 40, "ESTABLISHED")
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=45))
    group, state = next(iter(worker.worker.cache.items()))
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rule_group_states SET updated_at=now()-interval '61 seconds'")
    assert worker.store.can_evict_group(group, state.version, source_cutoff=T0 + timedelta(seconds=200))
    worker.worker.cache.clear()
    seed(db, 3, 210)
    worker.run_once(T0 + timedelta(seconds=215))
    worker.run_once(T0 + timedelta(seconds=245))
    assert rows(db, "SELECT count(*),min(rule_version) FROM alerts") == [(1, "1")]
    assert worker.metrics.counts["handler_calls"] == 3


def test_bgp_cache_capacity_admits_next_session_after_safe_eviction(db):
    seed(db, 1, 0)
    seed(db, 2, 20, "ESTABLISHED")
    worker = engine(db)
    worker.worker.max_cache_groups = 1
    worker.run_once(T0 + timedelta(seconds=25))
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rule_group_states SET updated_at=now()-interval '61 seconds'")
    seed(db, 3, 100, fields_override={"peer_ip": "192.0.2.11"})
    assert worker.run_once(T0 + timedelta(seconds=105)) == 1
    assert len(worker.worker.cache) == 1
    group = next(iter(worker.worker.cache))
    assert dict(group.values)["peer_ip"] == "192.0.2.11"
    assert rows(db, "SELECT count(*) FROM rule_group_states") == [(2,)]


@pytest.mark.parametrize(
    "blocker",
    [
        None,
        "active",
        "review",
        "waiting",
        "generation",
        "idle",
        "inflight",
        "pending",
        "pending_future",
        "pending_missing",
        "pending_blank",
        "failed",
        "guard_array",
        "other_guard",
        "other_session",
    ],
)
def test_bgp_eviction_checks_durable_guards(db, blocker):
    import json

    seed(db, 1, 0)
    seed(db, 2, 40, "ESTABLISHED")
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=45))
    group, state = next(iter(worker.worker.cache.items()))
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rule_group_states SET updated_at=now()-interval '61 seconds'")
        if blocker == "generation":
            cursor.execute("UPDATE rule_group_states SET checkpoint_version=checkpoint_version+1")
        elif blocker == "idle":
            cursor.execute("UPDATE rule_group_states SET updated_at=now()")
        elif blocker == "active":
            cursor.execute("UPDATE alerts SET signal_status='active'")
        elif blocker == "review":
            cursor.execute("UPDATE alerts SET evidence_review_required=true")
        elif blocker == "waiting":
            waiting = state.model_copy(update={"phase": "WAITING", "deadline": T0 + timedelta(seconds=30)})
            cursor.execute("UPDATE rule_group_states SET state_payload=%s::jsonb", (waiting.model_dump_json(),))
        elif blocker == "inflight":
            cursor.execute("UPDATE pipeline_runtime_status SET details=jsonb_set(details,'{inflight}','{}'::jsonb)")
        elif blocker in ("guard_array", "other_guard"):
            guard = {
                "kind": "BLOCKED_FOR_QUIET",
                "scope_kind": "group",
                "device_id": dict(group.values)["device_id"],
                "routing_instance": "VRF-A",
                "peer_ip": "192.0.2.10" if blocker == "guard_array" else "192.0.2.11",
            }
            cursor.execute(
                "UPDATE events SET correlation_details=correlation_details || %s::jsonb",
                (json.dumps({"guards": [guard]}),),
            )
    if blocker in ("pending", "pending_future", "pending_missing", "pending_blank", "failed", "other_session"):
        fields = {}
        if blocker == "pending_missing":
            fields = {"routing_instance": None}
        elif blocker == "pending_blank":
            fields = {"routing_instance": ""}
        elif blocker == "other_session":
            fields = {"peer_ip": "192.0.2.11"}
        seed(db, 3, 500 if blocker == "pending_future" else 100, fields_override=fields)
        if blocker == "failed":
            with db, db.cursor() as cursor:
                cursor.execute("UPDATE events SET correlation_status='failed' WHERE correlation_status='pending'")
    allowed = worker.store.can_evict_group(group, state.version, source_cutoff=T0 + timedelta(seconds=200))
    assert allowed is (blocker in (None, "other_guard", "other_session"))


def test_bgp_blocked_rebuild_prevents_fresh_recovery_but_not_other_session(db, monkeypatch):
    import app.store.bgp_batch as adapter
    from app.services.handler_contract import HistoryContext

    seed(db, 1, 0)
    worker = engine(db)
    worker.run_once(T0 + timedelta(seconds=5))
    worker.run_once(T0 + timedelta(seconds=35))
    before = rows(db, "SELECT state_version,signal_status FROM alerts")
    checkpoint = rows(db, "SELECT checkpoint_version FROM rule_group_states")
    original_loader = adapter.load_bgp_history
    monkeypatch.setattr(
        adapter,
        "load_bgp_history",
        lambda cursor, rule, group, request, *args: HistoryContext(request, reason_code="HISTORY_QUERY_TIMEOUT"),
    )
    seed(db, 2, 20, "ESTABLISHED", received=40)
    assert worker.run_once(T0 + timedelta(seconds=45)) == 0
    seed(db, 3, 50, "ESTABLISHED")
    seed(db, 4, 51, fields_override={"peer_ip": "192.0.2.11"})
    assert worker.run_once(T0 + timedelta(seconds=60)) == 1
    assert rows(db, "SELECT state_version,signal_status FROM alerts") == before
    assert (
        rows(db, "SELECT checkpoint_version FROM rule_group_states WHERE group_values->>'peer_ip'='192.0.2.10'")
        == checkpoint
    )
    assert rows(
        db,
        "SELECT correlation_status,correlation_details->'rebuild'->>'reason_code' FROM events "
        "WHERE attributes->>'session_state'='ESTABLISHED' ORDER BY event_time",
    ) == [("pending", "HISTORY_QUERY_TIMEOUT"), ("pending", "GROUP_REBUILD_BARRIER")]
    assert rows(
        db,
        "SELECT correlation_details->'guards'->0->>'released_at' FROM events "
        "WHERE id='00000000-0000-0000-0000-000000000002'",
    ) == [(None,)]
    # Simulate the trusted recovery boundary allowing the original input to be
    # retried, retaining its guard until a complete replay commits.
    monkeypatch.setattr(adapter, "load_bgp_history", original_loader)
    with db, db.cursor() as cursor:
        cursor.execute(
            """UPDATE events SET correlation_details=jsonb_set(correlation_details,
            '{rebuild,status}','"RETRY_REQUESTED"'::jsonb) WHERE event_time=%s""",
            (T0 + timedelta(seconds=20),),
        )
    assert worker.run_once(T0 + timedelta(seconds=65)) == 1
    assert rows(db, "SELECT signal_status,evidence_review_required FROM alerts") == [("recovered", False)]
    assert rows(
        db,
        "SELECT correlation_details->'guards'->0->>'released_at' IS NOT NULL FROM events "
        "WHERE id='00000000-0000-0000-0000-000000000002'",
    ) == [(True,)]
    with db, db.cursor() as cursor:
        cursor.execute(
            """UPDATE events SET correlation_details=jsonb_set(correlation_details,
            '{rebuild,status}','"RETRY_REQUESTED"'::jsonb) WHERE event_time=%s""",
            (T0 + timedelta(seconds=50),),
        )
    assert worker.run_once(T0 + timedelta(seconds=70)) == 1
    assert rows(db, "SELECT count(*) FROM events WHERE correlation_status='pending'") == [(0,)]
