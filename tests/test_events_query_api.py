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
from app.schemas.event_contract import EventListQuery, EventListResponse, EventView, encode_cursor
from app.store.event_read import EventReadStore, EventStoreUnavailable, _row_to_event_view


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
    """In-memory test double mimicking Storage v2 query semantics."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def list_events(
        self,
        query: EventListQuery,
        after: Optional[tuple[datetime, UUID]] = None,
    ) -> EventListResponse:
        matched = []
        for row in self.rows:
            if row["correlation_scope"] != "live":
                continue
            eff = row["event_time"] if row["event_time"] is not None else row["received_at"]
            if not (query.from_time <= eff <= query.to_time):
                continue
            if query.hostname is not None and row["hostname"] != query.hostname:
                continue
            if query.severity is not None and row["severity"] != query.severity:
                continue
            if query.vendor is not None and row["vendor"] != query.vendor:
                continue
            if after is not None and not ((eff, row["id"]) < after):
                continue
            matched.append((eff, row["id"], row))

        matched.sort(key=lambda item: (item[0], item[1]), reverse=True)
        has_more = len(matched) > query.limit
        page_items = [_row_to_event_view(item[2]) for item in matched[: query.limit]]
        next_cursor = (
            encode_cursor(page_items[-1].event_timestamp, page_items[-1].id) if has_more and page_items else None
        )
        return EventListResponse(items=page_items, next_cursor=next_cursor, has_more=has_more, total_matched=None)

    def get_event_by_locator(self, event_id: UUID, event_timestamp: datetime) -> Optional[EventView]:
        for row in self.rows:
            if row["correlation_scope"] != "live":
                continue
            eff = row["event_time"] if row["event_time"] is not None else row["received_at"]
            if row["id"] == event_id and eff == event_timestamp:
                return _row_to_event_view(row)
        return None


@pytest.fixture
def sample_rows() -> list[dict[str, Any]]:
    t_same = datetime(2026, 12, 11, 8, 10, 0, tzinfo=timezone.utc)
    t_older = datetime(2026, 12, 11, 8, 5, 0, tzinfo=timezone.utc)
    t_fallback_rec = datetime(2026, 12, 11, 8, 7, 0, tzinfo=timezone.utc)

    return [
        # Three live events sharing identical timestamp to test tie-breaker (id DESC)
        _make_db_row(
            event_id=UUID("00000000-0000-0000-0000-000000000003"),
            event_time=t_same,
            received_at=t_same + timedelta(seconds=1),
            hostname="r-core-01",
            severity=3,
            vendor="cisco",
            attributes={"vendor_severity": 3, "interface": "Gi0/0/1", "state": "DOWN"},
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
    assert [item["id"] for item in page1["items"]] == [
        "00000000-0000-0000-0000-000000000003",
        "00000000-0000-0000-0000-000000000002",
    ]
    assert page1["items"][0]["interface"] == "Gi0/0/1"
    assert page1["items"][0]["state"] == "DOWN"
    assert page1["items"][0]["vendor_severity"] == 3
    assert "raw_payload" not in page1["items"][0]

    # Page 2 continues at the 3rd event with identical timestamp (id=0001), then fallback event (0004)
    page2_resp = client.get("/api/v1/events", params={**params, "cursor": page1["next_cursor"]})
    assert page2_resp.status_code == 200
    page2 = page2_resp.json()
    assert page2["has_more"] is True
    assert [item["id"] for item in page2["items"]] == [
        "00000000-0000-0000-0000-000000000001",
        "00000000-0000-0000-0000-000000000004",
    ]
    # Verify NULL event_time fallback + nullable PRI mapping
    fallback_item = page2["items"][1]
    assert fallback_item["event_timestamp"] == "2026-12-11T08:07:00Z"
    assert fallback_item["timestamp_origin"] == "RECEIVED_FALLBACK"
    assert fallback_item["facility"] is None
    assert fallback_item["severity"] is None
    assert fallback_item["severity_label"] == "UNKNOWN"
    assert fallback_item["parse_status"] == "partial"

    # Last page
    page3_resp = client.get("/api/v1/events", params={**params, "cursor": page2["next_cursor"]})
    assert page3_resp.status_code == 200
    page3 = page3_resp.json()
    assert page3["has_more"] is False
    assert page3["next_cursor"] is None
    assert [item["id"] for item in page3["items"]] == ["00000000-0000-0000-0000-000000000005"]

    # Replay scope event (0099) must never be returned across all pages
    all_ids = [i["id"] for p in (page1, page2, page3) for i in p["items"]]
    assert "00000000-0000-0000-0000-000000000099" not in all_ids
    assert len(all_ids) == len(set(all_ids)) == 5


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
            "severity": 3,
            "vendor": "cisco",
        },
    )
    assert filtered.status_code == 200
    items = filtered.json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == "00000000-0000-0000-0000-000000000003"


def test_list_events_valid_cursor_with_changed_filter(client: TestClient) -> None:
    page1 = client.get(
        "/api/v1/events",
        params={"from": "2026-12-11T08:00:00Z", "to": "2026-12-11T09:00:00Z", "limit": 1},
    ).json()
    # Apply valid cursor together with a stricter filter: returns safe filtered/empty result
    changed = client.get(
        "/api/v1/events",
        params={
            "from": "2026-12-11T08:00:00Z",
            "to": "2026-12-11T09:00:00Z",
            "hostname": "r-core-01",
            "severity": 2,
            "cursor": page1["next_cursor"],
        },
    )
    assert changed.status_code == 200
    assert [i["id"] for i in changed.json()["items"]] == ["00000000-0000-0000-0000-000000000005"]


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


def test_get_event_by_locator(client: TestClient) -> None:
    resp = client.get(
        "/api/v1/events/00000000-0000-0000-0000-000000000004",
        params={"event_timestamp": "2026-12-11T08:07:00Z"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == "00000000-0000-0000-0000-000000000004"
    assert body["timestamp_origin"] == "RECEIVED_FALLBACK"
    assert "raw_payload" not in body

    # Replay scope event must return 404
    replay_resp = client.get(
        "/api/v1/events/00000000-0000-0000-0000-000000000099",
        params={"event_timestamp": "2026-12-11T08:10:00Z"},
    )
    assert replay_resp.status_code == 404

    # Missing or naive event_timestamp -> 422
    assert client.get("/api/v1/events/00000000-0000-0000-0000-000000000004").status_code == 422
    assert (
        client.get(
            "/api/v1/events/00000000-0000-0000-0000-000000000004",
            params={"event_timestamp": "2026-12-11T08:07:00"},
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

        def get_event_by_locator(self, event_id: UUID, event_timestamp: datetime):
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
    assert "COALESCE(e.event_time, e.received_at) >=" in sql
    assert "ORDER BY COALESCE(e.event_time, e.received_at) DESC, e.id DESC" in sql
    assert "raw_payload" not in sql
    assert params[-1] == 11

    def broken_connect(*args, **kwargs):
        raise psycopg2.OperationalError("connection refused")

    monkeypatch.setattr(psycopg2, "connect", broken_connect)
    with pytest.raises(EventStoreUnavailable):
        store.list_events(query)

