"""Reconcile the two committed N42-35 Cisco events with the real N42-73 HTTP API.

Set N42_73_READER_DSN and N42_73_API_BASE_URL (origin, without /api).
Optionally set N42_73_EVIDENCE_DIR to retain sanitized SQL and HTTP results.
All database access in this suite is read-only; it never seeds or deletes events.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg2
from psycopg2.extras import RealDictCursor
import pytest

from app.schemas.event_contract import SEVERITY_LABELS

EXPECTED = {
    "8a52dc80-99f1-49d4-b218-bcf055bfe49b": {
        "sample": "XR-001",
        "state": "DOWN",
        "event_time": "2026-11-13T02:06:45.781000Z",
        "raw_id": "c137e0dd-f0db-4d88-96a5-2b60865fdb94",
        "raw_bytes": 123,
        "raw_sha256": "9a465cc03693411f526940a367f9dd2aef07fc446a0980b925c751ec8afbab60",
    },
    "e34a8c01-030e-4574-a977-efe984eae166": {
        "sample": "XR-002",
        "state": "UP",
        "event_time": "2026-11-13T02:06:45.832000Z",
        "raw_id": "854d8e1d-6b52-4567-89a0-ae13add0f4fb",
        "raw_bytes": 121,
        "raw_sha256": "0d0b785e20e32640056f8d2aa6554f7cc4a806426c013da11b0af4818bfe8012",
    },
}
RECEIVED_AT = "2026-12-17T16:37:20.356451Z"
QUERY = {
    "from": "2026-11-13T02:06:45Z",
    "to": "2026-11-13T02:06:46Z",
    "hostname": "127.0.0.1",
    "vendor": "cisco",
    "limit": 5,
}
METADATA_SQL = """
SELECT current_database() AS database, current_user AS role,
       current_setting('server_version') AS postgresql,
       (SELECT extversion FROM pg_extension WHERE extname = 'timescaledb') AS timescaledb,
       (SELECT pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = 'public.events'::regclass AND contype = 'p') AS events_pk,
       (SELECT is_generated FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'events'
          AND column_name = 'effective_ts') AS effective_ts_generated
"""
EVENT_SQL = """
SELECT e.id, e.received_at, e.event_time, e.effective_ts, e.time_status,
       e.correlation_scope, e.device_id, e.hostname, e.source_ip,
       e.vendor, e.program, e.mnemonic, e.category, e.message,
       e.facility, e.severity, e.attributes, e.normalization_status,
       e.creator_raw_id, r.raw_id, r.parse_status, r.event_id,
       r.event_received_at, octet_length(convert_to(r.raw_payload, 'UTF8')) AS raw_bytes,
       encode(sha256(convert_to(r.raw_payload, 'UTF8')), 'hex') AS raw_sha256
FROM public.events e
JOIN public.raw_syslogs r ON r.raw_id = e.creator_raw_id
 AND r.event_id = e.id AND r.event_received_at = e.received_at
 AND r.correlation_scope = e.correlation_scope
WHERE e.correlation_scope = 'live'
 AND e.id IN (%s::uuid, %s::uuid) AND e.received_at = %s::timestamptz
ORDER BY e.effective_ts DESC, e.received_at DESC, e.id DESC
"""
FILTER_SQL = """
SELECT e.id, e.received_at, e.event_time, e.effective_ts, e.time_status,
       e.hostname, e.source_ip, e.vendor, e.program, e.mnemonic, e.category,
       e.message, e.facility, e.severity, e.normalization_status,
       e.attributes->'vendor_severity' AS vendor_severity,
       e.attributes->'interface' AS interface,
       e.attributes->'state' AS state,
       e.attributes->'parse_status' AS attribute_parse_status
FROM public.events e
WHERE e.correlation_scope = 'live'
 AND e.effective_ts >= %s::timestamptz AND e.effective_ts < %s::timestamptz
 AND e.hostname = %s AND e.vendor = %s
 AND (%s::integer IS NULL OR e.severity = %s)
