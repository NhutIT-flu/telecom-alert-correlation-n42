"""Real API ingestion, normalizer coverage and polling; no SafeCoverage stub.

Unlike deterministic handler tests, this service integration waits for actual
background work and the source reorder watermark, with a bounded deadline.
"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
import time

from fastapi.testclient import TestClient
import psycopg2
import pytest
from psycopg2.extensions import make_dsn

from app.main import create_app
from app.schemas.device_registry import DeviceCreateRequest
from app.store.device_registry import DeviceRegistryStore
from app.store.postgres_correlation import PostgresCorrelationStore
from app.workers.correlation_poller import CorrelationPoller
from app.workers.recovery_timer import PostgresCoverageReader
from tests.test_cpu_temperature import DEFINITION
from tests.test_cpu_temperature_postgres import db as _db
from tools.cpu_temperature_rule import publish


@pytest.fixture
def db():
    yield from _db.__wrapped__()


def test_authenticated_ingest_to_real_coverage_and_worker(db, monkeypatch):
    dsn = make_dsn(os.environ["N42_TEST_DB_DSN"], dbname=db.info.dbname)
    publish(db, DEFINITION, version="1", severity=3, actor="cpu-runtime-test", reason="isolated runtime proof")
    hostname = "cpu-runtime-lab"
    _, token = DeviceRegistryStore(connection=db).create(
        DeviceCreateRequest(
            hostname=hostname,
            channels=["api"],
            vendor="cisco",
            clock_verified=True,
            timezone_name="UTC",
            clock_margin_ms=0,
            verified_until=datetime.now(timezone.utc) + timedelta(minutes=5),
        ),
        "cpu-runtime-test",
    )
    monkeypatch.setenv("N42_DATABASE_DSN", dsn)
    monkeypatch.setenv("N42_ENABLE_NORMALIZATION", "true")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_ENABLE_BATCH_WRITER", "false")
    monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
    monkeypatch.setenv("N42_ENABLE_RULE_READ_API", "true")
    monkeypatch.setenv("N42_USER_AUTH_MODE", "prototype")
    monkeypatch.delenv("N42_SOURCE_INVENTORY", raising=False)
    with closing(psycopg2.connect(dsn)) as worker_connection:
        store = PostgresCorrelationStore(worker_connection, scope="live", owner_instance_id="cpu-runtime")
        store.acquire_owner()
        engine = CorrelationPoller(
            store, PostgresCoverageReader(worker_connection, scope="live", component="normalizer")
        )
        with TestClient(create_app()) as client:
            for temperature, signal in [(85, "active"), (75, "recovered")]:
                now = datetime.now(timezone.utc)
                stamp = now.strftime("%b %d %H:%M:%S.%f")
                response = client.post(
                    "/api/v1/events/ingest",
                    headers={"X-Device-Token": token},
                    json={
                        "raw_message": (
                            f"<189>{stamp} {hostname} %N42TEMP-5-CPU_OBSERVATION: "
                            f"CPU component=RP0/CPU0 sensor=die0 temperature={temperature} C"
                        )
                    },
                )
                assert response.status_code == 201, response.text
                deadline = time.monotonic() + 20
                observed = None
                while time.monotonic() < deadline:
                    engine.run_once()
                    response = client.get("/api/v1/alerts?rule_key=cpu_high_temperature")
                    assert response.status_code == 200, response.text
                    items = response.json()["items"]
                    if items and items[0]["signal_status"] == signal:
                        observed = items[0]
                        break
                    time.sleep(0.1)
                assert observed is not None, (engine.worker_state, engine.wait_reason)
                assert observed["evidence"]["last_temperature"] == temperature
            assert observed["event_count"] == 2
            assert observed["evidence"]["high_observation_count"] == 1
            health = client.get("/api/pipeline/health")
            assert health.status_code == 200, health.text
