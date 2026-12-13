"""Startup configuration import, tested on isolated PostgreSQL databases."""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID
import pytest
from tests.test_postgres_correlation_integration import isolated_db as _db
from tests.test_result_committer import peer
from app.services.rule_bootstrap import bootstrap_default_rules, DEFAULT_RULES_SQL
from app.services.rule_registry import RuleRegistry, default_registrations


@pytest.fixture
def db():
    yield from _db.__wrapped__()


def configurations(db):
    with db, db.cursor() as cursor:
        cursor.execute("""SELECT id,rule_key,version,name,handler_key,handler_revision,definition,
                      alert_severity,enabled,activated_at FROM rules ORDER BY rule_key""")
        return [dict(zip([x[0] for x in cursor.description], row)) for row in cursor.fetchall()]


def test_empty_db_imports_default_rules_with_bgp_disabled(db):
    assert bootstrap_default_rules(db)
    rows = configurations(db)
    assert len(rows) == 2
    bgp, link = rows
    assert bgp["rule_key"] == "bgp_peer_down" and bgp["enabled"] is False and bgp["activated_at"] is None
    assert bgp["definition"]["parameters"]["hold_down_seconds"] == 30
    assert bgp["alert_severity"] == 3
    assert link["enabled"] is True and link["definition"]["parameters"]["min_transitions"] == 5
    snapshot = RuleRegistry(default_registrations()).load(
        [dict(row, id=UUID(str(row["id"]))) for row in rows], scope="live"
    )
    assert len(snapshot.rules) == 1 and len(snapshot.drafts) == 1


def test_restart_never_reenables_or_replaces_existing_configuration(db, tmp_path):
    bootstrap_default_rules(db)
    with db, db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false WHERE handler_key='link_flap'")
    before = configurations(db)
    # Existing DB config wins even if the bundled SQL has disappeared.
    assert bootstrap_default_rules(db, sql_path=tmp_path / "missing.sql") is False
    with db, db.cursor() as cursor:
        cursor.execute(DEFAULT_RULES_SQL.read_text(encoding="utf-8-sig"))
    assert configurations(db) == before


def test_any_existing_row_suppresses_entire_default_catalog(db, tmp_path):
    with db, db.cursor() as cursor:
        cursor.execute("""INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,definition)
            VALUES ('custom','7','custom draft','custom','1','{}'::jsonb)""")
    before = configurations(db)
    assert bootstrap_default_rules(db, sql_path=tmp_path / "not-read.sql") is False
    assert configurations(db) == before


def test_missing_sql_on_empty_db_stops_without_configuration(db, tmp_path):
    with pytest.raises(FileNotFoundError):
        bootstrap_default_rules(db, sql_path=tmp_path / "missing.sql")
    assert configurations(db) == []


def test_sql_error_rolls_back_all_defaults(db, tmp_path):
    source = tmp_path / "bad.sql"
    source.write_text(
        DEFAULT_RULES_SQL.read_text(encoding="utf-8-sig") + "\nSELECT missing_bootstrap_function();", encoding="utf-8"
    )
    from psycopg2.errors import UndefinedFunction

    with pytest.raises(UndefinedFunction):
        bootstrap_default_rules(db, sql_path=source)
    assert configurations(db) == []


def test_concurrent_startup_inserts_only_one_catalog(db):
    first, second = peer(db), peer(db)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(bootstrap_default_rules, conn) for conn in (first, second)]
            assert sorted(task.result(timeout=10) for task in tasks) == [False, True]
    finally:
        first.close()
        second.close()
    assert len(configurations(db)) == 2


def test_old_schema_requires_migration_instead_of_implicit_rebuild(db):
    with db, db.cursor() as cursor:
        cursor.execute("DROP VIEW alert_evidence_counts")
    from psycopg2.errors import RaiseException

    with pytest.raises(RaiseException, match="Storage/Lifecycle migrations"):
        bootstrap_default_rules(db)
    assert configurations(db) == []


def test_existing_configuration_can_start_with_readonly_connection(db, tmp_path):
    bootstrap_default_rules(db)
    reader = peer(db)
    try:
        reader.set_session(readonly=True)
        assert bootstrap_default_rules(reader, sql_path=tmp_path / "not-read.sql") is False
    finally:
        reader.close()
