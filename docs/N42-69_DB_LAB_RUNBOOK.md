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
| Cổng Host Windows | `127.0.0.1:5432` (`${DB_BIND_IP:-127.0.0.1}:5432:5432`) | Mặc định chỉ lắng nghe localhost; mở LAN qua `DB_BIND_IP` khi được cấp quyền |
| Xác thực TCP (`pg_hba`) | `scram-sha-256` (`POSTGRES_INITDB_ARGS`) | Mọi kết nối TCP (`127.0.0.1`, LAN, Docker) bắt buộc mật khẩu; Compose không dùng mật khẩu dự phòng |

---

## 2. Cấu hình kết nối & Phân quyền theo vai trò

Sao chép [`.env.example`](../.env.example) thành `.env` và điền mật khẩu lab thực tế (**không commit `.env` lên Git**).

### 2.1 Bảng thông tin kết nối theo môi trường

| Nguồn kết nối | Host | Port | Database | Ví dụ DSN (placeholder) |
|---|---|---|---|---|
| Container Backend (`n42-network`) | `db` | `5432` | `n42` | `postgresql://n42_app:<APP_PASSWORD>@db:5432/n42` |
| Windows Host (máy chạy Docker) | `127.0.0.1` | `5432` | `n42` | `postgresql://n42_app:<APP_PASSWORD>@127.0.0.1:5432/n42` |
| Máy QA / thành viên khác (LAN) | `<IP_HOST_LAB>` | `5432` | `n42` | `postgresql://n42_app:<APP_PASSWORD>@<IP_HOST_LAB>:5432/n42` |

> **Phạm vi mạng khi mở DB lab chung qua LAN:** Mặc định Compose chỉ bind `127.0.0.1:5432` (`DB_BIND_IP=127.0.0.1`). Khi cần chia sẻ DB lab chung cho máy QA/BE trong mạng LAN (sau khi được TL/BE2 cấp quyền):
> 1. Trong `.env`, đặt `DB_BIND_IP=<IP_HOST_LAB>` (hoặc `0.0.0.0`), rồi chạy `docker compose up -d db`.
> 2. Trên Windows Firewall, chỉ mở inbound TCP port `5432` cho đúng IP máy QA/BE được cấp quyền; tắt rule sau khi kết thúc phiên test.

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

Nếu volume `telecom-alert-correlation-n42_n42-db-data` đã tồn tại, PostgreSQL **bỏ qua** `/docker-entrypoint-initdb.d/*` và giữ nguyên dữ liệu cũ. Kiểm tra schema hiện tại bằng:

```powershell
docker exec n42-db psql -U n42 -d n42 -c "\dt" -c "\du"
```

1. **Trường hợp volume đã dùng Storage v2 (đủ 9 bảng) nhưng thiếu role `n42_app`:**
   Script khởi tạo đã được mount sẵn trong container tại `/docker-entrypoint-initdb.d/30-init-app-role.sh`, nên có thể gọi trực tiếp từ PowerShell:
   ```powershell
   docker compose exec -T db sh /docker-entrypoint-initdb.d/30-init-app-role.sh
   ```
   Sau đó kiểm tra đăng nhập bằng `n42_app` và đối chiếu một bản ghi sẵn có trên volume:
   ```powershell
   docker compose exec -T db psql -h 127.0.0.1 -U n42_app -d n42 -W -c "SELECT current_user, current_database();" -c "SELECT count(*) AS device_rows FROM public.devices;"
   ```
