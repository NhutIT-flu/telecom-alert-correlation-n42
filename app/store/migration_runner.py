"""Trình thực thi và quản lý phiên bản nâng cấp migration Storage v2 (Module M4 - Lưu trữ).

Thực hiện cho ticket Jira N42-113 (BE2 - Phạm Tấn Thành).
Đặc điểm:
  - Không sửa đổi các tệp SQL hiện có của dự án.
  - Lưu lịch sử phiên bản và SHA-256 tại bảng riêng `n42_meta.schema_migrations`
    (chỉ tạo sau khi preflight hợp lệ, giữ nguyên 9 bảng `public` khi chạy bootstrap verify).
  - Kiểm tra nghiêm ngặt toàn bộ khóa chính, khóa locator UNIQUE, unique partial indexes,
    10 khóa ngoại (gồm tính DEFERRABLE của `fk_event_creator_v2`) và CHECK cốt lõi trước khi
    cho phép ghi nhận `baseline_adopted`.
  - Kiểm tra nghiêm ngặt lịch sử migration trước khi chạy bất kỳ SQL nào: từ chối version lạ,
    sai thứ tự, trùng sequence, bước bị thiếu/khuyết giữa chừng và sai lệch SHA-256.
  - Bọc mỗi bước migration cùng bản ghi version trong một transaction PostgreSQL nguyên tử.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]

ADVISORY_LOCK_NS = 42113
ADVISORY_LOCK_KEY = 1

CORE_STORAGE_V2_TABLES = (
    "alert_events",
    "alert_state_history",
    "alerts",
    "devices",
    "events",
    "pipeline_runtime_status",
    "raw_syslogs",
    "rule_group_states",
    "rules",
)

UPGRADE_ADDED_TABLES = (
    "alert_stream_counter",
    "alert_stream_outbox",
    "event_stream_counter",
    "event_stream_outbox",
    "n42_security_audit",
    "n42_user_roles",
    "n42_users",
    "n42_web_sessions",
)

# Khóa chính ('p') và khóa duy nhất ('u') bắt buộc của baseline Storage v2:
# (table_name, contype, ordered_columns)
REQUIRED_BASELINE_KEY_CONSTRAINTS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("devices", "p", ("id",)),
    ("devices", "u", ("hostname",)),
    ("events", "p", ("id", "received_at")),
    ("events", "u", ("id", "received_at", "correlation_scope")),
    ("raw_syslogs", "p", ("raw_id",)),
    ("raw_syslogs", "u", ("raw_id", "event_id", "event_received_at", "correlation_scope", "parse_status")),
    ("rules", "p", ("id",)),
    ("rules", "u", ("rule_key", "version")),
    ("alerts", "p", ("id",)),
    ("alerts", "u", ("id", "correlation_scope")),
    ("alert_events", "p", ("alert_id", "event_id", "event_received_at")),
    ("alert_state_history", "p", ("id",)),
    ("alert_state_history", "u", ("alert_id", "state_version")),
    ("rule_group_states", "p", ("rule_id", "correlation_scope", "group_values")),
    ("pipeline_runtime_status", "p", ("component", "correlation_scope")),
)

# Định danh tên ràng buộc locator cốt lõi bắt buộc phải tồn tại đúng tên
REQUIRED_NAMED_KEY_CONSTRAINTS: Tuple[Tuple[str, str, str], ...] = (
    ("events", "pk_events_v2", "p"),
    ("events", "uq_events_scope_v2", "u"),
    ("raw_syslogs", "uq_raw_creator_identity_v2", "u"),
    ("rules", "uq_rules_key_version", "u"),
    ("alerts", "uq_alert_id_scope", "u"),
    ("alert_events", "pk_alert_events_v2", "p"),
)

# Toàn bộ 10 khóa ngoại bắt buộc của Storage v2:
# (src_table, src_cols, dst_table, dst_cols, must_be_deferrable_deferred, expected_name_or_none)
REQUIRED_BASELINE_FOREIGN_KEYS: Tuple[Tuple[str, Tuple[str, ...], str, Tuple[str, ...], bool, Optional[str]], ...] = (
    ("events", ("device_id",), "devices", ("id",), False, None),
    (
        "events",
        ("creator_raw_id", "id", "received_at", "correlation_scope", "normalization_status"),
        "raw_syslogs",
        ("raw_id", "event_id", "event_received_at", "correlation_scope", "parse_status"),
        True,
        "fk_event_creator_v2",
    ),
    (
        "raw_syslogs",
        ("event_id", "event_received_at", "correlation_scope"),
        "events",
        ("id", "received_at", "correlation_scope"),
        False,
        "fk_raw_event_v2",
    ),
    (
        "alerts",
        ("root_cause_alert_id", "correlation_scope"),
        "alerts",
        ("id", "correlation_scope"),
        False,
        "fk_alert_root_cause_scope",
    ),
    (
        "alerts",
        ("rule_key", "rule_version"),
        "rules",
        ("rule_key", "version"),
        False,
        "fk_alerts_rule_revision",
    ),
    (
        "alert_events",
        ("alert_id", "correlation_scope"),
        "alerts",
        ("id", "correlation_scope"),
        False,
        "fk_alert_events_alert_v2",
    ),
    (
        "alert_events",
        ("event_id", "event_received_at", "correlation_scope"),
        "events",
        ("id", "received_at", "correlation_scope"),
        False,
        "fk_alert_events_event_v2",
    ),
    ("alert_state_history", ("alert_id",), "alerts", ("id",), False, None),
    ("rule_group_states", ("rule_id",), "rules", ("id",), False, None),
    (
        "rule_group_states",
        ("last_event_id", "last_event_received_at", "correlation_scope"),
        "events",
        ("id", "received_at", "correlation_scope"),
        False,
        "fk_rule_group_event_v2",
    ),
)

# Các unique partial index cốt lõi bắt buộc của Storage v2:
# (table_name, index_name, ordered_key_columns, accepted_predicates_normalized)
REQUIRED_BASELINE_UNIQUE_PARTIAL_INDEXES: Tuple[Tuple[str, str, Tuple[str, ...], Tuple[str, ...]], ...] = (
    (
        "raw_syslogs",
        "uq_raw_creator_per_event",
        ("event_id", "event_received_at"),
        (
            "(parse_status)::text = ANY ((ARRAY['success'::character varying, 'partial'::character varying])::text[])",
            "parse_status = ANY (ARRAY['success'::text, 'partial'::text])",
        ),
    ),
    (
        "rules",
        "uq_rules_one_enabled_revision",
        ("rule_key",),
        ("enabled", "enabled = true"),
    ),
    (
        "alerts",
        "uq_alerts_open_group",
        ("rule_key", "correlation_scope", "group_values"),
        (
            "(workflow_status)::text <> 'closed'::text",
            "workflow_status <> 'closed'::text",
            "workflow_status <> 'closed'",
        ),
    ),
)

# Các CHECK constraint đặt tên cốt lõi của Storage v2:
# (table_name, constraint_name, accepted_expressions_normalized)
# Ưu tiên bảo vệ vòng đời alert, cặp locator event_id/event_received_at và tính toàn vẹn thời gian/bằng chứng.
REQUIRED_BASELINE_CHECK_CONSTRAINTS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    # 1. Vòng đời & cấu trúc bằng chứng của public.alerts
    (
        "alerts",
        "ck_alert_close_requires_recovery",
        ("NOT (((signal_status)::text = 'active'::text) AND ((workflow_status)::text = 'closed'::text))",),
    ),
    (
        "alerts",
        "ck_alert_signal_status",
        (
            "(signal_status)::text = ANY "
            "((ARRAY['active'::character varying, 'recovered'::character varying])::text[])",
        ),
    ),
    (
        "alerts",
        "ck_alert_workflow_status",
        (
            "(workflow_status)::text = ANY "
            "((ARRAY['new'::character varying, 'acknowledged'::character varying, "
            "'closed'::character varying])::text[])",
        ),
    ),
    (
        "alerts",
        "ck_alert_seen_order",
        ("first_seen <= last_seen",),
    ),
    (
        "alerts",
        "ck_alert_evidence_object",
        (
            "(jsonb_typeof(evidence) = 'object'::text) AND "
            "(NOT (evidence ?| ARRAY['current_evidence_count'::text, 'current_trigger_count'::text]))",
            "(jsonb_typeof(evidence) = 'object'::text) AND "
            "((NOT (evidence ?| ARRAY['current_evidence_count'::text, 'current_trigger_count'::text])) OR "
            "((((evidence ->> 'schema_version'::text) = '1'::text) AND "
            "(jsonb_typeof((evidence -> 'current_evidence_count'::text)) = 'number'::text) AND "
            "(jsonb_typeof((evidence -> 'current_trigger_count'::text)) = 'number'::text) AND "
            "((evidence ->> 'current_evidence_count'::text) ~ '^[0-9]+$'::text) AND "
            "((evidence ->> 'current_trigger_count'::text) ~ '^[0-9]+$'::text)) IS TRUE))",
        ),
    ),
    # 2. Cặp locator event_id/event_received_at, last_event_id/last_event_received_at và liên kết raw_syslogs
    (
        "raw_syslogs",
        "ck_raw_event_locator_v2",
        ("(event_id IS NULL) = (event_received_at IS NULL)",),
    ),
    (
        "raw_syslogs",
        "ck_raw_parse_link_v2",
        (
            "(((parse_status)::text = ANY "
            "((ARRAY['pending'::character varying, 'failed'::character varying])::text[])) AND (event_id IS NULL)) "
            "OR (((parse_status)::text = ANY "
            "((ARRAY['success'::character varying, 'partial'::character varying, "
            "'reused'::character varying])::text[])) AND (event_id IS NOT NULL))",
        ),
    ),
    (
        "raw_syslogs",
        "ck_raw_creator_time_v2",
        (
            "((parse_status)::text <> ALL "
            "((ARRAY['success'::character varying, 'partial'::character varying])::text[])) "
            "OR (received_at = event_received_at)",
        ),
    ),
    (
        "raw_syslogs",
        "ck_raw_failed_reason",
        (
            "((parse_status)::text <> 'failed'::text) "
            "OR ((parse_error IS NOT NULL) AND (parse_error ~ '[^[:space:]]'::text))",
        ),
    ),
    (
        "raw_syslogs",
        "ck_raw_processing_metadata_v2",
        ("jsonb_typeof(processing_metadata) = 'object'::text",),
    ),
    (
        "rule_group_states",
        "ck_rule_group_locator_v2",
        ("(last_event_id IS NULL) = (last_event_received_at IS NULL)",),
    ),
    # 3. Toàn vẹn thời gian/JSON của events, trạng thái bằng chứng alert_events và cấu hình rules
    (
        "events",
        "ck_events_v2_time",
        (
            "(((time_status)::text = 'unknown'::text) AND (event_time IS NULL)) OR "
            "(((time_status)::text = ANY ((ARRAY['parsed'::character varying, "
            "'inferred'::character varying])::text[])) AND (event_time IS NOT NULL))",
        ),
    ),
    (
        "events",
        "ck_events_v2_json",
        (
            "(jsonb_typeof(attributes) = 'object'::text) AND "
            "(jsonb_typeof(source_metadata) = 'object'::text) AND "
            "(jsonb_typeof(correlation_details) = 'object'::text)",
        ),
    ),
    (
        "alert_events",
        "ck_alert_events_effective_v2",
        (
            "(evidence_active AND (invalidated_at IS NULL) AND (invalidation_reason IS NULL)) OR "
            "((NOT evidence_active) AND (invalidated_at IS NOT NULL) AND "
            "(invalidation_reason ~ '[^[:space:]]'::text) AND (invalidation_reason IS NOT NULL))",
        ),
    ),
    (
        "rules",
        "ck_rules_enabled_config",
        (
            "(NOT enabled) OR (((handler_key)::text <> 'unassigned'::text) AND "
            "((handler_key)::text ~ '[^[:space:]]'::text) AND "
            "((handler_revision)::text <> 'unassigned'::text) AND "
            "((handler_revision)::text ~ '[^[:space:]]'::text) AND (activated_at IS NOT NULL))",
        ),
    ),
)

# Các ràng buộc CHECK cấp cột/bảng không đặt tên tường minh nhưng bắt buộc đúng biểu thức trên Storage v2:
# (table_name, invariant_label, accepted_expressions_normalized)
REQUIRED_BASELINE_TABLE_CHECK_EXPRESSIONS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("alerts", "alerts.event_count>=1", ("event_count >= 1",)),
    ("alerts", "alerts.state_version>0", ("state_version > 0",)),
    ("alerts", "alerts.severity_0_7", ("(severity >= 0) AND (severity <= 7)",)),
    ("alerts", "alerts.group_values_object", ("jsonb_typeof(group_values) = 'object'::text",)),
    (
        "alert_events",
        "alert_events.relation_type_domain",
        (
            "(relation_type)::text = 'correlated'::text",
            "(relation_type)::text = ANY ((ARRAY['correlated'::character varying, "
            "'trigger'::character varying, 'supporting_down'::character varying, "
            "'recovery'::character varying, 'supporting_reason'::character varying])::text[])",
        ),
    ),
    ("alert_state_history", "alert_state_history.state_version>0", ("state_version > 0",)),
    (
        "alert_state_history",
        "alert_state_history.actor_or_source",
        ("(actor IS NOT NULL) OR (decision_source IS NOT NULL)",),
    ),
    (
        "alert_state_history",
        "alert_state_history.decision_source_domain",
        ("decision_source = ANY (ARRAY['syslog'::text, 'timer'::text, 'correction'::text])",),
    ),
    (
        "events",
        "events.normalization_status_domain",
        (
            "(normalization_status)::text = ANY "
            "((ARRAY['success'::character varying, 'partial'::character varying])::text[])",
        ),
    ),
    (
        "raw_syslogs",
        "raw_syslogs.parse_status_domain",
        (
            "(parse_status)::text = ANY ((ARRAY['pending'::character varying, "
            "'success'::character varying, 'partial'::character varying, "
            "'failed'::character varying, 'reused'::character varying])::text[])",
        ),
    ),
    (
        "raw_syslogs",
        "raw_syslogs.ingest_source_domain",
        (
            "(ingest_source)::text = ANY "
            "((ARRAY['udp'::character varying, 'api'::character varying, 'file'::character varying])::text[])",
        ),
    ),
)


class MigrationError(RuntimeError):
    """Lỗi cơ sở của trình chạy migration Storage v2."""


class MigrationIntegrityError(MigrationError):
    """Lỗi khi lược đồ hiện hữu không khớp tiền điều kiện hoặc ràng buộc Storage v2."""


class MigrationHistoryError(MigrationIntegrityError):
    """Lỗi khi bảng lịch sử migration chứa version lạ, sai thứ tự hoặc bị khuyết bước."""


class MigrationChecksumError(MigrationError):
    """Lỗi khi tệp migration trên đĩa khác SHA-256 đã ghi nhận trong DB."""


class MigrationExecutionError(MigrationError):
    """Lỗi thực thi SQL tại một bước migration (đã rollback bước lỗi)."""

    def __init__(self, version: str, script_path: str, sqlstate: Optional[str], cause: Exception) -> None:
        super().__init__(f"Migration {version} ({script_path}) thất bại [SQLSTATE={sqlstate}]: {cause}")
        self.version = version
        self.script_path = script_path
        self.sqlstate = sqlstate
        self.cause = cause


@dataclass(frozen=True)
class MigrationSpec:
    """Đặc tả một bước trong chuỗi migration Storage v2."""

    sequence_no: int
    version: str
    relative_path: str
    description: str
    is_baseline: bool = False

    def resolve_path(self, root: Path = REPO_ROOT) -> Path:
        return root / Path(self.relative_path)

    def sha256(self, root: Path = REPO_ROOT) -> str:
        path = self.resolve_path(root)
        if not path.is_file():
            raise FileNotFoundError(f"Không tìm thấy tệp migration: {path}")
        return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class MigrationStepOutcome:
    """Kết quả xử lý một bước migration."""

    sequence_no: int
    version: str
    script_path: str
    checksum_sha256: str
    action: str  # applied | baseline_adopted | skipped_already_applied
    execution_ms: int


STORAGE_V2_MIGRATIONS: Sequence[MigrationSpec] = (
    MigrationSpec(
        sequence_no=1,
        version="20261201_01_storage_v2_fresh",
        relative_path="docker/migrations/20261201_n42_storage_v2_fresh.sql",
        description="Baseline Storage v2: 9 bảng cốt lõi và hypertable events(received_at)",
        is_baseline=True,
    ),
    MigrationSpec(
        sequence_no=2,
        version="20261210_01_n42_38_activation_guard",
        relative_path="docker/migrations/20261210_n42_38_activation_guard.sql",
        description="N42-38: Trigger khóa bất biến thời điểm kích hoạt đầu tiên của rule",
    ),
    MigrationSpec(
        sequence_no=3,
        version="20261210_02_n42_38_seed_rules",
        relative_path="docker/migrations/20261210_n42_38_seed_rules.sql",
        description="N42-38: Seed cấu hình luật mặc định interface_link_flap v1",
    ),
    MigrationSpec(
        sequence_no=4,
        version="20261210_03_n42_65_evidence_roles",
        relative_path="docker/migrations/20261210_n42_65_evidence_roles.sql",
        description="N42-65: Mở rộng relation_type evidence, view alert_evidence_counts và ck_alert_evidence_object",
    ),
    MigrationSpec(
        sequence_no=5,
        version="20261213_01_n42_67_events_query_index",
        relative_path="docker/migrations/20261213_n42_67_events_query_index.sql",
        description="N42-67: Cột sinh effective_ts STORED và 2 partial indexes phân trang trên events",
    ),
    MigrationSpec(
        sequence_no=6,
        version="20261213_02_default_rules",
        relative_path="docker/default-rules.sql",
        description="Bootstrap cấu hình luật mặc định khi bảng rules còn trống",
    ),
    MigrationSpec(
        sequence_no=7,
        version="20261215_01_n42_004_event_stream",
        relative_path="docker/migrations/20261215_n42_004_event_stream.sql",
        description="N42-004: Bảng counter và outbox cho SSE event stream",
    ),
    MigrationSpec(
        sequence_no=8,
        version="20261215_02_n42_alert_stream",
        relative_path="docker/migrations/20261215_n42_alert_stream.sql",
        description="N42-51: Bảng counter, outbox và trigger publish cho SSE alert stream",
    ),
    MigrationSpec(
        sequence_no=9,
        version="20261215_03_n42_user_auth",
        relative_path="docker/migrations/20261215_n42_user_auth.sql",
        description="Local Auth: Các bảng tài khoản, phân quyền, phiên web và audit bảo mật",
    ),
)


def strip_outer_transaction(sql_content: str) -> str:
    """Loại bỏ cặp BEGIN; / COMMIT; bao ngoài cùng để caller quản lý transaction nguyên tử."""
    stripped = re.sub(r"\A((?:[ \t]*(?:--[^\n]*)?\n)*)[ \t]*BEGIN[ \t]*;", r"\1", sql_content, flags=re.IGNORECASE)
    stripped = re.sub(r"(?im)^[ \t]*COMMIT[ \t]*;\s*\Z", "", stripped)
    return stripped


def ensure_tracking_table(conn: Any) -> None:
    """Khởi tạo schema `n42_meta` và bảng `schema_migrations` nếu chưa tồn tại."""
    old_autocommit = conn.autocommit
    if getattr(conn, "status", 0) != 0:
        conn.rollback()
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS n42_meta;")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS n42_meta.schema_migrations (
                    sequence_no INTEGER NOT NULL UNIQUE CHECK (sequence_no > 0),
                    version VARCHAR(120) PRIMARY KEY,
                    script_path TEXT NOT NULL,
                    checksum_sha256 CHAR(64) NOT NULL,
                    execution_mode VARCHAR(30) NOT NULL
                        CHECK (execution_mode IN ('applied', 'baseline_adopted')),
                    applied_by TEXT NOT NULL DEFAULT current_user,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                    execution_ms INTEGER NOT NULL CHECK (execution_ms >= 0)
                );
                """)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.autocommit = old_autocommit


