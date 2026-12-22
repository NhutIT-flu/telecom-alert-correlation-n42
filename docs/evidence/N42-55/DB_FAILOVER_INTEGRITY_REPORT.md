# Báo cáo Toàn vẹn Dữ liệu khi Cơ sở Dữ liệu Gián đoạn và Phục hồi (N42-55)

- **Ticket:** `N42-55` — `[BE2] [Lưu trữ] - Kiểm tra toàn vẹn dữ liệu khi cơ sở dữ liệu gián đoạn`
- **Nhánh:** `feature/N42-55-db-failover-integrity` (commit nền: `dfc5971`)
- **Truy vết:** `FR-06`, `AC-07`, `NFR-07`, `NFR-08`, `TC-INT-003`, `TC-PERF-006`
- **Phạm vi BE2:** Đường ghi Storage v2 (`BatchInsertWorker` / `TimescaleBatchEventStore`, và kiểm chứng bổ sung `NormalizationRuntime` / `NormalizationStore`)
- **Môi trường kiểm chứng:** Windows 11, Python `3.14.3`, `pytest 9.1.1`, Docker Desktop với image `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731`, lược đồ `docker/migrations/20261201_n42_storage_v2_fresh.sql`

---

## 1. Tóm tắt kết quả kiểm chứng

| Hạng mục | Phạm vi / Công cụ | Kết quả | Ghi chú |
|---|---|---|---|
| **Bộ test đơn vị & tích hợp N42-31 nền** | `pytest tests/test_batch_insert_worker.py tests/test_batch_insert_timescaledb_integration.py -q` | **35 passed** (38.42s) | Chạy trên code hiện tại trước khi bổ sung N42-55 |
| **Bộ test toàn vẹn gián đoạn DB (N42-55)** | `pytest tests/test_n42_55_db_failover_integrity.py -v` | **5 passed** (49.82s) | Container TimescaleDB cô lập từng ca test |
| **Thực nghiệm gián đoạn DB 5 phút** | `python docs/evidence/N42-55/run_5min_outage_drill.py --managed-container --container n42-55-drill-db --outage-seconds 300` | **PASS** (ngắt `301.38s`, phục hồi `1.185s`, `150/150` bản ghi khớp, `0` thiếu, `0` trùng) | Dùng container lab cô lập `n42-55-drill-db` (cùng image/schema với `n42-db`) |
| **Lint & Format & Secret Scan** | `flake8`, `black --check`, `python tools/check_sensitive.py .` | **PASS** (`0` lỗi lint, `723` tệp an toàn) | Không lộ credential/DSN thật |
| **Kiểm chứng `TC-INT-003` qua `n42-app` HTTP API** | `docker restart n42-app` + `GET /api/v1/events` | **Chưa chạy** | `n42-app` chưa dựng trong phiên làm việc này |

---

## 2. Kết quả kiểm thử tự động trên TimescaleDB cô lập (`tests/test_n42_55_db_failover_integrity.py`)

| Ca kiểm thử | Tình huống mô phỏng | Kỳ vọng (Expected) | Kết quả thực tế (Actual) | Trạng thái |
|---|---|---|---|---|
| `test_n42_55_batch_worker_outage_rollback_and_recovery_reconciles_ids` | Ngắt kết nối DB (`OperationalError`) ngay lúc `INSERT INTO public.events` khi đang ghi lô (`batch_size=3`, 6 bản tin), sau đó DB phục hồi | Giao dịch lỗi rollback sạch, worker tự ghi lại khi DB lên lại; đối soát `raw_id`, `creator_raw_id`, `(id, received_at)` và `correlation_scope='live'` khớp 100% | `persisted_total == 6`, `failed_events_total == 0`, `unpersisted_count == 0`; `raw_syslogs` và `events` đều có 6 dòng khớp từng locator | **PASS** |
| `test_n42_55_commit_unknown_after_commit_reconciles_without_duplicates` | Mất phản hồi ngay sau `COMMIT` ở Tx2 (`lost connection immediately after COMMIT`, `batch_size=2`) | Worker retry và đối soát trạng thái `raw_syslogs` trên DB, không chèn trùng bản ghi | `persisted_total == 2`, `reconciled_duplicates_total >= 1`, `unpersisted_count == 0`; DB giữ đúng 2 `raw_syslogs` và 2 `events`; `reconcile_commit_unknown` trả về `"success"` | **PASS** |
| `test_n42_55_queue_full_outage_shutdown_and_restart_pending_recovery` | Ca biên hàng đợi đầy (`max_buffer_size=4`, `batch_size=2`, `max_retries=1`), đẩy 6 bản tin khi DB ngắt kết nối rồi dừng tiến trình RAM (`stop()`), sau đó DB phục hồi với 4 bản ghi `pending` | `ShutdownReport` công bố chính xác dữ liệu chưa bền vững trong RAM; worker mới phục hồi đủ `raw_syslogs` `pending` | `persisted_total == 0`, `report.unpersisted_count == 6` (`buffer + queue`); sau phục hồi `recovered_pending_total == 4`, `persisted_total == 4`, 100% `raw_id` khớp | **PASS** |
| `test_n42_55_restart_pending_recovery_respects_correlation_scope` | Chèn sẵn `raw_syslogs` `pending` ở `live` và `replay:n42-55-scope-test`, khởi động worker ở `live` | Chỉ phục hồi `live`, giữ nguyên `replay:*` ở `pending` | `live`: 1 `raw_syslogs` (`success`) + 1 `events` (`creator_raw_id == live_raw_id`); `replay:n42-55-scope-test`: vẫn `pending`, `0` `events` | **PASS** |
| `test_n42_55_normalization_runtime_degraded_and_recovery_storage_v2` | Kiểm thử `NormalizationRuntime` + `NormalizationStore` gặp `OperationalError` ở `append_raw` rồi phục hồi | Runtime tự phục hồi, hoàn tất 2 sự kiện trên Storage v2 với `id == raw_id == creator_raw_id` | `raw_committed == 2`, `normalized_success + normalized_partial == 2`, 2 `raw_syslogs` và 2 `events` khớp locator & scope | **PASS** |