ORDER BY e.effective_ts DESC, e.received_at DESC, e.id DESC
"""


def _utc(value: str | datetime) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _json_default(value):
    if isinstance(value, datetime):
        return _utc(value)
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"Unsupported evidence type: {type(value).__name__}")


def _save_evidence(name: str, payload: dict) -> None:
    directory = os.getenv("N42_73_EVIDENCE_DIR")
    if directory:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(json.dumps(payload, indent=2, default=_json_default) + "\n", encoding="utf-8")


@pytest.fixture(scope="module")
def reader_dsn():
    dsn = os.getenv("N42_73_READER_DSN")
    if not dsn:
        pytest.skip("N42-73 requires N42_73_READER_DSN for the committed QA locators")
    return dsn


@pytest.fixture(scope="module")
def db_events(reader_dsn):
    try:
        with closing(psycopg2.connect(reader_dsn, connect_timeout=5)) as connection:
            connection.set_session(readonly=True)
            with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SET LOCAL statement_timeout = '10s'")
                cursor.execute(METADATA_SQL)
                metadata = dict(cursor.fetchone())
                cursor.execute(EVENT_SQL, (*EXPECTED, RECEIVED_AT))
                rows = [dict(row) for row in cursor.fetchall()]
    except psycopg2.Error as exc:
        pytest.fail(f"N42-73 read-only database query failed ({type(exc).__name__}, SQLSTATE={exc.pgcode})")
    _save_evidence(
        "database.json",
        {
            "captured_at": datetime.now(timezone.utc),
            "metadata_sql": METADATA_SQL.strip(),
            "metadata": metadata,
            "event_sql": EVENT_SQL.strip(),
            "parameters": [*EXPECTED, RECEIVED_AT],
            "rows": rows,
        },
    )
    assert metadata["events_pk"] == "PRIMARY KEY (id, received_at)"
    assert metadata["timescaledb"] and metadata["effective_ts_generated"] == "ALWAYS"
    assert {str(row["id"]) for row in rows} == EXPECTED.keys()
    assert len(rows) == len(EXPECTED)
    return rows


@pytest.fixture
def expected_events(reader_dsn):
    """Read the whole matching live set, independent of the API's cursor and limit."""

    def query(name: str, filters: dict) -> list[dict]:
        severity = filters.get("severity")
        parameters = (filters["from"], filters["to"], filters["hostname"], filters["vendor"], severity, severity)
        try:
            with closing(psycopg2.connect(reader_dsn, connect_timeout=5)) as connection:
                connection.set_session(readonly=True)
                with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '10s'")
                    cursor.execute(FILTER_SQL, parameters)
                    rows = [dict(row) for row in cursor.fetchall()]
        except psycopg2.Error as exc:
            pytest.fail(f"N42-73 expected set query failed ({type(exc).__name__}, SQLSTATE={exc.pgcode})")
        _save_evidence(
            f"database-expected-{name}.json",
            {
                "captured_at": datetime.now(timezone.utc),
                "filters": {key: value for key, value in filters.items() if key != "limit"},
                "sql": FILTER_SQL.strip(),
                "parameters": parameters,
                "rows": rows,
            },
        )
        return rows

    return query


@pytest.fixture(scope="module")
def api():
    base = os.getenv("N42_73_API_BASE_URL")
    if not base:
        pytest.skip("N42-73 requires N42_73_API_BASE_URL for a running HTTP API")
    with httpx.Client(base_url=base.rstrip("/"), timeout=10, trust_env=False) as client:
        yield client


def _get(api: httpx.Client, name: str, path: str, params: dict) -> httpx.Response:
    response = api.get(path, params=params)
    _save_evidence(
        f"{name}.json",
        {
            "captured_at": datetime.now(timezone.utc),
            "method": response.request.method,
            "url": str(response.request.url),
            "status": response.status_code,
            "content_type": response.headers.get("content-type"),
            "body": response.json(),
        },
    )
    return response


