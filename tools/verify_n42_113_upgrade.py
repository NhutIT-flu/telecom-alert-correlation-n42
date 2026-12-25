"""Script kiểm chứng nâng cấp migration Storage v2 trên dữ liệu hiện hữu (Ticket N42-113 - BE2).

Thực hiện tự động trên các container TimescaleDB cô lập (không chạm DB/volume gốc):
  1. Kịch bản A (Bản sao volume lab hiện hữu): Clone chỉ đọc từ volume
     `telecom-alert-correlation-n42_n42-db-data` (nếu có trên máy) sang volume tạm,
     chụp snapshot trước, chạy nâng cấp đầy đủ chuỗi migration + `init-app-role.sh`,
     đối soát dữ liệu/schema sau nâng cấp và kiểm tra chạy lại idempotent.
  2. Kịch bản B (DB lab cô lập đa chunk có đủ dữ liệu liên kết): Khởi tạo từ baseline
     `20261201_n42_storage_v2_fresh.sql`, nạp dữ liệu giả lập RFC 1918 trên toàn bộ
     9 bảng (gồm 3 chunk ngày trên `events`, đủ trạng thái `raw_syslogs`, `alerts` mở/đóng,
     `alert_events` active/invalidated, `alert_state_history`, `rule_group_states`),
     nâng cấp qua toàn bộ 9 bước + `init-app-role.sh`, restart container, đối soát
     trước/sau, kiểm tra trigger/constraint mới và kiểm tra chạy lại (runner + raw SQL
     + chặn sai lệch checksum).
  3. Kịch bản C (Mô phỏng lỗi migration & khôi phục nhất quán trên bản sao):
     Sao lưu `pg_dump -Fc` trước nâng cấp, tiêm lỗi SQL ở bước thứ 5 sau khi bước 1..4
     đã commit, xác nhận rollback nguyên tử bước 5 & trạng thái version dừng ở bước 4,
     kiểm chứng cả 2 nhánh phục hồi: (C1) restore `pg_dump` về đúng bản baseline trước
     nâng cấp theo runbook TimescaleDB và (C2) sửa lỗi rồi chạy tiếp từ bước 5 tới đích.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional
import uuid

import psycopg2

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.store.migration_runner import (  # noqa: E402
    MigrationChecksumError,
    MigrationExecutionError,
    MigrationSpec,
    STORAGE_V2_MIGRATIONS,
    collect_reconciliation_snapshot,
    compare_pre_post_snapshots,
    get_recorded_migrations,
    run_storage_v2_migrations,
    serialize_outcomes,
)

COMPOSE_PATH = ROOT / "docker-compose.yml"
RECONCILE_SQL_PATH = ROOT / "docs" / "evidence" / "N42-113" / "reconcile_storage_v2.sql"
FRESH_SCHEMA_PATH = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_fresh.sql"
VERIFY_SCHEMA_PATH = ROOT / "docker" / "migrations" / "20261201_n42_storage_v2_verify.sql"
INIT_APP_ROLE_PATH = ROOT / "docker" / "init-app-role.sh"
EXISTING_LAB_VOLUME = "telecom-alert-correlation-n42_n42-db-data"

PINNED_IMAGE = re.search(
    r"^\s+image:\s+(timescale/timescaledb:\S+)$",
    COMPOSE_PATH.read_text(encoding="utf-8"),
    re.MULTILINE,
)[1]


class TranscriptRecorder:
    """Ghi nhật ký lệnh và kết quả đã che thông tin xác thực."""

    def __init__(self) -> None:
        self.lines: List[str] = []

    def section(self, title: str) -> None:
        stamp = datetime.now(timezone.utc).isoformat()
        self.lines.append("=" * 78)
        self.lines.append(f"[{stamp}] {title}")
        self.lines.append("=" * 78)

    def note(self, message: str) -> None:
        self.lines.append(message.rstrip())

    def render(self) -> str:
        return "\n".join(line.rstrip() for line in self.lines) + "\n"


def run_docker(*args: str, check: bool = True, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_postgres_tcp(host: str, port: int, user: str, secret: str, dbname: str, timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_err: Optional[Exception] = None
    while time.monotonic() < deadline:
        try:
            conn = psycopg2.connect(host=host, port=port, user=user, password=secret, dbname=dbname, connect_timeout=3)
            conn.close()
            return
        except psycopg2.Error as exc:
            last_err = exc
            time.sleep(0.5)
    raise RuntimeError(f"PostgreSQL trên {host}:{port}/{dbname} chưa sẵn sàng sau {timeout_s}s: {last_err}")


def wait_for_local_pg_isready(container: str, user: str, dbname: str, timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = run_docker("exec", container, "pg_isready", "-U", user, "-d", dbname, check=False)
        if res.returncode == 0:
            return
        time.sleep(0.5)
    logs = run_docker("logs", container, check=False)
    raise RuntimeError(f"Container {container} không healthy:\n{logs.stdout}\n{logs.stderr}")


def docker_volume_exists(volume_name: str) -> bool:
    res = run_docker("volume", "inspect", volume_name, check=False)
    return res.returncode == 0


def run_reconcile_sql_in_container(container: str, user: str, dbname: str) -> str:
    run_docker("cp", str(RECONCILE_SQL_PATH), f"{container}:/tmp/reconcile_storage_v2.sql")
    res = run_docker(
        "exec",
        container,
        "psql",
        "-X",
        "-U",
        user,
        "-d",
        dbname,
        "-v",
        "ON_ERROR_STOP=1",
        "-f",
        "/tmp/reconcile_storage_v2.sql",
    )
    run_docker("exec", container, "rm", "-f", "/tmp/reconcile_storage_v2.sql", check=False)
    return res.stdout


def apply_app_role_script(container: str, owner_user: str, dbname: str, app_user: str, app_secret: str) -> str:
    run_docker("cp", str(INIT_APP_ROLE_PATH), f"{container}:/tmp/init-app-role.sh")
    res = run_docker(
        "exec",
        "-e",
        f"POSTGRES_USER={owner_user}",
        "-e",
        f"POSTGRES_DB={dbname}",
        "-e",
        f"N42_APP_USER={app_user}",
        "-e",
        f"N42_APP_PASSWORD={app_secret}",
        container,
        "sh",
        "/tmp/init-app-role.sh",
    )
    run_docker("exec", container, "rm", "-f", "/tmp/init-app-role.sh", check=False)
    return res.stdout


def verify_app_role_permissions(host: str, port: int, dbname: str, app_user: str, app_secret: str) -> Dict[str, Any]:
    """Xác minh quyền tối thiểu của role ứng dụng sau nâng cấp Storage v2."""
    checks: Dict[str, Any] = {}
    conn = psycopg2.connect(host=host, port=port, user=app_user, password=app_secret, dbname=dbname)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT current_user, current_database();")
            checks["connected_as"] = list(cur.fetchone())

            cur.execute("SELECT count(*) FROM public.events;")
            checks["can_select_events_count"] = int(cur.fetchone()[0])

            cur.execute("SELECT count(*) FROM public.event_stream_outbox;")
            checks["can_select_event_outbox_count"] = int(cur.fetchone()[0])

            # Thử TRUNCATE public.events -> phải bị từ chối (42501 insufficient_privilege)
            try:
                cur.execute("TRUNCATE public.events;")
                checks["truncate_events_denied"] = False
            except psycopg2.Error as exc:
                checks["truncate_events_denied"] = exc.pgcode == "42501"
                checks["truncate_events_sqlstate"] = exc.pgcode

            # Thử DELETE trên public.raw_syslogs -> phải bị từ chối (42501)
            try:
                cur.execute("DELETE FROM public.raw_syslogs WHERE false;")
                checks["delete_raw_syslogs_denied"] = False
            except psycopg2.Error as exc:
                checks["delete_raw_syslogs_denied"] = exc.pgcode == "42501"
                checks["delete_raw_syslogs_sqlstate"] = exc.pgcode

            # Thử UPDATE trên public.n42_security_audit -> phải bị từ chối (42501)
            try:
                cur.execute("UPDATE public.n42_security_audit SET decision = 'tamper' WHERE false;")
                checks["update_security_audit_denied"] = False
            except psycopg2.Error as exc:
                checks["update_security_audit_denied"] = exc.pgcode == "42501"
                checks["update_security_audit_sqlstate"] = exc.pgcode

            # Thử ghi vào n42_meta.schema_migrations -> phải bị từ chối (42501)
            try:
                cur.execute("SELECT count(*) FROM n42_meta.schema_migrations;")
                checks["app_role_cannot_access_n42_meta"] = False
            except psycopg2.Error as exc:
                checks["app_role_cannot_access_n42_meta"] = exc.pgcode == "42501"
                checks["n42_meta_sqlstate"] = exc.pgcode

            # DELETE retention trên outbox được phép theo init-app-role.sh
            cur.execute("DELETE FROM public.event_stream_outbox WHERE publish_sequence < 0;")
            checks["can_delete_expired_event_outbox"] = True
            cur.execute("DELETE FROM public.alert_stream_outbox WHERE publish_sequence < 0;")
            checks["can_delete_expired_alert_outbox"] = True
    finally:
        conn.close()

    checks["passed"] = bool(
        checks.get("truncate_events_denied")
        and checks.get("delete_raw_syslogs_denied")
        and checks.get("update_security_audit_denied")
        and checks.get("app_role_cannot_access_n42_meta")
        and checks.get("can_delete_expired_event_outbox")
        and checks.get("can_delete_expired_alert_outbox")
    )
    return checks


def seed_synthetic_baseline_dataset(conn: Any) -> Dict[str, Any]:
    """Nạp dữ liệu giả lập RFC 1918 (10.10.x.x) đầy đủ 9 bảng trên baseline 20261201."""
    dev1 = "11111111-1111-4111-8111-111111111101"
    dev2 = "11111111-1111-4111-8111-111111111102"

    raw_s1 = "22222222-2222-4222-8222-222222222201"
    raw_s2 = "22222222-2222-4222-8222-222222222202"
    raw_p3 = "22222222-2222-4222-8222-222222222203"
    raw_r4 = "22222222-2222-4222-8222-222222222204"
    raw_f5 = "22222222-2222-4222-8222-222222222205"
    raw_w6 = "22222222-2222-4222-8222-222222222206"
    raw_rep7 = "22222222-2222-4222-8222-222222222207"

    ev1 = "33333333-3333-4333-8333-333333333301"
    ev2 = "33333333-3333-4333-8333-333333333302"
    ev3 = "33333333-3333-4333-8333-333333333303"
    ev_rep = "33333333-3333-4333-8333-333333333307"

    rule_custom = "44444444-4444-4444-8444-444444444401"
    alert_open = "55555555-5555-4555-8555-555555555501"
    alert_closed = "55555555-5555-4555-8555-555555555502"

    # Ba mốc ngày khác nhau -> tạo 3 chunk vật lý trên hypertable events (chunk interval 1 day)
    ts_day1 = "2026-12-20T08:15:00+00:00"
    ev_time_day1 = "2026-12-20T08:14:58+00:00"
    ts_day2 = "2026-12-21T09:30:00+00:00"
    ev_time_day2 = "2026-12-21T09:29:55+00:00"
    ts_day3 = "2026-12-22T10:45:00+00:00"

    old_autocommit = conn.autocommit
    if getattr(conn, "status", 0) != 0:
        conn.rollback()
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            # 1. Devices (dải lab RFC 1918 10.10.0.0/16)
            cur.execute(
                """
                INSERT INTO public.devices (id, hostname, source_metadata)
                VALUES
                  (%s, 'pe-lab-xr-01', '{"vendor":"cisco","source_ip":"10.10.1.11","channel":"udp"}'::jsonb),
                  (%s, 'pe-lab-mx-02', '{"vendor":"juniper","source_ip":"10.10.1.12","channel":"api"}'::jsonb);
                """,
                (dev1, dev2),
            )

            # 2. Raw receipts ở trạng thái pending trước khi gắn locator event (đúng hợp đồng Tx1 -> Tx2)
            cur.execute(
                """
                INSERT INTO public.raw_syslogs
                  (raw_id, raw_payload, received_at, ingest_source,
                   correlation_scope, parse_status, parse_error)
                VALUES
                  (%s, '<187>Dec 20 08:14:58 pe-lab-xr-01 LINK-3-UPDOWN Gi0/0/0/0 down',
                   %s, 'udp', 'live', 'pending', NULL),
                  (%s, '<189>Dec 21 09:29:55 pe-lab-xr-01 LINK-5-CHANGED Gi0/0/0/0 up',
                   %s, 'udp', 'live', 'pending', NULL),
                  (%s, '<190>pe-lab-mx-02 SNMP_TRAP_LINK_DOWN ge-0/0/1 missing-ts',
                   %s, 'api', 'live', 'pending', NULL),
                  (%s, '<<<CORRUPTED_FRAME_NO_PRI>>>',
                   %s, 'file', 'live', 'failed', 'malformed_pri_header'),
                  (%s, '<189>Dec 22 10:46:00 pe-lab-xr-01 unnormalized backlog item',
                   %s, 'udp', 'live', 'pending', NULL),
                  (%s, '<187>Dec 20 08:14:58 pe-lab-xr-01 replay sample',
                   %s, 'file', 'replay:kb01-batch-01', 'pending', NULL);
                """,
                (
                    raw_s1,
                    ts_day1,
                    raw_s2,
                    ts_day2,
                    raw_p3,
                    ts_day3,
                    raw_f5,
                    ts_day3,
                    raw_w6,
                    ts_day3,
                    raw_rep7,
                    ts_day1,
                ),
            )

            # 3. Events trên 3 chunk ngày (gồm cả parsed có event_time và partial/unknown có event_time=NULL)
            cur.execute(
                """
                INSERT INTO public.events
                  (id, received_at, creator_raw_id, event_time, time_status, device_id, event_type,
                   correlation_scope, normalization_status, correlation_status, attributes,
                   source_ip, hostname, facility, severity, vendor, program, mnemonic, category, message)
                VALUES
                  (%s, %s, %s, %s, 'parsed', %s, 'interface_state_change',
                   'live', 'success', 'processed',
                   '{"interface_name":"Gi0/0/0/0","interface_state":"down"}'::jsonb,
                   '10.10.1.11', 'pe-lab-xr-01', 23, 3, 'CISCO', 'LINK', 'UPDOWN',
                   'link_status', 'Interface Gi0/0/0/0 down'),
                  (%s, %s, %s, %s, 'parsed', %s, 'interface_state_change',
                   'live', 'success', 'processed',
                   '{"interface_name":"Gi0/0/0/0","interface_state":"up"}'::jsonb,
                   '10.10.1.11', 'pe-lab-xr-01', 23, 5, 'CISCO', 'LINK', 'CHANGED',
                   'link_status', 'Interface Gi0/0/0/0 up'),
                  (%s, %s, %s, NULL, 'unknown', %s, 'interface_state_change',
                   'live', 'partial', 'pending',
                   '{"interface_name":"ge-0/0/1","interface_state":"down"}'::jsonb,
                   '10.10.1.12', 'pe-lab-mx-02', 23, 4, 'JUNIPER', 'mib2d', 'SNMP_TRAP_LINK_DOWN',
                   'link_status', 'ge-0/0/1 down'),
                  (%s, %s, %s, %s, 'parsed', %s, 'interface_state_change',
                   'replay:kb01-batch-01', 'success', 'pending',
                   '{"interface_name":"Gi0/0/0/0","interface_state":"down"}'::jsonb,
                   '10.10.1.11', 'pe-lab-xr-01', 23, 3, 'CISCO', 'LINK', 'UPDOWN',
                   'link_status', 'Replay sample down');
                """,
                (
                    ev1,
                    ts_day1,
                    raw_s1,
                    ev_time_day1,
                    dev1,
                    ev2,
                    ts_day2,
                    raw_s2,
                    ev_time_day2,
                    dev1,
                    ev3,
                    ts_day3,
                    raw_p3,
                    dev2,
                    ev_rep,
                    ts_day1,
                    raw_rep7,
                    ev_time_day1,
                    dev1,
                ),
            )

            # Finalize raw creators + thêm 1 raw `reused` cùng scope trỏ vào ev1
            finalize_sql = (
                "UPDATE public.raw_syslogs SET parse_status=%s, event_id=%s, " "event_received_at=%s WHERE raw_id=%s;"
            )
            cur.execute(finalize_sql, ("success", ev1, ts_day1, raw_s1))
            cur.execute(finalize_sql, ("success", ev2, ts_day2, raw_s2))
            cur.execute(finalize_sql, ("partial", ev3, ts_day3, raw_p3))
            cur.execute(finalize_sql, ("success", ev_rep, ts_day1, raw_rep7))
            cur.execute(
                """
                INSERT INTO public.raw_syslogs
                  (raw_id, raw_payload, received_at, ingest_source,
                   correlation_scope, parse_status, event_id, event_received_at)
                VALUES
                  (%s, '<187>Dec 20 08:14:58 pe-lab-xr-01 duplicate retransmission',
                   %s, 'udp', 'live', 'reused', %s, %s);
                """,
                (raw_r4, ts_day1, ev1, ts_day1),
            )

            # 4. Rule hiện hữu (khác rule_key seed để kiểm chứng bảo toàn rule cũ + thêm rule seed mới)
            cur.execute(
                """
                INSERT INTO public.rules
                  (id, rule_key, version, name, handler_key, handler_revision,
                   alert_severity, enabled, definition, activated_at)
                VALUES
                  (%s, 'lab_custom_link_monitor', '1', 'Lab Custom Link Monitor', 'link_flap', '1',
                   3, true, '{"window_seconds":60,"min_transitions":3}'::jsonb, %s);
                """,
                (rule_custom, ts_day1),
            )

            # 5. Checkpoint rule_group_states
            cur.execute(
                """
                INSERT INTO public.rule_group_states
                  (rule_id, correlation_scope, group_values, state_schema_version,
                   state_payload, checkpoint_version, last_event_id, last_event_received_at, next_check_at)
                VALUES
                  (%s, 'live',
                   '{"device_id":"11111111-1111-4111-8111-111111111101","interface_name":"Gi0/0/0/0"}'::jsonb,
                   1, '{"transitions":2}'::jsonb, 1, %s, %s, %s);
                """,
                (rule_custom, ev2, ts_day2, ts_day3),
            )

            # 6. Alert 1 (đang mở, 2 evidence trong đó 1 evidence đã vô hiệu hóa do late correction)
            cur.execute(
                """
                INSERT INTO public.alerts
                  (id, incident_name, rule_key, rule_version, correlation_scope, group_values,
                   hostname, root_cause_type, severity, signal_status, workflow_status,
                   first_seen, last_seen, event_count, summary)
                VALUES
                  (%s, 'Link instability Gi0/0/0/0', 'lab_custom_link_monitor', '1', 'live',
                   '{"device":"pe-lab-xr-01","if":"Gi0/0/0/0"}'::jsonb,
                   'pe-lab-xr-01', 'link_flap', 3, 'active', 'new', %s, %s, 2, 'Initial open alert');
                """,
                (alert_open, ts_day1, ts_day2),
            )
            cur.execute(
                """
                INSERT INTO public.alert_events
                  (alert_id, event_id, event_received_at, correlation_scope, relation_type,
                   matched_at, evidence_active, invalidated_at, invalidation_reason)
                VALUES
                  (%s, %s, %s, 'live', 'correlated', %s, true, NULL, NULL),
                  (%s, %s, %s, 'live', 'correlated', %s, false, %s, 'late_arrival_reconciliation');
                """,
                (alert_open, ev1, ts_day1, ts_day1, alert_open, ev2, ts_day2, ts_day2, ts_day3),
            )
            cur.execute(
                """
                INSERT INTO public.alert_state_history
                  (alert_id, state_version, effective_at, decision_source, reason_code, before_state, after_state)
                VALUES
                  (%s, 1, %s, 'syslog', 'activated',
                   '{}'::jsonb, '{"signal_status":"active","workflow_status":"new"}'::jsonb);
                """,
                (alert_open, ts_day2),
            )
            cur.execute(
                "UPDATE public.alerts SET workflow_status='acknowledged' WHERE id=%s RETURNING state_version;",
                (alert_open,),
            )
            ver_ack = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO public.alert_state_history
                  (alert_id, state_version, effective_at, actor, reason_code, before_state, after_state)
                VALUES
                  (%s, %s, %s, 'lab-operator-be2', 'acknowledged',
                   '{"workflow_status":"new"}'::jsonb, '{"workflow_status":"acknowledged"}'::jsonb);
                """,
                (alert_open, ver_ack, ts_day3),
            )

            # 7. Alert 2 (đã recovered và closed để kiểm chứng tính bất biến sau nâng cấp)
            cur.execute(
                """
                INSERT INTO public.alerts
                  (id, incident_name, rule_key, rule_version, correlation_scope, group_values,
                   hostname, root_cause_type, severity, signal_status, workflow_status,
                   first_seen, last_seen, event_count, summary)
                VALUES
                  (%s, 'Closed historical link alert', 'lab_custom_link_monitor', '1', 'live',
                   '{"device":"pe-lab-mx-02","if":"ge-0/0/1"}'::jsonb,
                   'pe-lab-mx-02', 'link_flap', 4, 'recovered', 'new', %s, %s, 1, 'Recovered alert');
                """,
                (alert_closed, ts_day3, ts_day3),
            )
            cur.execute(
                """
                INSERT INTO public.alert_events
                  (alert_id, event_id, event_received_at, correlation_scope, relation_type, matched_at)
                VALUES
                  (%s, %s, %s, 'live', 'correlated', %s);
                """,
                (alert_closed, ev3, ts_day3, ts_day3),
            )
            cur.execute(
                """
                INSERT INTO public.alert_state_history
                  (alert_id, state_version, effective_at, decision_source, reason_code, before_state, after_state)
                VALUES
                  (%s, 1, %s, 'timer', 'recovered',
                   '{}'::jsonb, '{"signal_status":"recovered","workflow_status":"new"}'::jsonb);
                """,
                (alert_closed, ts_day3),
            )
            cur.execute(
                "UPDATE public.alerts SET workflow_status='closed' WHERE id=%s RETURNING state_version;",
                (alert_closed,),
            )
            ver_close = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO public.alert_state_history
                  (alert_id, state_version, effective_at, actor, reason_code, before_state, after_state)
                VALUES
                  (%s, %s, %s, 'lab-operator-be2', 'closed',
                   '{"workflow_status":"new"}'::jsonb, '{"workflow_status":"closed"}'::jsonb);
                """,
                (alert_closed, ver_close, ts_day3),
            )

            # 8. Pipeline runtime status
            cur.execute("""
                INSERT INTO public.pipeline_runtime_status
                  (component, correlation_scope, owner_instance_id, status, details, row_version)
                VALUES
                  ('normalizer', 'live', 'norm-lab-01', 'running', '{"unresolved_gap":false}'::jsonb, 1),
                  ('correlation', 'live', 'corr-lab-01', 'running', '{"worker":"active"}'::jsonb, 1);
                """)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.autocommit = old_autocommit

    return {
        "alert_open_id": alert_open,
        "alert_closed_id": alert_closed,
        "events_seeded": [ev1, ev2, ev3, ev_rep],
    }


def verify_post_upgrade_features(conn: Any, seeded_ids: Dict[str, Any]) -> Dict[str, Any]:
    """Kiểm chứng các tính năng schema mới (effective_ts, evidence roles N42-65, stream outbox)."""
    results: Dict[str, Any] = {}
    old_autocommit = conn.autocommit
    if getattr(conn, "status", 0) != 0:
        conn.rollback()
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            # 1. Kiểm tra effective_ts cho cả parsed (lấy event_time) và unknown (lấy received_at)
            cur.execute("""
                SELECT time_status,
                       count(*),
                       bool_and(effective_ts = COALESCE(event_time, received_at)) AS all_match
                FROM public.events
                GROUP BY time_status
                ORDER BY time_status;
                """)
            results["effective_ts_by_time_status"] = [
                {"time_status": r[0], "count": int(r[1]), "all_match": bool(r[2])} for r in cur.fetchall()
            ]

            # 2. Kiểm tra view alert_evidence_counts trên alert_open (2 linked, 1 active)
            cur.execute(
                """
                SELECT current_evidence_count, current_trigger_count
                FROM public.alert_evidence_counts
                WHERE alert_id = %s;
                """,
                (seeded_ids["alert_open_id"],),
            )
            ev_cnt, trig_cnt = cur.fetchone()
            results["alert_open_evidence_view"] = {
                "current_evidence_count": int(ev_cnt),
                "current_trigger_count": int(trig_cnt),
            }

            # 3. Trong savepoint rollback: thử relation_type 'trigger' (N42-65) & alert_stream_outbox
            cur.execute("SAVEPOINT sp_post_upgrade_probe;")
            cur.execute("UPDATE public.alert_stream_counter SET enabled = true WHERE correlation_scope = 'live';")

            probe_raw = str(uuid.uuid4())
            probe_ev = str(uuid.uuid4())
            probe_ts = "2026-12-22T12:00:00+00:00"
            cur.execute(
                """
                INSERT INTO public.raw_syslogs
                  (raw_id, raw_payload, received_at, ingest_source, correlation_scope)
                VALUES (%s, '<187>probe trigger role', %s, 'udp', 'live');
                """,
                (probe_raw, probe_ts),
            )
            cur.execute(
                """
                INSERT INTO public.events
                  (id, received_at, creator_raw_id, event_time, time_status,
                   correlation_scope, normalization_status, message)
                VALUES (%s, %s, %s, %s, 'parsed', 'live', 'success', 'probe event');
                """,
                (probe_ev, probe_ts, probe_raw, probe_ts),
            )
            cur.execute(
                "UPDATE public.raw_syslogs SET parse_status='success', event_id=%s, "
                "event_received_at=%s WHERE raw_id=%s;",
                (probe_ev, probe_ts, probe_raw),
            )
            cur.execute(
                """
                INSERT INTO public.alert_events
                  (alert_id, event_id, event_received_at, correlation_scope, relation_type)
                VALUES (%s, %s, %s, 'live', 'trigger');
                """,
                (seeded_ids["alert_open_id"], probe_ev, probe_ts),
            )
            cur.execute(
                """
                UPDATE public.alerts
                SET event_count = event_count + 1,
                    evidence = '{"schema_version":"1","current_evidence_count":2,"current_trigger_count":2}'::jsonb
                WHERE id = %s
                RETURNING state_version;
                """,
                (seeded_ids["alert_open_id"],),
            )
            new_ver = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO public.alert_state_history
                  (alert_id, state_version, effective_at, decision_source, reason_code, before_state, after_state)
                VALUES (%s, %s, %s, 'syslog', 'trigger_evidence_added', '{}'::jsonb, '{"event_count":3}'::jsonb);
                """,
                (seeded_ids["alert_open_id"], new_ver, probe_ts),
            )
            cur.execute(
                "SELECT count(*) FROM public.alert_stream_outbox WHERE alert_id = %s AND state_version = %s;",
                (seeded_ids["alert_open_id"], new_ver),
            )
            outbox_published = int(cur.fetchone()[0])
            cur.execute("ROLLBACK TO SAVEPOINT sp_post_upgrade_probe;")
            conn.commit()
            results["n42_65_trigger_role_and_stream_outbox_probe_ok"] = outbox_published == 1
    finally:
        conn.autocommit = old_autocommit

    results["passed"] = bool(
        all(item["all_match"] for item in results["effective_ts_by_time_status"])
        and results["alert_open_evidence_view"] == {"current_evidence_count": 1, "current_trigger_count": 1}
        and results["n42_65_trigger_role_and_stream_outbox_probe_ok"]
    )
    return results