---

## 3. Kết quả thực nghiệm gián đoạn DB 5 phút (`docs/evidence/N42-55/outage_5min_result.json`)

### 3.1. Cấu hình `BatchWriterConfig` mặc định sử dụng trong bài đo
- `batch_size`: `100`
- `flush_interval_seconds`: `1.0`
- `max_retries`: `3`
- `retry_backoff_seconds`: `0.5`
- `effective_max_buffer_size`: `1000`
- `shutdown_timeout_seconds`: `10.0`
- `correlation_scope`: `replay:n42-55-drill-e29011e7`

### 3.2. Mốc thời gian và trạng thái hàng đợi / bộ đếm
- **Trước gián đoạn:** Đẩy `100` bản tin vào hàng đợi; trước lúc ngắt DB đã commit `1` lô (`persisted_total = 100`).
- **Mốc ngắt DB (`docker stop n42-55-drill-db`):** `2026-12-22T14:50:03.528620+00:00`.
- **Trong lúc DB gián đoạn (`301.38s`):** Đẩy tiếp `50` bản tin vào hàng đợi. Worker rút từ `asyncio.Queue` vào `_buffer` (`queue_size = 0`), giữ nguyên 50 bản tin trong RAM và retry định kỳ (mỗi vòng 4 lần thử: `0.5s` / `1.0s` / `2.0s` -> `Connection refused`).
- **Mốc DB phục hồi (`docker start n42-55-drill-db` + `pg_isready`):** `2026-12-22T14:55:04.911938+00:00`.
- **Thời gian worker phục hồi & xả hết tồn đọng:** `1.185` giây.

### 3.3. Bảng đối soát ID sau phục hồi

| Chỉ số đối soát | Giá trị thực tế | Kỳ vọng |
|---|---|---|
| Tổng bản tin gửi (`sent_total`) | `150` (`100` trước ngắt + `50` trong lúc ngắt) | `150` |
| `worker_persisted_total` | `150` | `150` |
| `shutdown_unpersisted_count` | `0` | `0` |
| `db_raw_syslogs_total` (`parse_status = 'success'`) | `150` | `150` |
| `db_events_total` | `150` | `150` |
| `missing_count` | `0` | `0` |
| `duplicate_count` | `0` | `0` |
| `locator_match` (`raw_id == creator_raw_id` và `(event_id, event_received_at) == (id, received_at)`) | `true` | `true` |

> [!NOTE]
> Trong thời gian DB gián đoạn 5 phút, `worker_failed_events_total` được ghi nhận là `50` do batch 50 bản tin vượt quá `max_retries=3` ở vòng thử đầu tiên; tuy nhiên cả 50 bản tin vẫn được giữ an toàn trong `_buffer` của `BatchInsertWorker` và đã được ghi thành công toàn bộ xuống TimescaleDB ngay khi DB phục hồi (`150/150` bản ghi hợp lệ, `0` mất, `0` trùng). Nếu tiến trình Python dừng đột ngột trong lúc DB đang gián đoạn trước khi ghi được vào `raw_syslogs`, dữ liệu đang nằm trong RAM (`_buffer` / `queue`) sẽ bị mất — giới hạn này được công bố qua `ShutdownReport.unpersisted_ids`.

---

## 4. Rà soát môi trường & điểm còn mở
- **Lưu ý môi trường host:** Trên máy thực nghiệm, container `n42-db` đang chạy nhưng không publish port `5432` ra host (`docker port n42-db` rỗng), đồng thời port `5432` trên host đang do tiến trình cục bộ PID `8012` giữ. Do đó bài đo 5 phút đã chạy trên container TimescaleDB cô lập `n42-55-drill-db` dùng cùng image/digest và migration `20261201_n42_storage_v2_fresh.sql`.
- **Phần chưa kiểm chứng:** Luồng qua `n42-app` HTTP API (`TC-INT-003`) chưa chạy vì `n42-app` chưa dựng trong môi trường hiện tại.

