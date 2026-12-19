# Kế hoạch kỹ thuật: Phát syslog đã xử lý realtime tới frontend

**Branch**: `feature/004-realtime-event-stream`  
**Date**: 2026-12-16
**Spec**: [spec.md](spec.md)
**Status**: Prototype implemented; this plan records as-built behavior and remaining work

## Technical Context

- **Backend**: Python 3.12, FastAPI, asyncio; pipeline hiện có `NormalizationRuntime` với queue giới hạn và worker DB tuần tự.
- **Frontend kiểm thử trong scope**: UI test độc lập ở `C:\Projects\vnpt\device-auth-test-ui`. FE chính trong `frontend/` do nhóm UI phụ trách, không sửa trong đợt 004 này.
- **Storage**: PostgreSQL/TimescaleDB; EventView hiện có tại `app/schemas/event_contract.py`; event read/query tại `app/store/event_read.py` và `app/api/events.py`.
- **Stream protocol**: SSE (`text/event-stream`), cùng origin qua proxy/reverse proxy. Không thêm dependency nếu Starlette/FastAPI response streaming đáp ứng.
- **Persistence/delivery**: DB event + `event_stream_outbox` lưu locator và `publish_sequence` trong cùng transaction. Mỗi SSE connection poll outbox mỗi giây, đọc tối đa 100 item; reconnect tiếp tục từ `Last-Event-ID` hoặc query `after`. Retention event/alert mặc định 168 giờ, tác vụ dọn chạy mỗi giờ.
- **Performance**: giới hạn hiện tại là 20 stream/process và frame tối đa 64 KiB. Chưa có bounded queue/hub subscriber; chưa đo burst p95 hoặc tải nhiều client. Polling làm số truy vấn DB tăng theo số kết nối.
- **Security**: payload dùng allowlist của EventView. Quyền truy cập phải khớp event REST; xác định cơ chế identity hiện hành trước khi bật ngoài lab.
- **Testing**: kiểm thử stream lifecycle, commit-before-publish, batch/order, filter, reconnect catch-up, slow subscriber và UI cleanup; quickstart có tải burst lab và đo commit-to-FE.

## Constitution / Design Gates

Không tìm thấy `.specify/memory/constitution.md` trong checkout này. Áp dụng các nguyên tắc thể hiện trong spec và code hiện hữu:

- Phát sau commit, không trước commit.
- Không để client/network ảnh hưởng transaction lưu event hoặc worker ingest.
- Giới hạn queue/buffer và kích thước frame.
- DB/outbox/REST tiếp tục là nguồn chuẩn; SSE là kênh delivery realtime có phục hồi.
- Không phát credential hoặc metadata nội bộ.

**Gate hiện tại**: đã có prototype SSE đơn process, transactional outbox, REST catch-up và retention; chưa đạt production gate vì chưa có bounded queue per-client, slow-subscriber reset, kiểm chứng tải, hoặc xác thực FE ngoài lab. Nhiều process cần fan-out chung qua PostgreSQL LISTEN/NOTIFY hoặc broker. Schema phải được kiểm tra trên DB lab trước khi áp dụng.

## As-built delta (2026-12-16)

- Giao thức cập nhật đã triển khai là **SSE**, không phải WebSocket. Backend dùng `text/event-stream`; client có thể nối lại bằng `Last-Event-ID` hoặc query `after` và khôi phục bằng REST catch-up.
- Event route là `GET /api/v1/events/stream`; catch-up dùng `GET /api/v1/events?from=...&after=...`. Alert có route riêng `GET /api/v1/alerts/stream` và `GET /api/v1/alerts/changes?after=...`; alert frame là snapshot state có `state_version`.
- Implementation hiện poll PostgreSQL outbox, chưa có `app/pipeline/event_stream_hub.py`; không phát `SLOW_SUBSCRIBER` reset. Các frame `reset` hiện xử lý cursor hết hạn/oversized payload.
- Retention xóa locator outbox, giữ event/alert nghiệp vụ. Mặc định 168 giờ, cấu hình tối thiểu 24 giờ, chạy theo chu kỳ một giờ; cursor đã hết hạn trả 410 ở HTTP hoặc `reset` trên stream đang mở.
- Review concern về “giao thức chưa chốt” phản ánh tài liệu Jira/spec cũ. Tài liệu này chốt lại **as-built contract SSE**; việc trạng thái Jira N42-51/approval workflow là riêng và phải cập nhật ở Jira nếu cần đóng review đó.
- Chưa có bằng chứng test tích hợp đầy đủ cho `Last-Event-ID` reconnect, catch-up qua prune, filter change, client reset recovery và burst p95. Unit API hiện bao phủ cursor validation/expiry, catch-up cơ bản và alert frame cơ bản.

## Decisions and Research

### D1 — SSE thay vì polling liên tục hoặc WebSocket

SSE phù hợp vì nhu cầu là backend đẩy dữ liệu một chiều; FE dùng REST cho truy vấn và thao tác. WebSocket không đem lại lợi ích cần thiết cho luồng này.

### D2 — Đọc outbox sau commit

Store ghi outbox cùng transaction event; endpoint đọc outbox sau commit. Không phát từ UDP receiver hay REST ingest ACK. Hub/callback là hướng tối ưu hóa sau này, chưa phải implementation hiện tại.

