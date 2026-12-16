# Hướng dẫn khởi động và vận hành backend N4.2

**Phạm vi:** checkout `telecom-alert-correlation-n42-ingestion-normalization`, nhánh `feature/ingestion-normalization-integration`  
**Ngày đối chiếu code và cấu hình:** 15/12/2026  
**Môi trường áp dụng:** lab dùng dữ liệu giả lập. Các lệnh bên dưới giả định terminal PowerShell đang ở thư mục gốc của checkout.

## 1. Thành phần chạy và cách chọn cấu hình

Backend gồm PostgreSQL/TimescaleDB (`db`), FastAPI (`app`) và tiến trình tương quan (`rule-worker`). API nhận syslog UDP/REST/file, chuẩn hóa và ghi raw/event khi `N42_ENABLE_NORMALIZATION=true`. Rule worker đọc event đã commit, kiểm tra coverage của upstream, rồi ghi alert, evidence và checkpoint. API và rule worker có vòng đời riêng; API `GET /api/health` không chứng minh rule worker đang chạy.

| Cấu hình | Dùng khi nào | Đặc điểm cần nhớ |
| --- | --- | --- |
| `docker-compose.pipeline.yml` với project `n42-pipeline` | Lab tích hợp BE/FE, thử luồng raw → event → alert | DB/volume cô lập, nạp Storage v2 và migration stream trên **volume mới**. API bật normalization, alert/rule/raw read và SSE. `rule-worker` ở profile `rule`. |
| `docker-compose.yml` | Cụm lab/CI hiện hữu có external volume, Jenkins/Sonar | `app` ở profile `full`, rule worker ở profile `rule`. Compose này chỉ truyền DSN và cờ rule-read cho app; normalization mặc định **tắt** trong code. Không dùng profile `full` như bằng chứng pipeline đã bật. |
| Chạy Python trực tiếp | Phát triển một process trên máy cá nhân | Phải tự cung cấp DB schema, DSN, biến môi trường, source inventory và chạy rule worker riêng. |

Các lệnh trong phần 2–7 dùng cấu hình pipeline cô lập. Không chạy hai API/normalizer cùng `correlation_scope` trên một database; `NormalizationStore` dùng advisory lock để chặn owner thứ hai. Không chạy hai rule worker cùng scope; worker cũng có owner lock. Nếu cần đọc thiết kế hoặc API cho FE, xem [thiết kế backend](BACKEND_DESIGN_CURRENT.md) và [bàn giao FE](FE_BACKEND_HANDOFF.md).

## 2. Chuẩn bị trước khi bật lab pipeline

### 2.1 Công cụ và đầu vào

Máy chạy cần Docker Engine/Docker Compose, quyền build image, cổng host HTTP và UDP trống. `docker-compose.pipeline.yml` publish HTTP mặc định `127.0.0.1:18080` và UDP `127.0.0.1:15514/udp`; bên trong container app là 8080/TCP và 5514/UDP. DB pipeline không publish 5432 ra host. Nếu chạy FE bằng Vite, proxy `/api` phải trỏ tới `http://127.0.0.1:18080` (hoặc cổng HTTP đã đổi).

Tạo file `.env` không commit để Compose thay biến. Cần có ít nhất:

| Biến | Giá trị cần cung cấp | Lưu ý |
| --- | --- | --- |
| `N42_LAB_DB_PASSWORD` | Mật khẩu owner `n42_lab` | Dùng khi DB khởi tạo lần đầu. |
| `N42_LAB_APP_PASSWORD` | Mật khẩu role `n42_pipeline_app` | Role được tạo bởi `docker/init-app-role.sh` trên volume mới. |
| `N42_LAB_APP_DSN` | `postgresql://n42_pipeline_app:<APP_PASSWORD>@db:5432/n42_pipeline` | Đây là địa chỉ **trong mạng Compose**, không dùng `127.0.0.1` trong container. Ký tự đặc biệt ở mật khẩu trong URL cần percent-encode. |
| `N42_LAB_OPERATOR_TOKEN` | Token lab cho ACK/close alert | Không đưa vào Git, frontend bundle hoặc log. |
| `N42_LAB_SOURCE_INVENTORY` | Đường dẫn tuyệt đối trên host tới file JSON inventory được phép sử dụng | Compose mount file này read-only vào `/config/sources.json`; file phải tồn tại trước khi `up`. |
| `N42_LAB_HTTP_PORT`, `N42_LAB_UDP_PORT` | Mặc định 18080, 15514 | Chỉ cần đặt khi cổng mặc định bị chiếm. |

