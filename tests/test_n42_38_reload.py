"""DB-backed bootstrap, refresh, read API and receipt preservation for N42-38."""

from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest

from app.store.rule_read import RuleReadStore
from app.services.rule_registry import RegistryError
from tests.test_postgres_correlation_integration import (
    RULE,
    T0,
    add_registry_rule,
    isolated_db as _isolated_db,
    seed_rule_and_event,
)
from tests.test_worker_retry import poller

psycopg2 = pytest.importorskip("psycopg2")
MIGRATIONS = Path(__file__).resolve().parents[1] / "docker" / "migrations"


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def run_sql(db, name):
    with db.cursor() as cursor:
        cursor.execute((MIGRATIONS / name).read_text(encoding="utf-8"))
    db.commit()


def test_sql_bootstrap_retry_preserves_revision_and_rejects_conflict(isolated_db):
    db = isolated_db
    run_sql(db, "20261210_n42_38_seed_rules.sql")
    with db, db.cursor() as cursor:
        cursor.execute("SELECT id,version,activated_at,definition FROM rules")
        before = cursor.fetchone()
    run_sql(db, "20261210_n42_38_seed_rules.sql")
    with db, db.cursor() as cursor:
        cursor.execute("SELECT id,version,activated_at,definition FROM rules")
        assert cursor.fetchone() == before
        cursor.execute("UPDATE rules SET enabled=false")
    run_sql(db, "20261210_n42_38_seed_rules.sql")
    with db, db.cursor() as cursor:
        cursor.execute("SELECT enabled FROM rules")
        assert cursor.fetchone() == (False,)
        cursor.execute("DELETE FROM rules")
    seed_rule_and_event(db)
    with pytest.raises(psycopg2.Error, match="conflicts"):
        run_sql(db, "20261210_n42_38_seed_rules.sql")
    db.rollback()


def test_forward_migration_preserves_activation_but_allows_draft_publication(isolated_db):
    db = isolated_db
    seed_rule_and_event(db)
    run_sql(db, "20261210_n42_38_activation_guard.sql")
    run_sql(db, "20261210_n42_38_activation_guard.sql")
    for value in (None, T0 + timedelta(seconds=1)):
        with pytest.raises(psycopg2.IntegrityError, match="activation timestamp"):
            with db, db.cursor() as cursor:
                cursor.execute("UPDATE rules SET activated_at=%s", (value,))
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
        cursor.execute("""INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,
                       alert_severity,definition)
                       SELECT rule_key,'2',name,handler_key,handler_revision,alert_severity,definition FROM rules""")
        cursor.execute("UPDATE rules SET enabled=true,activated_at=%s WHERE version='2'", (T0,))


