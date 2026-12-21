# N42-73 – Biên bản kiểm thử và bàn giao kết quả đối soát Cisco DB → API → UI

| Thông tin | Giá trị |
| --- | --- |
| Ticket | [N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73) |
| Ngày thực hiện | 19/12/2026; nghiệm thu cuối ngày 21/12/2026 |
| Chủ trì kiểm thử | Ngô Châu Kiệt – QA Lead |
| Phối hợp | Phạm Tấn Thành (BE2), Lê Khắc Huy (FE), Nguyễn Duy Minh (BE3 – severity) |
| Nhánh | `qa/N42-73-cisco-db-api-ui-validation` |
| SHA bản dựng đối chiếu | Kiểm thử ban đầu: `58321465eb986bfeb77d41161282b2d5c9919073`; demo cuối FE/BE: `f751fe8a00cf93cf818adc39cc3a584d23ce6194` |
| Hồ sơ thiết kế | [N42-73_DESIGN.md](N42-73_DESIGN.md) |
| Đầu vào | [N42-35_VALIDATION.md, mục 10](N42-35_VALIDATION.md#10-gói-bằng-chứng-bàn-giao-n42-73-trên-scope-live) |
| Trạng thái | TL chấp nhận phần kiểm thử và hồ sơ PR #62. Nghiệm thu demo cuối 21/12/2026 PASS 2/2 locator; Jira N42-73 Done, đã bàn giao bằng chứng cho N42-79. Xem mục 18. Hồ sơ nghiệm thu cuối đang chờ PR bổ sung tài liệu và minh chứng. |

**Lưu trữ minh chứng:** ảnh UI, modal và DevTools được đóng gói trong ZIP riêng `N42-73-UI-EVIDENCE-20261219.zip`. [Tải ZIP minh chứng trên Google Drive](https://drive.google.com/file/d/19pkJS4MSbpuh8z1nJpldAIutH3bFomd_/view?usp=sharing). QA đã tải lại từ Drive và xác nhận đủ 24 ảnh, kích thước và SHA-256 khớp bản ZIP local. [Danh mục ảnh, cấu trúc ZIP và SHA-256](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive). Các kết quả SQL, JSON HTTP/Network và log pytest được lưu trong repository để đối chiếu trực tiếp.

## 1. Phạm vi và kết quả đợt kiểm thử ngày 19/12/2026

QA sử dụng hai bản ghi Cisco IOS XR UP/DOWN thuộc scope `live` được bàn giao từ N42-35. Kết quả SQL, HTTP list/detail và giao diện trên máy QA xác nhận hai sự kiện cùng locator, đúng thiết bị, cổng, trạng thái, thời gian nguồn và nhãn severity theo DTO. API phân trang `limit=1` trả đủ hai sự kiện, đúng thứ tự và kết thúc trang bằng `next_cursor=null`.

Trong quá trình thực hiện, phát hiện hai lỗi tích hợp Frontend. Bộ lọc Cisco gửi giá trị vendor khác chữ hoa/thường so với dữ liệu DB. Request thống kê sử dụng hai tiền tố `/api`. Hai lỗi được ghi nhận tại mục 7 để bàn giao cho FE xử lý và QA kiểm thử lại. Chưa kết luận nghiệm thu toàn bộ ticket.

Ca Agent tiếp tục trên cùng SHA với mã lượt `n42-73-20261219T043644Z`. Đã thu bằng chứng trực tiếp, chạy 9 ca DB/API HTTP thật và 15 ca hồi quy N42-67 đều PASS. Tệp bằng chứng đầy đủ được liệt kê tại [Danh mục evidence](evidence/n42-73/n42-73-20261219T043644Z/README.md). Hai ca TimescaleDB cần dữ liệu cô lập vẫn BLOCKED do Docker Engine chưa sẵn sàng. Xem checklist riêng của ca ở mục 11.

## 2. Môi trường thực thi

| Thành phần | Cấu hình và bằng chứng |
| --- | --- |
| Máy QA | Windows, PowerShell, trình duyệt Cốc Cốc |
| Python / Node.js / npm | `3.12.10` / `26.15.1` / `11.13.0` |
| Database | Lab QA `192.168.79.130:5432/n42`, PostgreSQL 16.15, TimescaleDB 2.31.0 |
| Quyền đọc | `n42_vscode_kiet`, kết nối đọc độc lập; truy vấn kiểm chứng trong transaction read-only |
| Schema | Storage v2, `events` có PK `(id, received_at)`; `event_time`, `received_at` kiểu timestamptz; `effective_ts` là cột sinh tự động |
| Backend | FastAPI / Uvicorn tại `http://127.0.0.1:8000` |
| Frontend | Vite tại `http://localhost:5173`, chế độ API Lab, `VITE_USE_MOCK=false`, `VITE_API_BASE_URL=/api`, `VITE_DEV_PROXY_TARGET=http://127.0.0.1:8000` |
| Manifest | `N42-74-v1`; [hồ sơ N42-74 v2](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277) |
| Run nguồn N42-35 | `n42-35-live-review-b7068c7b00aa4b239a217836e3f04498` |
| Run Agent bổ sung | `n42-73-20261219T043644Z`; Backend `http://127.0.0.1:18000`, Vite `http://127.0.0.1:18173`; cùng DB, SHA, `--lifespan off` và nguồn API Lab |
| Trình duyệt kiểm thử bổ sung | Chrome headless, phiên trình duyệt/profile QA riêng, ảnh và Network thu trực tiếp bằng DevTools Protocol |

Đã cài thư viện Frontend bằng `npm.cmd ci` (248 packages). NPM báo 11 vulnerabilities (9 moderate, 2 critical); chưa thực hiện thay đổi phiên bản thư viện. Kết quả kiểm thử ghi theo checkout trên.

Lần khởi động Backend đầu tiên kết nối được PostgreSQL nhưng thất bại tại `bootstrap_default_rules()` với `psycopg2.errors.InsufficientPrivilege: permission denied for table rules`. API phục vụ đợt đối soát được khởi động lại bằng lệnh sau để bỏ qua quá trình khởi tạo rules và pipeline ingest:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --lifespan off
```

`GET /docs` và `GET /openapi.json` trả HTTP 200. API Events kết nối DB trên từng request. Cách khởi động này phục vụ kiểm thử đọc N42-73; việc xác nhận vòng đời khởi động đầy đủ và quyền truy cập rules cần phối hợp BE2 nếu sử dụng cho smoke test end-to-end N42-79.

## 3. Kết quả kiểm thử Database (TC-73-01)

QA đã truy vấn độc lập hai sự kiện cùng dữ liệu raw creator. Metadata schema được xác nhận lại trong ngày; lượt đọc bổ sung lúc `2026-12-19T04:24:14.723372Z` trả đúng hai bản ghi. Lệnh truy vấn chính đã chạy (tham số UUID được trình bày trực tiếp để tái lập):

```sql
SELECT e.id, e.received_at, e.event_time, e.effective_ts,
       e.time_status, e.correlation_scope, e.device_id, e.hostname,
       e.source_ip, e.vendor, e.program, e.mnemonic, e.category, e.message,
       e.attributes->>'interface' AS interface,
       e.attributes->>'state' AS state,
       e.facility, e.severity,
       e.attributes->>'vendor_severity' AS vendor_severity,
       e.attributes->>'normalized_severity' AS normalized_severity,
       e.attributes->>'severity_source' AS severity_source,
       e.attributes->>'severity_conflict' AS severity_conflict,
       e.normalization_status, e.creator_raw_id, r.raw_id, r.parse_status,
       r.event_id, r.event_received_at,
       octet_length(convert_to(r.raw_payload, 'UTF8')) AS raw_bytes,
       encode(sha256(convert_to(r.raw_payload, 'UTF8')), 'hex') AS raw_sha256
FROM public.events e
JOIN public.raw_syslogs r ON r.raw_id = e.creator_raw_id
 AND r.event_id = e.id AND r.event_received_at = e.received_at
 AND r.correlation_scope = e.correlation_scope
WHERE e.correlation_scope = 'live'
 AND e.id IN ('e34a8c01-030e-4574-a977-efe984eae166',
              '8a52dc80-99f1-49d4-b218-bcf055bfe49b')
ORDER BY e.effective_ts DESC, e.received_at DESC, e.id DESC;
```

### 3.1. Locator và tính toàn vẹn raw

| Thuộc tính | XR-001 (DOWN) | XR-002 (UP) |
| --- | --- | --- |
| Event ID | `8a52dc80-99f1-49d4-b218-bcf055bfe49b` | `e34a8c01-030e-4574-a977-efe984eae166` |
| `received_at` UTC | `2026-12-17T16:37:20.356451Z` | `2026-12-17T16:37:20.356451Z` |
| `event_time` / `effective_ts` UTC | `2026-11-13T02:06:45.781000Z` | `2026-11-13T02:06:45.832000Z` |
| Raw ID / creator raw ID | `c137e0dd-f0db-4d88-96a5-2b60865fdb94` | `854d8e1d-6b52-4567-89a0-ae13add0f4fb` |
| Raw bytes | 123 | 121 |
| Raw SHA-256 | `9a465cc03693411f526940a367f9dd2aef07fc446a0980b925c751ec8afbab60` | `0d0b785e20e32640056f8d2aa6554f7cc4a806426c013da11b0af4818bfe8012` |
| Raw `parse_status` / event `normalization_status` | `success` / `success` | `success` / `success` |
| Đối chiếu manifest và locator bàn giao | PASS | PASS |

Cả hai raw liên kết đúng ID event và `event_received_at` theo FK. Hai hash được tính từ raw trong DB khớp manifest. Thứ tự SQL là XR-002 rồi XR-001.

Minh chứng đọc độc lập ở ca Agent lưu tại [database.json](evidence/n42-73/n42-73-20261219T043644Z/database.json), gồm câu lệnh SQL, metadata, tham số locator, kết quả hai dòng và SHA-256.

## 4. Kết quả HTTP API (TC-73-02, 03, 05, 06)

### 4.1. Request thực tế từ trình duyệt

Minh chứng DevTools Network do QA cung cấp lúc 11:10:56 ICT ngày 19/12/2026:

```http
GET http://localhost:5173/api/v1/events?from=2026-11-13T02:06:45.000Z&to=2026-11-13T02:06:46.000Z&limit=5&hostname=127.0.0.1
HTTP/1.1 200 OK
content-type: application/json
content-length: 1102
date: Sat, 19 Dec 2026 04:10:56 GMT
server: uvicorn
```

Call stack gồm `alertService.ts:225`, `useAlertEvents.ts:147` và `useAlertEvents.ts:187`. Frontend gọi qua Vite proxy tới Backend thật. Request sử dụng vendor Tất cả sau khi phát hiện lỗi lọc Cisco tại mục 7.1. Response do QA cung cấp:

```json
{
  "items": [
    {
      "id": "e34a8c01-030e-4574-a977-efe984eae166",
      "event_timestamp": "2026-11-13T02:06:45.832000Z",
      "received_at": "2026-12-17T16:37:20.356451Z",
      "source_ip": "127.0.0.1",
      "hostname": "127.0.0.1",
      "facility": null,
      "severity": null,
      "vendor_severity": 3,
      "timestamp_origin": "INFERRED",
      "interface": "TenGigE0/1/0/4",
      "state": "UP",
      "severity_label": "UNKNOWN",
      "vendor": "cisco",
      "program": "ifmgr",
      "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
      "category": "link_status",
      "message": "Interface TenGigE0/1/0/4, changed state to Up",
      "parse_status": "parsed"
    },
    {
      "id": "8a52dc80-99f1-49d4-b218-bcf055bfe49b",
      "event_timestamp": "2026-11-13T02:06:45.781000Z",
      "received_at": "2026-12-17T16:37:20.356451Z",
      "source_ip": "127.0.0.1",
      "hostname": "127.0.0.1",
      "facility": null,
      "severity": null,
      "vendor_severity": 3,
      "timestamp_origin": "INFERRED",
      "interface": "TenGigE0/1/0/4",
      "state": "DOWN",
      "severity_label": "UNKNOWN",
      "vendor": "cisco",
      "program": "ifmgr",
      "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
      "category": "link_status",
      "message": "Interface TenGigE0/1/0/4, changed state to Down",
      "parse_status": "parsed"
    }
  ],
  "next_cursor": null,
  "has_more": false,
  "total_matched": null
}
```

### 4.2. API detail

Đã gọi trực tiếp hai endpoint trên `http://127.0.0.1:8000` với đủ tham số định vị. Cả hai trả HTTP 200 và EventView tương ứng giống object trong response list tại mục 4.1.

| Mẫu | Request path và query | Kết quả |
| --- | --- | --- |
| XR-001 | `/api/v1/events/8a52dc80-99f1-49d4-b218-bcf055bfe49b?event_timestamp=2026-11-13T02:06:45.781000Z&received_at=2026-12-17T16:37:20.356451Z` | 200, DOWN, locator khớp DB |
| XR-002 | `/api/v1/events/e34a8c01-030e-4574-a977-efe984eae166?event_timestamp=2026-11-13T02:06:45.832000Z&received_at=2026-12-17T16:37:20.356451Z` | 200, UP, locator khớp DB |

### 4.3. Phân trang và kiểm tra vendor

Đã gọi API qua `http://localhost:5173/api/v1/events` với `from=2026-11-13T02:06:45Z`, `to=2026-11-13T02:06:46Z`, hostname `127.0.0.1`, vendor `cisco` và `limit=1`. Trang 2 sử dụng nguyên token `next_cursor` của trang 1.

| Trang | Event ID thực tế | `has_more` | `next_cursor` |
| --- | --- | --- | --- |
| 1 | `e34a8c01-030e-4574-a977-efe984eae166` | true | Có token, gọi trang 2 thành công |
| 2 | `8a52dc80-99f1-49d4-b218-bcf055bfe49b` | false | null |

PASS phân trang hai locator có cùng `received_at`, không lặp/mất ID và thứ tự khớp SQL. Hai mẫu có `effective_ts` khác nhau; ca trùng `effective_ts` còn chờ chạy. Trong lượt thủ công ban đầu, token đầy đủ chưa được lưu. Lần thử thu lại response lúc lập biên bản không kết nối được Frontend tại localhost:5173; kết quả lần gọi thành công được ghi ở bảng trên.

Ca Agent bổ sung đã khởi động lại Backend tại cổng 18000 và lưu đầy đủ [response trang 1 kèm token](evidence/n42-73/n42-73-20261219T043644Z/api-page-1.json), [request sử dụng token và response trang 2](evidence/n42-73/n42-73-20261219T043644Z/api-page-2.json), [list](evidence/n42-73/n42-73-20261219T043644Z/api-list.json), [detail DOWN](evidence/n42-73/n42-73-20261219T043644Z/api-detail-XR-001.json) và [detail UP](evidence/n42-73/n42-73-20261219T043644Z/api-detail-XR-002.json). Kết quả chạy lại PASS theo test mới.

Kiểm tra trực tiếp cùng khoảng thời gian và hostname với `limit=5` cho kết quả `vendor=CISCO` → 0 bản ghi, `vendor=cisco` → 2 bản ghi, bỏ vendor → 2 bản ghi. Các bước được mô tả tại mục 7.1.

### 4.4. API biên trên DB live với quyền đọc

| Ca | Expected | Actual | Kết quả / minh chứng |
| --- | --- | --- | --- |
| Hostname không có bản ghi | 200, `items=[]`, `next_cursor=null`, `has_more=false` | Khớp | PASS – [response](evidence/n42-73/n42-73-20261219T043644Z/api-empty-host.json) |
| Severity `3` | Hai mẫu thiếu PRI bị loại | 200, items rỗng | PASS – [response](evidence/n42-73/n42-73-20261219T043644Z/api-severity-3.json) |
| Cursor sai | 422 INVALID_CURSOR | 422 INVALID_CURSOR | PASS – [response](evidence/n42-73/n42-73-20261219T043644Z/api-invalid-cursor.json) |
| Cursor cũ khi đổi hostname | 422 CURSOR_FILTER_MISMATCH | 422, đúng mã | PASS – [token nguồn](evidence/n42-73/n42-73-20261219T043644Z/api-cursor-source.json), [response](evidence/n42-73/n42-73-20261219T043644Z/api-cursor-mismatch.json) |
| Khoảng thời gian đảo chiều | 422 | 422 | PASS – [response](evidence/n42-73/n42-73-20261219T043644Z/api-reversed-time.json) |
| Detail với received_at không tồn tại | 404 EVENT_NOT_FOUND | 404, đúng mã | PASS – [response](evidence/n42-73/n42-73-20261219T043644Z/api-missing-locator.json) |
| Trùng `effective_ts` qua trang | Keyset ổn định trên DB thật | Store mô phỏng PASS; QA đã chạy DB TimescaleDB cô lập, Agent xác nhận lại thứ tự hai trang | PASS – [hồi quy mô phỏng](evidence/n42-73/n42-73-20261219T043644Z/pytest-regression-n42-67.txt), [API DB cô lập](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-readonly-api.json) |
| Trùng ID và event_timestamp, khác received_at | Thiếu received_at trả 409; đủ locator trả đúng event | DB TimescaleDB cô lập trả 409 khi mơ hồ và 200 đúng bản ghi UP khi đầy đủ locator | PASS – [API DB cô lập](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-readonly-api.json) |

Không có thao tác ghi DB `live` trong ca Agent. Docker Desktop được thử khởi động nhưng Docker Linux Engine vẫn không phản hồi. Tài khoản QA có `rolcreatedb=false`, `rolsuper=false`. Đã chạy test tích hợp N42-67 với `N42_DATABASE_DSN` bỏ trống để fixture chỉ được dùng container riêng; hai ca SKIPPED do không có Docker/DSN test. Điều kiện chạy lại là Docker Engine hoạt động hoặc BE2/QA cung cấp DB dành riêng cho việc tạo dữ liệu kiểm thử.

## 5. Bảng Expected/Actual luồng chính DB → API → UI

| Trường | Expected XR-001 / XR-002 | DB actual | API list/detail actual | UI actual | Kết luận |
| --- | --- | --- | --- | --- | --- |
| Event ID | Hai UUID tại mục 3.1 | Khớp | Khớp | Khớp từng modal | PASS |
| `received_at` | `2026-12-17T16:37:20.356451Z` | Khớp | Khớp đến micro giây | `2026-12-17T16:37:20.356Z` | PASS theo độ chính xác hiển thị |
| Thời gian nguồn | `.781000Z` / `.832000Z` tại 02:06:45 UTC | Khớp | Khớp | Bảng `09:06:45` ICT; modal `.781Z` / `.832Z` UTC | PASS |
| Nguồn thời gian | INFERRED | `inferred` | `INFERRED` | `INFERRED` | PASS |
| Hostname/IP nguồn | `127.0.0.1` | Khớp | Khớp | Khớp | PASS |
| Device ID | `2d336a3f-5aa0-4af6-826f-d4444d556c61` | Khớp cả hai | Thiết bị biểu diễn qua hostname/IP | Hostname/IP đúng | PASS theo phạm vi trường |
| Vendor / program | `cisco` / `ifmgr` | Khớp | Khớp | Khớp | PASS hiển thị |
| Mnemonic / category | `PKT_INFRA-LINK-3-UPDOWN` / `link_status` | Khớp | Khớp | Khớp modal | PASS |
| Interface / state | `TenGigE0/1/0/4`, DOWN / UP | Khớp | Khớp | Khớp modal và thông điệp bảng | PASS |
| Message | `Interface TenGigE0/1/0/4, changed state to Down` / `... to Up` | Khớp | Khớp | Khớp | PASS |
| Facility / severity | NULL / NULL vì mẫu thiếu PRI | NULL / NULL | null / null | Facility `—`, badge UNKNOWN | PASS |
| Vendor severity | 3 | 3 trong attributes | 3 | Badge hiển thị theo DTO | PASS theo phạm vi trường |
| Normalized severity / source / conflict | MAJOR / VENDOR / false | Khớp | API EventView hiện cung cấp nhãn `UNKNOWN` | `UNKNOWN` | PASS DTO hiện tại; theo dõi N42-26 |
| Raw payload và SHA-256 | 123 / 121 byte và hash manifest | Khớp bảng 3.1 | EventView loại raw payload | Raw hiển thị `—` | PASS theo hợp đồng |
| Thứ tự | UP trước DOWN | Khớp | Khớp | Khớp | PASS |

Severity nghiệp vụ do parser lưu là `MAJOR`, mức hãng là 3 và nhãn Syslog theo thiết kế N42-26 là Error. DTO bản dựng hiện tại trả `UNKNOWN` do thiếu PRI. Ghi nhận ba giá trị theo từng tầng đã kiểm tra; nhãn API/UI chính thức tiếp tục theo dõi tại [N42-26](https://nhutp2945-1793259952237.atlassian.net/browse/N42-26).

## 6. Kiểm thử giao diện và bằng chứng ảnh (TC-73-04)

QA sử dụng màn hình **Dòng thời gian**, nguồn **API Lab**, bộ lọc thời gian UTC `2026-11-13T02:06:45Z` đến `2026-11-13T02:06:46Z`, hostname `127.0.0.1`, vendor Tất cả, severity Tất cả.

| Minh chứng đã quan sát | Nội dung xác nhận | Tình trạng lưu |
| --- | --- | --- |
| Bảng Event Explorer | Hiển thị 2 bản ghi, UP trước DOWN, thời gian ICT, severity UNKNOWN, đúng thiết bị và interface | [Ảnh bảng](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-table.png`) |
| Modal XR-002 (UP) | UUID `e34a8c01-030e-4574-a977-efe984eae166`, giờ nguồn `.832Z`, giờ nhận `.356Z`, state UP, mnemonic/INFERRED | [Ảnh UP](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-modal-up.png`) |
| Modal XR-001 (DOWN) | UUID `8a52dc80-99f1-49d4-b218-bcf055bfe49b`, giờ nguồn `.781Z`, giờ nhận `.356Z`, state DOWN, mnemonic/INFERRED | [Ảnh DOWN](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-modal-down.png`) |
| DevTools Network / Initiator | Events 200, initiator `alertService.ts`; request thống kê 404 | [Ảnh DevTools](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-devtools-network.png`), [Network JSON](evidence/n42-73/n42-73-20261219T043644Z/ui-network.json) |
| Regression vendor | Cisco IOS-XE trả 0 bản ghi; vendor Tất cả trả đúng 2 | [Ảnh trước sửa](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-vendor-defect-before.png`) |

Ảnh trong bảng được thu mới trên Chrome ở ca Agent, cùng SHA và cùng locator. Ảnh gốc do QA gửi ở lượt thủ công trước đó chưa được xác nhận có file trên đĩa. Modal sử dụng EventView của dòng list; kết quả HTTP detail được kiểm chứng độc lập tại mục 4.2.

### 6.1. Kết quả kiểm thử UI bổ sung

| Cách thực hiện | Expected | Actual / kết luận |
| --- | --- | --- |
| API Lab, lọc thiết bị và khoảng UTC đã nêu | Hai bản ghi đúng thứ tự | PASS; [ảnh bảng](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-table.png`) |
| API Lab, đổi hostname không tồn tại rồi quay lại `127.0.0.1` | Empty state, sau đó đúng 2 bản ghi | PASS; [ảnh empty](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-empty-host.png`) |
| API Lab, tăng latency Network lên 600 ms, áp dụng hostname không tồn tại rồi nhanh chóng đổi lại `127.0.0.1` | Request mới quyết định bảng, request cũ không ghi đè | PASS; request cũ `net::ERR_ABORTED`, request mới 200 và 2 bản ghi, [trace](evidence/n42-73/n42-73-20261219T043644Z/ui-network.json), [ảnh](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-rapid-filter.png`) |
| API Lab, DevTools Protocol chặn request `/api/v1/events`, nhấn Tải lại, bỏ chặn và Retry | Hiện lỗi, giữ filter và nạp lại đúng 2 bản ghi | PASS; [ảnh lỗi](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-api-error.png`), [ảnh retry](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-api-retry.png`), [trace](evidence/n42-73/n42-73-20261219T043644Z/ui-network.json) |
| Dữ liệu mẫu, chọn trang 2, quay trang 1 rồi đổi hostname khi đang ở trang 2 | Thay dữ liệu, quay đúng trang, reset cursor về trang 1 | PASS với fixture; [ảnh trang 2](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-fixture-page-2.png`), [ảnh reset](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-fixture-cursor-reset.png`) |
| API Lab nhiều trang | Chuyển trang qua API, quay lại và reset cursor khi đổi filter | PASS trên DB test riêng 60 event. Duyệt 12 trang đúng toàn bộ locator SQL, quay trang 1, đổi bộ lọc reset cursor, trang cuối vô hiệu Trang sau. Minh chứng mục 17.1 |

Tổng hợp thao tác UI ở [ui-results.json](evidence/n42-73/n42-73-20261219T043644Z/ui-results.json). Không sử dụng kết quả fixture để kết luận UI API Lab nhiều trang đã đạt.

Ghi nhận thêm tại trạng thái lỗi Events: ảnh `ui-api-error.png` cho thấy nút nguồn vẫn chọn API Lab nhưng badge tiêu đề đổi thành “Dữ liệu mẫu” và KPI tổng sự kiện giữ giá trị 2 của snapshot trước. Bảng sự kiện đã chuyển sang thông báo lỗi; Network không ghi nhận lấy dữ liệu fixture. Sau Retry, badge trở lại API Lab và bảng hiển thị đúng hai sự kiện. Review lần 1 xác nhận đây là lỗi FE P2, được đưa vào mục 7.3. Chức năng báo lỗi và Retry vẫn PASS; trạng thái hiển thị trong lúc lỗi FAIL.

## 7. Lỗi phát hiện và đầu mối bàn giao

### 7.1. Lọc Vendor Cisco trả về sai kết quả

| Thông tin | Nội dung |
| --- | --- |
| Người phụ trách xử lý | Lê Khắc Huy (FE) |
| Ticket liên quan | [N42-34](https://nhutp2945-1793259952237.atlassian.net/browse/N42-34), [N42-28](https://nhutp2945-1793259952237.atlassian.net/browse/N42-28) |
| Bước tái hiện | Dòng thời gian → API Lab → khoảng UTC `2026-11-13T02:06:45Z`–`2026-11-13T02:06:46Z` → hostname `127.0.0.1` → Cisco IOS-XE → Áp dụng bộ lọc |
| Expected | Hiển thị đúng 2 sự kiện Cisco UP/DOWN |
| Actual | Hiển thị 0 bản ghi |
| Nguyên nhân đã xác minh | `AlertFilterPanel.tsx` chọn `value: 'CISCO'`; `alertService.ts` gửi `criteria.vendor` nguyên dạng, API so sánh `e.vendor = %s`, DB lưu `cisco` |
| Minh chứng độc lập | `vendor=CISCO` → 0; `vendor=cisco` → 2; bỏ vendor → 2 |
| Điều kiện retest | Chọn Cisco, kiểm tra request dùng giá trị vendor đúng hợp đồng và truy vấn cùng hai locator trả đủ hai bản ghi |
| Trạng thái | FAIL ở SHA nền `5832146`; retest PASS trên PR #60 tại `b88fbd2` (mục 15) |

Minh chứng trước sửa: [ảnh bộ lọc Cisco](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-vendor-defect-before.png`), [Network thực tế](evidence/n42-73/n42-73-20261219T043644Z/ui-network.json). Minh chứng sau sửa: [ảnh Cisco trả hai sự kiện](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-01-vendor.png`), [Network vendor=cisco, HTTP 200](evidence/n42-73/n42-73-pr60-retest-20261219T061502Z/retest-network.json).

### 7.2. API thống kê cảnh báo trả HTTP 404

| Thông tin | Nội dung |
| --- | --- |
| Người phụ trách xử lý | Lê Khắc Huy (FE) |
| Ticket liên quan | [N42-41](https://nhutp2945-1793259952237.atlassian.net/browse/N42-41), [N42-39](https://nhutp2945-1793259952237.atlassian.net/browse/N42-39) |
| Bước tái hiện | Dòng thời gian → API Lab → DevTools Network → kiểm tra request của `statisticsApi.ts` |
| Expected | `GET /api/v1/statistics/events` trả 200 và biểu đồ nhận được dữ liệu |
| Actual | `GET /api/api/v1/statistics/events` trả 404 |
| Nguyên nhân đã xác minh | `frontend/src/api/statisticsApi.ts` nối `VITE_API_BASE_URL=/api` với `/api/v1/statistics/events` |
| Minh chứng độc lập | Qua proxy, đường dẫn lặp `/api` trả 404, đường dẫn đúng trả 200; OpenAPI có route `/api/v1/statistics/events` |
| Điều kiện retest | Request thống kê trên API Lab đúng đường dẫn, HTTP 200, kiểm tra hiển thị biểu đồ |
| Trạng thái | FAIL ở SHA nền `5832146`; retest PASS trên PR #60 tại `b88fbd2` (mục 15) |

Minh chứng trước sửa: [ảnh UI có lỗi biểu đồ thống kê](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-table.png`), [Network](evidence/n42-73/n42-73-20261219T043644Z/ui-network.json), [so sánh hai đường dẫn HTTP](evidence/n42-73/n42-73-20261219T043644Z/statistics-path-check.json). Minh chứng sau sửa: [ảnh biểu đồ](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-02-chart.png`), [Network đường dẫn đúng, HTTP 200](evidence/n42-73/n42-73-pr60-retest-20261219T061502Z/retest-network.json).

### 7.3. Sai trạng thái nguồn dữ liệu và KPI khi API Events gặp lỗi (P2 review lần 1)

| Thông tin | Nội dung |
| --- | --- |
| Người phụ trách xử lý | Lê Khắc Huy (FE), QA Ngô Châu Kiệt retest |
| Ticket liên quan | [N42-34](https://nhutp2945-1793259952237.atlassian.net/browse/N42-34) |
| Môi trường | SHA `5832146`, Dòng thời gian, nguồn API Lab, hai sự kiện đã tải thành công |
| Bước tái hiện | Lọc để thấy hai sự kiện → dùng DevTools chặn request `/api/v1/events?*` và giữ nguyên nguồn API Lab → nhấn Tải lại → quan sát badge, KPI và bảng → bỏ chặn và Retry |
| Expected | Badge phản ánh nguồn API Lab kèm trạng thái lỗi phù hợp; KPI thông báo dữ liệu lỗi/không khả dụng hoặc đánh dấu rõ giá trị cũ; bảng hiển thị lỗi, retry giữ bộ lọc và tải lại dữ liệu thật |
| Actual | Nút nguồn vẫn chọn API Lab nhưng badge hiển thị “Dữ liệu mẫu”; KPI Tổng sự kiện vẫn là 2 từ snapshot trước. Bảng báo không thể nạp dữ liệu. Network cho thấy request Events bị chặn, chưa có thao tác chuyển nguồn; sau Retry bảng và badge trở lại đúng |
| Nguyên nhân đã xác minh | `DashboardOverviewPage.tsx` render badge API Lab khi `activeSource === 'api' && !error`, còn nhánh lỗi render “Dữ liệu mẫu”. `useAlertEvents.ts` trong catch đặt `error` và dừng loading nhưng giữ `events`/`totalMatched`; KPI tính `totalMatched ?? events.length` nên giữ số cũ |
| Minh chứng | [Ảnh trạng thái lỗi](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-api-error.png`), [Network trước/sau Retry](evidence/n42-73/n42-73-20261219T043644Z/ui-network.json), [Ảnh sau Retry](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-api-retry.png`) |
| Điều kiện retest | Sau khi FE sửa, chặn riêng Events khi đang ở API Lab. Xác minh nguồn vẫn được thể hiện chính xác và KPI cũ được xử lý hoặc đánh dấu rõ ràng; bỏ chặn rồi Retry, HTTP 200, đúng dữ liệu theo filter, lưu ảnh và Network trước/sau sửa |
| Trạng thái | FAIL hiển thị trạng thái ở SHA nền; retest PASS badge, KPI và Retry trên PR #60 tại `b88fbd2` (mục 15). [Ảnh lỗi sau sửa](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-03-error.png`), [ảnh Retry](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-03-retry.png`) |

Phạm Tấn Thành (BE2) phối hợp xác nhận hợp đồng API khi cần. Ngô Châu Kiệt ghi nhận kết quả và thực hiện retest. **3/3 lỗi FE đã retest PASS trên PR #60 tại commit `b88fbd2`**, được duyệt trong review lần 4. Cần xác nhận lại bản dựng tích hợp sau khi PR #60 merge.

**Ghi nhận bổ sung cho Huy xem xét:** Khi API Lab gặp lỗi trên `b88fbd2`, badge và KPI tổng sự kiện đã hiển thị đúng, nhưng phần tiêu đề Event Explorer vẫn ghi “Hiển thị 2 bản ghi” từ snapshot trước. Ảnh [trạng thái lỗi sau sửa](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-recheck-20261219T063452Z/bug-03-error.png`) cho thấy bảng hiện thông báo không thể nạp sự kiện. `DashboardOverviewPage.tsx` vẫn sử dụng `events.length` trong tiêu đề bảng, trong khi hook giữ dữ liệu ở lần đọc trước khi request lỗi. Đề nghị FE xác nhận cách hiển thị số lượng ở trạng thái này (ẩn hoặc đánh dấu rõ số liệu cũ). Đây là điểm hiển thị nhỏ được review ghi nhận; kết quả retest BUG-03 về badge, KPI và Retry vẫn PASS.

## 8. Tổng hợp kết quả theo ca kiểm thử thiết kế

| ID | Expected | Actual | Kết luận / minh chứng |
| --- | --- | --- | --- |
| TC-73-01 | Đúng Storage v2, 2 locator live, raw/hash khớp manifest | Hai dòng đúng PK, raw creator và hash | PASS – [SQL](evidence/n42-73/n42-73-20261219T043644Z/database.json) |
| TC-73-02 | List 200, đủ 2 locator và đúng thứ tự | 200, UP rồi DOWN; vendor đúng hoặc Tất cả trả đủ 2 | PASS API – [list](evidence/n42-73/n42-73-20261219T043644Z/api-list.json); lỗi FE tại mục 7.1 |
| TC-73-03 | Detail 200 cả hai locator, khớp list và DB | Cả hai response 200, tất cả trường EventView khớp | PASS – [DOWN](evidence/n42-73/n42-73-20261219T043644Z/api-detail-XR-001.json), [UP](evidence/n42-73/n42-73-20261219T043644Z/api-detail-XR-002.json) |
| TC-73-04 | Hai locator đúng trên bảng và modal, Network 200 | Bảng và modal đúng; request API thật 200; lọc Cisco sau sửa trả 2 dòng | PASS luồng hiển thị chính – [bảng](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-table.png`), [Network](evidence/n42-73/n42-73-20261219T043644Z/ui-network.json); vendor retest PASS trên PR #60 |
| TC-73-05 | Thiếu PRI giữ null, vendor severity=3, nhãn theo DTO | Nullable, vendor severity và badge UNKNOWN khớp | PASS DTO hiện hành – [SQL](evidence/n42-73/n42-73-20261219T043644Z/database.json), [list](evidence/n42-73/n42-73-20261219T043644Z/api-list.json); mapping cuối theo N42-26 |
| TC-73-06 | Limit 1, đúng thứ tự, cursor cuối null, đủ 2 locator | UP rồi DOWN, không trùng/mất ID, cursor cuối null | PASS – [trang 1](evidence/n42-73/n42-73-20261219T043644Z/api-page-1.json), [trang 2](evidence/n42-73/n42-73-20261219T043644Z/api-page-2.json) |
| TC-73-07 | Keyset ổn định qua ranh giới trang khi trùng effective_ts | Hai ca N42-67 trên TimescaleDB cô lập PASS; kiểm tra lại hai trang tie-breaker và danh sách locator theo đúng thứ tự | PASS – [hồ sơ DB cô lập](evidence/n42-73/n42-73-isolated-manual-20261219/README.md), [API](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-readonly-api.json) |
| TC-73-08 | Hostname không tồn tại và severity=3 trả 200 rỗng; UI empty | Hai API trả tập rỗng, UI hiện empty state | PASS – [hostname](evidence/n42-73/n42-73-20261219T043644Z/api-empty-host.json), [severity](evidence/n42-73/n42-73-20261219T043644Z/api-severity-3.json), [UI](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-empty-host.png`) |
| TC-73-09 | Cursor sai/đổi filter/khoảng đảo trả 422, detail sai locator trả 404 | Cả bốn ca HTTP khớp mã trạng thái và mã lỗi yêu cầu | PASS – [invalid cursor](evidence/n42-73/n42-73-20261219T043644Z/api-invalid-cursor.json), [mismatch](evidence/n42-73/n42-73-20261219T043644Z/api-cursor-mismatch.json), [time](evidence/n42-73/n42-73-20261219T043644Z/api-reversed-time.json), [locator](evidence/n42-73/n42-73-20261219T043644Z/api-missing-locator.json) |
| TC-73-10 | Chuyển/lùi trang, reset cursor, đổi filter nhanh, không hiển thị response cũ | API Lab đổi nhanh hủy request cũ; DB test riêng duyệt đúng 12 trang/60 locator, lùi trang và reset cursor PASS; vendor Cisco đạt retest PR #60 | PASS phân trang API Lab – [Network](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-ui-network.json), [kết quả](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-ui-results.json), [vendor retest](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-01-vendor.png`) |
| TC-73-11 | API lỗi hiển thị lỗi và nguồn/KPI đúng; retry giữ filter và khôi phục kết quả | SHA nền: badge nhầm nguồn, KPI cũ. PR #60: badge API Lab (Lỗi kết nối), KPI `—`; bỏ chặn Retry 200, đủ 2 bản ghi, giữ filter | PASS retest trên `b88fbd2` – [lỗi trước sửa](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-api-error.png`), [sau sửa](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-03-error.png`), [retry](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-03-retry.png`) |
| TC-73-12 | Trùng ID/time khác received_at, locator thiếu trả 409, đủ trả 200 chính xác | Test DB cô lập PASS, kiểm chứng độc lập 409 AMBIGUOUS_EVENT_LOCATOR và detail 200 với received_at đúng | PASS – [API](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-readonly-api.json) |

## 9. Checklist thực hiện N42-73

**Ngày 19/12/2026 — 30/37 hạng mục hoàn thành (81%)** sau khi UI nhiều trang đạt. Đây là checklist toàn ticket; ba lỗi FE, hai ca DB cô lập và UI phân trang đã PASS, còn xác nhận bản dựng sau merge và các bước hoàn thiện, phê duyệt/bàn giao. Checklist công việc riêng của ca ở mục 11.

### 9.1. Chuẩn bị môi trường (7/7)

- [x] Đọc ticket và tài liệu Confluence liên quan.
- [x] Xác nhận N42-35 đã merge.
- [x] Xác định hai locator Cisco UP/DOWN bàn giao từ N42-35.
- [x] Hoàn thành tài liệu thiết kế N42-73.
- [x] Khởi động Backend kết nối DB lab.
- [x] Khởi động Frontend ở chế độ API Lab.
- [x] Ghi nhận Commit SHA, môi trường và phiên bản schema.

### 9.2. Kiểm thử Database (5/5)

- [x] Xác nhận schema Storage v2.
- [x] Truy vấn hai sự kiện XR-001 và XR-002 theo locator.
- [x] Đối chiếu thiết bị, cổng, trạng thái, severity và timestamp.
- [x] Xác minh raw payload và SHA-256.
- [x] Lưu bằng chứng truy vấn SQL và metadata ([database.json](evidence/n42-73/n42-73-20261219T043644Z/database.json)).

### 9.3. Kiểm thử API (7/7)

- [x] Kiểm tra API danh sách sự kiện.
- [x] Kiểm tra API chi tiết từng sự kiện.
- [x] Đối chiếu dữ liệu API với Database.
- [x] Kiểm tra giá trị nullable và nhãn severity.
- [x] Kiểm tra phân trang, thứ tự, bản ghi trùng thời gian (API live hai trang và ca trùng `effective_ts` trên DB cô lập PASS, mục 17).
- [x] Kiểm tra bộ lọc, danh sách rỗng và phản hồi lỗi (mục 4.4).
- [x] Lưu HTTP request/response làm bằng chứng trong biên bản (mục 4; bổ sung response gốc từng ca biên sau khi chạy).

### 9.4. Kiểm thử giao diện (7/7)

- [x] Xác nhận Frontend gọi API Lab qua DevTools Network.
- [x] Kiểm tra bảng hiển thị sự kiện Cisco.
- [x] Kiểm tra cửa sổ chi tiết XR-001 (DOWN).
- [x] Kiểm tra cửa sổ chi tiết XR-002 (UP).
- [x] Đối chiếu dữ liệu UI với API và Database.
- [x] Kiểm tra bộ lọc, chuyển trang và thử lại khi API lỗi (lọc hostname/thời gian, đổi nhanh, retry PASS; vendor và trạng thái lỗi PASS trên PR #60; UI API Lab 12 trang với 60 event PASS trên DB test riêng).
- [x] Chụp ảnh và lưu bằng chứng Network (ảnh trong ZIP riêng; Network JSON trong repository, mục 6 và danh mục minh chứng).

### 9.5. Tự động hóa kiểm thử (3/3)

- [x] Viết bài kiểm thử tích hợp DB → API ([test_n42_73_cisco_db_api.py](../tests/test_n42_73_cisco_db_api.py)).
- [x] Chạy pytest và lưu kết quả (9 PASS).
- [x] Chạy kiểm thử hồi quy liên quan (15 PASS N42-67; 2 ca DB cô lập SKIPPED được theo dõi ở mục 4.4).

### 9.6. Hoàn thiện và bàn giao (1/8)

- [x] Tổng hợp bảng Expected/Actual của 12 ca theo bằng chứng hiện có, ghi PASS/FAIL/BLOCKED (mục 4, 5, 6 và 8).
- [ ] Hoàn thành `N42-73_VALIDATION.md` (đã tạo và cập nhật đợt đầu).
- [ ] Tổng hợp bằng chứng kiểm thử.
- [ ] Commit, push và tạo Pull Request.
- [ ] Cập nhật Jira và Confluence.
- [ ] Gửi Team Leader review.
- [ ] Xử lý phản hồi review nếu có.
- [ ] Bàn giao kết quả cho N42-79.

## 10. Kết luận bàn giao tạm thời

Đợt kiểm thử 19/12/2026 xác nhận luồng đọc DB → API list/detail → UI cho hai mẫu Cisco IOS XR có kết quả khớp. API phân trang hai mẫu, sáu ca API biên trên lab, kiểm thử tự động và hồi quy N42-67 đạt. Hai ca TimescaleDB cô lập và kiểm thử UI nhiều trang đã PASS (mục 17). Ba lỗi FE tại mục 7 đã được tái hiện, Huy có bản sửa và QA retest PASS cả ba trên PR #60 tại `b88fbd2`. Đã lưu ảnh, SQL, HTTP/Network và log kiểm thử. PR #60 chưa merge main tại thời điểm kiểm tra mới nhất. Điều kiện hoàn thành là xác nhận bản dựng tích hợp sau merge và hoàn thiện hồ sơ review TL để bàn giao [N42-79](https://nhutp2945-1793259952237.atlassian.net/browse/N42-79).

## 11. Checklist công việc riêng của ca Agent ngày 19/12/2026

**Tiến độ ca: 34/34 hạng mục (100%).** Các hạng mục trong kế hoạch ca đã hoàn thành. Checklist này theo dõi các phần việc giao Agent trong ca, trong khi mục 9 theo dõi toàn ticket N42-73; xác nhận sau merge và phê duyệt cuối của TL vẫn còn mở.

### Giai đoạn 1. Hoàn thiện bằng chứng hiện có (6/6)

- [x] Lưu kết quả truy vấn SQL và metadata Database.
- [x] Lưu HTTP request/response của API list và detail.
- [x] Lưu kết quả phân trang, bao gồm cursor từng trang.
- [x] Lưu ảnh bảng sự kiện, modal UP/DOWN và DevTools Network (tái chụp trên cùng SHA).
- [x] Tổ chức bằng chứng trong `docs/evidence/n42-73/`.
- [x] Liên kết từng file bằng chứng vào báo cáo qua [danh mục evidence](evidence/n42-73/n42-73-20261219T043644Z/README.md).

### Giai đoạn 2. Hoàn thành kiểm thử API (8/8)

- [x] Kiểm tra phân trang khi nhiều bản ghi trùng `effective_ts` trên DB cô lập — PASS, mục 17.
- [x] Kiểm tra danh sách rỗng.
- [x] Kiểm tra bộ lọc severity.
- [x] Kiểm tra cursor không hợp lệ.
- [x] Kiểm tra cursor khi thay đổi bộ lọc.
- [x] Kiểm tra khoảng thời gian đảo chiều.
- [x] Kiểm tra detail với locator không tồn tại.
- [x] Kiểm tra trùng ID và timestamp nhưng khác `received_at` trên DB cô lập — PASS, mục 17.

### Giai đoạn 3. Tự động hóa kiểm thử (7/7)

- [x] Tạo `tests/test_n42_73_cisco_db_api.py`.
- [x] Đọc hai locator từ Database với transaction read-only.
- [x] Gọi API HTTP thực tế.
- [x] So sánh từng trường giữa DB, API list và API detail.
- [x] Kiểm tra severity, timestamp, phân trang và tính toàn vẹn dữ liệu.
- [x] Chạy pytest và lưu log 9 PASS.
- [x] Chạy kiểm thử hồi quy liên quan 15 PASS; ghi log skip của 2 ca DB cô lập.

Lệnh thực hiện từ thư mục repo, với DSN quyền đọc và API HTTP đang chạy:

```powershell
$env:N42_73_READER_DSN = '<DSN quyền đọc của lab>'
$env:N42_73_API_BASE_URL = 'http://127.0.0.1:18000'
$env:N42_73_EVIDENCE_DIR = 'docs/evidence/n42-73/n42-73-20261219T043644Z'
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/test_n42_73_cisco_db_api.py -v -s
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/test_events_query_api.py -v
```

Minh chứng: [9 PASS](evidence/n42-73/n42-73-20261219T043644Z/pytest-live.txt), [15 PASS](evidence/n42-73/n42-73-20261219T043644Z/pytest-regression-n42-67.txt), [2 SKIPPED](evidence/n42-73/n42-73-20261219T043644Z/pytest-timescaledb-isolated.txt), [Black/flake8](evidence/n42-73/n42-73-20261219T043644Z/lint-result.txt). Với kiểm thử tạo dữ liệu qua fixture N42-67, chỉ sử dụng container tự tạo khi bỏ `N42_DATABASE_DSN` hoặc đặt DSN của DB test cô lập đã xác nhận. Không đặt DSN lab live của QA cho suite có ghi dữ liệu.

### Giai đoạn 4. Kiểm thử giao diện và retest lỗi (7/7)

- [x] Kiểm tra bộ lọc thiết bị và thời gian.
- [x] Kiểm tra chuyển trang và đặt lại cursor (fixture PASS; UI API Lab thực trên 60 event/12 trang cũng PASS, mục 17.1).
- [x] Kiểm tra thay đổi bộ lọc liên tiếp.
- [x] Kiểm tra lỗi API và chức năng thử lại.
- [x] Retest lỗi bộ lọc vendor Cisco sau khi Huy sửa — PASS trên PR #60.
- [x] Retest lỗi đường dẫn API thống kê sau khi Huy sửa — PASS trên PR #60.
- [x] Lưu bằng chứng trước và sau khi sửa; bao gồm retest lỗi trạng thái UI P2/BUG-03 phát sinh từ review (mục 15).

### Giai đoạn 5. Hoàn thiện hồ sơ ca (6/6)

- [x] Hoàn thiện bảng Expected/Actual 12 ca với trạng thái theo lượt đã thực hiện.
- [x] Cập nhật `N42-73_VALIDATION.md`.
- [x] Cập nhật checklist và tỷ lệ hoàn thành theo bằng chứng thực tế.
- [x] Ghi vấn đề còn mở và điều kiện chạy lại.
- [x] Kiểm tra liên kết bằng chứng.
- [x] Chuẩn bị nội dung Pull Request để review (mục 12).

## 12. Nội dung PR dự kiến để QA/TL review

**Tiêu đề dự kiến:** `test: đối soát sự kiện Cisco từ DB qua API đến UI (N42-73)`

**Phạm vi thay đổi:** thêm suite đọc DB/HTTP thật của N42-73, sửa P1 theo review để lấy expected từ tập SQL theo bộ lọc và đối chiếu toàn bộ phân trang, cập nhật biên bản và tập hợp bằng chứng. Tài liệu thiết kế hiện có làm căn cứ kiểm thử. Bổ sung lỗi trạng thái UI P2 vào ba lỗi FE để Huy xử lý.

**Kết quả kiểm thử sau review P1:** 10/10 test N42-73 PASS (9 ca SQL/HTTP thật và một ca hồi quy mô phỏng với 8 sự kiện), 15/15 ca hồi quy N42-67 PASS, Black/flake8 PASS. Hai ca trực tiếp trên TimescaleDB cô lập đã PASS sau khi QA dựng DB riêng (mục 17). UI API Lab đạt hai locator, empty state, đổi bộ lọc liên tiếp và retry; fixture đạt phân trang/reset. UI API Lab nhiều trang PASS với 60 event/12 trang trong DB test riêng (mục 17.1). Ba lỗi FE tại mục 7 đã retest PASS trên PR #60 tại `b88fbd2`, chưa merge main.

**Điều kiện review:** người phụ trách QA xác nhận biên bản và phạm vi bằng chứng; xác nhận SHA tích hợp sau khi PR #60 merge; TL quyết định nghiệm thu khi các vấn đề mở được xử lý hoặc chấp thuận phạm vi bàn giao. Review lần 2 đã duyệt mở Draft PR, chờ lệnh tiến hành của Ngô Châu Kiệt.

## 13. Xử lý Request Changes sau review lần 1 (19/12/2026)

**Kết quả review ban đầu** 8/10 — Request Changes, chưa duyệt tạo PR. Ca xử lý review có mã `n42-73-review-20261219T053926Z`. Repo giữ nguyên SHA nền `58321465eb986bfeb77d41161282b2d5c9919073`; thay đổi test P1 đang ở cây làm việc. Backend HTTP local tại `127.0.0.1:18000`, DB lab `n42`, transaction đọc độc lập. Minh chứng mới lưu tại [danh mục ca review](evidence/n42-73/n42-73-review-20261219T053926Z/README.md).

### 13.1. P1 – Loại bỏ giả định tập API có đúng hai bản ghi

Bài [test N42-73](../tests/test_n42_73_cisco_db_api.py) đã được chỉnh sửa:

- Giữ truy vấn đúng hai locator bàn giao theo cặp `(id, received_at)` để kiểm tra manifest, thiết bị và dữ liệu raw.
- Thêm truy vấn SQL độc lập `FILTER_SQL` đọc toàn bộ tập `live` cùng khoảng `effective_ts` nửa mở, hostname, vendor và severity tùy chọn theo request. Expected sắp xếp `effective_ts DESC, received_at DESC, id DESC`; không áp dụng giới hạn trang trong SQL expected.
- `_reconcile_pages` duyệt từng trang tới cuối, đối chiếu số dòng, số trang, toàn bộ trường EventView, thứ tự locator, `has_more`, cursor không lặp và cursor cuối null. Đối chiếu toàn bộ chuỗi locator với SQL, bảo đảm mỗi locator chỉ xuất hiện một lần. Hai locator bàn giao được kiểm tra đúng một lần theo khóa kép, do một ID có thể tồn tại ở received_at khác.
- API detail của đúng hai locator bàn giao tiếp tục đối chiếu với object list tương ứng; các dòng hợp lệ bổ sung cũng được đối chiếu theo DTO ở tất cả trang. So timestamp theo giá trị UTC chuẩn hóa, không phụ thuộc cách hiển thị phần lẻ giây trong JSON.
- Ca hostname rỗng dùng hostname mới và SQL expected. Ca severity 3 đối chiếu toàn bộ tập SQL đã lọc, kiểm tra mỗi kết quả có severity 3 và hai locator thiếu PRI không xuất hiện. Kết quả có thể khác 0 khi lab phát sinh sự kiện có PRI=3.

| Kiểm chứng P1 | Expected | Actual | Kết luận |
| --- | --- | --- | --- |
| Tập live hiện tại | API khớp toàn bộ SQL, hai locator đúng một lần | SQL có 2 dòng, API list một trang, detail 200 cả hai | PASS, [SQL expected list](evidence/n42-73/n42-73-review-20261219T053926Z/database-expected-list.json), [API](evidence/n42-73/n42-73-review-20261219T053926Z/api-list-1.json) |
| Pagination live `limit=1` | Duyệt đến cuối, không trùng/mất locator | 2 dòng, 2 trang, cursor cuối null | PASS, [SQL expected](evidence/n42-73/n42-73-review-20261219T053926Z/database-expected-pagination.json), [trang 1](evidence/n42-73/n42-73-review-20261219T053926Z/api-page-1.json), [trang 2](evidence/n42-73/n42-73-review-20261219T053926Z/api-page-2.json) |
| Severity=3 live | API khớp tập SQL severity=3, loại hai locator thiếu PRI | SQL và API đều 0 dòng | PASS, [SQL](evidence/n42-73/n42-73-review-20261219T053926Z/database-expected-severity-3.json), [API](evidence/n42-73/n42-73-review-20261219T053926Z/api-severity-3-1.json) |
| Hồi quy cơ chế kiểm tra với 8 dòng mô phỏng | Có thêm 6 dòng, trong đó một dòng trùng ID với mẫu DOWN nhưng khác received_at; kiểm tra đủ trang và khóa kép | `limit=5` đi 2 trang, `limit=1` đi 8 trang, severity=3 có 6 dòng qua 2 trang; hai locator bàn giao xuất hiện đúng một lần và bị loại khỏi severity=3 | PASS, `test_reconciliation_accepts_extra_rows` trong [log pytest](evidence/n42-73/n42-73-review-20261219T053926Z/pytest-live-review.txt). MockTransport là kiểm thử logic đối soát; dữ liệu bổ sung thật cần DB cô lập |

### 13.2. Kết quả chạy lại

| Hạng mục | Kết quả | Bằng chứng |
| --- | --- | --- |
| Suite N42-73 | 10 PASS (9 ca live SQL/HTTP, 1 ca hồi quy mô phỏng P1), 2.36s | [pytest-live-review.txt](evidence/n42-73/n42-73-review-20261219T053926Z/pytest-live-review.txt) |
| Hồi quy N42-67 | 15 PASS, 1 warning deprecation TestClient, 1.46s | [pytest-regression-n42-67.txt](evidence/n42-73/n42-73-review-20261219T053926Z/pytest-regression-n42-67.txt) |
| Black / Flake8 | 0 / 0 | [lint](evidence/n42-73/n42-73-review-20261219T053926Z/lint.txt), [exit codes](evidence/n42-73/n42-73-review-20261219T053926Z/lint-result.txt) |
| TimescaleDB cô lập | 2 SKIPPED, 1 benchmark deselected, thiếu engine hoặc DSN test | [pytest log](evidence/n42-73/n42-73-review-20261219T053926Z/pytest-timescaledb-isolated.txt), [chẩn đoán môi trường](evidence/n42-73/n42-73-review-20261219T053926Z/isolated-environment.txt) |
| DB live | Tổng số event scope `live` trên toàn DB hiện là 2 | [live-dataset-size.json](evidence/n42-73/n42-73-review-20261219T053926Z/live-dataset-size.json) |
| FE retest | Chưa nhận SHA sửa; remote main và QA đều ở `5832146` | [remote-sha.txt](evidence/n42-73/n42-73-review-20261219T053926Z/remote-sha.txt) |

WSL2 báo `HCS_E_HYPERV_NOT_INSTALLED` vì môi trường virtualization chưa khả dụng; Docker Linux Engine không mở pipe. Tài khoản `n42_vscode_kiet` chỉ có quyền đọc và không có quyền tạo database. Đã kiểm tra cluster lab có DB nghiệm thu trước đó của N42-35, nhưng quyền truy cập DB đó không được cấu hình cho tài khoản QA hiện tại. Không tạo dữ liệu trên DB `live` đã bàn giao. Cần Docker Engine hoạt động hoặc một DSN TimescaleDB test riêng có quyền tạo dữ liệu. Khi có môi trường, chạy hai ca N42-67 `test_events_query_api_timescaledb_integration` và `test_events_query_cross_chunk_boundary_pagination` trên DB cô lập. Ca thứ hai tạo 60 event synthetic, đủ để tiếp tục kiểm thử API Lab nhiều trang nếu giữ DB test riêng và khởi động Backend trỏ đúng DSN đó. Các lỗi FE 7.1–7.3 cần retest trên SHA sửa Huy cung cấp.

### 13.3. Checklist xử lý review (7/7, 100%)

- [x] Sửa bài test theo nhận xét P1.
- [x] Chạy lại pytest, Black và Flake8.
- [x] Bổ sung lỗi hiển thị trạng thái UI vào báo cáo (mục 7.3).
- [x] Chuẩn bị TimescaleDB cô lập và hoàn thành hai ca (2 PASS, mục 17).
- [x] Kiểm thử phân trang nhiều trang qua API Lab (12 trang, 60 locator, mục 17.1).
- [x] Retest các lỗi FE sau khi nhận bản sửa (3/3 PASS trên PR #60, mục 15).
- [x] Cập nhật báo cáo, checklist và bằng chứng mới.

Sau xử lý P1/P2, checklist ca là 28/34 (82%) và checklist tổng ticket là 28/37 (76%). P1 và P2 là nhận xét review bổ sung trên các hạng mục đã có; tiến độ xử lý review được ghi riêng. Sau retest PR #60, checklist ca tăng lên 31/34 (91%), checklist tổng ticket vẫn 28/37 (76%). Chưa tạo PR.

## 14. Kết quả review lần 2

**Đánh giá 9/10 — Duyệt mở Draft PR để Team Leader review.** Theo kết quả review do Ngô Châu Kiệt cung cấp, P1 và P2 đạt yêu cầu. Test mô phỏng P1 và 15 test hồi quy được reviewer chạy độc lập, kết quả 16 PASS, 1 warning. Black/Flake8 và liên kết minh chứng đạt. Bài test chỉ đọc Database và gọi API, thay đổi trong phạm vi kiểm thử và tài liệu.

Đã thống nhất kết luận mục 10 với ba lỗi FE trong mục 7. Tại thời điểm review lần 2, còn ba nhóm công việc mở:

- Chạy hai ca kiểm thử trên TimescaleDB cô lập.
- Kiểm thử UI phân trang nhiều trang qua API Lab.
- Retest ba lỗi Frontend sau khi Huy sửa.

Hồ sơ được phép đưa lên Draft PR sau khi Ngô Châu Kiệt giao lệnh commit, push và mở PR. Điều kiện nghiệm thu N42-73 phụ thuộc vào kết quả các ca còn mở và quyết định của Team Leader.

## 15. Retest PR #60 – BUG-01, BUG-02, BUG-03 ngày 19/12/2026

| Thông tin | Giá trị |
| --- | --- |
| PR | [PR #60 – Frontend fixes](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/60) |
| SHA retest | `b88fbd2755247d10957d5f1bd6e4591db21ffb9f` (detached checkout QA) |
| SHA main tại thời điểm xác minh | `58321465eb986bfeb77d41161282b2d5c9919073` |
| Run | `n42-73-pr60-retest-20261219T061502Z` |
| Backend / FE | `http://127.0.0.1:8000` (`--lifespan off`), `http://localhost:5173`, API Lab |
| DB | Cùng instance lab QA `n42`, scope `live`, hai locator N42-35 |
| Bằng chứng | [Danh mục retest](evidence/n42-73/n42-73-pr60-retest-20261219T061502Z/README.md), [Network](evidence/n42-73/n42-73-pr60-retest-20261219T061502Z/retest-network.json), [kết quả](evidence/n42-73/n42-73-pr60-retest-20261219T061502Z/retest-results.json) |

Diff PR #60 so với main nền chỉ thay đổi ba file FE phục vụ các lỗi và tài liệu FE. PR #61 liên quan N42-47 nằm ngoài phạm vi lượt này. Khởi động FE ban đầu báo `ECONNREFUSED 127.0.0.1:8000` do Backend chưa chạy. Sau khi khởi động API đọc, health, Events và Statistics qua Vite trả 200. Mã nguồn Vite đang phục vụ thể hiện đã có chuẩn hóa vendor và bỏ `/api` dư; lượt retest sử dụng browser profile riêng và cache tắt.

| Lỗi | Expected / Actual sau sửa | Minh chứng | Kết quả |
| --- | --- | --- | --- |
| BUG-01 / mục 7.1 | Chọn Cisco IOS-XE, request `vendor=cisco`, HTTP 200, đúng hai locator UP/DOWN, thứ tự khớp | [Trước](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-vendor-defect-before.png`) / [sau](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-01-vendor.png`) | PASS |
| BUG-02 / mục 7.2 | Request `/api/v1/statistics/events`, HTTP 200, không có tiền tố `/api` lặp; `summary.total=2`, biểu đồ render cột 2 sự kiện | [Trước](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-table.png`) / [sau](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-02-chart.png`) | PASS |
| BUG-03 / mục 7.3 | Chặn request Events khi đang có 2 dòng, badge `API Lab (Lỗi kết nối)`, KPI `—`. Bỏ chặn Retry trả 200, giữ filter `127.0.0.1` và Cisco, badge API Lab, KPI 2 | [Trước](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-api-error.png`) / [sau](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-03-error.png`) / [Retry](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-03-retry.png`) | PASS |

Để kiểm tra biểu đồ có dữ liệu lịch sử, dịch đồng hồ `Date.now` trong profile headless (vẫn để thời gian chạy) tới 03:00 UTC ngày 13/11/2026. Chart gửi khoảng một giờ bao phủ hai mẫu và nhận dữ liệu thật từ lab, bucket 5 phút. Không thay đổi đồng hồ hệ điều hành/mã nguồn. Ca BUG-03 chỉ chặn Events tại browser bằng DevTools Protocol, bỏ chặn rồi Retry. Trước và sau sửa đều có ảnh và Network.

**Kết quả: 3/3 lỗi FE retest PASS trên PR #60.** Chưa kết luận merge hoặc nghiệm thu toàn bộ N42-73. Hai nhóm kiểm thử còn phụ thuộc là DB TimescaleDB cô lập (hai ca edge) và UI API Lab nhiều trang; sau khi PR #60 được hợp nhất, xác nhận SHA bàn giao tích hợp trước khi nghiệm thu. Draft PR riêng của N42-73 tiếp tục chờ lệnh thực hiện từ QA.

### 15.1. Xác minh lại sau khi QA tự khởi động Backend

Lượt `n42-73-pr60-recheck-20261219T063452Z` trên cùng SHA `b88fbd2`. Sau khi giải phóng cổng 8000 và QA tự chạy Uvicorn, health trực tiếp/qua Vite 200; FE thực tế phục vụ đúng mã đã sửa. Chạy lại ba ca bằng browser profile mới, cache tắt: BUG-01 PASS (vendor `cisco`, đúng hai locator), BUG-02 PASS (HTTP 200 và chart có hai event), BUG-03 PASS (badge lỗi đúng, KPI `—`, Retry 200 khôi phục 2). Minh chứng [danh mục xác minh lại](evidence/n42-73/n42-73-pr60-recheck-20261219T063452Z/README.md), [Network](evidence/n42-73/n42-73-pr60-recheck-20261219T063452Z/retest-network.json), [kết quả](evidence/n42-73/n42-73-pr60-recheck-20261219T063452Z/retest-results.json). Tiến độ checklist giữ nguyên vì đây là lượt xác nhận lại các ca đã PASS.

## 16. Kết quả review lần 4

**Đánh giá 9/10 — Duyệt kết quả retest PR #60.** Reviewer xác nhận ảnh giao diện, HTTP response, Network và kết quả PASS của BUG-01, BUG-02, BUG-03 trên `b88fbd2`. Đã thống nhất trạng thái 3/3 lỗi retest PASS tại mục 7 và bổ sung ghi nhận về số lượng bản ghi cũ trong tiêu đề Event Explorer để Lê Khắc Huy xem xét.

| Công việc còn lại | Trạng thái |
| --- | --- |
| Hai ca kiểm thử TimescaleDB cô lập | BLOCKED, cần Docker Engine hoặc DB test có quyền tạo dữ liệu |
| UI phân trang nhiều trang qua API Lab | BLOCKED, tập live hiện có hai sự kiện, cần tập đủ hơn 5 bản ghi |
| Xác nhận bản dựng tích hợp sau PR #60 merge | Chờ merge và SHA tích hợp |

Tiến độ ca 31/34 (91%), tiến độ tổng ticket 28/37 (76%). Hồ sơ đủ điều kiện mở Draft PR, chờ lệnh thực hiện commit, push và PR trên nhánh `qa/N42-73-cisco-db-api-ui-validation`. Kết quả đánh giá này chưa phải quyết định nghiệm thu N42-73 cuối cùng của Team Leader.

### 16.1. Kiểm tra lại điều kiện thực hiện các ca còn mở (19/12/2026, 13:49 ICT)

| Công việc | Kiểm tra thực tế | Điều kiện tiếp tục |
| --- | --- | --- |
| Hai ca TimescaleDB cô lập | `docker info` báo không tìm thấy `dockerDesktopLinuxEngine`. Trên cluster lab, các role QA `n42_vscode_kiet` và `n42_35_writer` đều không có quyền `CREATEDB`; tài khoản đọc không có quyền `CREATE` trong các DB hiện có | Docker Engine hoạt động hoặc được cấp DSN của TimescaleDB test riêng có quyền tạo dữ liệu và schema Storage v2 |
| UI phân trang qua API Lab | Truy vấn SQL lại toàn bộ scope `live`: 2 event, `effective_ts` từ `2026-11-13T02:06:45.781000Z` đến `2026-11-13T02:06:45.832000Z`. Page size UI tối thiểu 5 | DB test riêng với tập hợp nhiều hơn 5 event để dùng API thật |
| Xác nhận sau PR #60 merge | `git ls-remote` xác nhận `refs/heads/main` vẫn là `58321465eb986bfeb77d41161282b2d5c9919073`; PR #60 head `b88fbd2755247d10957d5f1bd6e4591db21ffb9f`. Merge ref xem trước của PR tồn tại, main chưa chứa bản sửa | PR #60 được merge, xác nhận SHA main và chạy lại trên bản dựng tích hợp |

Ba hạng mục tiếp tục ở trạng thái BLOCKED. QA đã yêu cầu môi trường TimescaleDB cô lập; tiến độ checklist giữ nguyên theo bằng chứng thực tế.

Kiểm tra bổ sung: tài liệu lab N42-11 ghi nhận đường truy cập SSH `kiet@192.168.79.130`. Lệnh kiểm tra Docker qua SSH ở chế độ non-interactive trả `Permission denied (publickey,password)`; chưa có phiên SSH được xác thực để tạo DB test trên Ubuntu. `main` trên GitHub vẫn ở `5832146` và PR #60 head `b88fbd2`. Cần quyền SSH đã cấu hình hoặc DSN DB test riêng để tiếp tục hai hạng mục kiểm thử; không sử dụng DB live để ghi dữ liệu giả lập.

## 17. Kiểm thử TimescaleDB cô lập – QA tự dựng DB Ubuntu (19/12/2026)

QA đã tự khởi tạo DB `n42_73_test_20261219130158` trên Ubuntu lab trong container `n42-db`, áp dụng hai migration Storage v2 và effective_ts rồi cấp quyền ghi/đọc riêng. Khi chạy pytest trên Windows: `test_events_query_api_timescaledb_integration` PASS và `test_events_query_cross_chunk_boundary_pagination` PASS. Kết quả do QA cung cấp qua ảnh terminal là **2 passed, 1 deselected, 1 warning in 2.64s**. Sha checkout N42-73 `5832146`; không thao tác seed trên DB live `n42`. [Hồ sơ ca cô lập](evidence/n42-73/n42-73-isolated-manual-20261219/README.md).

Agent kiểm tra lại qua tài khoản `n42_vscode_kiet`: schema PostgreSQL 16.15, TimescaleDB 2.31.0; tổng scope live trên DB riêng 64 sự kiện synthetic; bộ lọc hostname `r-core-01` và khoảng `[2026-11-10T00:00:00Z,2026-11-11T23:59:59Z)` có 60 sự kiện đúng thứ tự SQL. [SQL expected](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-database-expected.json). Kiểm chứng độc lập API bằng TestClient quyền đọc xác nhận TC-73-07 (tie-breaker hai trang, không trùng/mất locator) và TC-73-12 (409 khi locator mơ hồ, 200 khi có received_at chính xác) PASS. [Bằng chứng API](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-readonly-api.json).

DB riêng đã có đủ dữ liệu để chạy UI API Lab nhiều trang với page size 5. Không seed lại test cũ trên DB này vì có ID xác định cố định. `main` vẫn ở `5832146` khi kiểm tra GitHub; PR #60 chưa merge. Tiến độ ca 33/34 (97%); tổng ticket 29/37 (78%). Còn UI nhiều trang và xác nhận tích hợp sau merge.

### 17.1. Kết quả UI API Lab phân trang nhiều trang

QA tự thao tác trên `http://localhost:18173`, API trỏ DB test qua `http://127.0.0.1:18000`. Bộ lọc đã áp dụng: hostname `r-core-01`, UTC `2026-11-10T00:00:00Z`–`2026-11-11T23:59:59Z`, vendor/severity Tất cả, 5 dòng/trang. QA cung cấp ảnh trang 1, trang 2, quay lại trang 1 và reset hostname. Agent kiểm chứng HTTP qua Vite và thu lại ảnh/Network trên Chrome profile riêng, đối chiếu toàn bộ 60 locator với SQL độc lập.

| Ca | Actual | Kết quả / Minh chứng |
| --- | --- | --- |
| Trang 1 | 5 UUID đầu tiên khớp SQL | PASS – [ảnh](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-isolated-manual-20261219/ui-api-page-1.png`) |
| Trang 2 | 5 UUID kế tiếp khớp SQL, cursor đúng | PASS – [ảnh](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-isolated-manual-20261219/ui-api-page-2.png`) |
| Trang trước | Quay về trang 1, khôi phục đúng 5 UUID | PASS – [ảnh](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-isolated-manual-20261219/ui-api-back-page-1.png`) |
| Reset cursor khi đổi filter | Từ trang 2 chọn hostname `n42-73-no-such-host`, request 200 không có cursor cũ, UI trang 1 / 0 bản ghi | PASS – [ảnh](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-isolated-manual-20261219/ui-api-reset-cursor.png`) |
| Toàn bộ API HTTP | 12 trang / 60 locator, khớp SQL, không mất hoặc lặp, cursor cuối null | PASS – [request/response](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-http-pagination.json) |
| Duyệt toàn bộ 12 trang UI | Mỗi trang đúng 5 UUID theo SQL, trang cuối nút Trang sau disabled, Network cuối `has_more=false`, `next_cursor=null` | PASS – [ảnh trang 12](evidence/n42-73/N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-isolated-manual-20261219/ui-api-page-12.png`), [Network](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-ui-network.json), [kết quả](evidence/n42-73/n42-73-isolated-manual-20261219/isolated-ui-results.json) |

**TC-73-10 UI nhiều trang PASS.** Tiến độ ca 34/34 (100%), tổng ticket 30/37 (81%), checklist xử lý review 7/7 (100%). Khi kiểm tra GitHub lần cuối, `main` vẫn là `5832146`, PR #60 head `b88fbd2`; hạng mục xác nhận bản dựng tích hợp sau merge còn chờ. Hồ sơ sẵn sàng gửi TL review ở dạng Draft PR khi QA giao lệnh.

## 18. Nghiệm thu cuối trên bản dựng demo (21/12/2026)

TL đã chấp nhận hồ sơ PR #62 theo xác nhận của QA. QA chốt bản demo chạy local từ `main` mới nhất. GitHub xác nhận SHA FE và BE cùng là `f751fe8a00cf93cf818adc39cc3a584d23ce6194`; checkout cô lập bằng Git archive từ đúng SHA. PR #62 đã merge tại `bf727d7`. PR #60 head `b88fbd2` chưa nằm trong lịch sử SHA này. Kết quả dưới đây là lượt nghiệm thu thực tế trên `main`, tách biệt kết quả retest PR #60 ngày 19/12.

### 18.1. Môi trường và migration

| Mục | Actual | Kết quả |
| --- | --- | --- |
| Thời điểm bắt đầu đối soát DB | 21/12/2026 10:49:18 ICT (03:49:18 UTC) | Ghi nhận |
| Frontend / Backend | Windows local, Vite `http://127.0.0.1:18173`, API `http://127.0.0.1:18080`, `/api/health` 200 | PASS |
| Nguồn UI | API Lab, request HTTP qua Vite proxy | PASS |
| DB | Lab `n42`, PostgreSQL 16.15, TimescaleDB 2.31.0; role QA chỉ đọc | PASS |
| Storage v2 | `events` PK `(id, received_at)`, bảng `raw_syslogs`, `effective_ts` generated từ `COALESCE(event_time, received_at)` | PASS |
| Migration query N42-67 | Hai index `idx_events_live_effective_ts_v2`, `idx_events_live_hostname_effective_ts_v2` hiện diện, đúng biểu thức và điều kiện scope live | PASS kiểm tra cấu trúc |

Cấu trúc DB phù hợp migration `20261201_n42_storage_v2_fresh.sql` và `20261213_n42_67_events_query_index.sql`; tài khoản đọc chưa thấy bảng lịch sử migration để xác minh độc lập thời điểm áp dụng. Backend được khởi động `--lifespan off` để dùng role QA chỉ đọc theo phạm vi đối soát DB/API/UI, với dependency mới `argon2-cffi` và `tzdata` theo requirements tại SHA demo. Kiểm thử khởi động pipeline đầy đủ và UDP thuộc lượt smoke test N42-79. Xem [metadata môi trường](evidence/n42-73/n42-73-demo-final-20261221/demo-environment.txt) và [SQL kiểm tra migration](evidence/n42-73/n42-73-demo-final-20261221/demo-migration.json).

### 18.2. Expected/Actual hai locator N42-35

Bộ lọc: hostname `127.0.0.1`, From UTC `2026-11-13T02:06:45Z`, To UTC `2026-11-13T02:06:46Z`, Cisco IOS-XE, severity tất cả. Cả hai locator có `received_at=2026-12-17T16:37:20.356451Z`.

| Trường | Expected UP | Actual DB → API list/detail → UI | Expected DOWN | Actual DB → API list/detail → UI |
| --- | --- | --- | --- | --- |
| ID | `e34a8c01-030e-4574-a977-efe984eae166` | Khớp đủ 3 tầng | `8a52dc80-99f1-49d4-b218-bcf055bfe49b` | Khớp đủ 3 tầng |
| Hostname / vendor | `127.0.0.1` / `cisco` | Khớp | `127.0.0.1` / `cisco` | Khớp |
| Interface / state | `TenGigE0/1/0/4` / UP | Khớp | `TenGigE0/1/0/4` / DOWN | Khớp |
| Severity / vendor severity / nhãn | `null` / `3` / `UNKNOWN` | DB/API đúng giá trị, UI `UNKNOWN` | `null` / `3` / `UNKNOWN` | DB/API đúng giá trị, UI `UNKNOWN` |
| Event time UTC | `2026-11-13T02:06:45.832000Z` | DB/API khớp; UI `.832Z` | `2026-11-13T02:06:45.781000Z` | DB/API khớp; UI `.781Z` |
| Received at UTC | `2026-12-17T16:37:20.356451Z` | DB/API khớp; UI `.356Z` | `2026-12-17T16:37:20.356451Z` | DB/API khớp; UI `.356Z` |
| Kết quả | **PASS** | **PASS** | **PASS** | **PASS** |

SQL xác nhận 2/2 locator và raw creator hash theo baseline. API list và detail từng locator HTTP 200; hai bài pytest đối soát trực tiếp **2 passed in 1.33s**. Dashboard hiển thị đúng hai sự kiện UP trước DOWN. Network ghi nhận `vendor=CISCO`, HTTP 200 và đủ 2/2 ID; backend tại SHA demo chuẩn hóa vendor chữ thường, nên bộ lọc đạt trên bản dựng này. UI modal lấy dữ liệu từ list response, detail endpoint được đối chiếu độc lập. HAR ghi nhận request thống kê HTTP 200; không chạy lại ca mô phỏng lỗi nguồn/KPI trong lượt nghiệm thu này.

### 18.3. Minh chứng

- [SQL DB hai locator](evidence/n42-73/n42-73-demo-final-20261221/demo-database.json), [SQL tập expected theo bộ lọc](evidence/n42-73/n42-73-demo-final-20261221/demo-database-expected-list.json).
- [HTTP list](evidence/n42-73/n42-73-demo-final-20261221/demo-api-list.json), [detail UP](evidence/n42-73/n42-73-demo-final-20261221/demo-api-detail-up.json), [detail DOWN](evidence/n42-73/n42-73-demo-final-20261221/demo-api-detail-down.json).
- [Log pytest (bản UTF-8)](evidence/n42-73/n42-73-demo-final-20261221/demo-pytest.txt), [HAR từ Chrome DevTools Protocol (bản dùng cho repository)](evidence/n42-73/n42-73-demo-final-20261221/demo-network-sanitized.har), [kết quả UI](evidence/n42-73/n42-73-demo-final-20261221/demo-ui-results.json). Bản HAR trong repository đã lược bỏ header `User-Agent` gây cảnh báo nhầm phiên bản Chrome thành địa chỉ IP, giữ nguyên các request, response và timestamp. Log pytest được chuyển mã từ UTF-16 sang UTF-8, giữ nguyên nội dung.
- [Danh mục và SHA-256 của các minh chứng gốc trong ZIP](evidence/n42-73/n42-73-demo-final-20261221/demo-evidence-manifest.json). Ảnh bảng, nguồn API Lab và hai modal cùng HAR và log pytest gốc lưu trong ZIP `N42-73-DEMO-EVIDENCE-20261221.zip` (625.404 byte, SHA-256 `228bed03b118aef528611384f789490fdae1e93c2fbd863028c656e09c1064cc`). Đã kiểm tra từng tệp trong ZIP sau đóng gói. ZIP, HAR và ba ảnh bảng/modal đã đính kèm tại [Jira N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73), attachment ZIP ID `10085`, HAR `10086`, bảng `10087`, UP `10088`, DOWN `10089`.
- [Tải bộ minh chứng nghiệm thu cuối N42-73 trên Google Drive](https://drive.google.com/file/d/1fIfilGNknlnGniMO8Hv80T-tbsSouySQ/view?usp=drive_link). Đã tải lại ZIP từ Drive, xác nhận dung lượng và SHA-256 khớp với bản lưu cục bộ.

**Kết luận nghiệm thu cuối:** PASS 2/2 sự kiện N42-35 theo DB → API → UI trên SHA demo `f751fe8`. Jira N42-73 đã ở trạng thái Done khi bắt đầu kiểm tra. Hồ sơ này bổ sung kết quả xác nhận bản dựng demo để N42-79 sử dụng, với điều kiện kiểm thử startup/UDP riêng như mục 18.1.
