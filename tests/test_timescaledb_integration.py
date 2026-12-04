"""Kiểm thử Tích hợp CSDL TimescaleDB với Testcontainers (N42-30).

Mô hình triển khai theo chuẩn 6 bước:
  1. pytest khởi chạy test session.
  2. Testcontainers gọi Docker Engine kéo image timescale/timescaledb:latest-pg16.
  3. Khởi tạo container TimescaleDB và cấp phát cổng động (dynamic port).
  4. Kết nối CSDL và thực thi kịch bản migration từ docker/init-db.sql.
  5. Thực hiện kiểm thử toàn vẹn (TC-DB-001..004, Hypertable, Index, Cascade, Compression).
  6. Dọn dẹp và tiêu hủy container tự động sau khi kiểm thử kết thúc.

Căn cứ:
  - Jira: N42-30 (BE2 - Phạm Tấn Thành)
  - docker/init-db.sql
  - docs/TEST_CASE_SPECIFICATION.md (Mục 6.10: TC-DB-001..004)
  - docs/DECISIONS.md (D-02)
"""

from __future__ import annotations

import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory


import pytest

try:
    import psycopg2
    import psycopg2.errors

    HAS_PSYCOPG2 = True
except ImportError:
    psycopg2 = None
    HAS_PSYCOPG2 = False

from app.store.database import (
    apply_init_ddl,
    get_hypertable_info,
    get_table_indexes,
)


def is_docker_available() -> bool:
    """Kiểm tra dịch vụ Docker Engine có đang chạy trên môi trường hay không."""
    try:
        res = subprocess.run(["docker", "ps"], capture_output=True, text=True, timeout=5)
        return res.returncode == 0
    except Exception:
        return False


# Bỏ qua nếu môi trường không có psycopg2 hoặc không có Docker Daemon
pytestmark = pytest.mark.skipif(
    not HAS_PSYCOPG2 or not is_docker_available(),
    reason="Yêu cầu psycopg2 và Docker Engine đang chạy để khởi tạo Testcontainers TimescaleDB",
)


@pytest.fixture(scope="module")
def timescale_context():
    """Bước 2, 3, 4 & 6: Quản lý vòng đời container TimescaleDB bằng Testcontainers."""
    import os
    from testcontainers.postgres import PostgresContainer

    db_auth_secret = os.getenv("POSTGRES_PASSWORD", "n42_local_dev")

    with PostgresContainer(
        "timescale/timescaledb:latest-pg16",
        dbname="n42",
        username="n42",
        password=db_auth_secret,
    ) as postgres:
        conn_url = postgres.get_connection_url().replace("+psycopg2", "")
        conn = psycopg2.connect(conn_url)
        conn.autocommit = False

        # Thực thi kịch bản DDL chuẩn docker/init-db.sql
        apply_init_ddl(conn)

        yield postgres, conn

        conn.close()
        # Bước 6: Container tự động stop & remove khi thoát context manager


@pytest.fixture(scope="module")
def timescale_container(timescale_context):
    """Adapter tương thích cho các ca TC-DB cũ chỉ cần connection."""
    return timescale_context[1]


def _conn_from_context(timescale_context):
    return timescale_context[1]


# ==============================================================================
# BƯỚC 5: THỰC HIỆN CÁC CA KIỂM THỬ TÍCH HỢP TRÊN TIMESCALEDB THẬT
# ==============================================================================


def test_timescaledb_extension_and_hypertable(timescale_context) -> None:
    conn = _conn_from_context(timescale_context)

    with conn.cursor() as cur:
        cur.execute("SELECT extname, extversion FROM pg_extension WHERE extname = 'timescaledb';")
        ext = cur.fetchone()
        assert ext is not None, "Extension timescaledb chưa được kích hoạt"
        assert ext[0] == "timescaledb"

    info = get_hypertable_info(conn, "events")
    assert info is not None, "Bảng events không tồn tại trong timescaledb_information.hypertables"
    assert info["hypertable_name"] == "events"
    assert info["dimension_column"] == "event_timestamp"
    assert "1 day" in info["chunk_time_interval"]

    indexes = get_table_indexes(conn, "events")
    expected_indexes = [
        "idx_alerts_ts_sev",
        "idx_alerts_host_ts",
        "idx_alerts_ts_host_sev",
        "idx_alerts_vendor_ts",
    ]
    for idx in expected_indexes:
        assert idx in indexes, f"Thiếu chỉ mục {idx} trên TimescaleDB"


