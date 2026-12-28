# Báo cáo Đối soát Tính nhất quán API `events`, `alerts` và `evidence` — N42-112

- **Ticket:** `N42-112` — `[BE2] [API] - Đối soát tính nhất quán API events, alerts và evidence`
- **Pull Request:** PR `#75` — nhánh `feature/N42-112-api-event-alert-evidence-consistency` (base `3faf3f9`, cập nhật bổ sung sau review tại `341cc2e`)
- **Người thực hiện:** Phạm Tấn Thành (BE2)
- **Ngày cập nhật kiểm chứng:** 28/12/2026
- **Môi trường kiểm chứng thực tế:** PostgreSQL `16.15` / TimescaleDB `2.31.0` (`timescale/timescaledb:latest-pg16`, DB kiểm thử cô lập) + FastAPI `TestClient`
- **Migration Storage v2 áp dụng (kèm SHA-256):**
  1. `docker/migrations/20261201_n42_storage_v2_fresh.sql` — `a704a4ea8fccf821570c1cf13466e0ab1aa4cebbd03a04373377fbcac1f1a413`
  2. `docker/migrations/20261210_n42_65_evidence_roles.sql` — `94687c3c3ae290424d8cdec4c6a690c23262b15ab9314878d16c94b91a559d99`
  3. `docker/migrations/20261213_n42_67_events_query_index.sql` — `4bd16dfafd79095876f74754cd642e0926bd1e0371f3e105d721563d7ba18b9b`
- **File kiểm thử tích hợp:** `tests/test_n42_112_api_consistency_postgres.py` (`4 passed, 0 skipped`)
- **Đầu vào phụ thuộc:** `N42-46`, `N42-62`, `N42-84`, `N42-85` (`Done`)
- **Đầu ra bàn giao trực tiếp cho:** `N42-115` (FE — Lê Khắc Huy), `N42-87` (QA — Ngô Châu Kiệt), `N42-117`

---

## 1. Bộ dữ liệu Seed cố định trên Storage v2

### 1.1. Danh mục `devices` và `rules` (2 revision luật khác nhau)

| Bảng | Khóa định danh | Thông tin chính | Mục đích kiểm chứng |
|---|---|---|---|
| `devices` | `r1-consistency` | `192.0.2.10`, `vendor='cisco'` | Thiết bị cho nhóm sự kiện/sự cố `link_flap` |
| `devices` | `r2-consistency` | `192.0.2.20`, `vendor='cisco'` | Thiết bị kiểm chứng bộ lọc `alerts` và locator mơ hồ |
| `rules` | `('link_flap', 'v2-consistency')` | `severity=3`, `is_active=true` | Đối soát `rule_key` + `rule_version` trên `alert_tie_high`, `alert_empty` |
| `rules` | `('bgp_peer_down', 'v1-baseline')` | `severity=2`, `is_active=true` | Đối soát `rule_key` + `rule_version` khác nhau trên `alert_tie_low` |

### 1.2. Danh mục `events` và `alerts`

