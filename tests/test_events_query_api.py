"""Unit and API tests for Event Query API (N42-67, N42-62 contract v1.0.0)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg2
import pytest

from app.api.events import event_store
from app.main import create_app
from app.schemas.event_contract import EventListQuery, EventListResponse, EventView
from app.store.event_read import (
    AmbiguousEventLocatorError,
    EventKeysetCursor,
    EventReadStore,
    EventStoreUnavailable,
    _row_to_event_view,
    compute_filter_hash,
    encode_event_cursor,
)


def _make_db_row(
    *,
    event_id: Optional[UUID] = None,
    received_at: Optional[datetime] = None,
    event_time: Optional[datetime] = None,
    time_status: str = "parsed",
    normalization_status: str = "success",
    correlation_scope: str = "live",
    source_ip: str = "192.0.2.10",
    hostname: str = "r-core-01",
    facility: Optional[int] = 23,
    severity: Optional[int] = 3,
    vendor: str = "cisco",
    program: Optional[str] = "LINK",
    mnemonic: Optional[str] = "UPDOWN",
    category: str = "interface_status",
    message: str = "Interface GigabitEthernet0/0/1, changed state to down",
    attributes: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    rec = received_at or datetime(2026, 12, 11, 8, 0, 0, tzinfo=timezone.utc)
    return {
        "id": event_id or uuid4(),
        "received_at": rec,
        "event_time": event_time,
        "effective_ts": event_time if event_time is not None else rec,
        "time_status": time_status,
        "normalization_status": normalization_status,
        "correlation_scope": correlation_scope,
        "source_ip": source_ip,
        "hostname": hostname,
        "facility": facility,
        "severity": severity,
        "vendor": vendor,
        "program": program,
        "mnemonic": mnemonic,
        "category": category,
        "message": message,
        "attributes": attributes if attributes is not None else {},
    }


class InMemoryEventReadStore:
    """In-memory test double mimicking Storage v2 query semantics (PK (id, received_at))."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def list_events(
        self,
        query: EventListQuery,
        after: Optional[EventKeysetCursor] = None,
    ) -> EventListResponse:
        matched = []
        for row in self.rows:
            if row["correlation_scope"] != "live":
                continue
            eff = row["event_time"] if row["event_time"] is not None else row["received_at"]
            rec = row["received_at"]
            if not (query.from_time <= eff <= query.to_time):
                continue
            if query.hostname is not None and row["hostname"] != query.hostname:
                continue
            if query.severity is not None and row["severity"] != query.severity:
                continue
            if query.vendor is not None and row["vendor"] != query.vendor:
                continue
            if after is not None and not (
                (eff, rec, row["id"]) < (after.effective_ts, after.received_at, after.event_id)
            ):
                continue
            matched.append((eff, rec, row["id"], row))

        matched.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        has_more = len(matched) > query.limit
        page_items = [_row_to_event_view(item[3]) for item in matched[: query.limit]]
        filter_hash = compute_filter_hash(query)
        next_cursor = (
            encode_event_cursor(
                page_items[-1].event_timestamp,
                page_items[-1].received_at,
                page_items[-1].id,
                filter_hash,
            )
            if has_more and page_items
            else None
        )
        return EventListResponse(items=page_items, next_cursor=next_cursor, has_more=has_more, total_matched=None)

    def get_event_by_locator(
        self,
        event_id: UUID,
        event_timestamp: datetime,
        received_at: Optional[datetime] = None,
    ) -> Optional[EventView]:
        matches = []
        for row in self.rows:
            if row["correlation_scope"] != "live":
                continue
            eff = row["event_time"] if row["event_time"] is not None else row["received_at"]
            if row["id"] == event_id and eff == event_timestamp:
                if received_at is not None and row["received_at"] != received_at:
                    continue
                matches.append(row)
        if received_at is None and len(matches) > 1:
            raise AmbiguousEventLocatorError("Multiple events share (id, event_timestamp); provide received_at")
        return _row_to_event_view(matches[0]) if matches else None


