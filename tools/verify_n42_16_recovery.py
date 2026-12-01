"""Reproduce partial bootstrap failure and recovery on a disposable TimescaleDB lab."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "timescale/timescaledb:latest-pg16@sha256:" "322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731"


def verify(output: Path, image: str = IMAGE) -> dict:
    """Create our own container only; never connect to or reset n42-db."""
    output.mkdir(parents=True, exist_ok=True)
    name = f"n42-16-recovery-{uuid.uuid4().hex[:12]}"
    transcript = []
    metadata = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "base_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "working_tree": subprocess.check_output(["git", "status", "--short"], cwd=ROOT, text=True),
        "image": image,
        "container": name,
        "case": "N42-16-DDL-RECOVERY-01",
        "result": "FAIL",
    }
    for filename in (
        "docker/init-db.sql",
        "docker/rename-n42-16-tables.sql",
        "docker/fix-n42-16-integrity.sql",
        "tools/verify_n42_16_recovery.py",
    ):
        metadata[filename + "_sha256"] = hashlib.sha256((ROOT / filename).read_bytes()).hexdigest()

    def run(args: list[str], sql: str | None = None, expected: int = 0) -> str:
        result = subprocess.run(args, input=sql, capture_output=True, text=True, encoding="utf-8", timeout=120)
        transcript.append(
            "$ "
            + " ".join(args)
            + "\n"
            + (sql or "")
            + "\n"
            + result.stdout
            + result.stderr
            + f"\nexit_code={result.returncode}\n"
        )
        if result.returncode != expected:
            raise AssertionError(f"Expected exit {expected}, got {result.returncode}: {result.stderr}")
        return result.stdout + result.stderr

    def psql(sql: str, expected: int = 0) -> str:
        return run(
            [
                "docker",
                "exec",
                "-i",
                name,
                "psql",
                "-X",
                "-U",
                "postgres",
                "-d",
                "n42_recovery",
                "-v",
                "ON_ERROR_STOP=1",
                "-v",
                "VERBOSITY=verbose",
                "-A",
                "-t",
            ],
            sql,
            expected,
        )

    created = False
    try:
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                name,
                "--network",
                "none",
                "--label",
                "n42.ticket=N42-16-recovery",
                "--tmpfs",
                "/var/lib/postgresql/data",
                "-e",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                "-e",
                "POSTGRES_DB=n42_recovery",
                image,
            ]
        )
        created = True
        for _ in range(60):
            ready = subprocess.run(
                ["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "postgres", "-d", "n42_recovery"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if ready.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("Disposable lab did not become ready")
        ddl = (ROOT / "docker/init-db.sql").read_text(encoding="utf-8")
        marker = "CREATE TABLE IF NOT EXISTS alerts ("
        assert ddl.count(marker) == 1
        # Deliberately invalid on a hypertable: unique index excludes partition key.
        broken = ddl.replace(marker, "CREATE UNIQUE INDEX n42_fault_unique_id ON events (id);\n" + marker)
        failure = psql(broken, expected=3)
        assert "cannot create a unique index" in failure and "event_timestamp" in failure
        partial = psql(
            "SELECT to_regclass('public.events') IS NOT NULL, "
            "to_regclass('public.alerts') IS NULL, "
            "to_regclass('public.alert_events') IS NULL;"
        )
        assert partial.strip() == "t|t|t", partial
        # psql autocommit leaves earlier statements committed. Recover by reapplying
        # the ORIGINAL script, not by editing or dropping existing objects/volumes.
        psql(ddl)
        metadata["database_versions"] = psql(
            "SELECT version(); SELECT extversion FROM pg_extension WHERE extname='timescaledb';"
        ).strip()
        schema_check = psql("""
SELECT count(*) FROM information_schema.tables
 WHERE table_schema='public' AND table_name IN ('events','alerts','alert_events');
SELECT hypertable_name, compression_enabled FROM timescaledb_information.hypertables
 WHERE hypertable_name='events';
