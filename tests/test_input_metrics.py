import json
from datetime import timedelta

import pytest

from app.services.input_metrics import read_input_metrics
from app.services.correlation_metrics import CorrelationMetrics
from tests.test_postgres_correlation_integration import (
    isolated_db as _isolated_db,
    seed_rule_and_event,
    add_registry_rule,
    T0,
)
from tests.test_worker_retry import poller, seed_stream


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def snapshot(db, scope="live"):
    with db, db.cursor() as cursor:
        return read_input_metrics(cursor, scope)


def test_hundred_events_five_rules_counts_committed_results_not_attempts(isolated_db):
    seed_stream(isolated_db, 100)
    for i in range(4):
        add_registry_rule(isolated_db, number=1000 + i, rule_key=f"synthetic_{i}")
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=130)) == 100
    result = snapshot(isolated_db)
    assert result["unique_event_ids"] == 100
    assert result["locators"]["processed"] == 100
    assert result["dispositions"]["total"] == 500
    assert sum(row["locators"] for row in result["dispositions"]["buckets"]) == 500
    engine.metrics.counts["events_evaluated_attempts"] += 1000
    assert engine.run_once(T0 + timedelta(seconds=130)) == 0
    assert snapshot(isolated_db)["dispositions"] == result["dispositions"]
    import os
    import psycopg2
    from app.store.postgres_correlation import PostgresCorrelationStore
    from app.workers.correlation import CorrelationWorker

    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(42,37)")
    params = psycopg2.extensions.parse_dsn(os.environ["N42_TEST_DB_DSN"])
    params["dbname"] = isolated_db.get_dsn_parameters()["dbname"]
    connection = psycopg2.connect(**params)
    try:
        store = PostgresCorrelationStore(connection, scope="live", owner_instance_id="metrics-restarted")
        store.acquire_owner()
        restarted = CorrelationMetrics().snapshot(store, CorrelationWorker(store))
        assert restarted["input_contract"]["unique_event_ids"] == 100
        assert restarted["input_contract"]["dispositions"] == result["dispositions"]
        assert restarted["worker"] == {}
    finally:
        connection.close()


@pytest.mark.parametrize("scope_kind", ["group", "device", "source", "scope"])
@pytest.mark.parametrize("use_array", [True, False], ids=["array-and-alias", "legacy-alias"])
def test_open_guards_deduplicate_alias_and_array_and_release(isolated_db, scope_kind, use_array):
    locator = seed_rule_and_event(isolated_db)
    guard = {
        "kind": "BLOCKED_FOR_QUIET",
        "rule_id": "lab",
        "reason_code": "MISSING_DEVICE",
        "scope_kind": scope_kind,
        "released_at": None,
        "device_id": "00000000-0000-4000-8000-000000000001",
        "interface_name": "Gi0/0",
    }
    details = {
        "guard": guard,
        "guards": [guard, guard],
        "rule_dispositions": [{"rule_id": "lab", "kind": "DEFER", "reason_code": "MISSING_DEVICE"}],
    }
    if not use_array:
        del details["guards"]
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute(
            "UPDATE events SET correlation_details=%s::jsonb WHERE id=%s", (json.dumps(details), str(locator[0]))
        )
    result = snapshot(isolated_db)
    assert result["guards"]["open"] == 1
    assert result["guards"]["buckets"][0]["scope_kind"] == scope_kind
    assert result["guards"]["group_guard_targets"] == (1 if scope_kind == "group" else 0)
    assert result["guards"]["samples"][0]["event_id"] == str(locator[0])
    assert result["locators"]["pending"] == 1
    assert result["locators"]["oldest_pending_seconds"] > 0
    guard["released_at"] = T0.isoformat()
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("UPDATE events SET correlation_details=%s::jsonb", (json.dumps(details),))
    assert snapshot(isolated_db)["guards"]["open"] == 0


def test_missing_disposition_is_not_not_applicable_and_scopes_are_isolated(isolated_db):
    seed_stream(isolated_db, 3)
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("""UPDATE events SET attributes=jsonb_set(attributes,'{interface_layer}','"protocol"')
           WHERE id='00000000-0000-0000-0000-000000000002'""")
        cursor.execute("UPDATE events SET event_type='unrelated' WHERE id='00000000-0000-0000-0000-000000000003'")
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=30)) == 3
    seed_rule_and_event(isolated_db, number=4, seconds=31)
    result = snapshot(isolated_db)
    assert result["awaiting_evaluation_locators"] == 1
    assert result["no_candidate_locators"] == 1
    assert result["dispositions"]["total"] == 2
    assert {r["kind"]: r["locators"] for r in result["dispositions"]["buckets"]} == {"APPLY": 1, "NOT_APPLICABLE": 1}
    assert snapshot(isolated_db, "replay:00000000-0000-4000-8000-000000000099")["unique_event_ids"] == 0


