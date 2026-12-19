"""Isolated Storage v2 transaction tests; set N42_TEST_DB_DSN to run."""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from app.store.postgres_correlation import PostgresCorrelationStore
from app.services.sliding_window import GroupKey
from app.services.source_coverage import CutoffDecision
from app.workers.correlation import CorrelationWorker, LateRebuildRequired
from app.workers.correlation_poller import CorrelationPoller
from app.workers.coverage_publisher import CoverageProof, PostgresCoveragePublisher
from app.workers.recovery_timer import PostgresCoverageReader, RecoveryTimer
from app.services.rule_registry import RegistryError
from app.services.rule_dispatcher import RuleDispatcher

psycopg2 = pytest.importorskip("psycopg2")
sql = pytest.importorskip("psycopg2.sql")

DDL = Path(__file__).resolve().parents[1] / "docker" / "migrations" / "20261201_n42_storage_v2_fresh.sql"
T0 = datetime(2026, 12, 7, tzinfo=timezone.utc)
DEVICE = UUID("00000000-0000-4000-8000-000000000001")
RULE = UUID("00000000-0000-4000-8000-000000000037")
LINK_RULE_DEFINITION = (
    '{"subscribed_event_types":["interface_state_change"],'
    '"group_by":["device_id","interface_name"],'
    '"parameters":{"window_seconds":60,"min_transitions":5,"interface_layer":"physical"},'
    '"recovery":{"mode":"quiet_period","quiet_seconds":60}}'
)


@pytest.fixture
def isolated_db():
    dsn = os.environ.get("N42_TEST_DB_DSN")
    if not dsn:
        pytest.skip("N42_TEST_DB_DSN is required for isolated PostgreSQL tests")
    database_name = f"n42_n37_test_{uuid4().hex[:12]}"
    admin = psycopg2.connect(dsn)
    admin.autocommit = True
    created = False
    db = None
    try:
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
        created = True
        params = psycopg2.extensions.parse_dsn(dsn)
        params["dbname"] = database_name
        db = psycopg2.connect(**params)
        with db.cursor() as cursor:
            cursor.execute(DDL.read_text(encoding="utf-8"))
        db.commit()
        yield db
    finally:
        if db is not None:
            db.close()
        if created:
            with admin.cursor() as cursor:
                cursor.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(database_name)))
        admin.close()


def seed_rule_and_event(
    db,
    *,
    number: int = 1,
    seconds: int = 0,
    state: str = "UP",
    received_seconds: int | None = None,
    interface_name: str = "Gi0/0",
    device_id: UUID = DEVICE,
    time_status: str = "parsed",
    source_metadata: dict | None = None,
    rule_definition: str = LINK_RULE_DEFINITION,
):
    event_id, raw_id = UUID(int=number), uuid4()
    received_at = T0 + timedelta(seconds=(seconds + 1 if received_seconds is None else received_seconds))
    event_time = T0 + timedelta(seconds=seconds)
    with db.cursor() as cursor:
        cursor.execute(
            "INSERT INTO devices(id,hostname) VALUES (%s,%s) ON CONFLICT DO NOTHING",
            (str(device_id), "lab-device" if device_id == DEVICE else f"lab-device-{device_id.int}"),
        )
        cursor.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,
               enabled,activated_at,alert_severity,definition)
               VALUES (%s,'interface_link_flap','1','lab rule','link_flap','1',true,%s,4,%s::jsonb)
               ON CONFLICT DO NOTHING""",
            (str(RULE), T0 - timedelta(seconds=1), rule_definition),
        )
        cursor.execute(
            """INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source,
               correlation_scope,parse_status) VALUES (%s,'synthetic',%s,'api','live','pending')""",
            (str(raw_id), received_at),
        )
        cursor.execute(
            """INSERT INTO events(id,received_at,creator_raw_id,event_time,time_status,
               device_id,event_type,correlation_scope,normalization_status,attributes,source_metadata)
               VALUES (%s,%s,%s,%s,%s,%s,'interface_state_change','live','success',
                       %s::jsonb,%s::jsonb)""",
            (
                str(event_id),
                received_at,
                str(raw_id),
                event_time,
                time_status,
                str(device_id),
                json.dumps({"interface_name": interface_name, "interface_state": state, "interface_layer": "physical"}),
                json.dumps(
                    {"normalization_schema_version": 1, "parser_revision": "synthetic-v1", **(source_metadata or {})}
                ),
            ),
        )
        cursor.execute(
            """UPDATE raw_syslogs SET parse_status='success',event_id=%s,event_received_at=%s
               WHERE raw_id=%s""",
            (str(event_id), received_at, str(raw_id)),
        )
    db.commit()
    return event_id, received_at


def process(worker, locator):
    return worker.process_link_flap(
        *locator,
        rule_key="interface_link_flap",
        config_version=1,
        handler_revision="1",
        scope="live",
        source_cutoff=T0 + timedelta(seconds=30),
        time_verified=True,
        window_seconds=60,
        min_transitions=5,
    )


def test_legacy_ambiguity_guard_survives_restart_and_blocks_recovery(isolated_db):
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=i * 5, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="ambiguity-regression")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    for locator in locators:
        process(worker, locator)
    group = GroupKey("interface_link_flap", 1, "1", "live", DEVICE, "Gi0/0")
    committed = store.load_checkpoint(group)
    conflict = seed_rule_and_event(isolated_db, number=7, seconds=25, state="UP", received_seconds=29)
    for current in (worker, CorrelationWorker(store)):
        with pytest.raises(LateRebuildRequired, match="ambiguous"):
            process(current, conflict)
        assert store.load_checkpoint(group) == committed
    assert worker.cache[group] == committed
    other = seed_rule_and_event(isolated_db, number=8, seconds=26, interface_name="Gi0/1")
    assert process(worker, other) is not None
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=100), True, safe_since=T0)) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT correlation_status,correlation_details FROM events WHERE id=%s", (str(conflict[0]),))
        status, details = cursor.fetchone()
        assert status == "pending"
        assert details["guard"]["kind"] == "BLOCKED_FOR_QUIET"
        assert details["rebuild"]["reason_code"] == "HISTORY_ORDERING_AMBIGUOUS"
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchall() == [("active",)]
        cursor.execute("SELECT count(*) FROM alert_state_history")
        assert cursor.fetchone()[0] == 1
        cursor.execute("SELECT details ? 'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone()[0] is False
    isolated_db.commit()


def add_registry_rule(db, *, number=38, rule_key="second_link_flap", version="1", threshold=5, activated_at=T0):
    definition = json.loads(LINK_RULE_DEFINITION)
    definition["parameters"]["min_transitions"] = threshold
    with db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,
            enabled,activated_at,alert_severity,definition)
            VALUES (%s,%s,%s,'synthetic registry rule','link_flap','1',true,%s,4,%s::jsonb)""",
            (str(UUID(int=number)), rule_key, version, activated_at, json.dumps(definition)),
        )
    db.commit()


