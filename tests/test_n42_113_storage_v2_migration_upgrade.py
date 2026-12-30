"""Kiểm thử đơn vị và tích hợp nâng cấp migration Storage v2 trên dữ liệu hiện hữu (Ticket N42-113 - BE2)."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
from typing import Any, Dict, List
import uuid

import pytest

from app.store.database import apply_init_ddl
from app.store.migration_runner import (
    CORE_STORAGE_V2_TABLES,
    MigrationChecksumError,
    MigrationExecutionError,
    MigrationHistoryError,
    MigrationIntegrityError,
    STORAGE_V2_MIGRATIONS,
    UPGRADE_ADDED_TABLES,
    _normalize_check_constraintdef,
    _normalize_pg_predicate,
    collect_reconciliation_snapshot,
    compare_pre_post_snapshots,
    get_recorded_migrations,
    run_storage_v2_migrations,
    strip_outer_transaction,
    validate_migration_history,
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


def _build_valid_history_prefix(count: int) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for idx, spec in enumerate(STORAGE_V2_MIGRATIONS[:count]):
        records.append(
            {
                "sequence_no": spec.sequence_no,
                "version": spec.version,
                "script_path": spec.relative_path,
                "checksum_sha256": spec.sha256(ROOT),
                "execution_mode": "baseline_adopted" if spec.is_baseline else "applied",
                "applied_by": "n42",
                "applied_at": f"2026-12-25T14:00:0{idx}+00:00",
                "applied_at_epoch": 1798207200.0 + idx,
                "execution_ms": 5,
            }
        )
    return records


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


def test_normalize_pg_predicate_strips_redundant_outer_parens() -> None:
    assert _normalize_pg_predicate("((parse_status = ANY (ARRAY['success'::text, 'partial'::text])))") == (
        "parse_status = ANY (ARRAY['success'::text, 'partial'::text])"
    )
    assert _normalize_pg_predicate("(workflow_status <> 'closed'::text)") == "workflow_status <> 'closed'::text"
    assert _normalize_pg_predicate("((enabled))") == "enabled"
    assert _normalize_pg_predicate("(a = 1) AND (b = 2)") == "(a = 1) AND (b = 2)"


def test_normalize_check_constraintdef_extracts_canonical_expression() -> None:
    assert (
        _normalize_check_constraintdef(
            "CHECK ((NOT (((signal_status)::text = 'active'::text) AND ((workflow_status)::text = 'closed'::text))))"
        )
        == "NOT (((signal_status)::text = 'active'::text) AND ((workflow_status)::text = 'closed'::text))"
    )
    assert (
        _normalize_check_constraintdef("CHECK (((event_id IS NULL) = (event_received_at IS NULL)))")
        == "(event_id IS NULL) = (event_received_at IS NULL)"
    )
    assert _normalize_check_constraintdef("CHECK (true)") == "true"


def test_validate_migration_history_rejects_unknown_missing_and_out_of_order() -> None:
    validate_migration_history([], migrations=STORAGE_V2_MIGRATIONS, root=ROOT)
    valid_five = _build_valid_history_prefix(5)
    validate_migration_history(valid_five, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)

    # 1. Version lạ
    with_unknown = list(valid_five) + [
        {
            "sequence_no": 6,
            "version": "20261299_99_rogue_version",
            "script_path": "docker/migrations/rogue.sql",
            "checksum_sha256": "f" * 64,
            "execution_mode": "applied",
            "applied_by": "n42",
            "applied_at": "2026-12-25T14:00:09+00:00",
            "applied_at_epoch": 1798207209.0,
            "execution_ms": 1,
        }
    ]
    with pytest.raises(MigrationHistoryError, match="20261299_99_rogue_version"):
        validate_migration_history(with_unknown, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)

    # 2. Còn bước 5 nhưng mất dòng bước 4 (khuyết bước ở giữa)
    missing_step4 = [rec for rec in valid_five if rec["sequence_no"] != 4]
    with pytest.raises(MigrationHistoryError, match="thiếu bước"):
        validate_migration_history(missing_step4, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)

    # 3. Mất bước đầu baseline (bắt đầu từ bước 2)
    missing_step1 = valid_five[1:]
    with pytest.raises(MigrationHistoryError, match="thiếu bước"):
        validate_migration_history(missing_step1, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)

    # 4. Hoán đổi sai thứ tự sequence_no giữa bước 2 và bước 3
    swapped_seq = [dict(rec) for rec in valid_five]
    swapped_seq[1]["sequence_no"], swapped_seq[2]["sequence_no"] = 3, 2
    with pytest.raises(MigrationHistoryError, match="sai thứ tự"):
        validate_migration_history(swapped_seq, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)

    # 5. Trùng sequence_no
    dup_seq = [dict(rec) for rec in valid_five[:3]]
    dup_seq[2]["sequence_no"] = 2
    with pytest.raises(MigrationHistoryError, match="trùng sequence_no"):
        validate_migration_history(dup_seq, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)

    # 6. Sai thứ tự thời gian applied_at (bước 4 có thời gian áp dụng lùi trước bước 3)
    inverted_time = [dict(rec) for rec in valid_five]
    inverted_time[3]["applied_at_epoch"] = inverted_time[2]["applied_at_epoch"] - 10.0
    with pytest.raises(MigrationHistoryError, match="applied_at"):
        validate_migration_history(inverted_time, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)

    # 7. Bước non-baseline nhưng ghi execution_mode = baseline_adopted
    bad_mode = [dict(rec) for rec in valid_five]
    bad_mode[1]["execution_mode"] = "baseline_adopted"
    with pytest.raises(MigrationHistoryError, match="execution_mode"):
        validate_migration_history(bad_mode, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)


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
            # (test với đầy đủ tiền tố 1..9 đã áp nhưng bước 2 bị sửa nội dung)
            for spec in STORAGE_V2_MIGRATIONS:
                dst = tmp_path / spec.relative_path
                dst.parent.mkdir(parents=True, exist_ok=True)
                if spec.sequence_no == 2:
                    dst.write_text("SELECT 1;\n", encoding="utf-8")
                else:
                    dst.write_text(spec.resolve_path(ROOT).read_text(encoding="utf-8"), encoding="utf-8")
            with pytest.raises(MigrationChecksumError):
                run_storage_v2_migrations(conn, migrations=STORAGE_V2_MIGRATIONS, root=tmp_path)
        finally:
            conn.close()


@pytest.mark.skipif(not _docker_available(), reason="Requires Docker Engine for TimescaleDB integration")
def test_baseline_missing_required_fk_or_locator_is_rejected_without_recording() -> None:
    """Bản sao TimescaleDB bị bỏ FK bắt buộc hoặc khóa locator không được phép ghi baseline_adopted."""
    psycopg2 = pytest.importorskip("psycopg2")
    postgres = pytest.importorskip("testcontainers.postgres")

    with postgres.PostgresContainer(IMAGE, dbname="n42_bguard", username="n42", password=uuid.uuid4().hex) as container:
        url = container.get_connection_url().replace("+psycopg2", "")
        conn = psycopg2.connect(url)
        try:
            apply_init_ddl(conn)
            seed_synthetic_baseline_dataset(conn)
            clean_snap = collect_reconciliation_snapshot(conn)

            # Ca 1: Bỏ FK bắt buộc fk_event_creator_v2
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE public.events DROP CONSTRAINT fk_event_creator_v2;")
            broken_fk_snap = collect_reconciliation_snapshot(conn)

            with pytest.raises(MigrationIntegrityError, match="fk_event_creator_v2"):
                run_storage_v2_migrations(conn, root=ROOT)

            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('n42_meta.schema_migrations');")
                assert cur.fetchone()[0] is None
            assert get_recorded_migrations(conn) == []
            after_fk_reject = collect_reconciliation_snapshot(conn)
            assert after_fk_reject["public_tables"] == broken_fk_snap["public_tables"]
            assert after_fk_reject["constraints"] == broken_fk_snap["constraints"]
            assert after_fk_reject["data_digests"] == clean_snap["data_digests"]

            # Khôi phục fk_event_creator_v2, rồi thử Ca 2: bỏ khóa chính locator pk_alert_events_v2
            with conn.cursor() as cur:
                cur.execute(
                    "ALTER TABLE public.events ADD CONSTRAINT fk_event_creator_v2 "
                    "FOREIGN KEY(creator_raw_id,id,received_at,correlation_scope,normalization_status) "
                    "REFERENCES public.raw_syslogs(raw_id,event_id,event_received_at,correlation_scope,parse_status) "
                    "DEFERRABLE INITIALLY DEFERRED;"
                )
                cur.execute("ALTER TABLE public.alert_events DROP CONSTRAINT pk_alert_events_v2;")

            with pytest.raises(MigrationIntegrityError, match="alert_events"):
                run_storage_v2_migrations(conn, root=ROOT)
            assert get_recorded_migrations(conn) == []

            # Khôi phục pk_alert_events_v2, rồi thử Ca 3: bỏ unique partial index uq_raw_creator_per_event
            with conn.cursor() as cur:
                cur.execute(
                    "ALTER TABLE public.alert_events ADD CONSTRAINT pk_alert_events_v2 "
                    "PRIMARY KEY(alert_id,event_id,event_received_at);"
                )
                cur.execute("DROP INDEX public.uq_raw_creator_per_event;")

            with pytest.raises(MigrationIntegrityError, match="uq_raw_creator_per_event"):
                run_storage_v2_migrations(conn, root=ROOT)
            assert get_recorded_migrations(conn) == []

            # Ca 4: Tạo lại uq_raw_creator_per_event ĐÚNG TÊN nhưng sai cột (chỉ có event_id)
            with conn.cursor() as cur:
                cur.execute(
                    "CREATE UNIQUE INDEX uq_raw_creator_per_event ON public.raw_syslogs(event_id) "
                    "WHERE parse_status IN ('success','partial');"
                )

            with pytest.raises(MigrationIntegrityError, match="sai định nghĩa"):
                run_storage_v2_migrations(conn, root=ROOT)
            assert get_recorded_migrations(conn) == []

            # Ca 5: Khôi phục uq_raw_creator_per_event chuẩn, rồi thay uq_rules_one_enabled_revision sai WHERE
            with conn.cursor() as cur:
                cur.execute("DROP INDEX public.uq_raw_creator_per_event;")
                cur.execute(
                    "CREATE UNIQUE INDEX uq_raw_creator_per_event "
                    "ON public.raw_syslogs(event_id,event_received_at) "
                    "WHERE parse_status IN ('success','partial');"
                )
                cur.execute("DROP INDEX public.uq_rules_one_enabled_revision;")
                cur.execute(
                    "CREATE UNIQUE INDEX uq_rules_one_enabled_revision ON public.rules(rule_key) WHERE (NOT enabled);"
                )

            with pytest.raises(MigrationIntegrityError, match="sai điều kiện WHERE"):
                run_storage_v2_migrations(conn, root=ROOT)
            assert get_recorded_migrations(conn) == []
        finally:
            conn.close()


@pytest.mark.skipif(not _docker_available(), reason="Requires Docker Engine for TimescaleDB integration")
def test_baseline_tampered_check_expression_is_rejected_without_recording() -> None:
    """CHECK đúng tên nhưng sai biểu thức (ví dụ CHECK (true)) phải bị từ chối và không ghi baseline_adopted."""
    psycopg2 = pytest.importorskip("psycopg2")
    postgres = pytest.importorskip("testcontainers.postgres")

    with postgres.PostgresContainer(
        IMAGE, dbname="n42_ckguard", username="n42", password=uuid.uuid4().hex
    ) as container:
        url = container.get_connection_url().replace("+psycopg2", "")
        conn = psycopg2.connect(url)
        try:
            apply_init_ddl(conn)
            seed_synthetic_baseline_dataset(conn)
            clean_snap = collect_reconciliation_snapshot(conn)

            # Ca 1: Vòng đời alert - ck_alert_close_requires_recovery giữ nguyên tên nhưng thay bằng CHECK (true)
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE public.alerts DROP CONSTRAINT ck_alert_close_requires_recovery;")
                cur.execute("ALTER TABLE public.alerts ADD CONSTRAINT ck_alert_close_requires_recovery CHECK (true);")
            tampered_alert_snap = collect_reconciliation_snapshot(conn)

            with pytest.raises(MigrationIntegrityError, match="ck_alert_close_requires_recovery.*sai biểu thức CHECK"):
                run_storage_v2_migrations(conn, root=ROOT)

            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('n42_meta.schema_migrations');")
                assert cur.fetchone()[0] is None
            assert get_recorded_migrations(conn) == []
            after_alert_reject = collect_reconciliation_snapshot(conn)
            assert after_alert_reject["public_tables"] == tampered_alert_snap["public_tables"]
            assert after_alert_reject["constraints"] == tampered_alert_snap["constraints"]
            assert after_alert_reject["data_digests"] == clean_snap["data_digests"]

            # Ca 2: Cặp locator event_id / event_received_at - ck_raw_event_locator_v2 giữ tên nhưng sai biểu thức
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE public.alerts DROP CONSTRAINT ck_alert_close_requires_recovery;")
                cur.execute(
                    "ALTER TABLE public.alerts ADD CONSTRAINT ck_alert_close_requires_recovery "
                    "CHECK (NOT (signal_status = 'active' AND workflow_status = 'closed'));"
                )
                cur.execute("ALTER TABLE public.raw_syslogs DROP CONSTRAINT ck_raw_event_locator_v2;")
                cur.execute(
                    "ALTER TABLE public.raw_syslogs ADD CONSTRAINT ck_raw_event_locator_v2 "
                    "CHECK (event_id IS NULL OR event_received_at IS NOT NULL);"
                )
            tampered_locator_snap = collect_reconciliation_snapshot(conn)

            with pytest.raises(MigrationIntegrityError, match="ck_raw_event_locator_v2.*sai biểu thức CHECK"):
                run_storage_v2_migrations(conn, root=ROOT)

            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('n42_meta.schema_migrations');")
                assert cur.fetchone()[0] is None
            assert get_recorded_migrations(conn) == []
            after_locator_reject = collect_reconciliation_snapshot(conn)
            assert after_locator_reject["constraints"] == tampered_locator_snap["constraints"]
            assert after_locator_reject["data_digests"] == clean_snap["data_digests"]

            # Ca 3: Khôi phục ck_raw_event_locator_v2 nhưng gắn NO INHERIT -> cũng phải bị từ chối
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE public.raw_syslogs DROP CONSTRAINT ck_raw_event_locator_v2;")
                cur.execute(
                    "ALTER TABLE public.raw_syslogs ADD CONSTRAINT ck_raw_event_locator_v2 "
                    "CHECK ((event_id IS NULL) = (event_received_at IS NULL)) NO INHERIT;"
                )

            with pytest.raises(MigrationIntegrityError, match="ck_raw_event_locator_v2"):
                run_storage_v2_migrations(conn, root=ROOT)
            assert get_recorded_migrations(conn) == []

            # Khôi phục chuẩn -> runner chấp nhận baseline_adopted và nâng cấp đủ 9 bước thành công
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE public.raw_syslogs DROP CONSTRAINT ck_raw_event_locator_v2;")
                cur.execute(
                    "ALTER TABLE public.raw_syslogs ADD CONSTRAINT ck_raw_event_locator_v2 "
                    "CHECK ((event_id IS NULL) = (event_received_at IS NULL));"
                )
            outcomes = run_storage_v2_migrations(conn, root=ROOT)
            assert len(outcomes) == 9
            assert outcomes[0].action == "baseline_adopted"
        finally:
            conn.close()


@pytest.mark.skipif(not _docker_available(), reason="Requires Docker Engine for TimescaleDB integration")
def test_invalid_migration_history_stops_before_sql_and_preserves_schema_and_history() -> None:
    """Lịch sử migration có version lạ, mất bước giữa/đầu hoặc sai thứ tự phải dừng trước khi chạy SQL."""
    psycopg2 = pytest.importorskip("psycopg2")
    postgres = pytest.importorskip("testcontainers.postgres")

    with postgres.PostgresContainer(IMAGE, dbname="n42_hguard", username="n42", password=uuid.uuid4().hex) as container:
        url = container.get_connection_url().replace("+psycopg2", "")
        conn = psycopg2.connect(url)
        try:
            apply_init_ddl(conn)
            seed_synthetic_baseline_dataset(conn)
            # Áp hợp lệ 5 bước đầu (tới 20261213_01_n42_67_events_query_index; chưa tạo các bảng stream/auth bước 7..9)
            outcomes = run_storage_v2_migrations(conn, migrations=STORAGE_V2_MIGRATIONS[:5], root=ROOT)
            assert len(outcomes) == 5
            base_snap = collect_reconciliation_snapshot(conn)
            assert len(base_snap["public_tables"]) == 9

            # Ca 1: Còn bước 5 nhưng mất dòng bước 4
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM n42_meta.schema_migrations WHERE sequence_no = 4;")
                saved_step4 = cur.fetchone()
                cur.execute("DELETE FROM n42_meta.schema_migrations WHERE sequence_no = 4;")
            gap_history = collect_reconciliation_snapshot(conn)["recorded_migrations"]

            with pytest.raises(MigrationHistoryError, match="thiếu bước"):
                run_storage_v2_migrations(conn, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)

            after_gap = collect_reconciliation_snapshot(conn)
            assert after_gap["public_tables"] == base_snap["public_tables"]
            assert after_gap["constraints"] == base_snap["constraints"]
            assert after_gap["data_digests"] == base_snap["data_digests"]
            assert after_gap["recorded_migrations"] == gap_history

            # Khôi phục bước 4, thử Ca 2: Chèn version lạ
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO n42_meta.schema_migrations
                        (sequence_no, version, script_path, checksum_sha256,
                         execution_mode, applied_by, applied_at, execution_ms)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    saved_step4,
                )
                cur.execute(
                    """
                    INSERT INTO n42_meta.schema_migrations
                        (sequence_no, version, script_path, checksum_sha256, execution_mode, execution_ms)
                    VALUES (6, '20261299_99_unknown', 'docker/migrations/x.sql', %s, 'applied', 1);
                    """,
                    ("b" * 64,),
                )
            unknown_history = collect_reconciliation_snapshot(conn)["recorded_migrations"]

            with pytest.raises(MigrationHistoryError, match="20261299_99_unknown"):
                run_storage_v2_migrations(conn, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)

            after_unknown = collect_reconciliation_snapshot(conn)
            assert after_unknown["public_tables"] == base_snap["public_tables"]
            assert after_unknown["recorded_migrations"] == unknown_history

            # Xóa version lạ, thử Ca 3: Hoán đổi sai thứ tự sequence_no bước 2 và bước 3
            with conn.cursor() as cur:
                cur.execute("DELETE FROM n42_meta.schema_migrations WHERE version = '20261299_99_unknown';")
                cur.execute("UPDATE n42_meta.schema_migrations SET sequence_no = 999 WHERE sequence_no = 2;")
                cur.execute("UPDATE n42_meta.schema_migrations SET sequence_no = 2 WHERE sequence_no = 3;")
                cur.execute("UPDATE n42_meta.schema_migrations SET sequence_no = 3 WHERE sequence_no = 999;")
            swapped_history = collect_reconciliation_snapshot(conn)["recorded_migrations"]

            with pytest.raises(MigrationHistoryError, match="sai thứ tự"):
                run_storage_v2_migrations(conn, migrations=STORAGE_V2_MIGRATIONS, root=ROOT)

            after_swapped = collect_reconciliation_snapshot(conn)
            assert after_swapped["public_tables"] == base_snap["public_tables"]
            assert after_swapped["recorded_migrations"] == swapped_history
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
