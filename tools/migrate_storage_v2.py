"""CLI quản lý phiên bản, nâng cấp và đối soát migration Storage v2 (Ticket N42-113 - BE2).

Ví dụ sử dụng (cấp DSN qua biến môi trường MIGRATION_DATABASE_URL để không lộ mật khẩu trên CLI):
  python tools/migrate_storage_v2.py status
  python tools/migrate_storage_v2.py upgrade
  python tools/migrate_storage_v2.py reconcile --output reports/reconcile_snapshot.json
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Optional

import psycopg2

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.store.migration_runner import (  # noqa: E402
    MigrationError,
    STORAGE_V2_MIGRATIONS,
    collect_reconciliation_snapshot,
    get_recorded_migrations,
    run_storage_v2_migrations,
    serialize_outcomes,
    validate_migration_history,
)


def resolve_dsn(explicit_dsn: Optional[str]) -> str:
    """Lấy DSN kết nối role owner từ tham số hoặc biến môi trường."""
    dsn = explicit_dsn or os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("N42_DATABASE_DSN")
    if not dsn:
        raise ValueError("Cần cung cấp DSN qua biến môi trường MIGRATION_DATABASE_URL (hoặc --dsn).")
    return dsn


def cmd_status(conn) -> int:
    recorded_list = get_recorded_migrations(conn)
    history_valid = True
    history_error: Optional[str] = None
    try:
        validate_migration_history(recorded_list, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)
    except MigrationError as exc:
        history_valid = False
        history_error = str(exc)

    recorded = {item["version"]: item for item in recorded_list}
    spec_versions = {spec.version for spec in STORAGE_V2_MIGRATIONS}
    unknown_records = [
        {
            "sequence_no": item["sequence_no"],
            "version": item["version"],
            "script_path": item["script_path"],
            "applied_at": item["applied_at"],
        }
        for item in recorded_list
        if item["version"] not in spec_versions
    ]

    rows = []
    for spec in STORAGE_V2_MIGRATIONS:
        disk_sha = spec.sha256(ROOT)
        rec = recorded.get(spec.version)
        if rec is None:
            state = "pending"
            checksum_ok = None
        else:
            state = rec["execution_mode"]
            checksum_ok = rec["checksum_sha256"] == disk_sha
        rows.append(
            {
                "sequence_no": spec.sequence_no,
                "version": spec.version,
                "script_path": spec.relative_path,
                "state": state,
                "checksum_match": checksum_ok,
                "applied_at": rec["applied_at"] if rec else None,
            }
        )
    print(
        json.dumps(
            {
                "history_valid": history_valid,
                "history_error": history_error,
                "unknown_recorded_versions": unknown_records,
                "migrations": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if history_valid else 1


def cmd_upgrade(conn, output_path: Optional[Path]) -> int:
    before = collect_reconciliation_snapshot(conn)
    outcomes = run_storage_v2_migrations(conn, root=ROOT)
    after = collect_reconciliation_snapshot(conn)
    payload = {
        "outcomes": serialize_outcomes(outcomes),
        "recorded_migrations": after["recorded_migrations"],
        "before_row_counts": before["row_counts"],
        "after_row_counts": after["row_counts"],
        "invariant_violations": after["invariant_violations"],
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


def cmd_reconcile(conn, output_path: Optional[Path]) -> int:
    snapshot = collect_reconciliation_snapshot(conn)
    rendered = json.dumps(snapshot, ensure_ascii=False, indent=2)
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    has_violations = any(v != 0 for v in snapshot["invariant_violations"].values())
    return 1 if has_violations else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "upgrade", "reconcile"])
    parser.add_argument("--dsn", default=None, help="PostgreSQL owner DSN (ưu tiên dùng MIGRATION_DATABASE_URL).")
    parser.add_argument("--output", type=Path, default=None, help="Đường dẫn tệp JSON xuất kết quả.")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        dsn = resolve_dsn(args.dsn)
        conn = psycopg2.connect(dsn)
        try:
            if args.command == "status":
                return cmd_status(conn)
            if args.command == "upgrade":
                return cmd_upgrade(conn, args.output)
            return cmd_reconcile(conn, args.output)
        finally:
            conn.close()
    except (ValueError, MigrationError, psycopg2.Error) as exc:
        print(f"[N42-113] Lỗi thực thi migration: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