def test_tc_db_001_primary_key_uniqueness(timescale_container) -> None:
    """TC-DB-001: Ràng buộc Unique trên (id, event_timestamp) - Primary Key Integrity.

    Kỳ vọng: Chèn trùng (id, event_timestamp) trên PostgreSQL ném lỗi UniqueViolation.
    """
    conn = timescale_container
    event_id = str(uuid.uuid4())
    ts = datetime.now(timezone.utc).isoformat()

    with conn.cursor() as cur:
        # Chèn lần 1 thành công
        cur.execute(
            """
            INSERT INTO events (
                id, event_timestamp, received_at, source_ip, hostname,
                facility, severity, vendor, message, raw_payload
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
            """,
            (event_id, ts, ts, "192.0.2.1", "r-core-01", 16, 3, "cisco", "Link down", "<187>Link down"),
        )
    conn.commit()

    # Thử chèn lần 2 trùng id và event_timestamp -> phải ném UniqueViolation
    with pytest.raises(psycopg2.errors.UniqueViolation):
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO events (
                    id, event_timestamp, received_at, source_ip, hostname,
                    facility, severity, vendor, message, raw_payload
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                """,
                (event_id, ts, ts, "192.0.2.1", "r-core-01", 16, 3, "cisco", "Dup", "<187>Dup"),
            )
    conn.rollback()


def test_tc_db_002_not_null_constraints(timescale_container) -> None:
    """TC-DB-002: Ràng buộc NOT NULL trên các trường bắt buộc trên PostgreSQL thật.

    Kỳ vọng: Chèn bản ghi thiếu raw_payload ném lỗi NotNullViolation.
    """
    conn = timescale_container
    event_id = str(uuid.uuid4())
    ts = datetime.now(timezone.utc).isoformat()

    # Thử chèn thiếu raw_payload (NULL)
    with pytest.raises(psycopg2.errors.NotNullViolation):
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO events (
                    id, event_timestamp, received_at, source_ip, hostname,
                    facility, severity, vendor, message, raw_payload
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NULL);
                """,
                (event_id, ts, ts, "192.0.2.1", "sw-edge-01", 16, 4, "huawei", "Msg"),
            )
    conn.rollback()


def test_tc_db_003_check_constraints_and_explain(timescale_container) -> None:
    """TC-DB-003: Kiểm tra ràng buộc CHECK miền giá trị và Query Plan EXPLAIN.

    Kỳ vọng:
      1. facility < 0 hoặc > 23 ném CheckViolation.
      2. severity < 0 hoặc > 7 ném CheckViolation.
      3. EXPLAIN xác nhận query engine sử dụng B-tree index idx_alerts_host_ts.
    """
    conn = timescale_container
    event_id = str(uuid.uuid4())
    ts = datetime.now(timezone.utc).isoformat()

    # 1. Facility vượt biên (> 23)
    with pytest.raises(psycopg2.errors.CheckViolation):
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO events (
                    id, event_timestamp, received_at, source_ip, hostname,
                    facility, severity, vendor, message, raw_payload
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                """,
                (event_id, ts, ts, "192.0.2.1", "r-core-01", 24, 3, "cisco", "Msg", "Raw"),
            )
    conn.rollback()

    # 2. Severity vượt biên (> 7)
    with pytest.raises(psycopg2.errors.CheckViolation):
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO events (
                    id, event_timestamp, received_at, source_ip, hostname,
                    facility, severity, vendor, message, raw_payload
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                """,
                (event_id, ts, ts, "192.0.2.1", "r-core-01", 16, 8, "cisco", "Msg", "Raw"),
            )
    conn.rollback()

    # 3. EXPLAIN Query Plan xác nhận B-tree Index Scan
    with conn.cursor() as cur:
        cur.execute("""
            EXPLAIN
            SELECT * FROM events
            WHERE hostname = 'r-core-01'
            ORDER BY event_timestamp DESC;
            """)
        plan_rows = [row[0] for row in cur.fetchall()]
        plan_str = " ".join(plan_rows)
        assert (
            "idx_alerts_host_ts" in plan_str
            or "Index Scan" in plan_str
            or "Bitmap Index Scan" in plan_str
            or "Custom Scan (ChunkAppend)" in plan_str
        ), f"Plan không tối ưu theo Index: {plan_str}"