def test_registry_snapshot_is_db_sourced_pinned_and_preserves_immutable_revisions(isolated_db):
    seed_rule_and_event(isolated_db)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="registry-test")
    store.acquire_owner()
    snapshot = store.load_rule_registry()
    assert snapshot.by_id(RULE).handler.min_transitions == 5
    with pytest.raises(psycopg2.IntegrityError):
        with isolated_db:
            with isolated_db.cursor() as cursor:
                cursor.execute("UPDATE rules SET definition=jsonb_set(definition,'{parameters,min_transitions}','2')")
    add_registry_rule(isolated_db)
    # Compatibility reads remain pinned; batch boundaries explicitly refresh.
    assert store.load_rule_registry() is snapshot
    assert len(snapshot.rules) == 1


def test_registry_missing_receipt_revision_fails_without_completing_input(isolated_db):
    seed_rule_and_event(isolated_db)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO pipeline_runtime_status(component,correlation_scope,status,details)
            VALUES ('correlation','live','running',%s::jsonb)""",
            (json.dumps({"inflight": {"registry_rule_ids": [str(UUID(int=999))]}}),),
        )
    isolated_db.commit()
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="registry-missing")
    store.acquire_owner()
    with pytest.raises(RegistryError, match="required"):
        store.load_rule_registry()
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT correlation_status FROM events")
        assert cursor.fetchone()[0] == "pending"


def test_multi_rule_catalog_uses_atomic_executor_for_every_candidate(isolated_db):
    from app.services.source_coverage import CoverageSnapshot

    locator = seed_rule_and_event(isolated_db)
    add_registry_rule(isolated_db)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="registry-fanout")
    store.acquire_owner()
    snapshot = store.load_rule_registry()
    event = store.load_pending_event(*locator)
    assert len(RuleDispatcher(snapshot).candidates(event)) == 2

    class Coverage:
        def read(self, now):
            return CoverageSnapshot(now, now, True, False, False, True, 0, T0)

    assert CorrelationPoller(store, Coverage()).run_once(T0 + timedelta(seconds=30)) == 1
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT correlation_status FROM events")
        assert cursor.fetchone()[0] == "processed"
        cursor.execute("SELECT count(*) FROM rule_group_states")
        assert cursor.fetchone()[0] == 2
        cursor.execute("SELECT count(*) FROM alerts")
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT count(*) FROM pipeline_runtime_status WHERE details ? 'inflight'")
        assert cursor.fetchone()[0] == 0


def test_dispatcher_keeps_retired_open_alert_owner_and_uses_new_revision_for_fresh_group(isolated_db):
    from app.services.source_coverage import CoverageSnapshot

    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="registry-owner")
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=i * 5, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store.acquire_owner()
    worker = CorrelationWorker(store)
    for locator in locators:
        process(worker, locator)
    with isolated_db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false WHERE id=%s", (str(RULE),))
    isolated_db.commit()
    add_registry_rule(isolated_db, rule_key="interface_link_flap", version="2", threshold=2)
    owned = seed_rule_and_event(isolated_db, number=7, seconds=100, state="UP")
    fresh = seed_rule_and_event(isolated_db, number=8, seconds=101, interface_name="Gi0/1")
    snapshot = store.load_rule_registry()
    item = store.load_pending_event(*owned)
    owners = store.lookup_rule_owners(item, snapshot)
    candidate = RuleDispatcher(snapshot).candidates(item, owner_rule_ids=owners)[0]
    assert candidate.rule_id == RULE and not candidate.allow_new_group

    class Coverage:
        def read(self, now):
            return CoverageSnapshot(now, now, True, False, False, True, 0, T0)

    assert CorrelationPoller(store, Coverage()).run_once(T0 + timedelta(seconds=130)) == 2
    with isolated_db.cursor() as cursor:
        cursor.execute("""SELECT s.group_values->>'interface_name',r.version FROM rule_group_states s
            JOIN rules r ON r.id=s.rule_id ORDER BY r.version""")
        assert cursor.fetchall() == [("Gi0/0", "1"), ("Gi0/1", "2")]
        cursor.execute("SELECT rule_version FROM alerts")
        assert cursor.fetchall() == [("1",)]
    assert store.load_pending_event(*fresh) is None


@pytest.mark.parametrize(
    "blocker",
    [
        None,
        "active",
        "pending",
        "failed",
        "inflight",
        "generation",
        "idle",
        "deadline",
        "guard",
        "guard_array",
        "algorithm_history",
    ],
)
def test_eviction_uses_durable_lifecycle_work_idle_and_generation_guards(isolated_db, blocker) -> None:
    db = isolated_db
    definition = LINK_RULE_DEFINITION.replace('"window_seconds":60', '"window_seconds":300')
    locator = seed_rule_and_event(
        db, rule_definition=definition if blocker == "algorithm_history" else LINK_RULE_DEFINITION
    )
    store = PostgresCorrelationStore(db, scope="live", owner_instance_id="eviction-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    process(worker, locator)
    group = next(iter(worker.cache))
    if blocker == "active":
        for number, seconds in enumerate([5, 10, 15, 20, 25], start=2):
            process(
                worker,
                seed_rule_and_event(db, number=number, seconds=seconds, state="DOWN" if number % 2 == 0 else "UP"),
            )
    with db.cursor() as cursor:
        cursor.execute("UPDATE rule_group_states SET updated_at=now()-interval '120 seconds'")
        if blocker == "generation":
            cursor.execute("UPDATE rule_group_states SET checkpoint_version=checkpoint_version+1")
        if blocker == "idle":
            cursor.execute("UPDATE rule_group_states SET updated_at=now()")
        if blocker == "deadline":
            cursor.execute("UPDATE rule_group_states SET next_check_at=%s", (T0 + timedelta(seconds=400),))
        if blocker == "inflight":
            cursor.execute("UPDATE pipeline_runtime_status SET details=jsonb_set(details,'{inflight}','{}'::jsonb)")
        if blocker == "guard":
            cursor.execute("""UPDATE events SET correlation_details=correlation_details ||
                '{"guard":{"kind":"BLOCKED_FOR_QUIET","scope_kind":"scope"}}'::jsonb""")
        if blocker == "guard_array":
            cursor.execute("""UPDATE events SET correlation_details=correlation_details ||
                '{"guards":[{"kind":"BLOCKED_FOR_QUIET","scope_kind":"scope"}]}'::jsonb""")
    db.commit()
    if blocker in ("pending", "failed"):
        seed_rule_and_event(db, number=100, seconds=200)
        if blocker == "failed":
            with db.cursor() as cursor:
                cursor.execute("UPDATE events SET correlation_status='failed' WHERE id=%s", (str(UUID(int=100)),))
            db.commit()
    assert store.can_evict_group(group, worker.cache[group].version, source_cutoff=T0 + timedelta(seconds=300)) is (
        blocker is None
    )


@pytest.mark.parametrize("with_evidence", [False, True])
def test_poller_requires_inferred_source_time_evidence(isolated_db, with_evidence) -> None:
    from app.services.source_coverage import CoverageSnapshot

    metadata = (
        {
            "time_inference": {
                "source_timestamp": "Dec 7 00:00:00",
                "added_components": ["year", "timezone"],
                "context_reference": "lab/device-clock-v1",
                "context_verified": True,
                "unique_utc": True,
                "clock_check_passed": True,
                "resolved_event_time": T0.isoformat(),
            }
        }
        if with_evidence
        else {}
    )
    locator = seed_rule_and_event(isolated_db, time_status="inferred", source_metadata=metadata)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="inference-test")
    store.acquire_owner()

    class Coverage:
        def read(self, now):
            return CoverageSnapshot(now, now, True, False, False, True, 0, T0)

    assert CorrelationPoller(store, Coverage()).run_once(T0 + timedelta(seconds=10)) == 1
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT correlation_status,correlation_details FROM events WHERE id=%s AND received_at=%s",
            (str(locator[0]), locator[1]),
        )
        status, details = cursor.fetchone()
        assert status == "processed"
        assert details["rule_dispositions"][0]["kind"] == ("APPLY" if with_evidence else "INVALID_FOR_RULE")
        if not with_evidence:
            assert details["guard"]["reason_code"] == "UNKNOWN_EVENT_TIME"
        cursor.execute("SELECT count(*) FROM rule_group_states")
        assert cursor.fetchone()[0] == int(with_evidence)


def test_poller_cache_pressure_keeps_new_group_pending_without_receipt(isolated_db) -> None:
    from app.services.source_coverage import CoverageSnapshot

    first = seed_rule_and_event(isolated_db)
    second = seed_rule_and_event(isolated_db, number=2, seconds=1, interface_name="Gi0/1")
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="capacity-test")
    store.acquire_owner()

    class Coverage:
        def read(self, now):
            return CoverageSnapshot(now, now, True, False, False, True, 0, T0)

    poller = CorrelationPoller(store, Coverage())
    poller.worker.max_cache_groups = 1
    assert poller.run_once(T0 + timedelta(seconds=10)) == 1
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT id,correlation_status FROM events ORDER BY event_time")
        assert cursor.fetchall() == [(str(first[0]), "processed"), (str(second[0]), "pending")]
        cursor.execute("SELECT details->'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone()[0] is None
    assert len(poller.worker.cache) == 1


def test_db_commit_and_restart_after_cache_swap_failure(isolated_db) -> None:
    first = seed_rule_and_event(isolated_db)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)

    class CrashingCache(dict):
        def __setitem__(self, key, value):
            raise RuntimeError("post-commit crash")

    worker.cache = CrashingCache()
    with pytest.raises(RuntimeError, match="post-commit crash"):
        process(worker, first)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT correlation_status,correlation_details FROM events WHERE id=%s AND received_at=%s",
            (str(first[0]), first[1]),
        )
        status, details = cursor.fetchone()
        cursor.execute("SELECT checkpoint_version FROM rule_group_states WHERE rule_id=%s", (str(RULE),))
        version = cursor.fetchone()[0]
        cursor.execute(
            "SELECT details ? 'inflight' FROM pipeline_runtime_status "
            "WHERE component='correlation' AND correlation_scope='live'"
        )
        inflight = cursor.fetchone()[0]
    isolated_db.commit()
    assert (status, version, inflight) == ("processed", 1, False)
    assert details["rule_dispositions"] == [{"rule_id": str(RULE), "kind": "APPLY"}]
    assert process(CorrelationWorker(store), first) is None


def test_late_event_without_alert_rebuilds_and_commits(isolated_db) -> None:
    baseline = seed_rule_and_event(isolated_db)
    later = seed_rule_and_event(isolated_db, number=2, seconds=10, state="DOWN")
    late = seed_rule_and_event(isolated_db, number=3, seconds=5, state="UP", received_seconds=21)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    process(worker, baseline)
    process(worker, later)
    assert process(worker, late).count == 1
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT correlation_status FROM events WHERE id=%s AND received_at=%s", (str(late[0]), late[1]))
        assert cursor.fetchone()[0] == "processed"
        cursor.execute("SELECT checkpoint_version,state_payload FROM rule_group_states")
        version, payload = cursor.fetchone()
        assert version == 3
        assert [item["event_id"] for item in payload["observations"]] == [str(x[0]) for x in (baseline, late, later)]
    isolated_db.commit()


def test_db_error_rolls_back_checkpoint_progress_and_keeps_receipt(isolated_db) -> None:
    first = seed_rule_and_event(isolated_db)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    with isolated_db.cursor() as cursor:
        cursor.execute("""CREATE FUNCTION fail_process() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN IF NEW.correlation_status='processed' THEN
                 RAISE EXCEPTION 'injected result failure'; END IF; RETURN NEW; END $$""")
        cursor.execute(
            "CREATE TRIGGER fail_process BEFORE UPDATE ON events FOR EACH ROW EXECUTE FUNCTION fail_process()"
        )
    isolated_db.commit()
    with pytest.raises(psycopg2.Error, match="injected result failure"):
        process(CorrelationWorker(store), first)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT correlation_status FROM events WHERE id=%s AND received_at=%s",
            (str(first[0]), first[1]),
        )
        assert cursor.fetchone()[0] == "pending"
        cursor.execute("SELECT count(*) FROM rule_group_states")
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT details ? 'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone()[0] is True
        cursor.execute("DROP TRIGGER fail_process ON events")
        cursor.execute("DROP FUNCTION fail_process()")
    isolated_db.commit()
    assert process(CorrelationWorker(store), first).count == 0


def test_threshold_creates_alert_evidence_history_and_restarts_without_duplicate(isolated_db) -> None:
    first = seed_rule_and_event(isolated_db)
    second = seed_rule_and_event(isolated_db, number=2, seconds=5, state="DOWN")
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    worker.process_link_flap(
        *first,
        rule_key="interface_link_flap",
        config_version=1,
        handler_revision="1",
        scope="live",
        source_cutoff=T0 + timedelta(seconds=30),
        time_verified=True,
        window_seconds=60,
        min_transitions=1,
    )
    result = worker.process_link_flap(
        *second,
        rule_key="interface_link_flap",
        config_version=1,
        handler_revision="1",
        scope="live",
        source_cutoff=T0 + timedelta(seconds=30),
        time_verified=True,
        window_seconds=60,
        min_transitions=1,
    )
    assert result.threshold_met
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT correlation_status FROM events WHERE id=%s AND received_at=%s",
            (str(second[0]), second[1]),
        )
        assert cursor.fetchone()[0] == "processed"
        cursor.execute("SELECT checkpoint_version FROM rule_group_states WHERE rule_id=%s", (str(RULE),))
        assert cursor.fetchone()[0] == 2
        cursor.execute("SELECT details ? 'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone()[0] is False
        cursor.execute("SELECT id,status,severity,event_count,state_version FROM alerts")
        alert_id, status, severity, count, version = cursor.fetchone()
        assert (status, severity, count, version) == ("OPEN", 4, 2, 1)
        cursor.execute("SELECT event_id FROM alert_events WHERE alert_id=%s ORDER BY event_id", (str(alert_id),))
        assert [row[0] for row in cursor.fetchall()] == [str(first[0]), str(second[0])]
        cursor.execute(
            "SELECT reason_code,changed_event_locators FROM alert_state_history WHERE alert_id=%s", (str(alert_id),)
        )
        reason, locators = cursor.fetchone()
        assert reason == "LINK_FLAP_ACTIVATED"
        assert len(locators) == 2
    isolated_db.commit()
    assert process(CorrelationWorker(store), second) is None


def test_threshold_extends_one_open_alert(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(3)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    for locator in locators:
        worker.process_link_flap(
            *locator,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=30),
            time_verified=True,
            window_seconds=60,
            min_transitions=1,
        )
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT event_count,state_version FROM alerts")
        assert cursor.fetchall() == [(3, 2)]
        cursor.execute("SELECT count(*) FROM alert_events")
        assert cursor.fetchone()[0] == 3
        cursor.execute("SELECT reason_code FROM alert_state_history ORDER BY state_version")
        assert [row[0] for row in cursor.fetchall()] == ["LINK_FLAP_ACTIVATED", "LINK_FLAP_EXTENDED"]
    isolated_db.commit()


def test_alert_history_failure_rolls_back_all_result_rows(isolated_db) -> None:
    first = seed_rule_and_event(isolated_db)
    second = seed_rule_and_event(isolated_db, number=2, seconds=5, state="DOWN")
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)

    def at_one_transition(locator):
        return worker.process_link_flap(
            *locator,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=30),
            time_verified=True,
            window_seconds=60,
            min_transitions=1,
        )

    at_one_transition(first)
    with isolated_db.cursor() as cursor:
        cursor.execute("""CREATE FUNCTION fail_history() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN RAISE EXCEPTION 'injected history failure'; END $$""")
        cursor.execute("""CREATE TRIGGER fail_history BEFORE INSERT ON alert_state_history
                          FOR EACH ROW EXECUTE FUNCTION fail_history()""")
    isolated_db.commit()
    with pytest.raises(psycopg2.Error, match="injected history failure"):
        at_one_transition(second)
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM alerts")
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT count(*) FROM alert_events")
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT checkpoint_version FROM rule_group_states")
        assert cursor.fetchone()[0] == 1
        cursor.execute(
            "SELECT correlation_status FROM events WHERE id=%s AND received_at=%s", (str(second[0]), second[1])
        )
        assert cursor.fetchone()[0] == "pending"
        cursor.execute("SELECT details ? 'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone()[0] is True
        cursor.execute("DROP TRIGGER fail_history ON alert_state_history")
        cursor.execute("DROP FUNCTION fail_history()")
    isolated_db.commit()
    assert at_one_transition(second).threshold_met


def test_five_transitions_create_one_alert_with_all_six_event_locators(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    results = [process(worker, locator) for locator in locators]
    assert [result.threshold_met for result in results] == [False] * 5 + [True]
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT event_count FROM alerts")
        assert cursor.fetchall() == [(6,)]
        cursor.execute("SELECT count(*) FROM alert_events")
        assert cursor.fetchone()[0] == 6
        cursor.execute("SELECT count(*) FROM alert_state_history")
        assert cursor.fetchone()[0] == 1
    isolated_db.commit()


def test_four_transitions_do_not_create_alert(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=index + 1, seconds=index * 5, state="UP" if index % 2 == 0 else "DOWN")
        for index in range(5)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    assert all(not process(CorrelationWorker(store), locator).threshold_met for locator in locators)
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM alerts")
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT count(*) FROM events WHERE correlation_status='processed'")
        assert cursor.fetchone()[0] == 5
    isolated_db.commit()


def test_device_and_interface_groups_do_not_combine_transitions(isolated_db) -> None:
    groups = [(DEVICE, "Gi0/0"), (DEVICE, "Gi0/1"), (UUID(int=2), "Gi0/0")]
    number = 1
    for device_id, interface_name in groups:
        for index in range(4):
            seed_rule_and_event(
                isolated_db,
                number=number,
                seconds=index * 5,
                state="UP" if index % 2 == 0 else "DOWN",
                interface_name=interface_name,
                device_id=device_id,
            )
            number += 1
    now = T0 + timedelta(seconds=90)
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    assert publisher.publish(CoverageProof(now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=now)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    assert CorrelationPoller(store, reader).run_once(now) == 12
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM alerts")
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT count(*) FROM rule_group_states")
        assert cursor.fetchone()[0] == 3
    isolated_db.commit()


def test_twenty_transitions_keep_one_open_alert_and_all_evidence(isolated_db) -> None:
    for index in range(21):
        seed_rule_and_event(isolated_db, number=index + 1, seconds=index * 2, state="UP" if index % 2 == 0 else "DOWN")
    now = T0 + timedelta(seconds=90)
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    assert publisher.publish(CoverageProof(now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=now)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    assert CorrelationPoller(store, reader).run_once(now) == 21
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status,event_count FROM alerts")
        assert cursor.fetchall() == [("active", 21)]
        cursor.execute("SELECT count(*) FROM alert_events")
        assert cursor.fetchone()[0] == 21
    isolated_db.commit()


def test_quiet_timer_requires_safe_cutoff_and_is_idempotent(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    for locator in locators:
        process(CorrelationWorker(store), locator)
    due = T0 + timedelta(seconds=25 + 60)
    assert store.recover_due_alerts(CutoffDecision(due, False, "COVERAGE_UNSAFE")) == 0
    assert store.recover_due_alerts(CutoffDecision(due - timedelta(microseconds=1), True, safe_since=T0)) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT status,signal_status FROM alerts")
        assert cursor.fetchone() == ("OPEN", "active")
    isolated_db.commit()
    assert store.recover_due_alerts(CutoffDecision(due, True, safe_since=T0)) == 1
    assert store.recover_due_alerts(CutoffDecision(due + timedelta(seconds=1), True, safe_since=T0)) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT status,signal_status,state_version,event_count FROM alerts")
        assert cursor.fetchone() == ("RESOLVED", "recovered", 2, 6)
        cursor.execute("SELECT reason_code,decision_source FROM alert_state_history ORDER BY state_version")
        assert cursor.fetchall() == [("LINK_FLAP_ACTIVATED", "syslog"), ("LINK_FLAP_QUIET_PERIOD", "timer")]
        cursor.execute("SELECT changed_event_locators FROM alert_state_history WHERE decision_source='timer'")
        assert cursor.fetchone()[0] == [{"event_id": str(locators[-1][0]), "received_at": locators[-1][1].isoformat()}]
        cursor.execute("SELECT next_check_at FROM rule_group_states")
        assert cursor.fetchone()[0] is None
    isolated_db.commit()


def test_quiet_timer_defers_when_new_event_is_pending(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    for locator in locators:
        process(CorrelationWorker(store), locator)
    seed_rule_and_event(isolated_db, number=7, seconds=40, state="UP")
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=100), True, safe_since=T0)) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchone()[0] == "active"
    isolated_db.commit()


@pytest.mark.parametrize("missing_field", ["device_id", "interface_name"])
def test_quiet_timer_defers_for_pending_event_with_missing_group_field(isolated_db, missing_field: str) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    for locator in locators:
        process(worker, locator)
    bad = seed_rule_and_event(isolated_db, number=7, seconds=40, state="UP")
    with isolated_db.cursor() as cursor:
        if missing_field == "device_id":
            cursor.execute("UPDATE events SET device_id=NULL WHERE id=%s AND received_at=%s", (str(bad[0]), bad[1]))
        else:
            cursor.execute(
                "UPDATE events SET attributes=attributes-'interface_name' WHERE id=%s AND received_at=%s",
                (str(bad[0]), bad[1]),
            )
        cursor.execute(
            "SELECT correlation_status,correlation_details ? 'guard' FROM events WHERE id=%s AND received_at=%s",
            (str(bad[0]), bad[1]),
        )
        assert cursor.fetchone() == ("pending", False)
    isolated_db.commit()
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=100), True, safe_since=T0)) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchone()[0] == "active"
    isolated_db.commit()


def test_repeated_state_does_not_extend_quiet_deadline(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    for locator in locators:
        process(CorrelationWorker(store), locator)
    later = seed_rule_and_event(isolated_db, number=7, seconds=40, state="DOWN")
    CorrelationWorker(store).process_link_flap(
        *later,
        rule_key="interface_link_flap",
        config_version=1,
        handler_revision="1",
        scope="live",
        source_cutoff=T0 + timedelta(seconds=50),
        time_verified=True,
        window_seconds=60,
        min_transitions=5,
    )
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=85), True, safe_since=T0)) == 1
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=100), True, safe_since=T0)) == 0


def test_gap_requires_full_new_quiet_interval(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    for locator in locators:
        process(CorrelationWorker(store), locator)
    since = T0 + timedelta(seconds=100)
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=159), True, safe_since=since)) == 0
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=160), True, safe_since=since)) == 1
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT after_state,effective_at FROM alert_state_history WHERE decision_source='timer'")
        state, effective_at = cursor.fetchone()
        assert state["outcome"] == "flap_stopped_down"
        assert effective_at == T0 + timedelta(seconds=160)
    isolated_db.commit()


def test_invalid_input_is_processed_but_guard_still_blocks_quiet(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    bad = seed_rule_and_event(isolated_db, number=7, seconds=40)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "UPDATE events SET attributes=attributes-'interface_name' WHERE id=%s AND received_at=%s",
            (str(bad[0]), bad[1]),
        )
    isolated_db.commit()
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    for locator in locators:
        process(worker, locator)
    decision = worker.process_link_flap(
        *bad,
        rule_key="interface_link_flap",
        config_version=1,
        handler_revision="1",
        scope="live",
        source_cutoff=T0 + timedelta(seconds=50),
        time_verified=True,
        window_seconds=60,
        min_transitions=5,
    )
    assert (decision.kind, decision.reason_code) == ("INVALID_FOR_RULE", "MISSING_GROUP_FIELD")
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT correlation_status,correlation_details->'guard' FROM events WHERE id=%s AND received_at=%s",
            (str(bad[0]), bad[1]),
        )
        status, guard = cursor.fetchone()
        assert status == "processed" and guard["scope_kind"] == "device"
    isolated_db.commit()
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=100), True, safe_since=T0)) == 0


@pytest.mark.parametrize("guard_interface,expected_recoveries", [("Gi0/1", 1), ("Gi0/0", 0)])
def test_missing_device_guard_only_blocks_matching_interface(isolated_db, guard_interface, expected_recoveries):
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="scope-guard-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    for locator in locators:
        process(worker, locator)
    bad = seed_rule_and_event(isolated_db, number=7, seconds=40, interface_name=guard_interface)
    with isolated_db.cursor() as cursor:
        cursor.execute("UPDATE events SET device_id=NULL WHERE id=%s AND received_at=%s", (str(bad[0]), bad[1]))
    isolated_db.commit()
    decision = process(worker, bad)
    assert (decision.kind, decision.reason_code) == ("INVALID_FOR_RULE", "MISSING_DEVICE")
    assert (
        store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=100), True, safe_since=T0))
        == expected_recoveries
    )


def test_other_interface_layer_is_finalized_without_quiet_guard(isolated_db) -> None:
    locator = seed_rule_and_event(isolated_db)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "UPDATE events SET attributes=jsonb_set(attributes,'{interface_layer}','\"protocol\"'::jsonb) "
            "WHERE id=%s AND received_at=%s",
            (str(locator[0]), locator[1]),
        )
    isolated_db.commit()
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    decision = process(CorrelationWorker(store), locator)
    assert decision.kind == "NOT_APPLICABLE"
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT correlation_status,correlation_details ? 'guard' FROM events WHERE id=%s AND received_at=%s",
            (str(locator[0]), locator[1]),
        )
        assert cursor.fetchone() == ("processed", False)
    isolated_db.commit()


def test_quiet_timer_history_error_rolls_back_recovery(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    for locator in locators:
        process(CorrelationWorker(store), locator)
    with isolated_db.cursor() as cursor:
        cursor.execute("""CREATE FUNCTION fail_timer() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN IF NEW.decision_source='timer' THEN RAISE EXCEPTION 'timer history failed';
               END IF; RETURN NEW; END $$""")
        cursor.execute("""CREATE TRIGGER fail_timer BEFORE INSERT ON alert_state_history
                          FOR EACH ROW EXECUTE FUNCTION fail_timer()""")
    isolated_db.commit()
    due = CutoffDecision(T0 + timedelta(seconds=85), True, safe_since=T0)
    with pytest.raises(psycopg2.Error, match="timer history failed"):
        store.recover_due_alerts(due)
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status,state_version FROM alerts")
        assert cursor.fetchone() == ("active", 1)
        cursor.execute("SELECT next_check_at FROM rule_group_states")
        assert cursor.fetchone()[0] is not None
        cursor.execute("DROP TRIGGER fail_timer ON alert_state_history")
        cursor.execute("DROP FUNCTION fail_timer()")
    isolated_db.commit()
    assert store.recover_due_alerts(due) == 1


def test_new_flap_reactivates_recovered_open_alert(isolated_db) -> None:
    # Both episodes use the same immutable five-transition revision.
    first_episode = [
        seed_rule_and_event(isolated_db, number=index + 1, seconds=index * 5, state="UP" if index % 2 == 0 else "DOWN")
        for index in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    for locator in first_episode:
        worker.process_link_flap(
            *locator,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=30),
            time_verified=True,
            window_seconds=60,
            min_transitions=5,
        )
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=85), True, safe_since=T0)) == 1
    for index in range(6):
        locator = seed_rule_and_event(
            isolated_db,
            number=index + 7,
            seconds=100 + index * 5,
            state="UP" if index % 2 == 0 else "DOWN",
        )
        worker.process_link_flap(
            *locator,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=130),
            time_verified=True,
            window_seconds=60,
            min_transitions=5,
        )
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status,event_count,state_version FROM alerts")
        assert cursor.fetchall() == [("active", 12, 4)]
        cursor.execute("SELECT reason_code FROM alert_state_history ORDER BY state_version")
        assert [row[0] for row in cursor.fetchall()] == [
            "LINK_FLAP_ACTIVATED",
            "LINK_FLAP_QUIET_PERIOD",
            "LINK_FLAP_REACTIVATED",
            "LINK_FLAP_EXTENDED",
        ]
    isolated_db.commit()


def test_first_transition_after_recovery_counts_toward_five_new_transitions(isolated_db) -> None:
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    first = [
        seed_rule_and_event(isolated_db, number=index + 1, seconds=index * 5, state="UP" if index % 2 == 0 else "DOWN")
        for index in range(6)
    ]
    store.acquire_owner()
    worker = CorrelationWorker(store)
    for locator in first:
        process(worker, locator)
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=85), True, safe_since=T0)) == 1

    for index in range(5):
        locator = seed_rule_and_event(
            isolated_db,
            number=index + 7,
            seconds=100 + index * 5,
            state="UP" if index % 2 == 0 else "DOWN",
        )
        result = worker.process_link_flap(
            *locator,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=130),
            time_verified=True,
            window_seconds=60,
            min_transitions=5,
        )
        assert result.count == index + 1
        assert result.threshold_met is (index == 4)
        if index == 0:
            with isolated_db.cursor() as cursor:
                cursor.execute("SELECT next_check_at,state_payload->>'last_transition_at' FROM rule_group_states")
                deadline, last_transition = cursor.fetchone()
                assert deadline == T0 + timedelta(seconds=160)
                assert last_transition == (T0 + timedelta(seconds=100)).isoformat()
            isolated_db.commit()
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchone()[0] == "active"
        cursor.execute("SELECT reason_code FROM alert_state_history ORDER BY state_version")
        assert [row[0] for row in cursor.fetchall()] == [
            "LINK_FLAP_ACTIVATED",
            "LINK_FLAP_QUIET_PERIOD",
            "LINK_FLAP_REACTIVATED",
        ]
    isolated_db.commit()


def test_recovered_episode_prune_preserves_true_transition_deadline(isolated_db) -> None:
    first = seed_rule_and_event(isolated_db)
    second = seed_rule_and_event(isolated_db, number=2, seconds=5, state="DOWN")
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    worker = CorrelationWorker(store)
    for locator in (first, second):
        worker.process_link_flap(
            *locator,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=400),
            time_verified=True,
            window_seconds=60,
            min_transitions=1,
        )
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=65), True, safe_since=T0)) == 1
    for index, seconds in enumerate((100, 150, 250, 350)):
        locator = seed_rule_and_event(isolated_db, number=index + 3, seconds=seconds, state="UP")
        result = CorrelationWorker(store).process_link_flap(
            *locator,
            rule_key="interface_link_flap",
            config_version=1,
            handler_revision="1",
            scope="live",
            source_cutoff=T0 + timedelta(seconds=400),
            time_verified=True,
            window_seconds=60,
            min_transitions=5,
        )
        assert result.count == (1 if index < 2 else 0)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT next_check_at,state_payload->>'last_transition_at',"
            "state_payload->>'boundary_baseline_pruned',state_payload->'observations'->0->>'event_time' "
            "FROM rule_group_states"
        )
        deadline, transition, baseline_pruned, first_retained = cursor.fetchone()
        assert deadline == T0 + timedelta(seconds=160)
        assert transition == (T0 + timedelta(seconds=100)).isoformat()
        assert baseline_pruned == "true"
        assert first_retained == (T0 + timedelta(seconds=150)).isoformat()
    isolated_db.commit()

    reactivation = seed_rule_and_event(isolated_db, number=7, seconds=355, state="DOWN")
    result = CorrelationWorker(store).process_link_flap(
        *reactivation,
        rule_key="interface_link_flap",
        config_version=1,
        handler_revision="1",
        scope="live",
        source_cutoff=T0 + timedelta(seconds=500),
        time_verified=True,
        window_seconds=60,
        min_transitions=1,
    )
    assert result.count == 1 and result.threshold_met
    assert store.recover_due_alerts(CutoffDecision(T0 + timedelta(seconds=415), True, safe_since=T0)) == 1
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT state_payload->>'boundary_baseline_pruned',"
            "state_payload->'episode_boundary'->>'effective_at' FROM rule_group_states"
        )
        assert cursor.fetchone() == ("false", (T0 + timedelta(seconds=415)).isoformat())
    isolated_db.commit()

    first_in_next_episode = seed_rule_and_event(isolated_db, number=8, seconds=430, state="UP")
    result = CorrelationWorker(store).process_link_flap(
        *first_in_next_episode,
        rule_key="interface_link_flap",
        config_version=1,
        handler_revision="1",
        scope="live",
        source_cutoff=T0 + timedelta(seconds=500),
        time_verified=True,
        window_seconds=60,
        min_transitions=1,
    )
    assert result.count == 1


def test_periodic_timer_reads_persisted_coverage_and_survives_restart(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    for locator in locators:
        process(CorrelationWorker(store), locator)
    now = T0 + timedelta(seconds=90)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO pipeline_runtime_status
               (component,correlation_scope,status,heartbeat_at,coverage_started_at,details)
               VALUES ('normalizer','live','running',%s,%s,%s::jsonb)""",
            (
                now,
                T0,
                '{"safe_received_through":"2026-12-07T00:01:27+00:00",'
                '"backlog_at_or_before_cutoff":false,"unresolved_gap":false,'
                '"clock_verified":true,"clock_margin_ms":0,"safe_since":"2026-12-07T00:00:00+00:00"}',
            ),
        )
    isolated_db.commit()
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    assert RecoveryTimer(store, reader).run_once(now) == 1
    assert RecoveryTimer(store, reader).run_once(now) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM alert_state_history WHERE decision_source='timer'")
        assert cursor.fetchone()[0] == 1
    isolated_db.commit()