def run_existing_volume_clone_scenario(recorder: TranscriptRecorder) -> Dict[str, Any]:
    """Kịch bản A: Nâng cấp trên bản sao chỉ đọc của volume lab hiện hữu."""
    recorder.section("SCENARIO A — CLONE VOLUME LAB HIỆN HỮU & NÂNG CẤP STORAGE V2")
    if not docker_volume_exists(EXISTING_LAB_VOLUME):
        recorder.note(f"Volume {EXISTING_LAB_VOLUME} không tồn tại trên máy; bỏ qua Kịch bản A.")
        return {"executed": False, "reason": f"Volume {EXISTING_LAB_VOLUME} not found"}

    suffix = uuid.uuid4().hex[:10]
    vol_copy = f"n42-113-volcopy-{suffix}"
    ctr_name = f"n42-113-volcopy-db-{suffix}"
    port = pick_free_port()
    ephemeral_owner_secret = uuid.uuid4().hex
    ephemeral_app_secret = uuid.uuid4().hex

    run_docker("volume", "create", vol_copy)
    try:
        recorder.note(f"1. Sao chép chỉ đọc từ volume '{EXISTING_LAB_VOLUME}' sang '{vol_copy}'...")
        run_docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--mount",
            f"type=volume,src={EXISTING_LAB_VOLUME},dst=/src,readonly",
            "--mount",
            f"type=volume,src={vol_copy},dst=/dst",
            "--entrypoint",
            "sh",
            PINNED_IMAGE,
            "-c",
            "cp -a /src/. /dst/",
        )
        run_docker(
            "run",
            "-d",
            "--name",
            ctr_name,
            "-p",
            f"127.0.0.1:{port}:5432",
            "--mount",
            f"type=volume,src={vol_copy},dst=/var/lib/postgresql/data",
            PINNED_IMAGE,
        )
        wait_for_local_pg_isready(ctr_name, "n42", "n42")

        # Cấp mật khẩu tạm thời chỉ bên trong bản sao cô lập để kết nối TCP từ runner mà không cần đọc .env
        run_docker(
            "exec",
            ctr_name,
            "psql",
            "-X",
            "-U",
            "n42",
            "-d",
            "n42",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f"ALTER ROLE n42 WITH PASSWORD '{ephemeral_owner_secret}';",
            "-c",
            f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='n42_app') THEN "
            f"ALTER ROLE n42_app WITH PASSWORD '{ephemeral_app_secret}'; END IF; END $$;",
        )
        wait_for_postgres_tcp("127.0.0.1", port, "n42", ephemeral_owner_secret, "n42")

        sql_before = run_reconcile_sql_in_container(ctr_name, "n42", "n42")
        recorder.note("--- SQL đối soát TRƯỚC nâng cấp (Bản sao volume lab) ---")
        recorder.note(sql_before)

        conn = psycopg2.connect(
            host="127.0.0.1",
            port=port,
            user="n42",
            password=ephemeral_owner_secret,
            dbname="n42",
        )
        try:
            before = collect_reconciliation_snapshot(conn)
            first_run = run_storage_v2_migrations(conn, root=ROOT)
            apply_app_role_script(ctr_name, "n42", "n42", "n42_app", ephemeral_app_secret)
            after = collect_reconciliation_snapshot(conn)
            comparison = compare_pre_post_snapshots(before, after)

            second_run = run_storage_v2_migrations(conn, root=ROOT)
            after_rerun = collect_reconciliation_snapshot(conn)
            rerun_all_skipped = all(step.action == "skipped_already_applied" for step in second_run)
            rerun_digests_unchanged = after["data_digests"] == after_rerun["data_digests"]
        finally:
            conn.close()

        role_check = verify_app_role_permissions("127.0.0.1", port, "n42", "n42_app", ephemeral_app_secret)
        sql_after = run_reconcile_sql_in_container(ctr_name, "n42", "n42")
        recorder.note("--- SQL đối soát SAU nâng cấp (Bản sao volume lab) ---")
        recorder.note(sql_after)

        passed = bool(comparison["passed"] and rerun_all_skipped and rerun_digests_unchanged and role_check["passed"])
        return {
            "executed": True,
            "passed": passed,
            "source_volume_readonly": EXISTING_LAB_VOLUME,
            "before_tables": before["public_tables"],
            "after_tables": after["public_tables"],
            "before_row_counts": before["row_counts"],
            "after_row_counts": after["row_counts"],
            "before_digests": before["data_digests"],
            "after_digests": after["data_digests"],
            "first_run_outcomes": serialize_outcomes(first_run),
            "second_run_outcomes": serialize_outcomes(second_run),
            "rerun_all_skipped": rerun_all_skipped,
            "rerun_digests_unchanged": rerun_digests_unchanged,
            "comparison": comparison,
            "app_role_verification": role_check,
        }
    finally:
        run_docker("rm", "-f", ctr_name, check=False)
        run_docker("volume", "rm", vol_copy, check=False)


