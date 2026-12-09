# Runbook Hạ tầng PostgreSQL 16 / TimescaleDB Lab (N42-69)

**Ticket:** `N42-69` — `[BE2] [Hạ tầng DB] - Dựng và bàn giao PostgreSQL/TimescaleDB cho môi trường lab`  
**Nhánh triển khai:** `feature/N42-69-timescaledb-lab-setup`  
**Phiên bản lược đồ đang áp dụng trên DB lab:** **Storage v2** ([`docker/migrations/20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql)) — 9 bảng trong `public`, hypertable `events(id, received_at)`.

---

## 1. Thông số hạ tầng & Image đã chốt

| Thành phần | Giá trị thực tế | Ghi chú |
|---|---|---|
| Service Docker Compose | `db` (container `n42-db`) | Chỉ bật DB: `docker compose up -d db` |
| Image & Digest | `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731` | PostgreSQL **16.15**, TimescaleDB **2.31.0** |
| Database ứng dụng | `n42` | Extension: `timescaledb` (2.31.0), `pgcrypto` (1.3), `plpgsql` |
| Database SonarQube | `sonarqube` | Tạo riêng bởi [`docker/init-sonar-db.sql`](../docker/init-sonar-db.sql) |
| External Volume | `telecom-alert-correlation-n42_n42-db-data` | Mount tại `/var/lib/postgresql/data` |
| Cổng nội bộ Docker | `5432` | Mạng `n42-network` |
| Cổng Host Windows | `5432` (`0.0.0.0:5432->5432/tcp`) | Khai báo trong [`docker-compose.yml`](../docker-compose.yml) |
| Xác thực TCP (`pg_hba`) | `scram-sha-256` (`POSTGRES_INITDB_ARGS`) | Mọi kết nối TCP (`127.0.0.1`, LAN, Docker) bắt buộc mật khẩu |

---

## 2. Cấu hình kết nối & Phân quyền theo vai trò

Sao chép [`.env.example`](../.env.example) thành `.env` và điền mật khẩu lab thực tế (**không commit `.env` lên Git**).

### 2.1 Bảng thông tin kết nối theo môi trường

| Nguồn kết nối | Host | Port | Database | Ví dụ DSN (placeholder) |
|---|---|---|---|---|
| Container Backend (`n42-network`) | `db` | `5432` | `n42` | `postgresql://n42_app:<APP_PASSWORD>@db:5432/n42` |
| Windows Host (máy chạy Docker) | `127.0.0.1` | `5432` | `n42` | `postgresql://n42_app:<APP_PASSWORD>@127.0.0.1:5432/n42` |
| Máy QA / thành viên khác (LAN) | `<IP_HOST_LAB>` | `5432` | `n42` | `postgresql://n42_app:<APP_PASSWORD>@<IP_HOST_LAB>:5432/n42` |

> **Phạm vi mạng khi dùng DB lab chung:** Cổng `5432` lắng nghe trên host (`0.0.0.0:5432`). Khi chia sẻ trong mạng LAN nội bộ, chỉ mở Windows Firewall inbound TCP `5432` cho dải IP máy QA/BE được cấp quyền; tắt rule sau khi kết thúc phiên test.

### 2.2 Phân tách vai trò DB

| Role | Vai trò | Quyền được cấp | Mục đích sử dụng |
|---|---|---|---|
| `n42` | Owner / Migration | Superuser / Owner schema `public` | Bootstrap DDL, chạy migration `N42-30`, chạy SQL verify, dọn dẹp dữ liệu test |
| `n42_app` | Application (tối thiểu) | `CONNECT` trên `n42`; `USAGE` trên `public`; `SELECT, INSERT, UPDATE` trên các bảng `public`; `USAGE, SELECT` trên sequence. **Không** `TRUNCATE`, `DELETE`, `CREATE`, `TRIGGER`, không sở hữu bảng | Kết nối từ FastAPI backend, worker `N42-31`, truy vấn đọc/ghi của QA |

---

## 3. Khởi tạo & Vận hành hàng ngày

### 3.1 Dựng mới từ checkout sạch & volume trống (AC1)

```powershell
# 1. Tạo cấu hình .env từ mẫu (sửa mật khẩu placeholder nếu cần)
Copy-Item .env.example .env

# 2. Tạo external volume (chỉ cần chạy lần đầu hoặc khi dựng lại mới hoàn toàn)
docker volume create telecom-alert-correlation-n42_n42-db-data

# 3. Khởi động chỉ service DB và chờ trạng thái healthy
docker compose up -d db --wait

# 4. Kiểm tra trạng thái & healthcheck
docker compose ps db
docker inspect n42-db --format "Image={{.Config.Image}} State={{.State.Status}} Health={{.State.Health.Status}}"
```

Khi volume trống, PostgreSQL tự động chạy lần lượt:
1. `/docker-entrypoint-initdb.d/10-init-n42.sql` → nạp [`20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql) (tạo extension `timescaledb`, 9 bảng Storage v2, hypertable `events`).
2. `/docker-entrypoint-initdb.d/20-init-sonar.sql` → tạo database `sonarqube`.
3. `/docker-entrypoint-initdb.d/30-init-app-role.sh` → tạo role `n42_app` và khóa quyền tối thiểu.

### 3.2 Dùng lại volume hiện hữu

Nếu volume `telecom-alert-correlation-n42_n42-db-data` đã tồn tại:
- PostgreSQL **bỏ qua** `/docker-entrypoint-initdb.d/*` và giữ nguyên dữ liệu cũ.
- Chỉ cần chạy `docker compose up -d db --wait`.
- **Lưu ý nâng cấp từ schema cũ (3 bảng `alert_events`, `incident_events`, `incidents`):** Storage v2 hiện chỉ có bootstrap cho volume trống. Nếu volume cũ đang chứa schema 3 bảng cũ, cần sao lưu (Mục 6) rồi xóa volume và dựng lại theo Mục 3.1.

### 3.3 Dừng / Khởi động lại service DB

```powershell
docker compose stop db
docker compose start db
# Hoặc restart:
docker compose restart db
docker compose up -d db --wait
```

---

## 4. Kiểm tra kết nối, Schema & Bàn giao Migration (N42-30)

### 4.1 Kiểm tra thông tin DB, Extension & 9 bảng Storage v2

```powershell
docker exec n42-db psql -U n42 -d n42 -c "SELECT current_database(), version();" -c "\dx" -c "\dt" -c "SELECT hypertable_schema, hypertable_name, num_dimensions FROM timescaledb_information.hypertables;"
```

Kiểm tra nhanh 3 bảng cốt lõi và locator theo Storage v2:
- `events`: lưu sự kiện chuẩn hóa, hypertable phân vùng theo `(id, received_at)`; giờ nguồn của log là `event_time`.
- `raw_syslogs`: lưu `raw_payload` gốc (`udp`, `api`, `file`), liên kết với `events.creator_raw_id`.
- `alerts`: lưu cảnh báo/sự cố tương quan (`signal_status`, `workflow_status`, `state_version`).
- `alert_events`: bảng nối bằng chứng (`alert_id`, `event_id`, `event_received_at`, `correlation_scope`).

```powershell
docker exec n42-db psql -U n42 -d n42 -c "SELECT to_regclass('public.events') AS events, to_regclass('public.alerts') AS alerts, to_regclass('public.alert_events') AS alert_events, to_regclass('public.raw_syslogs') AS raw_syslogs;"
```

### 4.2 Kiểm tra kết nối & quyền role `n42_app` (AC2)

```powershell
# Kết nối hợp lệ (nhập mật khẩu của n42_app)
docker exec -e PGPASSWORD="<APP_PASSWORD>" n42-db psql -h 127.0.0.1 -U n42_app -d n42 -c "SELECT current_user, current_database();"

# Kiểm tra bị từ chối khi sai mật khẩu (kỳ vọng: FATAL password authentication failed)
docker exec -e PGPASSWORD="wrong_password" n42-db psql -h 127.0.0.1 -U n42_app -d n42 -c "SELECT 1;"

# Kiểm tra bị từ chối khi thực hiện lệnh ngoài quyền (kỳ vọng: permission denied)
docker exec -e PGPASSWORD="<APP_PASSWORD>" n42-db psql -h 127.0.0.1 -U n42_app -d n42 -c "TRUNCATE public.events;"
```

### 4.3 Chạy kiểm chứng Storage v2 & bàn giao cho N42-30 (AC4)

1. **Kiểm chứng rollback trên DB lab `n42` (không để lại dữ liệu rác):**
   ```powershell
   docker exec n42-db psql -U n42 -d n42 -v ON_ERROR_STOP=1 -f /opt/n42/migrations/20261201_n42_storage_v2_verify.sql
   ```
2. **Kiểm chứng `COMMIT` và từ chối thiếu `raw` creator trên DB dùng một lần:**
   ```powershell
   docker exec n42-db psql -U n42 -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS n42_verify_tmp;" -c "CREATE DATABASE n42_verify_tmp OWNER n42;"
   docker exec n42-db psql -U n42 -d n42_verify_tmp -v ON_ERROR_STOP=1 -f /opt/n42/migrations/20261201_n42_storage_v2_fresh.sql
   docker exec n42-db psql -U n42 -d n42_verify_tmp -f /opt/n42/migrations/20261201_n42_storage_v2_commit_verify.sql
   docker exec n42-db psql -U n42 -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE n42_verify_tmp;"
   ```
3. **Cách gọi DDL helper từ Python (`N42-30`):**
   - Module [`app/store/database.py`](../app/store/database.py) cung cấp `apply_init_ddl(conn)` trỏ tới [`20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql), chạy bằng role `n42` (owner).
   - Bộ test hợp đồng & TimescaleDB: `pytest tests/test_database_schema.py tests/test_timescaledb_integration.py`.

---

## 5. Xử lý sự cố thường gặp

| Hiện tượng | Nguyên nhân | Cách xử lý |
|---|---|---|
| `Bind for 0.0.0.0:5432 failed: port is already allocated` | Đang có PostgreSQL local trên Windows hoặc container khác chiếm cổng `5432` | Kiểm tra `netstat -ano \| findstr :5432` hoặc dừng service `postgresql-x64-*` trên Windows (`Stop-Service`), rồi chạy lại `docker compose up -d db --wait` |
| `volume telecom-alert-correlation-n42_n42-db-data declared as external, but could not be found` | Chưa tạo external volume | Chạy `docker volume create telecom-alert-correlation-n42_n42-db-data` |
| `n42_app` chưa tồn tại khi dùng lại volume cũ | Volume được tạo trước khi có `30-init-app-role.sh` | Tạo lại volume mới (Mục 3.1) hoặc chạy thủ công nội dung `docker/init-app-role.sh` trên container đang chạy |
| `FATAL: password authentication failed` | Sai biến `.env` hoặc container đang dùng mật khẩu cũ từ volume trước | Kiểm tra `.env` khớp với lúc khởi tạo volume; nếu đổi mật khẩu trên volume đang chạy, dùng `ALTER ROLE ... WITH PASSWORD ...` |

---

## 6. Sao lưu trước khi nâng cấp & Đầu mối quản lý

### 6.1 Sao lưu & Khôi phục

```powershell
# Sao lưu DB n42 trước khi thay đổi/nâng cấp
docker exec n42-db pg_dump -U n42 -Fc n42 > backup_n42_$(Get-Date -Format 'yyyyMMdd_HHmmss').dump

# Khôi phục vào DB trống
Get-Content -Raw backup_n42.dump | docker exec -i n42-db pg_restore -U n42 -d n42 --no-owner
```

### 6.2 Đầu mối & Phụ thuộc còn mở

- **Đầu mối quản lý DB & cấp quyền lab:** Phạm Tấn Thành (BE2) — phối hợp TL Phạm Minh Nhựt khi mở rộng quyền truy cập mạng lab chung; QA Ngô Châu Kiệt kiểm chứng độc lập.
- **Phụ thuộc còn mở:**
  - `app/store` hiện mới có DDL helper ([`app/store/database.py`](../app/store/database.py)), chưa có `TimescaleDbEventStore` writer/reader (thuộc `N42-31`).
  - Luồng tích hợp thực tế `UDP -> Parser -> DB` sẽ được kiểm chứng ở `N42-35` sau khi `N42-31` sẵn sàng.

