# Bàn giao giao diện backend cho Frontend N4.2

**Nguồn:** checkout `telecom-alert-correlation-n42-ingestion-normalization`, nhánh `feature/ingestion-normalization-integration`  
**Ngày đối chiếu:** 15/12/2026  
**Mục đích:** cung cấp hợp đồng HTTP/SSE và cách tích hợp UI theo **handler đang chạy trong code**, không lấy schema mục tiêu chưa gắn route làm endpoint đã có.

## 1. Điểm bắt đầu tích hợp

Backend là FastAPI, mọi route nghiệp vụ có tiền tố `/api`. Bản lab cô lập trong `docker-compose.pipeline.yml` publish HTTP ở `127.0.0.1:18080` mặc định (`N42_LAB_HTTP_PORT` có thể đổi). API process và rule worker là **hai tiến trình khác nhau**. Nếu chỉ chạy API, FE vẫn đọc được event đã lưu nhưng không nên giả định alert tương quan mới sẽ xuất hiện; `rule-worker` phải được bật với profile `rule` và coverage phải an toàn.

Trong frontend cùng checkout, `frontend/vite.config.ts` proxy `/api` sang `VITE_DEV_PROXY_TARGET`, mặc định `http://127.0.0.1:8000`. Với lab pipeline cổng 18080, cấu hình dev cần cho proxy trỏ tới origin backend thực tế. `frontend/src/services/api.ts` dùng Axios `baseURL='/api'` nếu không đặt `VITE_API_BASE_URL`; các lời gọi `/v1/...` và `/health` đã phù hợp với proxy này. `frontend/src/api/statisticsApi.ts` lại ghép `${VITE_API_BASE_URL}/api/v1/statistics/events`, nên **không đặt `VITE_API_BASE_URL=/api`** khi dùng client thống kê hiện tại: URL sẽ thành `/api/api/v1/...`. Với frontend hiện có, cách nhất quán là để `VITE_API_BASE_URL` rỗng/không đặt và dùng Vite proxy `/api`. Backend không cấu hình CORS middleware trong `app/main.py`; khi FE chạy khác origin, cần proxy cùng origin hoặc cấu hình hạ tầng tương đương.

Ví dụ `.env.local` cho Vite khi API lab đang ở cổng mặc định:

```dotenv
VITE_DEV_PROXY_TARGET=http://127.0.0.1:18080
VITE_USE_MOCK=false
# Không đặt VITE_API_BASE_URL với hai client hiện tại.
```

Kiểm tra nhanh trước khi nối UI: `GET /api/health` trả 200 và `GET /api/pipeline/health` trả 200 khi normalization runtime `running`. Health process `UP` không bảo đảm DB, rule worker hoặc stream đã sẵn sàng. Tài liệu thiết kế sâu hơn ở [BACKEND_DESIGN_CURRENT.md](BACKEND_DESIGN_CURRENT.md).

## 2. Danh mục route và cờ bật