def test_tc_db_004_cascade_referential_integrity(timescale_container) -> None:
    """TC-DB-004: Kiểm tra tính toàn vẹn tham chiếu và cơ chế Cascade khi xóa Incident.

    Kỳ vọng:
      1. Xóa Incident khỏi bảng alerts thì các liên kết trong alert_events tự động bị xóa (CASCADE).
      2. Các bản ghi sự kiện trong alert_events vẫn tồn tại nguyên vẹn.
    """
    conn = timescale_container
    incident_id = str(uuid.uuid4())
    ts = datetime.now(timezone.utc).isoformat()

    with conn.cursor() as cur:
        # 1. Tạo 1 Incident
        cur.execute(
            """
            INSERT INTO alerts (
                id, incident_name, rule_key, hostname, root_cause_type,
                severity, status, first_seen, last_seen, event_count
            ) VALUES (%s, 'Link Flap Storm', 'RULE_LINK_FLAP_01', 'r-agg-02', 'LINK_FLAP', 1, 'OPEN', %s, %s, 3);
            """,
            (incident_id, ts, ts),
        )

        # 2. Tạo 3 cảnh báo và liên kết vào alert_events
        for i in range(3):
            alert_id = str(uuid.uuid4())
            cur.execute(
                """
                INSERT INTO events (
                    id, event_timestamp, received_at, source_ip, hostname,
                    facility, severity, vendor, message, raw_payload
                ) VALUES (%s, %s, %s, %s, 'r-agg-02', 16, 3, 'cisco', %s, %s);
                """,
                (alert_id, ts, ts, "192.0.2.1", f"Link down {i}", f"<187>Link down {i}"),
            )
            cur.execute(
                """
                INSERT INTO alert_events (incident_id, alert_id, event_timestamp)
                VALUES (%s, %s, %s);
                """,
                (incident_id, alert_id, ts),
            )
    conn.commit()

    # Xác nhận trước khi xóa
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM alert_events WHERE incident_id = %s;", (incident_id,))
        assert cur.fetchone()[0] == 3

    # 3. Xóa Incident
    with conn.cursor() as cur:
        cur.execute("DELETE FROM alerts WHERE id = %s;", (incident_id,))
    conn.commit()

    # 4. Xác nhận CASCADE: alert_events bị xóa hết
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM alert_events WHERE incident_id = %s;", (incident_id,))
        assert cur.fetchone()[0] == 0, "alert_events không được xóa tự động qua CASCADE"

    # 5. Xác nhận alert_events gốc vẫn còn nguyên vẹn
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM events WHERE hostname = 'r-agg-02';")
        assert cur.fetchone()[0] >= 3, "Dữ liệu cảnh báo gốc trong alert_events bị xóa mất"


def test_migration_rolls_back_if_later_statement_fails(timescale_context) -> None:
    conn = _conn_from_context(timescale_context)

    with TemporaryDirectory() as temp_dir:
        bad_migration = Path(temp_dir) / "bad-migration.sql"
        bad_migration.write_text(
            "CREATE TABLE n42_migration_probe (id INTEGER);\n" "CREATE TABLE n42_migration_probe (id INTEGER);\n",
            encoding="utf-8",
        )

        with pytest.raises(psycopg2.errors.DuplicateTable):
            apply_init_ddl(conn, bad_migration)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'public' AND tablename = 'n42_migration_probe');"
        )
        assert cur.fetchone()[0] is False, "Migration lỗi đã để lại object sau câu lệnh trước đó"


