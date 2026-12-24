# Báo cáo Đối soát Tính nhất quán API `events`, `alerts` và `evidence` — N42-112

- **Ticket:** `N42-112` — `[BE2] [API] - Đối soát tính nhất quán API events, alerts và evidence`
- **Nhánh:** `feature/N42-112-api-event-alert-evidence-consistency` (base `3faf3f9`)
- **Người thực hiện:** Phạm Tấn Thành (BE2)
- **Ngày kiểm chứng:** 24/12/2026
- **Môi trường kiểm chứng:** TimescaleDB `timescale/timescaledb:latest-pg16` (DB tạm cô lập, áp migration Storage v2) + FastAPI `TestClient`
- **Migration áp dụng:**
  1. `docker/migrations/20261201_n42_storage_v2_fresh.sql`
  2. `docker/migrations/20261210_n42_65_evidence_roles.sql`
  3. `docker/migrations/20261213_n42_67_events_query_index.sql`
- **Đầu vào phụ thuộc:** `N42-46`, `N42-62`, `N42-84`, `N42-85` (`Done`)
- **Đầu ra bàn giao cho:** `N42-115` (FE — Huy), `N42-87` (QA), `N42-117`

---

## 1. Bộ dữ liệu Seed cố định (2 Scope, Tie Timestamp, Nullable `event_time`, Multi/Empty Evidence)

| Thực thể | ID / Định danh | `received_at` / `last_seen` | `event_time` | `correlation_scope` | Mục đích kiểm chứng |
|---|---|---|---|---|---|
| `events` (`ev_tie_high`) | `22222222-2222-4222-8222-222222222222` | `2026-12-24T10:00:00Z` | `2026-12-24T10:00:00Z` | `live` | Tie timestamp, UUID cao hơn |
| `events` (`ev_tie_low`) | `11111111-1111-4111-8111-111111111111` | `2026-12-24T10:00:00Z` | `2026-12-24T10:00:00Z` | `live` | Tie timestamp, UUID thấp hơn |
| `events` (`ev_null_time`) | `33333333-3333-4333-8333-333333333333` | `2026-12-24T09:55:00Z` | `NULL` (`time_status='unknown'`) | `live` | `event_time` nullable → fallback `received_at` |
| `events` (`ev_replay`) | `44444444-4444-4444-8444-444444444444` | `2026-12-24T10:05:00Z` | `2026-12-24T10:05:00Z` | `replay:n42-112` | Scope khác, phải bị ẩn khỏi API `live` |
| `alerts` (`alert_tie_high`) | `bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb` | `last_seen=2026-12-24T10:00:00Z` | — | `live` | 3 evidence (`trigger`, `correlated`, `supporting_down`) |
| `alerts` (`alert_tie_low`) | `aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa` | `last_seen=2026-12-24T10:00:00Z` | — | `live` | Tie `last_seen`, 1 evidence |
| `alerts` (`alert_empty`) | `cccccccc-cccc-4ccc-8ccc-cccccccccccc` | `last_seen=2026-12-24T09:55:00Z` | — | `live` | Rỗng evidence (`items=[]`) |
| `alerts` (`alert_replay`) | `dddddddd-dddd-4ddd-8ddd-dddddddddddd` | `last_seen=2026-12-24T10:05:00Z` | — | `replay:n42-112` | Scope khác, phải trả `404` |

*(Cả 3 `live` alerts dùng `rule_key='link_flap'`, `rule_version='v2-consistency'` trong `public.rules`.)*

---

## 2. Truy vấn SQL đối soát trực tiếp trên Storage v2

```sql
-- 1. Đối soát events theo effective_ts DESC, received_at DESC, id DESC (chỉ scope live)
SELECT id, received_at, event_time, COALESCE(event_time, received_at) AS effective_ts,
       time_status, correlation_scope, creator_raw_id
FROM public.events
WHERE correlation_scope = 'live'
ORDER BY COALESCE(event_time, received_at) DESC, received_at DESC, id DESC;

-- 2. Đối soát alerts và revision luật (chỉ scope live)
SELECT a.id, a.rule_key, a.rule_version, a.last_seen, a.event_count, a.correlation_scope
FROM public.alerts a
JOIN public.rules r ON r.rule_key = a.rule_key AND r.version = a.rule_version
WHERE a.correlation_scope = 'live'
ORDER BY a.last_seen DESC, a.id DESC;

-- 3. Đối soát evidence nối alert_events -> events cùng scope live
SELECT ae.alert_id, ae.event_id, ae.event_received_at, ae.relation_type,
       e.event_time, COALESCE(e.event_time, e.received_at) AS effective_ts
FROM public.alert_events ae
JOIN public.events e
  ON e.id = ae.event_id
 AND e.received_at = ae.event_received_at
 AND e.correlation_scope = ae.correlation_scope
WHERE ae.correlation_scope = 'live'
ORDER BY ae.alert_id, ae.event_received_at DESC, ae.event_id DESC;
```

