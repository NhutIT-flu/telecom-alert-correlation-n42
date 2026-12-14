# N42-67 — Bằng chứng hiệu năng & Mẫu đối soát API Truy vấn Sự kiện

- **Ticket:** `N42-67` (`[BE2] [API cảnh báo] - Cung cấp API truy vấn danh sách cảnh báo cho giao diện`)
- **Nhánh Git:** `feature/N42-67-event-list-query-api`
- **Truy vết:** `FR-07/11 · AC-03 · AC-04 · TC-UI-002/003 · TC-PERF-008`
- **Lược đồ & Migration:**
  - `docker/migrations/20261201_n42_storage_v2_fresh.sql` (`public.events`, `PRIMARY KEY (id, received_at)`, hypertable theo `received_at`)
  - `docker/migrations/20261213_n42_67_events_query_index.sql` (thêm cột sinh `effective_ts TIMESTAMPTZ GENERATED ALWAYS AS (COALESCE(event_time, received_at)) STORED` cùng partial index `idx_events_live_effective_ts_v2` và `idx_events_live_hostname_effective_ts_v2` cho `WHERE correlation_scope = 'live'`)
  - `docker/init-db.sql` (nạp migration khi khởi tạo DB mới)

## 1. Tối ưu đường phân trang mặc định (loại bỏ bước `Sort` toàn tập)

1. **Nguyên nhân trước khi sửa (`bf44edb`):**
   - `COALESCE(e.event_time, e.received_at)` không có thống kê cột gốc trên hypertable nên planner ước lượng sai số dòng (`~25` thay vì `5.000`) và chọn `Append → Sort (5.000 / 4.950 dòng) → Limit 51`.
2. **Giải pháp đã triển khai:**
   - Migration `20261213_n42_67_events_query_index.sql` bổ sung cột `effective_ts` (`GENERATED ALWAYS AS (COALESCE(event_time, received_at)) STORED`) và partial B-tree index `(effective_ts DESC, received_at DESC, id DESC) WHERE correlation_scope = 'live'`.
   - `EventReadStore._build_list_query` truy vấn trực tiếp `e.effective_ts` giữ nguyên thứ tự và keyset cursor `(e.effective_ts, e.received_at, e.id) < (%s, %s, %s::uuid)`.
   - Planner chuyển sang **`Limit → Merge Append → Index Scan`** trên từng chunk: chỉ đọc **51 dòng** ở chunk mới nhất + **1 dòng** peek ở các chunk còn lại (**0 dòng vào `Sort`**).

## 2. Kết quả đo đa chunk (`EXPLAIN (ANALYZE, BUFFERS)`) — Trước & Sau khi sửa

- **Môi trường:** Docker image `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731`
- **Phiên bản DB thực tế:** PostgreSQL `16.15`, TimescaleDB `2.31.0`
- **Tập dữ liệu đo:** `5.000` bản ghi `public.events` (`correlation_scope = 'live'`), giãn cách `1 phút/bản ghi` (`2026-12-01T00:00:00Z` .. `2026-12-04T11:19:00Z`), trải trên **5 chunk** (`_hyper_1_1_chunk` [5 dòng test trước đó], `_hyper_1_2_chunk` [1.440], `_hyper_1_3_chunk` [1.440], `_hyper_1_4_chunk` [1.440], `_hyper_1_5_chunk` [680]), trong đó **10% (`500` dòng)** có `event_time IS NULL` (`time_status = 'unknown'`, lọc/sắp xếp theo `received_at`).
- **Lệnh chạy:** `python -m pytest tests/test_events_query_api.py tests/test_events_query_timescaledb_integration.py tests/test_event_contract.py -v -s`

| Kịch bản (`limit=50`, đúng SQL `EventReadStore._build_list_query`) | Plan TRƯỚC (`bf44edb`) | Plan SAU | Số dòng vào `Sort` (TRƯỚC → SAU) | Số dòng thực đọc (SAU) | `shared hit` (TRƯỚC → SAU) | DB Execution (TRƯỚC → SAU) | HTTP API (SAU) |
|---|---|---|---|---:|---:|---:|---:|
| Trang 1 (`page1`) | `Append → Sort → Limit` (`Seq Scan`) | `Merge Append → Index Scan` (`idx_events_live_effective_ts_v2`) | `5.000` → **`0`** | `54` (`51` + 3 peek) | `143` → **`14`** | `3.448 ms` → **`0.136 ms`** | `54.64 ms` |
| Trang 2 (`page2_cursor`) | `Append → Sort → Limit` (`Seq Scan`) | `Merge Append → Index Scan` (`idx_events_live_effective_ts_v2`) | `4.950` → **`0`** | `54` (`51` + 3 peek) | `137` → **`15`** | `3.330 ms` → **`0.165 ms`** | `45.18 ms` |
| Lọc `hostname=r-perf-05` | `Append → Sort → Limit` | `Merge Append → Index Scan` (`idx_events_live_hostname_effective_ts_v2`) | `250` → **`0`** | `53` (`34 + 17` + 2 peek) | `—` → **`39`** | `—` → **`0.198 ms`** | `53.48 ms` |

