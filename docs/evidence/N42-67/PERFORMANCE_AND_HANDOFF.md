# N42-67 — Bằng chứng hiệu năng & Mẫu đối soát API Truy vấn Sự kiện

- **Ticket:** `N42-67` (`[BE2] [API cảnh báo] - Cung cấp API truy vấn danh sách cảnh báo cho giao diện`)
- **Nhánh Git:** `feature/N42-67-event-list-query-api`
- **Truy vết:** `FR-07/11 · AC-03 · AC-04 · TC-UI-002/003 · TC-PERF-008`
- **Lược đồ & Migration:**
  - `docker/migrations/20261201_n42_storage_v2_fresh.sql` (`public.events`, `PRIMARY KEY (id, received_at)`, hypertable theo `received_at`)
  - `docker/migrations/20261213_n42_67_events_query_index.sql` (tạo partial expression index `idx_events_live_effective_ts_v2` và `idx_events_live_hostname_effective_ts_v2` cho `WHERE correlation_scope = 'live'`)
  - `docker/init-db.sql` (nạp migration index khi khởi tạo DB mới)

## 1. Các điểm đã khắc phục theo Request Changes của TL

1. **Khóa phân trang 3 thành phần trên Storage v2:**
   - Sắp xếp và keyset cursor theo `(COALESCE(e.event_time, e.received_at), e.received_at, e.id) DESC` để phân biệt chính xác 2 bản ghi trùng cả `id` và `event_time` nhưng khác `received_at`.
2. **Locator chi tiết (`GET /api/v1/events/{id}`) & Hợp đồng OpenAPI (`docs/openapi-v1.yaml`):**
   - Bổ sung tham số query tùy chọn `received_at` (ISO-8601 UTC) và mã phản hồi `409` (`AMBIGUOUS_EVENT_LOCATOR`) vào `docs/openapi-v1.yaml`.
   - Khi có `received_at`: lọc trực tiếp `e.id = :id AND e.received_at = :received_at AND COALESCE(e.event_time, e.received_at) = :event_timestamp AND e.correlation_scope = 'live'`.
   - Khi thiếu `received_at` mà có >=2 dòng khớp `(id, event_timestamp)`: trả `409 Conflict` (`AMBIGUOUS_EVENT_LOCATOR`).
3. **Xử lý cursor khi đổi bộ lọc:**
   - Cursor nhúng `filter_hash` (SHA-256 rút gọn của `from`, `to`, `hostname`, `severity`, `vendor`), trả `422` (`CURSOR_FILTER_MISMATCH`) khi đổi bộ lọc mà giữ cursor cũ.
4. **Truy vấn phân trang mặc định & lọc `hostname` dùng chỉ mục trên đa chunk:**
   - Tạo `idx_events_live_effective_ts_v2` trên `(COALESCE(event_time, received_at) DESC, received_at DESC, id DESC) WHERE correlation_scope = 'live'` và `idx_events_live_hostname_effective_ts_v2` trên `(hostname, COALESCE(event_time, received_at) DESC, received_at DESC, id DESC) WHERE correlation_scope = 'live'`.
   - `EventReadStore._build_list_query` dùng `COALESCE(e.event_time, e.received_at) >= %s AND COALESCE(e.event_time, e.received_at) <= %s` và `(COALESCE(e.event_time, e.received_at), e.received_at, e.id) < (%s, %s, %s::uuid)` để khớp hoàn toàn `Index Cond` trên cả `page1` và `page2_cursor`.

## 2. Kết quả đo đa chunk (`EXPLAIN (ANALYZE, BUFFERS)`) — Trước & Sau khi sửa

- **Môi trường:** Docker image `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731`
- **Phiên bản DB thực tế:** PostgreSQL `16.15`, TimescaleDB `2.31.0`
- **Tập dữ liệu đo:** `5.000` bản ghi `public.events` (`correlation_scope = 'live'`), giãn cách `1 phút/bản ghi` (`2026-12-01T00:00:00Z` .. `2026-12-04T11:19:00Z`), trải trên **5 chunk** (`_hyper_1_1_chunk` [5 dòng test trước đó], `_hyper_1_2_chunk` [1.440], `_hyper_1_3_chunk` [1.440], `_hyper_1_4_chunk` [1.440], `_hyper_1_5_chunk` [680]), trong đó **10% (`500` dòng)** có `event_time IS NULL` (`time_status = 'unknown'`, sắp xếp/lọc theo `received_at`).
- **Lệnh chạy:** `python -m pytest tests/test_events_query_api.py tests/test_events_query_timescaledb_integration.py tests/test_event_contract.py -v -s`