def get_recorded_migrations(conn: Any) -> List[Dict[str, Any]]:
    """Đọc danh sách các phiên bản migration đã ghi nhận (không tự tạo bảng nếu chưa có)."""
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('n42_meta.schema_migrations');")
        exists = cur.fetchone()[0] is not None
        if not exists:
            return []
        cur.execute("""
            SELECT sequence_no, version, script_path, checksum_sha256,
                   execution_mode, applied_by, applied_at::text,
                   EXTRACT(EPOCH FROM applied_at)::double precision AS applied_at_epoch,
                   execution_ms
            FROM n42_meta.schema_migrations
            ORDER BY sequence_no ASC, applied_at ASC, version ASC;
            """)
        rows: List[Dict[str, Any]] = []
        for row in cur.fetchall():
            rows.append(
                {
                    "sequence_no": int(row[0]),
                    "version": row[1],
                    "script_path": row[2],
                    "checksum_sha256": row[3],
                    "execution_mode": row[4],
                    "applied_by": row[5],
                    "applied_at": row[6],
                    "applied_at_epoch": float(row[7]) if row[7] is not None else None,
                    "execution_ms": int(row[8]),
                }
            )
        return rows


def validate_migration_history(
    recorded_list: Sequence[Dict[str, Any]],
    migrations: Sequence[MigrationSpec] = STORAGE_V2_MIGRATIONS,
    root: Path = REPO_ROOT,
) -> None:
    """Kiểm tra nghiêm ngặt tính hợp lệ, thứ tự liên tục 1..k và SHA-256 của lịch sử migration.

    Từ chối ngay trước khi chạy SQL nếu phát hiện:
      - Phiên bản lạ không thuộc manifest `migrations`.
      - Trùng `sequence_no` hoặc `sequence_no` không khớp định nghĩa của phiên bản.
      - Lịch sử không bắt đầu từ bước 1 hoặc bị thiếu/khuyết bước ở giữa (ví dụ có bước 5 nhưng mất bước 4).
      - Sai thứ tự thời gian (`applied_at` của bước sau nhỏ hơn bước trước) hoặc `execution_mode` sai quy ước.
      - Checksum SHA-256 trong DB không khớp tệp SQL trên đĩa.
    """
    if not recorded_list:
        return

    spec_by_version = {spec.version: spec for spec in migrations}

    # 1. Từ chối mọi version lạ không có trong manifest
    unknown_versions = [rec["version"] for rec in recorded_list if rec["version"] not in spec_by_version]
    if unknown_versions:
        raise MigrationHistoryError(
            f"Lịch sử migration không hợp lệ — phát hiện version lạ không thuộc manifest: {unknown_versions}."
        )

    # 2. Từ chối trùng sequence_no
    seen_seq: set[int] = set()
    duplicate_seqs: List[int] = []
    for rec in recorded_list:
        seq = int(rec["sequence_no"])
        if seq in seen_seq and seq not in duplicate_seqs:
            duplicate_seqs.append(seq)
        seen_seq.add(seq)
    if duplicate_seqs:
        raise MigrationHistoryError(
            f"Lịch sử migration không hợp lệ — trùng sequence_no trong schema_migrations: {duplicate_seqs}."
        )

    if len(recorded_list) > len(migrations):
        raise MigrationHistoryError(
            f"Lịch sử migration có số bản ghi ({len(recorded_list)}) "
            f"vượt quá tổng số bước manifest ({len(migrations)})."
        )

    # 3. Kiểm tra mỗi dòng phải khớp đúng sequence_no chuẩn của chính version đó (bắt lỗi hoán đổi thứ tự)
    mismatched_order: List[str] = []
    for rec in recorded_list:
        spec = spec_by_version[rec["version"]]
        if int(rec["sequence_no"]) != spec.sequence_no:
            mismatched_order.append(
                f"{rec['version']} (recorded sequence_no={rec['sequence_no']}, expected={spec.sequence_no})"
            )
    if mismatched_order:
        raise MigrationHistoryError(f"Lịch sử migration sai thứ tự sequence_no: {', '.join(mismatched_order)}.")

    # 4. Bắt buộc các bản ghi đã lưu phải tạo thành đúng tiền tố liên tục từ bước đầu 1..k (không khuyết bước)
    sorted_records = sorted(recorded_list, key=lambda r: int(r["sequence_no"]))
    expected_prefix = list(migrations[: len(sorted_records)])
    for idx, (rec, expected_spec) in enumerate(zip(sorted_records, expected_prefix)):
        if rec["version"] != expected_spec.version or int(rec["sequence_no"]) != expected_spec.sequence_no:
            recorded_versions = [r["version"] for r in sorted_records]
            raise MigrationHistoryError(
                f"Lịch sử migration bị thiếu bước hoặc không liên tục tại vị trí #{idx + 1}: "
                f"kỳ vọng '{expected_spec.version}' (seq={expected_spec.sequence_no}), "
                f"thực tế thấy '{rec['version']}' (seq={rec['sequence_no']}); lịch sử hiện tại={recorded_versions}."
            )

        # Kiểm tra execution_mode hợp lệ (chỉ bước baseline mới được phép là baseline_adopted)
        mode = rec.get("execution_mode")
        if expected_spec.is_baseline:
            if mode not in ("applied", "baseline_adopted"):
                raise MigrationHistoryError(
                    f"execution_mode không hợp lệ cho bước baseline {expected_spec.version}: {mode!r}."
                )
        elif mode != "applied":
            raise MigrationHistoryError(
                f"Bước non-baseline {expected_spec.version} không được phép có execution_mode={mode!r}."
            )

        # Kiểm tra thứ tự thời gian thực thi không bị chèn lùi bất thường
        if idx > 0:
            prev_epoch = sorted_records[idx - 1].get("applied_at_epoch")
            curr_epoch = rec.get("applied_at_epoch")
            if prev_epoch is not None and curr_epoch is not None and curr_epoch < prev_epoch:
                raise MigrationHistoryError(
                    f"Lịch sử migration sai thứ tự thời gian applied_at: bước {rec['version']} "
                    f"({rec['applied_at']}) nhỏ hơn bước trước {sorted_records[idx - 1]['version']} "
                    f"({sorted_records[idx - 1]['applied_at']})."
                )

    # 5. Kiểm tra toàn vẹn checksum SHA-256 của toàn bộ tiền tố đã áp
    for rec in sorted_records:
        spec = spec_by_version[rec["version"]]
        expected_sha = spec.sha256(root)
        if rec["checksum_sha256"] != expected_sha:
            raise MigrationChecksumError(
                f"Checksum SHA-256 không khớp cho migration đã áp {rec['version']}: "
                f"DB={rec['checksum_sha256']} != file={expected_sha}"
            )


