from datetime import datetime, timedelta, timezone
import json
import socket
import time

from fastapi.testclient import TestClient
import pytest

from app.store.postgres_correlation import PostgresCorrelationStore
from app.workers.correlation_poller import CorrelationPoller
from app.workers.recovery_timer import PostgresCoverageReader
from tests.test_device_auth_channels import app_for, register, wait_for_events
from tests.test_postgres_correlation_integration import isolated_db as _isolated_db, RULE, LINK_RULE_DEFINITION


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def test_authenticated_udp_rest_noise_and_per_device_recovery_guard(isolated_db, monkeypatch):
    db = isolated_db
    definition = json.loads(LINK_RULE_DEFINITION)
    definition["recovery"][
        "quiet_seconds"
    ] = 5  # Supported rule parameter, to exercise real timers without a minute wait.
    with db, db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
            activated_at,alert_severity,definition) VALUES (%s,'interface_link_flap','1','auth lab',
            'link_flap','1',true,%s,4,%s::jsonb)""",
            (str(RULE), datetime.now(timezone.utc) - timedelta(minutes=1), json.dumps(definition)),
        )
    app = app_for(db, monkeypatch, udp=True)
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        good = register(client, "router-a")
        bad = register(client, "router-b", channels=["api", "file"], allowed_ips=[])
        now = datetime.now(timezone.utc)
        for index in range(6):
            stamp = (now + timedelta(milliseconds=index)).isoformat()
            state = "down" if index % 2 == 0 else "up"

            def line(host):
                return f"<134>{stamp} {host} %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to {state}"

            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                sender.sendto(line("router-a").encode(), ("127.0.0.1", app.state.syslog_receiver.bound_port))
            response = client.post(
                "/api/v1/events/ingest",
                json={"raw_message": line("router-b")},
                headers={"X-Device-Token": bad["device_token"]},
            )
            assert response.status_code == 201
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.bind(("127.0.0.2", 0))
            for _ in range(100):
                sender.sendto(b"not-syslog unauthorized", ("127.0.0.1", app.state.syslog_receiver.bound_port))
        wait_for_events(db, 12)
        store = PostgresCorrelationStore(db, scope="live", owner_instance_id="device-auth-test")
        store.acquire_owner()
        poller = CorrelationPoller(store, PostgresCoverageReader(db, scope="live", component="normalizer"))
        for _ in range(600):
            poller.run_once()
            with db, db.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM alerts")
                count = cursor.fetchone()[0]
            if count == 2:
                break
            time.sleep(0.01)
        assert count == 2
        with db, db.cursor() as cursor:
            cursor.execute("SELECT event_count FROM alerts ORDER BY id")
            assert cursor.fetchall() == [(6,), (6,)]
            cursor.execute("SELECT count(*) FROM raw_syslogs")
            assert cursor.fetchone()[0] == 12
        assert app.state.syslog_receiver.metrics.udp_rejected_unregistered_ip == 100
        assert client.patch("/api/v1/devices/" + bad["device_id"], json={"clock_verified": False}).status_code == 200
        stamp = datetime.now(timezone.utc).isoformat()
        response = client.post(
            "/api/v1/events/ingest",
            json={
                "raw_message": (
                    f"<134>{stamp} router-b %LINK-3-UPDOWN: " "Interface GigabitEthernet0/1, changed state to down"
                )
            },
            headers={"X-Device-Token": bad["device_token"]},
        )
        assert response.status_code == 201
        wait_for_events(db, 13)
        for _ in range(1000):
            poller.run_once()
            with db, db.cursor() as cursor:
                cursor.execute("SELECT group_values->>'device_id',signal_status FROM alerts")
                states = dict(cursor.fetchall())
            if states.get(good["device_id"]) == "recovered":
                break
            time.sleep(0.01)
        assert states[good["device_id"]] == "recovered"
        assert states[bad["device_id"]] == "active"
        health = client.get("/api/pipeline/health").json()
        assert health["state"] == "running"
        assert health["coverage_state"] == "safe"