| Nhu cầu FE | Method và path | Điều kiện runtime | Ghi chú |
| --- | --- | --- | --- |
| Liveness | `GET /api/health` | Luôn đăng ký | Chỉ kiểm tra API process. |
| Trạng thái chuẩn hóa | `GET /api/pipeline/health` | Luôn đăng ký | 503 nếu normalization tắt/chưa `running`. |
| Danh sách event | `GET /api/v1/events` | Luôn đăng ký; cần DB để trả dữ liệu | Chỉ `live`; có hai chế độ `cursor` và `after`. |
| Chi tiết event | `GET /api/v1/events/{id}` | Luôn đăng ký; cần DB | `event_timestamp` bắt buộc. |
| Raw của event | `GET /api/v1/events/{event_id}/raws` | `N42_ENABLE_RAW_READ_API=true` | `received_at` bắt buộc; dữ liệu nhạy cảm. |
| Thống kê event | `GET /api/v1/statistics/events` | `N42_ENABLE_ALERT_API=true` | Đếm theo `received_at`, không theo source event time. |
| Danh sách/chi tiết alert | `GET /api/v1/alerts`, `GET /api/v1/alerts/{id}` | `N42_ENABLE_ALERT_API=true` | Chỉ `live`. |
| Evidence/history alert | `GET /api/v1/alerts/{id}/events`, `GET /api/v1/alerts/{id}/history` | `N42_ENABLE_ALERT_API=true` | Cursor riêng từng danh sách. |
| ACK/close alert | `POST /api/v1/alerts/{id}/ack`, `POST /api/v1/alerts/{id}/close` | `N42_ENABLE_ALERT_API=true` và token vận hành lab | Body có `expected_version`. |
| Rule read | `GET /api/v1/rules`, `GET /api/v1/rules/{rule_key}/revisions`, `GET /api/v1/rules/{rule_key}/revisions/{version}` | `N42_ENABLE_RULE_READ_API=true` | Chỉ đọc, không kích hoạt rule. |
| Device registry | `POST/GET /api/v1/devices`, `GET/PATCH /api/v1/devices/{device_id}`, `POST /api/v1/devices/{device_id}/rotate-token` | Route bật mặc định; store/cache phải sẵn sàng | Admin dependency hiện là bản thử nghiệm. |
| REST ingest | `POST /api/v1/events/ingest`, `POST /api/v1/events/import-file` | Route luôn đăng ký; cần consumer phù hợp để xử lý queue | ACK enqueue, chưa phải commit DB. |
| Event SSE | `GET /api/v1/events/stream` | `N42_ENABLE_EVENT_STREAM=true` + outbox migration | Event đã commit, live scope. |
| Alert SSE/catch-up | `GET /api/v1/alerts/stream`, `GET /api/v1/alerts/changes` | Cả `N42_ENABLE_ALERT_API=true` và `N42_ENABLE_ALERT_STREAM=true` + outbox migration | Snapshot alert theo `state_version`. |

Pipeline compose bật normalization, rule read, alert API, raw read và hai stream trong container API; rule worker vẫn ở profile `rule`. `docker-compose.yml` chính không tự bật các cờ này. Khi một route không được đăng ký do cờ tắt, client sẽ thấy 404, khác với 503 khi route có nhưng DB/runtime không sẵn sàng.

## 3. Quy ước chung FE cần giữ

- Thời gian JSON trả dưới dạng ISO-8601 có offset UTC. FE có thể hiển thị múi giờ người dùng, nhưng khi gửi filter/cursor locator cần dùng chuỗi UTC (`toISOString()` cho filter). Stream yêu cầu `from`/`to` UTC; event list nhận timestamp có timezone rồi chuẩn về UTC.
- Event có hai thời gian: `event_timestamp` là thời gian hiệu dụng để hiển thị (`event_time` nếu có, nếu không fallback `received_at`); `received_at` là thời gian backend nhận. `timestamp_origin='RECEIVED_FALLBACK'` cho biết chưa chứng minh được thời gian nguồn. Không hiển thị fallback như thời gian chắc chắn của thiết bị.
- `severity` của event là mã syslog $0\ldots7$ hoặc `null`; `severity_label` dùng `EMERGENCY`, `ALERT`, `CRITICAL`, `ERROR`, `WARNING`, `NOTICE`, `INFORMATIONAL`, `DEBUG`, `UNKNOWN`. Nhóm chart thống kê dùng nhãn khác: `CRITICAL`, `MAJOR`, `WARNING`, `INFO`, `DEBUG`, `UNKNOWN`. Ví dụ severity 3 có `severity_label='ERROR'` trong event nhưng được nhóm `MAJOR` trên chart.
- `null` có ý nghĩa thiếu/không xác định. `facility`, `severity`, `vendor_severity`, `interface`, `state`, `program`, `mnemonic` có thể null. FE hiện ánh xạ `facility`/`severity` null thành `-1` trong model hiển thị; đừng gửi `-1` ngược vào filter API (chỉ nhận severity 0–7).
- Phản hồi lỗi FastAPI có dạng `{ "detail": ... }`. `detail` có thể là object `{code,message?}`, chuỗi hoặc mảng validation issues; client cần xử lý cả ba. Không đọc `message` ở top level như một hợp đồng chung.
- Các ví dụ JSON dưới đây là **dữ liệu minh họa** để FE hình dung shape, không phải payload lấy từ DB chạy thật.

## 4. Module sự kiện: danh sách, chi tiết và raw

### 4.1 Danh sách lịch sử