SELECT pg_get_constraintdef(oid) FROM pg_constraint
 WHERE conrelid='events'::regclass AND contype='p';
SELECT count(*) FROM pg_indexes WHERE schemaname='public' AND indexname IN
 ('idx_alerts_ts_sev','idx_alerts_host_ts','idx_alerts_ts_host_sev','idx_alerts_vendor_ts',
  'idx_incidents_status_last_seen','idx_incidents_host_last_seen','idx_incidents_severity',
  'idx_incident_events_alert');
SELECT count(*) FROM timescaledb_information.jobs WHERE hypertable_name='events';
SELECT to_regclass('public.n42_fault_unique_id') IS NULL;
""")
        assert schema_check.strip().splitlines() == [
            "3",
            "events|f",
            "PRIMARY KEY (id, event_timestamp)",
            "8",
            "0",
            "t",
        ], schema_check
        # A second application verifies schema stability, including default expressions.
        dump_args = [
            "docker",
            "exec",
            name,
            "pg_dump",
            "-U",
            "postgres",
            "-d",
            "n42_recovery",
            "--schema-only",
            "--schema=public",
            "--no-owner",
            "--no-privileges",
        ]

        def normalized_dump() -> str:
            return "\n".join(line for line in run(dump_args).splitlines() if not line.startswith("\\"))

        before = normalized_dump()
        psql(ddl)
        assert normalized_dump() == before, "Schema changed after second recovery apply"
        seed = """
INSERT INTO events
 (id,event_timestamp,received_at,source_ip,hostname,facility,severity,vendor,message,raw_payload)
 VALUES ('11111111-1111-4111-8111-111111111111', '2026-11-29T01:00:00Z',
 '2026-11-29T01:00:01Z','192.0.2.10','lab-router',16,3,'cisco','T1','synthetic');
"""
        psql(seed)
        duplicate = psql(seed, expected=3)
        assert "23505" in duplicate
        invalid = psql(seed.replace("16,3,'cisco'", "16,8,'cisco'"), expected=3)
        assert "23514" in invalid
        null = psql(seed.replace("'192.0.2.10'", "NULL"), expected=3)
        assert "23502" in null
        psql(seed.replace("2026-11-29", "2026-11-30").replace("'T1'", "'T2'"))
        locator = psql("""
SELECT count(*) FROM events WHERE id='11111111-1111-4111-8111-111111111111';
SELECT count(*) FROM events WHERE id='11111111-1111-4111-8111-111111111111'
 AND event_timestamp='2026-11-29T01:00:00Z';
SELECT count(*) FROM events WHERE id='11111111-1111-4111-8111-111111111111'
 AND event_timestamp='2026-12-01T01:00:00Z';
EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM events
 WHERE id='11111111-1111-4111-8111-111111111111' AND event_timestamp='2026-11-29T01:00:00Z';
""")
        assert locator.splitlines()[:3] == ["2", "1", "0"], locator
        # On this tiny recovery fixture the planner may prefer a time index over PK.
        # Correct locator cardinality is asserted above; record the actual plan.
        assert "Index" in locator and "rows=1 loops=1" in locator, locator
        # Exercise the explicit upgrade path on the same isolated lab, with data.
        psql("""
INSERT INTO alerts (id,incident_name,rule_key,hostname,root_cause_type,severity,first_seen,last_seen)
VALUES ('22222222-2222-4222-8222-222222222222','lab alert','lab_rule','lab-router','LINK_FLAP',4,
        '2026-11-29T01:00:00Z','2026-11-30T01:00:00Z');
INSERT INTO alert_events (incident_id,alert_id,event_timestamp)
SELECT '22222222-2222-4222-8222-222222222222',id,event_timestamp FROM events;
""")

        def check_integrity() -> None:
            # Roll back accepted inserts so rename/cascade fixture counters stay fixed.
            missing_pri = psql("""
BEGIN;
INSERT INTO events
 (id,event_timestamp,received_at,source_ip,hostname,facility,severity,vendor,message,raw_payload)
