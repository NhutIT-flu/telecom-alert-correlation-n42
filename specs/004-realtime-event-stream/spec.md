# Đặc tả: Phát syslog đã xử lý realtime cho frontend

**Feature**: `004-realtime-event-stream`  
**Created**: 2026-12-15  
**Status**: Draft — đặc tả, chưa triển khai  
**Input**: Yêu cầu phát đầy đủ event syslog đã chuẩn hóa tới frontend realtime.

## Phạm vi

Đặc tả kênh backend-to-frontend cho event đã chuẩn hóa và commit vào storage. Bao gồm REST snapshot/catch-up, SSE, reconnect, batching, backpressure và cập nhật FE. Không thay đổi UDP/syslog device-to-receiver, parser, tương quan, vòng đời alert hoặc phân quyền operator.

DB là nguồn dữ liệu chuẩn. SSE giúp FE cập nhật tức thời; không thay thế lưu trữ, truy vấn REST hay bảo đảm delivery bền vững.

## User Scenarios & Testing

### US1 — Theo dõi event đã xử lý (P1)

Người vận hành thấy event mới ngay sau khi backend chuẩn hóa và commit thành công.

**Independent Test**: Gửi syslog hợp lệ qua UDP/REST, đợi event được ghi DB, rồi đối chiếu frame SSE với REST theo event ID và các trường hiển thị.

**Acceptance Scenarios**:

1. Given event đã commit và FE đang subscribe, when backend phát realtime, then SSE chứa đầy đủ event chuẩn hóa và FE không cần request riêng cho từng event.
2. Given raw chưa xử lý, parse thất bại, receipt trùng không tạo event mới hoặc transaction chưa commit, when bản tin qua pipeline, then stream không phát event chuẩn hóa giả.
3. Given FE đặt filter, when event không khớp filter, then stream không gửi event đó; REST và SSE dùng cùng semantics filter.

### US2 — Xử lý lưu lượng cao (P1)

FE nhận nhiều event qua một kết nối SSE mà không làm chậm ingest.

**Independent Test**: Phát burst liên tục; xác nhận số kết nối SSE ổn định, event theo cursor tăng dần và tốc độ ingest không phụ thuộc tốc độ FE.

**Acceptance Scenarios**:

1. Given nhiều event commit gần nhau, when phát realtime, then backend gộp chúng thành frame `events` theo giới hạn batch và FE cập nhật một lần cho mỗi frame.
2. Given FE chậm hoặc mất kết nối, when buffer client đạt giới hạn, then backend yêu cầu catch-up qua REST hoặc đóng stream có kiểm soát; ingest vẫn tiếp tục.
3. Given batch vượt giới hạn byte, when gửi, then backend chia batch theo thứ tự và không bỏ event đã commit.

### US3 — Kết nối lại và đồng bộ (P1)

FE phục hồi dữ liệu sau khi SSE ngắt mà không bỏ sót hoặc hiển thị lặp.

**Independent Test**: Ngắt stream khi có event mới, kết nối lại, catch-up REST từ cursor cuối và đối chiếu dữ liệu với DB.

**Acceptance Scenarios**:

1. Given SSE reconnect có `Last-Event-ID`, when backend không lưu replay bền vững, then FE dùng cursor để REST catch-up và tiếp tục stream.
2. Given event có mặt trong cả REST catch-up và SSE, when FE cập nhật, then event chỉ hiển thị một lần theo `event_id`.
3. Given event commit muộn dù `received_at` cũ hơn event trước, when catch-up, then cursor theo thứ tự commit vẫn lấy được event đó, không bỏ sót.

## API contract

### `GET /api/v1/events/stream`

Mở kết nối SSE. Query filter tương thích `GET /api/v1/events`: `from`, `hostname`, `vendor`, `severity`; `to` tùy chọn. `from`/`to` là UTC và áp trên `effective_ts` như REST hiện có. Bỏ `to` để theo dõi liên tục; nếu có `to` thì stream chỉ gửi event trong khoảng cố định. `category` chưa được REST hỗ trợ nên không thuộc contract 004. Khi filter đổi, FE đóng stream cũ rồi mở stream mới.

Headers response:

- `Content-Type: text/event-stream`
- `Cache-Control: no-cache, no-transform`
- `X-Accel-Buffering: no`

Frame dữ liệu:

```text
id: <opaque-cursor>
event: events
data: {"items":[<EventView>,...],"count":<n>}

```

`id` là cursor opaque theo `publish_sequence` bền vững của event cuối trong batch và gắn với filter/scope. `publish_sequence` được ghi cùng transaction event; không dùng `received_at` làm thứ tự commit. `items` là `EventView` giống REST, theo thứ tự publish tăng dần; `count` bằng số item. FE không giải mã cursor. REST list cursor hiện hành theo `(effective_ts,received_at,id)` giữ nguyên cho phân trang lịch sử.

Heartbeat là comment, không đổi cursor:

```text
: keep-alive

```

Filter/cursor sai trả HTTP error trước khi mở stream. Lỗi runtime sau khi mở được ghi metric/log an toàn rồi đóng kết nối; FE reconnect và REST catch-up.

### `GET /api/v1/events`

Tiếp tục tải ban đầu, filter và phân trang lịch sử với cursor hiện hành `(effective_ts,received_at,id)`; chế độ này vẫn yêu cầu `from`/`to`. Bổ sung `after` dùng **stream cursor** theo `publish_sequence` để catch-up các event commit sau cursor, theo thứ tự publish tăng dần; trong chế độ `after`, `to` tùy chọn để theo dõi mở. Hai loại cursor không thay thế cho nhau. Nếu event lọc ra khỏi response, việc tiến cursor vẫn phải bảo toàn khả năng đọc các event mới hơn; server trả `next_after` cho mỗi trang catch-up. Không dùng timestamp đơn lẻ làm checkpoint.

### Payload event

Stream dùng đúng `EventView` hiện tại, không định nghĩa schema song song. Các trường hiện có gồm `id`, `event_timestamp`, `received_at`, `source_ip`, `hostname`, `facility`, `severity`, `vendor_severity`, `timestamp_origin`, `interface`, `state`, `severity_label`, `vendor`, `program`, `mnemonic`, `category`, `message`, `parse_status`. Không tự thêm `event_id`, `event_time`, `attributes` hoặc `source_metadata` vào SSE khi REST EventView chưa có. Không phát device token, secret, parser internals hoặc raw payload.

## Quy tắc xử lý

1. Normalizer lưu event, trạng thái parse và một bản ghi `event_stream_outbox` cho event mới trong cùng transaction. Bản ghi outbox có `publish_sequence` tăng theo thứ tự commit được tuần tự hóa. Không tạo outbox mới cho duplicate receipt.
2. Chỉ sau commit thành công mới công bố event cho stream hub.
3. Tạo projection công khai; không giữ transaction DB khi gửi mạng.
4. Chỉ stream scope `live`; replay/search-only không trộn vào stream live.
5. Receipt duplicate gắn vào event cũ không phát event mới.
6. Parse failed/transaction lỗi không phát event.
7. Thứ tự stream theo `publish_sequence`, không theo giờ nguồn hay giờ nhận.

## Batch, giới hạn và backpressure

- Một SSE connection cho mỗi subscription FE; không tạo request theo event.
- Batch có giới hạn thời gian chờ, số item và số byte; giá trị cụ thể chốt ở plan sau khi đo lab.
- Mỗi subscriber có buffer riêng, giới hạn dung lượng. Gửi socket không được chặn worker ingest/commit.
- Khi buffer đầy, đánh dấu subscriber cần catch-up và đóng stream hoặc gửi control event `reset`; không âm thầm bỏ event.
- DB giữ event đã commit; REST catch-up khôi phục dữ liệu sau reconnect.
- Giới hạn số connection và RAM theo client.

## Frontend behavior