def run_synthetic_populated_upgrade_scenario(recorder: TranscriptRecorder) -> Dict[str, Any]:
    """Kịch bản B: Nâng cấp đầy đủ từ baseline 20261201 có dữ liệu đa chunk + restart + chạy lại."""
    recorder.section("SCENARIO B — DB LAB CÔ LẬP ĐA CHUNK (20261201 -> 20261215) & CHẠY LẠI")
    suffix = uuid.uuid4().hex[:10]
    ctr_name = f"n42-113-synth-db-{suffix}"
    vol_name = f"n42-113-synth-vol-{suffix}"
    port = pick_free_port()
    owner_secret = uuid.uuid4().hex
    app_secret = uuid.uuid4().hex

    run_docker("volume", "create", vol_name)
    try:
        run_docker(
            "run",
            "-d",
            "--name",
            ctr_name,
            "-p",
            f"127.0.0.1:{port}:5432",
            "-e",
            "POSTGRES_DB=n42_pipeline",
            "-e",
            "POSTGRES_USER=n42_lab",
            "-e",
            f"POSTGRES_PASSWORD={owner_secret}",
            "--mount",
            f"type=volume,src={vol_name},dst=/var/lib/postgresql/data",
            "--mount",
            f"type=bind,src={FRESH_SCHEMA_PATH},dst=/docker-entrypoint-initdb.d/10-storage.sql,readonly",
            "--mount",
            f"type=bind,src={VERIFY_SCHEMA_PATH},dst=/opt/n42/verify.sql,readonly",
            PINNED_IMAGE,
        )
        wait_for_postgres_tcp("127.0.0.1", port, "n42_lab", owner_secret, "n42_pipeline")

        # Kiểm chứng baseline 20261201 sạch đạt bài verify 9 bảng gốc trước khi nạp dữ liệu
        verify_res = run_docker(
            "exec",
            ctr_name,
            "psql",
            "-X",
            "-U",
            "n42_lab",
            "-d",
            "n42_pipeline",
            "-v",
            "ON_ERROR_STOP=1",
            "-f",
            "/opt/n42/verify.sql",
        )
        baseline_verify_ok = "ROLLBACK" in verify_res.stdout
        recorder.note(f"1. Kiểm chứng 20261201_n42_storage_v2_verify.sql trên baseline sạch: {baseline_verify_ok}")

        conn = psycopg2.connect(
            host="127.0.0.1",
            port=port,
            user="n42_lab",
            password=owner_secret,
            dbname="n42_pipeline",
        )
        try:
            seeded_ids = seed_synthetic_baseline_dataset(conn)
            before = collect_reconciliation_snapshot(conn)
        finally:
            conn.close()

        recorder.note("--- SQL đối soát TRƯỚC nâng cấp (Baseline 20261201 đã nạp dữ liệu đa chunk) ---")
        recorder.note(run_reconcile_sql_in_container(ctr_name, "n42_lab", "n42_pipeline"))

        conn = psycopg2.connect(
            host="127.0.0.1",
            port=port,
            user="n42_lab",
            password=owner_secret,
            dbname="n42_pipeline",
        )
        try:
            first_run = run_storage_v2_migrations(conn, root=ROOT)
        finally:
            conn.close()

        apply_app_role_script(ctr_name, "n42_lab", "n42_pipeline", "n42_pipeline_app", app_secret)

        # Khởi động lại container để xác nhận tính bền vững sau nâng cấp
        recorder.note("2. Khởi động lại container TimescaleDB để xác nhận bền vững qua restart...")
        run_docker("restart", ctr_name)
        wait_for_postgres_tcp("127.0.0.1", port, "n42_lab", owner_secret, "n42_pipeline")

        conn = psycopg2.connect(
            host="127.0.0.1",
            port=port,
            user="n42_lab",
            password=owner_secret,
            dbname="n42_pipeline",
        )
        try:
            after = collect_reconciliation_snapshot(conn)
            comparison = compare_pre_post_snapshots(before, after)
            feature_checks = verify_post_upgrade_features(conn, seeded_ids)

            # Kiểm tra chạy lại lần 2 qua migration runner
            second_run = run_storage_v2_migrations(conn, root=ROOT)
            rerun_all_skipped = all(step.action == "skipped_already_applied" for step in second_run)

            # Kiểm tra chặn sai lệch checksum SHA-256 khi tệp đã áp bị thay đổi
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_root = Path(tmp_dir)
                tampered_rel = "tampered.sql"
                (tmp_root / tampered_rel).write_text("-- tampered content\nSELECT 1;\n", encoding="utf-8")
                tampered_specs = [
                    MigrationSpec(
                        sequence_no=2,
                        version="20261210_01_n42_38_activation_guard",
                        relative_path=tampered_rel,
                        description="Tampered probe",
                    )
                ]
                checksum_guard_triggered = False
                try:
                    run_storage_v2_migrations(conn, migrations=tampered_specs, root=tmp_root)
                except MigrationChecksumError:
                    checksum_guard_triggered = True
        finally:
            conn.close()

        # Kiểm tra chạy lại trực tiếp các tệp forward SQL qua psql (idempotency ở tầng SQL)
        raw_sql_rerun_results: List[Dict[str, Any]] = []
        for spec in STORAGE_V2_MIGRATIONS[1:]:
            host_sql = spec.resolve_path(ROOT)
            target_tmp = f"/tmp/{host_sql.name}"
            run_docker("cp", str(host_sql), f"{ctr_name}:{target_tmp}")
            res = run_docker(
                "exec",
                ctr_name,
                "psql",
                "-X",
                "-U",
                "n42_lab",
                "-d",
                "n42_pipeline",
                "-v",
                "ON_ERROR_STOP=1",
                "-f",
                target_tmp,
            )
            run_docker("exec", ctr_name, "rm", "-f", target_tmp, check=False)
            raw_sql_rerun_results.append(
                {"version": spec.version, "script_path": spec.relative_path, "exit_code": res.returncode}
            )

        conn = psycopg2.connect(
            host="127.0.0.1",
            port=port,
            user="n42_lab",
            password=owner_secret,
            dbname="n42_pipeline",
        )
        try:
            after_raw_rerun = collect_reconciliation_snapshot(conn)
        finally:
            conn.close()

        raw_sql_rerun_ok = all(r["exit_code"] == 0 for r in raw_sql_rerun_results) and (
            after["data_digests"] == after_raw_rerun["data_digests"]
        )
        role_check = verify_app_role_permissions("127.0.0.1", port, "n42_pipeline", "n42_pipeline_app", app_secret)

        recorder.note("--- SQL đối soát SAU nâng cấp & chạy lại (DB lab đa chunk) ---")
        recorder.note(run_reconcile_sql_in_container(ctr_name, "n42_lab", "n42_pipeline"))

        passed = bool(
            baseline_verify_ok
            and comparison["passed"]
            and feature_checks["passed"]
            and rerun_all_skipped
            and checksum_guard_triggered
            and raw_sql_rerun_ok
            and role_check["passed"]
        )
        return {
            "passed": passed,
            "baseline_verify_9_tables_ok": baseline_verify_ok,
            "before_tables": before["public_tables"],
            "after_tables": after["public_tables"],
            "before_hypertables": before["hypertables"],
            "after_hypertables": after["hypertables"],
            "before_row_counts": before["row_counts"],
            "after_row_counts": after["row_counts"],
            "raw_parse_status_breakdown": after["raw_parse_status_breakdown"],
            "before_digests": before["data_digests"],
            "after_digests": after["data_digests"],
            "first_run_outcomes": serialize_outcomes(first_run),
            "second_run_outcomes": serialize_outcomes(second_run),
            "rerun_all_skipped": rerun_all_skipped,
            "checksum_tamper_rejected": checksum_guard_triggered,
            "raw_sql_rerun_results": raw_sql_rerun_results,
            "raw_sql_rerun_preserved_digests": raw_sql_rerun_ok,
            "comparison": comparison,
            "post_upgrade_feature_checks": feature_checks,
            "app_role_verification": role_check,
        }
    finally:
        run_docker("rm", "-f", ctr_name, check=False)
        run_docker("volume", "rm", vol_name, check=False)


