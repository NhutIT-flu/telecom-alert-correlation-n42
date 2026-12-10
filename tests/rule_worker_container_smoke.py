"""Manual Compose lifecycle smoke using a disposable database and container."""

import os
import subprocess
import time
from pathlib import Path
import psycopg2.extensions
from datetime import datetime, timezone
from uuid import uuid4
from tests.test_postgres_correlation_integration import isolated_db, seed_rule_and_event
from app.workers.coverage_publisher import PostgresCoveragePublisher, CoverageProof
from tests.test_postgres_correlation_integration import T0


def main():
    name = "n42-rule-smoke-" + uuid4().hex[:10]
    fixture = isolated_db.__wrapped__()
    db = next(fixture)
    created = False

    def command(*args, check=True):
        result = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8", cwd=Path(__file__).resolve().parents[1]
        )
        if check and result.returncode:
            raise RuntimeError(result.stderr[-2000:] + result.stdout[-2000:])
        return result

    def fetch(query):
        with db, db.cursor() as cursor:
            cursor.execute(query)
            return cursor.fetchall()

    def wait_for(check):
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(0.5)
        raise RuntimeError("timeout: " + command("docker", "logs", name, check=False).stderr[-2000:])

    def healthy():
        return command("docker", "exec", name, "python", "-m", "app.workers.rule_health", check=False).returncode == 0

    def publish():
        now = datetime.now(timezone.utc)
        assert PostgresCoveragePublisher(db, scope="live").publish(
            CoverageProof(now, True, False, True, 0, T0), now_utc=now
        )

    try:
        seed_rule_and_event(db)
        params = psycopg2.extensions.parse_dsn(os.environ["N42_TEST_DB_DSN"])
        params["dbname"] = db.get_dsn_parameters()["dbname"]
        params["host"] = os.environ.get("N42_DOCKER_DB_HOST", "host.docker.internal")
        os.environ["N42_RULE_DATABASE_DSN"] = psycopg2.extensions.make_dsn(**params)
        created = True
        command(
            "docker",
            "compose",
            "--profile",
            "rule",
            "run",
            "--no-deps",
            "--build",
            "-d",
            "--name",
            name,
            "-e",
            "N42_RULE_HEARTBEAT_SECONDS=0.5",
            "rule-worker",
        )
        wait_for(healthy)
        assert (
            fetch("SELECT details->'worker'->>'state' FROM pipeline_runtime_status WHERE component='correlation'")[0][0]
            == "waiting_coverage"
        )
        assert fetch("SELECT correlation_status FROM events") == [("pending",)]
        print("waiting without coverage: healthy, pending retained", flush=True)
        publish()
        wait_for(lambda: fetch("SELECT correlation_status FROM events") == [("processed",)])
        before = fetch("SELECT checkpoint_version,state_payload FROM rule_group_states")
        assert before[0][0] == 1
        command("docker", "stop", "--time", "45", name)
        assert command("docker", "inspect", "--format", "{{.State.ExitCode}}", name).stdout.strip() == "0"
        assert fetch("SELECT status FROM pipeline_runtime_status WHERE component='correlation'") == [("stopped",)]
        print("coverage -> processed; SIGTERM -> stopped, exit 0", flush=True)
        command("docker", "start", name)
        wait_for(healthy)
        assert fetch("SELECT checkpoint_version,state_payload FROM rule_group_states") == before
        seed_rule_and_event(db, number=2, seconds=5, state="DOWN")
        publish()
        wait_for(lambda: fetch("SELECT count(*) FROM events WHERE correlation_status='processed'") == [(2,)])
        assert fetch("SELECT checkpoint_version FROM rule_group_states") == [(2,)]
        print("restart -> old checkpoint retained, next event processed once", flush=True)
    finally:
        if created and name.startswith("n42-rule-smoke-"):
            command("docker", "rm", "-f", name, check=False)
        next(fixture, None)


if __name__ == "__main__":
    main()