def _normalize_pg_predicate(expr: Optional[str]) -> str:
    """Chuẩn hóa biểu thức WHERE của partial index để đối chiếu không phụ thuộc ngoặc bao ngoài."""
    if not expr:
        return ""
    text = " ".join(expr.strip().split())
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        balanced = True
        for idx, ch in enumerate(text):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(text) - 1:
                    balanced = False
                    break
        if balanced and depth == 0:
            text = text[1:-1].strip()
        else:
            break
    return text


def _normalize_check_constraintdef(defn: Optional[str]) -> str:
    """Chuẩn hóa pg_get_constraintdef(oid) của ràng buộc CHECK về biểu thức lõi để đối chiếu."""
    if not defn:
        return ""
    body = " ".join(defn.strip().split())
    if body.upper().startswith("CHECK"):
        body = body[5:].strip()
    if body.upper().endswith("NOT VALID"):
        body = body[:-9].strip()
    return _normalize_pg_predicate(body)


def inspect_baseline_state(conn: Any) -> str:
    """Phân loại và xác thực đầy đủ ràng buộc của baseline Storage v2: 'empty', 'storage_v2', hoặc báo lỗi."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            ORDER BY table_name;
            """)
        public_tables = [row[0] for row in cur.fetchall()]

        if not public_tables:
            return "empty"

        if "incident_events" in public_tables or "incidents" in public_tables:
            raise MigrationIntegrityError(
                "Phát hiện bảng schema cũ N42-16 (incidents/incident_events); "
                "Storage v2 yêu cầu sao lưu và dựng mới, không chạy đè trực tiếp."
            )

        missing_core = sorted(set(CORE_STORAGE_V2_TABLES) - set(public_tables))
        if missing_core:
            raise MigrationIntegrityError(
                f"Lược đồ public hiện tại không đầy đủ 9 bảng Storage v2 (thiếu: {missing_core})."
            )

        cur.execute("""
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'events'
              AND column_name IN ('raw_payload', 'event_timestamp');
            """)
        legacy_cols = [row[0] for row in cur.fetchall()]
        if legacy_cols:
            raise MigrationIntegrityError(
                f"Bảng public.events còn chứa cột legacy N42-16 ({legacy_cols}); từ chối nâng cấp Storage v2."
            )

        # Kiểm tra domain n42_correlation_scope
        cur.execute("""
            SELECT EXISTS (
                SELECT 1
                FROM pg_type t
                JOIN pg_namespace n ON n.oid = t.typnamespace
                WHERE n.nspname = 'public' AND t.typname = 'n42_correlation_scope' AND t.typtype = 'd'
            );
            """)
        if not cur.fetchone()[0]:
            raise MigrationIntegrityError("Thiếu domain bắt buộc public.n42_correlation_scope của Storage v2.")

        # Kiểm tra hypertable events phân vùng theo received_at
        cur.execute("""
            SELECT d.column_name
            FROM timescaledb_information.hypertables h
            JOIN timescaledb_information.dimensions d
              ON d.hypertable_schema = h.hypertable_schema
             AND d.hypertable_name = h.hypertable_name
             AND d.dimension_number = 1
            WHERE h.hypertable_schema = 'public' AND h.hypertable_name = 'events';
            """)
        dim_row = cur.fetchone()
        if not dim_row or dim_row[0] != "received_at":
            raise MigrationIntegrityError("Bảng public.events không phải hypertable phân vùng theo received_at.")

        # Đọc toàn bộ PK, UNIQUE, FK, CHECK trong schema public cùng thứ tự cột, trạng thái convalidated và định nghĩa
        cur.execute("""
            SELECT src.relname AS src_table,
                   con.conname,
                   con.contype::text,
                   con.convalidated,
                   con.condeferrable,
                   con.condeferred,
                   ARRAY(
                       SELECT a.attname::text
                       FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                       JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                       ORDER BY k.ord
                   ) AS src_cols,
                   COALESCE(dst.relname, '') AS dst_table,
                   CASE WHEN con.confrelid <> 0 THEN
                       ARRAY(
                           SELECT a.attname::text
                           FROM unnest(con.confkey) WITH ORDINALITY AS k(attnum, ord)
                           JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
                           ORDER BY k.ord
                       )
                   ELSE ARRAY[]::text[] END AS dst_cols,
                   con.connoinherit,
                   CASE WHEN con.contype = 'c' THEN pg_get_constraintdef(con.oid) ELSE '' END AS check_def
            FROM pg_constraint con
            JOIN pg_class src ON src.oid = con.conrelid
            JOIN pg_namespace nsp ON nsp.oid = src.relnamespace
            LEFT JOIN pg_class dst ON dst.oid = con.confrelid
            WHERE nsp.nspname = 'public'
              AND con.contype IN ('p', 'u', 'f', 'c');
            """)
        constraint_rows = cur.fetchall()

        unvalidated = [f"{r[0]}.{r[1]}" for r in constraint_rows if not bool(r[3])]
        if unvalidated:
            raise MigrationIntegrityError(
                f"Baseline Storage v2 có ràng buộc chưa được validate (convalidated=false): {sorted(unvalidated)}."
            )

        key_signatures = {(r[0], r[2], tuple(r[6])) for r in constraint_rows if r[2] in ("p", "u") and bool(r[3])}
        missing_keys = [
            f"{tbl}({contype}:{','.join(cols)})"
            for (tbl, contype, cols) in REQUIRED_BASELINE_KEY_CONSTRAINTS
            if (tbl, contype, cols) not in key_signatures
        ]
        if missing_keys:
            raise MigrationIntegrityError(
                f"Baseline Storage v2 thiếu khóa chính / khóa locator UNIQUE bắt buộc: {missing_keys}."
            )

        named_keys_present = {(r[0], r[1], r[2]) for r in constraint_rows if r[2] in ("p", "u") and bool(r[3])}
        missing_named_keys = [
            f"{tbl}.{cname}({ctype})"
            for (tbl, cname, ctype) in REQUIRED_NAMED_KEY_CONSTRAINTS
            if (tbl, cname, ctype) not in named_keys_present
        ]
        if missing_named_keys:
            raise MigrationIntegrityError(
                f"Baseline Storage v2 thiếu định danh khóa locator bắt buộc: {missing_named_keys}."
            )

        # Đối chiếu toàn bộ 10 khóa ngoại bắt buộc (cột nguồn, bảng đích, cột đích, tính deferrable và tên nếu quy định)
        fk_rows = [r for r in constraint_rows if r[2] == "f" and bool(r[3])]
        missing_fks: List[str] = []
        for src_tbl, src_cols, dst_tbl, dst_cols, must_defer, expected_name in REQUIRED_BASELINE_FOREIGN_KEYS:
            matched = False
            for r in fk_rows:
                r_src_tbl, r_name, _, _, r_deferrable, r_deferred, r_src_cols, r_dst_tbl, r_dst_cols = r[:9]
                if (
                    r_src_tbl == src_tbl
                    and tuple(r_src_cols) == src_cols
                    and r_dst_tbl == dst_tbl
                    and tuple(r_dst_cols) == dst_cols
                    and (expected_name is None or r_name == expected_name)
                    and (not must_defer or (bool(r_deferrable) and bool(r_deferred)))
                ):
                    matched = True
                    break
            if not matched:
                label = expected_name or f"{src_tbl}({','.join(src_cols)})->{dst_tbl}({','.join(dst_cols)})"
                if must_defer:
                    label += " [DEFERRABLE INITIALLY DEFERRED]"
                missing_fks.append(label)
        if missing_fks:
            raise MigrationIntegrityError(
                f"Baseline Storage v2 thiếu khóa ngoại (FK) bắt buộc hoặc sai thuộc tính deferrable: {missing_fks}."
            )

        # Kiểm tra các CHECK constraint cốt lõi: đúng tên, đã validate, không NO INHERIT và đúng biểu thức thực tế
        valid_named_checks: Dict[Tuple[str, str], str] = {}
        valid_table_check_exprs: Dict[str, set[str]] = {}
        for r in constraint_rows:
            if r[2] == "c" and bool(r[3]) and not bool(r[9]):
                norm_expr = _normalize_check_constraintdef(r[10])
                valid_named_checks[(r[0], r[1])] = norm_expr
                valid_table_check_exprs.setdefault(r[0], set()).add(norm_expr)

        invalid_checks: List[str] = []
        for tbl, cname, expected_exprs in REQUIRED_BASELINE_CHECK_CONSTRAINTS:
            actual_expr = valid_named_checks.get((tbl, cname))
            if actual_expr is None:
                invalid_checks.append(f"{tbl}.{cname} (thiếu hoặc NO INHERIT / chưa validate)")
                continue
            if actual_expr not in expected_exprs:
                invalid_checks.append(
                    f"{tbl}.{cname} (sai biểu thức CHECK: '{actual_expr}', kỳ vọng '{expected_exprs[0]}')"
                )

        for tbl, label, expected_exprs in REQUIRED_BASELINE_TABLE_CHECK_EXPRESSIONS:
            present_exprs = valid_table_check_exprs.get(tbl, set())
            if not any(exp in present_exprs for exp in expected_exprs):
                invalid_checks.append(f"{label} (thiếu hoặc sai biểu thức CHECK bắt buộc trên bảng {tbl})")

        if invalid_checks:
            raise MigrationIntegrityError(
                f"Baseline Storage v2 thiếu hoặc sai biểu thức ràng buộc CHECK cốt lõi: {invalid_checks}."
            )

        # Kiểm tra 3 unique partial index bắt buộc: đúng tên, đúng cột key, đúng btree và đúng predicate
        cur.execute("""
            SELECT tbl.relname AS table_name,
                   idx_cls.relname AS index_name,
                   am.amname AS access_method,
                   i.indnkeyatts,
                   i.indnatts,
                   ARRAY(
                       SELECT COALESCE(a.attname::text, '<expr>')
                       FROM unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord)
                       LEFT JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
                       WHERE k.ord <= i.indnkeyatts
                       ORDER BY k.ord
                   ) AS key_columns,
                   pg_get_expr(i.indpred, i.indrelid) AS predicate_expr
            FROM pg_index i
            JOIN pg_class tbl ON tbl.oid = i.indrelid
            JOIN pg_namespace nsp ON nsp.oid = tbl.relnamespace
            JOIN pg_class idx_cls ON idx_cls.oid = i.indexrelid
            JOIN pg_am am ON am.oid = idx_cls.relam
            WHERE nsp.nspname = 'public'
              AND i.indisunique
              AND i.indisvalid
              AND i.indislive
              AND i.indpred IS NOT NULL;
            """)
        partial_indexes_by_key: Dict[Tuple[str, str], Tuple[str, int, int, Tuple[str, ...], str]] = {
            (r[0], r[1]): (
                str(r[2]),
                int(r[3]),
                int(r[4]),
                tuple(r[5]),
                _normalize_pg_predicate(r[6]),
            )
            for r in cur.fetchall()
        }
        invalid_partial_uqs: List[str] = []
        for tbl, iname, expected_cols, expected_preds in REQUIRED_BASELINE_UNIQUE_PARTIAL_INDEXES:
            actual = partial_indexes_by_key.get((tbl, iname))
            if actual is None:
                invalid_partial_uqs.append(f"{tbl}.{iname} (thiếu hoặc không phải unique partial index hợp lệ)")
                continue
            amname, nkeyatts, natts, actual_cols, actual_pred = actual
            if amname != "btree" or nkeyatts != natts or actual_cols != expected_cols:
                invalid_partial_uqs.append(
                    f"{tbl}.{iname} (sai định nghĩa cột/kiểu: {amname} {actual_cols}, kỳ vọng btree {expected_cols})"
                )
                continue
            if actual_pred not in expected_preds:
                invalid_partial_uqs.append(
                    f"{tbl}.{iname} (sai điều kiện WHERE: '{actual_pred}', kỳ vọng {expected_preds[0]})"
                )
        if invalid_partial_uqs:
            raise MigrationIntegrityError(
                f"Baseline Storage v2 thiếu hoặc sai định nghĩa unique partial index bắt buộc: {invalid_partial_uqs}."
            )

    return "storage_v2"