def test_retry_and_rollback_do_not_inflate_durable_dispositions(isolated_db, monkeypatch):
    import psycopg2

    seed_stream(isolated_db)
    engine = poller(isolated_db)
    original = engine.store._write_checkpoint
    failures = [True]

    def fail_once(*args, **kwargs):
        original(*args, **kwargs)
        if failures:
            failures.pop()
            raise psycopg2.errors.SerializationFailure("synthetic rollback")

    monkeypatch.setattr(engine.store, "_write_checkpoint", fail_once)
    engine.batch.retry_wait = lambda seconds: None
    assert engine.run_once(T0 + timedelta(seconds=30)) == 6
    result = snapshot(isolated_db)
    assert result["unique_event_ids"] == 6 and result["locators"]["processed"] == 6
    assert result["dispositions"]["total"] == 6
    assert engine.metrics.counts["events_evaluated_attempts"] > 6


def test_failed_batch_exposes_failed_and_pending_without_committed_results(isolated_db, monkeypatch):
    from app.handlers.link_flap import LinkFlapHandler
    from app.models.correlation_batch import BatchFailed

    seed_stream(isolated_db)
    engine = poller(isolated_db)

    def fail(*args):
        raise ValueError("synthetic handler error")

    monkeypatch.setattr(LinkFlapHandler, "on_event", fail)
    with pytest.raises(BatchFailed):
        engine.run_once(T0 + timedelta(seconds=30))
    result = snapshot(isolated_db)
    assert result["locators"]["failed"] == 1
    assert result["locators"]["pending"] == 5
    assert result["dispositions"]["total"] == 0


def test_event_ids_are_distinct_from_physical_locators(isolated_db):
    seed_rule_and_event(isolated_db, number=1, seconds=0)
    seed_rule_and_event(isolated_db, number=1, seconds=10)
    result = snapshot(isolated_db)
    assert result["unique_event_ids"] == 1
    assert result["locators"]["input"] == result["locators"]["pending"] == 2


def test_bucket_limit_preserves_totals_and_empty_snapshots(isolated_db):
    empty = snapshot(isolated_db)
    assert empty["unique_event_ids"] == empty["guards"]["open"] == empty["dispositions"]["total"] == 0
    assert empty["guards"]["buckets"] == empty["dispositions"]["buckets"] == []
    seed_rule_and_event(isolated_db)
    entries = [{"rule_id": str(i), "kind": "DEFER", "reason_code": "HISTORY_REQUIRED"} for i in range(129)]
    guards = [
        {"rule_id": str(i), "kind": "BLOCKED_FOR_QUIET", "scope_kind": "group", "reason_code": "HISTORY_REQUIRED"}
        for i in range(129)
    ]
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute(
            "UPDATE events SET correlation_details=%s::jsonb",
            (json.dumps({"rule_dispositions": entries + [entries[0]], "guards": guards + [guards[0]]}),),
        )
    result = snapshot(isolated_db)
    for name in ("dispositions", "guards"):
        assert result[name]["total_buckets"] == 129
        assert result[name]["truncated"] is True
        assert len(result[name]["buckets"]) == 128
    assert result["dispositions"]["total"] == result["guards"]["open"] == 129
    assert len(result["guards"]["samples"]) == 20


def test_invalid_for_rule_can_be_processed_while_guard_remains_open(isolated_db):
    seed_rule_and_event(isolated_db)
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("UPDATE events SET attributes=attributes-'interface_layer'")
    engine = poller(isolated_db)
    assert engine.run_once(T0 + timedelta(seconds=30)) == 1
    result = snapshot(isolated_db)
    assert result["locators"]["processed"] == 1
    assert result["guards"]["open"] == 1
    assert result["dispositions"]["buckets"][0]["kind"] == "INVALID_FOR_RULE"
    assert result["dispositions"]["buckets"][0]["reason_code"] == "AMBIGUOUS_INTERFACE_LAYER"
