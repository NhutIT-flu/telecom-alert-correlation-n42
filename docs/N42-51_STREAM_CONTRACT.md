# Hợp đồng Luồng Cập nhật Trực tiếp (N42-51) — SSE + REST Catch-up

**Trạng thái:** ĐỀ XUẤT v1.0.0-draft (tham khảo phương án SSE & outbox tại PR #51 — chưa merge vào `main`; chờ TL, BE3 và FE xác nhận trước khi chốt tích hợp)  
**Ticket:** N42-51 · **Phụ trách:** Phạm Hoàng Long (BE1) · **Phối hợp:** N42-62, N42-67, N42-53, N42-85, N42-58  
**Đặc tả OpenAPI:** [openapi-stream-v1.yaml](openapi-stream-v1.yaml) (bổ sung cho [openapi-v1.yaml](openapi-v1.yaml))

---

## 1. Lựa chọn giao thức và ranh giới với API truy vấn

| Hạng mục | Phương án chọn cho demo Cisco IOS XR | Lý do & phạm vi |
|---|---|---|
| **Giao thức** | **Server-Sent Events (SSE)** (`text/event-stream`) + **REST Catch-up** | Dữ liệu dashboard là luồng đẩy 1 chiều Server → FE; trình duyệt hỗ trợ sẵn `EventSource` kèm `Last-Event-ID`; tận dụng hạ tầng outbox đã có ở PR #51. |
| **WebSocket** | **Không dùng** | Ngoài phạm vi mặc định của N42-51 và SRS FR-11 / TC-UI-005. |
| **Login / RBAC** | **Không triển khai cho demo** | Thực hiện theo yêu cầu N42-51 & N42-85; vẫn áp dụng giới hạn kết nối, kích thước frame, bộ lọc và xử lý client chậm. |
| **REST Query gốc** | `GET /api/v1/events`, `GET /api/v1/alerts` | Vẫn là nguồn chuẩn cho tải lần đầu, xem lịch sử, lọc và phân trang. Kênh SSE chỉ đẩy thay đổi mới và **không thay thế** REST query. |

---

## 2. Hai kênh dữ liệu tách biệt (không trộn schema)

### 2.1. Kênh Event đã chuẩn hóa (`EventView`)
- **SSE:** `GET /api/v1/events/stream?from=<UTC>[&to=<UTC>&hostname=...&vendor=...&severity=...&after=<cursor>]`
- **REST Catch-up:** `GET /api/v1/events?from=<UTC>&after=<cursor>[&to=<UTC>&hostname=...&vendor=...&severity=...&limit=<1..500>]` (mặc định `limit=50`)
- **Ràng buộc:**
  - `from` bắt buộc (UTC ISO-8601); `to` tùy chọn (`from <= to`); `vendor` được trim và lowercase; `severity` trong `0..7`.
  - Không dùng đồng thời `cursor` (phân trang lịch sử) và `after` (catch-up stream) → `422 CURSOR_CONFLICT`.
  - Chỉ đọc bản ghi đã commit trong `correlation_scope = 'live'` qua bảng `event_stream_outbox`. Parse lỗi hoặc receipt trùng không tạo bản ghi outbox mới.

**Ví dụ frame SSE (`event: events`):**
```text
event: ready
data: {"cursor":"WzAsIjAxMjM0NTY3ODlhYmNkZWYiXQ"}

id: WzEsIjAxMjM0NTY3ODlhYmNkZWYiXQ
event: events
data: {"items":[{"id":"11111111-1111-4111-8111-111111111111","event_timestamp":"2026-11-13T02:06:45.781000Z","received_at":"2026-12-16T06:00:01Z","source_ip":"192.0.2.10","hostname":"192.0.2.10","facility":null,"severity":null,"vendor_severity":3,"timestamp_origin":"PARSED","interface":"TenGigE0/1/0/4","state":"DOWN","severity_label":"UNKNOWN","vendor":"cisco","program":null,"mnemonic":"PKT_INFRA-LINK-3-UPDOWN","category":"interface_status","message":"Interface TenGigE0/1/0/4, changed state to Down","parse_status":"parsed"}],"count":1}
```

### 2.2. Kênh Alert tương quan (`AlertView`)
- **SSE:** `GET /api/v1/alerts/stream[?after=<cursor>&from=<UTC>&to=<UTC>&hostname=...&rule_key=...&signal_status=...&workflow_status=...]` (tương thích ngược với dạng tối giản chỉ dùng `after` ở PR #51; các bộ lọc bổ sung hoàn toàn tùy chọn)
- **REST Catch-up:** `GET /api/v1/alerts/changes?after=<cursor>[&limit=<1..500>&from=<UTC>&to=<UTC>&hostname=...&rule_key=...&signal_status=...&workflow_status=...]` (mặc định `limit=100`, giữ tương thích tham số `limit` ở PR #51)
- **Ràng buộc:**
  - Bộ lọc khớp với `GET /api/v1/alerts`: `from` (`last_seen >= from`), `to` (`last_seen < to`, `from < to`), `hostname`, `rule_key`, `signal_status` (`active | recovered`), `workflow_status` (`new | acknowledged | closed`).
  - Dữ liệu lấy từ `alert_stream_outbox` (được ghi qua trigger `trg_alert_stream_publish` trên `alert_state_history` ở `correlation_scope = 'live'`). Bản ghi khớp bộ lọc trả về full snapshot trong `items`; bản ghi cùng `hostname`/`rule_key` nhưng **rời khỏi bộ lọc động** (`signal_status`, `workflow_status`, `from`/`to` — ví dụ `active → recovered` hoặc `new → acknowledged`) trả về cặp `{"id", "state_version"}` trong `removed` trên **cả SSE lẫn REST catch-up**.

**Ví dụ frame SSE (`event: alerts`):**
```text
event: ready
data: {"cursor":"WzUsImFsZXJ0cy1maWx0ZXItaGFzaCJd"}

id: WzYsImFsZXJ0cy1maWx0ZXItaGFzaCJd
event: alerts
data: {"items":[{"id":"22222222-2222-4222-8222-222222222222","incident_name":"Cisco Link Flap","rule_key":"link_flap","rule_version":"1","group_values":{"device":"192.0.2.10","interface":"TenGigE0/1/0/4"},"hostname":"192.0.2.10","severity":3,"signal_status":"active","workflow_status":"new","state_version":1,"first_seen":"2026-12-16T06:00:00Z","last_seen":"2026-12-16T06:00:10Z","event_count":5,"summary":"5 transitions within 60s","evidence_review_required":false,"created_at":"2026-12-16T06:00:10Z","updated_at":"2026-12-16T06:00:10Z"}],"count":1,"removed":[]}

id: WzcsImFsZXJ0cy1maWx0ZXItaGFzaCJd
event: alerts
data: {"items":[],"count":0,"removed":[{"id":"22222222-2222-4222-8222-222222222222","state_version":2}]}
```

---

## 3. Cursor, Reconnect, Chống trùng & Giới hạn tài nguyên

- **Cấu trúc Cursor & Khởi tạo không bỏ sót sự kiện:** Base64 URL-safe mã hóa `[publish_sequence, filter_hash]`.
  - **Khởi tạo REST snapshot ↔ SSE không mất sự kiện (2 cách tương đương):**
    1. **Khuyến nghị (miễn nhiễm lệch đồng hồ):** FE mở SSE (`/api/v1/events/stream`, `/api/v1/alerts/stream`) **trước** để nhận frame `ready` (`cursor = C0`) và đệm tạm các frame đến sau `C0` → tải REST snapshot ban đầu (`GET /api/v1/events`, `GET /api/v1/alerts`) → gộp và khử trùng xuống UI.
    2. **Khi tải REST `GET /api/v1/events` trước:** Khi `N42_ENABLE_EVENT_STREAM=true` và tải trang đầu (`cursor` và `after` đều bỏ trống), `GET /api/v1/events` đọc `watermark` từ `event_stream_counter` **trong cùng snapshot `REPEATABLE READ`** với danh sách trả về và trả kèm header **`X-Stream-Cursor`** (mã hóa cho stream live `to=None`). Khi mốc `to` của snapshot bao phủ tới hiện tại server, FE truyền `after=<X-Stream-Cursor>` khi mở `/api/v1/events/stream` để không bỏ sót event commit giữa REST và SSE.
  - Khi kết nối mới **không truyền** `after` / `Last-Event-ID`: server đặt vị trí ban đầu tại **watermark commit hiện tại** và gửi frame `ready` (chỉ phát thay đổi mới từ thời điểm kết nối).
  - Khi kết nối lại **có truyền** `Last-Event-ID` hoặc `after`: chỉ nhận bản ghi có `publish_sequence > after` và khớp đúng bộ lọc (`filter_hash`). Sai định dạng hoặc lệch bộ lọc → `422 INVALID_CURSOR`.
  - Nếu cursor cũ hơn mốc retention của outbox (mặc định `168` giờ, tối thiểu `24` giờ) hoặc lớn hơn `watermark` hiện tại của DB → trả `410 CURSOR_EXPIRED` trước khi stream, hoặc gửi `event: reset` (`{"code":"CURSOR_EXPIRED"}`) và đóng stream. FE xóa cursor và tải lại snapshot qua REST query.
- **Chống trùng phía nhận (FE):**
  - Event: khử trùng **bắt buộc theo cặp khóa tổ hợp `(id, received_at)`** của Storage v2 (không dùng riêng `id` để tránh nhầm bản ghi khác phân vùng `received_at`).
  - Alert: áp dụng **cùng quy tắc cho cả SSE (`event: alerts`) và REST catch-up (`GET /api/v1/alerts/changes`)** theo thứ tự `state_version` tăng dần (theo dõi `last_version[id]`):
    - Với từng phần tử trong `items`: upsert theo `id` nếu chưa có hoặc `incoming.state_version > last_version[id]`.
    - Với từng phần tử trong `removed` (`{id, state_version}`): nếu `incoming.state_version > last_version[id]` thì cập nhật `last_version[id]` và **gỡ `id` khỏi bảng** (nếu `id` chưa có trên bảng thì bỏ qua). Cách này đảm bảo danh sách ID trên FE luôn khớp với một lần gọi REST `GET /api/v1/alerts` mới cùng bộ lọc.
- **Giới hạn tài nguyên & Client đọc chậm (Hardening bổ sung trên nền PR #51):**
  - Số kết nối SSE đồng thời tối đa: **`20` / endpoint / process** (`N42_SSE_MAX_STREAMS`, mặc định `20`); vượt ngưỡng trả `429 TOO_MANY_STREAMS`. Quota được kiểm tra và giữ **trước** truy vấn DB khởi tạo để bảo vệ tải PostgreSQL; mọi lỗi khởi tạo (`410`/`503`) hoặc đóng stream ngay trước frame đầu đều giải phóng slot an toàn.
  - Kích thước tối đa mỗi frame SSE: **`65536` bytes (64 KiB)** tính cả phần vỏ SSE (`id:`, `event:`, `data:`, `"count"`, `\n\n`) (`N42_SSE_MAX_FRAME_BYTES`). Item đơn lẻ vượt quá ngưỡng → gửi `event: reset` mã `OVERSIZED_EVENT` / `OVERSIZED_ALERT` kèm `after` và đóng kết nối.
  - Heartbeat khi rỗi: comment `: keep-alive` mỗi `N42_SSE_KEEPALIVE_SECONDS` (mặc định `1.0s`), không tăng cursor.
  - Client chậm / treo (`N42_SSE_SLOW_CLIENT_TIMEOUT_SECONDS`, mặc định `15.0s`): nếu việc giao một frame vượt ngưỡng timeout, server **đóng ngay kết nối** (không đẩy thêm frame lên socket đang nghẽn) để giải phóng slot và tránh phình RAM; client kết nối lại bằng cursor cuối đã nhận.
  - Cấu hình & DB: các biến `N42_SSE_*` được kiểm tra hợp lệ (hữu hạn, đúng miền) lúc khởi động ứng dụng; truy vấn outbox chạy `READ ONLY`, `REPEATABLE READ`, `statement_timeout='3s'`. Trigger `trg_alert_stream_publish` kiểm tra `alert_stream_counter.enabled` (`enabled_until`) trước khi kiểm tra scope `'live'` và chỉ tăng `last_sequence` sau khi xác định đúng alert `'live'` (không nhảy số đối với bản ghi `replay:*`); tiến trình bật `N42_ENABLE_ALERT_STREAM=true` giữ lease (mặc định `false` sau migration, fail-fast nếu thiếu schema, và các tiến trình tắt flag không ghi đè tắt nhầm tiến trình đang bật). Để giữ nguyên baseline kiểm tra 9 bảng của `docker/init-db.sql`, hai migration outbox ([20261215_n42_004_event_stream.sql](../docker/migrations/20261215_n42_004_event_stream.sql) và [20261215_n42_alert_stream.sql](../docker/migrations/20261215_n42_alert_stream.sql)) được áp dụng trước khi chạy `init-app-role.sh` (hoặc cấp quyền `DELETE` riêng trên 2 bảng outbox cho `n42_app` khi bật stream). Đo tải khi lọc thưa trên outbox sẽ đối soát thêm trong `N42-58`.

---

## 4. Bảng xác nhận liên module (chờ xác nhận trước khi đóng N42-51)

| Vai trò | Thành viên | Nội dung cần xác nhận | Trạng thái |
|---|---|---|---|
| **BE1 (Owner)** | Phạm Hoàng Long | Hợp đồng SSE, OpenAPI, endpoint, giới hạn tài nguyên & kiểm thử | Đề xuất v1.0.0-draft |
| **BE3** | Nguyễn Duy Minh | Ranh giới `events` / `event_stream_outbox` và `alerts` / `alert_stream_outbox` (`N42-85`) | Chờ xác nhận |
| **FE** | Lê Khắc Huy | Cách dùng REST snapshot đầu + SSE `ready`/`events`/`alerts`/`reset` + dedupe (`N42-53`) | Chờ xác nhận |
| **TL** | Phạm Minh Nhựt | Phê duyệt giao thức SSE và phạm vi demo Cisco IOS XR | Chờ xác nhận |
| **QA** | Ngô Châu Kiệt | Nghiệm thu độc lập theo AC N42-51 (`TC-UI-005`, `TC-INT-002`) | Chờ kiểm thử |
