# N42-110 — Hướng dẫn tái chạy (Runbook) tích hợp đồng thời Cisco IOS XR & Juniper vMX/vJunos

Áp dụng cho BE1 / QA (`N42-116`, `N42-88`) tái chạy độc lập trên Windows (PowerShell 5.1) với container TimescaleDB cô lập, không ảnh hưởng DB lab dùng chung.

---

## 1. Tái chạy tự động (Pytest + TimescaleDB Storage v2 cô lập)

```powershell
# 1. Dựng container TimescaleDB tạm (cổng 25433) và chờ Postgres sẵn sàng hẳn sau initdb
docker rm -f n42-110-test-db 2>$null
docker run -d --name n42-110-test-db -e POSTGRES_PASSWORD=n42test -p 127.0.0.1:25433:5432 timescale/timescaledb:latest-pg16
for ($i = 0; $i -lt 30; $i++) {
    docker exec n42-110-test-db pg_isready -U postgres | Out-Null
    if ($LASTEXITCODE -eq 0) { break }
    Start-Sleep -Seconds 1
}
Start-Sleep -Seconds 2

# 2. Chạy integration test N42-110 và hồi quy parser/pipeline
$env:N42_TEST_DB_DSN = "postgresql://postgres:n42test@127.0.0.1:25433/postgres"
.\.venv\Scripts\python.exe -m pytest `
  tests/test_n42_110_multi_vendor_integration.py `
  tests/test_normalization_runtime.py `
  tests/test_normalization_api.py `
  tests/parsers/test_cisco.py `
  tests/parsers/test_juniper.py -v

# 3. Dọn container tạm sau khi xong
docker rm -f n42-110-test-db
```

Kết quả mong đợi: **138 passed, 0 failed, 0 skipped** (log bằng chứng UTF-8: `N42-CICD/evidence/n42-110/n42-110-stage1-pytest.txt`, xác nhận **16/16** ca của N42-110 gồm 4 ca TimescaleDB thật đều chạy và PASS).

---

## 2. Tái chạy kịch bản E2E chế độ Fixture (Offline, không cần PNETLab)

```powershell
# 1. Tạo DB Storage v2 sạch
docker rm -f n42-110-test-db 2>$null
docker run -d --name n42-110-test-db -e POSTGRES_PASSWORD=n42test -p 127.0.0.1:25433:5432 timescale/timescaledb:latest-pg16
for ($i = 0; $i -lt 30; $i++) {
    docker exec n42-110-test-db pg_isready -U postgres | Out-Null
    if ($LASTEXITCODE -eq 0) { break }
    Start-Sleep -Seconds 1
}
Start-Sleep -Seconds 2
docker exec n42-110-test-db psql -U postgres -c "CREATE DATABASE n42_110_stage1;"
Get-Content -Raw docker\migrations\20261201_n42_storage_v2_fresh.sql | docker exec -i n42-110-test-db psql -U postgres -d n42_110_stage1 -v ON_ERROR_STOP=1

# 2. PowerShell #1 — Chạy Server N42 raw-first
$dsn = "postgresql://postgres:n42test@127.0.0.1:25433/n42_110_stage1"
$env:N42_DATABASE_DSN = $dsn
$env:DATABASE_URL = $dsn
$env:N42_LAB_ALLOW_PROTOTYPE_ADMIN = "true"
$env:N42_ENABLE_NORMALIZATION = "true"
$env:N42_ENABLE_BATCH_WRITER = "false"
$env:N42_ENABLE_UDP_RECEIVER = "true"
$env:N42_UDP_HOST = "0.0.0.0"
$env:N42_UDP_PORT = "15514"
$env:N42_ENABLE_FILE_TAILER = "false"
$env:N42_ENABLE_RAW_READ_API = "true"
$env:N42_UDP_ALLOWLIST_ENABLED = "true"
$env:N42_REQUIRE_REST_DEVICE_AUTH = "true"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 18010

# 3. PowerShell #2 — Chạy Runner phát đồng thời 2 nguồn + đối soát Storage v2
# Lưu ý quyền PR #66: hiện tại trong `app/security/http_policy.py` và `app/security/local_auth.py`,
# `POST/PATCH /api/v1/devices` yêu cầu quyền `device.manage`, trong khi `ROLES["admin"]` ở chế độ
# `N42_USER_AUTH_MODE=local` chỉ có `device.read` và `udp_source.manage` (nên sẽ gặp `403 FORBIDDEN`
# ở bước tự đăng ký thiết bị `_ensure_device`). Do đó khi tái chạy N42-110 bằng runner này, hãy bật
# `N42_LAB_ALLOW_PROTOTYPE_ADMIN=true` như Bước 2 ở trên (không dùng local auth cho tới khi quyền
# `device.manage` được cấp trong PR bảo mật tương ứng).
.\.venv\Scripts\python.exe tools\n42_110_multi_vendor_runner.py `
  --mode fixture `
  --api-base http://127.0.0.1:18010 `
  --db-dsn "postgresql://postgres:n42test@127.0.0.1:25433/n42_110_stage1" `
  --udp-host 127.0.0.1 `
  --udp-port 15514 `
  --output N42-CICD\N42-110_SOURCE_MANIFEST_STAGE1.json
```

