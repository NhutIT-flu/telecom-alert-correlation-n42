# N42-67 — Bằng chứng hiệu năng & Mẫu đối soát API Truy vấn Sự kiện

- **Ticket:** `N42-67` (`[BE2] [API cảnh báo] - Cung cấp API truy vấn danh sách cảnh báo cho giao diện`)
- **Nhánh Git:** `feature/N42-67-event-list-query-api`
- **Truy vết:** `FR-07/11 · AC-03 · AC-04 · TC-UI-002/003 · TC-PERF-008`
- **Lược đồ DB:** `docker/migrations/20261201_n42_storage_v2_fresh.sql` (`public.events`, `PRIMARY KEY (id, received_at)`, hypertable theo `received_at`)

## 1. Các điểm đã khắc phục theo Request Changes của TL

1. **Khóa phân trang 3 thành phần trên Storage v2:**
   - Sắp xếp và keyset cursor theo `(COALESCE(e.event_time, e.received_at), e.received_at, e.id) DESC` để phân biệt chính xác 2 bản ghi trùng cả `id` và `event_time` nhưng khác `received_at`.
2. **Locator chi tiết (`GET /api/v1/events/{id}`) & Hợp đồng OpenAPI (`docs/openapi-v1.yaml`):**
   - Bổ sung tham số query tùy chọn `received_at` (ISO-8601 UTC) và mã phản hồi `409` (`AMBIGUOUS_EVENT_LOCATOR`) vào `docs/openapi-v1.yaml` để đồng bộ hợp đồng với FE (`N42-34`).
   - Khi có `received_at`: lọc trực tiếp `e.id = :id AND e.received_at = :received_at AND COALESCE(e.event_time, e.received_at) = :event_timestamp AND e.correlation_scope = 'live'`.
   - Khi thiếu `received_at` mà có >=2 dòng khớp `(id, event_timestamp)`: trả `409 Conflict` (`AMBIGUOUS_EVENT_LOCATOR`) yêu cầu truyền thêm `received_at` (giá trị `received_at` đã có sẵn trong từng item của `EventListResponse`).
3. **Xử lý cursor khi đổi bộ lọc:**
   - Cursor nhúng `filter_hash` (SHA-256 rút gọn của `from`, `to`, `hostname`, `severity`, `vendor`).
   - Tái sử dụng `cursor` cũ với bộ lọc mới trả `422 Unprocessable Entity` (`CURSOR_FILTER_MISMATCH`).
4. **Truy vấn dùng chỉ mục (`idx_events_hostname_time_v2`):**
   - Chuyển điều kiện lọc thời gian sang dạng sargable `((e.event_time >= :from AND e.event_time <= :to) OR (e.event_time IS NULL AND e.received_at >= :from AND e.received_at <= :to))`.
   - `EventReadStore._build_list_query` là nguồn duy nhất dựng câu SQL + tham số cho cả `list_events` và kiểm chứng `EXPLAIN (ANALYZE, BUFFERS)`.

## 2. Kết quả đo hiệu năng & `EXPLAIN (ANALYZE, BUFFERS)` trên đúng SQL của API

- **Môi trường:** Docker image `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731`
- **Phiên bản DB thực tế:** PostgreSQL `16.15`, TimescaleDB `2.31.0`
- **Tập dữ liệu đo:** `5.000` bản ghi `public.events` (`correlation_scope = 'live'`), phân bổ 20 thiết bị (`r-perf-00` .. `r-perf-19`), chạy `ANALYZE public.events;` trước khi đo.
- **Lệnh chạy:** `python -m pytest tests/test_events_query_timescaledb_integration.py -v -s`

| Kịch bản truy vấn (`limit=50`, đúng SQL `EventReadStore._build_list_query`) | Độ trễ HTTP API (ms) | DB Execution Time (ms) | Ngưỡng (`NFR-05` / `TC-PERF-008`) | Kết quả |
|---|---:|---:|---:|---|
| Trang 1 (`GET /api/v1/events`) | `30.25 ms` | `3.083 ms` | `< 2000 ms` | PASS |
| Trang 2 qua `next_cursor` | `25.69 ms` | `2.996 ms` | `< 2000 ms` | PASS |
| Lọc `hostname=r-perf-05` | `22.17 ms` | `0.314 ms` | `< 2000 ms` | PASS |

### 2.1. `EXPLAIN (ANALYZE, BUFFERS)` — Trang 1 (`page1`)