File inventory là JSON array. Khi dùng `NormalizationRuntime` với DB, `DeviceRegistryStore.seed_legacy()` đọc file này lúc khởi động để tạo các thiết bị **chưa tồn tại**; seed lặp lại không ghi đè các thay đổi trong registry. Mỗi entry cần `hostname`, `channel`, `source_ip`. Các trường thời gian và lớp interface ảnh hưởng khả năng rule chứng minh nguồn. Ví dụ cấu trúc cho **nguồn giả lập** (thay IP/tên/giờ xác minh bằng giá trị lab thật trước khi dùng):

```json
[
  {
    "hostname": "lab-router-01",
    "channel": "udp",
    "source_ip": "192.0.2.10",
    "timezone_name": "UTC",
    "reference_year": 2026,
    "clock_margin_ms": 500,
    "verified_until": "2030-01-01T00:00:00+00:00",
    "interface_layer": "physical"
  }
]
```

`192.0.2.10` là IP minh họa cho tài liệu; UDP allowlist chỉ nhận IP nguồn mà container thực sự nhìn thấy. Với Docker port forwarding/NAT, IP thấy trong container có thể khác IP cấu hình phía generator. Khi không có thiết bị phù hợp hoặc clock proof không đủ, raw/event vẫn có thể được ghi nhưng correlation/timer có thể chờ coverage. API device registry cho phép tạo/cập nhật thiết bị sau khởi động; inventory lúc start chỉ là seed ban đầu.

### 2.2 Kiểm tra cấu hình trước khi tạo container

```powershell
docker version
docker compose version
docker compose -p n42-pipeline -f docker-compose.pipeline.yml config -q
```

`config -q` kiểm tra cú pháp và phép nội suy biến bắt buộc mà không in ra DSN/token đã nội suy; nó không bảo đảm file bind mount trên host đã tồn tại. Không dùng `docker compose config` không có `-q` trong log chia sẻ, vì output có thể chứa bí mật. Kiểm tra file inventory có tồn tại và không dùng dữ liệu production; không đưa token/mật khẩu vào câu lệnh lưu trong lịch sử shell.

## 3. Khởi động lab pipeline lần đầu hoặc sau khi dừng

Chạy từ thư mục gốc checkout:

```powershell
docker compose -p n42-pipeline -f docker-compose.pipeline.yml up -d --build db
docker compose -p n42-pipeline -f docker-compose.pipeline.yml ps
```

Chờ `db` healthy trước khi bật API. Trên **volume pipeline trống**, Postgres entrypoint chạy các script đã mount theo thứ tự: Storage v2, guard/seed rule, evidence roles, index truy vấn, outbox event/alert stream, rồi role ứng dụng. Script trong `/docker-entrypoint-initdb.d` **không chạy lại** trên volume đã có dữ liệu. Nếu dùng volume cũ, phải kiểm tra schema đang có; không suy từ tên image/compose rằng các migration mới đã được áp.

Khi DB healthy:

```powershell
docker compose -p n42-pipeline -f docker-compose.pipeline.yml up -d --build app
docker compose -p n42-pipeline -f docker-compose.pipeline.yml ps
Invoke-RestMethod http://127.0.0.1:18080/api/health
Invoke-RestMethod http://127.0.0.1:18080/api/pipeline/health
```

Chỉ khi `/api/pipeline/health` cho `state=running` mới bật rule worker:

```powershell
docker compose -p n42-pipeline -f docker-compose.pipeline.yml --profile rule up -d --build rule-worker
docker compose -p n42-pipeline -f docker-compose.pipeline.yml --profile rule ps
docker compose -p n42-pipeline -f docker-compose.pipeline.yml --profile rule logs --tail=100 rule-worker
```

Lệnh `up` có thể khởi động lại service đã dừng; `--build` dựng lại image từ checkout hiện tại. Đây là quy trình khởi động, không phải lệnh áp migration lên volume đang dùng. Khi đổi code nhưng giữ DB, cần kiểm tra migration/contract tương ứng trước khi chạy worker mới.

## 4. Kiểm tra hệ thống đã sẵn sàng

### 4.1 Ba lớp health khác nhau

1. **API process:** `GET /api/health` trả `{"status":"UP","service":"n42-api","version":"0.1.0"}`. Endpoint này không truy vấn DB.
2. **Normalization:** `GET /api/pipeline/health` trả 200 khi `state=running`; nếu disabled/degraded/failed thì 503. Snapshot có `queue_depth`, `in_flight`, `recovery_complete`, `coverage_gap`, `coverage_state`, số raw/event đã xử lý và `last_error`.
3. **Rule worker:** lệnh `python -m app.workers.rule_health` trong container kiểm tra owner instance và heartbeat DB. `waiting_coverage` vẫn có thể là **healthy process**: worker đang chờ điều kiện an toàn, không có nghĩa đã sinh alert. Pipeline compose hiện không khai báo Docker healthcheck cho rule worker, nên dùng probe thủ công hoặc đọc heartbeat DB.

Kiểm tra worker thủ công, không in DSN:

```powershell
docker compose -p n42-pipeline -f docker-compose.pipeline.yml --profile rule exec -T rule-worker python -m app.workers.rule_health
```

Exit code 0 của probe nghĩa owner/heartbeat hợp lệ; output JSON có `state`, `reason`, `heartbeat_age_seconds`. Có thể đọc thêm log:

```powershell
docker compose -p n42-pipeline -f docker-compose.pipeline.yml logs --tail=100 app
docker compose -p n42-pipeline -f docker-compose.pipeline.yml --profile rule logs --tail=100 rule-worker
docker compose -p n42-pipeline -f docker-compose.pipeline.yml logs --tail=100 db
```

### 4.2 Xác nhận schema và tiến độ DB bằng truy vấn chỉ đọc

Các lệnh sau dùng role owner qua socket nội bộ container chỉ để `SELECT`; không thay đổi DB:

```powershell
docker compose -p n42-pipeline -f docker-compose.pipeline.yml exec -T db psql -U n42_lab -d n42_pipeline -c "SELECT to_regclass('public.events') AS events, to_regclass('public.raw_syslogs') AS raw_syslogs, to_regclass('public.alerts') AS alerts, to_regclass('public.event_stream_outbox') AS event_outbox, to_regclass('public.alert_stream_outbox') AS alert_outbox;"
docker compose -p n42-pipeline -f docker-compose.pipeline.yml exec -T db psql -U n42_lab -d n42_pipeline -c "SELECT hypertable_name FROM timescaledb_information.hypertables WHERE hypertable_name='events';"
docker compose -p n42-pipeline -f docker-compose.pipeline.yml exec -T db psql -U n42_lab -d n42_pipeline -c "SELECT component,correlation_scope,status,heartbeat_at,details->>'safe_received_through' AS safe_received_through,details->>'unresolved_gap' AS unresolved_gap,details->'worker' AS worker FROM pipeline_runtime_status ORDER BY component,correlation_scope;"
```

`to_regclass` trả `NULL` nếu bảng thiếu. Hai outbox phải có nếu bật stream theo pipeline compose. Hàng `normalizer` với `status=running`, heartbeat tươi và `unresolved_gap=false` là tín hiệu coverage; hàng `correlation` cho biết owner/worker. Quyết định timer còn phụ thuộc clock proof, raw backlog và receipt, nên không đánh giá chỉ từ một cột status.

