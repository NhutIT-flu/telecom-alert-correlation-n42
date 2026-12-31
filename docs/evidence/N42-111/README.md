# Hồ sơ bàn giao & Bằng chứng kiểm thử — N42-111

## 1. Thông tin chung & Truy vết
- **Ticket:** `N42-111` — `[BE1] [Vận hành] - Hoàn thiện kiểm tra health/readiness và bộ đếm pipeline tiếp nhận`
- **Nhánh Git:** `feature/N42-111-pipeline-health-readiness` (đã đồng bộ `main` tại `98473c0` / merge `54909c7`; bản cập nhật khắc phục review PR #74 lần 3 sau `f4122f1` — đồng bộ `udp_socket_errors` cho `tools/n42_12_udp_check.py` và `tools/udp_buffer_benchmark.py`)
- **Truy vết yêu cầu:** `FR-12`, `NFR-08`, `UC-16`, `TC-HLT-001` – `TC-HLT-004`, hồi quy `TC-ING-016`
- **Đầu vào cho:** `N42-86` (đo tải chuẩn) và kiểm thử QA Sprint 5 / Sprint 6
- **Ngày chạy kiểm chứng mới nhất:** `2026-12-31` (môi trường lab cục bộ Windows, Python 3.14.7, `.venv`, TimescaleDB `latest-pg16`)

---

## 2. Bảng trạng thái Health & Readiness

| Endpoint | Mục đích | HTTP Status | Điều kiện trả về | Quyền truy cập (`local` auth mode) |
| --- | --- | --- | --- | --- |
| `GET /api/health` | **Liveness** (tiến trình còn sống) | `200` | Luôn trả `{"status": "UP", "service": "n42-api", "version": "0.1.0"}` khi ứng dụng đang chạy; **không** phụ thuộc DB/queue. | Công khai (không cần đăng nhập) |
| `GET /api/pipeline/health` | **Readiness & Bộ đếm pipeline** | `200` | `ready=true`, `state="running"`, `unready_reasons=[]`: normalization đang `running`, device registry `fresh` (nếu bật), producer đang bật đều sống, queue chưa đầy. | `system.health.read` (miễn auth từ loopback `127.0.0.1` / `::1`) |
| `GET /api/pipeline/health` | **Chưa sẵn sàng / Suy giảm** | `503` | `ready=false`, `unready_reasons` chứa ít nhất 1 mã lỗi bên dưới. | Như trên |

### Danh mục mã `unready_reasons`
| Mã lý do | Ý nghĩa | Trạng thái `state` tương ứng |
| --- | --- | --- |
| `NORMALIZATION_DISABLED` | `N42_ENABLE_NORMALIZATION` chưa bật (không có worker lưu bền vững) | `disabled` |
| `NORMALIZATION_STARTING` | Worker đang khởi động / đang drain bản ghi `pending` sau restart | `starting` |
| `NORMALIZATION_DEGRADED` | DB/storage gián đoạn, worker đang retry (`layers.event.db_retries` tăng) | `degraded` |
| `NORMALIZATION_FAILED` | Worker gặp lỗi không phục hồi được (chi tiết allowlist ở `last_error`) | `failed` |
| `NORMALIZATION_STOPPED` | Worker đã dừng | `stopped` |
| `DEVICE_REGISTRY_STALE` | Cache thiết bị bị cũ vượt ngưỡng `N42_DEVICE_CACHE_MAX_STALE_SECONDS` | `degraded` |
| `PRODUCER_UNHEALTHY` | UDP receiver hoặc File tailer được bật nhưng tiến trình đã dừng | `degraded` |
| `BATCH_WRITER_STOPPED` | `BatchInsertWorker` đang bật (`N42_ENABLE_BATCH_WRITER=true`) nhưng `is_running=false` | `disabled` |
| `QUEUE_FULL` | Hàng đợi tiếp nhận đã chạm ngưỡng (`queue_depth >= queue_maxsize`) | `degraded` |

---

## 3. Từ điển bộ đếm theo tầng (`layers`) và theo tuyến (`routes`)

> **Quy tắc diễn giải bắt buộc (`FR-12`, `UC-16`):**
> - `routes.<tuyến>.accepted` là số bản tin đã được **chấp nhận vào hàng đợi RAM** (HTTP `201` / `queue.put_nowait`), **KHÔNG** phải số bản ghi đã lưu bền vững vào DB.
> - Chỉ `layers.raw.committed` (đã commit vào `raw_syslogs`) và `layers.event.persisted_total` (đã commit vào `events`) mới phản ánh dữ liệu đã lưu bền vững.

### 3.1. Các tầng (`layers`)
| Tầng | Trường chính | Nguồn hiện thực |
| --- | --- | --- |
| `layers.receive` | `udp.*`, `rest.*`, `file_import.*`, `file_tailer.*` | `ReceiverMetrics`, `IngestMetrics`, `FileTailerMetrics` |
| `layers.queue` | `depth`, `maxsize`, `pending` (tính cả item đang in-flight), `full`, `utilization_pct` | `ReceiptQueue` (hoặc `ingest_queue` khi normalization tắt) |
| `layers.raw` | `committed` (`raw_committed`), `shutdown_uncommitted` *(trả `null` khi normalization tắt)* | `NormalizationRuntime` (chỉ tăng sau `store.append_raw` commit) |
| `layers.event` | `normalized_success`, `normalized_partial`, `normalized_failed`, `persisted_total` (`success + partial`), `db_retries` *(trả `null` khi normalization tắt)* | `NormalizationRuntime` (chỉ tăng sau `store.finalize` commit) |
| `layers.dispatcher` | `mode="separate_process"`, `component="correlation"`, `probe_command="python -m app.workers.rule_health"`, `measured_in_api_process=false` | Tách tiến trình `app.workers.correlation_poller`; không công bố số đo giả trong tiến trình API |

### 3.2. Đối soát theo tuyến (`routes`) — đầu vào cho `N42-86`
Mỗi tuyến (`udp`, `rest`, `file_import`, `file_tailer`) cung cấp cấu trúc thống nhất:
- `enabled`: tuyến có đang bật trong tiến trình hay không.
- `accepted`: số bản tin/dòng đã vào hàng đợi RAM.
- `pending`: số mục thuộc **riêng tuyến đó** đang nằm trong hàng đợi hoặc đang xử lý chưa commit (`ReceiptQueue.pending_by_route` O(1) khi bật normalization — chỉ giảm ở `task_done()` sau commit DB; còn khi tắt normalization dùng `TrackedIngestQueue` gắn nhãn tuyến theo đúng vòng đời `_put`/`_get` — không dùng `id()`, tách bạch hoàn toàn `file_import` và `file_tailer` kể cả khi xả hàng đợi giữa hai lần lấy snapshot, luôn đảm bảo `sum(routes.*.pending) == layers.queue.pending`. Lưu ý: ở chế độ tắt normalization kèm `N42_ENABLE_BATCH_WRITER=true`, `pending` giảm ngay khi `BatchInsertWorker` rút mục ra khỏi hàng đợi sang batch buffer RAM, chưa phản ánh commit DB vì `layers.raw=null`).
- `rejected`: số bản tin/dòng bị từ chối/rớt theo phạm vi từng tuyến:
  - `udp`: **chỉ** tính các datagram thực sự bị từ chối hoặc rớt: `udp_dropped_empty + udp_queue_full_drops + udp_handoff_drops + udp_rejected_unregistered_ip + udp_rejected_disabled_device`. **Không** cộng lỗi socket/mất kết nối (`udp_socket_errors`, từ `error_received` / `connection_lost`) hay lỗi xử lý nội bộ (`udp_errors`) vào `routes.udp.rejected`; các chỉ số lỗi này được tách riêng tại `routes.udp.socket_errors`, `routes.udp.processing_errors` và `layers.receive.udp`.
    - **Công thức đối soát tải UDP cho `N42-86`:** `layers.receive.udp.udp_received_total == routes.udp.accepted + routes.udp.rejected + routes.udp.processing_errors` (trong đó `routes.udp.socket_errors` đo lỗi tầng socket/kết nối nên không tiêu thụ `udp_received_total`).
  - `rest`: bao gồm đầy đủ `400`/`401`/`403` auth thiết bị (đối xứng với UDP), `400` `Invalid Content-Length` ở `IngestBodyLimit`, `422` validation schema, `413` quá cỡ (ở cả handler lẫn middleware `IngestBodyLimit`), `429` rate limit, `503` queue đầy và `503` pipeline unavailable.
  - `file_import`: `rejected = rejected_lines + rejected_requests` (tách thêm `rejected_lines` cho lỗi cấp dòng và `rejected_requests` cho lỗi cấp file đi tới cổng tiếp nhận như `400` `Invalid Content-Length` ở `IngestBodyLimit`, Path Traversal `400`, quyền admin `require_admin_actor` `401`/`403` ở chế độ `prototype`, file > 10 MiB `413` ở `IngestBodyLimit`/handler, rate limit `429`, unavailable `503`; lưu ý: `IngestBodyLimit` chạy trước `local_auth_middleware` nên lỗi `400`/`413` ở tầng giới hạn body luôn được đếm, còn các request bị `local_auth_middleware` chặn sớm ở chế độ `N42_USER_AUTH_MODE=local` như `401 LOGIN_REQUIRED` / `403 FORBIDDEN` / `403 CSRF` không đi qua `ingest_metrics`).
  - `file_tailer`: `rejected = dropped_lines` (trong `FileTailerMetrics`, `dropped_lines` **đã bao gồm** `oversized_lines_dropped` nên mỗi dòng quá cỡ chỉ tính đúng **1 lần**; giữ `oversized_lines_dropped` làm bộ đếm chi tiết trong cả `routes.file_tailer` và `layers.receive.file_tailer`).

---

## 4. Lệnh kiểm tra nhanh cho QA / S6 và N42-86

### 4.1. Kiểm tra Liveness (`TC-HLT-001`)
```powershell
Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/health" -Method GET | Select-Object StatusCode, Content
```

### 4.2. Kiểm tra Readiness & chụp snapshot bộ đếm (`TC-HLT-002`, `TC-HLT-004`)
```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/pipeline/health" -Method GET | ConvertTo-Json -Depth 6
```
*(Nếu hệ thống đang `503`, dùng `curl.exe -i http://127.0.0.1:8000/api/pipeline/health` để xem đồng thời HTTP status và JSON body `unready_reasons`.)*

### 4.3. Kiểm tra tầng Dispatcher (`correlation_poller`)
```powershell
.venv\Scripts\python.exe -m app.workers.rule_health
```

### 4.4. Chạy bộ kiểm thử tự động `N42-111` và công cụ UDP (`n42_12_udp_check` / `udp_buffer_benchmark`)
```powershell
.venv\Scripts\python.exe -m pytest -v tests/test_health.py tests/test_pipeline_health_readiness.py
.venv\Scripts\python.exe -m tools.n42_12_udp_check --report reports/n42_12_udp_check.jsonl
.venv\Scripts\python.exe -m tools.udp_buffer_benchmark --buffers 262144 --count 200
```

---

## 5. Kết quả kiểm chứng đã thực thi (`2026-12-31`)

| Hạng mục / Mã ca | Lệnh thực thi | Kết quả | Ghi chú |
| --- | --- | --- | --- |
| `TC-HLT-001` (Liveness & Startup) | `pytest -v tests/test_health.py tests/test_pipeline_health_readiness.py` | **Đạt** | Liveness `200`; readiness phân biệt `disabled` (`503`) và `running` (`200`). |
| `TC-HLT-002` (DB gián đoạn & Phục hồi) | `test_tc_hlt_002_storage_disruption_and_recovery_no_ram_persisted` | **Đạt** | DB lỗi → liveness vẫn `200`, readiness `503` (`NORMALIZATION_DEGRADED`), `raw.committed=0` dù REST `201`; DB lên lại → hồi `200` và commit đủ. |
| `NFR-08` / `TC-ING-016` (Queue đầy & Phục hồi) | `test_nfr_08_queue_full_backpressure_and_recovery` | **Đạt** | Queue đầy → readiness `503` (`QUEUE_FULL`), REST `503`, UDP tăng `udp_queue_full_drops`; drain xong → hồi `200`. |
| Producer lỗi (UDP receiver dừng) | `test_producer_unhealthy_marks_readiness_503` | **Đạt** | Readiness trả `503` (`PRODUCER_UNHEALTHY`). |
| `TC-HLT-003` (An toàn thông tin health) | `test_tc_hlt_003_health_payload_sanitizes_secrets_and_errors` | **Đạt** | Allowlist `last_error`, không lộ DSN/password/token/traceback. |
| `TC-HLT-004` (Delta counters 4 tuyến & 4 tầng) | `test_tc_hlt_004_delta_counters_across_all_routes_and_layers` | **Đạt** | Khớp 100% delta `accepted`/`pending`/`rejected` cho UDP, REST, File Import, File Tailer và `raw.committed = persisted_total + normalized_failed`. |
| Khắc phục review PR #74 lần 3 (`n42_12_udp_check.py` & `udp_buffer_benchmark.py`) | `test_n42_12_udp_check_pass_*`, `test_n42_12_udp_check_fails_*`, `test_udp_buffer_benchmark_separates_socket_errors_*` | **Đạt (4/4)** | Nhận đủ gói + 0 lỗi → PASS; nhận đủ gói + 1 lỗi socket → **FAIL** (`socket_errors=1`, không báo PASS); 1 datagram từ chối → **FAIL** (`rejected_datagrams=1`, `socket_errors=0`); `udp_buffer_benchmark` hiển thị riêng cột `Lỗi socket` và `Lỗi xử lý`, giữ nguyên đối soát datagram. |
| Khắc phục review PR #74 lần 2 (tách lỗi socket UDP khỏi `rejected`) | `test_udp_socket_errors_do_not_increment_rejected`, `test_udp_truly_rejected_datagram_increments_rejected_by_one` | **Đạt (2/2)** | Lỗi socket/mất kết nối (`error_received`, `connection_lost`) và `udp_errors` chỉ tăng `socket_errors` / `processing_errors`, `routes.udp.rejected` giữ nguyên `0`; 1 datagram thực sự bị từ chối chỉ tăng `routes.udp.rejected` đúng `1` và `socket_errors` giữ `0`. |
| Khắc phục review PR #74 lần 1 (FileTailer oversized ×1 & TrackedIngestQueue xả giữa 2 snapshot) | `test_file_tailer_oversized_line_rejected_counted_once`, `test_disabled_normalization_drain_between_snapshots_preserves_route_isolation` | **Đạt (2/2)** | 1 dòng quá cỡ 70 KB ở `FileTailer` chỉ tăng `rejected` đúng `1` (`oversized_lines_dropped=1`); xả queue giữa 2 lần lấy snapshot khi tắt normalization không gán nhầm `pending` giữa `file_import` và `file_tailer`. |
| Khắc phục test phá (ADV1–ADV5, CHAOS 4, ADV_C, ADV_G, L3_2A, HUNT 4) | `test_adv1_*` .. `test_disabled_normalization_stopped_batch_writer_*` trong `tests/test_pipeline_health_readiness.py` | **Đạt (11/11)** | Dùng `RawEvent` thuần (không va chạm `NormalizationStore.append_raw`); không double-count `pending`; `NORMALIZATION_STARTING` (`503`) khi `recovery_complete=False`; đếm đủ `400`/`401`/`403`/`422`/`413`/`429`/`503` kể cả 403 admin ở `/import-file`; báo đủ `PRODUCER_UNHEALTHY`, `BATCH_WRITER_STOPPED` & `QUEUE_FULL`. |
| Hồi quy liên quan (8 file không cần `N42_TEST_DB_DSN`) | `pytest -v tests/test_health.py tests/test_pipeline_health_readiness.py tests/test_normalization_api.py tests/test_normalization_runtime.py tests/test_api_ingest.py tests/test_api_rate_limiting.py tests/test_udp_ingestion.py tests/test_file_tailer.py` | **Đạt (155/155, 0 skipped)** | Chạy không cần `N42_TEST_DB_DSN`. *(Ngoài ra `tests/test_ci_checks.py` đạt `14/14`; nếu chạy thêm file cần Postgres thật như `test_device_auth_channels.py` khi chưa set `N42_TEST_DB_DSN` thì các ca DB sẽ `skipped` theo thiết kế fixture.)* |
| Lint / Format / Bảo mật | `flake8`, `black --check`, `python tools/check_sensitive.py` | **Đạt** | 0 lỗi lint, chuẩn format Black 120, 765 tệp tin sạch dữ liệu nhạy cảm. |
| Diễn tập TimescaleDB 16 thật (Queue đầy + DB gián đoạn + Phục hồi) | Container tạm `timescale/timescaledb:latest-pg16` + `uvicorn app.main:app` (`N42_NORMALIZATION_QUEUE_SIZE=2`) — log tại `live_db_recovery_drill.json` | **Đạt** | Xem bảng đối soát Trước / Trong / Sau sự cố bên dưới. |

### 5.1. Đối soát snapshot Trước / Trong / Sau sự cố trên TimescaleDB 16 thật (`live_db_recovery_drill.json`)

| Giai đoạn | Liveness | Readiness | `unready_reasons` | `udp` (acc/pen/rej/sock_err) | `rest` (acc/pen/rej) | `file_import` (acc/pen/rej) | `file_tailer` (acc/pen/rej) | `raw.committed` / DB `raw_syslogs` | `event.persisted_total` / DB `events` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **1. Khởi động** | `200` | `200` | `[]` | `0 / 0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0` / `0` | `0` / `0` |
| **2. Trước sự cố** *(4 tuyến + 1 reject/tuyến, gồm 1 dòng 70 KB ở FileTailer)* | `200` | `200` | `[]` | `1 / 0 / 1 / 0` | `1 / 0 / 1` | `1 / 0 / 1` | `1 / 0 / 1` *(oversized=1)* | `4` / `4` | `4` / `4` |
| **3. Trong sự cố** *(`docker stop` + đầy queue `2/2`, phát hiện sau `0.44s`; REST tràn trả `503`, UDP tràn drop)* | `200` | `503` | `["NORMALIZATION_DEGRADED", "QUEUE_FULL"]` | `1 / 0 / 2 / 0` *(+1 drop)* | `4 / 3 / 2` *(+3 RAM ACK gồm 1 in-flight + 2 queue, +1 503)* | `1 / 0 / 1` | `1 / 0 / 1` | `4` *(không tăng từ RAM ACK)* | `4` *(db_retries=1)* |
| **4. Sau phục hồi** *(`docker start`, hồi sau `1.17s`, xả đủ 3 pending + 1 REST mới `201`)* | `200` | `200` | `[]` | `1 / 0 / 2 / 0` | `5 / 0 / 2` | `1 / 0 / 1` | `1 / 0 / 1` | `8` / `8` | `8` / `8` |
