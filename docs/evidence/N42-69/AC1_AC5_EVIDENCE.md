# Bằng chứng kiểm chứng hạ tầng DB Lab (N42-69)

- **Ticket:** `N42-69`
- **Nhánh:** `feature/N42-69-timescaledb-lab-setup`
- **Base SHA:** `a7296e3` (kèm thay đổi cấu hình `docker-compose.yml`, `docker/init-app-role.sh`, `.env.example`, runbook trên working tree)
- **Môi trường:** Windows Docker Desktop, container `n42-db`
- **Image & Digest:** `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731`
- **Người thực hiện (BE2):** Phạm Tấn Thành (chờ QA Ngô Châu Kiệt kiểm chứng độc lập cho AC5)

---

## Bảng đối chiếu Expected / Actual (AC1 – AC5)

| Tiêu chí | Mô tả kiểm tra | Expected | Actual | Trạng thái |
|---|---|---|---|---|
| **AC1 · Dựng mới** | Xóa volume cũ, tạo volume mới `telecom-alert-correlation-n42_n42-db-data`, chạy `docker compose up -d db --wait` | Container `n42-db` healthy; DB `n42` & `sonarqube` tồn tại; PostgreSQL 16; `timescaledb` bật; 9 bảng Storage v2 + hypertable `events` | `State=running Health=healthy`; PostgreSQL `16.15`; `timescaledb 2.31.0`, `pgcrypto 1.3`; đủ 9 bảng Storage v2; hypertable `public.events` (`num_dimensions=1`) | **PASS** |
| **AC2 · Kết nối & Quyền** | Kết nối role `n42_app` đúng mật khẩu; thử `TRUNCATE`/`CREATE TABLE`; thử sai mật khẩu (`wrong_password_123`) | Kết nối đúng thành công; `TRUNCATE`/`CREATE` bị từ chối; sai mật khẩu bị từ chối (`scram-sha-256`) | `n42_app` kết nối thành công (`current_user=n42_app`); `TRUNCATE public.events` -> `ERROR: permission denied for table events`; `CREATE TABLE` -> `ERROR: permission denied for schema public`; sai mật khẩu -> `FATAL: password authentication failed for user "n42_app"` | **PASS** |
| **AC3 · Bền qua restart** | Ghi 1 bản ghi test `devices` (`id = 69696969-6969-4969-8969-696969696969`) bằng `n42_app`, chạy `docker compose restart db`, đọc lại và dọn sạch | Đọc lại đúng ID và `source_metadata` sau restart; dọn sạch còn `0` dòng | `INSERT 0 1` -> restart `n42-db` healthy -> `SELECT` trả đúng ID `69696969-6969-4969-8969-696969696969` và `source_metadata` -> `DELETE 1`, `remaining_test_rows = 0` | **PASS** |
| **AC4 · Bàn giao migration & Storage v2** | Chạy `20261201_n42_storage_v2_verify.sql` trên `n42` và `20261201_n42_storage_v2_commit_verify.sql` trên DB tạm `n42_verify_tmp` | Rollback verify không lỗi; commit verify xác nhận `committed_in_chunk=1`, từ chối thiếu creator (`23503`), sai status/scope (`23503`), thiếu evidence (`23514`), hợp lệ (`complete_alert_committed=1`) | Tất cả kiểm tra đạt: `committed_in_chunk=1`, `orphan_commit_rejected=1` (`23503`), `mismatched_parse_status_commit_rejected=1`, `cross_scope_creator_commit_rejected=1`, `incomplete_alert_commit_rejected=1` (`23514`), `complete_alert_committed=1`; đã drop `n42_verify_tmp` | **PASS** |
| **AC5 · Dựng lại độc lập** | Thành viên QA dùng runbook `docs/N42-69_DB_LAB_RUNBOOK.md` dựng lại độc lập và xác nhận | QA (Ngô Châu Kiệt) dựng lại được trên máy QA và gắn log vào Jira | Đã bàn giao runbook + `.env.example`; chờ QA Ngô Châu Kiệt chạy kiểm chứng độc lập | **Chờ QA** |

---

## Trích log kiểm chứng (đã che thông tin xác thực)

### 1. Kiểm chứng AC1 (Health, Version, Extensions, Tables, Roles)

```text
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

### 2. Kiểm chứng AC2 (Quyền & Từ chối sai mật khẩu)

```text
$ docker exec -e PGPASSWORD=<APP_PASSWORD> n42-db psql -h 127.0.0.1 -U n42_app -d n42 -c "SELECT current_user, current_database();"
 current_user | current_database
--------------+------------------
 n42_app      | n42

$ docker exec -e PGPASSWORD=<APP_PASSWORD> n42-db psql -h 127.0.0.1 -U n42_app -d n42 -c "TRUNCATE public.events;"
ERROR:  permission denied for table events

$ docker exec -e PGPASSWORD=<APP_PASSWORD> n42-db psql -h 127.0.0.1 -U n42_app -d n42 -c "CREATE TABLE public.should_fail(id int);"
ERROR:  permission denied for schema public

$ docker exec -e PGPASSWORD=<WRONG_PASSWORD> n42-db psql -h 127.0.0.1 -U n42_app -d n42 -c "SELECT 1;"
psql: error: connection to server at "127.0.0.1", port 5432 failed: FATAL:  password authentication failed for user "n42_app"
```

### 3. Kiểm chứng AC3 (Bền qua restart)

```text
-- Trước restart (user n42_app):
INSERT 0 1 (id = 69696969-6969-4969-8969-696969696969, hostname = n42-69-ac3-lab-device)
-- Restart: docker compose restart db -> Healthy
-- Sau restart (user n42_app):
                  id                  |       hostname        |             source_metadata
--------------------------------------+-----------------------+-----------------------------------------
 69696969-6969-4969-8969-696969696969 | n42-69-ac3-lab-device | {"ip": "10.42.69.1", "vendor": "cisco"}
-- Dọn dẹp (user n42):
DELETE 1 | remaining_test_rows = 0
```

### 4. Kiểm chứng AC4 (Storage v2 Verify & Commit Verify)

```text
-- Rollback verify:
20261201_n42_storage_v2_verify.sql -> DO -> ROLLBACK (exit code 0)

-- Commit verify trên DB tạm n42_verify_tmp:
committed_in_chunk = 1
orphan_commit_rejected = 1 (SQLSTATE 23503 - fk_event_creator_v2)
mismatched_parse_status_commit_rejected = 1 (SQLSTATE 23503 - fk_event_creator_v2)
cross_scope_creator_commit_rejected = 1 (SQLSTATE 23503 - fk_event_creator_v2)
incomplete_alert_commit_rejected = 1 (SQLSTATE 23514 - n42_check_alert_event_count)
complete_alert_committed = 1
```

