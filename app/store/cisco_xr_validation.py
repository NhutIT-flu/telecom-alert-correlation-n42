"""Ánh xạ và đối chiếu dữ liệu Cisco IOS XR UP/DOWN trên TimescaleDB Storage v2.

Thực hiện cho ticket Jira N42-24 (BE2 - Phạm Tấn Thành).
Căn cứ:
- app/services/cisco_parser.py (N42-23)
- docker/migrations/20261201_n42_storage_v2_fresh.sql (Storage v2)
- docs/N42_STORAGE_V2.md
- docs/N42-62_DESIGN.md & app/schemas/event_contract.py
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from app.models.alert_event import CiscoAlertEvent
from app.schemas.event_contract import SEVERITY_LABELS
from app.services.cisco_parser import parse_cisco_syslog

STORAGE_SCHEMA_VERSION = "n42-storage-v2 (20261201_n42_storage_v2_fresh.sql)"
TZ_PLUS_7 = timezone(timedelta(hours=7))

CISCO_XR_VALIDATION_SAMPLES: Tuple[Dict[str, str], ...] = (
    {
        "sample_id": "ios_xr_port_down",
        "raw_message": (
            "LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
        ),
        "source_ip": "192.0.2.10",
        "expected_state": "DOWN",
        "expected_event_time": "2026-11-13T02:06:45.781000+00:00",
    },
    {
        "sample_id": "ios_xr_port_up",
        "raw_message": (
            "LC/0/1/CPU0:Nov 13 09:06:45.832 +07: ifmgr[193]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Up"
        ),
        "source_ip": "192.0.2.10",
        "expected_state": "UP",
        "expected_event_time": "2026-11-13T02:06:45.832000+00:00",
    },
)

VALIDATION_QUERY_SQL = """
SELECT
    e.id::text AS event_id,
    e.received_at,
    e.event_time,
    e.time_status,
    e.source_ip,
    e.hostname,
    e.facility,
    e.severity,
    e.vendor,
    e.program,
    e.mnemonic,
    e.category,
    e.normalization_status,
    e.correlation_scope,
    e.message,
    e.attributes,
    e.creator_raw_id::text AS creator_raw_id,
    r.raw_payload,
    r.ingest_source,
    r.parse_status AS raw_parse_status,
    r.event_id::text AS raw_event_id,
    r.event_received_at AS raw_event_received_at
FROM public.events e
JOIN public.raw_syslogs r
  ON r.raw_id = e.creator_raw_id
 AND r.event_id = e.id
 AND r.event_received_at = e.received_at
 AND r.correlation_scope = e.correlation_scope
WHERE e.id = %s::uuid
  AND e.received_at = %s;