def test_reload_rejects_candidate_without_mutating_registry(isolated_db):
    db = isolated_db
    seed_rule_and_event(db)
    engine = poller(db)
    old = engine.store.load_rule_registry()
    history = engine.store._rule_registry
    add_registry_rule(db)
    with db, db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,
                       alert_severity,definition,enabled,activated_at)
                       VALUES ('bad','1','invalid','unknown','1',4,'{}',true,%s)""",
            (T0,),
        )
    assert engine.store.load_rule_registry(refresh=True) is old
    assert engine.store._rule_registry is history
    with db, db.cursor() as cursor:
        cursor.execute("DELETE FROM rules WHERE rule_key='bad'")
    current = engine.store.load_rule_registry(refresh=True)
    assert len(current.rules) == 2
    assert current.by_id(RULE).enabled


def test_restart_receipt_ignores_unrelated_invalid_new_revision(isolated_db):
    from app.services.source_coverage import advance_source_cutoff

    db = isolated_db
    seed_rule_and_event(db)
    engine = poller(db)
    old = engine.store.load_rule_registry()
    now = T0 + timedelta(seconds=30)
    coverage = engine.coverage.read(now)
    decision = advance_source_cutoff(coverage, None)
    receipt, _ = engine.batch.prepare(old, decision, True, 500)
    engine.batch.repository.claim(receipt)
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
        cursor.execute(
            """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,
                       alert_severity,definition,enabled,activated_at)
                       VALUES ('interface_link_flap','2','invalid','unknown','1',4,'{}',true,%s)""",
            (now,),
        )
        cursor.execute("SELECT pg_advisory_unlock(42,%s)", (engine.store.owner_lock_key,))
    restarted = poller(db, owner="reload-restart")
    pinned = restarted.store.load_rule_registry()
    assert pinned.by_id(RULE).enabled
    assert len(pinned.rules) == 1
    assert restarted.run_once(now) == 1
    with db, db.cursor() as cursor:
        cursor.execute("SELECT correlation_status FROM events")
        assert cursor.fetchone() == ("processed",)
    # Invalid later publication still cannot replace the last known valid snapshot.
    assert restarted.store.load_rule_registry(refresh=True) is not None


def test_same_worker_adopts_next_batch_revision(isolated_db):
    db = isolated_db
    seed_rule_and_event(db)
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=10)) == 1
    old = engine.store._registry_snapshot
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
    add_registry_rule(db, rule_key="interface_link_flap", version="2", threshold=2)
    seed_rule_and_event(db, number=2, seconds=15)
    assert engine.run_once(T0 + timedelta(seconds=20)) == 1
    current = engine.store._registry_snapshot
    assert current is not old
    assert current.by_id(UUID(int=38)).enabled
    assert not current.by_id(RULE).enabled


def test_read_repository_and_pagination_from_db(isolated_db):
    from app.schemas.rule_read import decode_cursor, encode_cursor

    db = isolated_db
    seed_rule_and_event(db)
    add_registry_rule(db)
    # psycopg2 masks passwords in connection.dsn. Reconnect to the disposable
    # database with the original test credential, never the masked display DSN.
    import os
    from psycopg2.extensions import make_dsn

    store = RuleReadStore(make_dsn(os.environ["N42_TEST_DB_DSN"], dbname=db.get_dsn_parameters()["dbname"]))
    first = store.rules(1, None)
    assert len(first) == 2
    assert first[0]["enabled_revision"] == "1"
    token = encode_cursor("rules", [first[0]["rule_key"]])
    second = store.rules(1, decode_cursor(token, "rules", 1))
    assert len(second) == 1
    assert second[0]["rule_key"] != first[0]["rule_key"]
    detail = store.detail("interface_link_flap", "1")
    assert UUID(str(detail["id"])) == RULE
    assert detail["definition"]["parameters"]["min_transitions"] == 5
    assert store.revisions("missing", 50, None) is None
    assert store.revisions("interface_link_flap", 50, ["9", str(UUID(int=999))]) == []


def test_live_reload_preserves_unclosed_owner_and_rejects_layer_change(isolated_db):
    from tests.test_revision_owner import seed_alternating, read_alerts

    db = isolated_db
    seed_alternating(db, [0, 5, 10, 15, 20, 25])
    engine = poller(db)
    assert engine.run_once(T0 + timedelta(seconds=28)) == 6
    old_alert = read_alerts(db)[0][0]
    old_registry = engine.store._rule_registry
    old_snapshot = engine.store._registry_snapshot
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
        cursor.execute(
            """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,
                         alert_severity,definition,enabled,activated_at)
                         SELECT rule_key,'2',name,handler_key,handler_revision,alert_severity,
                         jsonb_set(definition,'{parameters,interface_layer}','\"protocol\"'),true,%s FROM rules""",
            (T0 + timedelta(seconds=30),),
        )
    assert engine.store.load_rule_registry(refresh=True) is old_snapshot
    assert engine.store._rule_registry is old_registry
    assert len(old_registry._seen) == 1
    with db, db.cursor() as cursor:
        cursor.execute("DELETE FROM rules WHERE version='2'")
    add_registry_rule(
        db, rule_key="interface_link_flap", version="2", threshold=2, activated_at=T0 + timedelta(seconds=30)
    )
    current = engine.store.load_rule_registry(refresh=True)
    assert current.by_id(RULE).enabled is False
    seed_rule_and_event(db, number=7, seconds=35)
    assert engine.run_once(T0 + timedelta(seconds=40)) == 1
    assert read_alerts(db)[0][0] == old_alert
    assert read_alerts(db)[0][1] == "1"


def test_missing_required_revision_is_not_an_optional_reload_failure(isolated_db):
    db = isolated_db
    seed_rule_and_event(db)
    engine = poller(db)
    engine.store.load_rule_registry()
    with db, db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO pipeline_runtime_status(component,correlation_scope,status,details)
                         VALUES ('correlation','live','running',%s::jsonb)
                         ON CONFLICT(component,correlation_scope) DO UPDATE SET details=EXCLUDED.details""",
            ('{"inflight":{"registry_rule_ids":["00000000-0000-0000-0000-000000000999"]}}',),
        )
    with pytest.raises(RegistryError, match="required"):
        engine.store.load_rule_registry(refresh=True)


