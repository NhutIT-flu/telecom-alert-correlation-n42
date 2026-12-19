"""Unit, contract and ASGI tests for N42-51 SSE & REST catch-up update streams."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
import yaml

from app.api import alert_stream, event_stream
from app.api.sse import StreamSlotLimiter
from app.main import create_app
from app.models.event import Event
from app.schemas.event_contract import EventView
from app.store import alert_stream as alert_store, event_stream as event_store
from app.store.batch_writer import TimescaleBatchEventStore, map_alert_event_to_storage_v2
from app.store.event_read import EventStoreUnavailable
from app.store.event_stream import StreamCursorExpired

ROOT_DIR = Path(__file__).resolve().parents[1]
STREAM_OPENAPI_PATH = ROOT_DIR / "docs" / "openapi-stream-v1.yaml"


class _FakeRequest:
    def __init__(self, *, disconnects_after: int = 10) -> None:
        self._checks = 0
        self._disconnects_after = disconnects_after

    async def is_disconnected(self) -> bool:
        self._checks += 1
        return self._checks > self._disconnects_after


def _sample_event_view(*, hostname: str = "192.0.2.10", state: str = "DOWN") -> EventView:
    now = datetime(2026, 12, 16, 6, 0, 0, tzinfo=timezone.utc)
    event = Event(
        id=uuid4(),
        received_at=now,
        event_timestamp=now,
        source_ip="192.0.2.10",
        hostname=hostname,
        facility=None,
        severity=None,
        vendor="cisco",
        mnemonic="PKT_INFRA-LINK-3-UPDOWN",
        category="interface_status",
        message=f"Interface TenGigE0/1/0/4, changed state to {state}",
        raw_payload=f"LC/0/0/CPU0:Nov 13 02:06:45.781 : ifmgr[397]: %PKT_INFRA-LINK-3-UPDOWN : {state}",
    )
    return EventView.from_alert_event(
        event,
        vendor_severity=3,
        interface="TenGigE0/1/0/4",
        state=state,
    )


def _sample_alert(*, state_version: int = 1, workflow_status: str = "new") -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "incident_name": "Cisco Link Flap",
        "rule_key": "link_flap",
        "rule_version": "1",
        "group_values": {"device": "192.0.2.10", "interface": "TenGigE0/1/0/4"},
        "hostname": "192.0.2.10",
        "severity": 3,
        "signal_status": "active",
        "workflow_status": workflow_status,
        "state_version": state_version,
        "first_seen": "2026-12-16T06:00:00Z",
        "last_seen": "2026-12-16T06:00:10Z",
        "event_count": 5,
        "summary": "5 transitions within 60s",
        "evidence_review_required": False,
        "created_at": "2026-12-16T06:00:10Z",
        "updated_at": "2026-12-16T06:00:10Z",
    }


def test_stream_openapi_contract_structure() -> None:
    spec = yaml.safe_load(STREAM_OPENAPI_PATH.read_text(encoding="utf-8"))
    assert spec["openapi"] == "3.1.0"
    for path in ("/api/v1/events/stream", "/api/v1/events", "/api/v1/alerts/stream", "/api/v1/alerts/changes"):
        assert path in spec["paths"]
    alert_params = {p["name"] for p in spec["paths"]["/api/v1/alerts/stream"]["get"]["parameters"]}
    assert {"from", "to", "hostname", "rule_key", "signal_status", "workflow_status", "after", "Last-Event-ID"} <= (
        alert_params
    )
    events_catchup_params = {p["name"]: p for p in spec["paths"]["/api/v1/events"]["get"]["parameters"]}
    assert events_catchup_params["limit"]["schema"]["default"] == 50
    alerts_catchup_params = {p["name"]: p for p in spec["paths"]["/api/v1/alerts/changes"]["get"]["parameters"]}
    assert alerts_catchup_params["limit"]["schema"]["default"] == 100


def test_runtime_openapi_limit_defaults_match_stream_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    runtime_spec = create_app().openapi()
    expected_defaults = {"/api/v1/events": 50, "/api/v1/alerts/changes": 100}
    for route_path, expected_default in expected_defaults.items():
        params = {p["name"]: p for p in runtime_spec["paths"][route_path]["get"]["parameters"]}
        assert params["limit"]["schema"]["default"] == expected_default


def test_stream_routes_hidden_when_flags_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("N42_ENABLE_EVENT_STREAM", raising=False)
    monkeypatch.delenv("N42_ENABLE_ALERT_STREAM", raising=False)
    monkeypatch.delenv("N42_DATABASE_DSN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    app = create_app()
    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/api/v1/events/stream" not in paths
    assert "/api/v1/alerts/stream" not in paths
    assert "/api/v1/alerts/changes" not in paths
    client = TestClient(app)
    # Disabled flags must return 404 even when no database DSN is configured.
    assert client.get("/api/v1/events/stream", params={"from": "2026-12-16T00:00:00Z"}).status_code == 404
    assert client.get("/api/v1/events", params={"from": "2026-12-16T00:00:00Z", "after": "abc"}).status_code == 404
    assert client.get("/api/v1/alerts/stream").status_code == 404
    assert client.get("/api/v1/alerts/changes", params={"after": "abc"}).status_code == 404


def test_event_and_alert_cursors_are_filter_bound_and_bounded_to_bigint() -> None:
    start = datetime(2026, 12, 16, tzinfo=timezone.utc)
    ev_fh = event_store.fingerprint(start, None, "192.0.2.10", "cisco", 3)
    ev_token = event_store.encode(42, ev_fh)
    assert event_store.decode(ev_token, ev_fh) == 42
    with pytest.raises(ValueError):
        event_store.decode(ev_token, event_store.fingerprint(start, None, "192.0.2.11", "cisco", 3))
    with pytest.raises(ValueError):
        event_store.decode(event_store.encode(10**30, ev_fh), ev_fh)
    with pytest.raises(ValueError):
        event_store.decode(event_store.encode(event_store.MAX_BIGINT + 1, ev_fh), ev_fh)

    al_fh = alert_store.fingerprint(start, None, "192.0.2.10", "link_flap", "active", "new")
    al_token = alert_store.encode(9, al_fh)
    assert alert_store.decode(al_token, al_fh) == 9
    with pytest.raises(ValueError):
        alert_store.decode(
            al_token, alert_store.fingerprint(start, None, "192.0.2.10", "bgp_peer_down", "active", "new")
        )


def test_events_catch_up_contract_and_error_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    client = TestClient(create_app())

    conflict = client.get(
        "/api/v1/events",
        params={"from": "2026-12-16T00:00:00Z", "after": "a", "cursor": "b"},
    )
    assert conflict.status_code == 422
    assert conflict.json()["detail"]["code"] == "CURSOR_CONFLICT"

    missing_to = client.get("/api/v1/events", params={"from": "2026-12-16T00:00:00Z"})
    assert missing_to.status_code == 422

    start = datetime(2026, 12, 16, tzinfo=timezone.utc)
    fh = event_store.fingerprint(start, None, None, "cisco", None)
    ev = _sample_event_view()
    monkeypatch.setattr(event_store, "read", lambda *_args, **_kwargs: ([(ev, 5)], False, 7))
    ok = client.get(
        "/api/v1/events",
        params={"from": "2026-12-16T00:00:00Z", "vendor": " Cisco ", "after": event_store.encode(4, fh)},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == str(ev.id)
    assert body["next_after"] == event_store.encode(7, fh)
    assert body["has_more"] is False

    bad = client.get("/api/v1/events", params={"from": "2026-12-16T00:00:00Z", "after": "invalid-cursor"})
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "INVALID_CURSOR"


def test_event_stream_frames_order_last_event_id_and_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setattr(event_stream, "_limiter", StreamSlotLimiter())

    start = datetime(2026, 12, 16, tzinfo=timezone.utc)
    fh = event_store.fingerprint(start, None, None, None, None)
    ev1 = _sample_event_view(state="DOWN")
    ev2 = _sample_event_view(state="UP")

    calls: list[int] = []

    def fake_read(_dsn: str, **kwargs: Any):
        calls.append(kwargs["after"])
        if kwargs.get("limit") == 1:
            return ([], False, 10)
        if kwargs["after"] == 2:
            return ([(ev1, 3), (ev2, 4)], False, 4)
        return ([], False, 4)

    monkeypatch.setattr(event_store, "read", fake_read)

    async def collect() -> tuple[str, str]:
        response = await event_stream.event_stream(
            _FakeRequest(disconnects_after=2),
            from_time="2026-12-16T00:00:00Z",
            to_time=None,
            hostname=None,
            vendor=None,
            severity=None,
            after=event_store.encode(1, fh),
            last_event_id=event_store.encode(2, fh),
        )
        it = response.body_iterator
        ready_frame = await anext(it)
        data_frame = await anext(it)
        await it.aclose()
        return ready_frame, data_frame

    ready_frame, data_frame = asyncio.run(collect())
    assert calls[0] == 2  # Last-Event-ID overrides after
    assert "event: ready" in ready_frame
    assert event_store.encode(2, fh) in ready_frame
    assert f"id: {event_store.encode(4, fh)}" in data_frame
    assert "event: events" in data_frame
    payload = json.loads(data_frame.split("data: ", 1)[1])
    assert payload["count"] == 2
    assert [item["state"] for item in payload["items"]] == ["DOWN", "UP"]
    assert event_stream._limiter.active_count == 0


def test_stream_expired_oversized_and_too_many_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setenv("N42_SSE_MAX_STREAMS", "1")
    monkeypatch.setenv("N42_SSE_MAX_FRAME_BYTES", "256")
    monkeypatch.setattr(event_stream, "_limiter", StreamSlotLimiter())

    start = datetime(2026, 12, 16, tzinfo=timezone.utc)
    fh = event_store.fingerprint(start, None, None, None, None)

    def expired(*_args: Any, **_kwargs: Any):
        raise StreamCursorExpired()

    monkeypatch.setattr(event_store, "read", expired)
    client = TestClient(create_app())
    r_exp = client.get(
        "/api/v1/events/stream", params={"from": "2026-12-16T00:00:00Z", "after": event_store.encode(0, fh)}
    )
    assert r_exp.status_code == 410
    assert r_exp.json()["detail"]["code"] == "CURSOR_EXPIRED"

    # Oversized single event triggers reset frame and releases limiter slot
    ev = _sample_event_view()
    monkeypatch.setattr(
        event_store,
        "read",
        lambda *_args, **kwargs: ([], False, 1) if kwargs.get("limit") == 1 else ([(ev, 2)], False, 2),
    )

    async def run_oversized() -> str:
        response = await event_stream.event_stream(
            _FakeRequest(disconnects_after=2),
            from_time="2026-12-16T00:00:00Z",
            after=event_store.encode(1, fh),
            last_event_id=None,
        )
        it = response.body_iterator
        await anext(it)  # ready
        reset_frame = await anext(it)
        await it.aclose()
        return reset_frame

    reset_frame = asyncio.run(run_oversized())
    assert "event: reset" in reset_frame
    assert "OVERSIZED_EVENT" in reset_frame
    assert event_stream._limiter.active_count == 0

    # Concurrent slot cap returns 429
    async def check_limit() -> None:
        await event_stream._limiter.acquire()
        try:
            resp = client.get("/api/v1/events/stream", params={"from": "2026-12-16T00:00:00Z"})
            assert resp.status_code == 429
            assert resp.json()["detail"]["code"] == "TOO_MANY_STREAMS"
        finally:
            await event_stream._limiter.release()

    asyncio.run(check_limit())
    assert event_stream._limiter.active_count == 0


def test_slow_subscriber_closes_without_extra_frame_and_releases_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setenv("N42_SSE_SLOW_CLIENT_TIMEOUT_SECONDS", "0.02")
    monkeypatch.setattr(alert_stream, "_limiter", StreamSlotLimiter())

    al = _sample_alert(state_version=2, workflow_status="acknowledged")
    fh = alert_store.fingerprint(None, None, "192.0.2.10", "link_flap", "active", None)
    monkeypatch.setattr(
        alert_store,
        "read",
        lambda *_args, **kwargs: ([], False, 5) if kwargs.get("limit") == 1 else ([(al, 6)], False, 6),
    )

    async def run_slow() -> tuple[str, str, bool]:
        response = await alert_stream.alert_stream(
            _FakeRequest(disconnects_after=3),
            hostname="192.0.2.10",
            rule_key="link_flap",
            signal_status="active",
            after=alert_store.encode(5, fh),
            last_event_id=None,
        )
        it = response.body_iterator
        ready_f = await anext(it)
        data_f = await anext(it)
        await asyncio.sleep(0.05)  # Simulate slow client stalled before reading next frame
        ended = False
        try:
            await anext(it)
        except StopAsyncIteration:
            ended = True
        await it.aclose()
        return ready_f, data_f, ended

    ready_f, data_f, ended = asyncio.run(run_slow())
    assert "event: ready" in ready_f
    assert "event: alerts" in data_f
    assert ended is True
    assert alert_stream._limiter.active_count == 0


def test_closing_unstarted_stream_does_not_leak_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setenv("N42_SSE_MAX_STREAMS", "2")
    monkeypatch.setattr(event_stream, "_limiter", StreamSlotLimiter())
    monkeypatch.setattr(event_store, "read", lambda *_args, **_kwargs: ([], False, 1))

    async def close_before_first_anext() -> None:
        for _ in range(5):
            response = await event_stream.event_stream(
                _FakeRequest(),
                from_time="2026-12-16T00:00:00Z",
            )
            assert event_stream._limiter.active_count == 1
            await response.body_iterator.aclose()
            assert event_stream._limiter.active_count == 0

    asyncio.run(close_before_first_anext())


def test_frame_size_limit_counts_full_sse_wire_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setattr(event_stream, "_limiter", StreamSlotLimiter())

    ev = _sample_event_view()
    item_only_bytes = len(json.dumps({"items": [ev.model_dump(mode="json")]}).encode("utf-8"))
    # Set budget strictly above {"items":[item]} alone, but below full SSE wire frame (id:/event:/data:/count).
    monkeypatch.setenv("N42_SSE_MAX_FRAME_BYTES", str(item_only_bytes + 5))
    start = datetime(2026, 12, 16, tzinfo=timezone.utc)
    fh = event_store.fingerprint(start, None, None, None, None)
    monkeypatch.setattr(
        event_store,
        "read",
        lambda *_args, **kwargs: ([], False, 1) if kwargs.get("limit") == 1 else ([(ev, 2)], False, 2),
    )

    async def run_check() -> str:
        response = await event_stream.event_stream(
            _FakeRequest(disconnects_after=2),
            from_time="2026-12-16T00:00:00Z",
            after=event_store.encode(1, fh),
        )
        it = response.body_iterator
        await anext(it)  # ready
        reset_f = await anext(it)
        await it.aclose()
        return reset_f

    reset_f = asyncio.run(run_check())
    assert "event: reset" in reset_f
    assert "OVERSIZED_EVENT" in reset_f
    assert event_stream._limiter.active_count == 0


def test_empty_after_bigint_overflow_and_invalid_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    client = TestClient(create_app())

    for url, params in (
        ("/api/v1/events", {"from": "2026-12-16T00:00:00Z", "after": ""}),
        ("/api/v1/events/stream", {"from": "2026-12-16T00:00:00Z", "after": ""}),
        ("/api/v1/alerts/stream", {"after": ""}),
        ("/api/v1/alerts/changes", {"after": ""}),
    ):
        resp = client.get(url, params=params)
        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "INVALID_CURSOR"

    start = datetime(2026, 12, 16, tzinfo=timezone.utc)
    ev_fh = event_store.fingerprint(start, None, None, None, None)
    overflow = client.get(
        "/api/v1/events/stream",
        params={"from": "2026-12-16T00:00:00Z", "after": event_store.encode(10**30, ev_fh)},
    )
    assert overflow.status_code == 422
    assert overflow.json()["detail"]["code"] == "INVALID_CURSOR"

    for env_name, bad_val in (
        ("N42_SSE_MAX_STREAMS", "abc"),
        ("N42_SSE_SLOW_CLIENT_TIMEOUT_SECONDS", "inf"),
        ("N42_SSE_KEEPALIVE_SECONDS", "nan"),
    ):
        with monkeypatch.context() as mp:
            mp.setenv(env_name, bad_val)
            with pytest.raises(ValueError):
                create_app()


def test_alert_stream_filters_and_catch_up_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    client = TestClient(create_app())

    bad_status = client.get("/api/v1/alerts/stream", params={"signal_status": "unknown"})
    assert bad_status.status_code == 422
    assert bad_status.json()["detail"]["code"] == "INVALID_ALERT_STATUS"

    bad_range = client.get(
        "/api/v1/alerts/changes",
        params={"after": "abc", "from": "2026-12-16T05:00:00Z", "to": "2026-12-16T05:00:00Z"},
    )
    assert bad_range.status_code == 422
    assert bad_range.json()["detail"]["code"] == "INVALID_TIME_RANGE"

    al = _sample_alert(state_version=3, workflow_status="closed")
    fh = alert_store.fingerprint(None, None, "192.0.2.10", "link_flap", "active", "closed")
    monkeypatch.setattr(alert_store, "read", lambda *_args, **_kwargs: ([(al, 8)], False, 8))

    ok = client.get(
        "/api/v1/alerts/changes",
        params={
            "after": alert_store.encode(7, fh),
            "hostname": "192.0.2.10",
            "rule_key": "link_flap",
            "signal_status": "active",
            "workflow_status": "closed",
        },
    )
    assert ok.status_code == 200
    assert ok.json() == {
        "items": [al],
        "removed": [],
        "next_after": alert_store.encode(8, fh),
        "has_more": False,
    }

    # Baseline PR #51 call without optional filters: only `after` is required
    baseline_fh = alert_store.fingerprint()
    baseline_ok = client.get(
        "/api/v1/alerts/changes",
        params={"after": alert_store.encode(7, baseline_fh)},
    )
    assert baseline_ok.status_code == 200
    assert baseline_ok.json() == {
        "items": [al],
        "removed": [],
        "next_after": alert_store.encode(8, baseline_fh),
        "has_more": False,
    }

    # Changing filter with old cursor -> 422 INVALID_CURSOR
    mismatch = client.get(
        "/api/v1/alerts/changes",
        params={"after": alert_store.encode(7, fh), "hostname": "192.0.2.99"},
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["detail"]["code"] == "INVALID_CURSOR"


def test_store_unavailable_returns_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setattr(event_stream, "_limiter", StreamSlotLimiter())
    monkeypatch.setattr(alert_stream, "_limiter", StreamSlotLimiter())

    def boom(*_args: Any, **_kwargs: Any):
        raise EventStoreUnavailable()

    monkeypatch.setattr(event_store, "read", boom)
    monkeypatch.setattr(alert_store, "read", boom)
    client = TestClient(create_app())
    assert client.get("/api/v1/events/stream", params={"from": "2026-12-16T00:00:00Z"}).status_code == 503
    assert client.get("/api/v1/alerts/stream").status_code == 503
    assert event_stream._limiter.active_count == 0
    assert alert_stream._limiter.active_count == 0


def test_batch_writer_records_outbox_only_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[tuple[Any, ...]] = []
    now = datetime(2026, 12, 16, 6, 0, 0, tzinfo=timezone.utc)
    ev = Event(
        id=uuid4(),
        received_at=now,
        event_timestamp=now,
        source_ip="192.0.2.10",
        hostname="192.0.2.10",
        facility=None,
        severity=None,
        vendor="cisco",
        message="Down",
        raw_payload="<1>Down",
    )
    item = map_alert_event_to_storage_v2(ev, ingest_source="udp", correlation_scope="live")

    class _FakeCursor:
        def __init__(self) -> None:
            self.rowcount = 1
            self._rows: list[Any] = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql: str, params: Any = None) -> None:
            if "FROM public.raw_syslogs" in sql:
                self._rows = [(str(item.raw_id), "pending", None, None)]
            else:
                self._rows = []

        def fetchall(self):
            return self._rows

        def fetchone(self):
            return self._rows[0] if self._rows else None

    class _FakeConn:
        autocommit = False

        def __init__(self) -> None:
            self._cur = _FakeCursor()

        def cursor(self):
            return self._cur

        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            pass

    monkeypatch.setattr("app.store.batch_writer.execute_values", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "app.store.event_stream.record_outbox_events", lambda _cur, locs: recorded.extend(locs) or len(locs)
    )

    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    store = TimescaleBatchEventStore()
    result = store.persist_batch(_FakeConn(), [item])
    assert result.newly_committed_events == 1
    assert recorded == [(item.event_id, item.received_at)]

    recorded.clear()
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "false")
    store.persist_batch(_FakeConn(), [item])
    assert recorded == []


def test_stream_quota_blocks_before_initial_db_query_and_releases_on_initial_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setenv("N42_SSE_MAX_STREAMS", "1")
    monkeypatch.setattr(event_stream, "_limiter", StreamSlotLimiter())
    monkeypatch.setattr(alert_stream, "_limiter", StreamSlotLimiter())

    read_calls = 0

    def tracked_read(*_args: Any, **_kwargs: Any):
        nonlocal read_calls
        read_calls += 1
        return ([], False, 1)

    monkeypatch.setattr(event_store, "read", tracked_read)
    monkeypatch.setattr(alert_store, "read", tracked_read)
    client = TestClient(create_app())

    async def verify_quota_before_db() -> None:
        await event_stream._limiter.acquire()
        await alert_stream._limiter.acquire()
        try:
            r_ev = client.get("/api/v1/events/stream", params={"from": "2026-12-16T00:00:00Z"})
            r_al = client.get("/api/v1/alerts/stream")
            assert r_ev.status_code == 429
            assert r_al.status_code == 429
            assert read_calls == 0
        finally:
            await event_stream._limiter.release()
            await alert_stream._limiter.release()

    asyncio.run(verify_quota_before_db())
    assert event_stream._limiter.active_count == 0
    assert alert_stream._limiter.active_count == 0

    def raise_expired(*_args: Any, **_kwargs: Any):
        raise StreamCursorExpired()

    monkeypatch.setattr(event_store, "read", raise_expired)
    monkeypatch.setattr(alert_store, "read", raise_expired)
    ev_fh = event_store.fingerprint(datetime(2026, 12, 16, tzinfo=timezone.utc), None, None, None, None)
    al_fh = alert_store.fingerprint(None, None, None, None, None, None)

    assert (
        client.get(
            "/api/v1/events/stream",
            params={"from": "2026-12-16T00:00:00Z", "after": event_store.encode(0, ev_fh)},
        ).status_code
        == 410
    )
    assert client.get("/api/v1/alerts/stream", params={"after": alert_store.encode(0, al_fh)}).status_code == 410
    assert event_stream._limiter.active_count == 0
    assert alert_stream._limiter.active_count == 0


def test_stream_integration_fixture_ignores_external_database_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    import tests.test_alert_update_stream_timescaledb_integration as stream_it

    monkeypatch.setenv("N42_DATABASE_DSN", "postgresql://n42_app:dummy@192.0.2.99:5432/lab")
    monkeypatch.setattr(stream_it, "_docker_available", lambda: False)

    gen = stream_it.timescaledb_dsn.__wrapped__()
    with pytest.raises(pytest.skip.Exception):
        next(gen)


def test_sse_flushes_valid_batch_items_before_oversized_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setattr(event_stream, "_limiter", StreamSlotLimiter())

    small_ev = _sample_event_view(state="DOWN")
    big_ev = _sample_event_view(state="UP").model_copy(update={"message": "X" * 500})
    start = datetime(2026, 12, 16, tzinfo=timezone.utc)
    fh = event_store.fingerprint(start, None, None, None, None)

    small_wire_len = len(
        f"id: {event_store.encode(2, fh)}\nevent: events\ndata: "
        f"{json.dumps({'items': [small_ev.model_dump(mode='json')], 'count': 1})}\n\n".encode("utf-8")
    )
    monkeypatch.setenv("N42_SSE_MAX_FRAME_BYTES", str(small_wire_len + 64))

    monkeypatch.setattr(
        event_store,
        "read",
        lambda *_args, **kwargs: (
            ([], False, 1) if kwargs.get("limit") == 1 else ([(small_ev, 2), (big_ev, 3)], False, 3)
        ),
    )

    async def collect() -> tuple[str, str, str]:
        resp = await event_stream.event_stream(
            _FakeRequest(disconnects_after=2),
            from_time="2026-12-16T00:00:00Z",
            after=event_store.encode(1, fh),
        )
        it = resp.body_iterator
        ready_f = await anext(it)
        data_f = await anext(it)
        reset_f = await anext(it)
        await it.aclose()
        return ready_f, data_f, reset_f

    ready_f, data_f, reset_f = asyncio.run(collect())
    assert "event: ready" in ready_f
    assert "event: events" in data_f
    assert json.loads(data_f.split("data: ", 1)[1])["items"][0]["id"] == str(small_ev.id)
    assert f"id: {event_store.encode(2, fh)}" in data_f
    reset_payload = json.loads(reset_f.split("data: ", 1)[1])
    assert reset_payload == {"code": "OVERSIZED_EVENT", "after": event_store.encode(2, fh)}
    assert event_stream._limiter.active_count == 0


def test_cursor_ahead_of_watermark_expires_on_catchup_and_sse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setattr(event_stream, "_limiter", StreamSlotLimiter())
    monkeypatch.setattr(alert_stream, "_limiter", StreamSlotLimiter())

    start = datetime(2026, 12, 16, tzinfo=timezone.utc)
    ev_fh = event_store.fingerprint(start, None, None, None, None)
    al_fh = alert_store.fingerprint()

    monkeypatch.setattr(event_store, "read", lambda *_args, **_kwargs: ([], False, 5))
    monkeypatch.setattr(alert_store, "read", lambda *_args, **_kwargs: ([], False, 5))
    client = TestClient(create_app())

    for url, params in (
        ("/api/v1/events", {"from": "2026-12-16T00:00:00Z", "after": event_store.encode(9999, ev_fh)}),
        ("/api/v1/events/stream", {"from": "2026-12-16T00:00:00Z", "after": event_store.encode(9999, ev_fh)}),
        ("/api/v1/alerts/changes", {"after": alert_store.encode(9999, al_fh)}),
        ("/api/v1/alerts/stream", {"after": alert_store.encode(9999, al_fh)}),
    ):
        resp = client.get(url, params=params)
        assert resp.status_code == 410
        assert resp.json()["detail"]["code"] == "CURSOR_EXPIRED"

    assert event_stream._limiter.active_count == 0
    assert alert_stream._limiter.active_count == 0

    # Open SSE stream whose DB watermark shrinks mid-stream emits CURSOR_EXPIRED reset and closes
    monkeypatch.setattr(
        event_store,
        "read",
        lambda *_args, **kwargs: ([], False, 10) if kwargs.get("limit") == 1 else ([], False, 5),
    )

    async def collect_midstream_reset() -> tuple[str, str]:
        resp = await event_stream.event_stream(
            _FakeRequest(disconnects_after=2),
            from_time="2026-12-16T00:00:00Z",
            after=event_store.encode(10, ev_fh),
        )
        it = resp.body_iterator
        ready_f = await anext(it)
        reset_f = await anext(it)
        await it.aclose()
        return ready_f, reset_f

    _, reset_f = asyncio.run(collect_midstream_reset())
    assert json.loads(reset_f.split("data: ", 1)[1]) == {
        "code": "CURSOR_EXPIRED",
        "after": event_store.encode(5, ev_fh),
    }
    assert event_stream._limiter.active_count == 0


def test_initial_event_snapshot_emits_x_stream_cursor_and_strict_dedupe_doc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.schemas.event_contract import EventListResponse
    from app.store.event_read import EventReadStore

    contract_doc = (ROOT_DIR / "docs" / "N42-51_STREAM_CONTRACT.md").read_text(encoding="utf-8")
    assert "(id, received_at)" in contract_doc
    assert "(hoặc id)" not in contract_doc

    ev = _sample_event_view(hostname="192.0.2.10", state="DOWN")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")

    monkeypatch.setattr(
        EventReadStore,
        "list_events",
        lambda self, query, after=None: EventListResponse(items=[ev], next_cursor=None, has_more=False),
    )
    monkeypatch.setattr(
        EventReadStore,
        "list_events_with_watermark",
        lambda self, query, after=None: (EventListResponse(items=[ev], next_cursor=None, has_more=False), 42),
    )

    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "false")
    disabled_resp = TestClient(create_app()).get(
        "/api/v1/events",
        params={"from": "2026-12-16T00:00:00Z", "to": "2026-12-16T06:00:00Z"},
    )
    assert disabled_resp.status_code == 200
    assert "X-Stream-Cursor" not in disabled_resp.headers

    monkeypatch.setenv("N42_ENABLE_EVENT_STREAM", "true")
    enabled_resp = TestClient(create_app()).get(
        "/api/v1/events",
        params={
            "from": "2026-12-16T00:00:00Z",
            "to": "2026-12-16T06:00:00Z",
            "vendor": " Cisco ",
        },
    )
    assert enabled_resp.status_code == 200
    live_fh = event_store.fingerprint(
        datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc),
        None,
        None,
        "cisco",
        None,
    )
    assert event_store.decode(enabled_resp.headers["X-Stream-Cursor"], live_fh) == 42


def test_alert_stream_lease_fails_fast_on_unmigrated_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    import psycopg2

    class _FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql: str, _params: Any = None) -> None:
            if "INSERT INTO public.alert_stream_counter" in sql:
                raise psycopg2.errors.UndefinedColumn('column "enabled_until" does not exist')

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return _FakeCursor()

        def close(self) -> None:
            pass

    monkeypatch.setattr("app.store.alert_stream.psycopg2.connect", lambda *_args, **_kwargs: _FakeConn())
    with pytest.raises(RuntimeError, match="Alert stream schema missing or unmigrated"):
        alert_store.acquire_stream_lease("postgresql://dummy/n42", owner_token="owner-1")


def _apply_fe_alert_delta(
    table: dict[str, dict[str, Any]],
    versions: dict[str, int],
    items: list[dict[str, Any]],
    removed: list[dict[str, Any]],
) -> None:
    """Mô phỏng đúng quy tắc FE trong N42-51_STREAM_CONTRACT.md cho cả SSE và REST catch-up."""
    changes: list[tuple[int, str, dict[str, Any]]] = []
    for item in items:
        changes.append((int(item["state_version"]), "upsert", item))
    for entry in removed:
        changes.append((int(entry["state_version"]), "remove", entry))
    changes.sort(key=lambda row: row[0])
    for version, kind, payload in changes:
        alert_id = str(payload["id"])
        if version <= versions.get(alert_id, 0):
            continue
        versions[alert_id] = version
        if kind == "upsert":
            table[alert_id] = payload
        else:
            table.pop(alert_id, None)


def test_alert_filter_leave_emits_removed_for_sse_and_catchup_and_matches_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("N42_ENABLE_ALERT_STREAM", "true")
    monkeypatch.setenv("N42_DATABASE_DSN", "dummy")
    monkeypatch.setattr(alert_stream, "_limiter", StreamSlotLimiter())

    spec = yaml.safe_load((ROOT_DIR / "docs" / "openapi-stream-v1.yaml").read_text(encoding="utf-8"))
    assert "AlertRemoval" in spec["components"]["schemas"]
    assert "removed" in spec["components"]["schemas"]["AlertCatchUpResponse"]["required"]

    alert_a_id = str(uuid4())
    alert_b_id = str(uuid4())
    a_v1 = {
        **_sample_alert(state_version=1, workflow_status="new"),
        "id": alert_a_id,
        "signal_status": "active",
    }
    b_v1 = {
        **_sample_alert(state_version=1, workflow_status="new"),
        "id": alert_b_id,
        "signal_status": "active",
    }
    a_v2_recovered = {**a_v1, "signal_status": "recovered", "state_version": 2}
    b_v2_acked = {**b_v1, "workflow_status": "acknowledged", "state_version": 2}
    a_v3_reactivated = {**a_v1, "signal_status": "active", "state_version": 3}

    # In-memory outbox backing store using alert_store.matches_dynamic_filters (same logic as SQL store.read)
    outbox: list[tuple[int, dict[str, Any]]] = [(1, a_v1), (2, b_v1)]

    def fake_read(
        _dsn: str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        hostname: str | None = None,
        rule_key: str | None = None,
        signal_status: str | None = None,
        workflow_status: str | None = None,
        after: int = 0,
        limit: int = 100,
        check_expiry: bool = True,
    ):
        watermark = outbox[-1][0] if outbox else 0
        if check_expiry and after > watermark:
            raise StreamCursorExpired()
        matched_rows: list[tuple[alert_store.AlertStreamEntry, int]] = []
        for seq, payload in outbox:
            if seq <= after:
                continue
            if hostname is not None and payload["hostname"] != hostname:
                continue
            if rule_key is not None and payload["rule_key"] != rule_key:
                continue
            if alert_store.matches_dynamic_filters(
                payload,
                start=start,
                end=end,
                signal_status=signal_status,
                workflow_status=workflow_status,
            ):
                matched_rows.append((payload, seq))
            else:
                matched_rows.append(
                    (alert_store.AlertRemoved(id=payload["id"], state_version=payload["state_version"]), seq)
                )
        return matched_rows[:limit], len(matched_rows) > limit, watermark

    monkeypatch.setattr(alert_store, "read", fake_read)
    client = TestClient(create_app())

    # 1) active -> recovered: live SSE client & disconnected-then-reconnected client (SSE + REST catch-up)
    active_fh = alert_store.fingerprint(signal_status="active")
    live_table = {alert_a_id: a_v1, alert_b_id: b_v1}
    live_versions = {alert_a_id: 1, alert_b_id: 1}
    offline_cursor = alert_store.encode(2, active_fh)

    async def read_live_sse_after_transition() -> str:
        resp = await alert_stream.alert_stream(
            _FakeRequest(disconnects_after=2),
            signal_status="active",
            after=None,
            last_event_id=None,
        )
        it = resp.body_iterator
        ready_f = await anext(it)
        assert json.loads(ready_f.split("data: ", 1)[1]) == {"cursor": offline_cursor}
        # Transition happens while client is connected
        outbox.append((3, a_v2_recovered))
        frame = await anext(it)
        await it.aclose()
        return frame

    sse_frame = asyncio.run(read_live_sse_after_transition())
    sse_payload = json.loads(sse_frame.split("data: ", 1)[1])
    assert sse_payload == {"items": [], "count": 0, "removed": [{"id": alert_a_id, "state_version": 2}]}
    _apply_fe_alert_delta(live_table, live_versions, sse_payload["items"], sse_payload["removed"])
    assert set(live_table.keys()) == {alert_b_id}

    # Disconnected client reconnects via REST catch-up
    catchup_table = {alert_a_id: a_v1, alert_b_id: b_v1}
    catchup_versions = {alert_a_id: 1, alert_b_id: 1}
    catchup_resp = client.get(
        "/api/v1/alerts/changes",
        params={"after": offline_cursor, "signal_status": "active"},
    )
    assert catchup_resp.status_code == 200
    catchup_body = catchup_resp.json()
    assert catchup_body["items"] == []
    assert catchup_body["removed"] == [{"id": alert_a_id, "state_version": 2}]
    _apply_fe_alert_delta(catchup_table, catchup_versions, catchup_body["items"], catchup_body["removed"])
    assert set(catchup_table.keys()) == {alert_b_id}

    # 2) new -> acknowledged: live SSE & disconnected reconnect (Last-Event-ID + REST catch-up)
    new_fh = alert_store.fingerprint(workflow_status="new")
    new_offline_cursor = alert_store.encode(3, new_fh)
    outbox.append((4, b_v2_acked))

    async def read_reconnect_sse_for_ack() -> str:
        resp = await alert_stream.alert_stream(
            _FakeRequest(disconnects_after=2),
            workflow_status="new",
            after=None,
            last_event_id=new_offline_cursor,
        )
        it = resp.body_iterator
        await anext(it)  # ready
        frame = await anext(it)
        await it.aclose()
        return frame

    ack_sse_frame = asyncio.run(read_reconnect_sse_for_ack())
    ack_sse_payload = json.loads(ack_sse_frame.split("data: ", 1)[1])
    assert ack_sse_payload == {"items": [], "count": 0, "removed": [{"id": alert_b_id, "state_version": 2}]}

    new_table = {alert_a_id: a_v2_recovered, alert_b_id: b_v1}
    new_versions = {alert_a_id: 2, alert_b_id: 1}
    _apply_fe_alert_delta(new_table, new_versions, ack_sse_payload["items"], ack_sse_payload["removed"])
    assert set(new_table.keys()) == {alert_a_id}

    # 3) Multi-transition in same catch-up window: active(v1) -> recovered(v2) -> active(v3)
    outbox.append((5, a_v3_reactivated))
    multi_table = {alert_a_id: a_v1, alert_b_id: b_v1}
    multi_versions = {alert_a_id: 1, alert_b_id: 1}
    multi_resp = client.get(
        "/api/v1/alerts/changes",
        params={"after": offline_cursor, "signal_status": "active"},
    )
    assert multi_resp.status_code == 200
    multi_body = multi_resp.json()
    _apply_fe_alert_delta(multi_table, multi_versions, multi_body["items"], multi_body["removed"])
    assert set(multi_table.keys()) == {alert_a_id, alert_b_id}
    assert multi_table[alert_a_id]["state_version"] == 3
    assert alert_stream._limiter.active_count == 0