2. **Trường hợp volume còn dùng schema cũ (3 bảng `alert_events`, `incident_events`, `incidents`):**
   Storage v2 hiện chỉ có bootstrap cho volume trống. Thực hiện lần lượt theo đúng thứ tự an toàn (dừng ngay nếu restore lỗi, không xóa volume trước khi xác nhận backup phục hồi được):
   - **Bước 1 — Sao lưu DB cũ ra file nhị phân:**
     ```powershell
     docker exec n42-db pg_dump -U n42 -Fc -f /tmp/backup_n42_old.dump n42
     if ($LASTEXITCODE -ne 0) { throw "pg_dump failed with exit code $LASTEXITCODE" }
     docker cp n42-db:/tmp/backup_n42_old.dump ./backup_n42_old.dump
     if ($LASTEXITCODE -ne 0) { throw "docker cp from container failed with exit code $LASTEXITCODE" }
     docker exec n42-db rm -f /tmp/backup_n42_old.dump
     if ($LASTEXITCODE -ne 0) { throw "cleanup dump in container failed with exit code $LASTEXITCODE" }
     ```
   - **Bước 2 — Khôi phục thử vào DB tạm và đối soát theo schema gốc trước khi xóa volume:**
     *(Mọi lệnh đều kiểm tra `$LASTEXITCODE` ngay sau khi chạy để dừng tức thì nếu có lỗi, tuyệt đối không để lệnh `DROP DATABASE` phía sau che mất mã lỗi.)*
     ```powershell
     docker exec n42-db psql -U n42 -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS n42_old_verify_tmp;" -c "CREATE DATABASE n42_old_verify_tmp OWNER n42;"
     if ($LASTEXITCODE -ne 0) { throw "create temp db failed with exit code $LASTEXITCODE" }
     docker exec n42-db psql -U n42 -d n42_old_verify_tmp -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;" -c "SELECT timescaledb_pre_restore();"
     if ($LASTEXITCODE -ne 0) { throw "timescaledb_pre_restore failed with exit code $LASTEXITCODE" }
     docker cp ./backup_n42_old.dump n42-db:/tmp/backup_n42_old.dump
     if ($LASTEXITCODE -ne 0) { throw "docker cp to container failed with exit code $LASTEXITCODE" }
     docker exec n42-db pg_restore --exit-on-error -U n42 -d n42_old_verify_tmp --no-owner /tmp/backup_n42_old.dump
     if ($LASTEXITCODE -ne 0) { throw "pg_restore failed with exit code $LASTEXITCODE" }
     docker exec n42-db rm -f /tmp/backup_n42_old.dump
     if ($LASTEXITCODE -ne 0) { throw "cleanup temp dump failed with exit code $LASTEXITCODE" }
     docker exec n42-db psql -U n42 -d n42_old_verify_tmp -v ON_ERROR_STOP=1 -c "SELECT timescaledb_post_restore();"
     if ($LASTEXITCODE -ne 0) { throw "timescaledb_post_restore failed with exit code $LASTEXITCODE" }
     docker exec n42-db psql -U n42 -d n42_old_verify_tmp -v ON_ERROR_STOP=1 -c "\dt" -c "SELECT count(*) AS old_alert_events FROM public.alert_events;" -c "SELECT id, hostname FROM public.alert_events LIMIT 1;"
     if ($LASTEXITCODE -ne 0) { throw "restore verification query failed with exit code $LASTEXITCODE" }
     docker exec n42-db psql -U n42 -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE n42_old_verify_tmp;"
     if ($LASTEXITCODE -ne 0) { throw "drop temp db failed with exit code $LASTEXITCODE" }
     ```
   - **Bước 3 — Chỉ sau khi Bước 2 restore & đối soát thành công**, giữ nguyên `./backup_n42_old.dump` trên host rồi mới xóa volume cũ và dựng lại volume mới theo **Mục 3.1**:
     ```powershell
     docker compose stop db
     docker compose rm -f db
     docker volume rm telecom-alert-correlation-n42_n42-db-data
     docker volume create telecom-alert-correlation-n42_n42-db-data
     docker compose up -d db --wait
     ```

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
# Kết nối hợp lệ (nhập mật khẩu của n42_app khi được hỏi)
docker exec -it n42-db psql -h 127.0.0.1 -U n42_app -d n42 -W -c "SELECT current_user, current_database();"

# Kiểm tra bị từ chối khi sai mật khẩu (nhập sai mật khẩu -> kỳ vọng: FATAL password authentication failed)
docker exec -it n42-db psql -h 127.0.0.1 -U n42_app -d n42 -W -c "SELECT 1;"

# Kiểm tra bị từ chối khi thực hiện lệnh ngoài quyền (kỳ vọng: permission denied)
docker exec -it n42-db psql -h 127.0.0.1 -U n42_app -d n42 -W -c "TRUNCATE public.events;"
```

**Kiểm tra kết nối từ môi trường Python backend theo `DATABASE_URL` đã công bố:**

```powershell
# Nạp biến từ .env vào tiến trình PowerShell hiện tại
Get-Content .env | Where-Object { $_ -match '^\s*[^#]\S+=' } | ForEach-Object { $k, $v = $_ -split '=', 2; [Environment]::SetEnvironmentVariable($k.Trim(), $v.Trim()) }

