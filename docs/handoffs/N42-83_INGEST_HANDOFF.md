# N42-83 — Hồ sơ kiểm chứng & Bàn giao ranh giới tiếp nhận (UDP, REST, Nhập tệp → Raw-first)

| Nội dung | Thông tin |
| --- | --- |
| Ticket | [N42-83](https://nhutp2945-1793259952237.atlassian.net/browse/N42-83) — [BE1] [Tích hợp] - Bàn giao luồng UDP, REST và nhập tệp vào hàng đợi chuẩn hóa |
| Người thực hiện | Phạm Hoàng Long (BE1) |
| Ngày thực hiện | 22/12/2026 (cập nhật xử lý review PR #68 ngày 23/12/2026) |
| Nhánh làm việc | `feature/N42-83-ingest-handoff` (đã merge `main` tới `49f4b62`) |
| Git Commit SHA | `ee9a2e2b60664da4f4dd25ff48e0bdd4b6f7711f` (`ee9a2e2`) — lượt Stage 1 & E2E PR #51 mới; baseline DB 2a/2b/2c trên `910f15e` (các commit merge từ `main` chỉ gồm tài liệu N42-76 & `README.md`, không thay đổi code runtime) |
| Môi trường kiểm chứng | Windows (PowerShell 5.1) · `Python 3.14.7` · `pytest 9.2.0` · Docker `29.8.2` · PostgreSQL `16.15` / TimescaleDB `2.31.0` |
| Schema DB đối chiếu | `docker/migrations/20261201_n42_storage_v2_fresh.sql` (`PRIMARY KEY (id, received_at)`, `fk_event_creator_v2`) |
| Phụ thuộc & đối chiếu | [N42-13](https://nhutp2945-1793259952237.atlassian.net/browse/N42-13) · [N42-14](https://nhutp2945-1793259952237.atlassian.net/browse/N42-14) · [N42-22](https://nhutp2945-1793259952237.atlassian.net/browse/N42-22) · [N42-32](https://nhutp2945-1793259952237.atlassian.net/browse/N42-32) · [N42-62](https://nhutp2945-1793259952237.atlassian.net/browse/N42-62) · PR #51 · `docs/N42-62_DESIGN.md` · `docs/N42_STORAGE_V2.md` |
| Tài liệu tái chạy đi kèm | `docs/runbooks/N42-83_RUNBOOK.md` |
| Bên nhận bàn giao | **Thành** (BE2 / N42-84) · **Minh** (BE3 / N42-85) · **Kiệt** (QA / N42-79) |
| Thư mục bằng chứng log | `N42-CICD/evidence/n42-83/` |

> [!NOTE]
> **Phạm vi tách bạch:** Tài liệu này chỉ kiểm chứng và bàn giao **ranh giới tiếp nhận (ingest boundary) của PR #51** theo ticket **N42-83** (ưu tiên mẫu Cisco IOS XR UP/DOWN cho demo, hồi quy REST và nhập tệp). Thẻ **N42-51** (luồng cập nhật cảnh báo / SSE) là phạm vi riêng, không gộp vào đây.

---

## 1. Đối chiếu tiêu chí nghiệm thu Jira (N42-83)

| Tiêu chí nghiệm thu | Trạng thái | Tóm tắt bằng chứng (SHA `ee9a2e2` / baseline `910f15e`) |
| --- | --- | --- |
| Kiểm tra UDP, REST và nhập tệp chuyển đúng raw, nguồn, giờ nhận, scope và mã biên nhận đến writer; writer ghi raw trước chuẩn hóa theo Storage v2 | **ĐẠT** | Đã đối chiếu trực tiếp mã nguồn (Mục 2–3) và kiểm chứng bằng `test_normalization_api.py`, `test_normalization_runtime.py`, `test_normalization_store_integration.py` (8/8 PASS trên TimescaleDB thật) và kịch bản E2E PR #51 trên DB `n42_83_pr51` (`raw_committed=4`, `normalized_success=4`, `normalized_partial=0`, `normalized_failed=0` qua đủ 3 tuyến `udp`, `api`, `file`, xác nhận `append_raw < parse < finalize`). |
| Mẫu Cisco UP/DOWN đi qua UDP cho demo; REST và tệp kiểm tra hồi quy theo hợp đồng hiện hành | **ĐẠT** | Giai đoạn 1 trên `ee9a2e2`: **261/261 passed** (`N42-CICD/evidence/n42-83/n42-83-stage1.log`). Giai đoạn 2: `test_n42_35_udp_to_db.py` (**7/7 passed**) với cặp Cisco IOS XR `XR-001`/`XR-002` + kịch bản E2E PR #51 trên `ee9a2e2` chứng minh đủ 4/4 event `normalization_status='success'` với `interface_name` / `interface_state` khớp 100% (`GigabitEthernet0/0/0/0` DOWN/UP qua UDP, `GigabitEthernet0/0/0/1` DOWN qua REST và UP qua File Import). |
| Xác nhận ý nghĩa ACK theo từng tuyến, hành vi khi queue đầy và retry; phân biệt nhận vào RAM với commit DB; có test và expected/actual trên cùng SHA | **ĐẠT** | Phân tách tường minh RAM ACK vs DB commit (Mục 4). Queue đầy: REST trả `503` (không trả ID), HTTP Import ghi vào `failed`/`error_lines` & bật `coverage.gap=True`, UDP tăng `udp_queue_full_drops`/`udp_handoff_drops`, FileTailer backpressure/drop. Retry DB backoff giữ nguyên `raw_id`, `finalize` idempotent, shutdown khi DB lỗi báo rõ `shutdown_uncommitted`. Chứng minh **coverage recovery** từ `unsafe` → `safe` (`pipeline_runtime_status.status='running'`, `unresolved_gap=false`). Bảng Expected vs Actual tại Mục 6. |
| Bàn giao locator raw, cấu hình và bằng chứng cho N42-84, N42-85 và QA N42-79 | **ĐẠT** | Chi tiết locator bảng `raw_syslogs` / `events` / API `GET /api/v1/events/{event_id}/raws`, bộ log trong `N42-CICD/evidence/n42-83/`, cấu hình biến môi trường PR #51 (Mục 5) và danh mục bàn giao cho **Thành (BE2/N42-84)**, **Minh (BE3/N42-85)**, **Kiệt (QA/N42-79)** tại Mục 7. |

---

## 2. Kiến trúc ranh giới tiếp nhận PR #51 (Code thực tế tại `910f15e`)

Khi khởi chạy ứng dụng (`app/main.py`) với **`N42_ENABLE_NORMALIZATION=true`**, hệ thống tạo duy nhất một hàng đợi giới hạn **`ReceiptQueue`** (`NormalizationRuntime.queue`, mặc định `10.000` phần tử) làm điểm hội tụ chung cho toàn bộ các tuyến thu thập M1:

```mermaid
flowchart LR
    UDP["UDP Socket (5514)<br/>SyslogUDPProtocol"] --> Q["ReceiptQueue<br/>(Bounded RAM Queue)"]
    REST["REST POST /api/v1/events/ingest<br/>IngressEnvelope(receipt_id=event_id)"] --> Q
    IMP["HTTP POST /api/v1/events/import-file<br/>RawEvent(channel='file')"] --> Q
    TAIL["FileTailer<br/>RawEvent(channel='file')"] --> Q

    Q --> W["NormalizationRuntime._run()"]
    W -->|"1. append_raw() COMMIT trước"| RAW[("public.raw_syslogs<br/>parse_status='pending'")]
    RAW -->|"2. normalize_raw_event()"| PARSE["Cisco / Juniper / RFC3164 Parser<br/>+ map_normalized_event()"]
    PARSE -->|"3. finalize() 1 transaction"| DB[("public.events + UPDATE raw_syslogs<br/>PK(id, received_at), fk_event_creator_v2")]
    DB --> API["GET /api/v1/events/{id}/raws<br/>?received_at=..."]
```

**Các thành phần nguồn đã đối chiếu:**
- **Đấu nối vòng đời:** `app/main.py` (`_pipeline_lifespan`) — gắn `application.state.normalization_runtime = pipeline`, dùng chung `queue = pipeline.queue` cho `SyslogReceiverServer`, `ingest_event`, `import_log_file`, `FileTailer`; chặn khởi động nếu bật đồng thời `N42_ENABLE_BATCH_WRITER=true`; không tạo `RawEventQueueConsumer` cạnh tranh khi `pipeline` đang chạy.
- **Tuyến UDP:** `app/receiver/protocol.py` (`SyslogUDPProtocol`) và `app/receiver/server.py` (`SyslogReceiverServer` + `_BoundedEventLoopBridge` trên Windows Proactor).
- **Tuyến REST & HTTP File Import:** `app/api/ingest.py` (`ingest_event`, `import_log_file`, `authenticate_device`, `get_ingest_queue`), `app/models/ingest.py`, `app/api/ingest_limits.py`.
- **Tuyến File Tailer:** `app/receiver/file_tailer.py` (`FileTailer`, `FileTailerConfig`).
- **Hợp đồng nội bộ & Writer Raw-first:** `app/pipeline/contracts.py` (`IngressEnvelope`, `EventReceipt`, `MappedNormalization`), `app/pipeline/runtime.py` (`ReceiptQueue`, `NormalizationRuntime`), `app/store/normalization.py` (`NormalizationStore`), `app/api/event_raws.py` (`list_event_raws`).

---

## 3. Đối chiếu 5 nhóm trường bàn giao tới Writer theo từng tuyến

| Trường bàn giao | Tuyến UDP (`channel="udp"`) | Tuyến REST (`POST /api/v1/events/ingest`) | Tuyến HTTP Import (`POST /api/v1/events/import-file`) | Tuyến FileTailer (`FileTailer`) | Vị trí lưu trong Storage v2 |
| --- | --- | --- | --- | --- | --- |
| **1. Raw payload** | `bytes` nguyên trạng nếu `1..8192B`; `0B` bị drop; `>8192B` cắt về `8192B` + `payload_truncated=True`, `original_payload_size=len(data)` | `payload.raw_message.encode("utf-8")` (≤ `65535` bytes, giữ nguyên khoảng trắng/CRLF/Unicode; quá hạn trả `413` trước queue) | Từng dòng `bytes` tách bằng `splitlines()` (≤ `65535` bytes, UTF-8 hợp lệ, không rỗng, không chứa `\x00`) | Từng dòng `bytes` kết thúc `\n` (≤ `max_line_length`, mặc định `65536B`) | `raw_syslogs.raw_payload` (UTF-8 hoặc `base64` nếu có NUL/non-UTF-8; ghi `payload_encoding` trong `source_metadata`) |
| **2. Nguồn (`source`)** | `source_ip` trích từ UDP peer `addr[0]` (fallback `0.0.0.0`); `channel="udp"` | `source_ip = request.client.host` (fallback `127.0.0.1`); `channel="api"`; kèm `authenticated_device_id` & `auth_method="device_token"` nếu bật auth | `source_ip = request.client.host`; `channel="file"` | `source_ip = config.source_ip` (mặc định `127.0.0.1`); `channel="file"` | `raw_syslogs.ingest_source` (`udp`/`api`/`file`) + `raw_syslogs.source_metadata->>'source_ip'` |
| **3. Giờ nhận (`received_at`)** | `datetime.now(timezone.utc)` tại `datagram_received()` | `datetime.now(timezone.utc)` tại `ingest_event()` (trả luôn trong JSON `201`) | `datetime.now(timezone.utc)` tại `import_log_file()` | `datetime.now(timezone.utc)` tại lúc phát dòng | `raw_syslogs.received_at`, `raw_syslogs.event_received_at`, `events.received_at` (khóa phân vùng Hypertable) |
| **4. Scope** | Lấy từ `NormalizationRuntime.scope` (`N42_CORRELATION_SCOPE`, mặc định `"live"`, hoặc `"replay:<uuid>"`) | Lấy từ `NormalizationRuntime.scope` | Lấy từ `NormalizationRuntime.scope` | Lấy từ `NormalizationRuntime.scope` | `raw_syslogs.correlation_scope` và `events.correlation_scope` |
| **5. Mã biên nhận (`raw_id`)** | Sinh `uuid4()` tại `NormalizationRuntime._run()` trước `append_raw()` | Sinh `event_id = uuid4()` tại `ingest_event()`, bọc vào `IngressEnvelope(receipt_id=event_id)` và **giữ nguyên** làm `raw_id` + `events.id` | Sinh `uuid4()` tại `NormalizationRuntime._run()` trước `append_raw()` | Sinh `uuid4()` tại `NormalizationRuntime._run()` trước `append_raw()` | `raw_syslogs.raw_id` (PK), `raw_syslogs.event_id`, `events.id`, `events.creator_raw_id` |

---

## 4. Ngữ nghĩa ACK, Hàng đợi đầy, Retry & Phân biệt RAM với DB Commit

### 4.1. Phân biệt RAM Queue ACK với DB Commit
- **Nhận vào RAM (chưa bền vững):**
  - `POST /api/v1/events/ingest` trả **HTTP `201 Created`** (`{"status":"SUCCESS","event_id":"<uuid>","received_at":"<UTC>"}`) ngay sau khi `queue.put_nowait(item)` thành công vào `ReceiptQueue`. **HTTP `201` hiện hành CHỈ xác nhận đã đưa vào RAM queue, KHÔNG chứng minh đã commit TimescaleDB.**
  - `POST /api/v1/events/import-file` trả **HTTP `200 OK`** (`{"total":N,"success":S,"failed":F,"error_lines":[...]}`). Trường `success` là **số dòng đã đẩy vào RAM queue**, không phải số dòng đã commit DB.
  - UDP và FileTailer đẩy thẳng vào `ReceiptQueue`, không có HTTP ACK.
- **Commit bền vững xuống TimescaleDB (Raw-first):**
  1. `NormalizationStore.append_raw()` thực hiện `INSERT INTO raw_syslogs(..., parse_status='pending') ON CONFLICT(raw_id) DO NOTHING` và **commit ngay transaction 1** trước khi gọi parser. Nếu xảy ra trùng `raw_id` nhưng khác `payload`/`scope`/`device_id`, store ném `ValueError("raw receipt collision")`.
  2. Chỉ sau khi `append_raw()` commit thành công, `NormalizationRuntime` mới tăng `metrics["raw_committed"]`, đặt `current_committed = True` và gọi `normalize_raw_event()`.
  3. `NormalizationStore.finalize()` chạy **transaction 2**: khóa dòng `SELECT * FROM raw_syslogs WHERE raw_id=%s FOR UPDATE`; nếu `parse_status != 'pending'` thì bỏ qua an toàn (idempotent khi retry sau uncertain commit); nếu còn `pending` thì `INSERT INTO events` (khi có `event_row`) và `UPDATE raw_syslogs` sang `success`/`partial`/`failed` trong cùng 1 transaction.
  4. `ReceiptQueue.task_done()` chỉ được gọi **sau khi** `finalize()` kết thúc bền vững.

### 4.2. Hành vi khi Queue đầy & Bảng mã lỗi HTTP

| Tình huống | Tuyến áp dụng | Phản hồi / Hành vi thực tế | Tác động chỉ số & coverage |
| --- | --- | --- | --- |
| **Queue đầy (`asyncio.QueueFull`)** | REST `/api/v1/events/ingest` | Trả **HTTP `503 Service Unavailable`** (`"Ingest queue is full"`), **không trả `event_id` thành công** | Tăng `ingest_metrics.ingest_queue_full_total` |
| **Pipeline đang dừng / lỗi (`state not in running/degraded`)** | REST & HTTP Import | `get_ingest_queue()` trả **HTTP `503`** (`"Normalization pipeline is unavailable"`) | Không đẩy vào queue |
| **Queue đầy khi nhập tệp** | HTTP `/api/v1/events/import-file` | Dòng bị đầy không báo thành công: tăng `failed`, ghi số dòng vào `error_lines` | Bật `runtime.coverage.gap = True`, tăng `import_lines_failed_total` |
| **Queue đầy ở UDP** | UDP `5514` | `put_nowait` drop gói (hoặc `_BoundedEventLoopBridge` drop khi đầy trên Proactor) | Tăng `udp_queue_full_drops` / `udp_handoff_drops`; `pipeline.drop_count() > 0` → `coverage.gap = True` |
| **Queue đầy ở FileTailer** | `FileTailer` | Mặc định `overflow_policy="backpressure"` (dừng đọc tệp, không mất dòng); nếu `"drop"` thì drop dòng | Tăng `backpressure_pauses` (hoặc `dropped_lines` → `coverage.gap = True`) |
| **Vượt giới hạn kích thước** | REST (>65535B UTF-8 hoặc body >1MiB), Import (>10MiB) | Từ chối **HTTP `413 Payload Too Large`** trước khi enqueue | Queue vẫn rỗng |
| **Path Traversal / Thiếu auth / Quá tốc độ** | REST & Import | Path Traversal: `400`; Thiếu/sai device token: `401`/`403`; Thiếu quyền admin import: `403`; Vượt rate limit: `429` | Không đẩy vào queue |

### 4.3. Cơ chế Retry DB, Phục hồi sau Restart & Shutdown khi DB lỗi
- **Retry lỗi kết nối DB (`OperationalError` / `InterfaceError`):** `NormalizationRuntime._db()` tự đóng kết nối hỏng, tăng `metrics["db_retries"]`, chuyển `state = "degraded"` và ngủ exponential backoff `min(5.0, retry_base * 2^(min(failures - 1, 5)))` rồi thử lại (vẫn giữ nguyên `raw_id` khi retry `append_raw` và idempotent khi retry `finalize`). Khi DB phục hồi, `state` tự quay về `"running"`.
- **Phục hồi sau Restart:** Ngay đầu `NormalizationRuntime._run()`, worker gọi `store.load_pending(scope, 100)` theo thứ tự `(received_at, raw_id)` để xả hết các bản ghi `raw_syslogs` còn `parse_status='pending'` trước khi rút item mới từ `ReceiptQueue` (không sinh `raw_id` mới).
- **Shutdown khi DB gián đoạn hoặc parser lỗi lập trình:** `NormalizationRuntime.stop()` đếm và ghi log lỗi `metrics["shutdown_uncommitted"] = queue.qsize() + int(current is not None and not current_committed)` để công bố trung thực số bản tin còn nằm trên RAM chưa kịp commit xuống `raw_syslogs`.

---

## 5. Locator dữ liệu Raw & Cấu hình bàn giao

### 5.1. Hợp đồng Locator Storage v2 (đã xác nhận trực tiếp trên TimescaleDB `2.31.0`)
- **Định vị Raw:** `public.raw_syslogs.raw_id` (`UUID`), lọc kèm `correlation_scope`. Liên kết sang sự kiện qua cặp `(event_id, event_received_at)`.
- **Định vị Event:** `public.events` có **`PRIMARY KEY (id, received_at)`** (Hypertable phân vùng theo `received_at`) và **`creator_raw_id`** có khóa ngoại hoãn kiểm tra `fk_event_creator_v2` tới `raw_syslogs(raw_id)`.
- **Truy xuất Raw theo Event qua HTTP API (opt-in):**
  - Endpoint: **`GET /api/v1/events/{event_id}/raws?received_at={ISO-8601-UTC}&limit=50&cursor=...`** (bật bằng `N42_ENABLE_RAW_READ_API=true`, chỉ đọc ở `correlation_scope='live'`).
  - Phân trang bằng cursor mã hóa Base64 theo cặp `(received_at, raw_id)` tăng dần.
  - Phản hồi `EventRawListResponse` gồm `event_id`, `event_received_at`, `total`, `has_more`, `next_cursor` và mảng `items` (`raw_id`, `received_at`, `ingest_source`, `parse_status`, `parse_error`, `is_creator`, `source_ip`, `auth_method`, `payload_encoding`, `raw_payload`, `payload_text`, `payload_truncated`, `original_payload_size`).

### 5.2. Bảng cấu hình biến môi trường chạy PR #51 (`NormalizationRuntime`)

| Biến môi trường | Giá trị chuẩn demo/lab | Ý nghĩa & Lưu ý |
| --- | --- | --- |
| `N42_ENABLE_NORMALIZATION` | `true` | Bật luồng raw-first PR #51 (loại trừ với `N42_ENABLE_BATCH_WRITER=true`) |
| `N42_ENABLE_BATCH_WRITER` | `false` | Tắt worker N42-31 để không xung đột `lifespan` |
| `N42_DATABASE_DSN` | `postgresql://<user>:<pass>@<host>:<port>/<db>` | DB đã nạp `docker/migrations/20261201_n42_storage_v2_fresh.sql` |
| `N42_CORRELATION_SCOPE` | `live` (hoặc `replay:<uuid>`) | Dùng chung cho `raw_syslogs`, `events`, `pipeline_runtime_status` |
| `N42_ENABLE_UDP_RECEIVER` | `true` | Bật UDP Syslog Receiver |
| `N42_UDP_HOST` / `N42_UDP_PORT` | `0.0.0.0` / `5514` | Giao diện & cổng UDP lab (N42-13 / N42-32) |
| `N42_UDP_SO_RCVBUF` | `4194304` | 4 MiB socket receive buffer |
| `N42_UDP_MAX_PAYLOAD_BYTES` | `8192` | Ngưỡng cắt datagram UDP theo N42-32 |
| `N42_NORMALIZATION_QUEUE_SIZE` | `10000` | Độ sâu `ReceiptQueue` |
| `N42_SOURCE_TIMEZONE` | `UTC` (hoặc `+07:00`) | Múi giờ mặc định cho log thiếu offset |
| `N42_ENABLE_RAW_READ_API` | `true` | Bật `GET /api/v1/events/{event_id}/raws` |
| `N42_UDP_ALLOWLIST_ENABLED` | `true` (có device registry) / `false` (smoke không seed) | Kiểm tra allowlist IP nguồn UDP từ `DeviceRegistryCache` |
| `N42_REQUIRE_REST_DEVICE_AUTH` | `true` (có device token) / `false` (prototype lab) | Bắt buộc `X-Device-Token` / `Bearer` trên `/api/v1/events/ingest` |
| `N42_LAB_ALLOW_PROTOTYPE_ADMIN` | `true` (chỉ loopback lab) | Cho phép gọi `/api/v1/events/import-file` trong prototype mode qua loopback |

---

## 6. Bằng chứng kiểm thử chi tiết & Expected vs Actual

### 6.1. Tổng hợp 277 tests tự động + 1 kịch bản E2E PR #51

| Giai đoạn | Tệp / Kịch bản | SHA thực thi | Số ca | Kết quả | Thời gian | Tệp bằng chứng (`N42-CICD/evidence/n42-83/`) |
| --- | --- | --- | ---: | --- | ---: | --- |
| **Giai đoạn 1** | 8 file test Unit & Contract (`test_udp_ingestion.py` 44, `test_api_ingest.py` 10, `test_file_tailer.py` 35, `test_normalization_runtime.py` 7, `test_normalization_api.py` 6, `test_event_raws_api.py` 6, `test_event_contract.py` 83, `tests/parsers/test_cisco.py` 70) | `ee9a2e2` | **261** | **261 passed, 0 failed, 0 skipped** | **13.12s** | `n42-83-stage1.log` |
| **Giai đoạn 2a** | `tests/test_normalization_store_integration.py` (TimescaleDB thật) | `910f15e` | 8 | **8 passed, 0 failed, 0 skipped** | **5.02s** | `n42-83-stage2-store.log` |
| **Giai đoạn 2b** | `tests/test_n42_35_udp_to_db.py` (TimescaleDB thật `n42_83_qa`) | `910f15e` | 7 | **7 passed, 0 failed, 0 skipped** | **9.55s** | `n42-83-stage2-udp-db.log` |
| **Giai đoạn 2c** | `tests/test_event_raws_postgres_integration.py` (TimescaleDB thật `n42_83_qa`) | `910f15e` | 1 | **1 passed, 0 failed, 0 skipped** | **1.00s** | `n42-83-stage2-raws-api.log` |
| **Giai đoạn 2d** | Kịch bản E2E PR #51 (`N42_ENABLE_NORMALIZATION=true` trên DB sạch `n42_83_pr51`, có đăng ký `n42-11-xrv`, kiểm chứng `interface_name`/`interface_state` & coverage recovery) | `ee9a2e2` | 1 kịch bản (4 bản tin) | **PASS (`normalized_success=4`, `coverage_state=safe`)** | **~1.1s** | `n42-83-stage2-pr51-e2e.log` |

### 6.2. Bảng đối chiếu Expected vs Actual — Ranh giới tiếp nhận, Queue, Retry & Storage v2

| Mã / Nhóm ca | Expected | Actual (trên SHA `910f15e`) | Kết quả |
| --- | --- | --- | :---: |
| **Nối 4 nguồn vào `ReceiptQueue`** (`test_normalization_api.py`) | UDP, REST, HTTP Import, FileTailer đều đi qua `NormalizationRuntime` ra 4 event; không tạo `udp_consumer`; bật cùng `N42_ENABLE_BATCH_WRITER` ném `ValueError` | Cả 4 kênh (`["api","file","file","udp"]`) ra đủ 4 event; không có `app.state.udp_consumer`; `/api/pipeline/health` trả `200`; xung đột batch writer ném `ValueError` | **PASS** |
| **Raw-first & Retry giữ `raw_id`** (`test_normalization_runtime.py` + `test_normalization_store_integration.py`) | `append_raw` commit trước `parse` & `finalize`; retry DB (`OperationalError`) giữ 1 `raw_id`; `finalize` lặp lại idempotent; rollback `finalize` giữ `raw_syslogs` là `pending`; collision khác payload ném `ValueError` | Thứ tự `append < parse < finalize`, `db_retries == 1`; trên TimescaleDB thật: `events == 1`, `event_id == raw_id`, rollback giữ `pending == 1` & `events == 0`, collision bị chặn đúng `ValueError` | **PASS** |
| **Round-trip raw bytes nhị phân** (`test_normalization_store_integration.py`) | Payload chứa NUL (`b"bad\x00log"`) và non-UTF-8 (`b"bad\xfflog"`) lưu bằng `base64` trong `raw_syslogs` và giải mã lại đúng từng byte | Cả 3 ca parametrize (`bad\x00log`, `bad\xfflog`, UTF-8 chuẩn) round-trip chính xác 100%, `parse_status` & `parse_error` khớp | **PASS** |
| **Phân biệt RAM vs DB khi shutdown / lỗi** (`test_normalization_runtime.py`) | Shutdown khi DB outage hoặc parser lỗi lập trình báo chính xác `shutdown_uncommitted`, không báo đã lưu DB | `shutdown_uncommitted == 2` & `store.raws` rỗng (khi DB outage); `shutdown_uncommitted == 1` & `raw` giữ pending (khi parser lỗi) | **PASS** |
| **Queue đầy trên cả 3 tuyến** (`test_udp_ingestion.py`, `test_api_ingest.py`, `test_file_tailer.py`) | REST trả `503` (không trả ID); HTTP Import ghi dòng lỗi vào `failed`/`error_lines`; UDP tăng `udp_queue_full_drops`/`udp_handoff_drops`; FileTailer backpressure dừng đọc hoặc drop tăng `dropped_lines` | Tất cả ca `test_tc_ing_016_reject_when_queue_full`, `test_import_file_queue_full_records_failed_lines`, `test_queue_full_handling`, `test_handoff_buffer_bounded_when_main_loop_stalled`, `test_step5_queue_full_stops_reading_before_enqueue`, `test_step5_drop_policy_when_configured` đều PASS | **PASS** |
| **Biên kích thước & bảo mật** (`test_udp_ingestion.py`, `test_api_ingest.py`, `test_normalization_api.py`) | UDP 0B drop, 8192B giữ nguyên, ≥8193B cắt 8192B + `payload_truncated=True` (không parse full); REST >65535B UTF-8 / body >1MiB trả `413`; Import >10MiB trả `413`, Path Traversal trả `400` | Toàn bộ ca `TC-ING-002..005`, `TC-SEC-006`, `test_size_limits_reject_before_enqueue`, `test_chunked_body_limit_and_utf8_byte_limit` đều PASS | **PASS** |

### 6.3. Bảng đối chiếu Expected vs Actual — Mẫu Cisco IOS XR UP/DOWN qua UDP vào TimescaleDB thật (`test_n42_35_udp_to_db.py`)

Xác nhận môi trường DB thực tế: `PostgreSQL 16.15`, `TimescaleDB 2.31.0`, `events_pk = PRIMARY KEY (id, received_at)`, `raw_creator_fk = true`, `raw_exists = true`.

| Ca kiểm thử (`test_n42_35_udp_to_db.py`) | Expected | Actual (SHA `910f15e`) | Kết quả |
| --- | --- | --- | :---: |
| **`main`** (`XR-001` DOWN + `XR-002` UP) | `sent=received=enqueued=parsed=writer_persisted=raw_in_scope=committed_events_in_scope=2`; `XR-001`: `raw_sha256=9a465cc0...`, `TenGigE0/1/0/4`, `state=DOWN`, `vendor_severity=3`, `MAJOR`, `event_time=2026-11-13 02:06:45.781Z`; `XR-002`: `raw_sha256=0d0b785e...`, `state=UP`, `event_time=2026-11-13 02:06:45.832Z` | Khớp 100% từng trường `expected == actual`; `raw_matches=true`, `raw_creator_matches=true`, `received_at_matches_raw=true`; `raw_id` = `dce760ee-3989-44c7-bbc5-0b0b172d6009` (`XR-001`) & `c7e057db-e15c-495c-aa50-f08a1c2d95ff` (`XR-002`) | **PASS** |
| **`invalid_between_valid`** | Gửi 3 gói (1 gói `<199>` lỗi PRI xen giữa `XR-001`/`XR-002`): `raw_in_scope=3`, `fallbacks=1` (`parse_status='failed'`, `parse_error='invalid_pri'`, `event_id=null`), `committed_events_in_scope=2` | Khớp 100%; gói lỗi ghi `raw_id=2979a73d-da13-4c1a-b6fb-e9720ec4d1bf` (`invalid_pri`, `event_id=null`), 2 mẫu Cisco vẫn commit đủ | **PASS** |
| **`zero_byte`** | Gửi 1 gói 0-byte + 1 gói `XR-001`: `sent=2`, `received=2`, `empty_drops=1`, `enqueued=1`, `raw_in_scope=1`, `committed_events_in_scope=1` | Khớp 100%; gói rỗng bị drop sạch, không chặn `XR-001` | **PASS** |
| **`empty_set` & `late_datagram`** | `empty_set`: mọi bộ đếm bằng `0`; `late_datagram`: gói gửi sát cuối cửa sổ (`0.148s` trước khi đóng) vẫn flush đủ `2/2` | Khớp 100% cả hai ca | **PASS** |
| **`restart_tc_int_003`** | Sau restart app, đọc lại scope giữ nguyên đúng 2 raw & 2 event locators, `received_after_restart=0` | Khớp 100%: giữ nguyên 2 locators (`3c523612-...` & `c04e70d9-...`), `received_after_restart=0` | **PASS** |

### 6.4. Trích xuất bằng chứng thực tế — Kịch bản E2E PR #51 (`N42_ENABLE_NORMALIZATION=true`, SHA `ee9a2e2`, DB `n42_83_pr51`)

- **Giải thích xử lý 3 sai lệch từ vòng review PR #68:**
  1. `iface`/`state` ở lượt cũ hiện `null` do câu SQL gõ nhầm key; trong `app/pipeline/storage_mapping.py`, hệ thống ánh xạ vào `events.attributes->>'interface_name'`, `events.attributes->>'interface_state'` và `events.attributes->>'interface_layer'`.
  2. `normalized_partial=4` ở lượt cũ do DB sạch chưa đăng ký thiết bị `n42-11-xrv` trong `public.devices` (`MISSING_DEVICE` + `UNKNOWN_EVENT_TIME`). Sau khi đăng ký `n42-11-xrv` qua `POST /api/v1/devices` (`allowed_ips=["127.0.0.1"]`, `channels=["udp","api","file"]`, `clock_verified=true`, `reference_year=2026`, `device_id=1af43bf0-0f0b-45ed-8891-34f25aa3dd13`, `token_prefix=n42_dev_ZrrZ`) và bật `N42_UDP_ALLOWLIST_ENABLED=true`, `N42_REQUIRE_REST_DEVICE_AUTH=true`, cả 4/4 bản tin đạt **`normalized_success=4`, `normalized_partial=0`, `normalized_failed=0`**.
  3. **Coverage recovery:** Sau khi xả sạch queue và qua chu kỳ `_publish()` (1 giây), `coverage_state` tự hồi phục từ **`"unsafe"` → `"safe"`**, đồng thời bảng `public.pipeline_runtime_status` xác nhận `status="running"`, `gap_epoch=1`, `gap_pending=false`, `unresolved_gap=false`, `clock_verified=true`, `backlog_at_or_before_cutoff=false`, `safe_since=2026-12-23T05:43:01.346009+00:00`, `safe_received_through=2026-12-23T05:43:02.295321+00:00`.
- **Trạng thái `/api/pipeline/health` sau khi hồi phục:** `state="running"`, `coverage_state="safe"`, `raw_committed=4`, `normalized_success=4`, `normalized_partial=0`, `normalized_failed=0`, `queue_depth=0`, `in_flight=false`, `coverage_gap=false`, `db_retries=0`, `shutdown_uncommitted=0`, `udp_auth.allowlist_enabled=true`, `rejected_unregistered_ip=0`.
- **Kết quả SQL đối chiếu `interface_name` / `interface_state` của cả 4 event (`public.events JOIN public.raw_syslogs`):**

| Tuyến (`ingest_source`) | `raw_id` = `events.id` = `creator_raw_id` | `received_at` (UTC) | `event_type` | `normalization_status` / `time_status` | `interface_name` | `interface_state` | `interface_layer` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `udp` (Cisco XRv DOWN) | `9c2ae64d-3c20-48ea-952c-ddd07563a7f5` | `2026-12-23T05:43:01.348446Z` | `interface_state_change` | `success` / `inferred` | **`GigabitEthernet0/0/0/0`** | **`DOWN`** | `physical` |
| `udp` (Cisco XRv UP) | `66a46eba-47d9-469c-b808-7f57aa394001` | `2026-12-23T05:43:01.348913Z` | `interface_state_change` | `success` / `inferred` | **`GigabitEthernet0/0/0/0`** | **`UP`** | `physical` |
| `api` (REST `201`, `device_token`) | **`17db3e2a-36c5-42d0-8530-e3061063274d`** | **`2026-12-23T05:43:01.355163Z`** | `interface_state_change` | `success` / `inferred` | **`GigabitEthernet0/0/0/1`** | **`DOWN`** | `physical` |
| `file` (HTTP Import `200`) | `7acb4c42-17e6-43bc-8936-ec34c00e0872` | `2026-12-23T05:43:01.392488Z` | `interface_state_change` | `success` / `inferred` | **`GigabitEthernet0/0/0/1`** | **`UP`** | `physical` |

- **Kiểm chứng REST ACK & API Drill-down (`GET /api/v1/events/17db3e2a-36c5-42d0-8530-e3061063274d/raws?received_at=2026-12-23T05:43:01.355163+00:00`):**
  - `rest_ack.event_id == "17db3e2a-36c5-42d0-8530-e3061063274d"` và `rest_ack.received_at == "2026-12-23T05:43:01.355163Z"` khớp 100% `raw_syslogs.raw_id`, `raw_syslogs.event_id`, `events.id`, `events.creator_raw_id`.
  - API drill-down trả **HTTP `200 OK`**, `total: 1`, `has_more: false`, `items[0].is_creator == true`, `items[0].parse_status == "success"`, `items[0].auth_method == "device_token"`, `items[0].payload_encoding == "utf-8"`, nguyên vẹn `raw_payload`.
  - Log đầy đủ (đã khử token thô): `N42-CICD/evidence/n42-83/n42-83-stage2-pr51-e2e.log`.

---

## 7. Danh mục bàn giao & Xác nhận liên module

### 7.1. Bàn giao cho Thành (BE2 / N42-84)
1. **Xác nhận luồng raw-first, mapping & schema Storage v2:** Đã kiểm chứng đầu cuối trên TimescaleDB thật (`append_raw` commit trước `parse` và `finalize`, idempotent khi retry, giữ nguyên `raw_id` từ REST `IngressEnvelope`, `events.attributes` dùng đúng cặp key `interface_name` / `interface_state` / `interface_layer`).
2. **Thống nhất Locator Storage v2:** Sử dụng **`raw_syslogs.raw_id`** + **`events.(id, received_at)`** (và API `GET /api/v1/events/{event_id}/raws?received_at=...`), thay cho đề xuất cũ `(id, event_timestamp)` ghi ở Mục 4.5 `docs/N42-62_DESIGN.md`.
3. **Lưu ý trường `source` trên `IngestRequest`:** `app/api/ingest.py` hiện dùng `request.client.host` làm `RawEvent.source_ip` và `channel="api"`; trường `payload.source` (mặc định `"REST_CLIENT"`) chưa được chuyển xuống `RawEvent`.

### 7.2. Bàn giao cho Minh (BE3 / N42-85)
1. **Xác nhận `NormalizationRuntime` nhận đúng dữ liệu, scope & trạng thái sau chuẩn hóa:** Đã xác nhận đủ 4/4 `normalization_status='success'`, `event_type='interface_state_change'`, `correlation_scope='live'`, và coverage recovery `unsafe` → `safe` (`pipeline_runtime_status.status='running'`, `unresolved_gap=false`, `backlog_at_or_before_cutoff=false`).
2. **Cấu hình env chuẩn PR #51:** Dùng bộ biến tại Mục 5.2; tuyệt đối **không bật đồng thời** `N42_ENABLE_NORMALIZATION=true` và `N42_ENABLE_BATCH_WRITER=true`.
3. **Kiểm soát bảo mật mặc định:** Khi bật `N42_ENABLE_NORMALIZATION=true` với `DeviceRegistryCache`, mặc định `N42_UDP_ALLOWLIST_ENABLED=true`, `N42_REQUIRE_REST_DEVICE_AUTH=true` — cần đăng ký thiết bị qua `POST /api/v1/devices` trước khi chạy demo.

### 7.3. Bàn giao cho Kiệt (QA / N42-79)
1. **Tái chạy độc lập trên SHA `ee9a2e2`:** Thực hiện theo từng bước PowerShell trong `docs/runbooks/N42-83_RUNBOOK.md` (dùng container tạm `n42-83-test-db` cổng `127.0.0.1:25432`, không đụng DB lab) và đối chiếu với 5 tệp log trong `N42-CICD/evidence/n42-83/`.
2. **Không suy diễn HTTP `201`/`200` là DB commit:** Route REST hiện hành là `POST /api/v1/events/ingest` (`201` = RAM ACK) và File Import là `POST /api/v1/events/import-file` (`200` = RAM ACK từng dòng); khi nghiệm thu DB, luôn đối soát trực tiếp trên `public.raw_syslogs`, `public.events` (`interface_name`/`interface_state`), `public.pipeline_runtime_status` và `GET /api/v1/events/{event_id}/raws?received_at=...`.