@pytest.fixture
def sample_rows() -> list[dict[str, Any]]:
    t_same = datetime(2026, 12, 11, 8, 10, 0, tzinfo=timezone.utc)
    t_older = datetime(2026, 12, 11, 8, 5, 0, tzinfo=timezone.utc)
    t_fallback_rec = datetime(2026, 12, 11, 8, 7, 0, tzinfo=timezone.utc)
    shared_id = UUID("00000000-0000-0000-0000-000000000003")

    return [
        # Two rows sharing BOTH id and event_time, differing only in received_at (allowed by PK (id, received_at))
        _make_db_row(
            event_id=shared_id,
            event_time=t_same,
            received_at=t_same + timedelta(seconds=5),
            hostname="r-core-01",
            severity=3,
            vendor="cisco",
            message="Duplicate ID newer received_at",
            attributes={"vendor_severity": 3, "interface": "Gi0/0/1", "state": "DOWN"},
        ),
        _make_db_row(
            event_id=shared_id,
            event_time=t_same,
            received_at=t_same + timedelta(seconds=1),
            hostname="r-core-01",
            severity=3,
            vendor="cisco",
            message="Duplicate ID older received_at",
            attributes={"vendor_severity": 3, "interface": "Gi0/0/1", "state": "UP"},
        ),
        _make_db_row(
            event_id=UUID("00000000-0000-0000-0000-000000000002"),
            event_time=t_same,
            received_at=t_same + timedelta(seconds=2),
            hostname="r-core-01",
            severity=4,
            vendor="cisco",
        ),
        _make_db_row(
            event_id=UUID("00000000-0000-0000-0000-000000000001"),
            event_time=t_same,
            received_at=t_same + timedelta(seconds=3),
            hostname="sw-edge-02",
            severity=6,
            vendor="huawei",
        ),
        # Live event with NULL event_time -> fallback to received_at
        _make_db_row(
            event_id=UUID("00000000-0000-0000-0000-000000000004"),
            event_time=None,
            received_at=t_fallback_rec,
            time_status="unknown",
            normalization_status="partial",
            facility=None,
            severity=None,
            hostname="linux-01",
            vendor="linux",
        ),
        # Older live event
        _make_db_row(
            event_id=UUID("00000000-0000-0000-0000-000000000005"),
            event_time=t_older,
            received_at=t_older + timedelta(seconds=1),
            hostname="r-core-01",
            severity=2,
            vendor="cisco",
        ),
        # Replay scope event — must NEVER appear in API results
        _make_db_row(
            event_id=UUID("00000000-0000-0000-0000-000000000099"),
            event_time=t_same,
            received_at=t_same,
            correlation_scope="replay:batch-001",
            hostname="r-core-01",
            severity=0,
            vendor="cisco",
        ),
    ]


@pytest.fixture
def client(sample_rows: list[dict[str, Any]]):
    app = create_app()
    store = InMemoryEventReadStore(sample_rows)
    app.dependency_overrides[event_store] = lambda: store
    yield TestClient(app)
    app.dependency_overrides.pop(event_store, None)


