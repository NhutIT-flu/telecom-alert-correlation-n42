from pathlib import Path

import pytest

from tests.test_ip_conflict_postgres import db as _db, rows
from tests.test_ip_conflict_definition import definition

MIGRATION = Path(__file__).parents[1] / "docker/migrations/20261227_n42_64_ip_conflict_draft.sql"


@pytest.fixture
def db():
    yield from _db.__wrapped__()


def test_draft_seed_is_idempotent_and_never_activates(db):
    with db, db.cursor() as c:
        c.execute(MIGRATION.read_text(encoding="utf-8"))
        c.execute(MIGRATION.read_text(encoding="utf-8"))
    records = rows(db, "SELECT enabled,activated_at,alert_severity,definition FROM rules WHERE rule_key='ip_conflict'")
    assert records == [(False, None, 4, definition())]


def test_seed_does_not_overwrite_conflicting_revision(db):
    import json

    with db, db.cursor() as c:
        c.execute(
            """INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,enabled,definition,alert_severity)
            VALUES ('ip_conflict','1','different','ip_conflict','1',false,%s::jsonb,4)""",
            (json.dumps(definition()),),
        )
    with pytest.raises(Exception, match="conflicts"):
        with db, db.cursor() as c:
            c.execute(MIGRATION.read_text(encoding="utf-8"))
