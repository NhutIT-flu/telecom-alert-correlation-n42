from datetime import datetime, timedelta, timezone

import pytest

from app.workers.rule_health import evaluate_health
from tests.test_postgres_correlation_integration import isolated_db as _isolated_db, seed_rule_and_event
from tests.test_worker_retry import poller


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


NOW = datetime(2026, 12, 9, tzinfo=timezone.utc)


def test_cli_rejects_empty_database_configuration(monkeypatch):
    from app.workers.correlation_poller import main

    monkeypatch.setenv("N42_DATABASE_DSN", "")
    with pytest.raises(ValueError, match="N42_DATABASE_DSN is required"):
        main()


@pytest.mark.parametrize("state", ["running", "waiting_coverage"])
def test_live_worker_and_waiting_coverage_are_healthy(state):
    result = evaluate_health(
        ("owner", "running", NOW, {"state": state, "reason": "COVERAGE_UNSAFE"}), "owner", now=NOW, max_age=120
    )
    assert result["healthy"] is True
    assert result["state"] == state


@pytest.mark.parametrize(
    "row",
    [
        None,
        ("other", "running", NOW, {"state": "running"}),
        ("owner", "failed", NOW, {"state": "running"}),
        ("owner", "stopped", NOW, {"state": "stopped"}),
        ("owner", "running", NOW - timedelta(seconds=121), {"state": "running"}),
        ("owner", "running", NOW + timedelta(seconds=1), {"state": "running"}),
    ],
)
def test_missing_stale_stopped_failed_or_other_owner_is_unhealthy(row):
    assert evaluate_health(row, "owner", now=NOW, max_age=120)["healthy"] is False


def test_heartbeat_preserves_receipt_failed_barrier_and_other_details(isolated_db):
    seed_rule_and_event(isolated_db)
    engine = poller(isolated_db)
    repo = engine.batch.repository
    repo.heartbeat("waiting_coverage", "COVERAGE_UNSAFE")
    with isolated_db.cursor() as cursor:
        cursor.execute("""UPDATE pipeline_runtime_status SET status='failed',
          details=details || '{"inflight":{"batch_id":"preserve"},"audit":{"actor":"lab"}}'::jsonb
          WHERE component='correlation'""")
    isolated_db.commit()
    repo.heartbeat("running")
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT status,details FROM pipeline_runtime_status WHERE component='correlation'")
        status, details = cursor.fetchone()
        assert status == "failed"
        assert details["inflight"] == {"batch_id": "preserve"}
        assert details["audit"] == {"actor": "lab"}
        assert details["worker"]["state"] == "running"
    isolated_db.commit()


def test_coverage_wait_heartbeat_and_clean_stop(isolated_db):
    seed_rule_and_event(isolated_db)
    engine = poller(isolated_db)

    class MissingCoverage:
        def read(self, now):
            from app.services.source_coverage import CoverageSnapshot

            return CoverageSnapshot(now, None, False, True, True, False, None, None)

    engine.coverage = MissingCoverage()
    assert engine.run_once(NOW) == 0
    assert engine.worker_state == "waiting_coverage"
    engine.batch.repository.heartbeat(engine.worker_state, engine.wait_reason)
    with isolated_db.cursor() as cursor:
        cursor.execute("""SELECT owner_instance_id,status,heartbeat_at,details->'worker',clock_timestamp()
               FROM pipeline_runtime_status WHERE component='correlation'""")
        row = cursor.fetchone()
        assert evaluate_health(row[:4], engine.store.owner_instance_id, now=row[4], max_age=120)["healthy"]
    isolated_db.commit()
    engine.request_stop()
    engine.run_forever(heartbeat_seconds=5)
    with isolated_db.cursor() as cursor:
        cursor.execute(
            "SELECT status,details->'worker'->>'state' FROM pipeline_runtime_status WHERE component='correlation'"
        )
        assert cursor.fetchone() == ("stopped", "stopped")
    isolated_db.commit()


def test_cli_starts_and_restarts_with_real_store_transactions(isolated_db, tmp_path):
    import json
    import os
    import subprocess
    import sys
    import time
    import psycopg2

    seed_rule_and_event(isolated_db)
    params = psycopg2.extensions.parse_dsn(os.environ["N42_TEST_DB_DSN"])
    params["dbname"] = isolated_db.get_dsn_parameters()["dbname"]
    environment = dict(
        os.environ,
        N42_DATABASE_DSN=psycopg2.extensions.make_dsn(**params),
        N42_COVERAGE_COMPONENT="normalizer",
        N42_CORRELATION_SCOPE="live",
        N42_RULE_HEARTBEAT_SECONDS="0.1",
        N42_CORRELATION_POLL_SECONDS="0.05",
        N42_RULE_INSTANCE_FILE=str(tmp_path / "instance"),
    )
    owners = []
    for _ in range(2):
        process = subprocess.Popen(
            [sys.executable, "-m", "app.workers.correlation_poller"],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 15
            while True:
                assert process.poll() is None, process.communicate()[1].decode()
                with isolated_db, isolated_db.cursor() as cursor:
                    cursor.execute("""SELECT owner_instance_id,details->'worker'->>'state'
                       FROM pipeline_runtime_status WHERE component='correlation'""")
                    row = cursor.fetchone()
                if row and row[1] == "waiting_coverage" and row[0] not in owners:
                    owners.append(row[0])
                    break
                assert time.monotonic() < deadline
                time.sleep(0.05)
            probe = subprocess.run(
                [sys.executable, "-m", "app.workers.rule_health"],
                env=environment,
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert probe.returncode == 0, probe.stdout
            assert json.loads(probe.stdout)["state"] == "waiting_coverage"
        finally:
            process.terminate()
            process.communicate(timeout=10)
    assert len(set(owners)) == 2