""".strip()


@dataclass(frozen=True)
class StorageV2MappedRows:
    """Cặp dữ liệu ánh xạ từ CiscoAlertEvent sang bảng raw_syslogs và events."""

    raw_row: Dict[str, Any]
    event_row: Optional[Dict[str, Any]]


def _resolve_time_status(event: CiscoAlertEvent) -> str:
    """Ánh xạ trạng thái thời gian sang miền giá trị Storage v2 (parsed/inferred/unknown)."""
    if event.timestamp_origin == "PARSED" and not event.timestamp_inferred:
        return "parsed"
    if event.event_timestamp is not None:
        return "inferred"
    return "unknown"


def _resolve_normalization_status(event: CiscoAlertEvent) -> Optional[str]:
    """Ánh xạ parse_status của parser sang normalization_status (success/partial) hoặc None nếu fallback."""
    if event.parse_status == "parsed":
        return "success"
    if event.parse_status == "partial":
        return "partial"
    return None


def map_cisco_event_to_storage_v2(
    event: CiscoAlertEvent,
    *,
    ingest_source: str = "udp",
    correlation_scope: str = "live",
) -> StorageV2MappedRows:
    """Ánh xạ CiscoAlertEvent (N42-23) sang cấu trúc Storage v2 (raw_syslogs + events).

    Quy tắc hợp đồng:
    - Giữ nguyên facility/severity là None khi bản tin thiếu PRI; không tự điền vendor_severity vào severity.
    - Lưu interface, state, card_location, vendor_severity, normalized_severity, severity_label vào attributes JSONB.
    - Lưu raw_payload nguyên trạng ở raw_syslogs (bảng events không chứa cột raw_payload).
    """
    norm_status = _resolve_normalization_status(event)
    if norm_status is None:
        raw_error = (event.parse_error or "").strip() or "fallback"
        raw_row: Dict[str, Any] = {
            "raw_payload": event.raw_payload,
            "received_at": event.received_at,
            "ingest_source": ingest_source,
            "correlation_scope": correlation_scope,
            "source_metadata": {"source_ip": event.source_ip},
            "processing_metadata": {},
            "parse_status": "failed",
            "parse_error": raw_error,
        }
        return StorageV2MappedRows(raw_row=raw_row, event_row=None)

    time_status = _resolve_time_status(event)
    severity_label = SEVERITY_LABELS.get(event.severity, "UNKNOWN") if event.severity is not None else "UNKNOWN"

    attributes: Dict[str, Any] = {
        "schema_version": event.schema_version,
        "interface": event.interface,
        "state": event.state,
        "card_location": event.card_location,
        "vendor_severity": event.vendor_severity,
        "normalized_severity": event.normalized_severity,
        "severity_source": event.severity_source,
        "severity_conflict": event.severity_conflict,
        "severity_label": severity_label,
        "timestamp_origin": event.timestamp_origin,
    }

    raw_row = {
        "raw_payload": event.raw_payload,
        "received_at": event.received_at,
        "ingest_source": ingest_source,
        "correlation_scope": correlation_scope,
        "source_metadata": {"source_ip": event.source_ip},
        "processing_metadata": {},
        "parse_status": norm_status,
        "parse_error": event.parse_error,
    }

    event_row: Dict[str, Any] = {
        "id": str(event.id),
        "received_at": event.received_at,
        "event_time": event.event_timestamp,
        "time_status": time_status,
        "event_type": f"{event.vendor}.{event.category}",
        "correlation_scope": correlation_scope,
        "normalization_status": norm_status,
        "correlation_status": "pending",
        "attributes": attributes,
        "source_metadata": {"source_ip": event.source_ip, "ingest_source": ingest_source},
        "correlation_details": {},
        "source_ip": event.source_ip,
        "hostname": event.hostname,
        "facility": event.facility,
        "severity": event.severity,
        "vendor": event.vendor,
        "program": event.program,
        "mnemonic": event.mnemonic,
        "category": event.category,
        "message": event.message,
    }

    return StorageV2MappedRows(raw_row=raw_row, event_row=event_row)


def persist_cisco_event_v2(
    conn: Any,
    event: CiscoAlertEvent,
    *,
    ingest_source: str = "udp",
    correlation_scope: str = "live",
) -> Tuple[Optional[UUID], datetime, UUID]:
    """Ghi một CiscoAlertEvent vào TimescaleDB Storage v2 theo luồng raw-first.

    - Giao dịch 1: Commit biên nhận vào raw_syslogs (parse_status='pending') trước để bảo toàn bản tin gốc.
    - Giao dịch 2:
      + Nếu event là fallback (event_row is None): cập nhật raw_syslogs sang parse_status='failed',
        không ghi vào bảng events (tránh đưa bản tin chưa parse được vào hàng đợi tương quan).
      + Nếu event đã chuẩn hóa (parsed/partial): ghi vào events rồi cập nhật locator cho raw_syslogs.
      + Nếu ghi events thất bại: rollback giao dịch 2, bản tin gốc tại raw_syslogs vẫn được giữ nguyên.

    Trả về tuple locator: (event_id hoặc None nếu fallback, received_at, creator_raw_id).
    """
    mapped = map_cisco_event_to_storage_v2(
        event,
        ingest_source=ingest_source,
        correlation_scope=correlation_scope,
    )
    raw = mapped.raw_row
    ev = mapped.event_row

    old_autocommit = conn.autocommit
    if old_autocommit:
        conn.autocommit = False
    try:
        # Giao dịch 1: Commit biên nhận raw_syslogs trước để không mất bản tin gốc khi bước sau lỗi
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.raw_syslogs (
                        raw_payload, received_at, ingest_source, correlation_scope,
                        source_metadata, processing_metadata, parse_status
                    )
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, 'pending')
                    RETURNING raw_id;
                    """,
                    (
                        raw["raw_payload"],
                        raw["received_at"],
                        raw["ingest_source"],
                        raw["correlation_scope"],
                        json.dumps(raw["source_metadata"]),
                        json.dumps(raw["processing_metadata"]),
                    ),
                )
                creator_raw_id = UUID(str(cur.fetchone()[0]))
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        # Giao dịch 2: Xử lý fallback hoặc ghi events + cập nhật locator raw_syslogs
        try:
            with conn.cursor() as cur:
                if ev is None:
                    cur.execute(
                        """
                        UPDATE public.raw_syslogs
                        SET parse_status = 'failed',
                            parse_error = %s
                        WHERE raw_id = %s::uuid;
                        """,
                        (raw["parse_error"], str(creator_raw_id)),
                    )
                    conn.commit()
                    return None, event.received_at, creator_raw_id

                cur.execute(
                    """
                    INSERT INTO public.events (
                        id, received_at, creator_raw_id, event_time, time_status,
                        event_type, correlation_scope, normalization_status, correlation_status,
                        attributes, source_metadata, correlation_details,
                        source_ip, hostname, facility, severity,
                        vendor, program, mnemonic, category, message
                    )
                    VALUES (
                        %s::uuid, %s, %s::uuid, %s, %s,
                        %s, %s, %s, %s,
                        %s::jsonb, %s::jsonb, %s::jsonb,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s
                    );
                    """,
                    (
                        ev["id"],
                        ev["received_at"],
                        str(creator_raw_id),
                        ev["event_time"],
                        ev["time_status"],
                        ev["event_type"],
                        ev["correlation_scope"],
                        ev["normalization_status"],
                        ev["correlation_status"],
                        json.dumps(ev["attributes"]),
                        json.dumps(ev["source_metadata"]),
                        json.dumps(ev["correlation_details"]),
                        ev["source_ip"],
                        ev["hostname"],
                        ev["facility"],
                        ev["severity"],
                        ev["vendor"],
                        ev["program"],
                        ev["mnemonic"],
                        ev["category"],
                        ev["message"],
                    ),
                )

                cur.execute(
                    """
                    UPDATE public.raw_syslogs
                    SET parse_status = %s,
                        event_id = %s::uuid,
                        event_received_at = %s
                    WHERE raw_id = %s::uuid;
                    """,
                    (
                        raw["parse_status"],
                        ev["id"],
                        ev["received_at"],
                        str(creator_raw_id),
                    ),
                )
            conn.commit()
            return event.id, event.received_at, creator_raw_id
        except Exception:
            conn.rollback()
            raise
    finally:
        if old_autocommit:
            conn.autocommit = old_autocommit