---

## 3. Bảng kết quả kiểm chứng Expected vs Actual

| Hạng mục kiểm chứng | Request API | Expected | Actual | Kết luận |
|---|---|---|---|---|
| Phân trang `events` cùng timestamp (`limit=1`) | `GET /api/v1/events?from=2026-12-24T09:00:00Z&to=2026-12-24T11:00:00Z&limit=1` (+ `cursor`) | Trả đủ 3 ID `live` (`2222...` → `1111...` → `3333...`), không trùng/mất, ẩn `4444...`, không có `raw_payload` | Trả đúng thứ tự 3 ID `live`, `has_more=false` ở trang cuối, `raw_payload` không xuất hiện | **Đạt** |
| `event_time IS NULL` | `GET /api/v1/events/33333333-3333-4333-8333-333333333333?event_timestamp=2026-12-24T09:55:00Z` | `event_timestamp = received_at` (`09:55:00Z`), `timestamp_origin = "RECEIVED_FALLBACK"` | Khớp hoàn toàn (`200 OK`) | **Đạt** |
| Phân trang `alerts` cùng `last_seen` (`limit=1`) | `GET /api/v1/alerts?limit=1` (+ `cursor`) | Trả đủ 3 alert `live` (`bbbb...` → `aaaa...` → `cccc...`), đúng `rule_version='v2-consistency'`, ẩn `dddd...` | Trả đúng thứ tự 3 ID `live`, `rule_version='v2-consistency'` | **Đạt** |
| Nhiều evidence cùng `event_received_at` | `GET /api/v1/alerts/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb/events?limit=1` (+ `cursor`) | Trả đủ 3 event (`2222...` → `1111...` → `3333...`), `3333...` có `event_time=null` & `effective_ts=09:55:00Z`, không có `raw_payload` | Trả đúng 3 event theo thứ tự, `event_time=null` khớp DB, không lộ `raw_payload` | **Đạt** |
| Alert rỗng evidence | `GET /api/v1/alerts/cccccccc-cccc-4ccc-8ccc-cccccccccccc/events` | `200 OK`, `{"items": [], "has_more": false, "next_cursor": null}` | Khớp hoàn toàn | **Đạt** |
| Lỗi `404` cho scope `replay` & `422` cho cursor sai | `GET /api/v1/events/{ev_replay}?...`, `GET /api/v1/alerts/{alert_replay}`, `cursor=bad` | `404` với dữ liệu `replay:n42-112`, `422` với cursor sai | Khớp hoàn toàn (`404` / `422`) | **Đạt** |
| Quyền xem raw (`raw_payload`) | `GET /api/v1/events/{ev_tie_high}/raws?received_at=2026-12-24T10:00:00Z` | `404` khi tắt cờ; `403` khi thiếu `raw.read`; `200` trả đúng `raw_id` & `raw_payload` khi có `raw.read`; `404` cho `ev_replay` | Khớp hoàn toàn (`404` / `403` / `200` / `404`) | **Đạt** |

---

## 4. Điểm lưu ý đồng bộ hợp đồng cho FE (`N42-115`) & QA (`N42-87`)

Không phát hiện lỗi sai lệch dữ liệu giữa DB và API; ghi nhận **2 quy ước biểu diễn trường thời gian** đang áp dụng để FE/QA đối chiếu nhất quán:
1. **`EventView` (`/api/v1/events`, `/api/v1/events/{id}`)** chuẩn hóa `event_timestamp = COALESCE(event_time, received_at)` và báo qua `timestamp_origin` (`PARSED` / `INFERRED` / `RECEIVED_FALLBACK`).
2. **Projection bằng chứng (`/api/v1/alerts/{id}/events`)** giữ nguyên cả hai trường `event_time` (nullable, `null` khi `time_status='unknown'`) và `effective_ts` (`COALESCE(event_time, received_at)`).

---

## 5. Lệnh chạy lại kiểm chứng

```powershell
python -m pytest -v -rs tests/test_n42_112_api_consistency_postgres.py
```

Kết quả chạy thực tế trên `timescale/timescaledb:latest-pg16`: **2 passed in 15.90s** (`0 skipped`).

