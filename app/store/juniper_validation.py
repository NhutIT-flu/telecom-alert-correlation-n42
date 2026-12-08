"""Ánh xạ và đối chiếu dữ liệu Juniper vMX/vJunos UP/DOWN trên TimescaleDB Storage v2.

Thực hiện cho ticket Jira N42-25 (BE2 - Phạm Tấn Thành).
Căn cứ:
- app/services/juniper_parser.py (N42-68)
- docker/migrations/20261201_n42_storage_v2_fresh.sql (Storage v2)
- docs/N42_STORAGE_V2.md
- docs/N42-62_DESIGN.md & app/schemas/event_contract.py
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from app.models.alert_event import JuniperAlertEvent
from app.schemas.event_contract import SEVERITY_LABELS
from app.services.juniper_parser import parse_juniper_syslog
from app.store.cisco_xr_validation import (
    STORAGE_SCHEMA_VERSION,
    TZ_PLUS_7,
    VALIDATION_QUERY_SQL,
    StorageV2MappedRows,
    _resolve_normalization_status,
    _resolve_time_status,
    fetch_cisco_event_validation_row,
)

__all__ = [
    "JUNIPER_VALIDATION_SAMPLES",
    "STORAGE_SCHEMA_VERSION",
    "TZ_PLUS_7",
    "VALIDATION_QUERY_SQL",
    "StorageV2MappedRows",
    "fetch_juniper_event_validation_row",
    "map_juniper_event_to_storage_v2",
    "persist_juniper_event_v2",
    "validate_juniper_samples_on_db",
]

JUNIPER_VALIDATION_SAMPLES: Tuple[Dict[str, Any], ...] = (
    {
        "sample_id": "juniper_vmx_port_down",
        "device_family": "vMX",
        "raw_message": (
            "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
        ),
        "source_ip": "192.0.2.20",
        "expected_hostname": "MX2010_RE0",
        "expected_interface": "ge-3/2/4",
        "expected_state": "DOWN",
        "expected_if_admin_status": "UP",
        "expected_if_index": 1646,
        "expected_facility": None,
        "expected_severity": None,
        "expected_vendor_severity": 4,
        "expected_normalized_severity": "WARNING",
        "expected_severity_source": "VENDOR",
        "expected_severity_conflict": False,
        "expected_severity_label": "UNKNOWN",
        "expected_time_status": "inferred",
        "expected_event_time": "2026-11-04T16:55:38.522000+00:00",
    },
    {
        "sample_id": "juniper_vmx_port_up",
        "device_family": "vMX",
        "raw_message": (
            "Nov 10 04:40:54.213 2026 MX2010_RE0 mib2d[11256]: "
            "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 568, ifAdminStatus up(1), ifOperStatus up(1), ifName ge-2/2/5"
        ),
        "source_ip": "192.0.2.20",
        "expected_hostname": "MX2010_RE0",
        "expected_interface": "ge-2/2/5",
        "expected_state": "UP",
        "expected_if_admin_status": "UP",
        "expected_if_index": 568,
        "expected_facility": None,
        "expected_severity": None,
        "expected_vendor_severity": 5,
        "expected_normalized_severity": "INFO",
        "expected_severity_source": "VENDOR",
        "expected_severity_conflict": False,
        "expected_severity_label": "UNKNOWN",
        "expected_time_status": "inferred",
        "expected_event_time": "2026-11-09T21:40:54.213000+00:00",
    },
    {
        "sample_id": "juniper_vmx_admin_testing_oper_down",
        "device_family": "vMX",
        "raw_message": (
            "Nov 11 08:15:05.200 2026 MX2010_RE0 mib2d[11256]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 569, ifAdminStatus testing(3), "
            "ifOperStatus down(2), ifName ge-2/2/6"
        ),
        "source_ip": "192.0.2.20",
        "expected_hostname": "MX2010_RE0",
        "expected_interface": "ge-2/2/6",
        "expected_state": "DOWN",
        "expected_if_admin_status": "TESTING",
        "expected_if_index": 569,
        "expected_facility": None,
        "expected_severity": None,
        "expected_vendor_severity": 4,
        "expected_normalized_severity": "WARNING",
        "expected_severity_source": "VENDOR",
        "expected_severity_conflict": False,
        "expected_severity_label": "UNKNOWN",
        "expected_time_status": "inferred",
        "expected_event_time": "2026-11-11T01:15:05.200000+00:00",
    },
    {
        "sample_id": "juniper_vjunos_pri_conflict",
        "device_family": "vJunos",
        "raw_message": (
            "<134>Nov 11 08:15:30.500 2026 +07:00 vjunos-pe-01 mib2d[3200]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 803, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-0/0/3"
        ),
        "source_ip": "192.0.2.21",
        "expected_hostname": "vjunos-pe-01",
        "expected_interface": "ge-0/0/3",
        "expected_state": "DOWN",
        "expected_if_admin_status": "UP",
        "expected_if_index": 803,
        "expected_facility": 16,
        "expected_severity": 6,
        "expected_vendor_severity": 4,
        "expected_normalized_severity": "INFO",
        "expected_severity_source": "PRI",
        "expected_severity_conflict": True,
        "expected_severity_label": "INFORMATIONAL",
        "expected_time_status": "parsed",
        "expected_event_time": "2026-11-11T01:15:30.500000+00:00",
    },
)


def map_juniper_event_to_storage_v2(
    event: JuniperAlertEvent,
    *,
    ingest_source: str = "udp",
    correlation_scope: str = "live",
) -> StorageV2MappedRows:
    """Ánh xạ JuniperAlertEvent (N42-68) sang cấu trúc Storage v2 (raw_syslogs + events).

    Quy tắc hợp đồng:
    - Giữ nguyên facility/severity là None khi bản tin thiếu PRI; không tự điền vendor_severity vào severity.
    - Lưu interface (ifName), state (ifOperStatus), if_admin_status (ifAdminStatus), if_index (ifIndex),
      vendor_severity, normalized_severity, severity_source, severity_conflict, severity_label vào attributes JSONB.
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
        "if_admin_status": event.if_admin_status,
        "if_index": event.if_index,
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