def fetch_cisco_event_validation_row(
    conn: Any,
    event_id: UUID,
    received_at: datetime,
) -> Optional[Dict[str, Any]]:
    """Truy vấn đối soát một bản ghi từ bảng events qua locator (id, received_at) và raw_syslogs."""
    with conn.cursor() as cur:
        cur.execute(VALIDATION_QUERY_SQL, (str(event_id), received_at))
        row = cur.fetchone()
        if row is None:
            return None
        columns = [desc[0] for desc in cur.description]
        return dict(zip(columns, row))


def validate_cisco_xr_samples_on_db(
    conn: Any,
    *,
    received_at: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Chạy parse, ghi DB và truy vấn đối soát cho 2 mẫu Cisco IOS XR UP/DOWN."""
    recv_ts = received_at or datetime(2026, 11, 13, 2, 6, 46, tzinfo=timezone.utc)
    results: List[Dict[str, Any]] = []

    for sample in CISCO_XR_VALIDATION_SAMPLES:
        parsed = parse_cisco_syslog(
            sample["raw_message"],
            sample["source_ip"],
            received_at=recv_ts,
            source_timezone=TZ_PLUS_7,
        )
        event_id, ev_recv_at, creator_raw_id = persist_cisco_event_v2(conn, parsed)
        assert event_id is not None, f"Mẫu {sample['sample_id']} không tạo được event_id"
        actual = fetch_cisco_event_validation_row(conn, event_id, ev_recv_at)
        assert actual is not None, f"Không tìm thấy bản ghi đối soát qua locator ({event_id}, {ev_recv_at})"

        results.append(
            {
                "sample_id": sample["sample_id"],
                "parsed": parsed,
                "locator": {
                    "id": str(event_id),
                    "received_at": ev_recv_at.isoformat(),
                    "creator_raw_id": str(creator_raw_id),
                },
                "actual": actual,
            }
        )

    return results