`GET /api/v1/events?from=<ISO>&to=<ISO>&hostname=<text>&severity=<0..7>&vendor=<text>&limit=<1..500>&cursor=<opaque>`.

`from` và `to` bắt buộc trong chế độ danh sách lịch sử, `from <= to`; `limit` mặc định 50. `hostname` là so khớp chính xác, `vendor` được trim/lowercase ở request, `severity` là **một** số 0–7. Kết quả được sắp giảm dần theo `(event_timestamp hiệu dụng, received_at, id)`. `next_cursor` chỉ có khi `has_more=true`; FE gửi nguyên token này với **cùng bộ lọc**, không tự giải mã hoặc thay đổi. `total_matched` thường `null` vì backend không chạy truy vấn count toàn tập. Khi bộ lọc đổi, bỏ cursor cũ và tải từ trang đầu; nếu không backend trả 422 `CURSOR_FILTER_MISMATCH`.

```http
GET /api/v1/events?from=2026-12-15T00%3A00%3A00Z&to=2026-12-15T23%3A59%3A59Z&limit=50
```

```json
{
  "items": [
    {
      "id": "11111111-1111-4111-8111-111111111111",
      "event_timestamp": "2026-12-15T08:12:00Z",
      "received_at": "2026-12-15T08:12:01Z",
      "source_ip": "192.0.2.10",
      "hostname": "lab-router-01",
      "facility": 23,
      "severity": 4,
      "vendor_severity": null,
      "timestamp_origin": "PARSED",
      "interface": "GigabitEthernet0/0/0",
      "state": "DOWN",
      "severity_label": "WARNING",
      "vendor": "cisco",
      "program": null,
      "mnemonic": "LINK-3-UPDOWN",
      "category": "link_status",
      "message": "Interface changed state to down",
      "parse_status": "parsed"
    }
  ],
  "next_cursor": null,
  "has_more": false,
  "total_matched": null
}
```

Trường `event_timestamp` trong response vẫn có giá trị khi `timestamp_origin='RECEIVED_FALLBACK'`; khi đó nó bằng `received_at`. `parse_status` có thể là `parsed` hoặc `partial` theo mapper, không dùng nó như cờ duy nhất quyết định event hợp lệ cho rule. Danh sách chỉ trả projection đã chuẩn hóa, không trả raw payload.

### 4.2 Chi tiết và locator

`GET /api/v1/events/{id}?event_timestamp=<ISO>[&received_at=<ISO>]` trả một `EventView` cùng shape với item danh sách. FE nên giữ cả `id`, `event_timestamp` và `received_at` từ row danh sách để mở chi tiết. Backend tìm theo `(id,event_timestamp)`; nếu nhiều row cùng cặp này, trả 409 `AMBIGUOUS_EVENT_LOCATOR`, khi đó thêm `received_at`. Nếu có đủ ba giá trị ngay từ list, gửi luôn cả ba để tránh lượt retry. 404 `EVENT_NOT_FOUND` nghĩa locator không còn khớp trong live scope.

### 4.3 Xem raw của event

`GET /api/v1/events/{event_id}/raws?received_at=<ISO>&limit=<1..200>&cursor=<opaque>` cần `received_at` thuộc locator event trong DB. Phản hồi gồm `event_id`, `event_received_at`, `total`, `items`, `has_more`, `next_cursor`. Một item có `raw_id`, `received_at`, `ingest_source`, `parse_status`, `parse_error`, `is_creator`, `source_ip`, `auth_method`, `payload_encoding`, `raw_payload`, `payload_text`, `payload_truncated`, `original_payload_size`. Cursor đi theo `(received_at,raw_id)` tăng dần. Nếu payload được lưu base64, `raw_payload` là chuỗi base64 còn `payload_text` là bản decode UTF-8 với ký tự lỗi thay thế; không coi `payload_text` là byte gốc. Raw API đang opt-in cho lab, có thể bị tắt để hạn chế phơi bày log.

### 4.4 Catch-up event và SSE

