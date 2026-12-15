# Contract SSE và REST catch-up — 004

**Status**: Draft, chưa triển khai. [Spec](../spec.md) là nguồn yêu cầu; [plan](../plan.md) ghi lựa chọn kỹ thuật.

## Stream

`GET /api/v1/events/stream?from=<UTC>&hostname=<value>&vendor=<value>&severity=<0..7>` (`to` UTC tùy chọn)

Filter dùng cùng semantics với REST `GET /api/v1/events`: `from` UTC bắt buộc; `to` UTC tùy chọn (bỏ để theo dõi liên tục); hostname exact; vendor trim/lower; severity 0–7. Stream chỉ lấy scope `live`. Category chưa thuộc filter contract hiện tại.

Response 200: `Content-Type: text/event-stream`, `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`. Lỗi filter/cursor trả 422 trước khi bắt đầu stream; store unavailable trả 503.

Frame đầu tiên đánh dấu subscription đã sẵn sàng:

```text
event: ready
data: {"cursor":"<opaque-stream-cursor>"}

```

Backend chỉ gửi `ready` sau khi subscriber đã đăng ký. FE đệm các frame đến trong lúc tải snapshot REST để không có khoảng trống giữa subscribe và snapshot.

Frame dữ liệu:

```text
id: <opaque-stream-cursor>
event: events
data: {"items":[<EventView>,...],"count":1}

```

`items` dùng đúng schema `EventView` REST hiện hành. `id` trỏ `publish_sequence` cuối trong batch. Thứ tự item theo sequence tăng dần. `count` bằng số item. Batch không rỗng.

Khi subscriber chậm không thể nhận tiếp trong giới hạn buffer:

```text
event: reset
data: {"code":"SLOW_SUBSCRIBER","after":"<last-delivered-stream-cursor>"}

```

FE đóng stream và REST catch-up từ `after`. Nếu control frame không đến vì socket đã lỗi, FE dùng cursor cuối đã áp dụng. Heartbeat là comment `: keep-alive` và không làm tăng cursor.

`Last-Event-ID` nhận stream cursor đã phát trước đó, dùng để xác định vị trí catch-up; backend không hứa replay toàn bộ qua kết nối SSE. FE phải gọi REST catch-up sau disconnect. Cursor gắn filter/scope; mismatch trả 422. Cursor trước retention outbox trả 410 `CURSOR_EXPIRED`, FE tải lại snapshot.

## REST catch-up

`GET /api/v1/events?from=<UTC>&after=<opaque-stream-cursor>&limit=<1..500>` cùng các filter hiện có; `to` UTC tùy chọn trong chế độ `after`.

`after` là exclusive stream cursor. Response dùng `items` EventView theo `publish_sequence` tăng dần, `next_after`, `has_more`. Trang rỗng vẫn có `next_after` tại watermark đã quét để FE không phải đọc lại các dòng outbox bị filter loại. `after` không được dùng đồng thời với legacy `cursor`. Legacy `cursor` và response `next_cursor` của list lịch sử giữ nguyên, sắp theo `(effective_ts,received_at,id)` giảm dần và vẫn yêu cầu `to`.

Nếu `after` không hợp lệ hoặc không khớp filter/scope: 422. Nếu đã hết retention: 410. Store unavailable: 503. FE dedupe theo `EventView.id` khi REST và SSE chồng lặp.

## Delivery boundary

Outbox locator được ghi cùng transaction tạo event mới. Không có outbox cho parse failed hoặc duplicate receipt không tạo event. Backend phát SSE sau commit; lỗi gửi SSE không rollback transaction. Outbox sequence được cấp dưới row lock để thứ tự sequence phản ánh thứ tự commit. Prototype một backend process; khi tăng instance cần fan-out chung.