def test_activation_is_visible_only_after_transaction_commit(isolated_db):
    from tests.test_result_committer import peer

    db = isolated_db
    seed_rule_and_event(db)
    engine = poller(db)
    old = engine.store.load_rule_registry()
    with peer(db) as writer:
        with writer.cursor() as cursor:
            cursor.execute("UPDATE rules SET enabled=false")
            cursor.execute(
                """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,
                           alert_severity,definition,enabled,activated_at)
                           SELECT rule_key,'2',name,handler_key,handler_revision,alert_severity,
                           definition,true,%s FROM rules""",
                (T0 + timedelta(seconds=5),),
            )
        assert engine.store.load_rule_registry(refresh=True) is old
        writer.commit()
    fresh = engine.store.load_rule_registry(refresh=True)
    assert [(r.version, r.enabled) for r in fresh.rules] == [("2", True)]


@pytest.mark.parametrize("complete_batch", [False, True])
def test_rejected_revision_survives_restart_without_receipt(isolated_db, complete_batch):
    from tests.test_revision_owner import restart

    db = isolated_db
    seed_rule_and_event(db)
    engine = poller(db)
    engine.store.load_rule_registry()
    if complete_batch:
        assert engine.run_once(T0 + timedelta(seconds=10)) == 1
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
        cursor.execute(
            """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,
                       alert_severity,definition,enabled,activated_at)
                       VALUES ('interface_link_flap','2','invalid','unknown','1',4,'{}',true,%s)""",
            (T0,),
        )
    assert engine.store.load_rule_registry(refresh=True).by_id(RULE).enabled
    with db, db.cursor() as cursor:
        cursor.execute("SELECT details ? 'inflight' FROM pipeline_runtime_status WHERE component='correlation'")
        row = cursor.fetchone()
        assert row is None or row == (False,)
    recovered = restart(db, engine)
    snapshot = recovered.store.load_rule_registry()
    assert snapshot.by_id(RULE).enabled
    assert all(rule.version != "2" for rule in snapshot.rules)
    assert recovered.run_once(T0 + timedelta(seconds=20)) == (0 if complete_batch else 1)


def test_restart_uses_latest_durably_accepted_revision(isolated_db):
    from tests.test_revision_owner import restart

    db = isolated_db
    seed_rule_and_event(db)
    engine = poller(db)
    engine.store.load_rule_registry()
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
    add_registry_rule(db, rule_key="interface_link_flap", version="2", threshold=2)
    assert engine.store.load_rule_registry(refresh=True).by_id(UUID(int=38)).enabled
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
        cursor.execute(
            """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,
                       alert_severity,definition,enabled,activated_at)
                       VALUES ('interface_link_flap','3','invalid','unknown','1',4,'{}',true,%s)""",
            (T0,),
        )
    # Restart before the previous process even observes the invalid publication.
    recovered = restart(db, engine)
    snapshot = recovered.store.load_rule_registry()
    assert snapshot.by_id(UUID(int=38)).enabled
    assert [(r.version, r.enabled) for r in snapshot.rules] == [("2", True)]


