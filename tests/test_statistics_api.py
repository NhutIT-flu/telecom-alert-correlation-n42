"""Unit and API tests for Event Statistics API (N42-39, aligned with N42-41 & N42-67)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg2
import pytest

from app.api.statistics import statistics_store
from app.main import create_app
from app.schemas.statistics_contract import (
    BUCKET_SECONDS,
    SEVERITY_ORDER,
    AlertStatisticsResponse,
    StatisticsQuery,
)
from app.store.statistics_read import (
    StatisticsReadStore,
    build_statistics_response,
    resolve_event_severity,
)


def _make_event_row(
    *,
    received_at: Optional[datetime] = None,
    event_time: Optional[datetime] = None,
    correlation_scope: str = "live",
    hostname: str = "r-core-01",
    vendor: str = "cisco",
    category: str = "interface_status",
    severity: Optional[int] = 3,
    attributes: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    rec = received_at or datetime(2026, 12, 16, 8, 0, 0, tzinfo=timezone.utc)
    return {
        "id": uuid4(),
        "received_at": rec,
        "event_time": event_time,
        "effective_ts": event_time if event_time is not None else rec,
        "correlation_scope": correlation_scope,
        "hostname": hostname,
        "vendor": vendor,
        "category": category,
        "severity": severity,
        "attributes": attributes if attributes is not None else {},
    }


class InMemoryStatisticsStore:
    """In-memory test double mimicking Storage v2 `public.events` statistics semantics."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def get_event_statistics(self, query: StatisticsQuery) -> AlertStatisticsResponse:
        from_utc = query.from_time.astimezone(timezone.utc)
        to_utc = query.to_time.astimezone(timezone.utc)
        step_seconds = BUCKET_SECONDS[query.bucket]

        bucket_counts: dict[datetime, dict[str, int]] = {}
        for row in self.rows:
            if row["correlation_scope"] != "live":
                continue
            eff = row["effective_ts"].astimezone(timezone.utc)
            if eff < from_utc or eff >= to_utc:
                continue
            if query.hostname is not None and row["hostname"] != query.hostname:
                continue
            if query.vendor is not None and row["vendor"] != query.vendor:
                continue
            if query.category is not None and row["category"] != query.category:
                continue

            resolved_sev = resolve_event_severity(row.get("attributes"), row.get("severity"))
            if query.severity is not None and resolved_sev != query.severity:
                continue

            offset_seconds = int((eff - from_utc).total_seconds())
            bucket_index = offset_seconds // step_seconds
            bucket_ts = from_utc + timedelta(seconds=bucket_index * step_seconds)

            counts = bucket_counts.setdefault(bucket_ts, {sev: 0 for sev in SEVERITY_ORDER})
            counts[resolved_sev] += 1

        return build_statistics_response(query, bucket_counts)


def _client_with_rows(rows: list[dict[str, Any]]) -> TestClient:
    app = create_app()
    app.dependency_overrides[statistics_store] = lambda: InMemoryStatisticsStore(rows)
    return TestClient(app)


