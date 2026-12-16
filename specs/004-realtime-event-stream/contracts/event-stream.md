# Contract SSE và REST catch-up — 004

**Status**: Hợp đồng as-built của prototype tại 2026-12-16. [Spec](../spec.md) ghi phạm vi/tiêu chí; [plan](../plan.md) ghi sai khác và phần còn thiếu.

## Stream

`GET /api/v1/events/stream?from=<UTC>&hostname=<value>&vendor=<value>&severity=<0..7>` (`to` UTC tùy chọn)

Filter dùng cùng semantics với REST `GET /api/v1/events`: `from` UTC bắt buộc; `to` UTC tùy chọn (bỏ để theo dõi liên tục); hostname exact; vendor trim/lower; severity 0–7. Stream chỉ lấy scope `live`. Category chưa thuộc filter contract hiện tại.

Response 200: `Content-Type: text/event-stream`, `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`. Lỗi filter/cursor trả 422 trước khi bắt đầu stream; store unavailable trả 503.

Frame đầu tiên đánh dấu subscription đã sẵn sàng:

```text
event: ready
data: {"cursor":"<opaque-stream-cursor>"}

```

`ready` mang watermark hiện tại. Kết nối mới không có cursor bắt đầu ở watermark đó; client dùng REST snapshot/catch-up để đồng bộ ban đầu và tránh khoảng trống.

Frame dữ liệu:

```text
id: <opaque-stream-cursor>
event: events
data: {"items":[<EventView>,...],"count":1}

```

`items` dùng đúng schema `EventView` REST hiện hành. `id` trỏ `publish_sequence` cuối trong batch. Thứ tự item theo sequence tăng dần. `count` bằng số item. Batch không rỗng.

Prototype chưa có queue subscriber hoặc reset `SLOW_SUBSCRIBER`; mỗi kết nối poll PostgreSQL mỗi giây. Heartbeat là comment `: keep-alive` và không làm tăng cursor. Khi outbox retention làm cursor hết hạn, stream đang mở gửi `reset` với `CURSOR_EXPIRED` rồi đóng.

`Last-Event-ID` nhận stream cursor đã phát trước đó và dùng làm vị trí đọc tiếp. Cursor gắn filter/scope; mismatch trả 422. Cursor trước retention outbox trả HTTP 410 `CURSOR_EXPIRED` khi bắt đầu/reconnect hoặc frame `reset` nếu stream đã mở; FE tải lại snapshot và mở stream với cursor mới.

## REST catch-up

`GET /api/v1/events?from=<UTC>&after=<opaque-stream-cursor>&limit=<1..500>` cùng các filter hiện có; `to` UTC tùy chọn trong chế độ `after`.

`after` là exclusive stream cursor. Response dùng `items` EventView theo `publish_sequence` tăng dần, `next_after`, `has_more`. Trang rỗng vẫn có `next_after` tại watermark đã quét để FE không phải đọc lại các dòng outbox bị filter loại. `after` không được dùng đồng thời với legacy `cursor`. Legacy `cursor` và response `next_cursor` của list lịch sử giữ nguyên, sắp theo `(effective_ts,received_at,id)` giảm dần và vẫn yêu cầu `to`.

Nếu `after` không hợp lệ hoặc không khớp filter/scope: 422. Nếu đã hết retention: 410. Store unavailable: 503. FE dedupe theo `EventView.id` khi REST và SSE chồng lặp.

## Alert stream

`GET /api/v1/alerts/stream[?after=<opaque-cursor>]` phát `ready`, frame `alerts` chứa snapshot alert đã commit, frame `reset` khi cursor hết hạn và comment keep-alive. Cursor có sequence outbox và scope `alerts:live:v1`. `GET /api/v1/alerts/changes?after=<cursor>&limit=1..500` là REST catch-up tương ứng. Client upsert theo alert `id`, chỉ áp snapshot có `state_version` mới hơn. Outbox alert lấy từ `alert_state_history`; payload không phải diff từng field.

## Resource limits and retention

- Tối đa 20 stream trên mỗi process; mỗi lần đọc tối đa 100 bản ghi; frame tối đa 64 KiB.
- Khi rỗng, stream đợi 1 giây giữa các lần đọc. Đây là polling DB riêng cho từng kết nối, không phải hub fan-out.
- Retention event/alert mặc định 168 giờ, cấu hình qua `N42_EVENT_STREAM_RETENTION_HOURS` và `N42_ALERT_STREAM_RETENTION_HOURS`, tối thiểu 24 giờ; tác vụ chạy mỗi giờ.
- Retention chỉ xóa locator outbox, không xóa event/alert nghiệp vụ.

## Delivery boundary

Outbox locator được ghi cùng transaction tạo event mới. Không có outbox cho parse failed hoặc duplicate receipt không tạo event. Backend phát SSE sau commit; lỗi gửi SSE không rollback transaction. Outbox sequence được cấp dưới row lock để thứ tự sequence phản ánh thứ tự commit. Prototype một backend process; khi tăng instance cần fan-out chung. Chưa có bounded hub, slow-subscriber reset, tải burst p95 hoặc kiểm chứng nhiều process.
