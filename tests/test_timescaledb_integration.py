"""Run the Storage v2 contracts against the TimescaleDB image used by Compose."""

from __future__ import annotations

import re
import subprocess
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DDL_DIR = ROOT / "docker" / "migrations"
SCHEMA = DDL_DIR / "20261201_n42_storage_v2_fresh.sql"
IMAGE = re.search(
    r"^\s+image: (timescale/timescaledb:\S+)$",
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8"),
    re.MULTILINE,
)[1]


def docker(*args, check=True):
    return subprocess.run(["docker", *args], check=check, capture_output=True, text=True, encoding="utf-8", timeout=120)


def docker_available():
    try:
        return docker("info", "--format", "{{.ServerVersion}}", check=False).returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


pytestmark = pytest.mark.skipif(not docker_available(), reason="Requires Docker Engine")


def psql(container, *args):
    result = docker(
        "exec", container, "psql", "-X", "-U", "n42", "-d", "n42", "-v", "ON_ERROR_STOP=1", "-At", *args, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def wait_for_postgres(container):
    deadline = time.monotonic() + 50
    while time.monotonic() < deadline:
        ready = docker("exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "n42", "-d", "n42", check=False)
        if ready.returncode == 0:
            return
        if docker("inspect", "-f", "{{.State.Status}}", container).stdout.strip() == "exited":
            break
        time.sleep(0.5)
    logs = docker("logs", container, check=False)
    pytest.fail(logs.stdout + logs.stderr)


@pytest.fixture
def start_database():
    names = []

    def start(schema_override=None):
        name = f"n42-storage-test-{uuid.uuid4().hex[:12]}"
        mounts = {
            ROOT / "docker" / "init-db.sql": "/docker-entrypoint-initdb.d/10-init-n42.sql",
            ROOT / "docker" / "init-sonar-db.sql": "/docker-entrypoint-initdb.d/20-init-sonar.sql",
        }
        if schema_override is None:
            mounts[DDL_DIR] = "/opt/n42/migrations"
            mounts[ROOT / "docker" / "default-rules.sql"] = "/opt/n42/default-rules.sql"
        else:
            # pytest's temporary directory can be mode 0700 on Linux.
            mounts[schema_override] = f"/opt/n42/migrations/{SCHEMA.name}"
        mount_args = []
        for source, target in mounts.items():
            mount_args.extend(("--mount", f"type=bind,source={source},target={target},readonly"))
        docker(
            "run",
            "-d",
            "--name",
            name,
            "--network",
            "none",
            "-e",
            "POSTGRES_DB=n42",
            "-e",
            "POSTGRES_USER=n42",
            "-e",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            *mount_args,
            IMAGE,
        )
        names.append(name)
        return name

    yield start
    for name in names:
        docker("rm", "-f", "-v", name, check=False)


def test_compose_bootstrap_and_storage_integrity(start_database):
    container = start_database()
    wait_for_postgres(container)
    assert psql(container, "-c", "SELECT datname FROM pg_database WHERE datname='sonarqube'") == "sonarqube"
    assert (
        psql(
            container,
            "-c",
            "SELECT column_name FROM timescaledb_information.dimensions WHERE hypertable_name='events'",
        )
        == "received_at"
    )
    assert (
        psql(
            container,
            "-c",
            "SELECT count(*) FROM timescaledb_information.jobs WHERE hypertable_name='events'",
        )
        == "0"
    )
    assert psql(container, "-f", "/opt/n42/migrations/20261201_n42_storage_v2_verify.sql").endswith("ROLLBACK")


def test_commit_and_restart_preserve_event_locator(start_database):
    container = start_database()
    wait_for_postgres(container)
    psql(container, "-f", "/opt/n42/migrations/20261201_n42_storage_v2_commit_verify.sql")
    query = "SELECT id,received_at FROM public.events ORDER BY received_at,id"
    before = psql(container, "-c", query)
    assert len(before.splitlines()) == 1
    docker("restart", container)
    wait_for_postgres(container)
    assert psql(container, "-c", query) == before
    assert psql(container, "-c", "SELECT event_count FROM public.alerts") == "1"


def test_compose_bootstrap_rolls_back_business_ddl_on_error(start_database, tmp_path):
    # Stage an invalid statement after every business object has been declared.
    broken = SCHEMA.read_text(encoding="utf-8")
    assert broken.rstrip().endswith("COMMIT;")
    broken = broken.rstrip().removesuffix("COMMIT;") + "\nCREATE TABLE public.events(id UUID);\nCOMMIT;\n"
    fixture = tmp_path / SCHEMA.name
    fixture.write_text("\\set VERBOSITY verbose\n" + broken, encoding="utf-8")
    fixture.chmod(0o644)
    container = start_database(schema_override=fixture)
    assert docker("wait", container).stdout.strip() != "0"
    log = docker("logs", container).stderr
    assert '42P07: relation "events" already exists' in log, log
    # PostgreSQL's initialized volume skips entrypoint scripts on restart.
    docker("start", container)
    wait_for_postgres(container)
    assert (
        psql(
            container,
            "-c",
            "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'",
        )
        == "0"
    )


def test_python_ddl_runner_applies_and_rolls_back_storage_schema(tmp_path):
    psycopg2 = pytest.importorskip("psycopg2")
    postgres = pytest.importorskip("testcontainers.postgres")
    from app.store.database import apply_init_ddl

    with postgres.PostgresContainer(IMAGE, dbname="n42", username="n42", password=uuid.uuid4().hex) as database:
        connection = psycopg2.connect(database.get_connection_url().replace("+psycopg2", ""))
        try:
            invalid = tmp_path / "invalid.sql"
            invalid.write_text(
                "BEGIN;\nCREATE TABLE rollback_probe(id integer);\n"
                "CREATE TABLE rollback_probe(id integer);\nCOMMIT;\n",
                encoding="utf-8",
            )
            with pytest.raises(psycopg2.errors.DuplicateTable):
                apply_init_ddl(connection, invalid)
            with connection.cursor() as cursor:
                cursor.execute("SELECT to_regclass('public.rollback_probe')")
                assert cursor.fetchone() == (None,)
            assert apply_init_ddl(connection) == 1
            with connection.cursor() as cursor:
                cursor.execute("SELECT proname FROM pg_proc WHERE proname='n42_check_alert_event_count'")
                assert cursor.fetchone() == ("n42_check_alert_event_count",)
        finally:
            connection.close()