def test_periodic_timer_fails_closed_without_coverage_evidence(isolated_db) -> None:
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    now = T0 + timedelta(seconds=90)
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    assert RecoveryTimer(store, reader).run_once(now) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO pipeline_runtime_status
               (component,correlation_scope,status,heartbeat_at,coverage_started_at,details)
               VALUES ('normalizer','live','running',%s,%s,'{}')""",
            (now, T0),
        )
    isolated_db.commit()
    assert RecoveryTimer(store, reader).run_once(now) == 0


def test_verified_publisher_drives_event_alert_to_recovery(isolated_db) -> None:
    locators = [
        seed_rule_and_event(isolated_db, number=i + 1, seconds=5 * i, state="UP" if i % 2 == 0 else "DOWN")
        for i in range(6)
    ]
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    for locator in locators:
        process(CorrelationWorker(store), locator)
    now = T0 + timedelta(seconds=90)
    proof = CoverageProof(now - timedelta(seconds=3), True, False, True, 0, T0)
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    assert publisher.publish(proof, now_utc=now)
    timer = RecoveryTimer(store, PostgresCoverageReader(isolated_db, scope="live", component="normalizer"))
    assert timer.run_once(now) == 1
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT status FROM alerts")
        assert cursor.fetchone()[0] == "RESOLVED"
    isolated_db.commit()


def test_publisher_allows_correlation_pending_events_for_poller(isolated_db) -> None:
    seed_rule_and_event(isolated_db)
    now = T0 + timedelta(seconds=90)
    proof = CoverageProof(now - timedelta(seconds=3), True, False, True, 0, T0)
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    assert publisher.publish(proof, now_utc=now) is True
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    snapshot = reader.read(now)
    assert snapshot.backlog_at_or_before_cutoff is False


def test_poller_uses_enabled_rule_and_processes_source_order_before_timer(isolated_db) -> None:
    for index in range(6):
        seed_rule_and_event(isolated_db, number=index + 1, seconds=index * 5, state="UP" if index % 2 == 0 else "DOWN")
    now = T0 + timedelta(seconds=90)
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    assert publisher.publish(CoverageProof(now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=now)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    poller = CorrelationPoller(store, reader)
    assert poller.run_once(now) == 6
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT status FROM alerts")
        assert cursor.fetchone()[0] == "OPEN"
    isolated_db.commit()
    # An idle poll drives the timer; no separate owner process is required.
    assert CorrelationPoller(store, reader).run_once(now) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT event_count,status FROM alerts")
        assert cursor.fetchone() == (6, "RESOLVED")
        cursor.execute("SELECT count(*) FROM events WHERE correlation_status='pending'")
        assert cursor.fetchone()[0] == 0
    isolated_db.commit()
    assert RecoveryTimer(store, reader).run_once(now) == 0


def test_poller_replays_older_quiet_deadline_before_later_backlog_event(isolated_db) -> None:
    for index in range(6):
        seed_rule_and_event(isolated_db, number=index + 1, seconds=index * 5, state="UP" if index % 2 == 0 else "DOWN")
    later = seed_rule_and_event(isolated_db, number=7, seconds=100, state="UP")
    now = T0 + timedelta(seconds=200)
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    assert publisher.publish(CoverageProof(now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=now)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    assert CorrelationPoller(store, reader).run_once(now) == 7
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchone()[0] == "recovered"
        cursor.execute("SELECT reason_code,effective_at FROM alert_state_history ORDER BY state_version")
        assert cursor.fetchall() == [
            ("LINK_FLAP_ACTIVATED", T0 + timedelta(seconds=25)),
            ("LINK_FLAP_QUIET_PERIOD", T0 + timedelta(seconds=85)),
        ]
        cursor.execute("SELECT state_payload->>'last_transition_at' FROM rule_group_states")
        assert cursor.fetchone()[0] == (T0 + timedelta(seconds=100)).isoformat()
        cursor.execute(
            "SELECT correlation_status FROM events WHERE id=%s AND received_at=%s", (str(later[0]), later[1])
        )
        assert cursor.fetchone()[0] == "processed"
    isolated_db.commit()


def test_poller_applies_event_at_quiet_deadline_before_timer(isolated_db) -> None:
    for index in range(6):
        seed_rule_and_event(isolated_db, number=index + 1, seconds=index * 5, state="UP" if index % 2 == 0 else "DOWN")
    seed_rule_and_event(isolated_db, number=7, seconds=85, state="UP")
    now = T0 + timedelta(seconds=200)
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    assert publisher.publish(CoverageProof(now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=now)
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    assert CorrelationPoller(store, reader).run_once(now) == 7
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchone()[0] == "active"
        cursor.execute("SELECT reason_code FROM alert_state_history ORDER BY state_version")
        assert [row[0] for row in cursor.fetchall()] == ["LINK_FLAP_ACTIVATED"]
        cursor.execute("SELECT next_check_at FROM rule_group_states")
        assert cursor.fetchone()[0] == T0 + timedelta(seconds=145)
    isolated_db.commit()


@pytest.mark.parametrize("other_seconds", [9, 11], ids=["other-before-conflict", "other-after-conflict"])
def test_poller_defers_timestamp_conflict_and_processes_other_interface_in_same_call(isolated_db, other_seconds):
    baseline = seed_rule_and_event(isolated_db, number=1, seconds=10, state="UP")
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    first_now = T0 + timedelta(seconds=20)
    assert publisher.publish(
        CoverageProof(first_now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=first_now
    )
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="poller-ambiguity-regression")
    store.acquire_owner()
    poller = CorrelationPoller(store, PostgresCoverageReader(isolated_db, scope="live", component="normalizer"))
    # Commit the baseline before either of the two target inputs is available.
    assert poller.run_once(first_now) == 1
    group = GroupKey("interface_link_flap", 1, "1", "live", DEVICE, "Gi0/0")
    committed = store.load_checkpoint(group)
    assert committed.version == 1 and committed.observations[0].event_id == baseline[0]

    conflict = seed_rule_and_event(isolated_db, number=2, seconds=10, state="DOWN", received_seconds=25)
    other = seed_rule_and_event(
        isolated_db, number=3, seconds=other_seconds, interface_name="Gi0/1", received_seconds=26
    )
    second_now = T0 + timedelta(seconds=30)
    assert publisher.publish(
        CoverageProof(second_now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=second_now
    )
    # One call must roll back the mixed batch, guard Gi0/0 and commit Gi0/1.
    assert poller.run_once(second_now) == 1
    assert store.load_checkpoint(group) == committed
    assert poller.worker.cache[group] == committed
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT correlation_status,correlation_details FROM events WHERE id=%s AND received_at=%s",
            (str(conflict[0]), conflict[1]),
        )
        status, details = cursor.fetchone()
        assert status == "pending"
        assert details["rebuild"]["reason_code"] == "HISTORY_ORDERING_AMBIGUOUS"
        assert details["guard"]["kind"] == "BLOCKED_FOR_QUIET"
        assert details["guard"]["scope_kind"] == "group"
        assert details["guard"]["interface_name"] == "Gi0/0"
        assert details["guard"]["released_at"] is None
        cursor.execute(
            "SELECT correlation_status FROM events WHERE id=%s AND received_at=%s", (str(other[0]), other[1])
        )
        assert cursor.fetchone()[0] == "processed"
        cursor.execute("""SELECT group_values->>'interface_name',checkpoint_version,last_event_id::text
               FROM rule_group_states ORDER BY group_values->>'interface_name'""")
        assert cursor.fetchall() == [("Gi0/0", 1, str(baseline[0])), ("Gi0/1", 1, str(other[0]))]
        for table in ("alerts", "alert_events", "alert_state_history"):
            cursor.execute(f"SELECT count(*) FROM {table}")
            assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT status,details ? 'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone() == ("running", False)
    isolated_db.commit()


def test_poller_reconciles_late_detection_and_continues_other_groups(isolated_db) -> None:
    for index, (seconds, state) in enumerate(
        [(0, "UP"), (10, "DOWN"), (20, "UP"), (40, "DOWN"), (50, "UP"), (60, "UP")]
    ):
        seed_rule_and_event(isolated_db, number=index + 1, seconds=seconds, state=state)
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    first_now = T0 + timedelta(seconds=90)
    assert publisher.publish(
        CoverageProof(first_now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=first_now
    )
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    poller = CorrelationPoller(store, reader)
    assert poller.run_once(first_now) == 6

    late = seed_rule_and_event(isolated_db, number=7, seconds=55, state="DOWN", received_seconds=95)
    other = seed_rule_and_event(isolated_db, number=8, seconds=70, interface_name="Gi0/1")
    second_now = T0 + timedelta(seconds=100)
    assert publisher.publish(
        CoverageProof(second_now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=second_now
    )
    assert poller.run_once(second_now) == 2
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT correlation_status,correlation_details FROM events WHERE id=%s AND received_at=%s",
            (str(late[0]), late[1]),
        )
        status, details = cursor.fetchone()
        assert status == "processed"
        assert details["reconciliations"][0]["status"] == "DETECTED"
        cursor.execute("SELECT decision_source,effective_at FROM alert_state_history")
        assert cursor.fetchone() == ("correction", T0 + timedelta(seconds=55))
        cursor.execute(
            "SELECT correlation_status FROM events WHERE id=%s AND received_at=%s", (str(other[0]), other[1])
        )
        assert cursor.fetchone()[0] == "processed"
        cursor.execute("SELECT details ? 'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone()[0] is False
    isolated_db.commit()
    assert store.list_pending_finalized(source_cutoff=second_now, limit=10) == []


def test_deferred_late_event_guard_blocks_quiet_recovery(isolated_db) -> None:
    for index in range(6):
        seed_rule_and_event(isolated_db, number=index + 1, seconds=index * 5, state="UP" if index % 2 == 0 else "DOWN")
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    first_now = T0 + timedelta(seconds=55)
    assert publisher.publish(
        CoverageProof(first_now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=first_now
    )
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    poller = CorrelationPoller(store, reader)
    assert poller.run_once(first_now) == 6
    late, _ = seed_rule_and_event(isolated_db, number=7, seconds=20, state="DOWN", received_seconds=70)
    second_now = T0 + timedelta(seconds=75)
    assert publisher.publish(
        CoverageProof(second_now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=second_now
    )
    assert poller.run_once(second_now) == 0
    third_now = T0 + timedelta(seconds=100)
    assert publisher.publish(
        CoverageProof(third_now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=third_now
    )
    assert RecoveryTimer(store, reader).run_once(third_now) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchone()[0] == "active"
        cursor.execute("SELECT correlation_details->'rebuild'->>'reason_code' FROM events WHERE id=%s", (str(late),))
        assert cursor.fetchone()[0] == "HISTORY_ORDERING_AMBIGUOUS"
    isolated_db.commit()


def test_quiet_timer_waits_for_inflight_correlation_receipt(isolated_db) -> None:
    for index in range(6):
        seed_rule_and_event(isolated_db, number=index + 1, seconds=index * 5, state="UP" if index % 2 == 0 else "DOWN")
    publisher = PostgresCoveragePublisher(isolated_db, scope="live")
    first_now = T0 + timedelta(seconds=90)
    assert publisher.publish(
        CoverageProof(first_now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=first_now
    )
    store = PostgresCorrelationStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    reader = PostgresCoverageReader(isolated_db, scope="live", component="normalizer")
    assert CorrelationPoller(store, reader).run_once(first_now) == 6
    locator = seed_rule_and_event(isolated_db, number=7, seconds=80, state="UP", received_seconds=99)
    second_now = T0 + timedelta(seconds=100)
    assert publisher.publish(
        CoverageProof(second_now - timedelta(seconds=3), True, False, True, 0, T0), now_utc=second_now
    )
    assert RecoveryTimer(store, reader).run_once(second_now) == 0
    pending = store.load_pending_event(*locator)
    assert pending is not None
    group = GroupKey("interface_link_flap", 1, "1", "live", DEVICE, "Gi0/0")
    store.claim_event(group, pending)
    assert RecoveryTimer(store, reader).run_once(second_now) == 0
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT signal_status FROM alerts")
        assert cursor.fetchone()[0] == "active"
    isolated_db.commit()


def test_unknown_commit_response_is_resolved_from_durable_progress(isolated_db) -> None:
    first = seed_rule_and_event(isolated_db)

    class LostResponseStore(PostgresCorrelationStore):
        def commit_result(self, **kwargs):
            super().commit_result(**kwargs)
            raise ConnectionError("commit response lost")

    store = LostResponseStore(isolated_db, scope="live", owner_instance_id="n37-test")
    store.acquire_owner()
    with pytest.raises(ConnectionError, match="response lost"):
        process(CorrelationWorker(store), first)
    assert process(CorrelationWorker(store), first) is None
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT correlation_status FROM events WHERE id=%s AND received_at=%s",
            (str(first[0]), first[1]),
        )
        assert cursor.fetchone()[0] == "processed"
        cursor.execute("SELECT checkpoint_version FROM rule_group_states WHERE rule_id=%s", (str(RULE),))
        assert cursor.fetchone()[0] == 1
    isolated_db.commit()