### 4.3 Kiểm tra đường API cho FE

Sau khi app chạy, có thể gọi `/docs` hoặc `/openapi.json` qua cổng HTTP để xem route thực sự được đăng ký theo cờ runtime. Danh sách event cần query `from` và `to` ISO-8601 có timezone. Ví dụ chỉ đọc:

```powershell
$fromUtc = [uri]::EscapeDataString('2026-12-15T00:00:00Z')
$toUtc = [uri]::EscapeDataString('2026-12-15T23:59:59Z')
Invoke-RestMethod "http://127.0.0.1:18080/api/v1/events?from=$fromUtc&to=$toUtc&limit=10"
```

Kết quả `items=[]` có thể đơn giản là chưa có event trong khoảng thời gian. Đừng dùng lệnh ingest để thử trên DB dùng chung nếu chưa chuẩn bị kịch bản dữ liệu giả lập, vì nó tạo raw/event thật trong lab. Hướng dẫn hợp đồng route cho FE ở [FE_BACKEND_HANDOFF.md](FE_BACKEND_HANDOFF.md).

## 5. Vận hành thường ngày

### 5.1 Quan sát luồng và xác định tắc nghẽn

Quan sát theo thứ tự: UDP/REST có nhận → queue có tích tụ/drop → raw có commit → normalized có `success/partial/failed` → coverage an toàn → rule worker có lấy pending → alert xuất hiện. `GET /api/pipeline/health` cung cấp snapshot đầu vào; các truy vấn DB `SELECT count(*)` theo scope/status có thể xác nhận tầng lưu trữ khi cần:

```powershell
docker compose -p n42-pipeline -f docker-compose.pipeline.yml exec -T db psql -U n42_lab -d n42_pipeline -c "SELECT parse_status,count(*) FROM raw_syslogs WHERE correlation_scope='live' GROUP BY parse_status ORDER BY parse_status;"
docker compose -p n42-pipeline -f docker-compose.pipeline.yml exec -T db psql -U n42_lab -d n42_pipeline -c "SELECT correlation_status,count(*) FROM events WHERE correlation_scope='live' GROUP BY correlation_status ORDER BY correlation_status;"
docker compose -p n42-pipeline -f docker-compose.pipeline.yml exec -T db psql -U n42_lab -d n42_pipeline -c "SELECT signal_status,workflow_status,count(*) FROM alerts WHERE correlation_scope='live' GROUP BY signal_status,workflow_status ORDER BY signal_status,workflow_status;"
```

Truy vấn count toàn bảng có thể tốn chi phí khi lab đã có nhiều dữ liệu; dùng lọc khoảng thời gian và index nếu cần quan sát thường xuyên. `raw_syslogs.parse_status=failed` giữ lại raw để điều tra và có thể làm coverage không an toàn. Worker `waiting_coverage` là một trạng thái an toàn có chủ ý khi upstream chưa chứng minh đã xử lý hết prefix; không tự bật rule/timer bằng cách sửa status DB thủ công.

### 5.2 Thay đổi cấu hình và restart

Thay đổi biến môi trường trong `.env` hoặc Compose chỉ có hiệu lực sau khi container được recreate; API lắp route theo cờ lúc `create_app()`. Kiểm tra lại `docker compose ... config -q`, sau đó `up -d --build app` hoặc `up -d --build rule-worker` theo thành phần liên quan. Dừng nhận mới trước khi restart API nếu cần giảm mất item chỉ có trong RAM. `NormalizationRuntime` xử lý lại raw `pending` đã commit khi khởi động, nhưng item chưa được `append_raw` thì không thể phục hồi từ DB. `FileTailer` giữ offset trong RAM, nên restart sẽ theo `N42_FILE_TAILER_FROM_BEGINNING`, không có checkpoint file bền vững.