def persist_juniper_event_v2(
    conn: Any,
    event: JuniperAlertEvent,
    *,
    ingest_source: str = "udp",
    correlation_scope: str = "live",
) -> Tuple[Optional[UUID], datetime, UUID]:
    """Ghi một JuniperAlertEvent vào TimescaleDB Storage v2 theo luồng raw-first.

    - Giao dịch 1: Commit biên nhận vào raw_syslogs (parse_status='pending') trước để không mất bản tin gốc.
    - Giao dịch 2:
      + Nếu event là fallback (event_row is None): cập nhật raw_syslogs sang parse_status='failed',
        không ghi vào bảng events.
      + Nếu event đã chuẩn hóa (parsed/partial): ghi vào events rồi cập nhật locator cho raw_syslogs.
      + Nếu ghi events thất bại: rollback giao dịch 2, bản tin gốc tại raw_syslogs vẫn được giữ nguyên.

    Trả về tuple locator: (event_id hoặc None nếu fallback, received_at, creator_raw_id).
    """
    mapped = map_juniper_event_to_storage_v2(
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
        # Giao dịch 1: Commit biên nhận raw_syslogs trước để bảo toàn bản tin gốc nếu bước sau lỗi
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


def fetch_juniper_event_validation_row(
    conn: Any,
    event_id: UUID,
    received_at: datetime,
) -> Optional[Dict[str, Any]]:
    """Truy vấn đối soát một bản ghi từ bảng events qua locator (id, received_at) và raw_syslogs."""
    return fetch_cisco_event_validation_row(conn, event_id, received_at)


def validate_juniper_samples_on_db(
    conn: Any,
    *,
    received_at: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Chạy parse, ghi DB và truy vấn đối soát cho các mẫu Juniper vMX/vJunos UP/DOWN."""
    recv_ts = received_at or datetime(2026, 11, 11, 2, 0, 0, tzinfo=timezone.utc)
    results: List[Dict[str, Any]] = []

    for sample in JUNIPER_VALIDATION_SAMPLES:
        parsed = parse_juniper_syslog(
            sample["raw_message"],
            sample["source_ip"],
            received_at=recv_ts,
            source_timezone=TZ_PLUS_7,
        )
        event_id, ev_recv_at, creator_raw_id = persist_juniper_event_v2(conn, parsed)
        assert event_id is not None, f"Mẫu {sample['sample_id']} không tạo được event_id"
        actual = fetch_juniper_event_validation_row(conn, event_id, ev_recv_at)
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
