# N42-67 — Bằng chứng hiệu năng & Mẫu đối soát API Truy vấn Sự kiện

- **Ticket:** `N42-67` (`[BE2] [API cảnh báo] - Cung cấp API truy vấn danh sách cảnh báo cho giao diện`)
- **Nhánh Git:** `feature/N42-67-event-list-query-api`
- **Truy vết:** `FR-07/11 · AC-03 · AC-04 · TC-UI-002/003 · TC-PERF-008`
- **Lược đồ DB:** `docker/migrations/20261201_n42_storage_v2_fresh.sql` (`public.events`, `PRIMARY KEY (id, received_at)`, hypertable theo `received_at`)

## 1. Các điểm đã khắc phục theo Request Changes của TL

1. **Khóa phân trang 3 thành phần trên Storage v2:**
   - Sắp xếp và keyset cursor theo `(COALESCE(e.event_time, e.received_at), e.received_at, e.id) DESC` để phân biệt chính xác 2 bản ghi trùng cả `id` và `event_time` nhưng khác `received_at`.
2. **Locator chi tiết (`GET /api/v1/events/{id}`):**
   - Giữ `event_timestamp` (bắt buộc) và bổ sung query param tùy chọn `received_at` (ISO-8601 UTC).
   - Khi có `received_at`: lọc trực tiếp `e.id = :id AND e.received_at = :received_at AND COALESCE(e.event_time, e.received_at) = :event_timestamp AND e.correlation_scope = 'live'`.
   - Khi thiếu `received_at` mà có >1 dòng khớp `(id, event_timestamp)`: trả `409 Conflict` (`AMBIGUOUS_EVENT_LOCATOR`) thay vì `LIMIT 1`.
3. **Xử lý cursor khi đổi bộ lọc:**
   - Cursor nhúng `filter_hash` (SHA-256 rút gọn của `from`, `to`, `hostname`, `severity`, `vendor`).
   - Tái sử dụng `cursor` cũ với bộ lọc mới trả `422 Unprocessable Entity` (`CURSOR_FILTER_MISMATCH`).

## 2. Kết quả đo hiệu năng trên TimescaleDB thật (`TC-PERF-008`)

- **Môi trường:** Docker image `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731`
- **Phiên bản DB thực tế:** PostgreSQL `16.15`, TimescaleDB `2.31.0`
- **Tập dữ liệu đo:** `5.000` bản ghi `public.events` (`correlation_scope = 'live'`), phân bổ 20 thiết bị (`r-perf-00` .. `r-perf-19`), chạy `ANALYZE public.events;` trước khi đo.
- **Lệnh chạy:** `python -m pytest tests/test_events_query_timescaledb_integration.py -v -s`

| Kịch bản truy vấn (`limit=50`) | Độ trễ đo được (ms) | Ngưỡng yêu cầu (`NFR-05` / `TC-PERF-008`) | Kết quả |
|---|---:|---:|---|
| Trang 1 (`GET /api/v1/events`) | `42.82 ms` | `< 2000 ms` | PASS |
| Trang 2 qua `next_cursor` | `45.23 ms` | `< 2000 ms` | PASS |
| Lọc `hostname=r-perf-05` | `43.32 ms` | `< 2000 ms` | PASS |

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

