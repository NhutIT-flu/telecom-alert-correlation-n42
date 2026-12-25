"""Trình thực thi và quản lý phiên bản nâng cấp migration Storage v2 (Module M4 - Lưu trữ).

Thực hiện cho ticket Jira N42-113 (BE2 - Phạm Tấn Thành).
Đặc điểm:
  - Không sửa đổi các tệp SQL hiện có của dự án.
  - Lưu lịch sử phiên bản và SHA-256 tại bảng riêng `n42_meta.schema_migrations`
    (chỉ tạo khi chạy runner, giữ nguyên 9 bảng `public` khi chạy bootstrap verify).
  - Bọc mỗi bước migration cùng bản ghi version trong một transaction PostgreSQL nguyên tử.
  - Nhận diện an toàn baseline Storage v2 đã tồn tại trên DB lab hiện hữu, kiểm tra
    chạy lại idempotent/no-op và từ chối nếu tệp migration đã áp bị thay đổi checksum.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Sequence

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


class MigrationError(RuntimeError):
    """Lỗi cơ sở của trình chạy migration Storage v2."""


class MigrationIntegrityError(MigrationError):
    """Lỗi khi lược đồ hiện hữu không khớp tiền điều kiện Storage v2."""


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
                    sequence_no INTEGER NOT NULL,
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
                   execution_mode, applied_by, applied_at::text, execution_ms
            FROM n42_meta.schema_migrations
            ORDER BY sequence_no ASC, version ASC;
            """)
        columns = [
            "sequence_no",
            "version",
            "script_path",
            "checksum_sha256",
            "execution_mode",
            "applied_by",
            "applied_at",
            "execution_ms",
        ]
        return [dict(zip(columns, row)) for row in cur.fetchall()]


def inspect_baseline_state(conn: Any) -> str:
    """Phân loại trạng thái baseline hiện tại của DB: 'empty', 'storage_v2', hoặc báo lỗi."""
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

    return "storage_v2"


def run_storage_v2_migrations(
    conn: Any,
    migrations: Sequence[MigrationSpec] = STORAGE_V2_MIGRATIONS,
    root: Path = REPO_ROOT,
) -> List[MigrationStepOutcome]:
    """Thực thi tuần tự chuỗi migration Storage v2 với khóa tư vấn và transaction nguyên tử."""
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

        ensure_tracking_table(conn)
        conn.autocommit = False

        recorded_list = get_recorded_migrations(conn)
        conn.commit()
        recorded_by_version = {item["version"]: item for item in recorded_list}

        # Kiểm tra toàn vẹn SHA-256 của mọi phiên bản đã áp trước khi chạy bước mới.
        spec_by_version = {spec.version: spec for spec in migrations}
        for version, record in recorded_by_version.items():
            spec = spec_by_version.get(version)
            if spec is None:
                continue
            expected_sha = spec.sha256(root)
            if record["checksum_sha256"] != expected_sha:
                raise MigrationChecksumError(
                    f"Checksum SHA-256 không khớp cho migration đã áp {version}: "
                    f"DB={record['checksum_sha256']} != file={expected_sha}"
                )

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
                    baseline_state = inspect_baseline_state(conn)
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

            snapshot["recorded_migrations"] = get_recorded_migrations(conn)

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
