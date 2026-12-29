# Báo cáo Toàn vẹn Dữ liệu khi Cơ sở Dữ liệu Gián đoạn và Phục hồi (N42-55)

- **Ticket:** `N42-55` — `[BE2] [Lưu trữ] - Kiểm tra toàn vẹn dữ liệu khi cơ sở dữ liệu gián đoạn` ([Jira N42-55](https://nhutp2945-1793259952237.atlassian.net/browse/N42-55) · [PR #69](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/69))
- **Nhánh:** `feature/N42-55-db-failover-integrity`
- **Các mốc commit (SHA) kiểm chứng:**
  - `dfc5971`: Commit gốc nhánh `main` trước khi tách nhánh.
  - `bb784ae`: Vòng 1 — bộ kiểm thử ban đầu và bài đo gián đoạn 5 phút trên `BatchInsertWorker` ([outage_5min_result.json](./outage_5min_result.json)).
  - `75b4a26`: Vòng 2 — bổ sung đối soát từng ID theo manifest cố định, `TC-INT-003` và bài đo gián đoạn 5 phút trên `NormalizationRuntime` ([outage_5min_normalization_result.json](./outage_5min_normalization_result.json)).
  - Bản sửa vòng 3 (trên nền `75b4a26`): khắc phục dọn dẹp container khi khởi tạo DB thất bại giữa chừng bằng `ManagedContainerLease` trong [run_5min_outage_drill.py](./run_5min_outage_drill.py) và bổ sung 4 ca kiểm thử vòng đời container vào [test_n42_55_db_failover_integrity.py](../../../tests/test_n42_55_db_failover_integrity.py) (tổng cộng **12/12 passed**).
- **Truy vết:** `FR-06`, `AC-07`, `NFR-07`, `NFR-08`, `TC-INT-003`, `TC-PERF-006`
- **Phạm vi BE2:** Đường ghi Storage v2 — `NormalizationRuntime` / `NormalizationStore` (pipeline tích hợp hiện tại) và `BatchInsertWorker` / `TimescaleBatchEventStore` (N42-31)
- **Môi trường kiểm chứng:** Windows 11, Python `3.14.3`, `pytest 9.1.1`, Docker Desktop với image `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731`, lược đồ [20261201_n42_storage_v2_fresh.sql](../../../docker/migrations/20261201_n42_storage_v2_fresh.sql) (và [20261213_n42_67_events_query_index.sql](../../../docker/migrations/20261213_n42_67_events_query_index.sql) cho ca `TC-INT-003`)

---

## 1. Tóm tắt kết quả kiểm chứng

| Hạng mục | Phạm vi / Công cụ | Kết quả | Ghi chú |
|---|---|---|---|
| **Bộ test toàn vẹn gián đoạn DB, TC-INT-003 & vòng đời container (N42-55)** | `pytest tests/test_n42_55_db_failover_integrity.py -v` | **12 passed** (`104.80s`) | Container TimescaleDB cô lập từng ca test; đối soát từng ID theo manifest cố định; xác nhận `0` container thử nghiệm bị bỏ lại khi khởi tạo lỗi |
| **Thực nghiệm gián đoạn DB 5 phút — `NormalizationRuntime` (pipeline hiện tại, SHA `75b4a26`)** | `python docs/evidence/N42-55/run_5min_outage_drill.py --pipeline normalization --managed-container --outage-seconds 300 --output docs/evidence/N42-55/outage_5min_normalization_result.json` | **PASS** (ngắt `301.48s`, phục hồi `3.134s`, `150/150` ID khớp, `0` thiếu, `0` trùng, `0` ngoài manifest) | Ghi nhận `state: "degraded"` trong lúc ngắt DB, `state: "running"` sau phục hồi, `shutdown_uncommitted: 0`; lưu tại [outage_5min_normalization_result.json](./outage_5min_normalization_result.json) |
| **Thực nghiệm gián đoạn DB 5 phút — `BatchInsertWorker` (N42-31, SHA `bb784ae`)** | `python docs/evidence/N42-55/run_5min_outage_drill.py --managed-container --container n42-55-drill-db --outage-seconds 300` | **PASS** (ngắt `301.38s`, phục hồi `1.185s`, `150/150` bản ghi khớp, `0` thiếu, `0` trùng) | Lưu tại [outage_5min_result.json](./outage_5min_result.json) |
| **Lint & Format & Secret Scan** | `flake8`, `black --check`, `python tools/check_sensitive.py .` | **PASS** (`0` lỗi lint, `726` tệp an toàn) | Không lộ credential/DSN thật; toàn bộ liên kết trong báo cáo dùng đường dẫn tương đối |

---

## 2. Các nội dung đã hoàn thiện qua các vòng Review của Technical Lead

1. **An toàn tuyệt đối cho vòng đời container DB ([run_5min_outage_drill.py](./run_5min_outage_drill.py)):**
   - Bổ sung lớp `ManagedContainerLease`: ghi nhận container ID/name thuộc lần kiểm thử **ngay lập tức sau khi lệnh `docker run` trả về thành công**, trước khi chạy `_wait_db_healthy`, áp migration SQL hay kiểm tra kết nối TCP.
   - Bọc toàn bộ các bước khởi tạo sau `docker run` trong `try ... except BaseException:` kết hợp `container_lease.cleanup()` ở khối `finally` bên ngoài: đảm bảo container thử nghiệm luôn được dọn sạch (`docker rm -f -v` đúng 1 lần) dù thất bại ở bước health check, migration Storage v2 hay kết nối TCP.
   - Khi `docker run` thất bại (ví dụ trùng tên với container DB đã tồn tại), `ManagedContainerLease` chưa được đăng ký nên `cleanup()` là no-op, bảo vệ tuyệt đối container đang có.
   - Khi chạy với container DB bên ngoài (`stopped_external_container`), khối `finally` luôn `docker start` + chờ `pg_isready` để khôi phục DB nếu bài đo lỗi giữa chừng.
2. **Đối soát từng ID đầu vào theo manifest cố định:**
   - Tạo manifest đầu vào trước khi bơm dữ liệu (`_build_manifest` và `_assert_manifest_reconciled`), đối soát từng bản tin với `raw_id`, `creator_raw_id`, locator `(id, received_at)`, `correlation_scope` và `raw_payload`.
   - Tính riêng `missing_ids`, `duplicate_ids`, `unexpected_raw_ids`, `unexpected_event_ids`, `locator_mismatch_ids`, `scope_mismatch_ids`, `payload_mismatch_ids`, `status_invalid_ids`. Script trả exit code `1` nếu bất kỳ tiêu chí toàn vẹn nào không đạt.
3. **Kiểm chứng đầy đủ `NormalizationRuntime` + Storage v2 & `TC-INT-003`:**
   - Thực nghiệm gián đoạn 5 phút trên `NormalizationRuntime` ([outage_5min_normalization_result.json](./outage_5min_normalization_result.json)).
   - Kiểm thử tự động đầy đủ cho cả `NormalizationRuntime`, `BatchInsertWorker`, `TC-INT-003` và 4 ca lỗi khởi tạo/trùng tên container trong [test_n42_55_db_failover_integrity.py](../../../tests/test_n42_55_db_failover_integrity.py).

---

## 3. Kết quả 12 ca kiểm thử tự động ([test_n42_55_db_failover_integrity.py](../../../tests/test_n42_55_db_failover_integrity.py))

| Ca kiểm thử | Tình huống mô phỏng | Kết quả thực tế (Actual) | Trạng thái |
|---|---|---|---|
| `test_n42_55_batch_worker_outage_rollback_and_recovery_reconciles_ids` | Ngắt kết nối DB (`OperationalError`) lúc `INSERT INTO public.events` (`batch_size=3`, 6 bản tin) rồi phục hồi | Rollback sạch, tự ghi lại khi DB lên lại; đối soát 6/6 manifest khớp `raw_id`, `creator_raw_id`, `(id, received_at)`, `correlation_scope='live'` | **PASS** |
| `test_n42_55_commit_unknown_after_commit_reconciles_without_duplicates` | Mất phản hồi ngay sau `COMMIT` ở Tx2 (`batch_size=2`) | `persisted_total == 2`, `reconciled_duplicates_total >= 1`, `0` trùng; `reconcile_commit_unknown` trả `"success"` | **PASS** |
| `test_n42_55_queue_full_outage_shutdown_and_restart_pending_recovery` | Ca biên `max_buffer_size=4` khi DB gián đoạn, dừng RAM và phục hồi `raw_syslogs` `pending` | `unpersisted_count == 6` khi dừng RAM; sau phục hồi `recovered_pending_total == 4`, đối soát 4/4 `raw_id` khớp | **PASS** |
| `test_n42_55_restart_pending_recovery_respects_correlation_scope` | Chèn `raw_syslogs` `pending` ở `live` và `replay:n42-55-scope-test`, restart worker `live` | Chỉ phục hồi `live`, giữ nguyên `replay:*` ở `pending` | **PASS** |
| `test_n42_55_normalization_runtime_degraded_and_recovery_storage_v2` | `NormalizationRuntime` gặp `OperationalError` ở `append_raw` rồi phục hồi | Quan sát được `state == "degraded"`, sau phục hồi hoàn tất 3/3 manifest với `id == raw_id == creator_raw_id` | **PASS** |
| `test_n42_55_normalization_runtime_rollback_commit_unknown_and_pending_recovery` | `NormalizationRuntime`: rollback `finalize`, mất phản hồi sau `COMMIT` trên `finalize` và phục hồi `pending` | Idempotent, `shutdown_uncommitted == 0`, đối soát 2/2 manifest khớp `raw_id` và `event_id` | **PASS** |
| `test_n42_55_normalization_runtime_queue_full_rejected_and_shutdown_uncommitted` | `NormalizationRuntime` với `queue_size=2` khi DB gián đoạn (`degraded`), đẩy 5 bản tin | Ghi nhận đủ số bản tin bị từ chối (`QueueFull`), `shutdown_uncommitted == len(accepted_ids)`, DB có `0` dòng | **PASS** |
| `test_n42_55_tc_int_003_udp_to_db_restart_rest_api` | `TC-INT-003`: gửi 20 bản tin UDP thật -> `NormalizationRuntime` -> TimescaleDB -> restart `create_app()` -> REST API | `GET /api/health` trả `200 UP`, `GET /api/v1/events` trả đủ 20/20 bản tin với đủ 20 marker `n42-55-int003-00..19`, `0` thiếu, `0` trùng | **PASS** |
| `test_n42_55_drill_cleanup_when_health_check_fails` | Tạo container Docker thật thành công nhưng `health_timeout_seconds=0.0` gây `TimeoutError` | `lease.container_ref is None`, `docker ps -a` xác nhận `0` container thử nghiệm còn sót | **PASS** |
| `test_n42_55_drill_cleanup_when_storage_v2_migration_fails` | Tạo container và health check thành công nhưng đường dẫn SQL migration lỗi gây `CalledProcessError` | `lease.container_ref is None`, `docker ps -a` xác nhận `0` container thử nghiệm còn sót | **PASS** |
| `test_n42_55_drill_cleanup_when_tcp_connection_fails` | Tạo container, health check và migration thành công nhưng kết nối TCP lỗi gây `TimeoutError` | `lease.container_ref is None`, `docker ps -a` xác nhận `0` container thử nghiệm còn sót | **PASS** |
| `test_n42_55_drill_protects_existing_container_on_duplicate_name` | Tạo sẵn container sentinel rồi gọi `run_drill(..., managed_container=True)` trùng tên | `docker run` báo lỗi trùng tên; `docker inspect` xác nhận container sentinel giữ nguyên `Id` và trạng thái `Running=true` (không bị xóa nhầm) | **PASS** |

---

## 4. Kết quả thực nghiệm gián đoạn DB 5 phút — `NormalizationRuntime`

- **File kết quả:** [outage_5min_normalization_result.json](./outage_5min_normalization_result.json) (chạy tại commit `75b4a26`)
- **Container & Scope:** `n42-55-drill-d052e9a7` (`--managed-container`), `correlation_scope = replay:d052e9a7-9b5a-4cdf-bdc6-04c186a7cc1e`
- **Cấu hình:** `queue_size = 1000`, `retry_base = 0.5`
- **Mốc thời gian:**
  - Trước ngắt DB: `100` bản tin vào `runtime.queue`, đã chuẩn hóa & commit `100/100` (`state = "running"`).
  - Ngắt DB (`docker stop`): `2026-12-23T13:26:12.411770+00:00`.
  - Trong lúc DB gián đoạn (`301.48s`): đẩy tiếp `50` bản tin vào hàng đợi. Runtime chuyển sang `state = "degraded"` (`observed_degraded = true`), `coverage_state = "unsafe"`, `queue_depth = 49` (1 bản tin in-flight + 49 bản tin chờ trong `ReceiptQueue`), `rejected_count = 0`.
  - DB phục hồi (`docker start` + `pg_isready`): `2026-12-23T13:31:13.892659+00:00`.
  - Thời gian runtime phục hồi & xử lý hết hàng đợi: `3.134` giây (`post_recovery_state = "running"`, `shutdown_uncommitted = 0`).
- **Đối soát từng ID theo manifest (`150` bản tin):**
  - `db_raw_syslogs_total = 150` (`parse_status = 'partial': 150`), `db_events_total = 150`
  - `missing_count = 0`, `duplicate_count = 0`, `unexpected_count = 0`
  - `locator_mismatch_ids = []`, `scope_mismatch_ids = []`, `payload_mismatch_ids = []`, `status_invalid_ids = []`
  - `locator_match = true`, `integrity_passed = true`

> [!NOTE]
> **Giải trình về 150 bản tin có `parse_status = 'partial'`:** Bài thực nghiệm sử dụng 150 bản tin syslog Cisco IOS XR giả lập từ dải IP `192.0.2.x` trên container TimescaleDB sạch (chưa seed trước bản ghi thiết bị tương ứng trong `public.devices` và không bật `device_cache`). Do chưa ánh xạ `device_id` trong danh mục thiết bị, bộ chuẩn hóa gán `normalization_status / parse_status = 'partial'`. Theo hợp đồng lược đồ Storage v2 (`CHECK (normalization_status IN ('success', 'partial'))`), các bản tin `partial` vẫn thực thi trọn vẹn cả hai bước giao dịch (`append_raw` vào `public.raw_syslogs` và `finalize` chèn `public.events` kèm khóa ngoại hai chiều `creator_raw_id` ↔ `(event_id, event_received_at)`), do đó được sử dụng hợp lệ để kiểm chứng tính toàn vẹn lưu trữ, khả năng phục hồi và đối soát ID không mất/trùng khi DB gián đoạn.

---

## 5. Rà soát môi trường
- Trên máy thực nghiệm, container `n42-db` không publish port `5432` ra host và port `5432` trên host đang do tiến trình cục bộ giữ, nên cả hai bài đo 5 phút đều chạy trên container TimescaleDB cô lập (`--managed-container`) dùng cùng image/digest và migration [20261201_n42_storage_v2_fresh.sql](../../../docker/migrations/20261201_n42_storage_v2_fresh.sql).
- Kiểm tra `docker ps -a` sau khi chạy toàn bộ 12 ca kiểm thử xác nhận không còn bất kỳ container thử nghiệm `n42-55-*` nào bị bỏ lại.