SELECT '33333333-3333-4333-8333-333333333333','2026-11-30T10:00:00Z','2026-11-30T10:00:01Z',
 '192.0.2.10','lab-host',f,s,'linux','synthetic login',
 'Nov 30 10:00:00 lab-host sshd[42]: synthetic login'
FROM (VALUES (NULL::smallint,NULL::smallint)) AS pri(f,s);
SELECT facility IS NULL,severity IS NULL,raw_payload =
 'Nov 30 10:00:00 lab-host sshd[42]: synthetic login' FROM events
 WHERE id='33333333-3333-4333-8333-333333333333';
ROLLBACK;
""")
            assert missing_pri.strip().splitlines() == ["BEGIN", "INSERT 0 1", "t|t|t", "ROLLBACK"], missing_pri
            for facility, severity in (("NULL", "3"), ("16", "NULL"), ("0", "0"), ("23", "7")):
                psql(
                    "BEGIN;"
                    + seed.replace("16,3,'cisco'", f"{facility},{severity},'cisco'").replace(
                        "11111111-1111-4111-8111-111111111111", "33333333-3333-4333-8333-333333333333"
                    )
                    + "ROLLBACK;"
                )
            for facility, severity in (("-1", "NULL"), ("24", "NULL"), ("NULL", "-1"), ("NULL", "8")):
                assert "23514" in psql(seed.replace("16,3,'cisco'", f"{facility},{severity},'cisco'"), expected=3)
            link = """INSERT INTO alert_events (incident_id,alert_id,event_timestamp)
VALUES ('22222222-2222-4222-8222-222222222222',
        '11111111-1111-4111-8111-111111111111','2026-12-01T01:00:00Z');"""
            # Existing id with wrong timestamp and absent id must both be rejected.
            assert "23503" in psql(link, expected=3)
            assert "23503" in psql(
                link.replace("11111111-1111-4111-8111-111111111111", "44444444-4444-4444-8444-444444444444").replace(
                    "2026-12-01", "2026-11-29"
                ),
                expected=3,
            )
            assert "23503" in psql("DELETE FROM events WHERE event_timestamp='2026-11-29T01:00:00Z';", expected=3)
            assert "23503" in psql(
                "UPDATE events SET id='44444444-4444-4444-8444-444444444444' "
                "WHERE event_timestamp='2026-11-29T01:00:00Z';",
                expected=3,
            )

        check_integrity()
        identity_query = "SELECT '{event}'::regclass::oid, '{alert}'::regclass::oid, '{link}'::regclass::oid;"
        identities = psql(identity_query.format(event="events", alert="alerts", link="alert_events"))
        # Reconstruct the old names only in our disposable fixture, preserving OIDs/data.
        psql("""
BEGIN;
ALTER TABLE alert_events DROP CONSTRAINT fk_alert_events_event;
ALTER TABLE events ALTER COLUMN facility SET NOT NULL;
ALTER TABLE events ALTER COLUMN severity SET NOT NULL;
ALTER TABLE alert_events RENAME TO incident_events;
ALTER TABLE alerts RENAME TO incidents;
ALTER TABLE events RENAME TO alert_events;
COMMIT;
""")
        migration = (ROOT / "docker/rename-n42-16-tables.sql").read_text(encoding="utf-8")
        psql(migration)
        assert psql(identity_query.format(event="events", alert="alerts", link="alert_events")) == identities
        renamed = psql("""
SELECT count(*) FROM events;
SELECT count(*) FROM alerts;
SELECT count(*) FROM alert_events;
SELECT count(*) FROM timescaledb_information.hypertables WHERE hypertable_name='events';
SELECT to_regclass('public.incidents') IS NULL AND to_regclass('public.incident_events') IS NULL;
SELECT confrelid::regclass, confdeltype FROM pg_constraint
 WHERE conrelid='alert_events'::regclass AND contype='f';
