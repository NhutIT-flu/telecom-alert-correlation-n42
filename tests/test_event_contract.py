"""Bộ kiểm thử xác thực Hợp đồng API và DTO Sự kiện v1.0.0 (N42-62).

Căn cứ:
  - docs/N42-62_DESIGN.md
  - docs/openapi-v1.yaml
  - app/schemas/event_contract.py
  - tests/fixtures/contract_v1/
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.models.alert_event import AlertEvent
from app.services.cisco_parser import parse_cisco_syslog
from app.schemas.event_contract import (
    CONTRACT_VERSION,
    EventIngestBatchRequest,
    EventIngestBatchResponse,
    EventIngestRequest,
    EventIngestResponse,
    EventListQuery,
    EventListResponse,
    EventLocatorQuery,
    EventView,
    decode_cursor,
    encode_cursor,
)

ROOT_DIR = Path(__file__).resolve().parents[1]
FIXTURES_DIR = ROOT_DIR / "tests" / "fixtures" / "contract_v1"
OPENAPI_PATH = ROOT_DIR / "docs" / "openapi-v1.yaml"
DESIGN_PATH = ROOT_DIR / "docs" / "N42-62_DESIGN.md"


def test_event_view_from_fixture() -> None:
    """Xác thực DTO EventView đọc thành công từ fixture JSON mẫu."""
    fixture_file = FIXTURES_DIR / "event_view_sample.json"
    assert fixture_file.exists(), f"Không tìm thấy fixture: {fixture_file}"

    data = json.loads(fixture_file.read_text(encoding="utf-8"))
    view = EventView.model_validate(data)

    assert view.id == uuid.UUID("e0b0e5d4-4f0f-4886-b47a-c71c4c92b23a")
    assert view.hostname == "r-core-01"
    assert view.severity == 3
    assert view.severity_label == "ERROR"
    assert view.vendor == "cisco"
    assert view.program == "LINK"
    assert view.mnemonic == "UPDOWN"
    assert view.parse_status == "parsed"


def test_event_view_from_alert_event() -> None:
    """Xác thực chuyển đổi tự động từ AlertEvent sang EventView."""
    now = datetime.now(timezone.utc)
    alert = AlertEvent(
        id=uuid.uuid4(),
        received_at=now,
        event_timestamp=now,
        source_ip="192.0.2.10",
        hostname="sw-dist-01",
        facility=16,
        severity=2,
        vendor="huawei",
        program="ENTITYRES",
        mnemonic="POWER_FAIL",
        message="Power module 1 failure",
        raw_payload="<130>Nov 16 sw-dist-01 Power module 1 failure",
    )

    view = EventView.from_alert_event(alert)

    assert view.id == alert.id
    assert view.hostname == alert.hostname
    assert view.severity == 2
    assert view.severity_label == "CRITICAL"
    assert view.vendor == "huawei"
    assert view.program == "ENTITYRES"
    assert not hasattr(view, "raw_payload") or "raw_payload" not in view.model_fields


def test_event_ingest_request_valid() -> None:
    """Xác thực Request Ingest đơn lẻ hợp lệ từ fixture."""
    fixture_file = FIXTURES_DIR / "ingest_request_single.json"
    data = json.loads(fixture_file.read_text(encoding="utf-8"))

    req = EventIngestRequest.model_validate(data)
    assert "%LINK-3-UPDOWN" in req.raw_message
    assert req.source_ip == "192.0.2.1"


def test_event_ingest_request_validation_errors() -> None:
    """Xác thực bắt lỗi schema khi dữ liệu Ingest không hợp lệ."""
    with pytest.raises(ValidationError):
        EventIngestRequest(raw_message="")

    with pytest.raises(ValidationError):
        EventIngestRequest(raw_message="<134>test", source_ip="not-an-ip")


def test_event_ingest_batch_request() -> None:
    """Xác thực tiếp nhận lô bản tin cảnh báo (Batch Ingest)."""
    fixture_file = FIXTURES_DIR / "ingest_request_batch.json"
    data = json.loads(fixture_file.read_text(encoding="utf-8"))

    batch_req = EventIngestBatchRequest.model_validate(data)
    assert len(batch_req.items) == 2
    assert batch_req.items[0].source_ip == "192.0.2.1"
    assert batch_req.items[1].source_ip == "192.0.2.2"


def test_event_ingest_responses() -> None:
    """Xác thực cả hai dạng response: bền vững (persisted) và hàng đợi (queued)."""
    durable_data = json.loads((FIXTURES_DIR / "ingest_response_durable.json").read_text(encoding="utf-8"))
    durable_resp = EventIngestResponse.model_validate(durable_data)
    assert durable_resp.status == "persisted"
    assert durable_resp.event_id is not None
    assert durable_resp.event_timestamp is not None
    # The ACK carries everything needed to build the detail query.
    locator = EventLocatorQuery(event_timestamp=durable_resp.event_timestamp)
    assert locator.event_timestamp == durable_resp.event_timestamp
    assert durable_resp.receipt_id is None

    queued_data = json.loads((FIXTURES_DIR / "ingest_response_queued.json").read_text(encoding="utf-8"))
    queued_resp = EventIngestResponse.model_validate(queued_data)
    assert queued_resp.status == "queued"
    assert queued_resp.receipt_id is not None
    assert queued_resp.event_id is None


def test_contract_separates_current_ingest_route_from_target_route() -> None:
    """CONTRACT-09: HTTP 201 enqueue hiện hành không được mô tả như ACK persisted."""
    spec = yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))
    design = DESIGN_PATH.read_text(encoding="utf-8")

    assert "/api/v1/events" in spec["paths"]
    assert "/api/v1/events/ingest" not in spec["paths"]
    assert "route đích `POST /api/v1/events`" in design
    assert "không phải alias tương thích" in design
    assert "không parse, không ghi TimescaleDB" in design
    assert "N42-14" in design and "N42-31" in design


def test_event_ingest_response_rejects_missing_ack_id() -> None:
    """Từ chối ACK persisted thiếu event_id và ACK queued thiếu receipt_id."""
    with pytest.raises(ValidationError, match="event_id is required"):
        EventIngestResponse(status="persisted", event_id=None)

    with pytest.raises(ValidationError, match="receipt_id is required"):
        EventIngestResponse(status="queued", receipt_id=None)

    with pytest.raises(ValidationError, match="timezone-aware"):
        EventIngestResponse(
            status="persisted",
            event_id=uuid.uuid4(),
            received_at=datetime(2026, 11, 16, 7, 0, 0),
        )


def test_event_list_query_from_to_and_validation() -> None:
    """Xác thực tham số from/to đồng nhất OpenAPI, từ chối datetime thiếu múi giờ và khoảng thời gian đảo."""
    # 1. Hợp lệ với alias OpenAPI 'from' / 'to'
    valid_query = EventListQuery.model_validate(
        {
            "from": "2026-11-16T07:00:00Z",
            "to": "2026-11-16T08:00:00Z",
            "hostname": "r-core-01",
            "limit": 50,
        }
    )
    assert valid_query.from_time == datetime(2026, 11, 16, 7, 0, 0, tzinfo=timezone.utc)
    assert valid_query.to_time == datetime(2026, 11, 16, 8, 0, 0, tzinfo=timezone.utc)

    # 2. Từ chối datetime thiếu múi giờ (naive datetime)
    with pytest.raises(ValidationError, match="timezone-aware"):
        EventListQuery.model_validate(
            {
                "from": "2026-11-16T07:00:00",
                "to": "2026-11-16T08:00:00Z",
            }
        )

    with pytest.raises(ValidationError, match="timezone-aware"):
        EventListQuery(
            from_time=datetime(2026, 11, 16, 7, 0, 0, tzinfo=timezone.utc),
            to_time=datetime(2026, 11, 16, 8, 0, 0),
        )

    # 3. Từ chối khoảng thời gian đảo (from > to)
    with pytest.raises(ValidationError, match="less than or equal"):
        EventListQuery.model_validate(
            {
                "from": "2026-11-16T09:00:00Z",
                "to": "2026-11-16T08:00:00Z",
            }
        )


def test_event_locator_query_matches_n42_16() -> None:
    """Xác thực EventLocatorQuery yêu cầu event_timestamp có múi giờ để định vị cặp khóa (id, event_timestamp)."""
    valid_loc = EventLocatorQuery.model_validate({"event_timestamp": "2026-11-16T07:15:30Z"})
    assert valid_loc.event_timestamp.tzinfo == timezone.utc

    with pytest.raises(ValidationError, match="timezone-aware"):
        EventLocatorQuery(event_timestamp=datetime(2026, 11, 16, 7, 15, 30))


def test_event_list_response() -> None:
    """Xác thực Response danh sách sự kiện trả về cho Dashboard."""
    fixture_file = FIXTURES_DIR / "event_list_response.json"
    data = json.loads(fixture_file.read_text(encoding="utf-8"))

    resp = EventListResponse.model_validate(data)
    assert len(resp.items) == 2
    assert resp.items[1].facility is None
    assert resp.items[1].severity is None
    assert resp.items[1].severity_label == "UNKNOWN"
    assert resp.model_dump(mode="json")["items"][1]["severity"] is None
    assert resp.has_more is True
    assert resp.next_cursor is not None
    assert resp.total_matched == 3
    assert decode_cursor(resp.next_cursor) == (resp.items[-1].event_timestamp, resp.items[-1].id)


def test_cursor_encode_decode_roundtrip() -> None:
    """Xác thực tính toàn vẹn 100% khi mã hóa và giải mã con trỏ phân trang (Cursor)."""
    original_id = uuid.uuid4()
    original_ts = datetime(2026, 11, 16, 7, 30, 0, 123456, tzinfo=timezone.utc)

    cursor_str = encode_cursor(original_ts, original_id)
    assert isinstance(cursor_str, str)
    assert len(cursor_str) > 0

    decoded_ts, decoded_id = decode_cursor(cursor_str)
    assert decoded_id == original_id
    assert decoded_ts == original_ts


def test_cursor_decode_invalid_and_naive() -> None:
    """Xác thực từ chối cursor hỏng hoặc timestamp thiếu múi giờ."""
    with pytest.raises(ValueError, match="timezone-aware"):
        encode_cursor(datetime(2026, 11, 16, 7, 30, 0), uuid.uuid4())

    with pytest.raises(ValueError, match="Invalid pagination cursor"):
        decode_cursor("not-a-valid-base64-string!!!")

    with pytest.raises(ValueError, match="Invalid pagination cursor"):
        decode_cursor("SGVsbG8gV29ybGQ=")


def test_openapi_schema_and_version_parity() -> None:
    """Xác nhận OpenAPI, Pydantic CONTRACT_VERSION và tham số from/to/locator đồng bộ cùng phiên bản 1.0.0."""
    assert OPENAPI_PATH.exists(), f"Không tìm thấy tệp OpenAPI: {OPENAPI_PATH}"
    spec = yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))

    assert spec["info"]["version"] == CONTRACT_VERSION == "1.0.0"

    # Kiểm tra GET /api/v1/events dùng đúng 'from' và 'to'
    list_params = {p["name"]: p for p in spec["paths"]["/api/v1/events"]["get"]["parameters"]}
    assert "from" in list_params and list_params["from"]["required"] is True
    assert "to" in list_params and list_params["to"]["required"] is True
    assert "from_time" not in list_params and "to_time" not in list_params

    # Kiểm tra GET /api/v1/events/{id} dùng đúng locator event_timestamp thống nhất N42-16
    detail_params = {p["name"]: p for p in spec["paths"]["/api/v1/events/{id}"]["get"]["parameters"]}
    assert "event_timestamp" in detail_params and detail_params["event_timestamp"]["required"] is True

    # Kiểm tra ACK required IDs trong OpenAPI schemas
    schemas = spec["components"]["schemas"]
    assert "event_id" in schemas["EventIngestPersistedResponse"]["required"]
    assert "event_timestamp" in schemas["EventIngestPersistedResponse"]["required"]
    assert schemas["EventIngestPersistedResponse"]["properties"]["event_timestamp"]["type"] == "string"
    assert "receipt_id" in schemas["EventIngestQueuedResponse"]["required"]

    model_schema = EventView.model_json_schema()
    for field, upper in (("facility", 23), ("severity", 7)):
        assert field in schemas["EventView"]["required"]
        assert field in model_schema["required"]
        prop = schemas["EventView"]["properties"][field]
        assert set(prop["type"]) == {"integer", "null"}
        assert (prop["minimum"], prop["maximum"]) == (0, upper)
        assert model_schema["properties"][field]["anyOf"] == [
            {"type": "integer", "minimum": 0, "maximum": upper},
            {"type": "null"},
        ]


@pytest.mark.parametrize("facility,severity", [(None, None), (None, 3), (16, None), (0, 0), (23, 7)])
def test_nullable_priority_and_boundaries(facility: int | None, severity: int | None) -> None:
    """CONTRACT-01: unknown priority stays null, known priority keeps RFC bounds."""
    data = json.loads((FIXTURES_DIR / "event_view_sample.json").read_text(encoding="utf-8"))
    label = {None: "UNKNOWN", 0: "EMERGENCY", 3: "ERROR", 7: "DEBUG"}[severity]
    data.update(facility=facility, severity=severity, severity_label=label)
    view = EventView.model_validate(data)
    payload = view.model_dump(mode="json")
    assert (payload["facility"], payload["severity"]) == (facility, severity)


@pytest.mark.parametrize("field,value", [("facility", -1), ("facility", 24), ("severity", -1), ("severity", 8)])
def test_nullable_priority_rejects_out_of_range(field: str, value: int) -> None:
    data = json.loads((FIXTURES_DIR / "event_view_sample.json").read_text(encoding="utf-8"))
    data.update(facility=None, severity=None, severity_label="UNKNOWN")
    data[field] = value
    with pytest.raises(ValidationError):
        EventView.model_validate(data)


@pytest.mark.parametrize("field", ["facility", "severity"])
def test_nullable_priority_keys_are_still_required(field: str) -> None:
    data = json.loads((FIXTURES_DIR / "event_view_sample.json").read_text(encoding="utf-8"))
    del data[field]
    with pytest.raises(ValidationError, match=field):
        EventView.model_validate(data)


@pytest.mark.parametrize("timestamp", [None, "2026-11-16T07:15:30", "invalid"])
def test_persisted_requires_valid_locator_timestamp(timestamp: str | None) -> None:
    data = json.loads((FIXTURES_DIR / "ingest_response_durable.json").read_text(encoding="utf-8"))
    data["event_timestamp"] = timestamp
    with pytest.raises(ValidationError):
        EventIngestResponse.model_validate(data)


def test_persisted_rejects_omitted_timestamp_and_normalizes_offset() -> None:
    data = json.loads((FIXTURES_DIR / "ingest_response_durable.json").read_text(encoding="utf-8"))
    del data["event_timestamp"]
    with pytest.raises(ValidationError, match="event_timestamp is required"):
        EventIngestResponse.model_validate(data)
    data["event_timestamp"] = "2026-11-16T14:15:30+07:00"
    ack = EventIngestResponse.model_validate(data)
    assert ack.event_timestamp == datetime(2026, 11, 16, 7, 15, 30, tzinfo=timezone.utc)
    assert EventLocatorQuery(event_timestamp=ack.event_timestamp).event_timestamp == ack.event_timestamp


@pytest.mark.parametrize(
    "field,value", [("event_id", str(uuid.UUID(int=1))), ("event_timestamp", "2026-11-16T07:15:30Z")]
)
def test_queued_rejects_event_locator(field: str, value: str) -> None:
    data = json.loads((FIXTURES_DIR / "ingest_response_queued.json").read_text(encoding="utf-8"))
    data[field] = value
    with pytest.raises(ValidationError, match="must be null"):
        EventIngestResponse.model_validate(data)


def test_persisted_rejects_queue_receipt() -> None:
    data = json.loads((FIXTURES_DIR / "ingest_response_durable.json").read_text(encoding="utf-8"))
    data["receipt_id"] = str(uuid.uuid4())
    with pytest.raises(ValidationError, match="receipt_id must be null"):
        EventIngestResponse.model_validate(data)


@pytest.mark.parametrize(
    "raw",
    [
        "  <189>synthetic  ",
        "\t<189>synthetic\t",
        "\r\n<189>synthetic\r\n",
        "  bản tin giả lập\t\r\n",
        " \t\r\n",
        "x" * 65534 + " ",
    ],
    ids=["spaces", "tabs", "crlf", "unicode", "whitespace-only", "max-length"],
)
def test_raw_message_is_preserved(raw: str) -> None:
    """CONTRACT-03: preserve the decoded JSON string through DTO validation/serialization."""
    payload = {"raw_message": raw, "source_ip": " 192.0.2.1 "}
    request = EventIngestRequest.model_validate_json(json.dumps(payload))
    assert request.raw_message == raw
    assert json.loads(request.model_dump_json())["raw_message"] == raw
    assert request.source_ip == "192.0.2.1"
    batch = EventIngestBatchRequest.model_validate_json(json.dumps({"items": [payload]}))
    assert batch.items[0].raw_message == raw
    assert json.loads(batch.model_dump_json())["items"][0]["raw_message"] == raw


@pytest.mark.parametrize("raw", ["", "x" * 65535 + " "], ids=["empty", "over-limit"])
def test_raw_message_length_checked_without_trimming(raw: str) -> None:
    with pytest.raises(ValidationError):
        EventIngestRequest(raw_message=raw)
    with pytest.raises(ValidationError):
        EventIngestBatchRequest(items=[{"raw_message": raw}])


def batch_fixture(status: str) -> dict:
    suffix = "durable" if status == "persisted" else "queued"
    return json.loads((FIXTURES_DIR / f"ingest_response_batch_{suffix}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("status", ["persisted", "queued"])
def test_batch_ack_reconciles_every_input(status: str) -> None:
    """CONTRACT-04: every input has an indexed locator or receipt in the batch ACK."""
    request = EventIngestBatchRequest.model_validate_json(
        (FIXTURES_DIR / "ingest_request_batch.json").read_text(encoding="utf-8")
    )
    ack = EventIngestBatchResponse.model_validate(batch_fixture(status)).validate_against_request(request)
    assert len(ack.items) == len(request.items) == 2
    for index, item in enumerate(ack.items):
        assert item.index == index
        assert item.result.status == status
        if status == "persisted":
            assert item.result.event_id is not None
            assert EventLocatorQuery(event_timestamp=item.result.event_timestamp).event_timestamp is not None
        else:
            assert item.result.receipt_id is not None
            assert item.result.event_id is item.result.event_timestamp is None
    # A one-item batch still uses the batch envelope, not a single-event ACK.
    one = EventIngestBatchResponse(status=status, items=ack.items[:1])
    one.validate_against_request(EventIngestBatchRequest(items=request.items[:1]))
    assert "items" in json.loads(one.model_dump_json())
    with pytest.raises(ValueError, match="exactly one result"):
        one.validate_against_request(request)
    with pytest.raises(ValueError, match="exactly one result"):
        ack.validate_against_request(EventIngestBatchRequest(items=request.items[:1]))


@pytest.mark.parametrize("indexes", [[1, 0], [0, 0], [0, 2], [-1, 1], [0, 1000]])
def test_batch_ack_rejects_invalid_indexes(indexes: list[int]) -> None:
    data = batch_fixture("persisted")
    for item, index in zip(data["items"], indexes):
        item["index"] = index
    with pytest.raises(ValidationError):
        EventIngestBatchResponse.model_validate(data)


def test_batch_ack_rejects_mixed_status_and_missing_locator() -> None:
    mixed = batch_fixture("persisted")
    mixed["items"][1] = batch_fixture("queued")["items"][1]
    with pytest.raises(ValidationError, match="match the batch status"):
        EventIngestBatchResponse.model_validate(mixed)
    missing = batch_fixture("persisted")
    del missing["items"][1]["result"]["event_timestamp"]
    with pytest.raises(ValidationError, match="event_timestamp is required"):
        EventIngestBatchResponse.model_validate(missing)
    queued = batch_fixture("queued")
    del queued["items"][1]["result"]["receipt_id"]
    with pytest.raises(ValidationError, match="receipt_id is required"):
        EventIngestBatchResponse.model_validate(queued)


@pytest.mark.parametrize("count", [0, 1001])
def test_batch_ack_rejects_invalid_size(count: int) -> None:
    data = batch_fixture("queued")
    data["items"] = data["items"][:1] * count
    with pytest.raises(ValidationError):
        EventIngestBatchResponse.model_validate(data)


def test_openapi_batch_ack_branches() -> None:
    spec = yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))
    schemas = spec["components"]["schemas"]
    responses = spec["paths"]["/api/v1/events"]["post"]["responses"]
    for code, suffix in (("201", "Persisted"), ("202", "Queued")):
        single = f"EventIngest{suffix}Response"
        batch = f"EventIngestBatch{suffix}Response"
        assert responses[code]["content"]["application/json"]["schema"]["oneOf"] == [
            {"$ref": f"#/components/schemas/{single}"},
            {"$ref": f"#/components/schemas/{batch}"},
        ]
        branch = schemas[batch]
        assert set(branch["required"]) == {"status", "items"}
        items = branch["properties"]["items"]
        assert (items["minItems"], items["maxItems"]) == (1, 1000)
        assert set(items["items"]["required"]) == {"index", "result"}
        assert items["items"]["properties"]["result"]["$ref"] == f"#/components/schemas/{single}"


@pytest.mark.parametrize(
    "bad",
    [
        "0001-01-01T00:00:00+01:00",
        "9999-12-31T23:59:59-01:00",
        datetime.min.replace(tzinfo=timezone(timedelta(hours=1))),
        datetime.max.replace(tzinfo=timezone(timedelta(hours=-1))),
    ],
    ids=["string-underflow", "string-overflow", "datetime-underflow", "datetime-overflow"],
)
@pytest.mark.parametrize("target", ["list", "locator", "ack", "view"])
def test_utc_overflow_is_validation_error(bad: str | datetime, target: str) -> None:
    with pytest.raises(ValidationError, match="UTC"):
        if target == "list":
            EventListQuery.model_validate({"from": bad, "to": bad})
        elif target == "locator":
            EventLocatorQuery(event_timestamp=bad)
        elif target == "ack":
            EventIngestResponse(status="persisted", event_id=uuid.uuid4(), event_timestamp=bad)
        else:
            data = json.loads((FIXTURES_DIR / "event_view_sample.json").read_text(encoding="utf-8"))
            data["event_timestamp"] = bad
            EventView.model_validate(data)


def test_utc_representable_boundaries_still_valid() -> None:
    for low, high in [
        (datetime.min.replace(tzinfo=timezone.utc), datetime.max.replace(tzinfo=timezone.utc)),
        ("0001-01-01T01:00:00+01:00", "9999-12-31T22:59:59.999999-01:00"),
    ]:
        query = EventListQuery.model_validate({"from": low, "to": high})
        assert query.from_time == datetime.min.replace(tzinfo=timezone.utc)
        assert query.to_time == datetime.max.replace(tzinfo=timezone.utc)
        assert EventLocatorQuery(event_timestamp=low).event_timestamp == query.from_time
        assert EventLocatorQuery(event_timestamp=high).event_timestamp == query.to_time


def test_ios_xr_dto_preserves_mentor_fields() -> None:
    fixture = json.loads((FIXTURES_DIR / "event_view_ios_xr.json").read_text(encoding="utf-8"))
    assert fixture["contract_version"] == CONTRACT_VERSION
    views = []
    for sample, state, microsecond in zip(fixture["samples"], ["DOWN", "UP"], [781000, 832000]):
        view = EventView.model_validate(sample["expected"])
        result = json.loads(view.model_dump_json())
        for key in ("vendor_severity", "timestamp_origin", "interface", "state"):
            assert result[key] == sample["expected"][key]
        assert view.state == state
        assert view.interface == "TenGigE0/1/0/4"
        assert view.event_timestamp == datetime(2026, 11, 13, 2, 6, 45, microsecond, tzinfo=timezone.utc)
        assert view.hostname == view.source_ip == "192.0.2.10"
        assert view.facility is view.severity is None
        assert view.vendor_severity == 3
        assert view.severity_label == "UNKNOWN"
        views.append(view)
    response = EventListResponse(items=views)
    assert [item["state"] for item in response.model_dump(mode="json")["items"]] == ["DOWN", "UP"]


def test_reference_pagination_sql_reads_events() -> None:
    design = (ROOT_DIR / "docs" / "N42-62_DESIGN.md").read_text(encoding="utf-8")
    sql = re.search(r"```sql\s*(SELECT \* FROM .*?)```", design, re.DOTALL).group(1).strip()
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE events (id TEXT, event_timestamp TEXT)")
        db.execute("CREATE TABLE alert_events (incident_id TEXT, alert_id TEXT, event_timestamp TEXT)")
        records = [("b", "2026-11-13T02:06:45Z"), ("a", "2026-11-13T02:06:45Z"), ("c", "2026-11-13T02:06:44Z")]
        db.executemany("INSERT INTO events VALUES (?, ?)", records)
        result = []
        cursor_ts, cursor_id = "2026-11-13T03:00:00Z", "z"
        for page in range(len(records) + 1):
            rows = db.execute(
                sql,
                {
                    "from": "2026-11-13T02:00:00Z",
                    "to": "2026-11-13T03:00:00Z",
                    "cursor_ts": cursor_ts,
                    "cursor_id": cursor_id,
                    "limit": 1,
                },
            ).fetchall()
            if not rows:
                break
            assert len(rows) == min(2, len(records) - page)
            result.append(rows[0])
            cursor_id, cursor_ts = rows[0]
        assert result == records


@pytest.mark.parametrize(
    "parse_status,inferred,origin",
    [("parsed", True, "INFERRED"), ("parsed", False, "PARSED"), ("fallback", True, "RECEIVED_FALLBACK")],
)
def test_adapter_preserves_time_origin_and_explicit_metadata(parse_status: str, inferred: bool, origin: str) -> None:
    now = datetime(2026, 11, 13, 2, 6, 45, tzinfo=timezone.utc)
    event = AlertEvent(
        received_at=now,
        event_timestamp=now,
        source_ip="192.0.2.10",
        hostname="lab-host",
        facility=16,
        severity=6,
        vendor="cisco",
        timestamp_inferred=inferred,
        parse_status=parse_status,
    )
    view = EventView.from_alert_event(event, vendor_severity=3, interface="TenGigE0/1/0/4", state="DOWN")
    assert view.timestamp_origin == origin
    assert view.vendor_severity == 3 and view.severity == 6
    assert (view.interface, view.state) == ("TenGigE0/1/0/4", "DOWN")
    without_metadata = EventView.from_alert_event(event)
    assert without_metadata.vendor_severity is without_metadata.interface is without_metadata.state is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("vendor_severity", -1),
        ("vendor_severity", 8),
        ("vendor_severity", True),
        ("interface", ""),
        ("state", "BROKEN"),
        ("timestamp_origin", "GUESSED"),
    ],
)
def test_ios_xr_metadata_rejects_invalid_values(field: str, value: object) -> None:
    data = json.loads((FIXTURES_DIR / "event_view_sample.json").read_text(encoding="utf-8"))
    data[field] = value
    with pytest.raises(ValidationError):
        EventView.model_validate(data)


def test_ios_xr_metadata_openapi_parity() -> None:
    spec = yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))
    props = spec["components"]["schemas"]["EventView"]["properties"]
    model = EventView.model_json_schema()["properties"]
    for field in ("vendor_severity", "timestamp_origin", "interface", "state"):
        assert "null" in props[field]["type"]
        assert {"type": "null"} in model[field]["anyOf"]
        if "enum" in props[field]:
            expected = set(props[field]["enum"]) - {None}
            assert set(model[field]["anyOf"][0]["enum"]) == expected
    assert (props["vendor_severity"]["minimum"], props["vendor_severity"]["maximum"]) == (0, 7)


@pytest.fixture
def parsed_mentor_xr_events() -> list:
    fixture = json.loads((FIXTURES_DIR / "event_view_ios_xr.json").read_text(encoding="utf-8"))
    return [
        (
            sample,
            parse_cisco_syslog(
                sample["raw_message"],
                source_ip=fixture["context"]["source_ip"],
                received_at=datetime(2026, 11, 13, 2, 6, 46, tzinfo=timezone.utc),
            ),
        )
        for sample in fixture["samples"]
    ]


@pytest.mark.parametrize("index", [0, 1], ids=["down", "up"])
def test_default_adapter_preserves_cisco_parser_fields(parsed_mentor_xr_events: list, index: int) -> None:
    sample, event = parsed_mentor_xr_events[index]
    assert event.parse_status == "parsed"
    assert event.raw_payload == sample["raw_message"]
    assert event.facility is event.severity is None
    view = EventView.from_alert_event(event)
    payload = json.loads(view.model_dump_json())
    for field in ("vendor_severity", "interface", "state", "timestamp_origin"):
        assert getattr(event, field) == sample["expected"][field]
        assert payload[field] == getattr(event, field)
    assert view.event_timestamp == event.event_timestamp
    assert view.received_at == event.received_at
    assert view.id == event.id
    assert view.facility is view.severity is None
    assert view.severity_label == "UNKNOWN"
    listed = EventListResponse(items=[view]).model_dump(mode="json")["items"][0]
    assert listed == payload


def test_adapter_source_metadata_and_override_precedence(parsed_mentor_xr_events: list) -> None:
    _, event = parsed_mentor_xr_events[0]
    overridden = EventView.from_alert_event(event, vendor_severity=0, interface="lab-port", state="UP")
    assert (overridden.vendor_severity, overridden.interface, overridden.state) == (0, "lab-port", "UP")
    inherited = EventView.from_alert_event(event, vendor_severity=None, interface=None, state=None)
    assert (inherited.vendor_severity, inherited.interface, inherited.state) == (3, event.interface, "DOWN")
    assert (event.vendor_severity, event.state) == (3, "DOWN")


def test_adapter_preserves_zero_null_and_explicit_time_origin(parsed_mentor_xr_events: list) -> None:
    _, event = parsed_mentor_xr_events[0]
    source = event.model_copy(update={"vendor_severity": 0, "timestamp_origin": "PARSED"})
    view = EventView.from_alert_event(source)
    assert view.vendor_severity == 0
    assert view.timestamp_origin == "PARSED"
    empty = event.model_copy(update={"vendor_severity": None, "interface": None, "state": None})
    view = EventView.from_alert_event(empty)
    assert view.vendor_severity is view.interface is view.state is None
