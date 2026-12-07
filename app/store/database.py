"""Quản lý kết nối và thực thi DDL Lược đồ TimescaleDB (Module M4 - CSDL Chuỗi thời gian).

Thực hiện cho ticket Jira N42-30 (BE2 - Phạm Tấn Thành).
Căn cứ:
  - docker/init-db.sql
  - docs/N42-16_DESIGN.md
  - docs/DECISIONS.md (D-02)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

INIT_DB_PATH = Path(__file__).resolve().parents[2] / "docker" / "migrations" / "20261201_n42_storage_v2_fresh.sql"


def parse_sql_statements(sql_content: str) -> List[str]:
    """Tách SQL, loại comment dòng/block và statement rỗng."""
    without_block_comments = re.sub(r"/\*.*?\*/", "", sql_content, flags=re.DOTALL)
    executable_lines = [line.split("--", 1)[0].strip() for line in without_block_comments.splitlines()]
    executable_sql = "\n".join(executable_lines)

    statements: List[str] = []
    for raw in executable_sql.split(";"):
        statement = raw.strip()
        if statement and statement.upper() not in {"BEGIN", "COMMIT"}:
            statements.append(statement)
    return statements


def apply_init_ddl(conn: Any, sql_path: Optional[Path] = None) -> int:
    """Áp dụng DDL nghiệp vụ trong một transaction và trả về số batch đã chạy.

    Mọi câu lệnh thành công hoặc cùng rollback khi có lỗi. Không dùng
    autocommit để tránh để lại bảng/index được tạo trước câu lệnh lỗi.
    """
    if sql_path is None:
        sql_path = INIT_DB_PATH

    assert sql_path.exists(), f"Không tìm thấy tệp DDL: {sql_path}"
    content = sql_path.read_text(encoding="utf-8")
    # Strip the canonical script's outer transaction. The caller owns it here.
    # Send the SQL as one batch so semicolons in PL/pgSQL bodies stay intact.
    content = re.sub(r"\A((?:[ \t]*(?:--[^\n]*)?\n)*)[ \t]*BEGIN[ \t]*;", r"\1", content, flags=re.I)
    content = re.sub(r"(?im)^[ \t]*COMMIT[ \t]*;\s*\Z", "", content)
    if not content.strip():
        return 0

    old_autocommit = conn.autocommit
    if conn.status != 0:
        conn.rollback()
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute(content)
        conn.commit()
        return 1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.autocommit = old_autocommit


def get_hypertable_info(conn: Any, table_name: str = "events") -> Optional[Dict[str, Any]]:
    """Truy vấn thông tin Hypertable từ view hệ thống TimescaleDB."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT h.hypertable_name, h.compression_enabled, d.column_name, d.time_interval
            FROM timescaledb_information.hypertables h
            LEFT JOIN timescaledb_information.dimensions d
                ON h.hypertable_name = d.hypertable_name AND d.dimension_number = 1
            WHERE h.hypertable_name = %s;
            """,
            (table_name,),
        )
        row = cur.fetchone()
        if not row:
            return None

        return {
            "hypertable_name": row[0],
            "compression_enabled": row[1],
            "dimension_column": row[2],
            "chunk_time_interval": str(row[3]),
        }


def get_table_indexes(conn: Any, table_name: str) -> List[str]:
    """Lấy danh sách các chỉ mục đã được tạo trên bảng."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT indexname FROM pg_indexes
            WHERE tablename = %s;
            """,
            (table_name,),
        )
        return [row[0] for row in cur.fetchall()]


def check_table_constraints(conn: Any, table_name: str) -> List[Dict[str, str]]:
    """Truy vấn danh sách ràng buộc (Constraints) của bảng."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT conname, contype::text
            FROM pg_constraint
            WHERE conrelid = %s::regclass;
            """,
            (table_name,),
        )
        return [{"name": row[0], "type": row[1]} for row in cur.fetchall()]