```text
Limit  (cost=486.42..486.55 rows=51 width=137) (actual time=3.028..3.033 rows=51 loops=1)
  Buffers: shared hit=138
  ->  Sort  (cost=486.42..498.92 rows=5000 width=137) (actual time=3.027..3.029 rows=51 loops=1)
        Sort Key: (COALESCE(e.event_time, e.received_at)) DESC, e.received_at DESC, e.id DESC
        Sort Method: top-N heapsort  Memory: 51kB
        Buffers: shared hit=138
        ->  Result  (cost=0.00..319.61 rows=5000 width=137) (actual time=0.010..1.456 rows=5000 loops=1)
              Buffers: shared hit=132
              ->  Append  (cost=0.00..269.61 rows=5000 width=129) (actual time=0.009..1.128 rows=5000 loops=1)
                    Buffers: shared hit=132
                    ->  Seq Scan on _hyper_1_1_chunk e_1  (cost=0.00..1.11 rows=1 width=182) (actual time=0.006..0.006 rows=0 loops=1)
                    ->  Seq Scan on _hyper_1_2_chunk e_2  (cost=0.00..243.50 rows=4999 width=129) (actual time=0.002..0.893 rows=5000 loops=1)
Planning Time: 4.416 ms
Execution Time: 3.083 ms
```

### 2.2. `EXPLAIN (ANALYZE, BUFFERS)` — Trang 2 qua cursor (`page2_cursor`)

```text
Limit  (cost=362.77..362.90 rows=51 width=137) (actual time=2.925..2.929 rows=51 loops=1)
  Buffers: shared hit=132
  ->  Sort  (cost=362.77..366.94 rows=1667 width=137) (actual time=2.924..2.926 rows=51 loops=1)
        Sort Key: (COALESCE(e.event_time, e.received_at)) DESC, e.received_at DESC, e.id DESC
        Sort Method: top-N heapsort  Memory: 51kB
        Buffers: shared hit=132
        ->  Result  (cost=0.00..307.15 rows=1667 width=137) (actual time=0.009..1.410 rows=4950 loops=1)
              Buffers: shared hit=132
              ->  Append  (cost=0.00..290.48 rows=1667 width=129) (actual time=0.008..1.093 rows=4950 loops=1)
                    Buffers: shared hit=132
                    ->  Seq Scan on _hyper_1_1_chunk e_1  (cost=0.00..1.15 rows=1 width=182) (actual time=0.005..0.005 rows=0 loops=1)
                    ->  Seq Scan on _hyper_1_2_chunk e_2  (cost=0.00..281.00 rows=1666 width=129) (actual time=0.003..0.862 rows=4950 loops=1)
Planning Time: 0.394 ms
Execution Time: 2.996 ms
```

### 2.3. `EXPLAIN (ANALYZE, BUFFERS)` — Lọc `hostname=r-perf-05` (`hostname_filter`)

```text
Limit  (cost=152.08..152.21 rows=51 width=137) (actual time=0.226..0.230 rows=51 loops=1)
  Buffers: shared hit=134
  ->  Sort  (cost=152.08..152.71 rows=251 width=137) (actual time=0.226..0.227 rows=51 loops=1)
        Sort Key: (COALESCE(e.event_time, e.received_at)) DESC, e.received_at DESC, e.id DESC
        Sort Method: top-N heapsort  Memory: 51kB
        Buffers: shared hit=134
        ->  Result  (cost=0.00..143.71 rows=251 width=137) (actual time=0.034..0.142 rows=250 loops=1)
              Buffers: shared hit=134
              ->  Append  (cost=0.00..141.20 rows=251 width=129) (actual time=0.033..0.125 rows=250 loops=1)
                    Buffers: shared hit=134
                    ->  Seq Scan on _hyper_1_1_chunk e_1  (cost=0.00..1.12 rows=1 width=182) (actual time=0.004..0.004 rows=0 loops=1)
                    ->  Bitmap Heap Scan on _hyper_1_2_chunk e_2  (cost=4.42..138.82 rows=250 width=129) (actual time=0.029..0.109 rows=250 loops=1)
                          Recheck Cond: ((hostname)::text = 'r-perf-05'::text)
                          Heap Blocks: exact=130
                          Buffers: shared hit=133
                          ->  Bitmap Index Scan on _hyper_1_2_chunk_idx_events_hostname_time_v2  (cost=0.00..4.36 rows=250 width=0) (actual time=0.017..0.017 rows=250 loops=1)
                                Index Cond: ((hostname)::text = 'r-perf-05'::text)
                                Buffers: shared hit=3
Planning Time: 0.383 ms
Execution Time: 0.314 ms
```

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
