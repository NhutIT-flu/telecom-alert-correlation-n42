from datetime import datetime, timedelta, timezone
import os
import socket
import sys
import threading
import time

from fastapi.testclient import TestClient
import pytest
from psycopg2.extensions import make_dsn, parse_dsn
import uvicorn
import psycopg2
import asyncio

from app.main import create_app
from app.pipeline.source_context import SourceContext, SourceInventory
from app.store.normalization import NormalizationStore
from app.store.postgres_correlation import PostgresCorrelationStore
from app.workers.correlation_poller import CorrelationPoller
from app.workers.recovery_timer import PostgresCoverageReader
from tests.test_postgres_correlation_integration import DEVICE, LINK_RULE_DEFINITION, RULE, isolated_db as _isolated_db


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def lab_dsn(db):
    params = parse_dsn(os.environ["N42_TEST_DB_DSN"])
    params["dbname"] = db.info.dbname
    return make_dsn(**params)


def test_udp_to_durable_events_to_link_flap_alert(isolated_db, monkeypatch):
    db = isolated_db
    now = datetime.now(timezone.utc)
    with db, db.cursor() as cursor:
        cursor.execute("INSERT INTO devices(id,hostname) VALUES (%s,'lab-sw')", (str(DEVICE),))
        cursor.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
               activated_at,alert_severity,definition) VALUES (%s,'interface_link_flap','1','lab',
               'link_flap','1',true,%s,4,%s::jsonb)""",
            (str(RULE), now - timedelta(minutes=1), LINK_RULE_DEFINITION),
        )
    context = SourceContext(
        device_id=DEVICE,
        hostname="lab-sw",
        reference="isolated-lab-clock",
        clock_margin_ms=0,
        verified_until=now + timedelta(minutes=5),
    )
    inventory = SourceInventory({("udp", "127.0.0.1"): context})
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    dsn = lab_dsn(db)
    app = create_app(normalization_store_factory=lambda: NormalizationStore(dsn), source_inventory=inventory)
    with TestClient(app) as client:
        # Actual wire input includes year/UTC: no artificial inference proof is needed.
        now = datetime.now(timezone.utc)
        for index in range(6):
            timestamp = (now + timedelta(milliseconds=index)).isoformat()
            state = "down" if index % 2 == 0 else "up"
            payload = f"<134>{timestamp} lab-sw %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to {state}"
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.sendto(payload.encode(), ("127.0.0.1", app.state.syslog_receiver.bound_port))
        for _ in range(600):
            with db, db.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM events")
                count = cursor.fetchone()[0]
            if count == 6:
                break
            time.sleep(0.01)
        assert count == 6
        store = PostgresCorrelationStore(db, scope="live", owner_instance_id="normalization-integration")
        store.acquire_owner()
        poller = CorrelationPoller(store, PostgresCoverageReader(db, scope="live", component="normalizer"))
        for _ in range(600):
            poller.run_once()
            with db, db.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM alerts")
                alert_count = cursor.fetchone()[0]
            if alert_count:
                break
            time.sleep(0.01)
        with db, db.cursor() as cursor:
            cursor.execute(
                "SELECT event_type,time_status,normalization_status,correlation_status,correlation_details FROM events"
            )
            event_states = cursor.fetchall()
            cursor.execute("SELECT status,details FROM pipeline_runtime_status WHERE component='normalizer'")
            coverage_state = cursor.fetchall()
        if alert_count != 1:
            for event_state in event_states:
                print("event outcome", event_state)
            print("coverage", coverage_state)
        assert alert_count == 1, (poller.worker_state, poller.wait_reason)
        with db, db.cursor() as cursor:
            cursor.execute("SELECT event_count FROM alerts")
            assert cursor.fetchone()[0] == 6
            cursor.execute("SELECT count(*) FROM alert_events")
            assert cursor.fetchone()[0] == 6
        assert client.get("/api/pipeline/health").json()["normalized_success"] == 6


def test_real_http_udp_and_file_smoke(isolated_db, monkeypatch):
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    from tools.smoke_normalization_pipeline import main

    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    dsn = lab_dsn(isolated_db)
    monkeypatch.setenv("N42_SMOKE_DB_DSN", dsn)
    app = create_app(normalization_store_factory=lambda: NormalizationStore(dsn))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        for _ in range(500):
            if server.started:
                break
            time.sleep(0.01)
        assert server.started
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "smoke",
                "--api",
                f"http://127.0.0.1:{port}",
                "--udp-port",
                str(app.state.syslog_receiver.bound_port),
                "--register-device",
            ],
        )
        main()
        with isolated_db, isolated_db.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM events")
            assert cursor.fetchone()[0] == 3
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()
        assert not thread.is_alive()


@pytest.mark.asyncio
async def test_lost_database_commit_reply_reconnects_without_duplicate(isolated_db):
    from app.pipeline.runtime import NormalizationRuntime
    from app.models.raw_event import RawEvent

    class LostReplyStore(NormalizationStore):
        append_lost = False
        finalize_lost = False

        def append_raw(self, *args, **kwargs):
            result = super().append_raw(*args, **kwargs)
            if not self.append_lost:
                self.append_lost = True
                raise psycopg2.OperationalError("simulated lost raw commit reply")
            return result

        def finalize(self, *args, **kwargs):
            result = super().finalize(*args, **kwargs)
            if not self.finalize_lost:
                self.finalize_lost = True
                raise psycopg2.OperationalError("simulated lost event commit reply")
            return result

    runtime = NormalizationRuntime(LostReplyStore(lab_dsn(isolated_db)), retry_base=0.001)
    await runtime.start()
    try:
        runtime.queue.put_nowait(
            RawEvent(b"<134>Dec 14 12:00:00 lab kernel: test", "127.0.0.1", datetime.now(timezone.utc), "api")
        )
        await asyncio.wait_for(runtime.queue.join(), 10)
        assert runtime.snapshot()["db_retries"] == 2
        with isolated_db, isolated_db.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM raw_syslogs")
            assert cursor.fetchone()[0] == 1
            cursor.execute("SELECT count(*) FROM events")
            assert cursor.fetchone()[0] == 1
    finally:
        await runtime.stop()
