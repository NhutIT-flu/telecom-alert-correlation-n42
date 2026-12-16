"""Ghi cảnh báo theo lô vào TimescaleDB Storage v2 (raw-first) cho ticket N42-31.

Căn cứ:
- docker/migrations/20261201_n42_storage_v2_fresh.sql
- docs/N42_STORAGE_V2.md
- app/models/alert_event.py
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID, uuid4

import psycopg2
from psycopg2.extras import execute_values

from app.models.alert_event import AlertEvent
from app.schemas.event_contract import SEVERITY_LABELS

VALID_INGEST_SOURCES = frozenset({"udp", "api", "file"})
FINALIZED_RAW_STATUSES = frozenset({"success", "partial", "failed", "reused"})
NORMALIZATION_SCHEMA_VERSION = 1

_EXTRA_ATTRIBUTE_FIELDS: Tuple[str, ...] = (
    "interface",
    "state",
    "card_location",
    "vendor_severity",
    "normalized_severity",
    "severity_source",
    "severity_conflict",
    "timestamp_origin",
    "timestamp_marker",
    "if_admin_status",
    "if_index",
    "duplicate_ip",
    "mac_address",
)


@dataclass(frozen=True)
class StorageV2BatchItem:
    """Một bản ghi chuẩn bị ghi theo lô vào Storage v2 (raw_syslogs + events)."""

    raw_id: UUID
    event_id: Optional[UUID]
    received_at: datetime
    raw_row: Dict[str, Any]
    event_row: Optional[Dict[str, Any]]


@dataclass(frozen=True)
class PendingRawRecord:
    """Bản ghi raw_syslogs còn trạng thái pending cần phục hồi sau restart."""

    raw_id: UUID
    raw_payload: str
    source_ip: str
    received_at: datetime
    ingest_source: str


@dataclass(frozen=True)
class BatchPersistResult:
    """Kết quả ghi lô và đối soát ID sau khi transaction đã commit."""

    persisted_locators: Tuple[Tuple[UUID, datetime, UUID], ...]
    failed_raw_ids: Tuple[UUID, ...]
    newly_committed_events: int
    newly_committed_fallbacks: int
    reconciled_duplicates: int

    @property
    def total_accounted(self) -> int:
        return self.newly_committed_events + self.newly_committed_fallbacks + self.reconciled_duplicates


def _resolve_time_status(event: AlertEvent) -> str:
    """Ánh xạ trạng thái thời gian sang miền giá trị Storage v2 (parsed/inferred/unknown).

    Khi parser dùng giờ nhận thay thế (RECEIVED_FALLBACK) hoặc bản tin fallback,
    không suy diễn thành giờ nguồn mà phải đặt time_status='unknown' (và event_time=NULL).
    """
    timestamp_origin = getattr(event, "timestamp_origin", None)
    if timestamp_origin == "RECEIVED_FALLBACK" or event.parse_status == "fallback":
        return "unknown"
    if timestamp_origin == "PARSED" and not event.timestamp_inferred:
        return "parsed"
    if event.event_timestamp is not None:
        return "inferred"
    return "unknown"


def _resolve_normalization_status(event: AlertEvent) -> Optional[str]:
    """Ánh xạ parse_status sang normalization_status Storage v2 hoặc None nếu fallback."""
    if event.parse_status == "parsed":
        return "success"
    if event.parse_status == "partial":
        return "partial"
    return None


def _is_interface_state_change(event: AlertEvent) -> bool:
    """Xác định sự kiện có đủ cặp (interface, state UP/DOWN) cho luật LinkFlap của engine tương quan."""
    interface = getattr(event, "interface", None)
    state = getattr(event, "state", None)
    return isinstance(interface, str) and bool(interface.strip()) and state in ("UP", "DOWN")


def _resolve_event_type(event: AlertEvent) -> str:
    """Ánh xạ event_type theo hợp đồng với correlation engine (LinkFlap -> interface_state_change)."""
    if _is_interface_state_change(event):
        return "interface_state_change"
    return f"{event.vendor}.{event.category}"


def _build_event_attributes(event: AlertEvent) -> Dict[str, Any]:
    """Trích xuất thuộc tính mở rộng và chuẩn hóa trường tương quan vào attributes JSONB."""
    severity_label = SEVERITY_LABELS.get(event.severity, "UNKNOWN") if event.severity is not None else "UNKNOWN"
    attributes: Dict[str, Any] = {
        "schema_version": event.schema_version,
        "severity_label": severity_label,
    }
    for field_name in _EXTRA_ATTRIBUTE_FIELDS:
        if hasattr(event, field_name):
            value = getattr(event, field_name)
            if value is not None or field_name == "severity_conflict":
                attributes[field_name] = value
    if _is_interface_state_change(event):
        attributes["interface_name"] = getattr(event, "interface")
        attributes["interface_state"] = getattr(event, "state")
        interface_layer = getattr(event, "interface_layer", None)
        if interface_layer is not None:
            attributes["interface_layer"] = interface_layer
    return attributes


def map_alert_event_to_storage_v2(
    event: AlertEvent,
    *,
    ingest_source: str = "udp",
    correlation_scope: str = "live",
    raw_id: Optional[UUID] = None,
) -> StorageV2BatchItem:
    """Ánh xạ AlertEvent (và các lớp con) sang cặp bản ghi Storage v2 với raw_id cố định để đối soát retry."""
    if ingest_source not in VALID_INGEST_SOURCES:
        raise ValueError(f"ingest_source không hợp lệ cho Storage v2: '{ingest_source}'")

    assigned_raw_id = raw_id or uuid4()
    norm_status = _resolve_normalization_status(event)
    source_metadata = {
        "source_ip": event.source_ip,
        "ingest_source": ingest_source,
        "normalization_schema_version": NORMALIZATION_SCHEMA_VERSION,
        "parser_revision": f"{event.vendor}-normalizer-v1",
    }

    if norm_status is None:
        raw_error = (event.parse_error or "").strip() or "fallback"
        raw_row: Dict[str, Any] = {
            "raw_id": str(assigned_raw_id),
            "raw_payload": event.raw_payload,
            "received_at": event.received_at,
            "ingest_source": ingest_source,
            "correlation_scope": correlation_scope,
            "source_metadata": source_metadata,
            "processing_metadata": {},
            "parse_status": "failed",
            "parse_error": raw_error,
        }
        return StorageV2BatchItem(
            raw_id=assigned_raw_id,
            event_id=None,
            received_at=event.received_at,
            raw_row=raw_row,
            event_row=None,
        )

    time_status = _resolve_time_status(event)
    event_time = None if time_status == "unknown" else event.event_timestamp

    raw_row = {
        "raw_id": str(assigned_raw_id),
        "raw_payload": event.raw_payload,
        "received_at": event.received_at,
        "ingest_source": ingest_source,
        "correlation_scope": correlation_scope,
        "source_metadata": source_metadata,
        "processing_metadata": {},
        "parse_status": norm_status,
        "parse_error": event.parse_error,
    }
    event_row: Dict[str, Any] = {
        "id": str(event.id),
        "received_at": event.received_at,
        "creator_raw_id": str(assigned_raw_id),
        "event_time": event_time,
        "time_status": time_status,
        "event_type": _resolve_event_type(event),
        "correlation_scope": correlation_scope,
        "normalization_status": norm_status,
        "correlation_status": "pending",
        "attributes": _build_event_attributes(event),
        "source_metadata": source_metadata,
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
    return StorageV2BatchItem(
        raw_id=assigned_raw_id,
        event_id=event.id,
        received_at=event.received_at,
        raw_row=raw_row,
        event_row=event_row,
    )


def open_db_connection(dsn: str) -> Any:
    """Mở kết nối PostgreSQL/TimescaleDB đồng bộ với autocommit=False."""
    conn = psycopg2.connect(dsn)
    conn.autocommit = False
    return conn


def close_db_connection_quietly(conn: Optional[Any]) -> None:
    """Đóng kết nối DB an toàn khi dọn dẹp hoặc reset sau lỗi."""
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


class TimescaleBatchEventStore:
    """Ghi theo lô raw-first xuống Storage v2 với đối soát ID chống trùng khi retry."""

    def persist_batch(self, conn: Any, items: Sequence[StorageV2BatchItem]) -> BatchPersistResult:
        """Ghi một lô StorageV2BatchItem theo 2 giao dịch raw-first và đối soát trạng thái khi retry.

        - Giao dịch 1: Ghi biên nhận `raw_syslogs` (ON CONFLICT (raw_id) DO NOTHING) rồi commit.
        - Giao dịch 2: Khóa các hàng `raw_syslogs` theo `raw_id`, chỉ chèn `events` và cập nhật
          những hàng còn `parse_status='pending'`, bỏ qua hàng đã hoàn tất từ lần commit trước
          (xử lý trường hợp commit không rõ kết quả).
        """
        if not items:
            return BatchPersistResult(
                persisted_locators=(),
                failed_raw_ids=(),
                newly_committed_events=0,
                newly_committed_fallbacks=0,
                reconciled_duplicates=0,
            )

        if getattr(conn, "autocommit", False):
            conn.autocommit = False

        # Giao dịch 1: Đảm bảo toàn bộ raw_syslogs trong lô được lưu trước (idempotent theo raw_id)
        raw_values = [
            (
                item.raw_row["raw_id"],
                item.raw_row["raw_payload"],
                item.raw_row["received_at"],
                item.raw_row["ingest_source"],
                item.raw_row["correlation_scope"],
                json.dumps(item.raw_row["source_metadata"]),
                json.dumps(item.raw_row["processing_metadata"]),
                "pending",
            )
            for item in items
        ]
        try:
            with conn.cursor() as cur:
                execute_values(
                    cur,
                    """
                    INSERT INTO public.raw_syslogs (
                        raw_id, raw_payload, received_at, ingest_source,
                        correlation_scope, source_metadata, processing_metadata, parse_status
                    )
                    VALUES %s
                    ON CONFLICT (raw_id) DO NOTHING;
                    """,
                    raw_values,
                    template="(%s::uuid, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)",
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        # Giao dịch 2: Đối soát trạng thái hiện tại, ghi events cho bản ghi còn pending và cập nhật raw_syslogs
        raw_ids_str = [str(item.raw_id) for item in items]
        persisted_locators: List[Tuple[UUID, datetime, UUID]] = []
        failed_raw_ids: List[UUID] = []
        newly_committed_events = 0
        newly_committed_fallbacks = 0
        reconciled_duplicates = 0

        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT raw_id::text, parse_status, event_id::text, event_received_at
                    FROM public.raw_syslogs
                    WHERE raw_id = ANY(%s::uuid[])
                    FOR UPDATE;
                    """,
                    (raw_ids_str,),
                )
                existing_rows = {row[0]: (row[1], row[2], row[3]) for row in cur.fetchall()}

                pending_event_items: List[StorageV2BatchItem] = []
                pending_fallback_items: List[StorageV2BatchItem] = []

                for item in items:
                    key = str(item.raw_id)
                    state = existing_rows.get(key)
                    if state is None:
                        raise RuntimeError(f"Thiếu biên nhận raw_syslogs cho raw_id={key} sau giao dịch 1")
                    status, existing_event_id, existing_received_at = state
                    if status in FINALIZED_RAW_STATUSES:
                        reconciled_duplicates += 1
                        if existing_event_id is not None and existing_received_at is not None:
                            persisted_locators.append((UUID(str(existing_event_id)), existing_received_at, item.raw_id))
                        elif status == "failed":
                            failed_raw_ids.append(item.raw_id)
                        continue

                    if item.event_row is not None:
                        pending_event_items.append(item)
                    else:
                        pending_fallback_items.append(item)

                if pending_event_items:
                    hostnames = sorted(
                        {
                            it.event_row["hostname"]
                            for it in pending_event_items
                            if it.event_row is not None and it.event_row.get("hostname")
                        }
                    )
                    device_ids_by_hostname: Dict[str, str] = {}
                    if hostnames:
                        execute_values(
                            cur,
                            """
                            INSERT INTO public.devices (hostname, source_metadata)
                            VALUES %s
                            ON CONFLICT (hostname) DO NOTHING;
                            """,
                            [(h, json.dumps({"managed_by": "n42-batch-writer"})) for h in hostnames],
                            template="(%s, %s::jsonb)",
                        )
                        cur.execute(
                            """
                            SELECT hostname, id::text
                            FROM public.devices
                            WHERE hostname = ANY(%s);
                            """,
                            (hostnames,),
                        )
                        device_ids_by_hostname = {row[0]: row[1] for row in cur.fetchall()}

                    event_values = [
                        (
                            it.event_row["id"],
                            it.event_row["received_at"],
                            it.event_row["creator_raw_id"],
                            it.event_row["event_time"],
                            it.event_row["time_status"],
                            device_ids_by_hostname.get(it.event_row["hostname"]),
                            it.event_row["event_type"],
                            it.event_row["correlation_scope"],
                            it.event_row["normalization_status"],
                            it.event_row["correlation_status"],
                            json.dumps(it.event_row["attributes"]),
                            json.dumps(it.event_row["source_metadata"]),
                            json.dumps(it.event_row["correlation_details"]),
                            it.event_row["source_ip"],
                            it.event_row["hostname"],
                            it.event_row["facility"],
                            it.event_row["severity"],
                            it.event_row["vendor"],
                            it.event_row["program"],
                            it.event_row["mnemonic"],
                            it.event_row["category"],
                            it.event_row["message"],
                        )
                        for it in pending_event_items
                        if it.event_row is not None
                    ]
                    execute_values(
                        cur,
                        """
                        INSERT INTO public.events (
                            id, received_at, creator_raw_id, event_time, time_status,
                            device_id, event_type, correlation_scope, normalization_status, correlation_status,
                            attributes, source_metadata, correlation_details,
                            source_ip, hostname, facility, severity,
                            vendor, program, mnemonic, category, message
                        )
                        VALUES %s;
                        """,
                        event_values,
                        template=(
                            "(%s::uuid, %s, %s::uuid, %s, %s, "
                            "%s::uuid, %s, %s, %s, %s, "
                            "%s::jsonb, %s::jsonb, %s::jsonb, "
                            "%s, %s, %s, %s, "
                            "%s, %s, %s, %s, %s)"
                        ),
                    )

                    raw_link_values = [
                        (
                            str(it.raw_id),
                            it.raw_row["parse_status"],
                            it.event_row["id"],
                            it.event_row["received_at"],
                        )
                        for it in pending_event_items
                        if it.event_row is not None
                    ]
                    execute_values(
                        cur,
                        """
                        UPDATE public.raw_syslogs AS r
                        SET parse_status = v.parse_status,
                            event_id = v.event_id,
                            event_received_at = v.event_received_at
                        FROM (VALUES %s) AS v(raw_id, parse_status, event_id, event_received_at)
                        WHERE r.raw_id = v.raw_id
                          AND r.parse_status = 'pending';
                        """,
                        raw_link_values,
                        template="(%s::uuid, %s, %s::uuid, %s)",
                    )
                    newly_committed_events = len(pending_event_items)
                    live_outbox_locators: List[Tuple[UUID, datetime]] = []
                    for it in pending_event_items:
                        if it.event_id is not None:
                            persisted_locators.append((it.event_id, it.received_at, it.raw_id))
                            if it.event_row is not None and it.event_row.get("correlation_scope") == "live":
                                live_outbox_locators.append((it.event_id, it.received_at))
                    if live_outbox_locators and os.getenv("N42_ENABLE_EVENT_STREAM", "false").lower() in (
                        "true",
                        "1",
                        "yes",
                    ):
                        from app.store.event_stream import record_outbox_events

                        record_outbox_events(cur, live_outbox_locators)

                if pending_fallback_items:
                    fallback_values = [(str(it.raw_id), it.raw_row["parse_error"]) for it in pending_fallback_items]
                    execute_values(
                        cur,
                        """
                        UPDATE public.raw_syslogs AS r
                        SET parse_status = 'failed',
                            parse_error = v.parse_error
                        FROM (VALUES %s) AS v(raw_id, parse_error)
                        WHERE r.raw_id = v.raw_id
                          AND r.parse_status = 'pending';
                        """,
                        fallback_values,
                        template="(%s::uuid, %s)",
                    )
                    newly_committed_fallbacks = len(pending_fallback_items)
                    for it in pending_fallback_items:
                        failed_raw_ids.append(it.raw_id)

            conn.commit()
        except Exception:
            conn.rollback()
            raise

        return BatchPersistResult(
            persisted_locators=tuple(persisted_locators),
            failed_raw_ids=tuple(failed_raw_ids),
            newly_committed_events=newly_committed_events,
            newly_committed_fallbacks=newly_committed_fallbacks,
            reconciled_duplicates=reconciled_duplicates,
        )

    def fetch_pending_raw_syslogs(
        self,
        conn: Any,
        *,
        correlation_scope: str = "live",
        limit: int = 100,
    ) -> List[PendingRawRecord]:
        """Đọc các biên nhận raw_syslogs còn pending để phục hồi vào events sau khi worker restart."""
        if limit < 1:
            return []
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT raw_id::text, raw_payload, COALESCE(source_metadata->>'source_ip', '0.0.0.0'),
                       received_at, ingest_source
                FROM public.raw_syslogs
                WHERE correlation_scope = %s
                  AND parse_status = 'pending'
                ORDER BY received_at ASC, raw_id ASC
                LIMIT %s;
                """,
                (correlation_scope, limit),
            )
            rows = cur.fetchall()
        conn.rollback()
        return [
            PendingRawRecord(
                raw_id=UUID(str(row[0])),
                raw_payload=str(row[1]),
                source_ip=str(row[2] or "0.0.0.0"),
                received_at=row[3],
                ingest_source=str(row[4]),
            )
            for row in rows
        ]

    def mark_raw_syslogs_failed(self, conn: Any, failed_items: Sequence[Tuple[UUID, str]]) -> int:
        """Cập nhật các raw_syslogs lỗi dữ liệu cố định sang parse_status='failed' kèm lý do để không chặn backlog."""
        if not failed_items:
            return 0
        if getattr(conn, "autocommit", False):
            conn.autocommit = False

        values = []
        for raw_id, reason in failed_items:
            clean_reason = (reason or "").strip() or "permanent_data_error"
            # Rút gọn lý do để an toàn khi lưu vào parse_error
            values.append((str(raw_id), clean_reason[:500]))

        try:
            with conn.cursor() as cur:
                execute_values(
                    cur,
                    """
                    UPDATE public.raw_syslogs AS r
                    SET parse_status = 'failed',
                        parse_error = v.parse_error
                    FROM (VALUES %s) AS v(raw_id, parse_error)
                    WHERE r.raw_id = v.raw_id
                      AND r.parse_status = 'pending';
                    """,
                    values,
                    template="(%s::uuid, %s)",
                )
                updated = getattr(cur, "rowcount", len(values))
            conn.commit()
            return int(updated if updated is not None and updated >= 0 else len(values))
        except Exception:
            conn.rollback()
            raise

    def get_raw_syslogs_states(
        self,
        conn: Any,
        raw_ids: Sequence[UUID],
    ) -> Dict[UUID, Tuple[str, Optional[UUID], Optional[datetime]]]:
        """Đối soát trạng thái thực tế của các raw_id trên DB (parse_status, event_id, event_received_at)."""
        if not raw_ids:
            return {}
        raw_ids_str = [str(rid) for rid in raw_ids]
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT raw_id::text, parse_status, event_id::text, event_received_at
                FROM public.raw_syslogs
                WHERE raw_id = ANY(%s::uuid[]);
                """,
                (raw_ids_str,),
            )
            rows = cur.fetchall()
        conn.rollback()
        result: Dict[UUID, Tuple[str, Optional[UUID], Optional[datetime]]] = {}
        for rid_str, status, eid_str, ev_rec_at in rows:
            result[UUID(str(rid_str))] = (
                str(status),
                UUID(str(eid_str)) if eid_str is not None else None,
                ev_rec_at,
            )
        return result

    def quarantine_raw_syslog(self, conn: Any, item: StorageV2BatchItem, reason: str) -> str:
        """Ghi trực tiếp bản ghi raw lỗi cố định vào raw_syslogs ở trạng thái failed để cách ly và truy vết."""
        if getattr(conn, "autocommit", False):
            conn.autocommit = False
        clean_reason = (reason or "").strip() or "permanent_data_error"
        r = item.raw_row
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.raw_syslogs (
                        raw_id, raw_payload, received_at, ingest_source,
                        correlation_scope, source_metadata, processing_metadata,
                        parse_status, parse_error
                    )
                    VALUES (%s::uuid, %s, %s, %s, %s, %s::jsonb, %s::jsonb, 'failed', %s)
                    ON CONFLICT (raw_id) DO UPDATE
                    SET parse_status = 'failed',
                        parse_error = EXCLUDED.parse_error
                    WHERE public.raw_syslogs.parse_status = 'pending'
                    RETURNING parse_status;
                    """,
                    (
                        r["raw_id"],
                        r["raw_payload"],
                        r["received_at"],
                        r["ingest_source"],
                        r["correlation_scope"],
                        json.dumps(r["source_metadata"]),
                        json.dumps(r["processing_metadata"]),
                        clean_reason[:500],
                    ),
                )
                row = cur.fetchone()
            conn.commit()
            return str(row[0]) if row is not None else "conflict_finalized"
        except Exception:
            conn.rollback()
            raise