| Thực thể | ID / Định danh | `received_at` / `last_seen` | `event_time` | `correlation_scope` | Mục đích kiểm chứng |
|---|---|---|---|---|---|
| `events` (`ev_tie_high`) | `22222222-2222-4222-8222-222222222222` | `2026-12-24T10:00:00Z` | `2026-12-24T10:00:00Z` | `live` | Tie timestamp, UUID cao hơn (`creator_raw_id = 02222222-...`) |
| `events` (`ev_tie_low`) | `11111111-1111-4111-8111-111111111111` | `2026-12-24T10:00:00Z` | `2026-12-24T10:00:00Z` | `live` | Tie timestamp, UUID thấp hơn (`creator_raw_id = 01111111-...`) |
| `events` (`ev_null_time`) | `33333333-3333-4333-8333-333333333333` | `2026-12-24T09:55:00Z` | `NULL` (`time_status='unknown'`) | `live` | `event_time` nullable → fallback `received_at` (`09:55:00Z`) |
| `events` (`ev_ambig` #2) | `55555555-5555-4555-8555-555555555555` | `2026-12-24T09:50:02Z` | `2026-12-24T09:50:00Z` | `live` | Trùng `(id, event_timestamp)` nhưng khác `received_at` (`rx2 UP`, gắn với `alert_tie_low`) |
| `events` (`ev_ambig` #1) | `55555555-5555-4555-8555-555555555555` | `2026-12-24T09:50:01Z` | `2026-12-24T09:50:00Z` | `live` | Trùng `(id, event_timestamp)` nhưng khác `received_at` (`rx1 DOWN`, gây `409` khi thiếu `received_at`) |
| `events` (`ev_replay`) | `44444444-4444-4444-8444-444444444444` | `2026-12-24T10:05:00Z` | `2026-12-24T10:05:00Z` | `replay:n42-112` | Scope khác, bị ẩn hoàn toàn khỏi các API đọc `live` |
| `alerts` (`alert_tie_high`) | `bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb` | `last_seen=2026-12-24T10:00:00Z` | `link_flap@v2-consistency` | `live` | `r1-consistency`, `active`/`new`, 3 evidence (`2222...`, `1111...`, `3333...`) |
| `alerts` (`alert_tie_low`) | `aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa` | `last_seen=2026-12-24T10:00:00Z` | `bgp_peer_down@v1-baseline` | `live` | `r2-consistency`, `recovered`/`acknowledged`, 1 evidence phân biệt theo `(ev_ambig, 09:50:02Z)` |
| `alerts` (`alert_empty`) | `cccccccc-cccc-4ccc-8ccc-cccccccccccc` | `last_seen=2026-12-24T09:55:00Z` | `link_flap@v2-consistency` | `live` | Ca phòng vệ đọc dữ liệu bất nhất 0 dòng `alert_events` (`items=[]`) |
| `alerts` (`alert_replay`) | `dddddddd-dddd-4ddd-8ddd-dddddddddddd` | `last_seen=2026-12-24T10:05:00Z` | `link_flap@v2-consistency` | `replay:n42-112` | Scope khác, gọi detail/evidence/history trả `404 ALERT_NOT_FOUND` |

> **Ghi chú kỹ thuật quan trọng về ca `alert_empty` (`cccccccc-cccc-4ccc-8ccc-cccccccccccc`):**
> Trên Storage v2 (`20261201_n42_storage_v2_fresh.sql`), bảng `public.alerts` có ràng buộc `CHECK (event_count >= 1)` đồng thời áp deferred constraint trigger `ck_alert_event_count_from_alert` bắt buộc `alerts.event_count = COUNT(alert_events)` khi commit (trong vận hành bình thường, bằng chứng bị thu hồi sẽ cập nhật `evidence_active = false` chứ không xóa sạch dòng `alert_events`). Do đó, trong fixture kiểm thử, trigger `ck_alert_event_count_from_alert` được tạm tắt khi seed riêng bản ghi `cccccccc-cccc-4ccc-8ccc-cccccccccccc` rồi bật lại ngay lập tức. Ca này dùng để **kiểm chứng khả năng đọc phòng vệ (defensive read) trên dữ liệu bất nhất/legacy**: `GET /api/v1/alerts/{id}/events` vẫn trả `200 OK` với `{"items": [], "has_more": false, "next_cursor": null}` thay vì lỗi `500` hoặc `404`.

---

## 2. Truy vấn SQL đối soát & Kết quả SQL thực tế trên TimescaleDB

### 2.1. SQL đối soát `public.events` (`correlation_scope = 'live'`)

```sql
SELECT id::text AS id,
       to_char(received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS received_at,
       CASE WHEN event_time IS NULL THEN NULL
            ELSE to_char(event_time AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') END AS event_time,
       to_char(COALESCE(event_time, received_at) AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS effective_ts,
       time_status, hostname, severity, correlation_scope, creator_raw_id::text AS creator_raw_id, message
FROM public.events
WHERE correlation_scope = 'live'
ORDER BY COALESCE(event_time, received_at) DESC, received_at DESC, id DESC;
```

**Kết quả SQL thực tế (5 bản ghi `live`; bản ghi `44444444-...` thuộc `replay:n42-112` không xuất hiện):**

```json
[
  {
    "id": "22222222-2222-4222-8222-222222222222",
    "received_at": "2026-12-24T10:00:00Z",
    "event_time": "2026-12-24T10:00:00Z",
    "effective_ts": "2026-12-24T10:00:00Z",
    "time_status": "parsed",
    "hostname": "r1-consistency",
    "severity": 3,
    "correlation_scope": "live",
    "creator_raw_id": "02222222-2222-4222-8222-222222222222",
    "message": "Interface TenGigE0/1/0/4 changed state to UP"
  },
  {
    "id": "11111111-1111-4111-8111-111111111111",
    "received_at": "2026-12-24T10:00:00Z",
    "event_time": "2026-12-24T10:00:00Z",
    "effective_ts": "2026-12-24T10:00:00Z",
    "time_status": "parsed",
    "hostname": "r1-consistency",
    "severity": 3,
    "correlation_scope": "live",
    "creator_raw_id": "01111111-1111-4111-8111-111111111111",
    "message": "Interface TenGigE0/1/0/4 changed state to DOWN"
  },
  {
    "id": "33333333-3333-4333-8333-333333333333",
    "received_at": "2026-12-24T09:55:00Z",
    "event_time": null,
    "effective_ts": "2026-12-24T09:55:00Z",
    "time_status": "unknown",
    "hostname": "r1-consistency",
    "severity": null,
    "correlation_scope": "live",
    "creator_raw_id": "03333333-3333-4333-8333-333333333333",
    "message": "Interface TenGigE0/1/0/4 changed state to DOWN"
  },
  {
    "id": "55555555-5555-4555-8555-555555555555",
    "received_at": "2026-12-24T09:50:02Z",
    "event_time": "2026-12-24T09:50:00Z",
    "effective_ts": "2026-12-24T09:50:00Z",
    "time_status": "parsed",
    "hostname": "r2-consistency",
    "severity": 2,
    "correlation_scope": "live",
    "creator_raw_id": "05555555-5555-4555-8555-555555555552",
    "message": "Ambiguous locator delivery rx2 UP"
  },
  {
    "id": "55555555-5555-4555-8555-555555555555",
    "received_at": "2026-12-24T09:50:01Z",
    "event_time": "2026-12-24T09:50:00Z",
    "effective_ts": "2026-12-24T09:50:00Z",
    "time_status": "parsed",
    "hostname": "r2-consistency",
    "severity": 2,
    "correlation_scope": "live",
    "creator_raw_id": "05555555-5555-4555-8555-555555555551",
    "message": "Ambiguous locator delivery rx1 DOWN"
  }
]
```

### 2.2. SQL đối soát `public.alerts` nối `public.rules` theo `(rule_key, rule_version)`

```sql
SELECT a.id::text AS id, a.incident_name, a.rule_key, a.rule_version, a.hostname,
       a.severity, a.signal_status, a.workflow_status, a.state_version,
       to_char(a.first_seen AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS first_seen,
       to_char(a.last_seen AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS last_seen,
       a.event_count, a.evidence_review_required, a.group_values
FROM public.alerts a
JOIN public.rules r ON r.rule_key = a.rule_key AND r.version = a.rule_version
WHERE a.correlation_scope = 'live'
ORDER BY a.last_seen DESC, a.id DESC;
```

**Kết quả SQL thực tế (3 sự cố `live`):**

```json
[
  {
    "id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    "incident_name": "Link flap high",
    "rule_key": "link_flap",
    "rule_version": "v2-consistency",
    "hostname": "r1-consistency",
    "severity": 3,
    "signal_status": "active",
    "workflow_status": "new",
    "state_version": 1,
    "first_seen": "2026-12-24T09:55:00Z",
    "last_seen": "2026-12-24T10:00:00Z",
    "event_count": 3,
    "evidence_review_required": false,
    "group_values": {
      "slot": "high",
      "interface_name": "TenGigE0/1/0/4"
    }
  },
  {
    "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    "incident_name": "BGP peer flap low",
    "rule_key": "bgp_peer_down",
    "rule_version": "v1-baseline",
    "hostname": "r2-consistency",
    "severity": 2,
    "signal_status": "recovered",
    "workflow_status": "acknowledged",
    "state_version": 1,
    "first_seen": "2026-12-24T09:50:02Z",
    "last_seen": "2026-12-24T10:00:00Z",
    "event_count": 1,
    "evidence_review_required": false,
    "group_values": {
      "slot": "low",
      "peer_ip": "192.0.2.254"
    }
  },
  {
    "id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
    "incident_name": "Empty evidence alert",
    "rule_key": "link_flap",
    "rule_version": "v2-consistency",
    "hostname": "r1-consistency",
    "severity": 5,
    "signal_status": "active",
    "workflow_status": "new",
    "state_version": 1,
    "first_seen": "2026-12-24T09:55:00Z",
    "last_seen": "2026-12-24T09:55:00Z",
    "event_count": 1,
    "evidence_review_required": true,
    "group_values": {
      "interface_name": "Gi0/0/9"
    }
  }
]
```

### 2.3. SQL đối soát `public.alert_events` nối `public.events` theo `(event_id, event_received_at, correlation_scope)`

```sql
SELECT ae.alert_id::text AS alert_id,
       ae.event_id::text AS event_id,
       to_char(ae.event_received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS event_received_at,
       ae.correlation_scope, ae.relation_type, ae.evidence_active,
       CASE WHEN e.event_time IS NULL THEN NULL
            ELSE to_char(e.event_time AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') END AS event_time,
       to_char(COALESCE(e.event_time, e.received_at) AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS effective_ts,
       e.hostname, e.severity, e.message
FROM public.alert_events ae
JOIN public.events e
  ON e.id = ae.event_id
 AND e.received_at = ae.event_received_at
 AND e.correlation_scope = ae.correlation_scope
WHERE ae.correlation_scope = 'live'
ORDER BY ae.alert_id ASC, ae.event_received_at DESC, ae.event_id DESC;
```

**Kết quả SQL thực tế (4 dòng bằng chứng `live`; `aaaaaaaa-...` chỉ nối đúng bản ghi `received_at = 09:50:02Z`, không lẫn bản ghi `09:50:01Z`):**

```json
[
  {
    "alert_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    "event_id": "55555555-5555-4555-8555-555555555555",
    "event_received_at": "2026-12-24T09:50:02Z",
    "correlation_scope": "live",
    "relation_type": "correlated",
    "evidence_active": true,
    "event_time": "2026-12-24T09:50:00Z",
    "effective_ts": "2026-12-24T09:50:00Z",
    "hostname": "r2-consistency",
    "severity": 2,
    "message": "Ambiguous locator delivery rx2 UP"
  },
  {
    "alert_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    "event_id": "22222222-2222-4222-8222-222222222222",
    "event_received_at": "2026-12-24T10:00:00Z",
    "correlation_scope": "live",
    "relation_type": "trigger",
    "evidence_active": true,
    "event_time": "2026-12-24T10:00:00Z",
    "effective_ts": "2026-12-24T10:00:00Z",
    "hostname": "r1-consistency",
    "severity": 3,
    "message": "Interface TenGigE0/1/0/4 changed state to UP"
  },
  {
    "alert_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    "event_id": "11111111-1111-4111-8111-111111111111",
    "event_received_at": "2026-12-24T10:00:00Z",
    "correlation_scope": "live",
    "relation_type": "correlated",
    "evidence_active": true,
    "event_time": "2026-12-24T10:00:00Z",
    "effective_ts": "2026-12-24T10:00:00Z",
    "hostname": "r1-consistency",
    "severity": 3,
    "message": "Interface TenGigE0/1/0/4 changed state to DOWN"
  },
  {
    "alert_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    "event_id": "33333333-3333-4333-8333-333333333333",
    "event_received_at": "2026-12-24T09:55:00Z",
    "correlation_scope": "live",
    "relation_type": "supporting_down",
    "evidence_active": true,
    "event_time": null,
    "effective_ts": "2026-12-24T09:55:00Z",
    "hostname": "r1-consistency",
    "severity": null,
    "message": "Interface TenGigE0/1/0/4 changed state to DOWN"
  }
]
```

---

## 3. Ma trận Kiểm thử Tổng hợp (Expected vs Actual)

| Nhóm kiểm chứng | Endpoint / Kịch bản | Expected | Actual | Kết luận |
|---|---|---|---|---|
| Phân trang `events` (tie timestamp + tie ID) | `GET /api/v1/events?from=...&to=...&limit=1` (lặp cursor 5 trang) | Trả đúng 5 bản ghi `(id, received_at)` của `live` khớp thứ tự SQL `2.1`, không trùng/mất, ẩn `replay`, không có `raw_payload` | Trả đúng 5 cặp `[(2222..., 10:00:00Z), (1111..., 10:00:00Z), (3333..., 09:55:00Z), (5555..., 09:50:02Z), (5555..., 09:50:01Z)]` | **Đạt** |
| `event_time` nullable | `GET /api/v1/events/33333333-...` (`event_timestamp=09:55:00Z`) | `200`, `event_timestamp == received_at`, `timestamp_origin="RECEIVED_FALLBACK"` | `200`, khớp hoàn toàn | **Đạt** |
| Locator `events` mơ hồ & phân giải bằng `received_at` | `GET /api/v1/events/55555555-...?event_timestamp=09:50:00Z` (không có / có `received_at`) | Thiếu `received_at` → `409 AMBIGUOUS_EVENT_LOCATOR`; truyền `received_at=09:50:01Z` hoặc `09:50:02Z` → `200` trả đúng bản ghi tương ứng; `received_at` sai → `404` | `409` / `200` (`rx1 DOWN`) / `200` (`rx2 UP`) / `404` khớp tuyệt đối | **Đạt** |
| Alert detail & revision luật | `GET /api/v1/alerts/{bbbb...}` & `GET /api/v1/alerts/{aaaa...}` | `200`, khớp từng trường (`rule_key`, `rule_version`, `group_values`, `severity`, `signal_status`, `workflow_status`, `event_count`, ...) với SQL `2.2` | `bbbb...` → `link_flap@v2-consistency`; `aaaa...` → `bgp_peer_down@v1-baseline` | **Đạt** |
| Bộ lọc `alerts` | `GET /api/v1/alerts` lọc theo `hostname`, `rule_key`, `signal_status`, `workflow_status`, `from`/`to` | Trả đúng tập con sự cố `live` thỏa điều kiện SQL | Lọc tổ hợp trả duy nhất `aaaaaaaa-...`; lọc `from=09:58:00Z` trả `[bbbb..., aaaa...]` | **Đạt** |
| Đối soát từng mục `evidence` với SQL | `GET /api/v1/alerts/{id}/events?limit=1` trên `bbbb...` và `aaaa...` | Khớp 1-1 với SQL `2.3` theo `(event_id, event_received_at, correlation_scope)`; `aaaa...` chỉ trả dòng `09:50:02Z` và tra ngược sang `/api/v1/events/{id}` khớp nội dung | Khớp 100% từng trường của cả 3 dòng ở `bbbb...` và 1 dòng `09:50:02Z` ở `aaaa...` | **Đạt** |
| Ca phòng vệ `alert_empty` | `GET /api/v1/alerts/cccccccc-.../events` | `200`, `{"items": [], "has_more": false, "next_cursor": null}` | `200`, khớp hoàn toàn | **Đạt** |
| Cursor sai (`422`) | Cursor hỏng / đổi filter ở `events` & `alerts`; cursor hỏng / dùng chéo `alert_id` ở `evidence` | Tất cả trả `422` (`INVALID_CURSOR` hoặc `CURSOR_FILTER_MISMATCH`) | Tất cả trả `422` đúng mã lỗi | **Đạt** |
| ID sai định dạng (`not-a-uuid`) | `/api/v1/alerts/not-a-uuid`, `/alerts/not-a-uuid/events`, `/events/not-a-uuid/raws` vs `/api/v1/events/not-a-uuid` | Các route dùng `UUID` annotation trả `422 uuid_parsing`; riêng `/api/v1/events/{id:uuid}` trả `404` để bảo toàn hành vi tắt cờ `/api/v1/events/stream` | `422` / `404` đúng thiết kế route | **Đạt** |
| UUID hợp lệ không tồn tại / khác scope | `ffffffff-ffff-4fff-8fff-ffffffffffff` và dữ liệu `replay:n42-112` (`4444...`, `dddd...`) | Tất cả trả `404` (`EVENT_NOT_FOUND` / `ALERT_NOT_FOUND`) | Tất cả trả `404` | **Đạt** |
| Ranh giới `raw_payload` & RBAC `raw.read` | `/api/v1/events/{id}/raws?received_at=...` | Tắt cờ → `404`; thiếu `raw.read` → `403`; có `raw.read` → `200` trả đúng `raw_id` & `raw_payload` theo `(event_id, received_at)`; `replay` → `404` | `404` / `403` / `200` (`05555555-...5552` vs `...5551`) / `404` | **Đạt** |

---

## 4. Minh chứng Request, HTTP Status và JSON Response thực tế

Dưới đây là log HTTP request, mã trạng thái và JSON response nguyên văn thu từ lần chạy thực tế trên PostgreSQL `16.15` / TimescaleDB `2.31.0` để QA (`N42-87`) và FE (`N42-115`) đối chiếu trực tiếp với kết quả SQL ở Mục 2.

### 4.1. Danh sách `events` có trùng timestamp (`limit=2`, không chứa `raw_payload`)

- **Request:** `GET /api/v1/events?from=2026-12-24T09:00:00Z&to=2026-12-24T11:00:00Z&limit=2`
- **HTTP Status:** `200 OK`

```json
{
  "items": [
    {
      "id": "22222222-2222-4222-8222-222222222222",
      "event_timestamp": "2026-12-24T10:00:00Z",
      "received_at": "2026-12-24T10:00:00Z",
      "source_ip": "192.0.2.10",
      "hostname": "r1-consistency",
      "facility": 23,
      "severity": 3,
      "vendor_severity": null,
      "timestamp_origin": "PARSED",
      "interface": "TenGigE0/1/0/4",
      "state": "UP",
      "severity_label": "ERROR",
      "vendor": "cisco",
      "program": "ifmgr",
      "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
      "category": "interface_status",
      "message": "Interface TenGigE0/1/0/4 changed state to UP",
      "parse_status": "parsed"
    },
    {
      "id": "11111111-1111-4111-8111-111111111111",
      "event_timestamp": "2026-12-24T10:00:00Z",
      "received_at": "2026-12-24T10:00:00Z",
      "source_ip": "192.0.2.10",
      "hostname": "r1-consistency",
      "facility": 23,
      "severity": 3,
      "vendor_severity": null,
      "timestamp_origin": "PARSED",
      "interface": "TenGigE0/1/0/4",
      "state": "DOWN",
      "severity_label": "ERROR",
      "vendor": "cisco",
      "program": "ifmgr",
      "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
      "category": "interface_status",
      "message": "Interface TenGigE0/1/0/4 changed state to DOWN",
      "parse_status": "parsed"
    }
  ],
  "next_cursor": "eyJ0cyI6IjIwMjYtMTItMjRUMTA6MDA6MDArMDA6MDAiLCJyZWMiOiIyMDI2LTEyLTI0VDEwOjAwOjAwKzAwOjAwIiwiaWQiOiIxMTExMTExMS0xMTExLTQxMTEtODExMS0xMTExMTExMTExMTEiLCJmaCI6IjY3MTY3MThkODQwM2E2YjQifQ==",
  "has_more": true,
  "total_matched": null
}
```

### 4.2. Chi tiết `event` khi `event_time IS NULL` (`RECEIVED_FALLBACK`)

- **Request:** `GET /api/v1/events/33333333-3333-4333-8333-333333333333?event_timestamp=2026-12-24T09:55:00Z`
- **HTTP Status:** `200 OK`

```json
{
  "id": "33333333-3333-4333-8333-333333333333",
  "event_timestamp": "2026-12-24T09:55:00Z",
  "received_at": "2026-12-24T09:55:00Z",
  "source_ip": "192.0.2.10",
  "hostname": "r1-consistency",
  "facility": 23,
  "severity": null,
  "vendor_severity": null,
  "timestamp_origin": "RECEIVED_FALLBACK",
  "interface": "TenGigE0/1/0/4",
  "state": "DOWN",
  "severity_label": "UNKNOWN",
  "vendor": "cisco",
  "program": "ifmgr",
  "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
  "category": "interface_status",
  "message": "Interface TenGigE0/1/0/4 changed state to DOWN",
  "parse_status": "parsed"
}
```

### 4.3. Locator `events` mơ hồ (`409` khi thiếu `received_at` vs `200` khi truyền đủ) và Drill-down `/raws`

#### (a) Thiếu `received_at` khi có 2 bản ghi cùng `(id, event_timestamp)`

- **Request:** `GET /api/v1/events/55555555-5555-4555-8555-555555555555?event_timestamp=2026-12-24T09:50:00Z`
- **HTTP Status:** `409 Conflict`

```json
{
  "detail": {
    "code": "AMBIGUOUS_EVENT_LOCATOR",
    "message": "Multiple events match (id, event_timestamp); provide received_at"
  }
}
```

#### (b) Truyền đủ `received_at=2026-12-24T09:50:02Z`

- **Request:** `GET /api/v1/events/55555555-5555-4555-8555-555555555555?event_timestamp=2026-12-24T09:50:00Z&received_at=2026-12-24T09:50:02Z`
- **HTTP Status:** `200 OK`

```json
{
  "id": "55555555-5555-4555-8555-555555555555",
  "event_timestamp": "2026-12-24T09:50:00Z",
  "received_at": "2026-12-24T09:50:02Z",
  "source_ip": "192.0.2.10",
  "hostname": "r2-consistency",
  "facility": 23,
  "severity": 2,
  "vendor_severity": null,
  "timestamp_origin": "PARSED",
  "interface": "TenGigE0/1/0/4",
  "state": "UP",
  "severity_label": "CRITICAL",
  "vendor": "cisco",
  "program": "ifmgr",
  "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
  "category": "interface_status",
  "message": "Ambiguous locator delivery rx2 UP",
  "parse_status": "parsed"
}
```

#### (c) Drill-down `/raws` theo đúng `(event_id, received_at)` khi bật cờ & có quyền `raw.read`

- **Request:** `GET /api/v1/events/55555555-5555-4555-8555-555555555555/raws?received_at=2026-12-24T09:50:02Z` (Header `X-N42-Proto-Role: admin`)
- **HTTP Status:** `200 OK`

```json
{
  "event_id": "55555555-5555-4555-8555-555555555555",
  "event_received_at": "2026-12-24T09:50:02Z",
  "total": 1,
  "items": [
    {
      "raw_id": "05555555-5555-4555-8555-555555555552",
      "received_at": "2026-12-24T09:50:02Z",
      "ingest_source": "udp",
      "parse_status": "success",
      "parse_error": null,
      "is_creator": true,
      "source_ip": "192.0.2.10",
      "auth_method": null,
      "payload_encoding": "utf-8",
      "raw_payload": "<186>r2-consistency SECRET_RAW_AMBIG_RX2",
      "payload_text": "<186>r2-consistency SECRET_RAW_AMBIG_RX2",
      "payload_truncated": false,
      "original_payload_size": null
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```

### 4.4. Bộ lọc `alerts` và Chi tiết `alert` (đối soát `rule_key` & `rule_version`)

#### (a) Lọc `alerts` theo tổ hợp `hostname`, `rule_key`, `signal_status`, `workflow_status`

- **Request:** `GET /api/v1/alerts?hostname=r2-consistency&rule_key=bgp_peer_down&signal_status=recovered&workflow_status=acknowledged`
- **HTTP Status:** `200 OK`

```json
{
  "items": [
    {
      "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
      "incident_name": "BGP peer flap low",
      "rule_key": "bgp_peer_down",
      "rule_version": "v1-baseline",
      "group_values": {
        "slot": "low",
        "peer_ip": "192.0.2.254"
      },
      "hostname": "r2-consistency",
      "severity": 2,
      "signal_status": "recovered",
      "workflow_status": "acknowledged",
      "state_version": 1,
      "first_seen": "2026-12-24T09:50:02+00:00",
      "last_seen": "2026-12-24T10:00:00+00:00",
      "event_count": 1,
      "summary": "Disambiguated evidence locator test",
      "evidence_review_required": false,
      "created_at": "2026-12-28T13:08:20.432001+00:00",
      "updated_at": "2026-12-28T13:08:20.432001+00:00"
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```

#### (b) Chi tiết `alert_tie_high` (`rule_key="link_flap"`, `rule_version="v2-consistency"`)

- **Request:** `GET /api/v1/alerts/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb`
- **HTTP Status:** `200 OK`

```json
{
  "id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
  "incident_name": "Link flap high",
  "rule_key": "link_flap",
  "rule_version": "v2-consistency",
  "group_values": {
    "slot": "high",
    "interface_name": "TenGigE0/1/0/4"
  },
  "hostname": "r1-consistency",
  "severity": 3,
  "signal_status": "active",
  "workflow_status": "new",
  "state_version": 1,
  "first_seen": "2026-12-24T09:55:00+00:00",
  "last_seen": "2026-12-24T10:00:00+00:00",
  "event_count": 3,
  "summary": "Multi-evidence tie test",
  "evidence_review_required": false,
  "created_at": "2026-12-28T13:08:20.432001+00:00",
  "updated_at": "2026-12-28T13:08:20.432001+00:00"
}
```

#### (c) Chi tiết `alert_tie_low` (`rule_key="bgp_peer_down"`, `rule_version="v1-baseline"`)

- **Request:** `GET /api/v1/alerts/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa`
- **HTTP Status:** `200 OK`

```json
{
  "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  "incident_name": "BGP peer flap low",
  "rule_key": "bgp_peer_down",
  "rule_version": "v1-baseline",
  "group_values": {
    "slot": "low",
    "peer_ip": "192.0.2.254"
  },
  "hostname": "r2-consistency",
  "severity": 2,
  "signal_status": "recovered",
  "workflow_status": "acknowledged",
  "state_version": 1,
  "first_seen": "2026-12-24T09:50:02+00:00",
  "last_seen": "2026-12-24T10:00:00+00:00",
  "event_count": 1,
  "summary": "Disambiguated evidence locator test",
  "evidence_review_required": false,
  "created_at": "2026-12-28T13:08:20.432001+00:00",
  "updated_at": "2026-12-28T13:08:20.432001+00:00"
}
```

### 4.5. Danh sách `evidence` đối soát từng mục theo `(event_id, event_received_at, correlation_scope)`

#### (a) `alert_tie_high` — 3 mục bằng chứng (gồm tie `event_received_at` và `event_time: null`)

- **Request:** `GET /api/v1/alerts/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb/events?limit=10`
- **HTTP Status:** `200 OK`

```json
{
  "items": [
    {
      "event_id": "22222222-2222-4222-8222-222222222222",
      "event_received_at": "2026-12-24T10:00:00+00:00",
      "relation_type": "trigger",
      "evidence_active": true,
      "matched_at": "2026-12-24T10:00:00+00:00",
      "invalidated_at": null,
      "invalidation_reason": null,
      "event_time": "2026-12-24T10:00:00+00:00",
      "effective_ts": "2026-12-24T10:00:00+00:00",
      "time_status": "parsed",
      "source_ip": "192.0.2.10",
      "hostname": "r1-consistency",
      "vendor": "cisco",
      "facility": 23,
      "severity": 3,
      "program": "ifmgr",
      "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
      "category": "interface_status",
      "message": "Interface TenGigE0/1/0/4 changed state to UP",
      "attributes": {
        "interface_name": "TenGigE0/1/0/4",
        "interface_state": "UP"
      },
      "normalization_status": "success"
    },
    {
      "event_id": "11111111-1111-4111-8111-111111111111",
      "event_received_at": "2026-12-24T10:00:00+00:00",
      "relation_type": "correlated",
      "evidence_active": true,
      "matched_at": "2026-12-24T10:00:00+00:00",
      "invalidated_at": null,
      "invalidation_reason": null,
      "event_time": "2026-12-24T10:00:00+00:00",
      "effective_ts": "2026-12-24T10:00:00+00:00",
      "time_status": "parsed",
      "source_ip": "192.0.2.10",
      "hostname": "r1-consistency",
      "vendor": "cisco",
      "facility": 23,
      "severity": 3,
      "program": "ifmgr",
      "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
      "category": "interface_status",
      "message": "Interface TenGigE0/1/0/4 changed state to DOWN",
      "attributes": {
        "interface_name": "TenGigE0/1/0/4",
        "interface_state": "DOWN"
      },
      "normalization_status": "success"
    },
    {
      "event_id": "33333333-3333-4333-8333-333333333333",
      "event_received_at": "2026-12-24T09:55:00+00:00",
      "relation_type": "supporting_down",
      "evidence_active": true,
      "matched_at": "2026-12-24T09:55:00+00:00",
      "invalidated_at": null,
      "invalidation_reason": null,
      "event_time": null,
      "effective_ts": "2026-12-24T09:55:00+00:00",
      "time_status": "unknown",
      "source_ip": "192.0.2.10",
      "hostname": "r1-consistency",
      "vendor": "cisco",
      "facility": 23,
      "severity": null,
      "program": "ifmgr",
      "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
      "category": "interface_status",
      "message": "Interface TenGigE0/1/0/4 changed state to DOWN",
      "attributes": {
        "interface_name": "TenGigE0/1/0/4",
        "interface_state": "DOWN"
      },
      "normalization_status": "success"
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```

#### (b) `alert_tie_low` — 1 mục bằng chứng phân biệt chính xác `event_received_at = 2026-12-24T09:50:02+00:00`

- **Request:** `GET /api/v1/alerts/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/events?limit=10`
- **HTTP Status:** `200 OK`

```json
{
  "items": [
    {
      "event_id": "55555555-5555-4555-8555-555555555555",
      "event_received_at": "2026-12-24T09:50:02+00:00",
      "relation_type": "correlated",
      "evidence_active": true,
      "matched_at": "2026-12-24T09:50:02+00:00",
      "invalidated_at": null,
      "invalidation_reason": null,
      "event_time": "2026-12-24T09:50:00+00:00",
      "effective_ts": "2026-12-24T09:50:00+00:00",
      "time_status": "parsed",
      "source_ip": "192.0.2.10",
      "hostname": "r2-consistency",
      "vendor": "cisco",
      "facility": 23,
      "severity": 2,
      "program": "ifmgr",
      "mnemonic": "PKT_INFRA-LINK-3-UPDOWN",
      "category": "interface_status",
      "message": "Ambiguous locator delivery rx2 UP",
      "attributes": {
        "interface_name": "TenGigE0/1/0/4",
        "interface_state": "UP"
      },
      "normalization_status": "success"
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```

#### (c) `alert_empty` — Ca phòng vệ dữ liệu bất nhất 0 dòng `alert_events`

- **Request:** `GET /api/v1/alerts/cccccccc-cccc-4ccc-8ccc-cccccccccccc/events`
- **HTTP Status:** `200 OK`

```json
{
  "items": [],
  "has_more": false,
  "next_cursor": null
}
```

### 4.6. Minh chứng Ma trận Lỗi (Cursor sai, ID sai định dạng, ID không tồn tại / khác scope)

```json
{
  "alerts_bad_cursor": {
    "request": "GET /api/v1/alerts?cursor=bad-cursor",
    "status_code": 422,
    "json": { "detail": { "code": "INVALID_CURSOR" } }
  },
  "evidence_bad_cursor": {
    "request": "GET /api/v1/alerts/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb/events?cursor=bad-cursor",
    "status_code": 422,
    "json": { "detail": { "code": "INVALID_CURSOR" } }
  },
  "alert_malformed_id": {
    "request": "GET /api/v1/alerts/not-a-uuid",
    "status_code": 422,
    "json": {
      "detail": [
        {
          "type": "uuid_parsing",
          "loc": ["path", "alert_id"],
          "msg": "Input should be a valid UUID, invalid character: found `n` at 0",
          "input": "not-a-uuid",
          "ctx": { "error": "invalid character: found `n` at 0" }
        }
      ]
    }
  },
  "event_malformed_id": {
    "request": "GET /api/v1/events/not-a-uuid?event_timestamp=2026-12-24T10:00:00Z",
    "status_code": 404,
    "json": { "detail": "Not Found" }
  },
  "alert_missing_404": {
    "request": "GET /api/v1/alerts/ffffffff-ffff-4fff-8fff-ffffffffffff",
    "status_code": 404,
    "json": { "detail": { "code": "ALERT_NOT_FOUND" } }
  },
  "event_missing_404": {
    "request": "GET /api/v1/events/ffffffff-ffff-4fff-8fff-ffffffffffff?event_timestamp=2026-12-24T10:00:00Z",
    "status_code": 404,
    "json": {
      "detail": {
        "code": "EVENT_NOT_FOUND",
        "message": "Event not found"
      }
    }
  },
  "alert_replay_scope_404": {
    "request": "GET /api/v1/alerts/dddddddd-dddd-4ddd-8ddd-dddddddddddd",
    "status_code": 404,
    "json": { "detail": { "code": "ALERT_NOT_FOUND" } }
  }
}
```

> **Lưu ý cho QA về hành vi ID sai định dạng trên `/api/v1/events/{id}`:**
> Route chi tiết sự kiện trong `app/api/events.py` khai báo converter đường dẫn `/{id:uuid}` của Starlette để khi tắt cờ `N42_ENABLE_EVENT_STREAM=false`, lời gọi `GET /api/v1/events/stream` trả `404 Not Found` (được bảo vệ bởi test hồi quy `tests/test_alert_update_stream_api.py`). Vì vậy, chuỗi không phải UUID ở `GET /api/v1/events/not-a-uuid` trả `404 {"detail": "Not Found"}`, trong khi UUID hợp lệ không tồn tại trả `404 {"detail": {"code": "EVENT_NOT_FOUND", ...}}`. Ngược lại, `/api/v1/events/{id}/raws`, `/api/v1/alerts/{alert_id}`, `/api/v1/alerts/{alert_id}/events` và `/api/v1/alerts/{alert_id}/history` validate tham số `UUID` ở tầng FastAPI nên trả `422` (`uuid_parsing`).

---

## 5. Gói Bàn giao Tích hợp cho FE (`N42-115` — Huy) và QA (`N42-87` — Kiệt)

### 5.1. Phạm vi nguồn (`correlation_scope`)
- Toàn bộ API đọc vận hành (`GET /api/v1/events`, `GET /api/v1/events/{id}`, `GET /api/v1/events/{id}/raws`, `GET /api/v1/alerts`, `GET /api/v1/alerts/{id}`, `GET /api/v1/alerts/{id}/events`, `GET /api/v1/alerts/{id}/history`) **cố định lọc `correlation_scope = 'live'`**.
- Mọi dữ liệu replay/backfill (`correlation_scope != 'live'`, ví dụ `replay:*`) đều bị ẩn ở danh sách và trả `404` ở các API chi tiết/drill-down.

### 5.2. Quy tắc sử dụng Locator xuyên suốt `events` ↔ `evidence` ↔ `raws`
1. **Từ danh sách `events` (`EventView`) hoặc danh sách `evidence` (`/api/v1/alerts/{id}/events`) sang chi tiết `EventView`:**
   - Gọi `GET /api/v1/events/{id}?event_timestamp={effective_ts}&received_at={received_at}`:
     - Với mục từ `/api/v1/events`: truyền `id = item.id`, `event_timestamp = item.event_timestamp`, và **khuyến nghị truyền luôn `received_at = item.received_at`**.
     - Với mục từ `/api/v1/alerts/{id}/events`: truyền `id = item.event_id`, `event_timestamp = item.effective_ts`, và **`received_at = item.event_received_at`**.
   - Nếu client chỉ truyền `(id, event_timestamp)` mà gặp bản ghi trùng `(id, effective_ts)` khác `received_at`, API trả **`409` (`detail.code = "AMBIGUOUS_EVENT_LOCATOR"`)**; truyền bổ sung `received_at` sẽ phân giải chính xác bản ghi (`200 OK`).
2. **Từ `EventView` hoặc `evidence` sang drill-down gói tin gốc (`raw_payload`):**
   - `raw_payload` **không bao giờ** xuất hiện trong `/api/v1/events*` (danh sách/chi tiết) hay `/api/v1/alerts*`.
   - Chỉ khi môi trường bật `N42_ENABLE_RAW_READ_API=true` và tài khoản có quyền `raw.read`, FE mới gọi `GET /api/v1/events/{event_id}/raws?received_at={received_at}` (trong đó `received_at` lấy từ `EventView.received_at` hoặc `evidence.event_received_at`).

### 5.3. Quy tắc biểu diễn `event_time` nullable
- **`EventView` (`/api/v1/events`, `/api/v1/events/{id}`):** Trường `event_timestamp` luôn khác `null` (`COALESCE(event_time, received_at)`). Khi `public.events.event_time IS NULL`, API trả `event_timestamp = received_at` kèm `timestamp_origin = "RECEIVED_FALLBACK"`.
- **Evidence (`/api/v1/alerts/{id}/events`):** Trả đồng thời cả `event_time` (có thể là `null` khi `time_status = "unknown"`), `event_received_at` (non-null) và `effective_ts` (`COALESCE(event_time, received_at)`, non-null). FE dùng `effective_ts` để hiển thị mốc thời gian thống nhất với `EventView.event_timestamp`, và dùng `event_time === null` (hoặc `time_status`) nếu cần hiển thị nhãn fallback.

### 5.4. Lệnh chạy lại bộ kiểm thử đối soát trên TimescaleDB

```powershell
# Trường hợp 1: Không đặt N42_TEST_DB_DSN -> fixture tự khởi tạo container timescale/timescaledb:latest-pg16 tạm thời và áp đủ 3 file migration Storage v2
python -m pytest -v -rs tests/test_n42_112_api_consistency_postgres.py

# Trường hợp 2: Chạy trên instance TimescaleDB lab có sẵn (tự tạo database tạm n42_112_consistency_* rồi dọn sạch sau khi chạy)
$env:N42_TEST_DB_DSN = "postgresql://<db_user>:<db_pass>@127.0.0.1:5432/postgres"
python -m pytest -v -rs tests/test_n42_112_api_consistency_postgres.py
```

Kết quả kiểm chứng thực tế: **`4 passed in 20.73s` (`0 skipped`)**.