Cùng route danh sách `GET /api/v1/events` chuyển sang chế độ catch-up **khi có query `after`**. Cần `from`, có thể thêm `to`, và các filter `hostname/vendor/severity`; không gửi `cursor` đồng thời với `after` (422 `CURSOR_CONFLICT`). Trả `{items,next_after,has_more}`. `after` là cursor sequence của event stream, khác với `next_cursor` lịch sử. Để lấy cursor đầu tiên, nhận frame `ready` từ SSE; không tự tạo chuỗi rỗng làm cursor hợp lệ. Không có route HTTP `/api/v1/events/changes` trong checkout này.

`GET /api/v1/events/stream?from=<UTC>[&to=<UTC>&hostname=...&vendor=...&severity=...&after=<cursor>]` trả `text/event-stream`. Khi không có `after` hoặc `Last-Event-ID`, server bắt đầu từ watermark hiện tại và chỉ phát thay đổi sau lúc kết nối. Frame `ready` mang `{cursor}`; frame `events` mang `{items:[EventView...],count}` và `id:` là cursor mới. Comment `: keep-alive` giữ kết nối. Khi outbox đã xóa phần trước cursor, HTTP reconnect có thể trả 410 `CURSOR_EXPIRED`, hoặc stream đang mở phát `reset` rồi kết thúc. FE phải tải lại snapshot/catch-up theo chính sách UI sau reset. Cursor bị ràng buộc với bộ filter: đổi filter thì mở stream mới và bắt đầu lại, không tái dùng cursor cũ. Stream giới hạn 20 kết nối đồng thời và frame 64 KiB.

Ví dụ phía FE dùng `EventSource` cùng origin qua Vite proxy; cursor nên được giữ trong state của màn hình và xóa khi filter đổi:

```ts
const params = new URLSearchParams({ from: fromUtc, to: toUtc });
if (savedCursor) params.set('after', savedCursor);
const stream = new EventSource(`/api/v1/events/stream?${params}`);

stream.addEventListener('ready', (message) => {
  const frame = JSON.parse((message as MessageEvent).data) as { cursor: string };
  saveCursor(frame.cursor);
});
stream.addEventListener('events', (message) => {
  const frame = JSON.parse((message as MessageEvent).data) as { items: EventView[]; count: number };
  upsertEvents(frame.items); // khử trùng theo id + received_at
  saveCursor((message as MessageEvent).lastEventId);
});
stream.addEventListener('reset', () => {
  stream.close();
  clearCursorAndReloadSnapshot();
});
// Khi component unmount hoặc bộ lọc đổi: stream.close().
```

Native `EventSource` không cho đặt header tùy ý; API hỗ trợ query `after` để mở kết nối mới. Trong cùng một EventSource, browser có thể gửi `Last-Event-ID` khi tự reconnect. FE cần xử lý lỗi HTTP 410 ở nhánh tạo lại stream theo cách phù hợp với client, vì `EventSource.onerror` không cung cấp JSON body của 410 như Axios.

## 5. Module cảnh báo tương quan

### 5.1 Danh sách và model alert

`GET /api/v1/alerts` nhận `from`, `to` (UTC, lọc `last_seen`, đầu bao gồm/cuối loại trừ), `hostname`, `rule_key`, `signal_status=active|recovered`, `workflow_status=new|acknowledged|closed`, `limit=1..100` (mặc định 50), `cursor`. Phản hồi `{items,has_more,next_cursor}`. Mỗi item/chi tiết có:

| Field | Kiểu/ý nghĩa |
| --- | --- |
| `id`, `rule_key`, `rule_version`, `group_values` | Định danh alert, revision luật và khóa nhóm; `group_values` là dữ liệu DB JSON. |
| `incident_name`, `hostname`, `severity`, `summary` | Nội dung hiển thị; `severity` của alert là số 0–7 và `NOT NULL` trong schema hiện tại. |
| `signal_status` | `active` hoặc `recovered`: trạng thái tín hiệu từ rule. |
| `workflow_status` | `new`, `acknowledged`, `closed`: trạng thái thao tác vận hành. |
| `state_version` | Số phiên bản dùng làm `expected_version` cho ACK/close. |
| `first_seen`, `last_seen`, `created_at`, `updated_at` | ISO timestamp; FE không dùng `updated_at` thay cho version. |
| `event_count`, `evidence_review_required` | Số sự kiện liên quan và cờ cần xem lại chứng cứ. |

