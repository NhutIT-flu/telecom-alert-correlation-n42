"""Kiểm thử đơn vị và tích hợp nâng cấp migration Storage v2 trên dữ liệu hiện hữu (Ticket N42-113 - BE2)."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import uuid

import pytest

from app.store.database import apply_init_ddl
from app.store.migration_runner import (
    CORE_STORAGE_V2_TABLES,
    MigrationChecksumError,
    MigrationExecutionError,
    MigrationIntegrityError,
    MigrationSpec,
    STORAGE_V2_MIGRATIONS,
    UPGRADE_ADDED_TABLES,
    collect_reconciliation_snapshot,
    compare_pre_post_snapshots,
    get_recorded_migrations,
    run_storage_v2_migrations,
    strip_outer_transaction,
)
from tools.migrate_storage_v2 import resolve_dsn
from tools.verify_n42_113_upgrade import seed_synthetic_baseline_dataset, verify_post_upgrade_features

ROOT = Path(__file__).resolve().parents[1]
IMAGE = re.search(
    r"^\s+image:\s+(timescale/timescaledb:\S+)$",
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8"),
    re.MULTILINE,
)[1]


def _docker_available() -> bool:
    try:
        res = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return res.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


# ---------------------------------------------------------------------------
# 1. Unit & Contract Tests (không phụ thuộc Docker)
# ---------------------------------------------------------------------------


def test_migration_manifest_files_exist_and_order_is_monotonic() -> None:
    assert len(STORAGE_V2_MIGRATIONS) == 9
    sequences = [spec.sequence_no for spec in STORAGE_V2_MIGRATIONS]
    assert sequences == list(range(1, 10))
    assert STORAGE_V2_MIGRATIONS[0].is_baseline is True
    assert all(not spec.is_baseline for spec in STORAGE_V2_MIGRATIONS[1:])

    seen_versions = set()
    for spec in STORAGE_V2_MIGRATIONS:
        assert spec.version not in seen_versions
        seen_versions.add(spec.version)
        path = spec.resolve_path(ROOT)
        assert path.is_file(), f"Thiếu tệp migration: {path}"
        digest = spec.sha256(ROOT)
        assert re.fullmatch(r"[0-9a-f]{64}", digest)


def test_strip_outer_transaction_preserves_plpgsql_blocks() -> None:
    sample_with_outer = (
        "-- Header comment\n" "BEGIN;\n" "DO $seed$\n" "BEGIN\n" "  PERFORM 1;\n" "END\n" "$seed$;\n" "COMMIT;\n"
    )
    stripped = strip_outer_transaction(sample_with_outer)
    assert not re.search(r"(?im)^[ \t]*BEGIN[ \t]*;", stripped)
    assert not re.search(r"(?im)^[ \t]*COMMIT[ \t]*;", stripped)
    assert "DO $seed$\nBEGIN\n  PERFORM 1;\nEND\n$seed$;" in stripped

    sample_without_outer = "ALTER TABLE public.alerts DROP CONSTRAINT ck_test;\n"
    assert strip_outer_transaction(sample_without_outer) == sample_without_outer


def test_compare_pre_post_snapshots_detects_drift_and_validates_success() -> None:
    all_tables = sorted(set(CORE_STORAGE_V2_TABLES) | set(UPGRADE_ADDED_TABLES))
    base_counts = {
        "devices": 2,
        "raw_syslogs": 7,
        "events": 4,
        "rules": 1,
        "rule_group_states": 1,
        "alerts": 2,
        "alert_events": 3,
        "alert_state_history": 4,
        "pipeline_runtime_status": 2,
    }
    digests = {
        "devices": "d1",
        "raw_syslogs": "d2",
        "events": "d3",
        "alerts": "d4",
        "alert_events": "d5",
        "alert_state_history": "d6",
    }
    before = {
        "public_tables": sorted(CORE_STORAGE_V2_TABLES),
        "row_counts": dict(base_counts),
        "data_digests": dict(digests),
        "events_columns": [{"column_name": "id"}, {"column_name": "received_at"}],
        "public_indexes": {"events": ["pk_events_v2"]},
        "invariant_violations": {"orphan_events_missing_creator": 0},
    }
    after_counts = dict(base_counts)
    after_counts["rules"] = 2
    after = {
        "public_tables": all_tables,
        "row_counts": after_counts,
        "data_digests": dict(digests),
        "events_columns": [{"column_name": "id"}, {"column_name": "received_at"}, {"column_name": "effective_ts"}],
        "public_indexes": {
            "events": [
                "pk_events_v2",
                "idx_events_live_effective_ts_v2",
                "idx_events_live_hostname_effective_ts_v2",
            ]
        },
        "invariant_violations": {"orphan_events_missing_creator": 0, "effective_ts_mismatch": 0},
    }

    ok_report = compare_pre_post_snapshots(before, after)
    assert ok_report["passed"] is True

    drifted = dict(after)
    drifted["data_digests"] = dict(digests, events="changed_digest")
    bad_report = compare_pre_post_snapshots(before, drifted)
    assert bad_report["passed"] is False
    assert "events" in bad_report["data_digest_diffs"]


def test_cli_resolve_dsn_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("N42_DATABASE_DSN", raising=False)
    with pytest.raises(ValueError):
        resolve_dsn(None)

    monkeypatch.setenv("N42_DATABASE_DSN", "postgresql://u@127.0.0.1:5432/n42_fallback")
    assert resolve_dsn(None).endswith("/n42_fallback")

    monkeypatch.setenv("MIGRATION_DATABASE_URL", "postgresql://u@127.0.0.1:5432/n42_owner")
    assert resolve_dsn(None).endswith("/n42_owner")
    assert resolve_dsn("postgresql://u@127.0.0.1:5432/n42_explicit").endswith("/n42_explicit")


# ---------------------------------------------------------------------------
# 2. TimescaleDB Integration Tests (cô lập bằng Testcontainers)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _docker_available(), reason="Requires Docker Engine for TimescaleDB integration")
def test_upgrade_on_populated_baseline_preserves_data_and_is_idempotent(tmp_path: Path) -> None:
    psycopg2 = pytest.importorskip("psycopg2")
    postgres = pytest.importorskip("testcontainers.postgres")

    with postgres.PostgresContainer(IMAGE, dbname="n42_test", username="n42", password=uuid.uuid4().hex) as container:
        url = container.get_connection_url().replace("+psycopg2", "")
        conn = psycopg2.connect(url)
        try:
            # 1. Áp baseline 20261201 sạch (chưa có bảng tracking n42_meta.schema_migrations)
            apply_init_ddl(conn)
            assert get_recorded_migrations(conn) == []

            # 2. Nạp dữ liệu hiện hữu đa chunk (3 ngày, đủ raw/events/alerts/evidence/history)
            seeded_ids = seed_synthetic_baseline_dataset(conn)
            before = collect_reconciliation_snapshot(conn)
            assert len(before["public_tables"]) == 9
            assert before["hypertables"][0]["chunk_count"] == 3
            assert not any(c["column_name"] == "effective_ts" for c in before["events_columns"])

            # 3. Chạy nâng cấp đầy đủ chuỗi migration Storage v2
            first_outcomes = run_storage_v2_migrations(conn, root=ROOT)
            assert first_outcomes[0].action == "baseline_adopted"
            assert all(step.action == "applied" for step in first_outcomes[1:])

            after = collect_reconciliation_snapshot(conn)
            comparison = compare_pre_post_snapshots(before, after)
            assert comparison["passed"] is True, comparison
            assert len(after["recorded_migrations"]) == 9
            assert after["hypertables"][0]["chunk_count"] == 3

            # 4. Kiểm chứng các tính năng mới sau nâng cấp (effective_ts, N42-65 roles, stream outbox)
            features = verify_post_upgrade_features(conn, seeded_ids)
            assert features["passed"] is True, features

            # 5. Chạy lại lần 2 -> toàn bộ 9 bước phải skip no-op và giữ nguyên digest
            second_outcomes = run_storage_v2_migrations(conn, root=ROOT)
            assert all(step.action == "skipped_already_applied" for step in second_outcomes)
            after_rerun = collect_reconciliation_snapshot(conn)
            assert after["data_digests"] == after_rerun["data_digests"]

            # 6. Thay đổi nội dung một tệp đã áp -> phải bị chặn bởi MigrationChecksumError
            tampered_file = tmp_path / "tampered.sql"
            tampered_file.write_text("SELECT 1;\n", encoding="utf-8")
            tampered_spec = [
                MigrationSpec(
                    sequence_no=2,
                    version="20261210_01_n42_38_activation_guard",
                    relative_path="tampered.sql",
                    description="Tampered check",
                )
            ]
            with pytest.raises(MigrationChecksumError):
                run_storage_v2_migrations(conn, migrations=tampered_spec, root=tmp_path)
        finally:
            conn.close()


@pytest.mark.skipif(not _docker_available(), reason="Requires Docker Engine for TimescaleDB integration")
def test_failed_migration_rolls_back_step_atomically_and_resumes_cleanly(tmp_path: Path) -> None:
    psycopg2 = pytest.importorskip("psycopg2")
    postgres = pytest.importorskip("testcontainers.postgres")

    for spec in STORAGE_V2_MIGRATIONS:
        dst = tmp_path / spec.relative_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        content = spec.resolve_path(ROOT).read_text(encoding="utf-8")
        if spec.sequence_no == 5:
            body = re.sub(r"(?im)^[ \t]*COMMIT[ \t]*;\s*\Z", "", content)
            dst.write_text(
                body
                + "\nALTER TABLE public.events ADD COLUMN temp_fault_col INTEGER;\n"
                + "CREATE TABLE public.events (id UUID);\nCOMMIT;\n",
                encoding="utf-8",
            )
        else:
            dst.write_text(content, encoding="utf-8")

    with postgres.PostgresContainer(IMAGE, dbname="n42_fail", username="n42", password=uuid.uuid4().hex) as container:
        url = container.get_connection_url().replace("+psycopg2", "")
        conn = psycopg2.connect(url)
        try:
            apply_init_ddl(conn)
            seed_synthetic_baseline_dataset(conn)
            pre_upgrade = collect_reconciliation_snapshot(conn)

            with pytest.raises(MigrationExecutionError) as exc_info:
                run_storage_v2_migrations(conn, migrations=STORAGE_V2_MIGRATIONS, root=tmp_path)
            assert exc_info.value.version == "20261213_01_n42_67_events_query_index"
            assert exc_info.value.sqlstate == "42P07"

            # Bước 5 phải rollback hoàn toàn (không có temp_fault_col, không có effective_ts, dừng ở version 4)
            after_fail = collect_reconciliation_snapshot(conn)
            recorded_versions = [r["version"] for r in after_fail["recorded_migrations"]]
            assert recorded_versions == [s.version for s in STORAGE_V2_MIGRATIONS[:4]]
            col_names = {c["column_name"] for c in after_fail["events_columns"]}
            assert "temp_fault_col" not in col_names
            assert "effective_ts" not in col_names
            assert after_fail["data_digests"] == pre_upgrade["data_digests"]

            # Sau khi dùng lại bản migration chuẩn (ROOT), runner bỏ qua 1..4 và áp tiếp 5..9 thành công
            resume_outcomes = run_storage_v2_migrations(conn, root=ROOT)
            assert all(o.action == "skipped_already_applied" for o in resume_outcomes[:4])
            assert all(o.action == "applied" for o in resume_outcomes[4:])
            final_snap = collect_reconciliation_snapshot(conn)
            assert compare_pre_post_snapshots(pre_upgrade, final_snap)["passed"] is True
        finally:
            conn.close()


@pytest.mark.skipif(not _docker_available(), reason="Requires Docker Engine for TimescaleDB integration")
def test_runner_rejects_legacy_or_incomplete_schema() -> None:
    psycopg2 = pytest.importorskip("psycopg2")
    postgres = pytest.importorskip("testcontainers.postgres")

    with postgres.PostgresContainer(IMAGE, dbname="n42_legacy", username="n42", password=uuid.uuid4().hex) as container:
        url = container.get_connection_url().replace("+psycopg2", "")
        conn = psycopg2.connect(url)
        try:
            with conn.cursor() as cur:
                cur.execute("CREATE TABLE public.incidents (id UUID PRIMARY KEY);")
            conn.commit()

            with pytest.raises(MigrationIntegrityError):
                run_storage_v2_migrations(conn, root=ROOT)
            assert get_recorded_migrations(conn) == []
        finally:
            conn.close()
