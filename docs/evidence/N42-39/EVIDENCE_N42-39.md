# Bằng chứng kiểm thử & đối chiếu DB — N42-39 (TC-DB-003)

- **Ticket:** N42-39 (`[BE2] [API thống kê] - Cung cấp API thống kê cảnh báo`)
- **Nhánh Git:** `feature/N42-39-analytics-time-series-api`
- **Ngày thực hiện:** 2026-12-17
- **Môi trường kiểm thử:**
  - PostgreSQL 16 / TimescaleDB (`timescale/timescaledb:latest-pg16`, container `n42-db`)
  - Python 3.12.16 (`telecom-alert-correlation-n42-app:latest`)
  - Schema: `docker/migrations/20261201_n42_storage_v2_fresh.sql` + `docker/migrations/20261213_n42_67_events_query_index.sql`
- **Bộ dữ liệu mẫu (đã dọn sạch sau khi đo):**
  - Phiên bản: `v1.0-n42-39-bench` (10.500 sự kiện trong 24h: 10.000 `correlation_scope='live'` + 500 `correlation_scope='replay:bench'`; 5% thiếu `event_time` để kiểm tra fallback `effective_ts = received_at`; đủ 8 mức `severity` 0–7 + `NULL` + `attributes.normalized_severity`).

---

## 1. Thống nhất biên thời gian `[from, to)` giữa N42-39 và N42-67

- **N42-39 (`GET /api/v1/statistics/events`):** `e.effective_ts >= from AND e.effective_ts < to` (`app/store/statistics_read.py`).
- **N42-67 (`GET /api/v1/events`):** Đã cập nhật từ `<= to` sang `e.effective_ts < %s` (`app/store/event_read.py`) để thống nhất nửa mở `[from, to)` theo OpenAPI review.2, đảm bảo tổng số sự kiện trên biểu đồ khớp danh sách sự kiện cùng bộ lọc.

---

## 2. Kết quả đối chiếu TimescaleDB (`tests/test_statistics_postgres.py` & Benchmark)

### 2.1. Integration test (`tests/test_statistics_postgres.py`)
- Lệnh chạy trong mạng Docker với `N42_TEST_DB_DSN` trỏ `n42-db`:
  - `test_statistics_reconciles_with_timescaledb_and_event_list_boundary`: **PASSED** (1.50s)
  - Kiểm tra: sự kiện đúng biên `from` (`08:00:00Z`) được tính; sự kiện đúng biên `to` (`08:15:00Z`) bị loại ở cả N42-39 và N42-67; bucket rỗng `08:05` trả `total = 0`; `event_time IS NULL` fallback `received_at`; `replay` bị loại; tổng `API summary.total == sum(points) == N42-67 list == SQL COUNT(*) == 3`.

### 2.2. Đối chiếu trên tập 10.500 sự kiện (`[2026-12-16T08:00:00Z, 2026-12-16T09:00:00Z)`, `bucket=5m`)
| Nguồn kiểm chứng | Tổng sự kiện |
| --- | ---: |
| `GET /api/v1/statistics/events` (`summary.total`) | **450** |
| Tổng các bucket `sum(p.total for p in points)` (12 bucket) | **450** |
| `N42-67` (`EventReadStore.list_events`) | **450** |
| SQL trực tiếp `SELECT COUNT(*) FROM public.events WHERE correlation_scope = 'live' AND effective_ts >= ... AND effective_ts < ...` | **450** |

---

## 3. Kế hoạch truy vấn `EXPLAIN (ANALYZE, BUFFERS)`

### 3.1. Truy vấn 1 giờ, `bucket=5m`, toàn bộ thiết bị (`1h_5m_all`)
```text
GroupAggregate  (cost=158.79..246.73 rows=429 width=56) (actual time=0.190..0.375 rows=12 loops=1)
  Group Key: (date_bin('00:05:00'::interval, e.effective_ts, '2026-12-16 08:00:00+00'::timestamp with time zone))
  Buffers: shared hit=22
  ->  Sort  (cost=158.79..159.86 rows=429 width=16) (actual time=0.159..0.171 rows=450 loops=1)
        Sort Key: (date_bin('00:05:00'::interval, e.effective_ts, '2026-12-16 08:00:00+00'::timestamp with time zone))
        Sort Method: quicksort  Memory: 43kB
        Buffers: shared hit=22
        ->  Index Scan using _hyper_1_1_chunk_idx_events_live_effective_ts_v2 on _hyper_1_1_chunk e  (cost=0.29..135.74 rows=429 width=16) (actual time=0.016..0.100 rows=450 loops=1)
              Index Cond: ((effective_ts >= '2026-12-16 08:00:00+00'::timestamp with time zone) AND (effective_ts < '2026-12-16 09:00:00+00'::timestamp with time zone))
              Buffers: shared hit=19
Planning Time: 3.867 ms
Execution Time: 0.451 ms
```

### 3.2. Truy vấn 24 giờ, `bucket=1h`, lọc `hostname='r-core-01'` (`24h_1h_hostname`)
```text
GroupAggregate  (cost=475.99..885.99 rows=2000 width=56) (actual time=1.166..2.205 rows=23 loops=1)
  Group Key: (date_bin('01:00:00'::interval, e.effective_ts, '2026-12-16 00:00:00+00'::timestamp with time zone))
  Buffers: shared hit=279
  ->  Sort  (cost=475.99..480.99 rows=2000 width=16) (actual time=1.103..1.157 rows=2000 loops=1)
        Sort Key: (date_bin('01:00:00'::interval, e.effective_ts, '2026-12-16 00:00:00+00'::timestamp with time zone))
        Sort Method: quicksort  Memory: 139kB
        Buffers: shared hit=279
        ->  Bitmap Heap Scan on _hyper_1_1_chunk e  (cost=36.33..346.33 rows=2000 width=16) (actual time=0.187..0.893 rows=2000 loops=1)
              Recheck Cond: ((hostname)::text = 'r-core-01'::text)
              Filter: ((effective_ts >= '2026-12-16 00:00:00+00'::timestamp with time zone) AND (effective_ts < '2026-12-17 00:00:00+00'::timestamp with time zone) AND ((correlation_scope)::text = 'live'::text))
              Rows Removed by Filter: 100
              Heap Blocks: exact=263
              Buffers: shared hit=279
              ->  Bitmap Index Scan on _hyper_1_1_chunk_idx_events_hostname_time_v2  (cost=0.00..35.83 rows=2100 width=0) (actual time=0.163..0.164 rows=2100 loops=1)
                    Index Cond: ((hostname)::text = 'r-core-01'::text)
                    Buffers: shared hit=16
Planning Time: 0.350 ms
Execution Time: 2.278 ms
```

---

## 4. Phép đo độ trễ end-to-end (`StatisticsReadStore.get_event_statistics`, n=20 lần)

| Kịch bản | Min | p50 | p95 | Max |
| --- | ---: | ---: | ---: | ---: |
| `1h_5m_all` (450 events, 12 buckets) | 11.62 ms | 12.89 ms | 14.96 ms | 16.09 ms |
| `24h_1h_hostname` (2.000 events, 24 buckets) | 13.46 ms | 14.02 ms | 14.74 ms | 15.89 ms |