### 2.1. `EXPLAIN (ANALYZE, BUFFERS)` — Trang 1 (`page1`) TRƯỚC vs SAU

**TRƯỚC (`5.000` dòng vào `Sort`, `shared hit=143`, `3.448 ms`):**
```text
Limit  (cost=225.54..225.61 rows=25 width=140) (actual time=3.375..3.382 rows=51 loops=1)
  Buffers: shared hit=143
  ->  Sort  (cost=225.54..225.61 rows=25 width=140) (actual time=3.373..3.379 rows=51 loops=1)
        Sort Method: top-N heapsort  Memory: 51kB
        ->  Append  (actual time=0.015..1.305 rows=5000 loops=1)
              ->  Seq Scan on _hyper_1_1_chunk e_1 (rows=0)
              ->  Seq Scan on _hyper_1_2_chunk e_2 (rows=1440)
              ->  Seq Scan on _hyper_1_3_chunk e_3 (rows=1440)
              ->  Seq Scan on _hyper_1_4_chunk e_4 (rows=1440)
              ->  Seq Scan on _hyper_1_5_chunk e_5 (rows=680)
Execution Time: 3.448 ms
```

**SAU (`Merge Append`, `0` dòng vào `Sort`, `shared hit=14`, `0.136 ms`):**
```text
Limit  (cost=1.30..5.35 rows=51 width=138) (actual time=0.055..0.069 rows=51 loops=1)
  Buffers: shared hit=14
  ->  Merge Append  (cost=1.30..399.16 rows=5001 width=138) (actual time=0.054..0.066 rows=51 loops=1)
        Sort Key: e.effective_ts DESC, e.received_at DESC, e.id DESC
        Buffers: shared hit=14
        ->  Index Scan using _hyper_1_1_chunk_idx_events_live_effective_ts_v2 on _hyper_1_1_chunk e_1 (actual time=0.015..0.015 rows=0 loops=1)
        ->  Index Scan using _hyper_1_2_chunk_idx_events_live_effective_ts_v2 on _hyper_1_2_chunk e_2 (actual time=0.013..0.013 rows=1 loops=1)
        ->  Index Scan using _hyper_1_3_chunk_idx_events_live_effective_ts_v2 on _hyper_1_3_chunk e_3 (actual time=0.008..0.008 rows=1 loops=1)
        ->  Index Scan using _hyper_1_4_chunk_idx_events_live_effective_ts_v2 on _hyper_1_4_chunk e_4 (actual time=0.008..0.008 rows=1 loops=1)
        ->  Index Scan using _hyper_1_5_chunk_idx_events_live_effective_ts_v2 on _hyper_1_5_chunk e_5 (actual time=0.009..0.017 rows=51 loops=1)
Planning Time: 0.550 ms
Execution Time: 0.136 ms
```

### 2.2. `EXPLAIN (ANALYZE, BUFFERS)` — Trang 2 qua `next_cursor` (`page2_cursor`) TRƯỚC vs SAU

**TRƯỚC (`4.950` dòng vào `Sort`, `shared hit=137`, `3.330 ms`):**
```text
Limit  (cost=262.37..262.38 rows=8 width=144) (actual time=3.213..3.220 rows=51 loops=1)
  Buffers: shared hit=137
  ->  Sort  (actual time=3.212..3.215 rows=51 loops=1)
        Sort Method: top-N heapsort  Memory: 51kB
        ->  Append  (actual time=0.009..1.211 rows=4950 loops=1)
              ->  Seq Scan on _hyper_1_1_chunk e_1 (rows=0)
              ->  Seq Scan on _hyper_1_2_chunk e_2 (rows=1440)
              ->  Seq Scan on _hyper_1_3_chunk e_3 (rows=1440)
              ->  Seq Scan on _hyper_1_4_chunk e_4 (rows=1440)
              ->  Seq Scan on _hyper_1_5_chunk e_5 (rows=630)
Execution Time: 3.330 ms
```

