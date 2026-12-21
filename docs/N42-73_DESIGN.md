# N42-73 – Thiết kế kiểm thử tích hợp đối soát sự kiện Cisco từ DB qua API đến UI

| Thông tin | Giá trị |
| --- | --- |
| Ticket | [N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73) |
| Ngày lập thiết kế | 18/12/2026 |
| Nhánh QA | `qa/N42-73-cisco-db-api-ui-validation` |
| Baseline Git đã kiểm tra | `58321465eb986bfeb77d41161282b2d5c9919073` |
| Chủ trì | Ngô Châu Kiệt – QA Lead |
| Phối hợp | Phạm Tấn Thành (BE2 – DB/API), Lê Khắc Huy (FE), Nguyễn Duy Minh (BE3 – severity) |
| Trạng thái hồ sơ | Thiết kế sẵn sàng thực hiện; chưa có kết quả chạy N42-73 trên bản dựng tích hợp |

## 1. Mục tiêu và phạm vi

Kiểm chứng hai sự kiện Cisco IOS XR do N42-35 đã ghi và đọc lại sau COMMIT được trả về chính xác bởi API lab và hiển thị nhất quán trên Dashboard. Đối soát ID, thiết bị, cổng, trạng thái UP/DOWN, timestamp, severity và thông điệp bằng cùng một cặp locator DB. Kiểm tra thêm phân trang, bộ lọc và trạng thái rỗng/lỗi để xác nhận tích hợp N42-67 và N42-34.

```mermaid
flowchart LR
    A[N42-35: hai event đã COMMIT] --> B[SQL đọc Storage v2]
    B --> C[HTTP API lab: list và detail]
    C --> D[Dashboard: API Lab]
    D --> E[Chi tiết hai sự kiện]
    B --> F[Đối chiếu expected/actual theo locator]
    C --> F
    E --> F
```

Phần UDP, parser, batch writer, kiểm tra restart và ràng buộc raw creator đã có hồ sơ nghiệm thu N42-35. Dùng kết quả đó làm đầu vào. Chỉ replay lại khi dữ liệu bàn giao đã mất hoặc khi cần một lượt demo mới được QA xác nhận. Phần tương quan cảnh báo thuộc các ticket riêng; N42-79 sẽ sử dụng kết quả của N42-73 cho smoke test demo.

## 2. Kiểm tra hoàn thành N42-35 và chọn dữ liệu bàn giao

### 2.1. Baseline Git và bằng chứng