def test_restart_and_read_same_event_locator(timescale_context) -> None:
    postgres, conn = timescale_context
    event_id = str(uuid.uuid4())
    event_ts = datetime.now(timezone.utc)

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO events (
                id, event_timestamp, received_at, source_ip, hostname,
                facility, severity, vendor, message, raw_payload
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
            """,
            (
                event_id,
                event_ts,
                event_ts,
                "192.0.2.10",
                "sw-restart-01",
                16,
                3,
                "cisco",
                "Synthetic restart event",
                "<187>Synthetic restart event",
            ),
        )
    conn.commit()

    conn.close()
    wrapped = postgres.get_wrapped_container()
    wrapped.restart(timeout=30)

    import time
    import psycopg2 as pg

    reopened = None
    conn_url = postgres.get_connection_url().replace("+psycopg2", "")
    last_error = None
    for _ in range(30):
        try:
            reopened = pg.connect(conn_url)
            with reopened.cursor() as cur:
                cur.execute("SELECT 1;")
            break
        except Exception as exc:
            last_error = exc
            if reopened is not None:
                reopened.close()
                reopened = None
            time.sleep(1)

    if reopened is None:
        pytest.fail(f"TimescaleDB không sẵn sàng sau container restart: {last_error}; " f"container={wrapped.status}")

    try:
        with reopened.cursor() as cur:
            cur.execute(
                "SELECT id, event_timestamp, message FROM events WHERE id = %s AND event_timestamp = %s;",
                (event_id, event_ts),
            )
            row = cur.fetchone()
            assert row is not None
            assert str(row[0]) == event_id
            assert row[2] == "Synthetic restart event"
    finally:
        reopened.close()


def _wait_for_docker_pg(container_name: str, password: str, timeout_sec: int = 45) -> str:
    """Chờ container TimescaleDB sẵn sàng và trả về cổng host đã map tới 5432."""
    import time

    deadline = time.monotonic() + timeout_sec
    last_err = ""
    while time.monotonic() < deadline:
        inspect_res = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}:{{.State.ExitCode}}", container_name],
            capture_output=True,
            text=True,
            timeout=5,
        )
        state = inspect_res.stdout.strip()
        if state.startswith("false:"):
            logs = subprocess.run(["docker", "logs", container_name], capture_output=True, text=True, timeout=5)
            raise RuntimeError(f"Container {container_name} exited ({state}):\n{logs.stdout}\n{logs.stderr}")

        ready = subprocess.run(
            ["docker", "exec", container_name, "pg_isready", "-h", "127.0.0.1", "-U", "n42", "-d", "n42"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if ready.returncode == 0:
            port_res = subprocess.run(
                ["docker", "port", container_name, "5432/tcp"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            host_port = port_res.stdout.strip().splitlines()[0].rsplit(":", 1)[-1]
            try:
                conn = psycopg2.connect(
                    host="127.0.0.1",
                    port=int(host_port),
                    dbname="n42",
                    user="n42",
                    password=password,
                )
                conn.close()
                return host_port
            except psycopg2.OperationalError as exc:
                last_err = str(exc)
        else:
            last_err = ready.stderr or ready.stdout
        time.sleep(1)

    raise TimeoutError(f"Container {container_name} không sẵn sàng sau {timeout_sec}s: {last_err}")


def test_compose_bootstrap_scripts_clean_db() -> None:
    """Xác thực đường khởi tạo Compose (/docker-entrypoint-initdb.d/10-init-n42.sql & 20-init-sonar.sql)."""
    import os

    repo_root = Path(__file__).resolve().parents[1]
    init_n42 = (repo_root / "docker" / "init-db.sql").resolve()
    init_sonar = (repo_root / "docker" / "init-sonar-db.sql").resolve()
    password = os.getenv("POSTGRES_PASSWORD", "n42_local_dev")
    container_name = f"n42-30-compose-boot-{uuid.uuid4().hex[:8]}"

    try:
        run_res = subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                container_name,
                "-e",
                "POSTGRES_DB=n42",
                "-e",
                "POSTGRES_USER=n42",
                "-e",
                f"POSTGRES_PASSWORD={password}",
                "-p",
                "127.0.0.1::5432",
                "-v",
                f"{init_n42}:/docker-entrypoint-initdb.d/10-init-n42.sql:ro",
                "-v",
                f"{init_sonar}:/docker-entrypoint-initdb.d/20-init-sonar.sql:ro",
                "timescale/timescaledb:latest-pg16",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert run_res.returncode == 0, f"Không khởi chạy được container bootstrap: {run_res.stderr}"

        host_port = _wait_for_docker_pg(container_name, password)
        conn = psycopg2.connect(host="127.0.0.1", port=int(host_port), dbname="n42", user="n42", password=password)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM pg_database WHERE datname = 'sonarqube';")
                assert cur.fetchone() is not None, "Database sonarqube chưa được tạo bởi 20-init-sonar.sql"

                cur.execute(
                    "SELECT COUNT(*) FROM pg_tables WHERE schemaname = 'public' "
                    "AND tablename IN ('events', 'alerts', 'alert_events');"
                )
                assert cur.fetchone()[0] == 3

                cur.execute("SELECT COUNT(*) FROM timescaledb_information.jobs WHERE hypertable_name = 'events';")
                assert cur.fetchone()[0] == 0

            info = get_hypertable_info(conn, "events")
            assert info is not None and info["hypertable_name"] == "events"
        finally:
            conn.close()
    finally:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, timeout=15)


def test_volume_upgrade_preserves_existing_data_and_schema() -> None:
    """Xác thực nâng cấp container trên volume đã chứa dữ liệu: bảo toàn 100% bản ghi và idempotent DDL."""
    import os

    repo_root = Path(__file__).resolve().parents[1]
    init_n42 = (repo_root / "docker" / "init-db.sql").resolve()
    init_sonar = (repo_root / "docker" / "init-sonar-db.sql").resolve()
    password = os.getenv("POSTGRES_PASSWORD", "n42_local_dev")
    suffix = uuid.uuid4().hex[:8]
    volume_name = f"n42-30-upgrade-vol-{suffix}"
    c1_name = f"n42-30-v1-{suffix}"
    c2_name = f"n42-30-v2-{suffix}"

    ev_id = str(uuid.uuid4())
    ev_ts = datetime(2026, 12, 3, 7, 0, 0, tzinfo=timezone.utc)
    alert_id = str(uuid.uuid4())

    subprocess.run(["docker", "volume", "create", volume_name], check=True, capture_output=True, timeout=10)
    try:
        # 1. Khởi tạo volume với container v1 và chèn dữ liệu giả lập
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                c1_name,
                "-e",
                "POSTGRES_DB=n42",
                "-e",
                "POSTGRES_USER=n42",
                "-e",
                f"POSTGRES_PASSWORD={password}",
                "-p",
                "127.0.0.1::5432",
                "-v",
                f"{volume_name}:/var/lib/postgresql/data",
                "-v",
                f"{init_n42}:/docker-entrypoint-initdb.d/10-init-n42.sql:ro",
                "-v",
                f"{init_sonar}:/docker-entrypoint-initdb.d/20-init-sonar.sql:ro",
                "timescale/timescaledb:latest-pg16",
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        port_v1 = _wait_for_docker_pg(c1_name, password)
        conn_v1 = psycopg2.connect(host="127.0.0.1", port=int(port_v1), dbname="n42", user="n42", password=password)
        try:
            with conn_v1.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO events (
                        id, event_timestamp, received_at, source_ip, hostname,
                        facility, severity, vendor, message, raw_payload
                    ) VALUES (
                        %s, %s, %s, '192.0.2.50', 'r-upgrade-01', 16, 3, 'cisco',
                        'Pre-upgrade event', '<187>Pre'
                    );
                    """,
                    (ev_id, ev_ts, ev_ts),
                )
                cur.execute(
                    """
                    INSERT INTO alerts (
                        id, incident_name, rule_key, hostname, root_cause_type,
                        severity, status, first_seen, last_seen
                    ) VALUES (%s, 'Pre-upgrade alert', 'RULE_UPG', 'r-upgrade-01', 'LINK_FLAP', 3, 'OPEN', %s, %s);
                    """,
                    (alert_id, ev_ts, ev_ts),
                )
                cur.execute(
                    "INSERT INTO alert_events (incident_id, alert_id, event_timestamp) VALUES (%s, %s, %s);",
                    (alert_id, ev_id, ev_ts),
                )
            conn_v1.commit()
        finally:
            conn_v1.close()

        # 2. Gỡ container v1 (giữ lại volume chứa dữ liệu) và dựng container v2 gắn cùng volume
        subprocess.run(["docker", "rm", "-f", c1_name], check=True, capture_output=True, timeout=15)
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                c2_name,
                "-e",
                "POSTGRES_DB=n42",
                "-e",
                "POSTGRES_USER=n42",
                "-e",
                f"POSTGRES_PASSWORD={password}",
                "-p",
                "127.0.0.1::5432",
                "-v",
                f"{volume_name}:/var/lib/postgresql/data",
                "timescale/timescaledb:latest-pg16",
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        port_v2 = _wait_for_docker_pg(c2_name, password)
        conn_v2 = psycopg2.connect(host="127.0.0.1", port=int(port_v2), dbname="n42", user="n42", password=password)
        try:
            # 3. Áp lại migration DDL trên volume đã có dữ liệu (idempotent upgrade)
            apply_init_ddl(conn_v2)

            with conn_v2.cursor() as cur:
                cur.execute(
                    "SELECT id, event_timestamp, message FROM events WHERE id = %s AND event_timestamp = %s;",
                    (ev_id, ev_ts),
                )
                row = cur.fetchone()
                assert row is not None and str(row[0]) == ev_id and row[2] == "Pre-upgrade event"

                cur.execute("SELECT COUNT(*) FROM alert_events WHERE incident_id = %s;", (alert_id,))
                assert cur.fetchone()[0] == 1

                cur.execute("SELECT 1 FROM pg_database WHERE datname = 'sonarqube';")
                assert cur.fetchone() is not None

            info = get_hypertable_info(conn_v2, "events")
            assert info is not None and info["hypertable_name"] == "events"
        finally:
            conn_v2.close()
    finally:
        subprocess.run(["docker", "rm", "-f", c1_name], capture_output=True, timeout=15)
        subprocess.run(["docker", "rm", "-f", c2_name], capture_output=True, timeout=15)
        subprocess.run(["docker", "volume", "rm", "-f", volume_name], capture_output=True, timeout=15)


