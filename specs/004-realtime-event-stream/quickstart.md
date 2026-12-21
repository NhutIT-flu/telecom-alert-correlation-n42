# Quickstart SSE 004 trên lab

**Trạng thái**: prototype SSE cho event và alert; chưa nghiệm thu tải lớn hoặc tích hợp FE chính.

## Khởi động

DB mới nhận migration `docker/migrations/20261215_n42_004_event_stream.sql` qua init script. Với DB lab đã tồn tại, chạy migration bằng DB owner và cấp `SELECT, INSERT, UPDATE` trên `event_stream_counter`/`event_stream_outbox` cho `n42_pipeline_app` trước khi bật `N42_ENABLE_EVENT_STREAM=true`.

Chạy `docker compose -p n42-pipeline-verify --env-file scratch/ingestion-normalization/compose.env -f docker-compose.pipeline.yml --profile rule up -d --build`. Mở UI test độc lập tại `http://127.0.0.1:18081/#events` và gửi syslog giả lập qua UDP `127.0.0.1:15514`.

## API

- SSE: `GET /api/v1/events/stream?from=<UTC>`; `to`, `hostname`, `vendor`, `severity` tùy chọn.
- Catch-up: `GET /api/v1/events?from=<UTC>&after=<stream-cursor>`; đọc tiếp bằng `next_after`.
- Lịch sử: `GET /api/v1/events?from=<UTC>&to=<UTC>&cursor=<legacy-cursor>` giữ nguyên.
- Alert SSE: `GET /api/v1/alerts/stream`; catch-up: `GET /api/v1/alerts/changes?after=<cursor>`.

SSE trả `ready` với cursor, sau đó `events` chứa EventView; alert stream dùng frame `alerts` với snapshot alert và `state_version`. Gửi `Last-Event-ID` hoặc query `after` để nối lại. Kết nối mới không có cursor bắt đầu ở watermark hiện tại; client dùng REST snapshot/catch-up để đồng bộ ban đầu.

## Bằng chứng 15/12/2026

- UDP giả lập tạo event `partial` đã commit và outbox sequence 1.
- REST catch-up từ cursor 0 trả event đó và `next_after` sequence 1.
- SSE qua backend và UI proxy phát cùng EventView từ `Last-Event-ID` cursor 0.
- Test API hiện có kiểm tra cursor sai/hết hạn, catch-up và frame cơ bản; bằng chứng ngày 15/12 ghi 16 kiểm thử API/normalization pass và `node --check` pass.

## Giới hạn

- SSE poll outbox mỗi giây trên mỗi connection; chưa đo p95 commit-to-FE với burst vài nghìn syslog.
- Event/alert outbox retention mặc định 168 giờ (giá trị cấu hình tối thiểu 24 giờ), tác vụ dọn chạy mỗi giờ; cursor quá cũ trả HTTP 410 hoặc stream đang mở phát reset `CURSOR_EXPIRED`.
- Tối đa 20 stream đồng thời/process, tối đa 100 item mỗi lần đọc, frame tối đa 64 KiB; chưa đo nhiều client.
- Chưa có `EventStreamHub`, bounded queue per-client, reset cho slow subscriber hoặc metrics tải stream; polling DB tăng tuyến tính theo số stream.
- Reconnect dùng `Last-Event-ID`/`after`; cần xác nhận luồng FE test với snapshot/catch-up, retention reset và filter đổi trước khi coi hoàn chỉnh.
- Xác thực FE ngoài lab chưa chốt. Lab HTTP bind loopback; FE GitHub chưa tích hợp.
