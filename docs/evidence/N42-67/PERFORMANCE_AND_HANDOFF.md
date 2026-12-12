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

## 2. Kết quả đo hiệu năng & `EXPLAIN (ANALYZE, BUFFERS)` trên TimescaleDB thật

- **Môi trường:** Docker image `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731`
- **Phiên bản DB thực tế:** PostgreSQL `16.15`, TimescaleDB `2.31.0`
- **Tập dữ liệu đo:** `5.000` bản ghi `public.events` (`correlation_scope = 'live'`), phân bổ 20 thiết bị (`r-perf-00` .. `r-perf-19`), chạy `ANALYZE public.events;` trước khi đo.
- **Lệnh chạy:** `python -m pytest tests/test_events_query_timescaledb_integration.py -v -s`

| Kịch bản truy vấn (`limit=50`) | Độ trễ đo được (ms) | Ngưỡng yêu cầu (`NFR-05` / `TC-PERF-008`) | Kết quả |
|---|---:|---:|---|
| Trang 1 (`GET /api/v1/events`) | `43.65 ms` | `< 2000 ms` | PASS |
| Trang 2 qua `next_cursor` | `26.20 ms` | `< 2000 ms` | PASS |
| Lọc `hostname=r-perf-05` | `22.17 ms` | `< 2000 ms` | PASS |

### Kế hoạch thực thi (`EXPLAIN (ANALYZE, BUFFERS)`) cho truy vấn lọc `hostname=r-perf-05`

```text
Limit  (cost=152.08..152.21 rows=51 width=40) (actual time=0.293..0.297 rows=51 loops=1)
  Buffers: shared hit=140
  ->  Sort  (cost=152.08..152.71 rows=251 width=40) (actual time=0.291..0.293 rows=51 loops=1)
        Sort Key: (COALESCE(e.event_time, e.received_at)) DESC, e.received_at DESC, e.id DESC
        Sort Method: top-N heapsort  Memory: 32kB
        Buffers: shared hit=140
        ->  Result  (cost=0.00..143.71 rows=251 width=40) (actual time=0.050..0.213 rows=250 loops=1)
              Buffers: shared hit=134
              ->  Append  (cost=0.00..141.20 rows=251 width=32) (actual time=0.050..0.198 rows=250 loops=1)
                    Buffers: shared hit=134
                    ->  Seq Scan on _hyper_1_1_chunk e_1  (cost=0.00..1.12 rows=1 width=32) (actual time=0.006..0.006 rows=0 loops=1)
                          Filter: ...
                          Rows Removed by Filter: 5
                          Buffers: shared hit=1
                    ->  Bitmap Heap Scan on _hyper_1_2_chunk e_2  (cost=4.42..138.82 rows=250 width=32) (actual time=0.043..0.180 rows=250 loops=1)
                          Recheck Cond: ((hostname)::text = 'r-perf-05'::text)
                          Heap Blocks: exact=130
                          Buffers: shared hit=133
                          ->  Bitmap Index Scan on _hyper_1_2_chunk_idx_events_hostname_time_v2  (cost=0.00..4.36 rows=250 width=0) (actual time=0.029..0.029 rows=250 loops=1)
                                Index Cond: ((hostname)::text = 'r-perf-05'::text)
                                Buffers: shared hit=3
Planning Time: 4.061 ms
Execution Time: 0.366 ms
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