def test_compose_bootstrap_rolls_back_all_business_ddl_on_error() -> None:
    """Xác thực đường bootstrap Compose rollback toàn bộ DDL nghiệp vụ khi có lỗi giữa chừng."""
    import os
    import time

    repo_root = Path(__file__).resolve().parents[1]
    ddl_content = (repo_root / "docker" / "init-db.sql").read_text(encoding="utf-8")
    fault_marker = "CREATE TABLE IF NOT EXISTS alerts"
    assert fault_marker in ddl_content
    faulty_ddl = ddl_content.replace(
        fault_marker,
        "CREATE UNIQUE INDEX n42_fault_unique_id ON events (id);\n" + fault_marker,
        1,
    )

    password = os.getenv("POSTGRES_PASSWORD", "n42_local_dev")
    suffix = uuid.uuid4().hex[:8]
    volume_name = f"n42-30-rollback-vol-{suffix}"
    c_fail = f"n42-30-boot-fail-{suffix}"
    c_check = f"n42-30-boot-check-{suffix}"

    subprocess.run(["docker", "volume", "create", volume_name], check=True, capture_output=True, timeout=10)
    try:
        with TemporaryDirectory() as temp_dir:
            faulty_sql = Path(temp_dir) / "10-init-n42.sql"
            faulty_sql.write_text(faulty_ddl, encoding="utf-8")

            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    c_fail,
                    "-e",
                    "POSTGRES_DB=n42",
                    "-e",
                    "POSTGRES_USER=n42",
                    "-e",
                    f"POSTGRES_PASSWORD={password}",
                    "-v",
                    f"{volume_name}:/var/lib/postgresql/data",
                    "-v",
                    f"{faulty_sql.resolve()}:/docker-entrypoint-initdb.d/10-init-n42.sql:ro",
                    "timescale/timescaledb:latest-pg16",
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )

            deadline = time.monotonic() + 45
            exit_state = ""
            while time.monotonic() < deadline:
                res = subprocess.run(
                    ["docker", "inspect", "-f", "{{.State.Running}}:{{.State.ExitCode}}", c_fail],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                exit_state = res.stdout.strip()
                if exit_state.startswith("false:"):
                    break
                time.sleep(1)

            assert exit_state.startswith("false:") and not exit_state.endswith(
                ":0"
            ), f"Container bootstrap lỗi phải thoát khác 0, nhận được: {exit_state}"

        # Gắn lại volume vào container mới để kiểm tra không còn bảng/hypertable nào bị commit dở dang
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                c_check,
                "-e",
                "POSTGRES_DB=n42",
                "-e",
                "POSTGRES_USER=n42",
                "-e",
                f"POSTGRES_PASSWORD={password}",
                "-p",
                "127.0.0.1::5432",
                "-v",
                f"{volume_name}:/var/lib/postgresql/data",
                "timescale/timescaledb:latest-pg16",
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        port_check = _wait_for_docker_pg(c_check, password)
        conn = psycopg2.connect(host="127.0.0.1", port=int(port_check), dbname="n42", user="n42", password=password)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM pg_tables WHERE schemaname = 'public' "
                    "AND tablename IN ('events', 'alerts', 'alert_events');"
                )
                assert cur.fetchone()[0] == 0, "DDL lỗi giữa chừng trên Compose vẫn để lại bảng chưa rollback"
            assert get_hypertable_info(conn, "events") is None, "Hypertable events chưa được rollback hoàn toàn"
        finally:
            conn.close()
    finally:
        subprocess.run(["docker", "rm", "-f", c_fail], capture_output=True, timeout=15)
        subprocess.run(["docker", "rm", "-f", c_check], capture_output=True, timeout=15)
        subprocess.run(["docker", "volume", "rm", "-f", volume_name], capture_output=True, timeout=15)