def test_committed_cisco_database(db_events):
    """TC-73-01: verify metadata, locator, normalization and manifest from independent SQL."""
    for row in db_events:
        expected = EXPECTED[str(row["id"])]
        assert _utc(row["received_at"]) == RECEIVED_AT
        assert _utc(row["event_time"]) == _utc(row["effective_ts"]) == expected["event_time"]
        assert row["correlation_scope"] == "live"
        assert str(row["device_id"]) == "2d336a3f-5aa0-4af6-826f-d4444d556c61"
        assert row["hostname"] == row["source_ip"] == "127.0.0.1"
        assert row["vendor"] == "cisco" and row["program"] == "ifmgr"
        assert row["mnemonic"] == "PKT_INFRA-LINK-3-UPDOWN" and row["category"] == "link_status"
        assert row["message"] == f"Interface TenGigE0/1/0/4, changed state to {expected['state'].title()}"
        assert row["time_status"] == "inferred"
        assert row["facility"] is None and row["severity"] is None
        attrs = row["attributes"]
        assert attrs["interface"] == "TenGigE0/1/0/4" and attrs["state"] == expected["state"]
        assert attrs["vendor_severity"] == 3 and attrs["normalized_severity"] == "MAJOR"
        assert attrs["severity_source"] == "VENDOR" and attrs["severity_conflict"] is False
        assert row["normalization_status"] == row["parse_status"] == "success"
        assert str(row["raw_id"]) == str(row["creator_raw_id"]) == expected["raw_id"]
        assert row["event_id"] == row["id"] and row["event_received_at"] == row["received_at"]
        assert row["raw_bytes"] == expected["raw_bytes"]
        assert row["raw_sha256"] == expected["raw_sha256"]
        print(f"{expected['sample']}: {row['id']} {expected['state']} raw/hash verified")


def _assert_view(row: dict, view: dict) -> None:
    vendor_severity = row["vendor_severity"]
    if not isinstance(vendor_severity, int) or isinstance(vendor_severity, bool) or not 0 <= vendor_severity <= 7:
        vendor_severity = None
    interface = row["interface"]
    parse_status = row["attribute_parse_status"]
    timestamp_origin = "PARSED"
    if row["event_time"] is None or row["time_status"] == "unknown":
        timestamp_origin = "RECEIVED_FALLBACK"
    elif row["time_status"] == "inferred":
        timestamp_origin = "INFERRED"
    expected = {
        "id": str(row["id"]),
        "event_timestamp": _utc(row["effective_ts"]),
        "received_at": _utc(row["received_at"]),
        "source_ip": row["source_ip"] or "",
        "hostname": row["hostname"] or "",
        "facility": row["facility"],
        "severity": row["severity"],
        "vendor_severity": vendor_severity,
        "timestamp_origin": timestamp_origin,
        "interface": (interface.strip() or None) if isinstance(interface, str) else None,
        "state": row["state"] if row["state"] in ("UP", "DOWN") else None,
        "severity_label": SEVERITY_LABELS.get(row["severity"], "UNKNOWN"),
        "vendor": row["vendor"] or "unknown",
        "program": row["program"],
        "mnemonic": row["mnemonic"],
        "category": row["category"] or "unknown",
        "message": row["message"] or "",
        "parse_status": (
            parse_status.strip()
            if isinstance(parse_status, str) and parse_status.strip()
            else "partial" if row["normalization_status"] == "partial" else "parsed"
        ),
    }
    observed = {**view, "event_timestamp": _utc(view["event_timestamp"]), "received_at": _utc(view["received_at"])}
    assert observed == expected


def _locator(row: dict) -> tuple[str, str]:
    return str(row["id"]), _utc(row["received_at"])


def _assert_handoff_locators(items: list[dict]) -> None:
    locators = [_locator(item) for item in items]
    for event_id in EXPECTED:
        assert locators.count((event_id, RECEIVED_AT)) == 1, f"Handoff locator {event_id} must occur exactly once"