Hai status là **hai trục khác nhau**: alert có thể `signal_status='recovered'` nhưng `workflow_status` vẫn chưa `closed`. UI nên biểu diễn riêng, tránh gộp thành một enum. Nếu `evidence_review_required=true`, nên hiện dấu hiệu cần đối soát evidence thay vì giấu nó. `GET /api/v1/alerts/{id}` trả một object cùng shape; 404 `ALERT_NOT_FOUND` nếu ID không có trong live scope.

### 5.2 Evidence và lịch sử

`GET /api/v1/alerts/{id}/events?limit=1..100&cursor=...` trả `{items,has_more,next_cursor}`. Item kết hợp `alert_events` với event: `event_id`, `event_received_at`, `relation_type`, `evidence_active`, `matched_at`, `invalidated_at`, `invalidation_reason`, `event_time`, `effective_ts`, `time_status`, các field syslog (`hostname`, `vendor`, `severity`, `message`...) và `attributes`. Đây là projection khác `EventView`; FE nên tạo type riêng. `evidence_active=false` không có nghĩa xóa row, mà chứng cứ đã bị vô hiệu khi đối soát log trễ.

`GET /api/v1/alerts/{id}/history?limit=1..100&cursor=...` trả các phiên bản giảm dần. Item gồm `state_version`, `effective_at`, `recorded_at`, `actor`, `decision_source`, `reason_code`, `before_state`, `after_state`, `changed_event_locators`. `effective_at` là thời điểm quyết định có hiệu lực, `recorded_at` là thời điểm ghi lịch sử; log trễ có thể làm hai mốc khác nhau. Cursor của alert list, evidence và history không dùng thay nhau được.

### 5.3 ACK và close

Gửi `POST /api/v1/alerts/{id}/ack` hoặc `/close` với header `X-Lab-Operator-Token: <token>` và JSON `{ "expected_version": 3 }`; số nguyên bắt buộc $\ge1$. Thành công trả alert mới (bao gồm `state_version` mới). Schema yêu cầu alert phải `recovered` trước khi đóng workflow; UI nên chỉ cho thao tác close khi trạng thái này phù hợp. Sau 409 `ALERT_STATE_CONFLICT`, FE nên tải lại chi tiết, hiển thị trạng thái mới rồi yêu cầu người dùng thao tác lại; không tự lặp POST với version cũ. Thiếu cấu hình token server trả 503 `ALERT_ACTIONS_DISABLED`, token sai/thiếu trả 401 `OPERATOR_TOKEN_REQUIRED`. Đây là token lab, không nhúng vào bundle frontend công khai hoặc `VITE_*` vì các biến Vite được đưa vào client. Cần một cơ chế cung cấp token phù hợp cho môi trường lab nếu UI cần nút ACK/close.

### 5.4 Alert SSE

`GET /api/v1/alerts/stream[?after=<cursor>]` có các frame `ready`, `alerts` (`{items:[snapshot...],count}`), `reset` và keep-alive tương tự event stream. `GET /api/v1/alerts/changes?after=<cursor>&limit=1..500` phục vụ catch-up REST. Alert stream phát snapshot theo state history đã commit, không phải diff từng field; FE nên upsert theo `id` và so `state_version`, bỏ qua version cũ đã nhìn thấy. Kết nối mới không có cursor bắt đầu tại watermark hiện tại. Cursor hết hạn trả 410 hoặc frame `reset`; tải lại danh sách alert để đồng bộ.

## 6. Module thống kê

`GET /api/v1/statistics/events?from=<UTC>&to=<UTC>&bucket=<bucket>` yêu cầu `from < to`. Bucket được hỗ trợ: `1m`, `5m`, `15m`, `30m`, `1h`, `6h`, `12h`, `1d`; tối đa 2.000 bucket. Response có `from`, `to`, `bucket`, `points` và `summary`. Mỗi point là `{timestamp,counts,total}`; `counts` luôn có sáu nhóm `CRITICAL`, `MAJOR`, `WARNING`, `INFO`, `DEBUG`, `UNKNOWN`, kể cả bucket không có event. `summary` cộng các point và thêm `total`. Query tính từ `events.received_at` của live scope. Nếu dashboard lọc theo giờ xảy ra sự kiện, biểu đồ này có thể khác danh sách event được lọc theo `event_timestamp` hiệu dụng; cần ghi nhãn trục là thời gian tiếp nhận.