""")
        assert renamed.strip().splitlines() == ["2", "1", "2", "1", "t", "alerts|c"], renamed
        before = normalized_dump()
        psql(migration)
        assert normalized_dump() == before, "Repeated rename changed schema"
        integrity_migration = (ROOT / "docker/fix-n42-16-integrity.sql").read_text(encoding="utf-8")
        # Legacy data may already contain an orphan: refuse the upgrade atomically.
        orphan = """INSERT INTO alert_events (incident_id,alert_id,event_timestamp)
VALUES ('22222222-2222-4222-8222-222222222222',
        '11111111-1111-4111-8111-111111111111','2026-12-01T01:00:00Z');"""
        psql(orphan)
        assert "23503" in psql(integrity_migration, expected=3)
        assert normalized_dump() == before, "Failed integrity upgrade did not roll back schema"
        assert psql("SELECT count(*) FROM alert_events;").strip() == "3"
        # Remove ONLY the deliberately injected fixture orphan, never real evidence.
        psql("DELETE FROM alert_events WHERE event_timestamp='2026-12-01T01:00:00Z';")
        psql(integrity_migration)
        fk = psql(
            "SELECT pg_get_constraintdef(oid),convalidated FROM pg_constraint "
            "WHERE conrelid='alert_events'::regclass AND conname='fk_alert_events_event';"
        )
        assert fk.strip() == (
            "FOREIGN KEY (alert_id, event_timestamp) REFERENCES events(id, event_timestamp) ON DELETE RESTRICT|t"
        ), fk
        check_integrity()
        assert psql(identity_query.format(event="events", alert="alerts", link="alert_events")) == identities
        before = normalized_dump()
        psql(integrity_migration)
        assert normalized_dump() == before, "Repeated integrity upgrade changed schema"
        # Mixed names must fail without silently creating/replacing another table.
        psql("ALTER TABLE alert_events RENAME TO n42_join_hold;")
        assert "Unexpected or mixed" in psql(migration, expected=3)
        assert psql("SELECT count(*) FROM n42_join_hold;").strip() == "2"
        psql("ALTER TABLE n42_join_hold RENAME TO alert_events;")
        cascade = psql("""
BEGIN;
DELETE FROM alerts;
SELECT count(*) FROM alert_events;
SELECT count(*) FROM events;
ROLLBACK;
""")
        assert cascade.strip().splitlines() == ["BEGIN", "DELETE 1", "0", "2", "ROLLBACK"], cascade
        psql(ddl)
        assert normalized_dump() == before, "Bootstrap after rename changed schema"
        metadata["result"] = "PASS"
        metadata["checks"] = [
            "partial_failure",
            "reapply_original",
            "schema_and_indexes",
            "idempotent_schema",
            "duplicate_rejected",
            "severity_rejected",
            "null_rejected",
            "locator",
            "explain",
            "rename_preserves_oids_data_hypertable_fk",
            "rename_idempotent",
            "mixed_names_rejected",
            "cascade_preserved",
            "bootstrap_after_rename",
            "missing_pri_null_and_raw_preserved_fresh_and_upgrade",
            "nullable_priority_boundaries_and_checks",
            "orphan_and_wrong_timestamp_rejected_fresh_and_upgrade",
            "referenced_event_delete_update_rejected",
            "integrity_upgrade_orphan_failure_atomic_rollback",
            "integrity_upgrade_validated_fk_and_idempotence",
        ]
    finally:
        if created:
            run(["docker", "logs", name])
            run(["docker", "rm", "-f", "-v", name])
        metadata["finished_at"] = datetime.now(timezone.utc).isoformat()
        (output / "transcript.txt").write_text(
            "\n".join(line.rstrip() for line in "\n".join(transcript).splitlines()) + "\n", encoding="utf-8"
        )
        (output / "result.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return metadata


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", default=IMAGE)
    options = parser.parse_args()
    print(json.dumps(verify(options.output, options.image), ensure_ascii=False, indent=2))