def _reconcile_pages(api, filters: dict, expected: list[dict], name: str) -> list[dict]:
    """Compare all pages to ordered SQL slices, including cardinality and cursor termination."""
    limit = filters["limit"]
    actual = []
    cursor = None
    used_cursors = set()
    for index, start in enumerate(range(0, max(1, len(expected)), limit), start=1):
        page_params = {**filters}
        if cursor is not None:
            page_params["cursor"] = cursor
        response = _get(api, f"{name}-{index}", "/api/v1/events", page_params)
        assert response.status_code == 200
        page = response.json()
        expected_page = expected[start : start + limit]
        assert len(page["items"]) == len(expected_page), f"Page {index} count differs from SQL"
        for row, view in zip(expected_page, page["items"]):
            _assert_view(row, view)
        actual.extend(page["items"])
        has_more = start + limit < len(expected)
        assert page["has_more"] is has_more
        cursor = page["next_cursor"]
        if has_more:
            assert isinstance(cursor, str) and cursor and cursor not in used_cursors
            used_cursors.add(cursor)
        else:
            assert cursor is None
        assert page["total_matched"] is None
    actual_locators = [_locator(item) for item in actual]
    assert actual_locators == [_locator(row) for row in expected]
    assert len(actual_locators) == len(set(actual_locators)), "Duplicate database locator in API pages"
    print(f"{name}: reconciled {len(actual)} rows with SQL through {index} page(s)")
    return actual


def test_http_list_and_detail(api, db_events, expected_events):
    """TC-73-02/03/05: list and detail agree with SQL for every EventView field."""
    rows = expected_events("list", QUERY)
    actual = _reconcile_pages(api, QUERY, rows, "api-list")
    _assert_handoff_locators(actual)
    by_locator = {_locator(view): view for view in actual}
    for row in db_events:
        view = by_locator[_locator(row)]
        sample = EXPECTED[str(row["id"])]["sample"]
        detail = _get(
            api,
            f"api-detail-{sample}",
            f"/api/v1/events/{view['id']}",
            {"event_timestamp": view["event_timestamp"], "received_at": view["received_at"]},
        )
        assert detail.status_code == 200
        assert detail.json() == view
        print(f"{sample}: SQL = API list = API detail; all EventView fields match")


def test_http_pagination(api, expected_events):
    """TC-73-06: traverse all matching live rows and check the two committed locators."""
    filters = {**QUERY, "limit": 1}
    rows = expected_events("pagination", filters)
    actual = _reconcile_pages(api, filters, rows, "api-page")
    _assert_handoff_locators(actual)


@pytest.mark.parametrize(
    ("name", "filters"),
    [("empty-host", {"hostname": "n42-73-no-such-host"}), ("severity-3", {"severity": 3})],
)
def test_empty_filters(api, expected_events, name, filters):
    """TC-73-08: an unknown hostname is empty; severity is reconciled even with extra rows."""
    if name == "empty-host":
        filters = {"hostname": f"n42-73-missing-{uuid4().hex}"}
    query = {**QUERY, **filters}
    rows = expected_events(name, query)
    actual = _reconcile_pages(api, query, rows, f"api-{name}")
    if name == "empty-host":
        assert not actual
    else:
        assert all(item["severity"] == 3 for item in actual)
        assert not {(event_id, RECEIVED_AT) for event_id in EXPECTED}.intersection(map(_locator, actual))


def test_invalid_cursor(api):
    response = _get(api, "api-invalid-cursor", "/api/v1/events", {**QUERY, "cursor": "not-base64!"})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "INVALID_CURSOR"