def run_failure_and_rollback_scenario(recorder: TranscriptRecorder) -> Dict[str, Any]:
    """Kịch bản C: Tiêm lỗi ở bước thứ 5, kiểm chứng rollback nguyên tử, restore pg_dump và resume."""
    recorder.section("SCENARIO C — KIỂM CHỨNG MIGRATION THẤT BẠI, ROLLBACK & KHÔI PHỤC NHẤT QUÁN")
    suffix = uuid.uuid4().hex[:10]
    ctr_name = f"n42-113-fail-db-{suffix}"
    port = pick_free_port()
    owner_secret = uuid.uuid4().hex

    run_docker(
        "run",
        "-d",
        "--name",
        ctr_name,
        "-p",
        f"127.0.0.1:{port}:5432",
        "-e",
        "POSTGRES_DB=n42_pipeline",
        "-e",
        "POSTGRES_USER=n42_lab",
        "-e",
        f"POSTGRES_PASSWORD={owner_secret}",
        "--mount",
        f"type=bind,src={FRESH_SCHEMA_PATH},dst=/docker-entrypoint-initdb.d/10-storage.sql,readonly",
        PINNED_IMAGE,
    )
    try:
        wait_for_postgres_tcp("127.0.0.1", port, "n42_lab", owner_secret, "n42_pipeline")

        conn = psycopg2.connect(
            host="127.0.0.1",
            port=port,
            user="n42_lab",
            password=owner_secret,
            dbname="n42_pipeline",
        )
        try:
            seed_synthetic_baseline_dataset(conn)
            pre_upgrade = collect_reconciliation_snapshot(conn)
        finally:
            conn.close()

        # Bước 1: Tạo bản sao lưu pg_dump -Fc trước khi nâng cấp theo runbook N42-69 §6.1
        recorder.note("1. Tạo bản sao lưu pg_dump -Fc trước nâng cấp (/tmp/pre_upgrade.dump)...")
        run_docker(
            "exec",
            ctr_name,
            "pg_dump",
            "-U",
            "n42_lab",
            "-Fc",
            "-f",
            "/tmp/pre_upgrade.dump",
            "n42_pipeline",
        )
        run_docker("exec", ctr_name, "pg_restore", "--list", "/tmp/pre_upgrade.dump")

        # Bước 2: Tạo chuỗi migration có bước thứ 5 bị lỗi giữa chừng (sau khi đã ALTER TABLE trong cùng bước)
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            for spec in STORAGE_V2_MIGRATIONS:
                dst = tmp_root / spec.relative_path
                dst.parent.mkdir(parents=True, exist_ok=True)
                content = spec.resolve_path(ROOT).read_text(encoding="utf-8")
                if spec.sequence_no == 5:
                    # Tiêm một cột tạm rồi cố tạo trùng bảng events để gây lỗi 42P07 cuối bước 5
                    body_no_commit = re.sub(r"(?im)^[ \t]*COMMIT[ \t]*;\s*\Z", "", content)
                    faulty_sql = (
                        body_no_commit
                        + "\nALTER TABLE public.events ADD COLUMN n42_113_should_rollback INTEGER;\n"
                        + "CREATE TABLE public.events (id UUID);\nCOMMIT;\n"
                    )
                    dst.write_text(faulty_sql, encoding="utf-8")
                else:
                    dst.write_text(content, encoding="utf-8")

            conn = psycopg2.connect(
                host="127.0.0.1",
                port=port,
                user="n42_lab",
                password=owner_secret,
                dbname="n42_pipeline",
            )
            failure_info: Dict[str, Any] = {}
            try:
                try:
                    run_storage_v2_migrations(conn, migrations=STORAGE_V2_MIGRATIONS, root=tmp_root)
                except MigrationExecutionError as exc:
                    failure_info = {
                        "caught": True,
                        "failed_version": exc.version,
                        "failed_script": exc.script_path,
                        "sqlstate": exc.sqlstate,
                        "message": str(exc),
                    }
                    recorder.note(f"2. Bắt đúng lỗi migration mong đợi: {failure_info}")

                after_failure = collect_reconciliation_snapshot(conn)
                recorded_after_failure = get_recorded_migrations(conn)
                partial_col_rolled_back = not any(
                    c["column_name"] in {"effective_ts", "n42_113_should_rollback"}
                    for c in after_failure["events_columns"]
                )
            finally:
                conn.close()

        # Bước 3A: Quay về bản baseline trước nâng cấp bằng restore pg_dump vào DB phục hồi sạch.
        # Lưu ý kỹ thuật TimescaleDB 2.31.0 trên DB đã có dữ liệu chunk: trong lúc timescaledb_pre_restore()
        # tắt DDL event trigger của TimescaleDB, lệnh ALTER TABLE ONLY ... ADD CONSTRAINT cho 4 FK trỏ
        # tới/từ hypertable events sẽ chỉ kiểm bảng gốc rỗng (ONLY public.events) và báo lỗi 23503.
        # Quy trình chuẩn: lọc 4 FK hypertable khỏi danh sách TOC (-L) trong pha pre_restore, sau đó gọi
        # timescaledb_post_restore() để bật lại hook TimescaleDB rồi gắn và validate lại đủ 4 FK.
        recorder.note("3A. Phục hồi bản nhất quán trước nâng cấp vào DB n42_pipeline_rollback...")
        toc = run_docker("exec", ctr_name, "pg_restore", "-l", "/tmp/pre_upgrade.dump").stdout
        hypertable_fks = (
            "fk_raw_event_v2",
            "fk_event_creator_v2",
            "fk_alert_events_event_v2",
            "fk_rule_group_event_v2",
        )
        filtered_toc = (
            "\n".join(
                line
                for line in toc.splitlines()
                if not ("FK CONSTRAINT" in line and any(fk in line for fk in hypertable_fks))
            )
            + "\n"
        )
        subprocess.run(
            ["docker", "exec", "-i", ctr_name, "sh", "-c", "cat > /tmp/restore.list"],
            input=filtered_toc,
            text=True,
            encoding="utf-8",
            check=True,
        )
        run_docker(
            "exec",
            ctr_name,
            "psql",
            "-X",
            "-U",
            "n42_lab",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "DROP DATABASE IF EXISTS n42_pipeline_rollback;",
            "-c",
            "CREATE DATABASE n42_pipeline_rollback OWNER n42_lab;",
        )
        run_docker(
            "exec",
            ctr_name,
            "psql",
            "-X",
            "-U",
            "n42_lab",
            "-d",
            "n42_pipeline_rollback",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;",
            "-c",
            "SELECT timescaledb_pre_restore();",
        )
        run_docker(
            "exec",
            ctr_name,
            "pg_restore",
            "--exit-on-error",
            "-L",
            "/tmp/restore.list",
            "-U",
            "n42_lab",
            "-d",
            "n42_pipeline_rollback",
            "--no-owner",
            "/tmp/pre_upgrade.dump",
        )
        run_docker(
            "exec",
            ctr_name,
            "psql",
            "-X",
            "-U",
            "n42_lab",
            "-d",
            "n42_pipeline_rollback",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "SELECT timescaledb_post_restore();",
            "-c",
            "ALTER TABLE public.raw_syslogs ADD CONSTRAINT fk_raw_event_v2 "
            "FOREIGN KEY(event_id,event_received_at,correlation_scope) "
            "REFERENCES public.events(id,received_at,correlation_scope) ON DELETE RESTRICT;",
            "-c",
            "ALTER TABLE public.events ADD CONSTRAINT fk_event_creator_v2 "
            "FOREIGN KEY(creator_raw_id,id,received_at,correlation_scope,normalization_status) "
            "REFERENCES public.raw_syslogs(raw_id,event_id,event_received_at,correlation_scope,parse_status) "
            "DEFERRABLE INITIALLY DEFERRED;",
            "-c",
            "ALTER TABLE public.alert_events ADD CONSTRAINT fk_alert_events_event_v2 "
            "FOREIGN KEY(event_id,event_received_at,correlation_scope) "
            "REFERENCES public.events(id,received_at,correlation_scope) ON DELETE RESTRICT;",
            "-c",
            "ALTER TABLE public.rule_group_states ADD CONSTRAINT fk_rule_group_event_v2 "
            "FOREIGN KEY(last_event_id,last_event_received_at,correlation_scope) "
            "REFERENCES public.events(id,received_at,correlation_scope) ON DELETE RESTRICT;",
        )

        conn_restored = psycopg2.connect(
            host="127.0.0.1",
            port=port,
            user="n42_lab",
            password=owner_secret,
            dbname="n42_pipeline_rollback",
        )
        try:
            restored_snapshot = collect_reconciliation_snapshot(conn_restored)
        finally:
            conn_restored.close()

        rollback_restore_matches_baseline = (
            restored_snapshot["public_tables"] == pre_upgrade["public_tables"]
            and restored_snapshot["row_counts"] == pre_upgrade["row_counts"]
            and restored_snapshot["data_digests"] == pre_upgrade["data_digests"]
            and len(restored_snapshot["constraints"]) == len(pre_upgrade["constraints"])
            and restored_snapshot["recorded_migrations"] == []
            and all(v == 0 for v in restored_snapshot["invariant_violations"].values())
        )
        recorder.note(
            f"   -> Đối soát DB sau restore khớp 100% baseline (data + constraints): "
            f"{rollback_restore_matches_baseline}"
        )

        # Bước 3B: Khắc phục bản SQL chuẩn rồi chạy tiếp (resume) trên DB dừng ở bước 4
        recorder.note("3B. Chạy tiếp bộ migration chuẩn từ bước 5 trên DB dừng ở bước 4...")
        conn = psycopg2.connect(
            host="127.0.0.1",
            port=port,
            user="n42_lab",
            password=owner_secret,
            dbname="n42_pipeline",
        )
        try:
            resume_outcomes = run_storage_v2_migrations(conn, root=ROOT)
            after_resume = collect_reconciliation_snapshot(conn)
            resume_comparison = compare_pre_post_snapshots(pre_upgrade, after_resume)
        finally:
            conn.close()

        recorded_versions_at_fail = [r["version"] for r in recorded_after_failure]
        expected_versions_at_fail = [s.version for s in STORAGE_V2_MIGRATIONS[:4]]
        resume_skipped_first_four = all(o.action == "skipped_already_applied" for o in resume_outcomes[:4])
        resume_applied_remaining_five = all(o.action == "applied" for o in resume_outcomes[4:])

        passed = bool(
            failure_info.get("caught")
            and failure_info.get("sqlstate") == "42P07"
            and recorded_versions_at_fail == expected_versions_at_fail
            and partial_col_rolled_back
            and after_failure["data_digests"] == pre_upgrade["data_digests"]
            and rollback_restore_matches_baseline
            and resume_skipped_first_four
            and resume_applied_remaining_five
            and resume_comparison["passed"]
        )
        return {
            "passed": passed,
            "failure_captured": failure_info,
            "recorded_versions_after_failure": recorded_versions_at_fail,
            "partial_step5_ddl_rolled_back": partial_col_rolled_back,
            "data_digests_intact_after_failure": after_failure["data_digests"] == pre_upgrade["data_digests"],
            "rollback_via_pre_upgrade_dump_matches_baseline": rollback_restore_matches_baseline,
            "resume_after_fix_outcomes": serialize_outcomes(resume_outcomes),
            "resume_comparison": resume_comparison,
        }
    finally:
        run_docker("rm", "-f", ctr_name, check=False)