def test_statistics_success_with_empty_buckets_and_boundary() -> None:
    """Kiểm tra tổng hợp theo bucket, điền bucket rỗng và biên [from, to)."""
    base = datetime(2026, 12, 16, 8, 0, 0, tzinfo=timezone.utc)
    rows = [
        # Đúng biên from -> được tính vào bucket 08:00
        _make_event_row(event_time=base, severity=0),  # CRITICAL
        # Trong bucket 08:00, ưu tiên normalized_severity trong attributes
        _make_event_row(
            event_time=base + timedelta(minutes=4, seconds=59),
            severity=6,
            attributes={"normalized_severity": "MAJOR"},
        ),
        # Bucket 08:05 rỗng!
        # Bucket 08:10 có 2 event (1 WARNING, 1 thiếu event_time fallback received_at)
        _make_event_row(event_time=base + timedelta(minutes=11), severity=4),  # WARNING
        _make_event_row(
            event_time=None,
            received_at=base + timedelta(minutes=12),
            severity=None,
        ),  # UNKNOWN
        # Đúng biên to (08:15) -> bị loại khỏi [from, to)
        _make_event_row(event_time=base + timedelta(minutes=15), severity=1),
        # Scope khác 'live' -> bị loại
        _make_event_row(event_time=base + timedelta(minutes=2), correlation_scope="replay", severity=2),
    ]
    client = _client_with_rows(rows)

    resp = client.get(
        "/api/v1/statistics/events",
        params={
            "from": "2026-12-16T08:00:00Z",
            "to": "2026-12-16T08:15:00Z",
            "bucket": "5m",
        },
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["from"] == "2026-12-16T08:00:00Z"
    assert data["to"] == "2026-12-16T08:15:00Z"
    assert data["bucket"] == "5m"
    assert len(data["points"]) == 3

    p0, p1, p2 = data["points"]
    assert p0["timestamp"] == "2026-12-16T08:00:00Z"
    assert p0["counts"] == {"CRITICAL": 1, "MAJOR": 1, "WARNING": 0, "INFO": 0, "DEBUG": 0, "UNKNOWN": 0}
    assert p0["total"] == 2

    # Bucket rỗng 08:05
    assert p1["timestamp"] == "2026-12-16T08:05:00Z"
    assert p1["counts"] == {"CRITICAL": 0, "MAJOR": 0, "WARNING": 0, "INFO": 0, "DEBUG": 0, "UNKNOWN": 0}
    assert p1["total"] == 0

    assert p2["timestamp"] == "2026-12-16T08:10:00Z"
    assert p2["counts"] == {"CRITICAL": 0, "MAJOR": 0, "WARNING": 1, "INFO": 0, "DEBUG": 0, "UNKNOWN": 1}
    assert p2["total"] == 2

    assert data["summary"] == {
        "CRITICAL": 1,
        "MAJOR": 1,
        "WARNING": 1,
        "INFO": 0,
        "DEBUG": 0,
        "UNKNOWN": 1,
        "total": 4,
    }


def test_statistics_empty_dataset() -> None:
    """Tập dữ liệu rỗng vẫn trả về đủ bucket với total = 0."""
    client = _client_with_rows([])
    resp = client.get(
        "/api/v1/statistics/events",
        params={
            "from": "2026-12-16T08:00:00Z",
            "to": "2026-12-16T09:00:00Z",
            "bucket": "30m",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["points"]) == 2
    assert all(pt["total"] == 0 for pt in data["points"])
    assert data["summary"]["total"] == 0


def test_statistics_severity_mapping_and_fallback() -> None:
    """Kiểm tra đủ các mức độ 0-7, NULL và fallback khi normalized_severity không hợp lệ."""
    base = datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc)
    rows = [
        _make_event_row(event_time=base, severity=0),
        _make_event_row(event_time=base, severity=1),
        _make_event_row(event_time=base, severity=2),
        _make_event_row(event_time=base, severity=3),
        _make_event_row(event_time=base, severity=4),
        _make_event_row(event_time=base, severity=5),
        _make_event_row(event_time=base, severity=6),
        _make_event_row(event_time=base, severity=7),
        _make_event_row(event_time=base, severity=None),
        # normalized_severity không hợp lệ -> fallback về severity=3 (MAJOR)
        _make_event_row(event_time=base, severity=3, attributes={"normalized_severity": "INVALID"}),
    ]
    client = _client_with_rows(rows)
    resp = client.get(
        "/api/v1/statistics/events",
        params={
            "from": "2026-12-16T10:00:00Z",
            "to": "2026-12-16T11:00:00Z",
            "bucket": "1h",
        },
    )
    assert resp.status_code == 200
    summary = resp.json()["summary"]
    assert summary == {
        "CRITICAL": 3,
        "MAJOR": 2,
        "WARNING": 1,
        "INFO": 2,
        "DEBUG": 1,
        "UNKNOWN": 1,
        "total": 10,
    }


def test_statistics_optional_filters_and_timezone_offset() -> None:
    """Kiểm tra lọc tùy chọn hostname, vendor, category, severity và quy đổi múi giờ về UTC."""
    base = datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc)
    rows = [
        _make_event_row(
            event_time=base + timedelta(minutes=10),
            hostname="sw-01",
            vendor="cisco",
            category="link",
            severity=2,
        ),
        _make_event_row(
            event_time=base + timedelta(minutes=15),
            hostname="sw-02",
            vendor="cisco",
            category="link",
            severity=2,
        ),
        _make_event_row(
            event_time=base + timedelta(minutes=20),
            hostname="sw-01",
            vendor="juniper",
            category="bgp",
            severity=3,
        ),
    ]
    client = _client_with_rows(rows)

    # 17:00+07:00 == 10:00Z; 18:00+07:00 == 11:00Z
    resp = client.get(
        "/api/v1/statistics/events",
        params={
            "from": "2026-12-16T17:00:00+07:00",
            "to": "2026-12-16T18:00:00+07:00",
            "bucket": "1h",
            "hostname": "sw-01",
            "vendor": "cisco",
            "category": "link",
            "severity": "CRITICAL",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["from"] == "2026-12-16T10:00:00Z"
    assert data["to"] == "2026-12-16T11:00:00Z"
    assert data["summary"]["total"] == 1
    assert data["summary"]["CRITICAL"] == 1


@pytest.mark.parametrize(
    "params",
    [
        # from == to
        {"from": "2026-12-16T08:00:00Z", "to": "2026-12-16T08:00:00Z", "bucket": "5m"},
        # from > to
        {"from": "2026-12-16T09:00:00Z", "to": "2026-12-16T08:00:00Z", "bucket": "5m"},
        # Naive datetime (thiếu múi giờ)
        {"from": "2026-12-16T08:00:00", "to": "2026-12-16T09:00:00Z", "bucket": "5m"},
        # Bucket không hợp lệ
        {"from": "2026-12-16T08:00:00Z", "to": "2026-12-16T09:00:00Z", "bucket": "2m"},
        # Vượt quá 1000 bucket (1001 phút với bucket=1m)
        {"from": "2026-12-16T00:00:00Z", "to": "2026-12-16T16:41:00Z", "bucket": "1m"},
        # Optional filter rỗng / khoảng trắng
        {"from": "2026-12-16T08:00:00Z", "to": "2026-12-16T09:00:00Z", "bucket": "5m", "hostname": "   "},
        {"from": "2026-12-16T08:00:00Z", "to": "2026-12-16T09:00:00Z", "bucket": "5m", "vendor": ""},
        {"from": "2026-12-16T08:00:00Z", "to": "2026-12-16T09:00:00Z", "bucket": "5m", "category": " "},
        # Severity không hợp lệ
        {"from": "2026-12-16T08:00:00Z", "to": "2026-12-16T09:00:00Z", "bucket": "5m", "severity": "ERROR"},
    ],
)
def test_statistics_validation_errors_return_422(params: dict[str, str]) -> None:
    """Đầu vào sai hợp đồng phải trả HTTP 422."""
    client = _client_with_rows([])
    resp = client.get("/api/v1/statistics/events", params=params)
    assert resp.status_code == 422


def test_statistics_missing_dsn_returns_503(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chưa cấu hình DB DSN phải trả HTTP 503 EVENT_STORE_UNAVAILABLE."""
    monkeypatch.delenv("N42_DATABASE_DSN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    app = create_app()
    client = TestClient(app)
    resp = client.get(
        "/api/v1/statistics/events",
        params={
            "from": "2026-12-16T08:00:00Z",
            "to": "2026-12-16T09:00:00Z",
            "bucket": "5m",
        },
    )
    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "EVENT_STORE_UNAVAILABLE"


def test_statistics_db_error_returns_503(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lỗi kết nối/truy vấn DB phải công bố HTTP 503 thay vì trả số liệu giả."""

    def _fail_connect(*args: Any, **kwargs: Any) -> None:
        raise psycopg2.OperationalError("connection refused")

    monkeypatch.setattr("app.store.statistics_read.psycopg2.connect", _fail_connect)
    app = create_app()
    app.dependency_overrides[statistics_store] = lambda: StatisticsReadStore(
        "postgresql://user:pass@localhost:5432/n42"
    )
    client = TestClient(app)
    resp = client.get(
        "/api/v1/statistics/events",
        params={
            "from": "2026-12-16T08:00:00Z",
            "to": "2026-12-16T09:00:00Z",
            "bucket": "5m",
        },
    )
    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "EVENT_STORE_UNAVAILABLE"


def test_statistics_sql_builder_uses_live_scope_and_filters() -> None:
    """Xác nhận SQL builder lọc correlation_scope='live', [from, to) trên effective_ts và các filter."""
    store = StatisticsReadStore("postgresql://user:pass@localhost:5432/n42")
    query = StatisticsQuery.model_validate(
        {
            "from": "2026-12-16T08:00:00Z",
            "to": "2026-12-16T09:00:00Z",
            "bucket": "15m",
            "hostname": "r-core-01",
            "vendor": "cisco",
            "category": "link",
            "severity": "CRITICAL",
        }
    )
    sql, params = store._build_statistics_query(query)
    assert "e.correlation_scope = 'live'" in sql
    assert "e.effective_ts >= %s" in sql
    assert "e.effective_ts < %s" in sql
    assert "date_bin(make_interval(secs => %s), e.effective_ts, %s)" in sql
    assert "e.hostname = %s" in sql
    assert "e.vendor = %s" in sql
    assert "e.category = %s" in sql
    assert "WHERE sev = %s" in sql
    assert params[0] == 900
    assert params[4:] == ("r-core-01", "cisco", "link", "CRITICAL")


def test_statistics_near_datetime_max_does_not_overflow() -> None:
    """Khoảng thời gian hợp lệ sát datetime.max không được phát sinh OverflowError khi tạo bucket."""
    from_ts = datetime(9999, 12, 31, 23, 55, 0, tzinfo=timezone.utc)
    to_ts = datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)
    rows = [
        _make_event_row(event_time=from_ts + timedelta(seconds=30), severity=2),
    ]
    client = _client_with_rows(rows)

    resp = client.get(
        "/api/v1/statistics/events",
        params={
            "from": from_ts.isoformat(),
            "to": to_ts.isoformat(),
            "bucket": "5m",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["points"]) == 1
    assert data["points"][0]["timestamp"] == "9999-12-31T23:55:00Z"
    assert data["points"][0]["total"] == 1
    assert data["summary"]["total"] == 1
    assert data["summary"]["CRITICAL"] == 1


def test_statistics_near_datetime_max_multiple_buckets_does_not_overflow() -> None:
    """Nhiều bucket sát giới hạn datetime.max (bucket=1m) vẫn tạo đủ bucket mà không tràn."""
    from_ts = datetime(9999, 12, 31, 23, 57, 0, tzinfo=timezone.utc)
    to_ts = datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)
    client = _client_with_rows([])

    resp = client.get(
        "/api/v1/statistics/events",
        params={
            "from": from_ts.isoformat(),
            "to": to_ts.isoformat(),
            "bucket": "1m",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert [pt["timestamp"] for pt in data["points"]] == [
        "9999-12-31T23:57:00Z",
        "9999-12-31T23:58:00Z",
        "9999-12-31T23:59:00Z",
    ]
    assert data["summary"]["total"] == 0