| Kịch bản (`limit=50`, đúng SQL `EventReadStore._build_list_query`) | Plan TRƯỚC khi sửa | Plan SAU khi sửa | Chunk được đọc | Số dòng vào Sort | Độ trễ HTTP API (SAU) | DB Execution (SAU) |
|---|---|---|---|---:|---:|---:|
| Trang 1 (`page1`) | `Seq Scan` trên cả 5 chunk | `Index Scan` dùng `idx_events_live_effective_ts_v2` trên 4 chunk chính (`_hyper_1_2..5`, `_hyper_1_1` 5 dòng dùng `Seq Scan`) | 5 chunk (`_hyper_1_1..5`) | `5.000` (top-N heapsort 51) | `57.56 ms` | `3.032 ms` |
| Trang 2 qua `next_cursor` (`page2_cursor`) | `Seq Scan` trên cả 5 chunk | `Index Scan` dùng `idx_events_live_effective_ts_v2` (cả range + keyset `ROW(...) < ROW(...)` trong `Index Cond`) | 5 chunk (`_hyper_1_1..5`) | `4.950` (top-N heapsort 51) | `61.46 ms` | `2.989 ms` |
| Lọc `hostname=r-perf-05` (`hostname_filter`) | `Bitmap Heap/Index Scan` (`idx_events_hostname_time_v2`) | `Index Scan` dùng `idx_events_live_hostname_effective_ts_v2` trên 4 chunk chính | 5 chunk (`_hyper_1_1..5`) | `250` (top-N heapsort 51) | `43.19 ms` | `0.357 ms` |

### 2.1. `EXPLAIN (ANALYZE, BUFFERS)` — Trang 1 (`page1`) TRƯỚC vs SAU

**TRƯỚC (`Seq Scan` trên `_hyper_1_2..5`):**
```text
Limit  (cost=220.54..220.61 rows=25 width=140) (actual time=3.224..3.230 rows=51 loops=1)
  ->  Sort  (cost=220.54..220.61 rows=25 width=140) (actual time=3.223..3.226 rows=51 loops=1)
        Sort Method: top-N heapsort  Memory: 51kB
        ->  Append  (actual time=0.013..1.216 rows=5000 loops=1)
              ->  Seq Scan on _hyper_1_1_chunk e_1 (rows=0)
              ->  Seq Scan on _hyper_1_2_chunk e_2 (rows=1440)
              ->  Seq Scan on _hyper_1_3_chunk e_3 (rows=1440)
              ->  Seq Scan on _hyper_1_4_chunk e_4 (rows=1440)
              ->  Seq Scan on _hyper_1_5_chunk e_5 (rows=680)
Execution Time: 3.328 ms
```

**SAU (`Index Scan` dùng `idx_events_live_effective_ts_v2` trên `_hyper_1_2..5`):**
```text
Limit  (cost=22.06..22.12 rows=25 width=140) (actual time=2.925..2.929 rows=51 loops=1)
  Buffers: shared hit=174
  ->  Sort  (cost=22.06..22.12 rows=25 width=140) (actual time=2.924..2.927 rows=51 loops=1)
        Sort Key: (COALESCE(e.event_time, e.received_at)) DESC, e.received_at DESC, e.id DESC
        Sort Method: top-N heapsort  Memory: 38kB
        ->  Append  (actual time=0.034..1.214 rows=5000 loops=1)
              ->  Seq Scan on _hyper_1_1_chunk e_1 (rows=0, 5 rows in chunk)
              ->  Index Scan using _hyper_1_2_chunk_idx_events_live_effective_ts_v2 on _hyper_1_2_chunk e_2 (rows=1440)
                    Index Cond: ((COALESCE(event_time, received_at) >= '2026-12-01 00:00:00+00') AND (COALESCE(event_time, received_at) <= '2026-12-05 00:00:00+00'))
              ->  Index Scan using _hyper_1_3_chunk_idx_events_live_effective_ts_v2 on _hyper_1_3_chunk e_3 (rows=1440)
              ->  Index Scan using _hyper_1_4_chunk_idx_events_live_effective_ts_v2 on _hyper_1_4_chunk e_4 (rows=1440)
              ->  Index Scan using _hyper_1_5_chunk_idx_events_live_effective_ts_v2 on _hyper_1_5_chunk e_5 (rows=680)
Planning Time: 7.668 ms
Execution Time: 3.032 ms
```

### 2.2. `EXPLAIN (ANALYZE, BUFFERS)` — Trang 2 qua `next_cursor` (`page2_cursor`) TRƯỚC vs SAU

**TRƯỚC (`Seq Scan` trên `_hyper_1_2..5`):**
```text
Limit  (cost=257.37..257.38 rows=8 width=144) (actual time=3.110..3.115 rows=51 loops=1)
  ->  Sort  (actual time=3.109..3.112 rows=51 loops=1)
        Sort Method: top-N heapsort  Memory: 51kB
        ->  Append  (actual time=0.009..1.117 rows=4950 loops=1)
              ->  Seq Scan on _hyper_1_1_chunk e_1 (rows=0)
              ->  Seq Scan on _hyper_1_2_chunk e_2 (rows=1440)
              ->  Seq Scan on _hyper_1_3_chunk e_3 (rows=1440)
              ->  Seq Scan on _hyper_1_4_chunk e_4 (rows=1440)
              ->  Seq Scan on _hyper_1_5_chunk e_5 (rows=630)
Execution Time: 3.218 ms
```