1. Mở stream và lấy mốc `publish_sequence` hiện tại bằng control frame `ready`; trong lúc đó đệm các frame đến.
2. Tải trang đầu bằng REST theo filter hiện tại, áp dụng các frame đệm rồi tiếp tục stream. Quy trình này tránh khoảng trống giữa snapshot và subscribe.
3. Khi nhận batch, prepend các item phù hợp, khử trùng lặp theo `event_id`, cập nhật UI một lần.
4. Giới hạn số dòng trong bộ nhớ; lịch sử cũ tải qua REST cursor.
5. Khi reconnect, REST catch-up từ cursor cuối đã áp dụng rồi tiếp tục stream.
6. Nếu cursor lỗi/hết hiệu lực, tải lại trang đầu và mở stream mới.
7. Đóng stream khi unmount, đăng xuất hoặc đổi filter; hiển thị trạng thái connected/reconnecting/disconnected.
8. Không đặt credential trong URL. Nếu cần Authorization header, dùng `fetch` streaming hoặc cơ chế session; `EventSource` không hỗ trợ header tùy ý.

## Bảo mật và quan sát

- Quyền stream theo cùng identity/access policy với REST event query; xác định identity trước khi bật ngoài lab.
- Allowlist trường, giới hạn payload; không ghi message syslog hay token vào log metrics.
- Metrics: số kết nối, event/batch gửi, kích thước batch, slow-client reset, lỗi gửi, reconnect và độ trễ commit-to-stream.
- Tắt proxy buffering cho route SSE; heartbeat giữ kết nối qua proxy.

## Edge cases

- Cùng `received_at` hoặc commit muộn với thời gian nhận cũ: stream và catch-up theo `publish_sequence`.
- Thứ tự thời gian nguồn khác thời gian nhận: không dùng các trường này làm stream checkpoint.
- FE áp dụng dở batch rồi mất kết nối: chỉ advance cursor sau khi áp dụng batch; catch-up và dedupe phần chồng lặp.
- Filter đổi: cursor filter cũ không dùng cho subscription mới.
- Backend restart: DB còn dữ liệu, stream RAM mất; REST catch-up bù.
- Slow client: đóng/reset có kiểm soát, không chặn ingest.
- Frame quá lớn: chia batch trong giới hạn byte.

## Requirements

- **FR-001**: Backend MUST cung cấp opt-in `GET /api/v1/events/stream` bằng SSE.
- **FR-002**: Chỉ phát event sau khi transaction lưu event commit thành công.
- **FR-003**: SSE MUST gửi `EventView` đầy đủ theo schema REST để FE không gọi endpoint cho từng event.
- **FR-004**: Stream MUST batch với giới hạn thời gian, số item và số byte.
- **FR-005**: Stream cursor MUST dựa trên `publish_sequence` bền vững, tăng theo thứ tự commit và hỗ trợ catch-up; REST list cursor hiện hành giữ nguyên.
- **FR-006**: Slow client MUST NOT chặn ingest; buffer từng client phải bounded.
- **FR-007**: FE MUST dedupe, catch-up khi reconnect và đóng stream khi unmount/filter đổi.
- **FR-008**: Stream MUST gửi heartbeat và không ghi payload nhạy cảm vào log.
- **FR-009**: Lỗi stream không rollback/làm mất event đã commit; REST/DB là nguồn chuẩn.
- **FR-010**: Phiên bản đầu chỉ stream normalized events; alert lifecycle realtime để đặc tả riêng.

## Success Criteria

- **SC-001**: Commit-to-FE p95 dưới 2 giây tại tải lab được ghi trong quickstart/plan.
- **SC-002**: Sau reconnect, tập event FE khớp REST/DB theo filter, không mất event và không lặp dòng.
- **SC-003**: Burst vài nghìn event không tạo HTTP request theo từng event và FE chậm không làm backlog ingest tăng.
- **SC-004**: Slow subscriber bị reset trong giới hạn buffer; subscriber khác và pipeline tiếp tục bình thường.
- **SC-005**: Payload tuân EventView, không chứa credentials hoặc metadata ngoài allowlist.

## Assumptions and decisions for plan

- DB commit là điều kiện phát; chờ tương quan/alert không trì hoãn event.
- DB và outbox là nguồn bền vững; SSE in-memory không replay qua restart. Outbox cần chính sách retention; cursor cũ hơn retention phải trả lỗi yêu cầu tải lại snapshot.
- Prototype một backend instance; scale nhiều instance cần PostgreSQL LISTEN/NOTIFY hoặc message broker để fan-out.
- Batch flush/count/bytes, heartbeat, queue size, authentication và tải thử phải chốt trước khi code.