def run_storage_v2_migrations(
    conn: Any,
    migrations: Sequence[MigrationSpec] = STORAGE_V2_MIGRATIONS,
    root: Path = REPO_ROOT,
) -> List[MigrationStepOutcome]:
    """Thực thi tuần tự chuỗi migration Storage v2 với khóa tư vấn, preflight nghiêm ngặt và transaction nguyên tử."""
    old_autocommit = conn.autocommit
    if getattr(conn, "status", 0) != 0:
        conn.rollback()
    conn.autocommit = False

    lock_acquired = False
    outcomes: List[MigrationStepOutcome] = []
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s, %s);", (ADVISORY_LOCK_NS, ADVISORY_LOCK_KEY))
            lock_acquired = bool(cur.fetchone()[0])
            if not lock_acquired:
                raise MigrationError("Không lấy được advisory lock migration (đang có tiến trình migration khác chạy).")
        conn.commit()

        # Preflight 1: Đọc và kiểm tra tính hợp lệ của lịch sử migration TRƯỚC khi tạo/sửa bất kỳ bảng nào
        recorded_list = get_recorded_migrations(conn)
        conn.rollback()
        validate_migration_history(recorded_list, migrations=migrations, root=root)
        recorded_by_version = {item["version"]: item for item in recorded_list}

        # Preflight 2: Nếu bước baseline chưa được ghi nhận, kiểm tra toàn bộ ràng buộc baseline TRƯỚC khi
        # tạo n42_meta.schema_migrations để bảo đảm khi từ chối không làm thay đổi schema hay tạo bảng thừa.
        prechecked_baseline_state: Optional[str] = None
        for spec in migrations:
            if spec.is_baseline and spec.version not in recorded_by_version:
                prechecked_baseline_state = inspect_baseline_state(conn)
                conn.rollback()
                break

        # Sau khi vượt qua toàn bộ kiểm tra preflight, mới khởi tạo bảng tracking (nếu chưa có)
        ensure_tracking_table(conn)
        conn.autocommit = False

        for spec in migrations:
            checksum = spec.sha256(root)
            if spec.version in recorded_by_version:
                outcomes.append(
                    MigrationStepOutcome(
                        sequence_no=spec.sequence_no,
                        version=spec.version,
                        script_path=spec.relative_path,
                        checksum_sha256=checksum,
                        action="skipped_already_applied",
                        execution_ms=0,
                    )
                )
                continue

            started = time.monotonic()
            try:
                if spec.is_baseline:
                    baseline_state = (
                        prechecked_baseline_state
                        if prechecked_baseline_state is not None
                        else inspect_baseline_state(conn)
                    )
                    if baseline_state == "storage_v2":
                        execution_mode = "baseline_adopted"
                        elapsed_ms = int((time.monotonic() - started) * 1000)
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                INSERT INTO n42_meta.schema_migrations
                                    (sequence_no, version, script_path, checksum_sha256, execution_mode, execution_ms)
                                VALUES (%s, %s, %s, %s, %s, %s);
                                """,
                                (
                                    spec.sequence_no,
                                    spec.version,
                                    spec.relative_path,
                                    checksum,
                                    execution_mode,
                                    elapsed_ms,
                                ),
                            )
                        conn.commit()
                        outcomes.append(
                            MigrationStepOutcome(
                                sequence_no=spec.sequence_no,
                                version=spec.version,
                                script_path=spec.relative_path,
                                checksum_sha256=checksum,
                                action=execution_mode,
                                execution_ms=elapsed_ms,
                            )
                        )
                        continue

                sql_raw = spec.resolve_path(root).read_text(encoding="utf-8")
                sql_body = strip_outer_transaction(sql_raw)
                with conn.cursor() as cur:
                    if sql_body.strip():
                        cur.execute(sql_body)
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    cur.execute(
                        """
                        INSERT INTO n42_meta.schema_migrations
                            (sequence_no, version, script_path, checksum_sha256, execution_mode, execution_ms)
                        VALUES (%s, %s, %s, %s, 'applied', %s);
                        """,
                        (
                            spec.sequence_no,
                            spec.version,
                            spec.relative_path,
                            checksum,
                            elapsed_ms,
                        ),
                    )
                conn.commit()
                outcomes.append(
                    MigrationStepOutcome(
                        sequence_no=spec.sequence_no,
                        version=spec.version,
                        script_path=spec.relative_path,
                        checksum_sha256=checksum,
                        action="applied",
                        execution_ms=elapsed_ms,
                    )
                )
            except MigrationError:
                conn.rollback()
                raise
            except Exception as exc:
                conn.rollback()
                sqlstate = getattr(exc, "pgcode", None)
                raise MigrationExecutionError(spec.version, spec.relative_path, sqlstate, exc) from exc

        return outcomes
    finally:
        if lock_acquired:
            try:
                if getattr(conn, "status", 0) != 0:
                    conn.rollback()
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_advisory_unlock(%s, %s);", (ADVISORY_LOCK_NS, ADVISORY_LOCK_KEY))
                conn.commit()
            except Exception:
                pass
        conn.autocommit = old_autocommit


def collect_reconciliation_snapshot(conn: Any) -> Dict[str, Any]:
    """Thu thập snapshot schema, phiên bản, số bản ghi, digest dữ liệu và kiểm tra bất biến."""
    old_autocommit = conn.autocommit
    if getattr(conn, "status", 0) != 0:
        conn.rollback()
    conn.autocommit = True
    try:
        snapshot: Dict[str, Any] = {}
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(), current_user, version();")
            db_name, db_user, pg_version = cur.fetchone()
            snapshot["database"] = db_name
            snapshot["captured_by"] = db_user
            snapshot["postgres_version"] = pg_version

            cur.execute("SELECT extname, extversion FROM pg_extension ORDER BY extname;")
            snapshot["extensions"] = {row[0]: row[1] for row in cur.fetchall()}

            cur.execute("""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                ORDER BY table_name;
                """)
            public_tables = [row[0] for row in cur.fetchall()]
            snapshot["public_tables"] = public_tables

            cur.execute("""
                SELECT table_name
                FROM information_schema.views
                WHERE table_schema = 'public'
                ORDER BY table_name;
                """)
            snapshot["public_views"] = [row[0] for row in cur.fetchall()]

            recorded = get_recorded_migrations(conn)
            for item in recorded:
                item.pop("applied_at_epoch", None)
            snapshot["recorded_migrations"] = recorded

            # Số dòng từng bảng hiện có trong public
            row_counts: Dict[str, int] = {}
            for tbl in public_tables:
                cur.execute(f'SELECT count(*) FROM public."{tbl}";')
                row_counts[tbl] = int(cur.fetchone()[0])
            snapshot["row_counts"] = row_counts

            # Thông tin hypertable & số chunk của events
            cur.execute("""
                SELECT h.hypertable_name, h.compression_enabled, d.column_name, d.time_interval::text,
                       (SELECT count(*) FROM timescaledb_information.chunks c
                        WHERE c.hypertable_schema = 'public' AND c.hypertable_name = h.hypertable_name) AS chunk_count
                FROM timescaledb_information.hypertables h
                LEFT JOIN timescaledb_information.dimensions d
                  ON d.hypertable_schema = h.hypertable_schema
                 AND d.hypertable_name = h.hypertable_name
                 AND d.dimension_number = 1
                WHERE h.hypertable_schema = 'public'
                ORDER BY h.hypertable_name;
                """)
            snapshot["hypertables"] = [
                {
                    "hypertable_name": r[0],
                    "compression_enabled": bool(r[1]),
                    "dimension_column": r[2],
                    "chunk_time_interval": r[3],
                    "chunk_count": int(r[4]),
                }
                for r in cur.fetchall()
            ]

            # Cột của bảng events (để đối chiếu effective_ts trước và sau)
            cur.execute("""
                SELECT column_name, data_type, is_nullable, is_generated
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'events'
                ORDER BY ordinal_position;
                """)
            events_columns = [
                {
                    "column_name": r[0],
                    "data_type": r[1],
                    "is_nullable": r[2],
                    "is_generated": r[3],
                }
                for r in cur.fetchall()
            ]
            snapshot["events_columns"] = events_columns
            has_effective_ts = any(col["column_name"] == "effective_ts" for col in events_columns)

            # Danh sách chỉ mục trong schema public (bỏ qua chunk nội bộ _timescaledb_internal)
            cur.execute("""
                SELECT tablename, indexname
                FROM pg_indexes
                WHERE schemaname = 'public'
                ORDER BY tablename, indexname;
                """)
            indexes_by_table: Dict[str, List[str]] = {}
            for tbl, idx in cur.fetchall():
                indexes_by_table.setdefault(tbl, []).append(idx)
            snapshot["public_indexes"] = indexes_by_table

            # Ràng buộc (constraints) và trạng thái convalidated trong public
            cur.execute("""
                SELECT rel.relname AS table_name, con.conname, con.contype::text, con.convalidated,
                       pg_get_constraintdef(con.oid) AS definition
                FROM pg_constraint con
                JOIN pg_class rel ON rel.oid = con.conrelid
                JOIN pg_namespace nsp ON nsp.oid = rel.relnamespace
                WHERE nsp.nspname = 'public'
                ORDER BY rel.relname, con.conname;
                """)
            constraints: List[Dict[str, Any]] = []
            unvalidated_count = 0
            for tbl, conname, contype, validated, definition in cur.fetchall():
                if not validated:
                    unvalidated_count += 1
                constraints.append(
                    {
                        "table_name": tbl,
                        "name": conname,
                        "type": contype,
                        "validated": bool(validated),
                        "definition": definition,
                    }
                )
            snapshot["constraints"] = constraints

            # Trigger nghiệp vụ trong public
            cur.execute("""
                SELECT c.relname AS table_name, t.tgname
                FROM pg_trigger t
                JOIN pg_class c ON c.oid = t.tgrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND NOT t.tgisinternal
                ORDER BY c.relname, t.tgname;
                """)
            triggers_by_table: Dict[str, List[str]] = {}
            for tbl, tg in cur.fetchall():
                triggers_by_table.setdefault(tbl, []).append(tg)
            snapshot["public_triggers"] = triggers_by_table

            # Digest định danh dữ liệu để đối soát bất biến trước/sau mà không lộ raw_payload
            digests: Dict[str, str] = {}
            if "devices" in public_tables:
                cur.execute("""
                    SELECT COALESCE(
                        md5(string_agg(
                            concat_ws('|', id::text, hostname, md5(source_metadata::text)),
                            E'\n' ORDER BY id
                        )),
                        'empty'
                    )
                    FROM public.devices;
                    """)
                digests["devices"] = cur.fetchone()[0]

            if "raw_syslogs" in public_tables:
                cur.execute("""
                    SELECT COALESCE(
                        md5(string_agg(
                            concat_ws(
                                '|',
                                raw_id::text,
                                to_char(received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                                ingest_source,
                                correlation_scope::text,
                                parse_status,
                                COALESCE(event_id::text, 'NULL'),
                                COALESCE(
                                    to_char(event_received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                                    'NULL'
                                ),
                                md5(raw_payload)
                            ),
                            E'\n' ORDER BY raw_id
                        )),
                        'empty'
                    )
                    FROM public.raw_syslogs;
                    """)
                digests["raw_syslogs"] = cur.fetchone()[0]

            if "events" in public_tables:
                cur.execute("""
                    SELECT COALESCE(
                        md5(string_agg(
                            concat_ws(
                                '|',
                                id::text,
                                to_char(received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                                creator_raw_id::text,
                                correlation_scope::text,
                                time_status,
                                COALESCE(
                                    to_char(event_time AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                                    'NULL'
                                ),
                                normalization_status,
                                COALESCE(device_id::text, 'NULL'),
                                COALESCE(hostname, 'NULL'),
                                COALESCE(severity::text, 'NULL'),
                                category,
                                md5(COALESCE(message, ''))
                            ),
                            E'\n' ORDER BY received_at, id
                        )),
                        'empty'
                    )
                    FROM public.events;
                    """)
                digests["events"] = cur.fetchone()[0]

            if "alerts" in public_tables:
                cur.execute("""
                    SELECT COALESCE(
                        md5(string_agg(
                            concat_ws(
                                '|',
                                id::text,
                                rule_key,
                                rule_version,
                                correlation_scope::text,
                                signal_status,
                                workflow_status,
                                status,
                                state_version::text,
                                event_count::text
                            ),
                            E'\n' ORDER BY id
                        )),
                        'empty'
                    )
                    FROM public.alerts;
                    """)
                digests["alerts"] = cur.fetchone()[0]

            if "alert_events" in public_tables:
                cur.execute("""
                    SELECT COALESCE(
                        md5(string_agg(
                            concat_ws(
                                '|',
                                alert_id::text,
                                event_id::text,
                                to_char(event_received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                                correlation_scope::text,
                                relation_type,
                                evidence_active::text
                            ),
                            E'\n' ORDER BY alert_id, event_received_at, event_id
                        )),
                        'empty'
                    )
                    FROM public.alert_events;
                    """)
                digests["alert_events"] = cur.fetchone()[0]

            if "alert_state_history" in public_tables:
                cur.execute("""
                    SELECT COALESCE(
                        md5(string_agg(
                            concat_ws('|', id::text, alert_id::text, state_version::text, reason_code),
                            E'\n' ORDER BY alert_id, state_version
                        )),
                        'empty'
                    )
                    FROM public.alert_state_history;
                    """)
                digests["alert_state_history"] = cur.fetchone()[0]

            snapshot["data_digests"] = digests

            # Kiểm tra bất biến toàn vẹn quan hệ (mọi chỉ số lỗi phải bằng 0)
            invariants: Dict[str, int] = {"unvalidated_constraints": unvalidated_count}
            if {"events", "raw_syslogs"}.issubset(public_tables):
                cur.execute("""
                    SELECT count(*)
                    FROM public.events e
                    LEFT JOIN public.raw_syslogs r
                      ON r.raw_id = e.creator_raw_id
                     AND r.event_id = e.id
                     AND r.event_received_at = e.received_at
                     AND r.correlation_scope = e.correlation_scope
                     AND r.parse_status = e.normalization_status
                    WHERE r.raw_id IS NULL;
                    """)
                invariants["orphan_events_missing_creator"] = int(cur.fetchone()[0])

                cur.execute("""
                    SELECT count(*)
                    FROM public.raw_syslogs r
                    LEFT JOIN public.events e
                      ON e.id = r.event_id
                     AND e.received_at = r.event_received_at
                     AND e.correlation_scope = r.correlation_scope
                    WHERE r.parse_status IN ('success', 'partial', 'reused')
                      AND e.id IS NULL;
                    """)
                invariants["linked_raws_missing_event"] = int(cur.fetchone()[0])

                cur.execute("""
                    SELECT count(*)
                    FROM public.raw_syslogs
                    WHERE parse_status IN ('pending', 'failed')
                      AND (event_id IS NOT NULL OR event_received_at IS NOT NULL);
                    """)
                invariants["unlinked_raws_with_locator"] = int(cur.fetchone()[0])

                cur.execute("""
                    SELECT parse_status, count(*)
                    FROM public.raw_syslogs
                    GROUP BY parse_status
                    ORDER BY parse_status;
                    """)
                snapshot["raw_parse_status_breakdown"] = {r[0]: int(r[1]) for r in cur.fetchall()}

            if has_effective_ts:
                cur.execute("""
                    SELECT count(*)
                    FROM public.events
                    WHERE effective_ts IS DISTINCT FROM COALESCE(event_time, received_at);
                    """)
                invariants["effective_ts_mismatch"] = int(cur.fetchone()[0])

            if {"alerts", "alert_events", "events"}.issubset(public_tables):
                cur.execute("""
                    SELECT count(*)
                    FROM public.alert_events ae
                    LEFT JOIN public.alerts a
                      ON a.id = ae.alert_id
                     AND a.correlation_scope = ae.correlation_scope
                    WHERE a.id IS NULL;
                    """)
                invariants["alert_events_missing_alert_or_scope"] = int(cur.fetchone()[0])

                cur.execute("""
                    SELECT count(*)
                    FROM public.alert_events ae
                    LEFT JOIN public.events e
                      ON e.id = ae.event_id
                     AND e.received_at = ae.event_received_at
                     AND e.correlation_scope = ae.correlation_scope
                    WHERE e.id IS NULL;
                    """)
                invariants["alert_events_missing_event_or_scope"] = int(cur.fetchone()[0])

                cur.execute("""
                    SELECT count(*)
                    FROM public.alerts a
                    WHERE a.event_count <> (
                        SELECT count(*) FROM public.alert_events ae WHERE ae.alert_id = a.id
                    );
                    """)
                invariants["alert_event_count_mismatch"] = int(cur.fetchone()[0])

                if "alert_evidence_counts" in snapshot["public_views"]:
                    cur.execute("""
                        SELECT count(*)
                        FROM public.alert_evidence_counts v
                        JOIN public.alerts a ON a.id = v.alert_id
                        WHERE v.current_evidence_count <> (
                            SELECT count(*)
                            FROM public.alert_events ae
                            WHERE ae.alert_id = a.id AND ae.evidence_active
                        );
                        """)
                    invariants["alert_evidence_view_active_mismatch"] = int(cur.fetchone()[0])

            snapshot["invariant_violations"] = invariants
        return snapshot
    finally:
        conn.autocommit = old_autocommit


def compare_pre_post_snapshots(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """Đối soát bảo toàn dữ liệu hiện hữu và các đối tượng schema nâng cấp giữa trước và sau."""
    preserved_tables = (
        "devices",
        "raw_syslogs",
        "events",
        "rule_group_states",
        "alerts",
        "alert_events",
        "alert_state_history",
        "pipeline_runtime_status",
    )
    count_diffs: Dict[str, Dict[str, int]] = {}
    for tbl in preserved_tables:
        pre_count = before["row_counts"].get(tbl, 0)
        post_count = after["row_counts"].get(tbl, 0)
        if pre_count != post_count:
            count_diffs[tbl] = {"before": pre_count, "after": post_count}

    # rules có thể giữ nguyên hoặc tăng thêm từ seed mặc định, không bao giờ được giảm
    pre_rules = before["row_counts"].get("rules", 0)
    post_rules = after["row_counts"].get("rules", 0)
    rules_decreased = post_rules < pre_rules

    digest_keys = ("devices", "raw_syslogs", "events", "alerts", "alert_events", "alert_state_history")
    digest_diffs: Dict[str, Dict[str, Optional[str]]] = {}
    for key in digest_keys:
        pre_d = before["data_digests"].get(key)
        post_d = after["data_digests"].get(key)
        if pre_d != post_d:
            digest_diffs[key] = {"before": pre_d, "after": post_d}

    nonzero_invariants = {k: v for k, v in after["invariant_violations"].items() if v != 0}
    missing_tables = sorted((set(CORE_STORAGE_V2_TABLES) | set(UPGRADE_ADDED_TABLES)) - set(after["public_tables"]))
    events_indexes = set(after["public_indexes"].get("events", []))
    required_n42_67_indexes = {
        "idx_events_live_effective_ts_v2",
        "idx_events_live_hostname_effective_ts_v2",
    }
    missing_n42_67_indexes = sorted(required_n42_67_indexes - events_indexes)
    has_effective_ts = any(c["column_name"] == "effective_ts" for c in after["events_columns"])

    passed = (
        not count_diffs
        and not rules_decreased
        and not digest_diffs
        and not nonzero_invariants
        and not missing_tables
        and not missing_n42_67_indexes
        and has_effective_ts
    )
    return {
        "passed": passed,
        "preserved_row_count_diffs": count_diffs,
        "rules_count": {"before": pre_rules, "after": post_rules, "decreased": rules_decreased},
        "data_digest_diffs": digest_diffs,
        "post_invariant_violations": nonzero_invariants,
        "missing_expected_tables": missing_tables,
        "missing_n42_67_indexes": missing_n42_67_indexes,
        "has_effective_ts_column": has_effective_ts,
    }


def serialize_outcomes(outcomes: Sequence[MigrationStepOutcome]) -> List[Dict[str, Any]]:
    """Chuyển danh sách MigrationStepOutcome sang dict phục vụ xuất JSON bằng chứng."""
    return [asdict(item) for item in outcomes]