Không bật đồng thời `N42_ENABLE_NORMALIZATION=true` và `N42_ENABLE_BATCH_WRITER=true`: `app/main.py` từ chối startup. `N42_ENABLE_UDP_CONSUMER` là đường legacy, mặc định tắt; không bật cùng batch writer trên một UDP queue. BGP rule có handler trong code nhưng registry giữ trạng thái draft, chưa phải rule live để vận hành bằng việc đổi `enabled` trong DB.

### 5.3 Backup và thay đổi schema

Trước khi nâng code có thay đổi schema, kiểm tra DB đang dùng là `n42_pipeline` của project cô lập hay DB `n42` của Compose chính. Hai đường bootstrap không nạp cùng tập migration; không chạy một script chỉ vì tên file mới hơn. Trên volume đã có dữ liệu, entrypoint không áp lại SQL. Quy trình thay đổi schema phải có bản sao lưu, kiểm tra restore trên database riêng và kế hoạch dừng app/worker trước khi chạy migration. Hướng dẫn DB lab và ví dụ kiểm chứng/restore chi tiết nằm ở [N42-69_DB_LAB_RUNBOOK.md](N42-69_DB_LAB_RUNBOOK.md); runbook đó mô tả DB Compose chính nên phải đổi đúng project/database khi áp dụng cho pipeline cô lập.

Để tạo bản dump **không làm thay đổi DB** của pipeline cô lập, có thể ghi vào `/tmp` trong container DB rồi copy ra thư mục backup trên host. Dùng tên riêng mỗi lần và xác minh file đã copy trước khi thay schema:

```powershell
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$dump = "n42_pipeline_$stamp.dump"
New-Item -ItemType Directory -Force -Path .\data\backups | Out-Null
docker compose -p n42-pipeline -f docker-compose.pipeline.yml exec -T db pg_dump -U n42_lab -d n42_pipeline -Fc -f "/tmp/$dump"
if ($LASTEXITCODE -ne 0) { throw 'pg_dump failed' }
docker compose -p n42-pipeline -f docker-compose.pipeline.yml cp "db:/tmp/$dump" ".\data\backups\$dump"
if ($LASTEXITCODE -ne 0) { throw 'copy backup failed' }
Get-Item ".\data\backups\$dump" | Select-Object FullName,Length
```

File dump có thể chứa raw log và dữ liệu nhạy cảm, nên giữ trong vùng lưu trữ lab được phép và không commit. Lệnh trên chỉ tạo/copy bản sao lưu, không áp migration và không xác nhận khả năng restore; muốn coi là backup sẵn sàng cần thử restore trên DB riêng theo runbook DB.

### 5.4 Dừng có kiểm soát

Khi cần dừng toàn pipeline, dừng nguồn phát dữ liệu giả lập trước, rồi dừng worker, API và cuối cùng DB. Lệnh `stop` giữ container/volume và không xóa dữ liệu:

```powershell
docker compose -p n42-pipeline -f docker-compose.pipeline.yml --profile rule stop rule-worker
docker compose -p n42-pipeline -f docker-compose.pipeline.yml stop app
docker compose -p n42-pipeline -f docker-compose.pipeline.yml stop db
```

Worker nhận SIGTERM và có thời gian grace 45 giây trong pipeline compose; API có grace 20 giây. Sau khi dừng API, xem `shutdown_uncommitted` trong log/snapshot trước đó nếu có; số này báo item RAM có nguy cơ chưa bền vững. Khi khởi động lại, `load_pending` xử lý raw đã commit trước khi nhận queue mới. Không dùng `down -v`, `docker volume rm`, `TRUNCATE` hoặc reset DB như một bước vận hành thông thường: chúng xóa/biến đổi dữ liệu và cần một kế hoạch backup/restore riêng.

## 6. Xử lý sự cố theo triệu chứng