def test_missing_durable_accepted_revision_stops_recovery(isolated_db):
    from tests.test_revision_owner import restart

    db = isolated_db
    seed_rule_and_event(db)
    engine = poller(db)
    engine.store.load_rule_registry()
    with db, db.cursor() as cursor:
        cursor.execute("DELETE FROM rules")
        cursor.execute(
            """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,
                       alert_severity,definition,enabled,activated_at)
                       VALUES ('interface_link_flap','2','invalid','unknown','1',4,'{}',true,%s)""",
            (T0,),
        )
    recovered = restart(db, engine)
    with pytest.raises(RegistryError, match="accepted.*unavailable"):
        recovered.store.load_rule_registry()


def test_acceptance_commit_failure_does_not_publish_candidate_to_ram(isolated_db, monkeypatch):
    from tests.test_revision_owner import restart

    db = isolated_db
    seed_rule_and_event(db)
    engine = poller(db)
    old = engine.store.load_rule_registry()
    with db, db.cursor() as cursor:
        cursor.execute("SELECT details->'accepted_registry' FROM pipeline_runtime_status WHERE component='correlation'")
        saved = cursor.fetchone()[0]
        cursor.execute("UPDATE rules SET enabled=false")
    add_registry_rule(db, rule_key="interface_link_flap", version="2", threshold=2)
    persist = engine.store._save_registry_acceptance

    def write_then_fail(cursor, proposed):
        persist(cursor, proposed)
        raise psycopg2.OperationalError("synthetic failure before acceptance commit")

    monkeypatch.setattr(engine.store, "_save_registry_acceptance", write_then_fail)
    with pytest.raises(psycopg2.OperationalError):
        engine.store.load_rule_registry(refresh=True)
    assert engine.store._registry_snapshot is old
    with db, db.cursor() as cursor:
        cursor.execute("SELECT details->'accepted_registry' FROM pipeline_runtime_status WHERE component='correlation'")
        assert cursor.fetchone()[0] == saved
        cursor.execute("UPDATE rules SET enabled=false")
        cursor.execute(
            """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,
                       alert_severity,definition,enabled,activated_at)
                       VALUES ('bad','1','invalid','unknown','1',4,'{}',true,%s)""",
            (T0,),
        )
    recovered = restart(db, engine)
    assert recovered.store.load_rule_registry().by_id(RULE).enabled


@pytest.mark.parametrize("damage", ["hash", "envelope"])
def test_corrupt_acceptance_cannot_be_replaced_by_ram_fallback(isolated_db, damage):
    import json
    from tests.test_revision_owner import restart

    db = isolated_db
    seed_rule_and_event(db)
    engine = poller(db)
    engine.store.load_rule_registry()
    with db, db.cursor() as cursor:
        cursor.execute("SELECT details->'accepted_registry' FROM pipeline_runtime_status WHERE component='correlation'")
        saved = cursor.fetchone()[0]
        if damage == "hash":
            saved["references"][0]["definition_hash"] = "bad-hash"
        else:
            saved["contract_version"] = 999
        cursor.execute(
            """UPDATE pipeline_runtime_status SET details=jsonb_set(details,'{accepted_registry}',%s::jsonb)
                          WHERE component='correlation'""",
            (json.dumps(saved),),
        )
        cursor.execute("UPDATE rules SET enabled=false")
        cursor.execute(
            """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,
                       alert_severity,definition,enabled,activated_at)
                       VALUES ('bad','1','invalid','unknown','1',4,'{}',true,%s)""",
            (T0,),
        )
    with pytest.raises(RegistryError, match="accepted"):
        engine.store.load_rule_registry(refresh=True)
    recovered = restart(db, engine)
    with pytest.raises(RegistryError, match="accepted"):
        recovered.store.load_rule_registry()