### D3 — Full EventView qua SSE, batch khi burst

Mỗi item dùng EventView hiện hành để FE cập nhật trực tiếp, không fetch theo từng event. Frame chứa `items` để giảm overhead khi burst. Phải rà EventView projection vì schema đang dùng `id`, `event_timestamp`, `received_at`, `source_ip`, `hostname`, severity và trường normalized; không tự giả định các tên `event_id`/`event_time`.

### D4 — DB catch-up, không replay RAM qua restart

Outbox giữ locator và thứ tự commit; sau reconnect/reset, FE dùng REST `after` để đọc event tương ứng. Outbox không lưu bản sao payload EventView. Prototype poll outbox; hub fan-out là bước tối ưu sau đo tải.

### D5 — Cursor theo thứ tự ổn định của event query

REST list hiện dùng `(effective_ts,received_at,id)` theo thứ tự giảm dần và cursor gắn filter. Giữ nguyên contract đó. Stream/catch-up dùng cursor riêng chứa `publish_sequence` tăng dần, gắn filter/scope. Outbox cấp sequence bằng counter có row lock trong transaction, để thứ tự sequence không vượt thứ tự commit; PostgreSQL `bigserial` đơn thuần không đủ bảo đảm khi nhiều transaction song song.

## Project Structure

```text
app/
├── api/events.py                    # REST event query + SSE route hoặc route delegation
├── api/event_stream.py              # SSE endpoint, validation, response headers
├── schemas/event_contract.py        # EventView và cursor contract dùng chung
├── pipeline/runtime.py              # publish sau persist/normalization commit
├── pipeline/event_stream_hub.py     # bounded subscriber queues, batch/fan-out lifecycle
└── store/event_stream.py            # outbox cursor và catch-up
docker/migrations/                  # outbox + transactionally serialized counter
tests/
├── test_event_stream_api.py
├── test_event_stream_hub.py
└── test_event_stream_integration.py
C:/Projects/vnpt/device-auth-test-ui/
├── server.py                        # allowlist/proxy SSE + REST catch-up
├── app.js                           # EventSource, batch apply, reconnect
└── index.html                       # trạng thái kết nối
```

UI test độc lập được nối để kiểm thử nghiệp vụ. Sau nghiệm thu, giao contract cho nhóm UI tích hợp FE chính.

## Implementation Phases

### Phase 1 — Chốt contract, cursor và projection

- Chốt EventView hiện hành và filter REST (`from`, `to`, `hostname`, `severity`, `vendor`); `category` chưa được hỗ trợ. Với stream/catch-up `after`, `to` tùy chọn để theo dõi mở; list lịch sử giữ `to` bắt buộc.
- Giữ REST list cursor `(effective_ts,received_at,id)`; thiết kế stream cursor `publish_sequence` và outbox transactionally serialized.
- Định nghĩa frame `events`, control `reset`, heartbeat và behavior khi cursor sai.
- Chốt batch flush/count/bytes, heartbeat, subscriber queue size bằng đo lab; ghi giá trị vào config/docs.

### Phase 2 — Backend bounded stream hub

- Tạo hub asyncio với subscribe/unsubscribe, filter predicates hoặc query-scoped subscription.
- Publish sau khi normalized event transaction commit.
- Dùng queue giới hạn riêng cho subscriber; khi đầy, báo reset/đóng subscriber mà không chặn producer.
- Dừng task và dọn subscriber trong FastAPI lifespan.

### Phase 3 — SSE endpoint và catch-up

- Thêm opt-in `GET /api/v1/events/stream`, validate filter trước response.
- Serialize EventView batch, cursor, heartbeat; header chống proxy buffering/cache.
- Xử lý disconnect/cancel và subscriber cleanup.
- REST catch-up từ stream cursor exclusive, kiểm tra filter-bound cursor và retention; stream/catch-up cho phép bỏ `to` để theo dõi liên tục.

### Phase 4 — Frontend integration

- Mở SSE, nhận control frame `ready` và đệm frame trong lúc tải snapshot REST; sau đó áp dụng frame đệm.
- Batch apply, dedupe theo event ID, giữ giới hạn hàng trên UI.
- Reconnect → REST catch-up → tiếp tục stream; hiển thị connected/reconnecting/reset.
- Đóng stream khi unmount/filter thay đổi; không đưa secret vào URL.

### Phase 5 — Load/recovery validation

- Kiểm thử DB commit trước phát, duplicate/failed parse không phát, thứ tự, filter, cursor, reconnect và slow client.
- Chạy burst vài nghìn event trên lab; đo commit-to-FE p95, batch bytes, queue depth, reset và ingest backlog.
- Cập nhật quickstart với lệnh chạy và ngưỡng đo thực tế trước khi bật mặc định.

## Open decisions trước implementation

1. Auth FE hiện hành là gì? Không dùng lab operator token cho stream production; lab chỉ bind loopback.
2. Batch/heartbeat/queue limits nào đạt p95 <2 giây ở mức burst dự kiến? Đo trong lab thay vì đặt số không có căn cứ.
3. Prototype chạy một backend process hay nhiều worker/process? In-memory hub chỉ fan-out trong một process.
4. Retention outbox bao lâu và ngưỡng trả lỗi `CURSOR_EXPIRED` nào đáp ứng thời gian mất kết nối thực tế?