| Triệu chứng | Kiểm tra trước | Hướng xử lý dựa trên code/cấu hình |
| --- | --- | --- |
| `docker compose config -q` lỗi biến bắt buộc | `.env` có đủ `N42_LAB_*`, inventory path tồn tại | Bổ sung biến còn thiếu; không in giá trị secret trong log hỗ trợ. |
| DB lên nhưng thiếu bảng/outbox | `to_regclass`, log `db`, kiểm tra volume đã tồn tại | Init scripts chỉ chạy trên volume mới. Đối chiếu migration và backup, không xóa volume để “thử lại”. |
| App startup lỗi `N42_DATABASE_DSN is required` | DSN Compose của `app` và DB role | Dùng DSN host `db`/database `n42_pipeline`, xác minh role tạo thành công. |
| App startup lỗi hai writer cùng bật | `N42_ENABLE_NORMALIZATION`, `N42_ENABLE_BATCH_WRITER` | Chọn một chế độ; pipeline compose chuẩn dùng normalization=true/batch=false. |
| `/api/health` UP nhưng `/api/pipeline/health` 503 | `state`, `last_error`, `coverage_state` trong response; log app | Phân biệt disabled/degraded/failed. `degraded` có retry DB; `failed` cần xử lý lỗi đầu nguồn/DB rồi restart có kiểm soát. |
| UDP không thành event | Port mapping, IP nguồn thực tế, device allowlist, `udp_queue_full_drops`, `raw_committed` | Kiểm tra nguồn synthetic, queue, raw status. Datagram rỗng/bị từ chối/queue đầy sẽ không tạo raw. |
| Có raw nhưng không có event | `raw_syslogs.parse_status`, `parse_error`, log normalization | `pending` chờ/đang phục hồi; `failed` giữ raw và không tạo event; `partial` vẫn tạo event với diagnostics. |
| Có event nhưng worker `waiting_coverage` | Row `normalizer` trong `pipeline_runtime_status`, clock proof, backlog/gap | Sửa nguồn/clock/producer hoặc raw lỗi theo nguyên nhân; không ép cutoff/status. |
| Rule worker không start | `N42_COVERAGE_COMPONENT`, DSN, owner lock, registry validation trong log | Đảm bảo component `normalizer`, cùng scope, không có worker owner khác; không sửa rule revision đã công bố để vượt validation. |
| Có event nhưng không có alert | Worker có chạy không, event `correlation_status`, rule enabled, loại event, device/time/interface proof | Không phải mọi event đều tạo alert. LinkFlap cần đủ 5 chuyển trong 60 giây theo cấu hình seed và coverage an toàn. |
| FE thấy 404 ở raw/alert/stream/rule | `/openapi.json`, cờ `N42_ENABLE_*`, compose đang dùng | Route opt-in không được đăng ký nếu cờ tắt; pipeline compose bật sẵn một số cờ, compose chính thì không. |
| Stream trả 503/410 | Bảng outbox/counter có tồn tại, DSN, cursor đã hết hạn | 503 là store/schema/DSN; 410 là cursor cũ hơn retention, client cần resync snapshot. |

Cache registry thiết bị làm mới theo `N42_DEVICE_CACHE_REFRESH_SECONDS` (mặc định 5 giây). `N42_DEVICE_CACHE_MAX_STALE_SECONDS` (mặc định 30 giây) giới hạn tuổi snapshot được dùng để xác thực REST token và IP UDP. Nếu DB không refresh được quá giới hạn, cả hai kênh đều từ chối thiết bị theo snapshot cũ; `/api/pipeline/health` trả trạng thái `degraded`/503 và `device_registry.status=expired`. Khi DB phục hồi, snapshot mới được nạp và xác thực tiếp tục theo registry mới.
| FE gọi API sai cổng hoặc `/api/api` | Vite proxy và `VITE_API_BASE_URL` | Pipeline HTTP mặc định 18080. FE hiện có hai cách ghép base URL; xem tài liệu bàn giao FE. |

Khi ghi nhận lỗi để bàn giao, giữ lại thời điểm UTC, commit, compose file/project, service, cờ liên quan, HTTP status, `last_error`/`reason` và đoạn log đã loại dữ liệu nhạy cảm. Không cần gửi raw payload hoặc secret để mô tả lỗi health/cấu hình.