def test_list_events_pagination_tie_breaker_and_no_raw_payload(client: TestClient) -> None:
    params = {
        "from": "2026-12-11T08:00:00Z",
        "to": "2026-12-11T09:00:00Z",
        "limit": 2,
    }
    page1_resp = client.get("/api/v1/events", params=params)
    assert page1_resp.status_code == 200
    page1 = page1_resp.json()
    assert page1["has_more"] is True
    assert page1["next_cursor"] is not None
    # Ordered by (effective_ts DESC, received_at DESC, id DESC) ->
    # 1st: shared_id (rec +5s), 2nd: id=0001 (rec +3s), 3rd: id=0002 (rec +2s), 4th: shared_id (rec +1s)
    assert [(item["id"], item["received_at"]) for item in page1["items"]] == [
        ("00000000-0000-0000-0000-000000000003", "2026-12-11T08:10:05Z"),
        ("00000000-0000-0000-0000-000000000001", "2026-12-11T08:10:03Z"),
    ]
    assert page1["items"][0]["interface"] == "Gi0/0/1"
    assert page1["items"][0]["state"] == "DOWN"
    assert page1["items"][0]["vendor_severity"] == 3
    assert "raw_payload" not in page1["items"][0]

    page2_resp = client.get("/api/v1/events", params={**params, "cursor": page1["next_cursor"]})
    assert page2_resp.status_code == 200
    page2 = page2_resp.json()
    assert page2["has_more"] is True
    assert [(item["id"], item["received_at"]) for item in page2["items"]] == [
        ("00000000-0000-0000-0000-000000000002", "2026-12-11T08:10:02Z"),
        ("00000000-0000-0000-0000-000000000003", "2026-12-11T08:10:01Z"),
    ]
    assert page2["items"][1]["state"] == "UP"

    page3_resp = client.get("/api/v1/events", params={**params, "cursor": page2["next_cursor"]})
    assert page3_resp.status_code == 200
    page3 = page3_resp.json()
    assert page3["has_more"] is False
    assert page3["next_cursor"] is None
    assert [item["id"] for item in page3["items"]] == [
        "00000000-0000-0000-0000-000000000004",
        "00000000-0000-0000-0000-000000000005",
    ]

    # Verify NULL event_time fallback + nullable PRI mapping
    fallback_item = page3["items"][0]
    assert fallback_item["event_timestamp"] == "2026-12-11T08:07:00Z"
    assert fallback_item["timestamp_origin"] == "RECEIVED_FALLBACK"
    assert fallback_item["facility"] is None
    assert fallback_item["severity"] is None
    assert fallback_item["severity_label"] == "UNKNOWN"
    assert fallback_item["parse_status"] == "partial"

    all_keys = [(i["id"], i["received_at"]) for p in (page1, page2, page3) for i in p["items"]]
    assert all("00000000-0000-0000-0000-000000000099" != k[0] for k in all_keys)
    assert len(all_keys) == len(set(all_keys)) == 6


def test_list_events_empty_and_filters(client: TestClient) -> None:
    empty_resp = client.get(
        "/api/v1/events",
        params={"from": "2026-12-10T00:00:00Z", "to": "2026-12-10T01:00:00Z"},
    )
    assert empty_resp.status_code == 200
    assert empty_resp.json() == {"items": [], "next_cursor": None, "has_more": False, "total_matched": None}

    filtered = client.get(
        "/api/v1/events",
        params={
            "from": "2026-12-11T08:00:00Z",
            "to": "2026-12-11T09:00:00Z",
            "hostname": "r-core-01",
            "severity": 2,
            "vendor": "cisco",
        },
    )
    assert filtered.status_code == 200
    items = filtered.json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == "00000000-0000-0000-0000-000000000005"


def test_list_events_rejects_cursor_when_filters_change(client: TestClient) -> None:
    page1 = client.get(
        "/api/v1/events",
        params={"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00Z", "limit": 1},
    ).json()

    # Changing hostname, severity, vendor, or time window while reusing old cursor -> 422 CURSOR_FILTER_MISMATCH
    for mutated_params in [
        {"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00Z", "hostname": "r-core-01"},
        {"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00Z", "severity": 2},
        {"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00Z", "vendor": "cisco"},
        {"from": "2026-12-11T08:01:00Z", "to": "2026-12-11T09:00:00Z"},
    ]:
        resp = client.get("/api/v1/events", params={**mutated_params, "cursor": page1["next_cursor"]})
        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "CURSOR_FILTER_MISMATCH"


@pytest.mark.parametrize(
    "params",
    [
        {"to": "2026-12-11T09:00:00Z"},  # missing from
        {"from": "2026-12-11T08:00:00Z"},  # missing to
        {"from": "2026-12-11T08:00:00", "to": "2026-12-11T09:00:00Z"},  # naive from
        {"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00"},  # naive to
        {"from": "2026-12-11T10:00:00Z", "to": "2026-12-11T09:00:00Z"},  # from > to
        {"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00Z", "cursor": "not-base64!"},
        {"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00Z", "limit": 0},
        {"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00Z", "limit": 501},
        {"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00Z", "severity": 8},
    ],
)
def test_list_events_validation_errors(client: TestClient, params: dict[str, Any]) -> None:
    resp = client.get("/api/v1/events", params=params)
    assert resp.status_code == 422