# Smoke kết nối đúng bằng role n42_app qua DATABASE_URL
python -c "import os, psycopg2; conn = psycopg2.connect(os.environ['DATABASE_URL']); cur = conn.cursor(); cur.execute('SELECT current_user, current_database()'); print(cur.fetchone()); conn.close()"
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

> **Lưu ý:** Không dùng `Get-Content -Raw` hoặc pipe qua text trong PowerShell để truyền file dump nhị phân (`-Fc`), vì thao tác đọc văn bản có thể làm hỏng bản dump. Luôn xuất ra file và chuyển bằng `docker cp`.

```powershell
# 1. Sao lưu DB n42 ra file nhị phân và copy ra host
docker exec n42-db pg_dump -U n42 -Fc -f /tmp/backup_n42.dump n42
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed with exit code $LASTEXITCODE" }
docker cp n42-db:/tmp/backup_n42.dump ./backup_n42.dump
if ($LASTEXITCODE -ne 0) { throw "docker cp from container failed with exit code $LASTEXITCODE" }
docker exec n42-db rm -f /tmp/backup_n42.dump
if ($LASTEXITCODE -ne 0) { throw "cleanup dump in container failed with exit code $LASTEXITCODE" }

# 2. Khôi phục vào DB tạm/mới (TimescaleDB pre/post restore, dừng ngay nếu bất kỳ bước nào lỗi)
docker exec n42-db psql -U n42 -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS n42_restore_tmp;" -c "CREATE DATABASE n42_restore_tmp OWNER n42;"
if ($LASTEXITCODE -ne 0) { throw "create temp db failed with exit code $LASTEXITCODE" }
docker exec n42-db psql -U n42 -d n42_restore_tmp -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;" -c "SELECT timescaledb_pre_restore();"
if ($LASTEXITCODE -ne 0) { throw "timescaledb_pre_restore failed with exit code $LASTEXITCODE" }
docker cp ./backup_n42.dump n42-db:/tmp/backup_n42.dump
if ($LASTEXITCODE -ne 0) { throw "docker cp to container failed with exit code $LASTEXITCODE" }
docker exec n42-db pg_restore --exit-on-error -U n42 -d n42_restore_tmp --no-owner /tmp/backup_n42.dump
if ($LASTEXITCODE -ne 0) { throw "pg_restore failed with exit code $LASTEXITCODE" }
docker exec n42-db rm -f /tmp/backup_n42.dump
if ($LASTEXITCODE -ne 0) { throw "cleanup temp dump failed with exit code $LASTEXITCODE" }
docker exec n42-db psql -U n42 -d n42_restore_tmp -v ON_ERROR_STOP=1 -c "SELECT timescaledb_post_restore();"
if ($LASTEXITCODE -ne 0) { throw "timescaledb_post_restore failed with exit code $LASTEXITCODE" }

# 3. Đối soát hypertable, số dòng và bản ghi mẫu sau restore (Storage v2), rồi dọn DB tạm
docker exec n42-db psql -U n42 -d n42_restore_tmp -v ON_ERROR_STOP=1 -c "SELECT hypertable_name, num_dimensions FROM timescaledb_information.hypertables;" -c "SELECT count(*) AS device_rows FROM public.devices;" -c "SELECT id, hostname FROM public.devices LIMIT 1;"
if ($LASTEXITCODE -ne 0) { throw "restore verification query failed with exit code $LASTEXITCODE" }
docker exec n42-db psql -U n42 -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE n42_restore_tmp;"
if ($LASTEXITCODE -ne 0) { throw "drop temp db failed with exit code $LASTEXITCODE" }
```

### 6.2 Đầu mối & Phụ thuộc còn mở

- **Đầu mối quản lý DB & cấp quyền lab:** Phạm Tấn Thành (BE2) — phối hợp TL Phạm Minh Nhựt khi mở rộng quyền truy cập mạng lab chung; QA Ngô Châu Kiệt kiểm chứng độc lập.
- **Phụ thuộc còn mở:**
  - `app/store` hiện mới có DDL helper ([`app/store/database.py`](../app/store/database.py)), chưa có `TimescaleDbEventStore` writer/reader (thuộc `N42-31`).
  - Luồng tích hợp thực tế `UDP -> Parser -> DB` sẽ được kiểm chứng ở `N42-35` sau khi `N42-31` sẵn sàng.

