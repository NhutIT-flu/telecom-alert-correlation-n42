"""PostgreSQL/TimescaleDB integration for alert -> events -> raws drill-down.

Runs against ``N42_DATABASE_DSN`` or an ephemeral TimescaleDB container; skips
cleanly when neither is available.
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Iterator

from fastapi.testclient import TestClient
import psycopg2
import pytest

from app.main import create_app
from app.store.database import apply_init_ddl
from tests.test_events_query_timescaledb_integration import (
    COMPOSE_IMAGE,
    DDL_PATH,
    _docker,
    _docker_available,
    _find_free_port,
    _wait_for_postgres,
)

T0 = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def dsn() -> Iterator[str]:
    env_dsn = os.getenv("N42_DATABASE_DSN")
    if env_dsn:
        yield env_dsn
        return
    if not _docker_available():
        pytest.skip("Neither N42_DATABASE_DSN nor Docker is available for raw drill-down integration tests")
    port = _find_free_port()
    container = f"n42-event-raws-it-{uuid.uuid4().hex[:8]}"
    _docker(
        "run", "-d", "--rm", "--name", container,
        "-e", "POSTGRES_USER=n42", "-e", "POSTGRES_PASSWORD=n42_test_password", "-e", "POSTGRES_DB=n42",
        "-p", f"127.0.0.1:{port}:5432", COMPOSE_IMAGE,
    )  # fmt: skip
    try:
        _wait_for_postgres(container)
        value = f"postgresql://n42:n42_test_password@127.0.0.1:{port}/n42"
        with psycopg2.connect(value) as conn:
            apply_init_ddl(conn, DDL_PATH)
        yield value
    finally:
        _docker("rm", "-f", container, check=False)


def _raw(cur, raw_id, received_at, payload, metadata, status="pending", event=None):
    cur.execute(
        """INSERT INTO public.raw_syslogs(raw_id,raw_payload,received_at,ingest_source,correlation_scope,
                                          source_metadata,parse_status,event_id,event_received_at)
           VALUES(%s,%s,%s,'udp','live',%s::jsonb,%s,%s,%s)""",
        (raw_id, payload, received_at, json.dumps(metadata), status, *(event or (None, None))),
    )


def _event(cur, event_id, received_at, hostname):
    creator = str(uuid.uuid4())
    _raw(cur, creator, received_at, f"<187>{hostname} %LINK-3-UPDOWN: down", {"source_ip": "192.0.2.10"})
    cur.execute(
        """INSERT INTO public.events(id,received_at,creator_raw_id,event_time,time_status,correlation_scope,
                                     normalization_status,attributes,source_ip,hostname,facility,severity,
                                     vendor,program,mnemonic,category,message)
           VALUES(%s,%s,%s,%s,'parsed','live','success','{}'::jsonb,'192.0.2.10',%s,23,3,
                  'cisco','LINK','UPDOWN','interface_status','down')""",
        (event_id, received_at, creator, received_at - timedelta(seconds=1), hostname),
    )
    cur.execute(
        "UPDATE public.raw_syslogs SET parse_status='success',event_id=%s,event_received_at=%s WHERE raw_id=%s",
        (event_id, received_at, creator),
    )
    return creator


def _seed(conn):
    event_id, other_id, alert_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    reused_late, reused_early = str(uuid.uuid4()), str(uuid.uuid4())
    binary = b"<187>r1 \xff"
    with conn, conn.cursor() as cur:
        creator = _event(cur, event_id, T0, "r1")
        _event(cur, other_id, T0 + timedelta(seconds=1), "r2")
        locator = (event_id, T0)
        _raw(
            cur, reused_late, T0 + timedelta(seconds=2), base64.b64encode(binary).decode("ascii"),
            {"source_ip": "192.0.2.11", "payload_encoding": "base64"}, "reused", locator,
        )  # fmt: skip
        _raw(
            cur, reused_early, T0 + timedelta(seconds=1), "<187>r1 dup", {"source_ip": "192.0.2.12"}, "reused", locator
        )
        cur.execute(
            """INSERT INTO public.rules(rule_key,version,name,definition)
               VALUES('link_flap',%s,'Link flap','{}'::jsonb)""",
            (f"it-{alert_id[:8]}",),
        )
        cur.execute(
            """INSERT INTO public.alerts(id,incident_name,rule_key,rule_version,correlation_scope,group_values,
                                         hostname,root_cause_type,severity,first_seen,last_seen,event_count)
               VALUES(%s,'Link flap r1','link_flap',%s,'live','{"interface_name":"Gi0/1"}'::jsonb,
                      'r1','link_flap',3,%s,%s,1)""",
            (alert_id, f"it-{alert_id[:8]}", T0, T0),
        )
        cur.execute(
            """INSERT INTO public.alert_events(alert_id,event_id,event_received_at,correlation_scope)
               VALUES(%s,%s,%s,'live')""",
            (alert_id, event_id, T0),
        )
    return event_id, alert_id, creator, reused_early, reused_late, binary


def test_alert_events_then_event_raws_drill_down(dsn, monkeypatch):
    conn = psycopg2.connect(dsn)
    try:
        event_id, alert_id, creator, reused_early, reused_late, binary = _seed(conn)
    finally:
        conn.close()
    monkeypatch.setenv("N42_DATABASE_DSN", dsn)
    monkeypatch.setenv("N42_ENABLE_ALERT_API", "true")
    monkeypatch.setenv("N42_ENABLE_RAW_READ_API", "true")
    api = TestClient(create_app())

    events = api.get(f"/api/v1/alerts/{alert_id}/events")
    assert events.status_code == 200
    (item,) = events.json()["items"]
    assert item["event_id"] == event_id
    assert item["vendor"] == "cisco" and item["severity"] == 3 and item["source_ip"] == "192.0.2.10"
    assert item["program"] == "LINK" and item["mnemonic"] == "UPDOWN"
    assert datetime.fromisoformat(item["effective_ts"]) == T0 - timedelta(seconds=1)

    url = f"/api/v1/events/{event_id}/raws"
    received = item["event_received_at"]
    first = api.get(url, params={"received_at": received, "limit": 2})
    assert first.status_code == 200
    page = first.json()
    assert page["total"] == 3 and page["has_more"] is True
    assert [raw["raw_id"] for raw in page["items"]] == [creator, reused_early]
    assert [raw["is_creator"] for raw in page["items"]] == [True, False]
    assert page["items"][1]["source_ip"] == "192.0.2.12"

    second = api.get(url, params={"received_at": received, "limit": 2, "cursor": page["next_cursor"]}).json()
    assert second["has_more"] is False and second["next_cursor"] is None
    (last,) = second["items"]
    assert last["raw_id"] == reused_late and last["parse_status"] == "reused"
    assert last["payload_encoding"] == "base64" and last["payload_text"] == binary.decode("utf-8", errors="replace")

    missing = api.get(url, params={"received_at": (T0 + timedelta(seconds=9)).isoformat()})
    assert missing.status_code == 404
