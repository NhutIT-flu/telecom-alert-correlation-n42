"""Fast contract checks for N42-33 storage v2.

SQLite exercises relational behavior, not TimescaleDB partitioning. The real
TimescaleDB verification is docker/migrations/20261201_n42_storage_v2_verify.sql.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INIT = ROOT / "docker" / "init-db.sql"
SCHEMA = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_fresh.sql"
UPGRADE = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2.sql"
UPGRADE_VERIFY = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_upgrade_verify.sql"
SOURCE_VERIFY = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_source_verify.sql"


@pytest.fixture(scope="module")
def ddl() -> str:
    return SCHEMA.read_text(encoding="utf-8")


@pytest.fixture
def db() -> sqlite3.Connection:
    """A narrow SQLite model for constraints that do not depend on TimescaleDB."""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript("""
        CREATE TABLE events (
            id TEXT NOT NULL,
            received_at TEXT NOT NULL,
            event_time TEXT,
            time_status TEXT NOT NULL,
            normalization_status TEXT NOT NULL,
            facility INTEGER CHECK (facility BETWEEN 0 AND 23),
            severity INTEGER CHECK (severity BETWEEN 0 AND 7),
            PRIMARY KEY (id, received_at),
            CHECK ((time_status='unknown' AND event_time IS NULL) OR
                   (time_status IN ('parsed','inferred') AND event_time IS NOT NULL)),
            CHECK (normalization_status IN ('success','partial'))
        );
        CREATE TABLE raw_syslogs (
            raw_id TEXT PRIMARY KEY,
            raw_payload TEXT NOT NULL,
            received_at TEXT NOT NULL,
            parse_status TEXT NOT NULL DEFAULT 'pending',
            event_id TEXT,
            event_received_at TEXT,
            CHECK ((event_id IS NULL) = (event_received_at IS NULL)),
            CHECK ((parse_status IN ('pending','failed') AND event_id IS NULL) OR
                   (parse_status IN ('success','partial','reused') AND event_id IS NOT NULL)),
            FOREIGN KEY (event_id,event_received_at) REFERENCES events(id,received_at)
                ON DELETE RESTRICT
        );
        CREATE UNIQUE INDEX uq_raw_creator_per_event
            ON raw_syslogs(event_id,event_received_at)
            WHERE parse_status IN ('success','partial');
        CREATE TABLE alerts (id TEXT PRIMARY KEY);
        CREATE TABLE alert_events (
            incident_id TEXT NOT NULL REFERENCES alerts(id) ON DELETE RESTRICT,
            alert_id TEXT NOT NULL,
            event_received_at TEXT NOT NULL,
            evidence_active INTEGER NOT NULL DEFAULT 1,
            invalidated_at TEXT,
            invalidation_reason TEXT,
            PRIMARY KEY (incident_id,alert_id,event_received_at),
            FOREIGN KEY (alert_id,event_received_at) REFERENCES events(id,received_at)
                ON DELETE RESTRICT,
            CHECK ((evidence_active=1 AND invalidated_at IS NULL AND invalidation_reason IS NULL)
                OR (evidence_active=0 AND invalidated_at IS NOT NULL
                    AND COALESCE(length(invalidation_reason),0)>0))
        );
    """)
    yield conn
    conn.close()


def _event(db: sqlite3.Connection, event_id: str, received_at: str, *, event_time: str | None = None) -> None:
    db.execute(
        "INSERT INTO events(id,received_at,event_time,time_status,normalization_status) VALUES(?,?,?,?,?)",
        (event_id, received_at, event_time, "parsed" if event_time else "unknown", "success"),
    )


def test_bootstrap_uses_only_current_schema() -> None:
    init = INIT.read_text(encoding="utf-8")
    assert "CREATE EXTENSION IF NOT EXISTS timescaledb" in init
    assert "20261201_n42_storage_v2_fresh.sql" in init
    assert "20261130_n42" not in init
    assert SCHEMA.is_file() and UPGRADE.is_file()


def test_nine_tables_and_received_at_hypertable(ddl: str) -> None:
    tables = re.findall(r"CREATE TABLE public\.(\w+)\s*\(", ddl)
    assert set(tables) == {
        "raw_syslogs",
        "devices",
        "events",
        "rules",
        "alerts",
        "alert_events",
        "alert_state_history",
        "rule_group_states",
        "pipeline_runtime_status",
    }
    assert "CONSTRAINT pk_events_v2 PRIMARY KEY(id,received_at)" in ddl
    assert "create_hypertable('public.events','received_at'" in ddl
    events_definition = ddl.split("CREATE TABLE public.events (", 1)[1].split("CREATE INDEX", 1)[0]
    assert "event_time TIMESTAMPTZ" in events_definition
    assert "raw_payload" not in events_definition
    assert "event_timestamp" not in events_definition


def test_raw_creator_and_immutable_receipt_are_declared(ddl: str) -> None:
    assert "uq_raw_creator_per_event" in ddl
    assert "WHERE parse_status IN ('success','partial')" in ddl
    assert "trg_raw_immutable_v2 BEFORE UPDATE ON public.raw_syslogs" in ddl
    for field in ("raw_payload", "received_at", "ingest_source", "correlation_scope", "source_metadata"):
        assert f"NEW.{field} IS DISTINCT FROM OLD.{field}" in ddl
    assert "processing_metadata JSONB NOT NULL" in ddl
    assert "(source_metadata->>'migration'='n42-storage-v2') IS TRUE" in ddl
    source_verify = SOURCE_VERIFY.read_text(encoding="utf-8")
    assert "'{\"migration\":null}'::jsonb" in source_verify
    assert "'{}'::jsonb" in source_verify
    assert "unknown source accepted without exact migration marker" in source_verify


def test_evidence_and_checkpoint_use_composite_locator(ddl: str) -> None:
    assert "FOREIGN KEY(event_id,event_received_at)" in ddl
    assert "FOREIGN KEY(alert_id,event_received_at)" in ddl
    assert "FOREIGN KEY(last_event_id,last_event_received_at)" in ddl
    assert "REFERENCES public.alerts(id) ON DELETE RESTRICT" in ddl
    assert "invalidation_reason TEXT" in ddl
    assert "row_version BIGINT NOT NULL" in ddl


def test_no_retention_job_in_bootstrap(ddl: str) -> None:
    active = "\n".join(line for line in ddl.splitlines() if not line.lstrip().startswith("--"))
    assert "add_retention_policy" not in active
    assert "add_compression_policy" not in active


def test_upgrade_quarantines_legacy_fallback() -> None:
    upgrade = UPGRADE.read_text(encoding="utf-8")
    verify = UPGRADE_VERIFY.read_text(encoding="utf-8")
    assert "COALESCE(normalization_status,'success')" not in upgrade
    assert "unclassified legacy normalization: reconcile before upgrade" in upgrade
    assert "WHEN parse_status='fallback' THEN NULL" in upgrade
    assert "WHEN parse_status='fallback' THEN 'partial'" in upgrade
    assert "WHEN parse_status='fallback' AND correlation_status='pending' THEN 'skipped'" in upgrade
    assert "fallback entered the worker queue" in verify
    assert "SELECT e.raw_payload,e.received_at,'unknown'" in upgrade
    assert "(source_metadata->>'migration'='n42-storage-v2') IS TRUE" in upgrade
    assert "reconstructed raw source was invented" in verify


def test_raw_first_and_confirmed_reuse(db: sqlite3.Connection) -> None:
    event_id, first_raw, retry_raw = (str(uuid.uuid4()) for _ in range(3))
    received_at = "2050-01-01T00:00:01Z"
    db.execute(
        "INSERT INTO raw_syslogs(raw_id,raw_payload,received_at) VALUES(?,?,?)",
        (first_raw, "original", received_at),
    )
    assert db.execute("SELECT parse_status,event_id FROM raw_syslogs").fetchone() == ("pending", None)
    _event(db, event_id, received_at)
    db.execute(
        "UPDATE raw_syslogs SET parse_status='success',event_id=?,event_received_at=? WHERE raw_id=?",
        (event_id, received_at, first_raw),
    )
    db.execute(
        "INSERT INTO raw_syslogs VALUES(?,?,?,'reused',?,?)",
        (retry_raw, "confirmed retransmission", received_at, event_id, received_at),
    )
    assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM raw_syslogs WHERE event_id=?", (event_id,)).fetchone()[0] == 2
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO raw_syslogs VALUES(?,?,?,'partial',?,?)",
            (str(uuid.uuid4()), "second creator", received_at, event_id, received_at),
        )


def test_locator_and_time_constraints(db: sqlite3.Connection) -> None:
    event_id = str(uuid.uuid4())
    _event(db, event_id, "T1")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO raw_syslogs VALUES(?,?,?,'reused',?,?)", (str(uuid.uuid4()), "x", "T2", event_id, "T2"))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO events(id,received_at,time_status,normalization_status) VALUES(?,'T3','parsed','success')",
            (str(uuid.uuid4()),),
        )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO events(id,received_at,event_time,time_status,normalization_status) "
            "VALUES(?,'T3','T2','unknown','success')",
            (event_id,),
        )
    _event(db, event_id, "T2")  # Same UUID in another chunk still requires full locator.
    assert db.execute("SELECT count(*) FROM events WHERE id=?", (event_id,)).fetchone()[0] == 2


def test_evidence_many_to_many_correction_and_restrict(db: sqlite3.Connection) -> None:
    event_ids = [str(uuid.uuid4()) for _ in range(2)]
    alert_ids = [str(uuid.uuid4()) for _ in range(2)]
    for event_id in event_ids:
        _event(db, event_id, "T1")
    for alert_id in alert_ids:
        db.execute("INSERT INTO alerts VALUES(?)", (alert_id,))
    for alert_id, event_id in (
        (alert_ids[0], event_ids[0]),
        (alert_ids[0], event_ids[1]),
        (alert_ids[1], event_ids[0]),
    ):
        db.execute(
            "INSERT INTO alert_events(incident_id,alert_id,event_received_at) VALUES(?,?,'T1')", (alert_id, event_id)
        )
    assert db.execute("SELECT count(*) FROM alert_events WHERE incident_id=?", (alert_ids[0],)).fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM alert_events WHERE alert_id=?", (event_ids[0],)).fetchone()[0] == 2
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO alert_events(incident_id,alert_id,event_received_at) VALUES(?,?,'T1')",
            (alert_ids[0], event_ids[0]),
        )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE alert_events SET evidence_active=0,invalidated_at='T2' WHERE incident_id=?", (alert_ids[0],))
    db.execute(
        "UPDATE alert_events SET evidence_active=0,invalidated_at='T2',"
        "invalidation_reason='CORRECTION' WHERE incident_id=?",
        (alert_ids[0],),
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM alerts WHERE id=?", (alert_ids[0],))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM events WHERE id=? AND received_at='T1'", (event_ids[0],))


def test_failed_evidence_batch_rolls_back(db: sqlite3.Connection) -> None:
    alert_id, event_id = str(uuid.uuid4()), str(uuid.uuid4())
    db.execute("INSERT INTO alerts VALUES(?)", (alert_id,))
    _event(db, event_id, "T1")
    db.commit()
    with pytest.raises(sqlite3.IntegrityError):
        with db:
            db.execute(
                "INSERT INTO alert_events(incident_id,alert_id,event_received_at) VALUES(?,?,'T1')",
                (alert_id, event_id),
            )
            db.execute(
                "INSERT INTO alert_events(incident_id,alert_id,event_received_at) VALUES(?,?,'T1')",
                (alert_id, event_id),
            )
    assert db.execute("SELECT count(*) FROM alert_events").fetchone()[0] == 0
