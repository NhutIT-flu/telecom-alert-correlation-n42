# N42-83 — Hướng dẫn tái chạy kiểm chứng ranh giới tiếp nhận (Runbook)

| Nội dung | Thông tin |
| --- | --- |
| Ticket | [N42-83](https://nhutp2945-1793259952237.atlassian.net/browse/N42-83) — [BE1] [Tích hợp] - Bàn giao luồng UDP, REST và nhập tệp vào hàng đợi chuẩn hóa |
| Tài liệu bằng chứng đi kèm | `docs/handoffs/N42-83_INGEST_HANDOFF.md` |
| Nhánh & SHA kiểm chứng mới nhất | `feature/N42-83-ingest-handoff` · `ee9a2e2b60664da4f4dd25ff48e0bdd4b6f7711f` (`ee9a2e2`) |
| Shell hỗ trợ | Windows PowerShell 5.1 tại thư mục gốc repo `D:\hkdn` |

> [!NOTE]
> Toàn bộ các bước bên dưới sử dụng **container TimescaleDB tạm cô lập** (`n42-83-test-db` trên cổng `127.0.0.1:25432`), **tuyệt đối không chạm vào DB lab `n42-db` cổng `5432`** và không sửa đổi mã nguồn repo. Các tệp log kết quả lưu trong `.\logs\` (đã được `.gitignore` loại trừ khỏi Git).

---

## 1. Điều kiện tiên quyết

- Đang đứng tại thư mục `D:\hkdn` trên nhánh `feature/N42-83-ingest-handoff`.
- Môi trường ảo Python sẵn sàng tại `.\.venv\Scripts\python.exe` (đã kiểm chứng trên `Python 3.14.7`, `pytest 9.2.0`).
- **Docker Desktop** đang chạy (chỉ cần cho Giai đoạn 2).
- Cổng `127.0.0.1:25432` đang trống.

---

## 2. Giai đoạn 1 — Kiểm chứng Unit & Hồi quy hợp đồng (không cần DB)

### Bước 1.1: Xác nhận nhánh, Git Commit SHA và phiên bản Python/pytest *(chỉ đọc)*
```powershell
git branch --show-current
git rev-parse HEAD
git status -s
.\.venv\Scripts\python.exe --version
.\.venv\Scripts\python.exe -m pytest --version
```
- **Kỳ vọng:** Ghi lại đúng Commit SHA (để dùng thống nhất cho toàn bộ bằng chứng) và `git status -s` không có thay đổi mã nguồn ngoài ý muốn.

### Bước 1.2: Chạy hồi quy 3 tuyến tiếp nhận M1 (UDP, REST, File Import & File Tailer) *(chỉ đọc)*
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_udp_ingestion.py tests/test_api_ingest.py tests/test_file_tailer.py -v -p no:cacheprovider
```
- **Kỳ vọng:** `89 passed, 0 failed, 0 skipped`.

### Bước 1.3: Chạy kiểm chứng Raw-first Runtime, Raw API, Hợp đồng N42-62 & Parser Cisco IOS XR *(chỉ đọc)*
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_normalization_runtime.py tests/test_normalization_api.py tests/test_event_raws_api.py tests/test_event_contract.py tests/parsers/test_cisco.py -v -p no:cacheprovider
```
- **Kỳ vọng:** `172 passed, 0 failed, 0 skipped`.

### Bước 1.4: Chạy gộp toàn bộ Giai đoạn 1 & lưu log bằng chứng
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_udp_ingestion.py tests/test_api_ingest.py tests/test_file_tailer.py tests/test_normalization_runtime.py tests/test_normalization_api.py tests/test_event_raws_api.py tests/test_event_contract.py tests/parsers/test_cisco.py -v -p no:cacheprovider 2>&1 | Tee-Object -FilePath ".\logs\n42-83-stage1.log"
```
- **Kỳ vọng:** `261 passed, 0 failed, 0 skipped`.

---

## 3. Giai đoạn 2 — Kiểm chứng trên TimescaleDB Storage v2 thật

### Bước 2.1: Kiểm tra Docker Desktop & cổng `25432` *(chỉ đọc)*
```powershell
docker info --format "{{.ServerVersion}}"
docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
```
- **Kỳ vọng:** In ra phiên bản Docker và không có container nào chiếm cổng `25432`.

### Bước 2.2: Khởi tạo container TimescaleDB cô lập `n42-83-test-db` *(tạo container tạm)*
Nhập một mật khẩu tạm bất kỳ cho container test (chỉ tồn tại trong phiên chạy này, không lưu vào repo):
```powershell
$dbPass = Read-Host "Nhap mat khau tam cho container test n42-83-test-db"
docker run -d --name n42-83-test-db `
  -e POSTGRES_USER=n42 `
  -e "POSTGRES_PASSWORD=$dbPass" `
  -e POSTGRES_DB=n42_test_admin `
  -p 127.0.0.1:25432:5432 `
  timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731
```
Chờ 5–10 giây rồi kiểm tra trạng thái sẵn sàng:
```powershell
docker exec n42-83-test-db pg_isready -U n42 -d n42_test_admin
```
- **Kỳ vọng:** `/var/run/postgresql:5432 - accepting connections`.

### Bước 2.3: Chạy kiểm chứng `NormalizationStore` Raw-first trên DB thật *(8 items)*
```powershell
$env:N42_TEST_DB_DSN = "postgresql://n42:$dbPass@127.0.0.1:25432/n42_test_admin"
.\.venv\Scripts\python.exe -m pytest tests/test_normalization_store_integration.py -v -p no:cacheprovider 2>&1 | Tee-Object -FilePath ".\logs\n42-83-stage2-store.log"
```
- **Kỳ vọng:** `8 passed, 0 failed, 0 skipped`.

### Bước 2.4: Tạo DB `n42_83_qa` và nạp DDL Storage v2 *(chỉ trong container tạm)*
```powershell
docker exec -i n42-83-test-db psql -U n42 -d n42_test_admin -c "CREATE DATABASE n42_83_qa;"
Get-Content -Raw -Encoding UTF8 .\docker\migrations\20261201_n42_storage_v2_fresh.sql | docker exec -i n42-83-test-db psql -U n42 -d n42_83_qa -v ON_ERROR_STOP=1
```
- **Kỳ vọng:** Tạo hypertable `(1,public,events,t)` và kết thúc bằng `COMMIT`.

### Bước 2.5: Chạy kiểm chứng UDP Cisco IOS XR UP/DOWN (`XR-001`, `XR-002`) → DB & Restart *(7 tests)*
```powershell
$env:N42_35_WRITER_DSN = "postgresql://n42:$dbPass@127.0.0.1:25432/n42_83_qa"
$env:N42_35_READER_DSN = "postgresql://n42:$dbPass@127.0.0.1:25432/n42_83_qa"
.\.venv\Scripts\python.exe -m pytest tests/test_n42_35_udp_to_db.py -v -s -p no:cacheprovider 2>&1 | Tee-Object -FilePath ".\logs\n42-83-stage2-udp-db.log"
```
- **Kỳ vọng:** `7 passed, 0 failed, 0 skipped`; in đủ `expected == actual`, `raw_statuses`, `event_locators`.

### Bước 2.6: Chạy kiểm chứng API đọc Raw Locator trên DB thật *(1 test)*
```powershell
$env:N42_DATABASE_DSN = "postgresql://n42:$dbPass@127.0.0.1:25432/n42_83_qa"
.\.venv\Scripts\python.exe -m pytest tests/test_event_raws_postgres_integration.py -v -p no:cacheprovider 2>&1 | Tee-Object -FilePath ".\logs\n42-83-stage2-raws-api.log"
```
- **Kỳ vọng:** `1 passed, 0 failed, 0 skipped`.

---

## 4. Giai đoạn 2 (Bổ sung) — Kịch bản E2E luồng PR #51 (`N42_ENABLE_NORMALIZATION=true`)

Kiểm chứng đầu cuối FastAPI (`N42_ENABLE_NORMALIZATION=true`) nhận đồng thời cả 3 tuyến **UDP (Cisco IOS XR DOWN/UP) + REST + File Import** → ghi raw-first vào `raw_syslogs` & `events` → truy xuất lại qua `GET /api/v1/events/{event_id}/raws`.

### Bước 3.1: Tạo DB sạch `n42_83_pr51` và nạp DDL Storage v2 *(chỉ trong container tạm)*
```powershell
docker exec -i n42-83-test-db psql -U n42 -d n42_test_admin -c "CREATE DATABASE n42_83_pr51;"
Get-Content -Raw -Encoding UTF8 .\docker\migrations\20261201_n42_storage_v2_fresh.sql | docker exec -i n42-83-test-db psql -U n42 -d n42_83_pr51 -v ON_ERROR_STOP=1
```

### Bước 3.2: Chạy kịch bản E2E 3 tuyến → `NormalizationRuntime` → TimescaleDB → Coverage Recovery → Raw Locator API
```powershell
$env:N42_DATABASE_DSN = "postgresql://n42:$dbPass@127.0.0.1:25432/n42_83_pr51"
$env:N42_ENABLE_NORMALIZATION = "true"
$env:N42_ENABLE_BATCH_WRITER = "false"
$env:N42_ENABLE_UDP_RECEIVER = "true"
$env:N42_UDP_HOST = "127.0.0.1"
$env:N42_UDP_PORT = "0"
$env:N42_UDP_ALLOWLIST_ENABLED = "true"
$env:N42_REQUIRE_REST_DEVICE_AUTH = "true"
$env:N42_LAB_ALLOW_PROTOTYPE_ADMIN = "true"
$env:N42_ENABLE_RAW_READ_API = "true"
$env:N42_CORRELATION_SCOPE = "live"
$env:N42_SOURCE_TIMEZONE = "UTC"

@'
import json, os, socket, time
from fastapi.testclient import TestClient
import psycopg2
from psycopg2.extras import RealDictCursor
from app.main import create_app

CISCO_DOWN = "<189>33: n42-11-xrv RP/0/0/CPU0:Dec 22 07:35:14.390 : ifmgr[228]: %PKT_INFRA-LINK-5-CHANGED : Interface GigabitEthernet0/0/0/0, changed state to Administratively Down"
CISCO_UP   = "<187>45: n42-11-xrv RP/0/0/CPU0:Dec 22 07:41:08.426 : ifmgr[228]: %PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Up"
REST_MSG   = "<187>46: n42-11-xrv RP/0/0/CPU0:Dec 22 07:42:00.100 : ifmgr[228]: %PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/1, changed state to Down"
FILE_MSG   = "<187>47: n42-11-xrv RP/0/0/CPU0:Dec 22 07:42:05.200 : ifmgr[228]: %PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/1, changed state to Up"

with TestClient(create_app(), client=("127.0.0.1", 12345)) as client:
    health_initial = client.get("/api/pipeline/health").json()
    assert health_initial["coverage_state"] == "unsafe", health_initial

    r_dev = client.post("/api/v1/devices", json={
        "hostname": "n42-11-xrv",
        "vendor": "cisco",
        "status": "active",
        "allowed_ips": ["127.0.0.1"],
        "channels": ["udp", "api", "file"],
        "timezone_name": "UTC",
        "reference_year": 2026,
        "clock_verified": True,
        "clock_margin_ms": 500,
    })
    assert r_dev.status_code == 201, r_dev.text
    dev = r_dev.json()
    device_token = dev["device_token"]

    udp_port = client.app.state.syslog_receiver.bound_port
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(CISCO_DOWN.encode("utf-8"), ("127.0.0.1", udp_port))
        s.sendto(CISCO_UP.encode("utf-8"), ("127.0.0.1", udp_port))

    r_rest = client.post(
        "/api/v1/events/ingest",
        json={"raw_message": REST_MSG},
        headers={"X-Device-Token": device_token},
    )
    assert r_rest.status_code == 201, r_rest.text
    rest_ack = r_rest.json()

    r_file = client.post(
        "/api/v1/events/import-file",
        files={"file": ("n42_83.log", (FILE_MSG + "\n").encode("utf-8"))},
    )
    assert r_file.status_code == 200, r_file.text
    file_ack = r_file.json()
    assert file_ack["success"] == 1 and file_ack["failed"] == 0

    health_recovered = None
    for _ in range(200):
        h = client.get("/api/pipeline/health").json()
        if (
            h.get("raw_committed", 0) >= 4
            and h.get("queue_depth", 0) == 0
            and not h.get("in_flight", True)
            and h.get("coverage_state") == "safe"
        ):
            health_recovered = h
            break
        time.sleep(0.05)

    assert health_recovered is not None, f"Coverage did not recover to safe: {h}"
    assert health_recovered["normalized_success"] == 4, health_recovered
    assert health_recovered["normalized_partial"] == 0, health_recovered
    assert health_recovered["normalized_failed"] == 0, health_recovered

    with psycopg2.connect(os.environ["N42_DATABASE_DSN"]) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT raw_id, ingest_source, correlation_scope, parse_status, parse_error, event_id, event_received_at FROM public.raw_syslogs ORDER BY received_at, raw_id")
            raws = [dict(r) for r in cur.fetchall()]
            cur.execute("""
                SELECT e.id, e.received_at, e.creator_raw_id, e.device_id, r.ingest_source,
                       e.event_type, e.normalization_status, e.time_status, e.vendor, e.hostname, e.mnemonic,
                       e.attributes->>'interface_name' AS interface_name,
                       e.attributes->>'interface_state' AS interface_state,
                       e.attributes->>'interface_layer' AS interface_layer
                FROM public.events e
                JOIN public.raw_syslogs r ON r.raw_id = e.creator_raw_id
                ORDER BY e.received_at, e.id
            """)
            events = [dict(e) for e in cur.fetchall()]
            cur.execute("SELECT component, correlation_scope, status, heartbeat_at, details FROM public.pipeline_runtime_status WHERE component = 'normalizer' AND correlation_scope = 'live'")
            runtime_status = [dict(s) for s in cur.fetchall()]

    assert len(raws) == 4 and len(events) == 4
    expected_pairs = [
        ("udp", "GigabitEthernet0/0/0/0", "DOWN"),
        ("udp", "GigabitEthernet0/0/0/0", "UP"),
        ("api", "GigabitEthernet0/0/0/1", "DOWN"),
        ("file", "GigabitEthernet0/0/0/1", "UP"),
    ]
    assert sorted((e["ingest_source"], e["interface_name"], e["interface_state"]) for e in events) == sorted(expected_pairs)
    assert all(e["normalization_status"] == "success" for e in events)
    assert runtime_status and runtime_status[0]["status"] == "running" and runtime_status[0]["details"]["unresolved_gap"] is False

    api_raw = next(r for r in raws if r["ingest_source"] == "api")
    assert str(api_raw["raw_id"]) == rest_ack["event_id"] and str(api_raw["event_id"]) == rest_ack["event_id"]

    r_drill = client.get(
        f"/api/v1/events/{api_raw['event_id']}/raws",
        params={"received_at": api_raw["event_received_at"].isoformat()},
    )
    assert r_drill.status_code == 200, r_drill.text
    drill = r_drill.json()
    assert drill["total"] == 1 and drill["items"][0]["is_creator"] is True and drill["items"][0]["parse_status"] == "success"

    print(json.dumps({
        "registered_device": {"device_id": dev["device_id"], "hostname": dev["hostname"], "channels": dev["channels"], "allowed_ips": dev["allowed_ips"], "token_prefix": dev["token_prefix"]},
        "coverage_transition": {"initial": health_initial["coverage_state"], "recovered": health_recovered["coverage_state"]},
        "pipeline_health_recovered": health_recovered,
        "pipeline_runtime_status_db": runtime_status,
        "rest_ack": rest_ack,
        "file_ack": file_ack,
        "raws": raws,
        "events": events,
        "raw_drilldown": drill,
    }, indent=2, default=str))
'@ | .\.venv\Scripts\python.exe -u - 2>&1 | Tee-Object -FilePath ".\logs\n42-83-stage2-pr51-e2e.log"
```
- **Kỳ vọng:** `coverage_transition`: `"unsafe"` → `"safe"`, `normalized_success: 4`, `normalized_partial: 0`, `pipeline_runtime_status.status: "running"`, đủ 4/4 `interface_name` & `interface_state` khớp kỳ vọng, `rest_ack.event_id` khớp `raw_id` & `events.id`, và `raw_drilldown` trả `200 OK` (`parse_status: "success"`, `auth_method: "device_token"`).

---

## 5. Dọn dẹp & Rà soát bảo mật sau khi hoàn tất

### Bước 4.1: Xóa container tạm & biến môi trường phiên PowerShell *(chỉ xóa container tạm)*
```powershell
docker rm -f n42-83-test-db
Remove-Variable dbPass -ErrorAction SilentlyContinue
Remove-Item Env:N42_TEST_DB_DSN, Env:N42_35_WRITER_DSN, Env:N42_35_READER_DSN, Env:N42_DATABASE_DSN, Env:N42_ENABLE_NORMALIZATION, Env:N42_ENABLE_BATCH_WRITER, Env:N42_ENABLE_UDP_RECEIVER, Env:N42_UDP_HOST, Env:N42_UDP_PORT, Env:N42_UDP_ALLOWLIST_ENABLED, Env:N42_REQUIRE_REST_DEVICE_AUTH, Env:N42_LAB_ALLOW_PROTOTYPE_ADMIN, Env:N42_ENABLE_RAW_READ_API, Env:N42_CORRELATION_SCOPE, Env:N42_SOURCE_TIMEZONE -ErrorAction SilentlyContinue
```

### Bước 4.2: Quét từ khóa nhạy cảm & kiểm tra trạng thái Git *(chỉ đọc)*
```powershell
.\.venv\Scripts\python.exe tools/check_sensitive.py .\N42-CICD
git status -s
```
- **Kỳ vọng:** `check_sensitive.py` trả `AN TOÀN` (exit code `0`) và `git status -s` chỉ có các tệp tài liệu bạn chủ đích giữ lại.