Kết quả mong đợi: `verification_passed=true`, `exit_code=0`, `pipeline_health_status=200`, `drain_status={"drained": true, "timed_out": false, "deadline_exceeded": false, "queue_depth": 0, "in_flight": false, "pending_rows": 0, "finalized_rows": 10}`, đối soát 1-1 toàn bộ `sent_cases` trong `case_reconciliation`, `raw_total=10`, `pending=0`, `success=6`, `partial=2`, `failed=2`, `raw_api_verified=8`, `rejected_unregistered_delta=1`, `unregistered_raw_rows=0`, `unregistered_event_rows=0`. Nếu hàng đợi chưa xả xong (`queue_depth > 0` / `in_flight = true`) hoặc phản hồi health/DB về sau hạn `--wait-seconds`, script cắt timeout theo phần thời gian còn lại, ghi rõ `drain_status.drained=false`, `timed_out=true`, `deadline_exceeded=true`, lý do timeout và thoát với mã **`1`** (bằng chứng: `N42-CICD/evidence/n42-110/n42-110-stage1-timeout-evidence.json`).

---

## 3. Tái chạy chế độ Lab thật PNETLab (`n42-11-xrv` + `n42-11-jvrr`)

1. Khởi động Server N42 raw-first như Mục 2 trên cổng API `8000` và UDP `5514` (ghi log ra `N42-CICD\evidence\n42-110\n42-110-stage2-server.txt`).
2. Đăng ký 2 thiết bị `n42-11-xrv` (`vendor="cisco"`, `allowed_ips=["127.0.0.1","192.168.79.180","192.168.79.191"]`, `timezone_name="UTC"`, `interface_layer="physical"`) và `n42-11-jvrr` (`vendor="juniper"`, `allowed_ips=["127.0.0.2","192.168.79.172"]`, `timezone_name="UTC"`, `interface_layer="physical"`).
3. Chạy Local Demux Forwarder kết nối tới `<PNETLAB_RELAY_TAILSCALE>:5514` (gửi `HELLO` đến khi nhận `DA_KET_NOI_SYSLOG_THANH_CONG`, tách `n42-11-xrv` qua `127.0.0.1` và `n42-11-jvrr` qua `127.0.0.2` mà không sửa payload).
4. Trên PNETLab:
   - `xrv`: `configure terminal` → `interface GigabitEthernet0/0/0/0` → `shutdown` → `commit` → đợi 3s → `no shutdown` → `commit` → `end`.
   - `JVRR`: `configure` → `set interfaces em1 disable` → `commit` → đợi 3s → `delete interfaces em1 disable` → `commit` → `exit`.
5. Chạy đối soát vào tệp kết quả riêng `N42-110_PNETLAB_RECONCILED.json` (không ghi đè tệp snapshot gốc `N42-110_PNETLAB_LIVE_EVIDENCE.json`; mặc định `--mode pnetlab` dùng `--timezone UTC` và `--lookback-seconds 300`, hoặc truyền rõ `--since-utc`):
   ```powershell
   .\.venv\Scripts\python.exe tools\n42_110_multi_vendor_runner.py `
     --mode pnetlab `
     --api-base http://127.0.0.1:8000 `
     --db-dsn "<DSN_STORAGE_V2>" `
     --cisco-host n42-11-xrv --cisco-ip 127.0.0.1 --cisco-interface GigabitEthernet0/0/0/0 `
     --juniper-host n42-11-jvrr --juniper-ip 127.0.0.2 `
     --timezone UTC `
     --lookback-seconds 300 `
     --fixture-manifest N42-CICD/N42-110_SOURCE_MANIFEST_STAGE1.json `
     --output N42-CICD/N42-110_PNETLAB_RECONCILED.json
   ```
   *(Runner đối soát trạng thái xả hàng đợi `drain_status` (`queue_depth=0`, `in_flight=false`, không timeout), đối soát từng nguồn bắt buộc theo IP sau relay và `device_id` kỳ vọng, bắt buộc có đủ Cisco Link `UP` và `DOWN` đúng cổng/scope/locator/drill-down, và fail-closed nếu `--fixture-manifest` không tồn tại hoặc `verification_passed != true`; nếu sai bất kỳ điều kiện nào, script trả exit code `1` và liệt kê rõ lý do trong `verification_errors`).*
6. Kiểm tra rò rỉ dữ liệu nhạy cảm trước khi bàn giao:
   ```powershell
   .\.venv\Scripts\python.exe tools\check_sensitive.py N42-CICD
   ```
