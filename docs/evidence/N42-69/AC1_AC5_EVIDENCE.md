# Bằng chứng kiểm chứng hạ tầng DB Lab (N42-69)

- **Ticket:** `N42-69`
- **Nhánh:** `feature/N42-69-timescaledb-lab-setup`
- **Bản cấu hình kiểm chứng:** Bao gồm `.gitattributes`, `.gitignore`, `.env.example`, `docker-compose.yml`, `docker/init-app-role.sh`, `docs/N42-69_DB_LAB_RUNBOOK.md` (cùng SHA của PR #39 sau khi commit bản sửa vòng 3)
- **Môi trường:** Windows Docker Desktop, container `n42-db` (`127.0.0.1:5432`)
- **Image & Digest:** `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731`
- **Người thực hiện (BE2):** Phạm Tấn Thành (chờ QA Ngô Châu Kiệt kiểm chứng độc lập cho AC5)

---

## Bảng đối chiếu Expected / Actual (AC1 – AC5)

| Tiêu chí | Mô tả kiểm tra | Expected | Actual | Trạng thái |
|---|---|---|---|---|
| **AC1 · Dựng mới** | Tạo `.env` từ `.env.example` đã commit (mật khẩu lab mới), xóa volume cũ, tạo volume mới `telecom-alert-correlation-n42_n42-db-data`, chạy `docker compose up -d db --wait` | Compose từ chối nếu thiếu mật khẩu; `n42-db` healthy trên `127.0.0.1:5432`; PostgreSQL 16; `timescaledb` bật; 9 bảng Storage v2 + hypertable `events`; đủ 2 role `n42`, `n42_app` | Compose báo lỗi `Set POSTGRES_PASSWORD in .env` khi thiếu `.env`; khi có `.env`: `n42-db Up (healthy) 127.0.0.1:5432->5432/tcp`; PostgreSQL `16.15`; `timescaledb 2.31.0`; 9 bảng Storage v2; hypertable `public.events` (`num_dimensions=1`); roles `n42` & `n42_app` | **PASS** |
| **AC2 · Kết nối, Quyền & SonarQube** | 1) Nạp `.env`, chạy Python `psycopg2` bằng `DATABASE_URL`; 2) Thử sai mật khẩu; 3) Thử `TRUNCATE`/`CREATE TABLE` bằng `n42_app`; 4) Chạy `sonarqube` kết nối DB với mật khẩu mới | 1) `('n42_app', 'n42')`; 2) Từ chối (`password authentication failed`); 3) `permission denied`; 4) SonarQube kết nối `jdbc:postgresql://db:5432/sonarqube` và tạo bảng thành công | 1) `VALID_CONN: ('n42_app', 'n42')`; 2) `REJECTED_CONN: FATAL: password authentication failed for user "n42_app"`; 3) `ERROR: permission denied`; 4) `HikariPool-1 - Start completed`, `schema_migrations` & các bảng SonarQube được tạo thành công | **PASS** |
| **AC3 · Bền qua restart** | Ghi 1 bản ghi test `devices` (`id = 69696969-6969-4969-8969-696969696969`) bằng `n42_app`, chạy `docker compose restart db`, đọc lại và dọn sạch | Đọc lại đúng ID và `source_metadata` sau restart; dọn sạch còn `0` dòng | `INSERT 0 1` → restart `n42-db` healthy → `SELECT` trả đúng ID `69696969-6969-4969-8969-696969696969` và `source_metadata` → `DELETE 1`, `remaining_test_rows = 0` | **PASS** |
| **AC4 · Storage v2, Cấp role & Backup/Restore** | 1) Chạy `verify.sql` & `commit_verify.sql`; 2) Cấp bổ sung `n42_app` trên volume có sẵn và đọc bản ghi cố định; 3) Restore thành công vào `n42_restore_tmp` đối soát nguồn/đích; 4) Ca lỗi dump hỏng dừng đúng bước | 1) Reject `23503`/`23514` đúng hợp đồng; 2) `n42_app` đọc đúng bản ghi sau cấp role; 3) Restore khớp `hypertables`, số dòng và bản ghi mẫu; 4) Dừng ngay tại `pg_restore`, không đụng volume cũ | 1) `committed_in_chunk=1`, `orphan_commit_rejected=1`, `complete_alert_committed=1`; 2) `APP_READ_AFTER_ROLE` đọc đúng `69696969-6969-4969-8969-696969696969`; 3) DB nguồn & `n42_restore_tmp` khớp `events (1)`, `device_rows=1`, đúng ID & JSON; 4) `STOPPED_AS_EXPECTED: pg_restore failed with exit code 1` | **PASS** |
| **AC5 · Dựng lại độc lập** | Thành viên QA dùng runbook `docs/N42-69_DB_LAB_RUNBOOK.md` dựng lại độc lập và xác nhận | QA (Ngô Châu Kiệt) dựng lại được trên máy QA và gắn log vào Jira | Đã bàn giao runbook + `.env.example`; chờ QA Ngô Châu Kiệt chạy kiểm chứng độc lập | **Chờ QA** |

---

## Trích log kiểm chứng (đã che thông tin xác thực)

### 1. Kiểm chứng AC1 (Dựng sạch từ `.env.example`, bind `127.0.0.1:5432`)