Ngày 18/12, cây làm việc sạch và HEAD nhánh N42-73 trùng `origin/main` tại `5832146` (merge PR #59). Commit cuối nhánh `feature/N42-35-e2e-pipeline-tests` là `e54b826411f161d1f303b4ac2024d8f2529dfbb8`, đã nằm trong lịch sử HEAD. PR #57 hợp nhất bộ kiểm thử, PR #58 hợp nhất bản sửa UDP receiver, PR #59 bổ sung bằng chứng Windows sau merge.

| Bằng chứng đã ghi trong N42-35 | Kết quả |
| --- | --- |
| Linux, bộ test sau review | 6 passed, 1 warning (9.32s) |
| Windows Proactor sau merge PR #58, SHA `a7a4601` | 6 passed (10.09s) |
| Kiểm thử UDP receiver bổ sung cùng bản dựng | 44 passed (8.86s) |
| Storage v2 `commit_verify` | PASS; thiếu raw creator bị từ chối khi COMMIT, đọc lại không có event lỗi |
| Lượt bàn giao `live` trên SHA `968100b` | 2 gửi → 2 nhận → 2 parse → 2 raw → 2 event đã commit; API detail qua ASGI trả 200 cả hai |

Nguồn: [N42-35_VALIDATION.md](N42-35_VALIDATION.md), mục 10 và 13; [log bàn giao API](evidence/n42-35/api-live-handoff.txt); [log Windows](evidence/n42-35/pytest-windows-postmerge.txt); [PR #57](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/57), [PR #58](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/58), [PR #59](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/59).

Kết quả trên là bằng chứng đã lưu trong repo. N42-73 sẽ kiểm tra lại DB, endpoint HTTP và UI trên bản dựng mới; log ASGI của N42-35 là kết quả tham chiếu cho API detail.

### 2.2. Hai locator chính thức

DB `n42` trên instance lab QA đã chốt trong mục 10 của N42-35; PostgreSQL 16.15, TimescaleDB 2.31.0 tại lượt bàn giao. Scope `live`, manifest `N42-74-v1`, run `n42-35-live-review-b7068c7b00aa4b239a217836e3f04498`.

| Sample | Event ID | `received_at` UTC | `event_timestamp` UTC | Raw ID |
| --- | --- | --- | --- | --- |
| XR-001 (DOWN) | `8a52dc80-99f1-49d4-b218-bcf055bfe49b` | `2026-12-17T16:37:20.356451Z` | `2026-11-13T02:06:45.781000Z` | `c137e0dd-f0db-4d88-96a5-2b60865fdb94` |
| XR-002 (UP) | `e34a8c01-030e-4574-a977-efe984eae166` | `2026-12-17T16:37:20.356451Z` | `2026-11-13T02:06:45.832000Z` | `854d8e1d-6b52-4567-89a0-ae13add0f4fb` |

Cả hai có hostname và IP nguồn `127.0.0.1`, device_id `2d336a3f-5aa0-4af6-826f-d4444d556c61` (nguồn replay loopback). API Events hiện giới hạn `correlation_scope='live'`; các locator `replay:*` trong pytest N42-35 phục vụ kiểm chứng DB và sẽ không xuất hiện trong API danh sách live.

## 3. Hợp đồng thực thi và kỳ vọng

| Nội dung | Bản dựng Git `5832146` |
| --- | --- |
| Storage | `public.events`, PK `(id, received_at)`, raw tại `public.raw_syslogs.raw_payload` qua `creator_raw_id` |
| API list | `GET /api/v1/events?from=...&to=...&hostname=...&vendor=...&limit=...&cursor=...` |
| Thời gian lọc | Khoảng nửa mở `[from,to)` trên `effective_ts = COALESCE(event_time, received_at)` |
| Thứ tự | `effective_ts DESC, received_at DESC, id DESC` |
| API detail | `GET /api/v1/events/{id}?event_timestamp=...&received_at=...`; `event_timestamp` bắt buộc, `received_at` bổ sung định vị chính xác |
| Cursor | Token opaque trả về từ API, gắn với bộ lọc và ba thành phần keyset trên; `has_more`/`next_cursor` xác định trang cuối |
| Phạm vi nguồn | `live`; bộ lọc severity áp dụng cho giá trị Syslog từ PRI |
| FE | `VITE_USE_MOCK=false`, nguồn API Lab; bảng lấy từ list, modal chi tiết lấy EventView của dòng được chọn |

Nguồn mã: [events.py](../app/api/events.py), [event_read.py](../app/store/event_read.py), [event_contract.py](../app/schemas/event_contract.py), [migration Storage v2](../docker/migrations/20261201_n42_storage_v2_fresh.sql), [migration effective_ts](../docker/migrations/20261213_n42_67_events_query_index.sql), [alertService.ts](../frontend/src/services/alertService.ts), [DashboardOverviewPage.tsx](../frontend/src/pages/DashboardOverviewPage.tsx).

Bộ mẫu N42-75 có hợp đồng phân trang cũ theo `event_timestamp` và `id`. Tái sử dụng các ca trùng giờ, trang rỗng, lỗi; xác định thứ tự và token từ API Storage v2 đang chạy. FE hiện chỉ có kích thước trang 5/10/25/50; API cho phép `limit=1` để kiểm chứng hai locator thật qua hai trang.

### 3.1. Ma trận kỳ vọng hai mẫu

| Trường | XR-001 | XR-002 | Cách đối chiếu |
| --- | --- | --- | --- |
| `id`, `received_at` | Locator mục 2.2 | Locator mục 2.2 | DB → JSON → UUID/giờ nhận trong modal |
| `event_time` / `event_timestamp` | 13/11 02:06:45.781Z | 13/11 02:06:45.832Z | JSON UTC, bảng ICT 09:06:45, modal UTC |
| `time_status` / `timestamp_origin` | inferred / INFERRED | inferred / INFERRED | DB → API → modal |
| `hostname`, `source_ip` | 127.0.0.1 | 127.0.0.1 | So từng tầng, giữ đúng nguồn replay |
| `device_id` | ID mục 2.2 | ID mục 2.2 | DB; API/UI biểu diễn thiết bị bằng hostname và source_ip |
| `vendor`, `program` | cisco, ifmgr | cisco, ifmgr | DB → API → UI |
| `mnemonic`, `category` | PKT_INFRA-LINK-3-UPDOWN, link_status | Giống XR-001 | DB → API → modal |
| `interface` | TenGigE0/1/0/4 | TenGigE0/1/0/4 | DB JSONB → API → modal và thông điệp bảng |
| `state` | DOWN | UP | DB JSONB → API → modal và thông điệp bảng |
| `message` | Interface TenGigE0/1/0/4, changed state to Down | Interface TenGigE0/1/0/4, changed state to Up | DB → API → UI |
| `facility`, `severity` | NULL | NULL | JSON null; FE ánh xạ nội bộ -1, facility hiển thị — |
| `vendor_severity` | 3 | 3 | DB JSONB → API |
| `normalized_severity`, `severity_source`, `severity_conflict` | MAJOR, VENDOR, false | MAJOR, VENDOR, false | DB JSONB theo parser; ghi nhận riêng so với nhãn Syslog |
| `severity_label` | UNKNOWN | UNKNOWN | API và badge FE theo DTO hiện tại; xác nhận mapping nghiệp vụ với N42-26 |
| Raw mẫu | 123 byte, SHA-256 `9a465cc03693411f526940a367f9dd2aef07fc446a0980b925c751ec8afbab60` | 121 byte, SHA-256 `0d0b785e20e32640056f8d2aa6554f7cc4a806426c013da11b0af4818bfe8012` | SQL đọc raw và hash; EventView loại raw_payload |

Nhãn Syslog từ mức hãng 3 là Error theo quy ước N42-26; parser lưu `normalized_severity=MAJOR`, còn DTO hiện tại trả `UNKNOWN` khi `severity=null`. Ghi đủ ba giá trị trong kết quả. Nếu bản chạy đổi nhãn, đối chiếu SHA và quyết định mapping được BE3/BE2 xác nhận trước khi kết luận. [N42-26](https://nhutp2945-1793259952237.atlassian.net/browse/N42-26) · [N42-74 v2 §8.4](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277)

## 4. Quy trình thực hiện

### Bước 1. Ghi nhận môi trường và khởi động

1. Tại repo, ghi `git status --short --branch`, `git rev-parse HEAD`, SHA backend/FE thực tế, URL API lab, URL UI, thời gian UTC, phiên bản Python/Node. Nếu BE/FE chạy bản dựng khác HEAD, ghi SHA từng thành phần.
2. Dùng chính DB lab QA `n42` ở mục 10 của báo cáo N42-35. DSN được cấu hình theo thông tin lab đã cấp. Xác nhận quyền SELECT `events`, `raw_syslogs` và quyền đọc danh mục thiết bị nếu cần. Nếu dùng API triển khai sẵn, yêu cầu BE2 cung cấp URL và xác nhận kết nối cùng instance DB. Có thể chạy backend HTTP cục bộ với DB lab khi chưa có endpoint demo; ghi rõ mô hình triển khai.
3. Với backend cục bộ, mở PowerShell tại repo. Đặt `N42_DATABASE_DSN` bằng DSN đọc được cấp, giữ credential trong môi trường. Khởi động một app chỉ đọc phục vụ N42-73, tắt các tiến trình ingest để tránh phát sinh bản ghi ngoài lượt bàn giao.

```powershell
$env:N42_ENABLE_UDP_RECEIVER = 'false'
$env:N42_ENABLE_UDP_CONSUMER = 'false'
$env:N42_ENABLE_BATCH_WRITER = 'false'
$env:N42_ENABLE_FILE_TAILER = 'false'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

4. Mở PowerShell thứ hai tại `frontend`. Dùng phụ thuộc từ lockfile (`npm ci` nếu chưa cài). Cấu hình base URL `/api`, Vite proxy về backend thực tế và tắt mock. Với backend cục bộ ở trên:

```powershell
$env:VITE_USE_MOCK = 'false'
$env:VITE_API_BASE_URL = '/api'
$env:VITE_DEV_PROXY_TARGET = 'http://127.0.0.1:8000'
npm run dev
```

5. Kiểm tra `GET /api/health` và `/openapi.json` có route Events. Health 200 chỉ xác nhận tiến trình phản hồi. List/detail HTTP 200 trên hai locator sẽ xác nhận kết nối DB.

### Bước 2. Đọc DB độc lập bằng pgAdmin hoặc psql

Chạy các truy vấn SELECT dưới đây trên kết nối đọc lab. Lưu kết quả UTC và metadata schema. Đối chiếu bản dựng với `20261201_n42_storage_v2_fresh.sql` cùng migration effective_ts ngày 13/12. Nếu thiếu cột/migration, ghi BLOCKED và chuyển BE2 xác nhận trên DB lab. Không cần tái tạo volume cho bước đối soát.

```sql
SELECT current_database(), version(), pg_postmaster_start_time();
SELECT extversion FROM pg_extension WHERE extname = 'timescaledb';
SELECT pg_get_constraintdef(oid)
FROM pg_constraint WHERE conrelid = 'public.events'::regclass AND contype = 'p';
SELECT column_name, data_type, is_generated, generation_expression
FROM information_schema.columns
WHERE table_schema = 'public' AND table_name = 'events'
  AND column_name IN ('event_time', 'received_at', 'effective_ts');
```

```sql
SELECT e.id, e.received_at, e.event_time, e.effective_ts, e.time_status,
       e.correlation_scope, e.device_id, e.hostname, e.source_ip,
       e.vendor, e.program, e.mnemonic, e.category, e.message,
       e.attributes->>'interface_name' AS interface_name,
       e.attributes->>'interface_state' AS interface_state,
       e.attributes->>'interface' AS api_interface_source,
       e.attributes->>'state' AS api_state_source,
       e.facility, e.severity, e.attributes->>'vendor_severity' AS vendor_severity,
       e.attributes->>'normalized_severity' AS normalized_severity,
       e.attributes->>'severity_source' AS severity_source,
       e.attributes->>'severity_conflict' AS severity_conflict,
       e.attributes->>'severity_label' AS stored_severity_label,
       e.normalization_status, e.creator_raw_id,
       r.raw_id, r.parse_status, r.event_id, r.event_received_at,
       r.source_metadata->>'source_ip' AS raw_source_ip,
       octet_length(convert_to(r.raw_payload, 'UTF8')) AS raw_bytes,
       encode(sha256(convert_to(r.raw_payload, 'UTF8')), 'hex') AS raw_sha256
FROM public.events e
LEFT JOIN public.raw_syslogs r
  ON r.raw_id = e.creator_raw_id AND r.event_id = e.id
 AND r.event_received_at = e.received_at AND r.correlation_scope = e.correlation_scope
WHERE e.correlation_scope = 'live'
  AND (e.id, e.received_at) IN (
    ('8a52dc80-99f1-49d4-b218-bcf055bfe49b'::uuid, '2026-12-17T16:37:20.356451Z'::timestamptz),
    ('e34a8c01-030e-4574-a977-efe984eae166'::uuid, '2026-12-17T16:37:20.356451Z'::timestamptz)
  )
ORDER BY e.effective_ts DESC, e.received_at DESC, e.id DESC;
```

Expected: 2 dòng đúng locator, UP rồi DOWN, raw ID và hash khớp mục 2/3, liên kết raw không null, source_ip và timestamps chính xác. Nếu được cấp quyền, xác minh `devices.id` và hostname tương ứng. Lưu kết quả vào hồ sơ chạy. Đọc thêm tập đầy đủ dùng làm expected độc lập cho API list:

```sql
SELECT id, received_at, effective_ts, hostname, vendor, severity, message
FROM public.events
WHERE correlation_scope = 'live' AND hostname = '127.0.0.1' AND vendor = 'cisco'
  AND effective_ts >= '2026-11-13T02:06:45.780Z'::timestamptz
  AND effective_ts <  '2026-11-13T02:06:45.833Z'::timestamptz
ORDER BY effective_ts DESC, received_at DESC, id DESC;
```

Khoảng lọc bao hai timestamp nguồn thực; cùng mẫu có thể xuất hiện ở những lượt live khác. Vì vậy tổng danh sách phải bằng tập SQL cùng bộ lọc, còn hai locator bàn giao phải xuất hiện đúng một lần mỗi locator. Lưu snapshot trước và sau truy vấn nếu DB vẫn nhận log; nếu tập thay đổi, chọn cửa sổ ổn định hoặc chạy lại khi lab ổn định.

### Bước 3. Kiểm thử API HTTP thật

PowerShell, thay base URL bằng endpoint lab đã xác nhận. Ví dụ localhost của bước 1. Lưu request URL, status HTTP, response JSON và thời điểm gọi. Các lệnh dưới đây sử dụng `Invoke-WebRequest` để giữ status và nội dung.

```powershell
$api = 'http://127.0.0.1:8000/api'
$from = '2026-11-13T02:06:45.780Z'
$to = '2026-11-13T02:06:45.833Z'
$rec = '2026-12-17T16:37:20.356451Z'
$query = "from=$from&to=$to&hostname=127.0.0.1&vendor=cisco&limit=1"
$response = Invoke-WebRequest -Uri "$api/v1/events?$query"
$response.StatusCode
$page = $response.Content | ConvertFrom-Json
$page | ConvertTo-Json -Depth 10
```

Tại mỗi trang, so đủ trường với SQL. Khi `has_more=true`, gọi tiếp bằng `next_cursor` do API trả thực tế (URL encode token), giữ nguyên bộ lọc và limit. Dừng khi `has_more=false` và `next_cursor=null`. Kiểm tra không lặp/mất locator và thứ tự giống SQL. Nếu chỉ có hai dòng, trang 1 phải chứa XR-002, trang 2 XR-001. `total_matched` có thể null theo API hiện tại.

```powershell
while ($page.has_more) {
    if (-not $page.next_cursor) { throw 'Thieu next_cursor' }
    $cursor = [uri]::EscapeDataString($page.next_cursor)
    $response = Invoke-WebRequest -Uri "$api/v1/events?$query&cursor=$cursor"
    $response.StatusCode
    $page = $response.Content | ConvertFrom-Json
    $page | ConvertTo-Json -Depth 10
}
```

Gọi detail cho cả hai mẫu với đủ ba tham số định vị. So JSON list và detail theo từng locator và ma trận mục 3.1.

```powershell
$samples = @(
    @{ id = '8a52dc80-99f1-49d4-b218-bcf055bfe49b'; ts = '2026-11-13T02:06:45.781000Z' },
    @{ id = 'e34a8c01-030e-4574-a977-efe984eae166'; ts = '2026-11-13T02:06:45.832000Z' }
)
foreach ($sample in $samples) {
    $response = Invoke-WebRequest -Uri "$api/v1/events/$($sample.id)?event_timestamp=$($sample.ts)&received_at=$rec"
    $response.StatusCode
    $response.Content | ConvertFrom-Json | ConvertTo-Json -Depth 10
}
```

Kiểm thử bổ sung theo danh sách ca ở mục 5. Dùng response thật để kiểm tra `raw_payload` vắng mặt và null giữ nguyên. Với lỗi 422/404, ghi status và body từ Network hoặc client HTTP hỗ trợ lưu response lỗi.

### Bước 4. Kiểm thử UI qua API Lab

1. Mở Dashboard, chọn **API Lab**. DevTools → Network → Fetch/XHR, bật Preserve log, tải lại. Xác nhận request `/api/v1/events` HTTP 200, body chứa dữ liệu lab. Ghi URL/trạng thái và JSON response; xuất HAR đã loại thông tin xác thực nếu cần.
2. Mở bộ lọc nâng cao, nhập `from=2026-11-13T02:06:45Z` và `to=2026-11-13T02:06:46Z`, hostname `127.0.0.1`, vendor Cisco, severity Tất cả. Bấm Áp dụng bộ lọc. Các mốc giây bao phủ đủ hai timestamp phần nghìn giây. Lưu request thực tế; truy vấn lại SQL với đúng khoảng trên để đối chiếu toàn bộ tập UI. Mặc định 24h/7 ngày không bao phủ log nguồn tháng 11.
3. Kiểm tra hai dòng trong danh sách và tải trang tiếp nếu cần. So thiết bị, vendor, IP, program, thông điệp (chứa cổng và UP/DOWN), severity `UNKNOWN`. Bảng hiển thị thời gian ICT tới giây nên hai dòng có thể cùng `09:06:45`.
4. Click đúng dòng DOWN rồi UP, kiểm tra UUID, thời gian sự kiện/nhận UTC, cổng/trạng thái, mnemonic và nguồn thời gian INFERRED trong modal. UI hiện dùng `Date.toISOString()` độ chính xác mili giây; so `received_at` đầy đủ microsecond trên Network/DB, ảnh modal xác minh phần hiển thị tới millisecond. Theo mã HEAD, modal dùng dữ liệu của dòng list, vì vậy thu bằng chứng request list trong Network và kết quả detail HTTP riêng ở bước 3.
5. Lưu ảnh mỗi modal cùng bảng và bằng chứng request/response list. Nếu nhiều dòng cùng thông điệp, dùng UUID của modal và giá trị `received_at` trong JSON để xác định đúng bản ghi. Raw gốc đã đối chiếu tại DB; API/UI không cung cấp raw qua EventView theo contract hiện tại.
6. Kiểm tra đổi bộ lọc, trang rỗng, reload và retry theo mục 5; không chuyển sang dữ liệu mẫu để kết luận cho ca API Lab.

## 5. Danh sách ca kiểm thử và tiêu chí nghiệm thu

| ID | Ca kiểm thử | Expected | Minh chứng |
| --- | --- | --- | --- |
| TC-73-01 | DB schema và hai committed locator | Storage v2, đúng 2 locator `live`, raw/hash và các trường khớp | SQL metadata, kết quả truy vấn |
| TC-73-02 | API list theo bộ lọc thời gian nguồn | 200; đủ hai locator trong tập SQL; đúng thứ tự và DTO | URL, response JSON, bảng so sánh |
| TC-73-03 | API detail cho XR-001 và XR-002 | 200 cả hai; đúng ID, thời gian, trường chuẩn hóa; list/detail khớp | 2 response JSON |
| TC-73-04 | UI danh sách và modal cả hai mẫu | Hai locator tương ứng trên UI, đúng hostname, cổng/trạng thái, severity, nội dung | Network HTTP 200, ảnh bảng, ảnh từng modal |
| TC-73-05 | Severity thiếu PRI | DB/API giữ null, vendor_severity=3, API/UI nhãn theo DTO và mapping được xác nhận | SQL, JSON, ảnh badge |
| TC-73-06 | API phân trang `limit=1` qua hai mẫu | Đúng thứ tự SQL; không lặp/mất locator dù cùng received_at; trang cuối token null | Từng response và chuỗi locator |
| TC-73-07 | Tie-breaker trùng effective_ts | Với dữ liệu biên đã có hoặc DB test cô lập, thứ tự `(effective_ts,received_at,id)` DESC ổn định qua ranh giới trang | SQL expected, response từng trang; tham khảo N42-75 |
| TC-73-08 | Bộ lọc rỗng và severity=3 | Hostname xác định chưa có bản ghi trả 200, items=[]; severity=3 loại hai mẫu thiếu PRI | JSON và UI empty state, ảnh bộ lọc |
| TC-73-09 | Cursor sai/cursor từ bộ lọc khác, from>to, detail sai received_at | 422 INVALID_CURSOR, 422 CURSOR_FILTER_MISMATCH, 422 với khoảng đảo, 404 EVENT_NOT_FOUND | Request/status/body |
| TC-73-10 | UI phân trang, đổi bộ lọc nhanh và tải lại | Chọn page size 5 nếu tập lab đủ dòng, chuyển trang/lùi trang đúng, reset cursor khi đổi filter, phản hồi cũ không ghi đè | Network, ảnh trước/sau |
| TC-73-11 | UI lỗi API và retry | Dùng DevTools request blocking tại trình duyệt test hoặc endpoint test riêng; lỗi hiển thị, bỏ block và retry giữ filter, tải lại đúng DB | Network lỗi và request thành công, ảnh hai trạng thái |
| TC-73-12 | Định vị mơ hồ (ca bổ sung) | DB test cô lập có cùng ID/event_timestamp khác received_at: detail thiếu received_at → 409 AMBIGUOUS_EVENT_LOCATOR, đủ received_at → đúng dòng | SQL/response hoặc test tích hợp hiện hữu |

TC-73-01 đến TC-73-06 là nhóm nghiệm thu chính theo acceptance criteria ticket. TC-73-07 đến TC-73-12 kiểm tra các rủi ro tích hợp đã nêu trong N42-67/N42-34/N42-75. Nếu tập live chỉ có hai mẫu, API `limit=1` đã xác nhận phân trang thật của hai mẫu; dùng tập lớn hơn được BE2 xác nhận hoặc DB cô lập cho ca UI nhiều trang và tie-breaker. Không tạo thêm bản ghi trên DB dùng chung để giả lập trường hợp lỗi. Dữ liệu fixture N42-75 có thể chạy độc lập để kiểm tra UI, ghi nguồn dữ liệu khi báo cáo.

## 6. Thiết kế tự động hóa và hồ sơ đầu ra

Ưu tiên chạy thủ công một lượt đầy đủ để xác nhận môi trường và hợp đồng; sau đó tự động hóa phần DB/API để tái kiểm thử N42-79. Tận dụng `tests/test_events_query_api.py`, `tests/test_events_query_timescaledb_integration.py` và cấu trúc log đối chiếu từ `tests/test_n42_35_udp_to_db.py`. Test TimescaleDB tích hợp có thao tác tạo dữ liệu, chỉ chạy trên DB test riêng hoặc instance test sinh tạm. Ca đối soát locator live dùng quyền đọc độc lập và HTTP thật.

Phương án triển khai khi thực hiện ticket:

- `tests/test_n42_73_cisco_db_api.py` (dự kiến) đọc DB theo cặp locator mục 2, gọi list/detail HTTP qua cấu hình `N42_73_API_BASE_URL`, kiểm tra trường nullable, cursor và tập locator, in expected/actual theo từng mẫu. DSN đọc riêng từ cấu hình môi trường; thiếu DSN/URL phải ghi skipped hoặc BLOCKED khi lập hồ sơ.
- Kiểm tra UI thủ công qua DevTools trên bản dựng thực tế. Repo FE hiện có `npm run lint`, `npm run build`; sử dụng thêm kết quả này khi cần xác nhận bản dựng. Không cần thêm framework trình duyệt vào phạm vi ticket hiện tại.
- `docs/N42-73_VALIDATION.md` (dự kiến) tập hợp metadata môi trường và kết quả sau chạy.
- `docs/evidence/n42-73/<run-id>/` (dự kiến) chứa log đã loại credential, kết quả SQL, JSON API, ảnh bảng và modal, bằng chứng Network/HAR hoặc ảnh request/response. Chỉ lưu artifact lab đã kiểm tra phù hợp để chia sẻ.

Mỗi lần chạy có mã `n42-73-<UTC timestamp>`, SHA BE/FE, manifest, run bàn giao N42-35, DB/schema, URL API/UI, giờ bắt đầu/kết thúc UTC và người chạy. Mẫu bảng đối soát lập đầy đủ theo từng trường trong mục 3.1:

| Sample / locator | Trường | Expected | DB actual | API list actual | API detail actual | UI actual | Kết luận / evidence |
| --- | --- | --- | --- | --- | --- | --- | --- |
| XR-001 | state | DOWN | Chưa chạy | Chưa chạy | Chưa chạy | Chưa chạy | Chờ chạy |
| XR-002 | state | UP | Chưa chạy | Chưa chạy | Chưa chạy | Chưa chạy | Chờ chạy |
| XR-001, XR-002 (ghi riêng khi chạy) | severity_label | UNKNOWN theo DTO | Kiểm tra attributes | Chưa chạy | Chưa chạy | Chưa chạy | Chờ chạy |

Khi có sai lệch, đính kèm giá trị thực tế, locator, SHA, bước tái hiện và bằng chứng của tầng phát sinh sai lệch. Các trường chỉ tồn tại ở DB hoặc DTO được đánh dấu theo phạm vi hợp đồng, ví dụ raw hash thuộc DB, `device_id` đối chiếu danh mục thiết bị. Không đánh đồng thiếu cột hiển thị với mất dữ liệu API; ghi đúng trường nào UI cung cấp bằng bảng hoặc modal.

## 7. Điều kiện xử lý phụ thuộc và bàn giao

| Tình huống | Người phối hợp | Điều kiện chạy lại |
| --- | --- | --- |
| Hai locator live không còn trong DB hoặc sai instance | QA/Thành | Xác nhận instance; nếu mất dữ liệu, QA chạy lại đúng manifest trong scope live và cập nhật đồng bộ các locator, giờ nguồn/nhận, raw ID, SHA và run ID |
| DB thiếu effective_ts hoặc schema khác | Thành | Xác nhận migration đã áp dụng đúng trên DB đích |
| API 503, thiếu quyền đọc, 404 sai locator | Thành | API trỏ đúng instance, kết nối đọc và detail được xác nhận |
| API đúng nhưng UI sai hoặc dùng mock | Huy | FE đã sửa, cấu hình API Lab và request mạng thật xác nhận được |
| Severity khác kỳ vọng | Minh/Thành/Huy | Mapping/DTO và SHA được xác nhận; chạy lại mẫu thiếu PRI |

Checklist hoàn thành:

- [ ] Xác nhận đúng phiên bản lab, hai event `live` và raw từ N42-35.
- [ ] Đối chiếu toàn bộ dữ liệu hai mẫu qua DB, API list/detail và UI.
- [ ] Ghi kết quả phân trang, các ca biên đã thực hiện và bằng chứng Network xác nhận API Lab.
- [ ] Ghi expected/actual, SHA, version schema/DTO, môi trường và link evidence. Với ca BLOCKED, ghi lý do, người phụ trách và điều kiện chạy lại.
- [ ] Gửi hồ sơ N42-73 cho BE2/FE/TL review; QA kết luận theo bằng chứng đã chạy và bàn giao cho [N42-79](https://nhutp2945-1793259952237.atlassian.net/browse/N42-79).

## 8. Tài liệu tham chiếu

- [N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73), [N42-35](https://nhutp2945-1793259952237.atlassian.net/browse/N42-35), [N42-67](https://nhutp2945-1793259952237.atlassian.net/browse/N42-67), [N42-34](https://nhutp2945-1793259952237.atlassian.net/browse/N42-34), [N42-62](https://nhutp2945-1793259952237.atlassian.net/browse/N42-62).
- [N42-35 thiết kế](N42-35_DESIGN.md), [N42-35 báo cáo và bàn giao](N42-35_VALIDATION.md), [bằng chứng API live](evidence/n42-35/api-live-handoff.txt), [N42-67 bàn giao API](evidence/N42-67/PERFORMANCE_AND_HANDOFF.md).
- [Đặc tả API Confluence](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/3408022), [Thiết kế DB Confluence](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/5308557), [N42-74 v2](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277), [N42-70 v3](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/18186244).
- [N42-62_DESIGN.md](N42-62_DESIGN.md), [OpenAPI v1](openapi-v1.yaml), [N42-75 fixture expected](../frontend/src/fixtures/n42-62/EXPECTED.md), [N42-26 severity](https://nhutp2945-1793259952237.atlassian.net/browse/N42-26).