def test_cursor_mismatch(api):
    first = _get(api, "api-cursor-source", "/api/v1/events", {**QUERY, "limit": 1})
    assert first.status_code == 200 and first.json()["next_cursor"]
    response = _get(
        api,
        "api-cursor-mismatch",
        "/api/v1/events",
        {**QUERY, "limit": 1, "hostname": "n42-73-no-such-host", "cursor": first.json()["next_cursor"]},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "CURSOR_FILTER_MISMATCH"


def test_reversed_time_window(api):
    response = _get(api, "api-reversed-time", "/api/v1/events", {**QUERY, "from": QUERY["to"], "to": QUERY["from"]})
    assert response.status_code == 422


def test_missing_locator(api):
    event_id, expected = next(iter(EXPECTED.items()))
    response = _get(
        api,
        "api-missing-locator",
        f"/api/v1/events/{event_id}",
        {"event_timestamp": expected["event_time"], "received_at": "2000-01-01T00:00:00Z"},
    )
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "EVENT_NOT_FOUND"


def test_reconciliation_accepts_extra_rows(monkeypatch: pytest.MonkeyPatch):
    """P1 regression: more than one page, an additional same-ID locator and severity matches."""
    # These synthetic rows exercise the verification logic, not the deployed HTTP/DB path.
    monkeypatch.delenv("N42_73_EVIDENCE_DIR", raising=False)
    extra_id = "10000000-0000-0000-0000-000000000001"
    down_id, up_id = EXPECTED
    samples = [
        (extra_id, "2026-11-13T02:06:45.950000Z", RECEIVED_AT, 3),
        (up_id, "2026-11-13T02:06:45.832000Z", RECEIVED_AT, None),
        (down_id, "2026-11-13T02:06:45.781000Z", RECEIVED_AT, None),
        (down_id, "2026-11-13T02:06:45.781000Z", "2026-12-17T16:37:20.356450Z", 3),
        ("10000000-0000-0000-0000-000000000002", "2026-11-13T02:06:45.600000Z", RECEIVED_AT, 3),
        ("10000000-0000-0000-0000-000000000003", "2026-11-13T02:06:45.500000Z", RECEIVED_AT, 3),
        ("10000000-0000-0000-0000-000000000004", "2026-11-13T02:06:45.400000Z", RECEIVED_AT, 3),
        ("10000000-0000-0000-0000-000000000005", "2026-11-13T02:06:45.300000Z", RECEIVED_AT, 3),
    ]
    rows = []
    views = []
    for event_id, event_time, received_at, severity in samples:
        is_handoff = severity is None
        fields = {
            "id": event_id,
            "received_at": received_at,
            "hostname": QUERY["hostname"],
            "source_ip": QUERY["hostname"],
            "vendor": QUERY["vendor"],
            "program": "ifmgr",
            "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
            "category": "link_status",
            "message": "synthetic QA event",
            "facility": None if is_handoff else 23,
            "severity": severity,
            "vendor_severity": 3,
            "interface": "TenGigE0/1/0/4",
            "state": "UP" if event_id == up_id else "DOWN",
        }
        rows.append(
            {
                **fields,
                "event_time": event_time,
                "effective_ts": event_time,
                "time_status": "inferred" if is_handoff else "parsed",
                "normalization_status": "success",
                "attribute_parse_status": None,
            }
        )
        views.append(
            {
                **fields,
                "event_timestamp": event_time,
                "timestamp_origin": "INFERRED" if is_handoff else "PARSED",
                "severity_label": "UNKNOWN" if is_handoff else "ERROR",
                "parse_status": "parsed",
            }
        )

    def replay_api(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        filtered = [view for view in views if params.get("severity") is None or view["severity"] == 3]
        limit = int(params["limit"])
        start = int(params.get("cursor", "0"))
        end = start + limit
        more = end < len(filtered)
        return httpx.Response(
            200,
            json={
                "items": filtered[start:end],
                "has_more": more,
                "next_cursor": str(end) if more else None,
                "total_matched": None,
            },
        )

    with httpx.Client(base_url="http://n42-review.test", transport=httpx.MockTransport(replay_api)) as api:
        for limit in (5, 1):
            actual = _reconcile_pages(api, {**QUERY, "limit": limit}, rows, f"synthetic-pagination-{limit}")
            assert len(actual) == 8
            _assert_handoff_locators(actual)
        severity_rows = [row for row in rows if row["severity"] == 3]
        filtered = _reconcile_pages(api, {**QUERY, "severity": 3}, severity_rows, "synthetic-severity-3")
        assert len(filtered) == 6
        assert not {(event_id, RECEIVED_AT) for event_id in EXPECTED}.intersection(map(_locator, filtered))
