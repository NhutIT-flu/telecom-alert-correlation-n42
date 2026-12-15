# Mô hình dữ liệu — 004

**Status**: Draft. Đây là dữ liệu dự kiến, chưa có migration.

## `event_stream_outbox`

Một hàng cho mỗi event `live` mới được commit. Chỉ lưu locator, không chép payload syslog hoặc EventView.

| Trường | Kiểu | Ràng buộc |
|---|---|---|
| `publish_sequence` | BIGINT | PK, tăng theo thứ tự commit trong scope `live` |
| `event_id` | UUID | NOT NULL; cùng `event_received_at` định vị event |
| `event_received_at` | TIMESTAMPTZ | NOT NULL; FK cùng `event_id` tới `events` |
| `correlation_scope` | n42_correlation_scope | `live` cho stream 004 |
| `recorded_at` | TIMESTAMPTZ | Thời điểm ghi outbox; không dùng làm cursor hoặc khẳng định thời điểm commit chính xác |

Unique `(event_id,event_received_at,correlation_scope)` ngăn duplicate publication. Outbox insert nằm trong transaction normalization đã tạo event. Counter sequence được khóa theo scope trong transaction; transaction rollback không phát một sequence đã commit. Không dùng PostgreSQL sequence/bigserial đơn thuần làm bằng chứng thứ tự commit khi có writer đồng thời.

Retention outbox là cấu hình vận hành. Trước khi xóa hàng cũ phải công bố watermark sequence thấp nhất còn catch-up được; cursor thấp hơn watermark trả 410 `CURSOR_EXPIRED`. Quyết định thời hạn retention nằm ở plan/lab measurement. Độ trễ commit-to-stream đo tại runtime sau khi transaction trả về thành công, không suy từ `recorded_at` trong transaction.

## Stream cursor

Opaque, gồm `publish_sequence`, scope và fingerprint filter. Không chứa credential. Backend xác thực schema, phạm vi và fingerprint khi decode. Giá trị cursor là vị trí sau cùng FE đã áp dụng; REST `after` loại trừ vị trí đó.

## EventView

Giữ nguyên `app/schemas/event_contract.py::EventView`: `id`, `event_timestamp`, `received_at`, `source_ip`, `hostname`, `facility`, `severity`, `vendor_severity`, `timestamp_origin`, `interface`, `state`, `severity_label`, `vendor`, `program`, `mnemonic`, `category`, `message`, `parse_status`. Stream và REST catch-up trả cùng projection.