def test_get_event_by_locator_and_disambiguation(client: TestClient) -> None:
    # Unique match without received_at succeeds
    resp = client.get(
        "/api/v1/events/00000000-0000-0000-0000-000000000004",
        params={"event_timestamp": "2026-12-11T08:07:00Z"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == "00000000-0000-0000-0000-000000000004"
    assert body["timestamp_origin"] == "RECEIVED_FALLBACK"
    assert "raw_payload" not in body

    # Ambiguous (id, event_timestamp) without received_at -> 409 Conflict
    ambig = client.get(
        "/api/v1/events/00000000-0000-0000-0000-000000000003",
        params={"event_timestamp": "2026-12-11T08:10:00Z"},
    )
    assert ambig.status_code == 409
    assert ambig.json()["detail"]["code"] == "AMBIGUOUS_EVENT_LOCATOR"

    # Disambiguated with received_at -> 200 exact row
    exact_older = client.get(
        "/api/v1/events/00000000-0000-0000-0000-000000000003",
        params={"event_timestamp": "2026-12-11T08:10:00Z", "received_at": "2026-12-11T08:10:01Z"},
    )
    assert exact_older.status_code == 200
    assert exact_older.json()["state"] == "UP"

    # Replay scope event must return 404
    replay_resp = client.get(
        "/api/v1/events/00000000-0000-0000-0000-000000000099",
        params={"event_timestamp": "2026-12-11T08:10:00Z"},
    )
    assert replay_resp.status_code == 404

    # Missing/naive event_timestamp or naive received_at -> 422
    assert client.get("/api/v1/events/00000000-0000-0000-0000-000000000004").status_code == 422
    assert (
        client.get(
            "/api/v1/events/00000000-0000-0000-0000-000000000004",
            params={"event_timestamp": "2026-12-11T08:07:00"},
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/api/v1/events/00000000-0000-0000-0000-000000000003",
            params={"event_timestamp": "2026-12-11T08:10:00Z", "received_at": "2026-12-11T08:10:01"},
        ).status_code
        == 422
    )


def test_store_unavailable_returns_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("N42_DATABASE_DSN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    app = create_app()
    no_dsn_client = TestClient(app)
    resp = no_dsn_client.get(
        "/api/v1/events",
        params={"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00Z"},
    )
    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "EVENT_STORE_UNAVAILABLE"

    class FailingStore:
        def list_events(self, query: EventListQuery, after=None):
            raise EventStoreUnavailable()

        def get_event_by_locator(self, event_id: UUID, event_timestamp: datetime, received_at=None):
            raise EventStoreUnavailable()

    app.dependency_overrides[event_store] = lambda: FailingStore()
    try:
        assert (
            no_dsn_client.get(
                "/api/v1/events/00000000-0000-0000-0000-000000000001",
                params={"event_timestamp": "2026-12-11T08:10:00Z"},
            ).status_code
            == 503
        )
    finally:
        app.dependency_overrides.pop(event_store, None)


def test_event_read_store_sql_and_psycopg2_error(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[tuple[str, tuple[Any, ...]]] = []

    class FakeCursor:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql: str, params=None):
            if params is not None:
                captured.append((sql, params))

        def fetchall(self):
            return self._rows

    class FakeConn:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def set_session(self, **kwargs):
            pass

        def cursor(self, **kwargs):
            return FakeCursor(self._rows)

        def close(self):
            pass

    monkeypatch.setattr(psycopg2, "connect", lambda *args, **kwargs: FakeConn([]))
    store = EventReadStore("postgresql://n42:test@127.0.0.1:5432/n42")
    query = EventListQuery.model_validate(
        {
            "from": "2026-12-11T08:00:00Z",
            "to": "2026-12-11T09:00:00Z",
            "hostname": "r-core-01",
            "severity": 3,
            "vendor": "cisco",
            "limit": 10,
        }
    )
    res = store.list_events(query)
    assert res.items == []
    assert len(captured) == 1
    sql, params = captured[0]
    assert "e.correlation_scope = 'live'" in sql
    assert "e.event_time >= %s AND e.event_time <= %s" in sql
    assert "e.event_time IS NULL AND e.received_at >= %s AND e.received_at <= %s" in sql
    assert "ORDER BY COALESCE(e.event_time, e.received_at) DESC, e.received_at DESC, e.id DESC" in sql
    assert "raw_payload" not in sql
    assert params[-1] == 11

    def broken_connect(*args, **kwargs):
        raise psycopg2.OperationalError("connection refused")

    monkeypatch.setattr(psycopg2, "connect", broken_connect)
    with pytest.raises(EventStoreUnavailable):
        store.list_events(query)