Backend gom mã severity như sau: 0–2 → `CRITICAL`, 3 → `MAJOR`, 4 → `WARNING`, 5–6 → `INFO`, 7 → `DEBUG`, null → `UNKNOWN`. Đây là nhóm chart, không phải `severity_label` của từng event. Query sai trả 422 `INVALID_STATISTICS_QUERY` hoặc `TOO_MANY_BUCKETS`; DB lỗi trả 503 `ALERT_STORE_UNAVAILABLE` vì statistics đang dùng helper đọc chung với alert API.

## 7. Module rule và danh mục thiết bị

Rule read `GET /api/v1/rules?limit=1..100&cursor=...` trả `{items,next_cursor,has_more}`, mỗi summary gồm `rule_key`, `name`, `enabled_revision`. `GET /api/v1/rules/{rule_key}/revisions` trả các `RuleRevision` với `id`, `rule_key`, `version`, `name`, `handler_key`, `handler_revision`, `definition`, `alert_severity`, `enabled`, `activated_at`, `created_at`; endpoint cuối `/revisions/{version}` trả một revision. `enabled=true` trong DB là cấu hình, **không phải xác nhận worker đã chấp nhận/đang chạy revision**. BGP handler hiện vẫn bị registry chặn công bố; UI không nên hiển thị BGP như rule live chỉ vì thấy draft trong API.

Device list `GET /api/v1/devices[?status=active|disabled&vendor=...&q=...]` trả `{items,total}`; `q` tìm theo hostname/IP, chưa có cursor. Device response có `device_id`, `hostname`, `status`, `vendor`, `description`, `allowed_ips`, `channels`, `token_prefix`, `time_policy`, `interface_layer`, `created_at`, `updated_at`. `POST /api/v1/devices` nhận `hostname` (1–255 ký tự, không whitespace/IP), `status`, `vendor`, `description`, `allowed_ips` (tối đa 32 IP), `channels` (`udp`,`api`,`file`), `interface_layer`, cùng trường time policy (`timezone_name`, `reference_year`, `clock_margin_ms`, `clock_verified`, `verified_until`). Nếu có `udp` trong `channels` thì phải có ít nhất một `allowed_ips`. `PATCH /api/v1/devices/{id}` nhận tập con các field; body rỗng trả 400, một số field không cho null. Create trả 201 với `device_token` **một lần**; rotate-token trả token mới một lần. List/detail chỉ có `token_prefix`, không trả token đầy đủ. FE không log, không lưu lâu dài hoặc đưa token vào analytics.

`POST /api/v1/events/ingest` nhận `{ "raw_message": "...", "source": "REST_CLIENT" }`; `source` có trong model request nhưng handler dùng IP kết nối làm `source_ip`, không dùng `source` để gán device. Khi device cache bật, REST yêu cầu `X-Device-Token` hoặc `Authorization: Bearer <token>` theo cấu hình; thiếu token 401, thiết bị bị tắt/kênh API không bật 403. HTTP 201 trả `{status:"SUCCESS",event_id,received_at}` nhưng đây là **ACK queue RAM**, chưa chứng minh event đã persist; queue đầy trả 503. `POST /api/v1/events/import-file` dùng multipart field `file`, trả `{total,success,failed,error_lines}`; `success` cũng là số dòng enqueue, không phải số event trong DB. Import file dùng admin dependency bản thử nghiệm.

**Giới hạn quyền hiện tại:** `app/api/admin_auth.py` trả cố định `prototype-admin` cho route device/import file. Đây không phải RBAC hoặc login người quản trị thực. FE có thể làm giao diện lab, nhưng không mô tả các route này là đã được bảo vệ bằng tài khoản admin. Cờ `N42_REQUIRE_REST_DEVICE_AUTH=false` có thể tắt yêu cầu token ingest trong lab; FE không được giả định nó luôn bật/tắt trên mọi môi trường.

## 8. Mã lỗi và hành vi UI đề nghị