**SAU (`Index Scan` dùng `idx_events_live_effective_ts_v2` với keyset `Index Cond`):**
```text
Limit  (cost=12.87..12.89 rows=8 width=144) (actual time=2.866..2.873 rows=51 loops=1)
  Buffers: shared hit=167
  ->  Sort  (cost=12.87..12.89 rows=8 width=144) (actual time=2.865..2.868 rows=51 loops=1)
        Sort Key: (COALESCE(e.event_time, e.received_at)) DESC, e.received_at DESC, e.id DESC
        Sort Method: top-N heapsort  Memory: 38kB
        ->  Append  (actual time=0.017..1.211 rows=4950 loops=1)
              ->  Seq Scan on _hyper_1_1_chunk e_1 (rows=0)
              ->  Index Scan using _hyper_1_2_chunk_idx_events_live_effective_ts_v2 on _hyper_1_2_chunk e_2 (rows=1440)
                    Index Cond: ((COALESCE(event_time, received_at) >= '2026-12-01 00:00:00+00') AND (COALESCE(event_time, received_at) <= '2026-12-05 00:00:00+00') AND (ROW(COALESCE(event_time, received_at), received_at, id) < ROW(...)))
              ->  Index Scan using _hyper_1_3_chunk_idx_events_live_effective_ts_v2 on _hyper_1_3_chunk e_3 (rows=1440)
              ->  Index Scan using _hyper_1_4_chunk_idx_events_live_effective_ts_v2 on _hyper_1_4_chunk e_4 (rows=1440)
              ->  Index Scan using _hyper_1_5_chunk_idx_events_live_effective_ts_v2 on _hyper_1_5_chunk e_5 (rows=630)
Planning Time: 0.655 ms
Execution Time: 2.989 ms
```

### 2.3. `EXPLAIN (ANALYZE, BUFFERS)` — Lọc `hostname=r-perf-05` (`hostname_filter`) TRƯỚC vs SAU

- **TRƯỚC:** `Bitmap Index Scan` dùng `idx_events_hostname_time_v2` (`Execution Time: 0.501 ms`).
- **SAU:** `Index Scan` dùng `idx_events_live_hostname_effective_ts_v2` trên 4 chunk chính `_hyper_1_2..5` (`Execution Time: 0.357 ms`, `rows=250` vào `top-N heapsort`).

## 3. Mẫu Request / Response đối soát cho FE & QA

### 3.1. Truy vấn danh sách (`GET /api/v1/events`)

**Request:**
```http
GET /api/v1/events?from=2026-12-11T09:00:00Z&to=2026-12-11T11:00:00Z&limit=2 HTTP/1.1
```

**Response (`200 OK`, không chứa `raw_payload`):**
```json
{
  "items": [
    {
      "id": "10000000-0000-0000-0000-000000000003",
      "event_timestamp": "2026-12-11T10:00:00Z",
      "received_at": "2026-12-11T10:00:05Z",
      "source_ip": "192.0.2.10",
      "hostname": "r-core-01",
      "facility": 23,
      "severity": 3,
      "vendor_severity": 3,
      "timestamp_origin": "PARSED",
      "interface": "Gi0/0/1",
      "state": "DOWN",
      "severity_label": "ERROR",
      "vendor": "cisco",
      "program": "LINK",
      "mnemonic": "UPDOWN",
      "category": "interface_status",
      "message": "Event 10000000-0000-0000-0000-000000000003",
      "parse_status": "parsed"
    }
  ],
  "next_cursor": "<base64-url-safe-cursor>",
  "has_more": true,
  "total_matched": null
}
```

### 3.2. Truy vấn chi tiết theo locator (`GET /api/v1/events/{id}`)

- **Định vị duy nhất khi trùng `(id, event_timestamp)`:**
  `GET /api/v1/events/10000000-0000-0000-0000-000000000003?event_timestamp=2026-12-11T10:00:00Z&received_at=2026-12-11T10:00:01Z` → `200 OK`
- **Thiếu `received_at` khi có >=2 dòng trùng `(id, event_timestamp)`:**
  `GET /api/v1/events/10000000-0000-0000-0000-000000000003?event_timestamp=2026-12-11T10:00:00Z` → `409 Conflict` (`{"detail": {"code": "AMBIGUOUS_EVENT_LOCATOR", ...}}`)
- **Đổi bộ lọc khi dùng cursor cũ:**
  → `422 Unprocessable Entity` (`{"detail": {"code": "CURSOR_FILTER_MISMATCH", ...}}`)
