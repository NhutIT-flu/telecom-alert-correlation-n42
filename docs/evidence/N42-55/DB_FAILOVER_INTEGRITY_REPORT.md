# Báo cáo Toàn vẹn Dữ liệu khi Cơ sở Dữ liệu Gián đoạn và Phục hồi (N42-55)

- **Ticket:** `N42-55` — `[BE2] [Lưu trữ] - Kiểm tra toàn vẹn dữ liệu khi cơ sở dữ liệu gián đoạn`
- **Nhánh:** `feature/N42-55-db-failover-integrity` (commit nền trước bản sửa: `bb784ae`)
- **Truy vết:** `FR-06`, `AC-07`, `NFR-07`, `NFR-08`, `TC-INT-003`, `TC-PERF-006`
- **Phạm vi BE2:** Đường ghi Storage v2 — `NormalizationRuntime` / `NormalizationStore` (pipeline tích hợp hiện tại) và `BatchInsertWorker` / `TimescaleBatchEventStore` (N42-31)
- **Môi trường kiểm chứng:** Windows 11, Python `3.14.3`, `pytest 9.1.1`, Docker Desktop với image `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731`, lược đồ `docker/migrations/20261201_n42_storage_v2_fresh.sql` (và `20261213_n42_67_events_query_index.sql` cho ca `TC-INT-003`)

---

## 1. Tóm tắt kết quả kiểm chứng

| Hạng mục | Phạm vi / Công cụ | Kết quả | Ghi chú |
|---|---|---|---|
| **Bộ test toàn vẹn gián đoạn DB & TC-INT-003 (N42-55)** | `pytest tests/test_n42_55_db_failover_integrity.py -v` | **8 passed** (85.81s) | Container TimescaleDB cô lập từng ca test; đối soát từng ID theo manifest cố định |
| **Thực nghiệm gián đoạn DB 5 phút — `NormalizationRuntime` (pipeline hiện tại)** | `python docs/evidence/N42-55/run_5min_outage_drill.py --pipeline normalization --managed-container --outage-seconds 300 --output docs/evidence/N42-55/outage_5min_normalization_result.json` | **PASS** (ngắt `301.48s`, phục hồi `3.134s`, `150/150` ID khớp, `0` thiếu, `0` trùng, `0` ngoài manifest) | Ghi nhận `state: "degraded"` trong lúc ngắt DB, `state: "running"` sau phục hồi, `shutdown_uncommitted: 0` |
| **Thực nghiệm gián đoạn DB 5 phút — `BatchInsertWorker` (N42-31)** | `python docs/evidence/N42-55/run_5min_outage_drill.py --managed-container --container n42-55-drill-db --outage-seconds 300` | **PASS** (ngắt `301.38s`, phục hồi `1.185s`, `150/150` bản ghi khớp, `0` thiếu, `0` trùng) | Lưu tại [outage_5min_result.json](file:///c:/Project/DATN-VNPT%20Net1/telecom-alert-correlation-n42/docs/evidence/N42-55/outage_5min_result.json) |
| **Lint & Format & Secret Scan** | `flake8`, `black --check`, `python tools/check_sensitive.py .` | **PASS** (`0` lỗi lint, `726` tệp an toàn) | Không lộ credential/DSN thật |

---

## 2. Khắc phục theo Request Changes của Technical Lead

1. **An toàn vòng đời container DB ([run_5min_outage_drill.py](file:///c:/Project/DATN-VNPT%20Net1/telecom-alert-correlation-n42/docs/evidence/N42-55/run_5min_outage_drill.py)):**
   - Sinh tên container cô lập duy nhất `n42-55-drill-<run_id>` khi `--managed-container` dùng tên mặc định, tránh trùng `n42-db`.
   - Biến `created_container` chỉ được gán **sau khi** `docker run` thành công; khối `finally` chỉ `docker rm -f -v` trên `created_container`.
   - Khi chạy với container DB bên ngoài (`stopped_external_container`), khối `finally` luôn `docker start` + chờ `pg_isready` để khôi phục DB nếu bài đo lỗi giữa chừng.
2. **Đối soát từng ID đầu vào theo manifest cố định:**
   - Tạo manifest đầu vào trước khi bơm dữ liệu (`_build_manifest` và `_assert_manifest_reconciled`), đối soát từng bản tin với `raw_id`, `creator_raw_id`, locator `(id, received_at)`, `correlation_scope` và `raw_payload`.
   - Tính riêng `missing_ids`, `duplicate_ids`, `unexpected_raw_ids`, `unexpected_event_ids`, `locator_mismatch_ids`, `scope_mismatch_ids`, `payload_mismatch_ids`, `status_invalid_ids`. Script trả exit code `1` nếu bất kỳ tiêu chí toàn vẹn nào không đạt.
3. **Kiểm chứng đầy đủ `NormalizationRuntime` + Storage v2 & `TC-INT-003`:**
   - Bổ sung bài đo gián đoạn 5 phút trên `NormalizationRuntime` ([outage_5min_normalization_result.json](file:///c:/Project/DATN-VNPT%20Net1/telecom-alert-correlation-n42/docs/evidence/N42-55/outage_5min_normalization_result.json)).
   - Bổ sung 3 ca `pytest` mới: rollback/commit-unknown/pending recovery trên `NormalizationRuntime`, hàng đợi đầy (`QueueFull`) + `shutdown_uncommitted` trên `NormalizationRuntime`, và luồng `TC-INT-003` (`UDP -> NormalizationRuntime -> TimescaleDB -> restart create_app() -> GET /api/health & GET /api/v1/events`).

---

## 3. Kết quả kiểm thử tự động (`tests/test_n42_55_db_failover_integrity.py`)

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

---

## 4. Kết quả thực nghiệm gián đoạn DB 5 phút — `NormalizationRuntime`

- **File kết quả:** [outage_5min_normalization_result.json](file:///c:/Project/DATN-VNPT%20Net1/telecom-alert-correlation-n42/docs/evidence/N42-55/outage_5min_normalization_result.json)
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

---

## 5. Rà soát môi trường
- Trên máy thực nghiệm, container `n42-db` không publish port `5432` ra host và port `5432` trên host đang do tiến trình cục bộ giữ, nên cả hai bài đo 5 phút đều chạy trên container TimescaleDB cô lập (`--managed-container`) dùng cùng image/digest và migration `20261201_n42_storage_v2_fresh.sql`.