| HTTP / code | Tình huống | Hành vi FE |
| --- | --- | --- |
| 404 route | Feature flag tắt hoặc path sai | Kiểm tra cấu hình bật route; không tự quy thành danh sách trống. |
| 404 `EVENT_NOT_FOUND`/`ALERT_NOT_FOUND` | Locator/ID không tồn tại trong live scope | Đưa người dùng về danh sách và cho tải lại. |
| 409 `AMBIGUOUS_EVENT_LOCATOR` | Thiếu `received_at` khi mở chi tiết | Thử lại với `received_at` đã có từ list. |
| 409 `ALERT_STATE_CONFLICT` | `expected_version` cũ hoặc chuyển trạng thái không hợp lệ | Refetch alert; tránh auto retry POST. |
| 409 `DEVICE_CONFLICT` | Trùng hostname/IP/token theo registry | Hiển thị field trong `detail`; giữ form để sửa. |
| 410 `CURSOR_EXPIRED` | Outbox đã retention phần trước cursor | Tải snapshot mới và reset cursor. |
| 422 `CURSOR_FILTER_MISMATCH`/`INVALID_CURSOR` | Cursor sai bộ lọc/định dạng | Xóa cursor, tải lại trang đầu. |
| 422 validation array | Sai kiểu, mốc thời gian, field bắt buộc | Gắn lỗi vào trường form khi có `loc`. |
| 429 `TOO_MANY_STREAMS` | Quá 20 SSE kết nối của một process | Đóng stream cũ, dùng backoff khi reconnect. |
| 503 `*_STORE_UNAVAILABLE` | DB/DSN lỗi hoặc không sẵn sàng | Giữ UI ở trạng thái retry; không hiển thị “không có dữ liệu”. |
| 503 pipeline health | Runtime tắt, degraded hoặc failed | Hiển thị tình trạng pipeline riêng với liveness API. |

Các lỗi không được đảm bảo có cùng cấu trúc `detail` ở mọi route. Trong `frontend/src/services/alertService.ts`, client hiện đã xử lý 409 locator, 422 filter mismatch và 503; các màn hình mới cần áp dụng cùng nguyên tắc với 410 và SSE `reset`.

## 9. Trình tự triển khai FE và tiêu chí bàn giao

1. Chạy FE qua Vite proxy và kiểm tra URL thực trong Network tab là `/api/...` một lần. Xác nhận `GET /api/health` và `GET /api/pipeline/health` trước khi quy lỗi UI cho backend.
2. Nối danh sách event với `from/to` UTC và keyset `next_cursor`; mở chi tiết bằng cả `id`, `event_timestamp`, `received_at`. Giữ các trường nullable và nhãn fallback thời gian.
3. Nối statistics với nhãn nhóm severity riêng và trục thời gian `received_at`. Kiểm tra `VITE_API_BASE_URL` không làm lặp `/api`.
4. Nối alert list/detail/evidence/history. Dùng `state_version` từ detail cho ACK/close, refetch sau 409.
5. Khi cần realtime, lấy snapshot ban đầu, mở SSE, giữ cursor `id`/`ready`, dùng `after` để catch-up sau ngắt kết nối; xử lý 410/reset. Đóng EventSource khi component unmount hoặc đổi filter để không tiêu tốn quota stream.
6. Chỉ hiển thị raw/device/ingest controls ở môi trường được phép; token device và token operator không đưa vào bundle hoặc log. Kiểm tra feature flag tương ứng trước khi coi 404 là lỗi backend.

Để nghiệm thu tích hợp, FE và BE cần cùng ghi lại commit, compose/profile, các cờ `N42_ENABLE_*`, base URL, ví dụ request/response từ môi trường lab và kết quả cho các case empty, 404, 409, 410, 422, 429, 503. Tài liệu này được đối chiếu tĩnh với code; chưa khẳng định các route đã được chạy và nghiệm thu trên một DB cụ thể.

## 10. Nguồn code đối chiếu

`app/main.py`, `app/api/{events,event_raws,event_stream,alerts,alert_stream,statistics,rules,devices,ingest,health,pipeline_health}.py`, `app/models/ingest.py`, `app/schemas/{event_contract,device_registry,rule_read}.py`, `app/store/{event_read,event_stream,alert_stream}.py`, `frontend/src/{services/alertService.ts,services/api.ts,api/statisticsApi.ts}`, `frontend/vite.config.ts`, `docker-compose.pipeline.yml`.