def compute_migration_manifest_hashes() -> List[Dict[str, Any]]:
    return [
        {
            "sequence_no": spec.sequence_no,
            "version": spec.version,
            "script_path": spec.relative_path,
            "sha256": spec.sha256(ROOT),
            "is_baseline": spec.is_baseline,
        }
        for spec in STORAGE_V2_MIGRATIONS
    ]


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "docs" / "evidence" / "N42-113",
        help="Thư mục lưu result.json và transcript.txt",
    )
    args = parser.parse_args(argv)

    recorder = TranscriptRecorder()
    started_at = datetime.now(timezone.utc).isoformat()
    git_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    git_branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()

    recorder.section("N42-113 STORAGE V2 MIGRATION UPGRADE VERIFICATION")
    recorder.note(f"Git Branch : {git_branch}")
    recorder.note(f"Base SHA   : {git_sha}")
    recorder.note(f"DB Image   : {PINNED_IMAGE}")

    scenario_a = run_existing_volume_clone_scenario(recorder)
    scenario_b = run_synthetic_populated_upgrade_scenario(recorder)
    scenario_c = run_failure_and_rollback_scenario(recorder)

    finished_at = datetime.now(timezone.utc).isoformat()
    overall_passed = bool(
        (not scenario_a.get("executed") or scenario_a.get("passed"))
        and scenario_b.get("passed")
        and scenario_c.get("passed")
    )

    runner_sha = hashlib.sha256((ROOT / "app" / "store" / "migration_runner.py").read_bytes()).hexdigest()
    reconcile_sql_sha = hashlib.sha256(RECONCILE_SQL_PATH.read_bytes()).hexdigest()

    result_payload = {
        "ticket": "N42-113",
        "overall_status": "PASS" if overall_passed else "FAIL",
        "started_at_utc": started_at,
        "finished_at_utc": finished_at,
        "git_branch": git_branch,
        "base_commit_sha": git_sha,
        "timescaledb_image": PINNED_IMAGE,
        "runner_sha256": runner_sha,
        "reconcile_sql_sha256": reconcile_sql_sha,
        "migration_manifest": compute_migration_manifest_hashes(),
        "scenario_a_existing_lab_volume_clone": scenario_a,
        "scenario_b_populated_multichunk_upgrade": scenario_b,
        "scenario_c_failure_rollback_and_recovery": scenario_c,
    }

    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "result.json").write_text(
        json.dumps(result_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (args.output_dir / "transcript.txt").write_text(recorder.render(), encoding="utf-8")

    print(f"[N42-113] Hoàn tất kiểm chứng: overall_status={result_payload['overall_status']}")
    print(f"[N42-113] Đã ghi bằng chứng tại: {args.output_dir}")
    return 0 if overall_passed else 1


if __name__ == "__main__":
    sys.exit(main())