## 7. Cấu hình Compose chính và chạy Python trực tiếp

### 7.1 Compose chính

`docker-compose.yml` dùng các external volume `telecom-alert-correlation-n42_n42-db-data` và `n42-cicd_*`; nếu chúng chưa tồn tại, Compose sẽ báo lỗi. `.env.example` của repo là mẫu cho cấu hình này, với `POSTGRES_PASSWORD`, `N42_APP_PASSWORD` và `N42_API_DATABASE_DSN`. Để chỉ dựng DB + API mà không kéo Jenkins/Sonar, có thể chọn service rõ ràng:

```powershell
docker compose config -q
docker compose --profile full up -d --build db app
docker compose ps db app
Invoke-RestMethod http://127.0.0.1:8080/api/health
```

Ở Compose chính, `N42_ENABLE_NORMALIZATION` không được truyền cho `app`, nên mặc định `false`; `/api/pipeline/health` sẽ 503 `disabled`. Rule worker ở profile `rule` đòi `N42_RULE_DATABASE_DSN` và upstream coverage `normalizer`. Vì vậy chỉ bật `rule-worker` khi đã có một publisher coverage phù hợp trên **cùng DB/scope**. Stream migrations ngày 15/12 không có trong `docker/init-db.sql` của Compose chính; không bật stream chỉ bằng cách thêm cờ API mà chưa kiểm tra/migrate schema. Chi tiết DB lab hiện hữu ở [N42-69_DB_LAB_RUNBOOK.md](N42-69_DB_LAB_RUNBOOK.md).

### 7.2 Chạy Python trực tiếp để phát triển

Repo yêu cầu Python 3.12 theo Dockerfile và pin dependency ở `requirements.txt`. Tạo venv, cài thư viện, cấp biến môi trường cho process rồi chạy API; lệnh dưới chỉ minh họa cách chạy, giả định DB lab đã được chuẩn bị và biến DSN/inventory được cấp qua môi trường an toàn:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:N42_ENABLE_NORMALIZATION = 'true'
$env:N42_ENABLE_BATCH_WRITER = 'false'
$env:N42_COVERAGE_COMPONENT = 'normalizer'
# Cấp N42_DATABASE_DSN, N42_SOURCE_INVENTORY và các biến khác trong môi trường riêng.
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

Rule worker chạy trong **terminal/process khác** sau khi API và DB sẵn sàng: `.\.venv\Scripts\python.exe -m app.workers.correlation_poller`, với cùng `N42_DATABASE_DSN`, `N42_CORRELATION_SCOPE` và `N42_COVERAGE_COMPONENT=normalizer`. `N42_ENABLE_UDP_RECEIVER` mặc định `true` và bind UDP 5514 trên host; nếu chỉ cần thử HTTP và cổng đó đã dùng, đặt `N42_ENABLE_UDP_RECEIVER=false` trước khi khởi động. Đường host trong DSN khi chạy Python trực tiếp phải trỏ tới DB thật có thể truy cập từ host, không dùng hostname `db` của Compose nếu process không nằm trong mạng Docker.

## 8. Giới hạn của runbook và nguồn đối chiếu

Runbook này được kiểm tra bằng cách đọc `docker-compose.pipeline.yml`, `docker-compose.yml`, `Dockerfile`, `docker/init-db.sql`, `docker/init-app-role.sh`, `app/main.py`, `app/pipeline/runtime.py`, `app/workers/{correlation_poller,rule_health,recovery_timer}.py`, `app/api/{health,pipeline_health}.py` và runbook DB hiện có. Các lệnh ở đây **chưa được thực thi trong lượt viết tài liệu**; trạng thái container/DB thực tế cần kiểm tra tại môi trường vận hành. Cấu hình Compose và migration hiện tại chỉ dành cho lab, không là đặc tả triển khai production.