```text
# Khi thiếu .env:
error while interpolating services.db.environment.N42_APP_PASSWORD: required variable N42_APP_PASSWORD is missing a value: Set N42_APP_PASSWORD in .env

# Sau khi tạo .env từ .env.example và chạy docker compose up -d db --wait:
NAMES     STATUS                    PORTS
n42-db    Up 30 seconds (healthy)   127.0.0.1:5432->5432/tcp
Image=timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731 State=running Health=healthy

 current_database |                                         version
------------------+------------------------------------------------------------------------------------------
 n42              | PostgreSQL 16.15 on x86_64-pc-linux-musl, compiled by gcc (Alpine 15.2.0) 15.2.0, 64-bit

    Name     | Version |   Schema
-------------+---------+------------
 plpgsql     | 1.0     | pg_catalog
 timescaledb | 2.31.0  | public

                List of relations (9 rows)
 public | alert_events, alert_state_history, alerts, devices, events,
          pipeline_runtime_status, raw_syslogs, rule_group_states, rules

 hypertable_schema | hypertable_name | num_dimensions
-------------------+-----------------+----------------
 public            | events          |              1

 Role name | Attributes
-----------+------------------------------------------------------------
 n42       | Superuser, Create role, Create DB, Replication, Bypass RLS
 n42_app   | No inheritance
```

### 2. Kiểm chứng AC2 (Python Backend `psycopg2` qua `DATABASE_URL` & SonarQube JDBC)

```text
# Nạp .env vào PowerShell và chạy psycopg2 từ môi trường backend:
VALID_CONN: ('n42_app', 'n42')
REJECTED_CONN: connection to server at "127.0.0.1", port 5432 failed: FATAL:  password authentication failed for user "n42_app"

# Phân quyền tối thiểu n42_app:
ERROR:  permission denied for table events          (khi thử TRUNCATE public.events)
ERROR:  permission denied for schema public         (khi thử CREATE TABLE)

# SonarQube kết nối DB sonarqube sau khi đổi POSTGRES_PASSWORD trong .env:
INFO  web[][o.s.d.DefaultDatabase] Create JDBC data source for jdbc:postgresql://db:5432/sonarqube
INFO  web[][c.z.h.HikariDataSource] HikariPool-1 - Starting...
INFO  web[][c.z.h.p.HikariPool] HikariPool-1 - Added connection org.postgresql.jdbc.PgConnection@6009bea
INFO  web[][c.z.h.HikariDataSource] HikariPool-1 - Start completed.
INFO  web[][o.s.s.p.d.m.h.MigrationHistoryTableImpl] Creating table schema_migrations
INFO  web[][o.s.s.p.d.m.c.PostgresCharsetHandler] Verify that database charset supports UTF8
INFO  web[][o.s.s.p.d.m.AutoDbMigration] Automatically perform DB migration on fresh install
INFO  web[][DbMigrations] Executing 150 DB migrations...
```

### 3. Kiểm chứng AC3 (Bền qua restart)

```text
INSERT 0 1 (id = 69696969-6969-4969-8969-696969696969, hostname = n42-69-ac3-lab-device)
-- Restart: docker compose restart db -> Healthy
                  id                  |       hostname        |             source_metadata
--------------------------------------+-----------------------+-----------------------------------------
 69696969-6969-4969-8969-696969696969 | n42-69-ac3-lab-device | {"ip": "10.42.69.1", "vendor": "cisco"}
DELETE 1 | remaining_test_rows = 0
```

### 4. Kiểm chứng AC4 (Storage v2, Cấp role trên volume có sẵn & Backup/Restore)

```text
-- Storage v2 verify & commit verify:
20261201_n42_storage_v2_verify.sql -> DO -> ROLLBACK (exit code 0)
committed_in_chunk = 1 | orphan_commit_rejected = 1 (23503) | complete_alert_committed = 1

-- Cấp bổ sung n42_app trên volume có sẵn (Runbook §3.2) & đọc lại bản ghi cố định:
docker compose exec -T db sh /docker-entrypoint-initdb.d/30-init-app-role.sh -> REVOKE/GRANT/ALTER DEFAULT PRIVILEGES
APP_READ_AFTER_ROLE: ('69696969-6969-4969-8969-696969696969', 'n42-69-restore-verify', {'ip': '10.42.69.10', 'vendor': 'cisco'})

-- Ca restore thành công (pg_dump -Fc -f -> docker cp -> n42_restore_tmp -> pg_restore --exit-on-error):
timescaledb_pre_restore = t | timescaledb_post_restore = t
--- SOURCE DB ---
 device_rows = 1 | id = 69696969-6969-4969-8969-696969696969 | hostname = n42-69-restore-verify
--- RESTORED DB ---
 hypertable_name = events (num_dimensions = 1)
 device_rows = 1 | id = 69696969-6969-4969-8969-696969696969 | hostname = n42-69-restore-verify

-- Ca lỗi (dump hỏng, kiểm tra $LASTEXITCODE ngay sau mỗi bước):
pg_restore: error: input file does not appear to be a valid archive (too short?)
STOPPED_AS_EXPECTED: pg_restore failed with exit code 1
-- Dọn bản ghi thử: DELETE 1 | remaining_test_rows = 0
```