**SAU (`Merge Append`, `0` dòng vào `Sort`, `shared hit=15`, `0.165 ms`):**
```text
Limit  (cost=1.30..5.50 rows=51 width=138) (actual time=0.057..0.074 rows=51 loops=1)
  Buffers: shared hit=15
  ->  Merge Append  (cost=1.30..409.14 rows=4951 width=138) (actual time=0.056..0.070 rows=51 loops=1)
        Sort Key: e.effective_ts DESC, e.received_at DESC, e.id DESC
        Buffers: shared hit=15
        ->  Index Scan using _hyper_1_1_chunk_idx_events_live_effective_ts_v2 on _hyper_1_1_chunk e_1 (actual time=0.010..0.010 rows=0 loops=1)
        ->  Index Scan using _hyper_1_2_chunk_idx_events_live_effective_ts_v2 on _hyper_1_2_chunk e_2 (actual time=0.012..0.012 rows=1 loops=1)
        ->  Index Scan using _hyper_1_3_chunk_idx_events_live_effective_ts_v2 on _hyper_1_3_chunk e_3 (actual time=0.010..0.010 rows=1 loops=1)
        ->  Index Scan using _hyper_1_4_chunk_idx_events_live_effective_ts_v2 on _hyper_1_4_chunk e_4 (actual time=0.010..0.010 rows=1 loops=1)
        ->  Index Scan using _hyper_1_5_chunk_idx_events_live_effective_ts_v2 on _hyper_1_5_chunk e_5 (actual time=0.012..0.022 rows=51 loops=1)
Planning Time: 0.583 ms
Execution Time: 0.165 ms
```

### 2.3. `EXPLAIN (ANALYZE, BUFFERS)` — Lọc `hostname=r-perf-05` (`hostname_filter`)

```text
Limit  (cost=1.30..34.07 rows=51 width=138) (actual time=0.066..0.098 rows=51 loops=1)
  Buffers: shared hit=39
  ->  Merge Append  (cost=1.30..162.57 rows=251 width=138) (actual time=0.065..0.094 rows=51 loops=1)
        Sort Key: e.effective_ts DESC, e.received_at DESC, e.id DESC
        ->  Index Scan using _hyper_1_1_chunk_idx_events_live_hostname_effective_ts_v2 ... (rows=0)
        ->  Index Scan using _hyper_1_2_chunk_idx_events_live_hostname_effective_ts_v2 ... (rows=1)
        ->  Index Scan using _hyper_1_3_chunk_idx_events_live_hostname_effective_ts_v2 ... (rows=1)
        ->  Index Scan using _hyper_1_4_chunk_idx_events_live_hostname_effective_ts_v2 ... (rows=17)
        ->  Index Scan using _hyper_1_5_chunk_idx_events_live_hostname_effective_ts_v2 ... (rows=34)
Planning Time: 0.601 ms
Execution Time: 0.198 ms
```

## 3. Kiểm thử phân trang qua ranh giới chunk (`test_events_query_cross_chunk_boundary_pagination`)

- **Thiết lập:**
  - Chunk `2026-11-10`: `30` bản ghi, trong đó có 1 bản ghi `event_time IS NULL` tại `2026-11-10T23:59:59Z`.
  - Chunk `2026-11-11`: `30` bản ghi, trong đó có 1 bản ghi `event_time IS NULL` tại `2026-11-11T00:00:00Z`.
- **Thực thi (`limit=40`):**
  - Trang 1 (`GET /api/v1/events?from=2026-11-10T00:00:00Z&to=2026-11-11T23:59:59Z&limit=40`): trả `40` dòng (`30` dòng từ chunk `2026-11-11` + `10` dòng đầu từ chunk `2026-11-10`), `has_more=true`.
  - Trang 2 qua `next_cursor`: trả đúng `20` dòng còn lại từ chunk `2026-11-10`, `has_more=false`, `next_cursor=null`.
- **Kết quả đối chiếu:** `actual_rows == expected_rows` cho toàn bộ `60` cặp `(id, received_at)` (không lặp, không thiếu dòng); cả 2 bản ghi `event_time IS NULL` tại ranh giới đều có `timestamp_origin == "RECEIVED_FALLBACK"` và `event_timestamp == received_at`.

## 4. Mẫu Request / Response đối soát cho FE & QA

- **Danh sách:** `GET /api/v1/events?from=2026-12-11T09:00:00Z&to=2026-12-11T11:00:00Z&limit=2` → `200 OK` (`EventListResponse` với `EventView`, không có `raw_payload`).
- **Chi tiết locator:** `GET /api/v1/events/{id}?event_timestamp=...&received_at=...` → `200 OK` (`409 AMBIGUOUS_EVENT_LOCATOR` nếu thiếu `received_at` khi trùng `(id, event_timestamp)`).
- **Cursor đổi bộ lọc:** → `422 CURSOR_FILTER_MISMATCH`.
