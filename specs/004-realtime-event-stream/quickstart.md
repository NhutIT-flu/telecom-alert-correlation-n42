# Quickstart SSE 004 trên lab

**Trạng thái**: prototype; chưa nghiệm thu tải lớn.

## Khởi động

DB mới nhận migration `docker/migrations/20261215_n42_004_event_stream.sql` qua init script. Với DB lab đã tồn tại, chạy migration bằng DB owner và cấp `SELECT, INSERT, UPDATE` trên `event_stream_counter`/`event_stream_outbox` cho `n42_pipeline_app` trước khi bật `N42_ENABLE_EVENT_STREAM=true`.

Chạy `docker compose -p n42-pipeline-verify --env-file scratch/ingestion-normalization/compose.env -f docker-compose.pipeline.yml --profile rule up -d --build`. Mở UI test độc lập tại `http://127.0.0.1:18081/#events` và gửi syslog giả lập qua UDP `127.0.0.1:15514`.

## API

- SSE: `GET /api/v1/events/stream?from=<UTC>`; `to`, `hostname`, `vendor`, `severity` tùy chọn.
- Catch-up: `GET /api/v1/events?from=<UTC>&after=<stream-cursor>`; đọc tiếp bằng `next_after`.
- Lịch sử: `GET /api/v1/events?from=<UTC>&to=<UTC>&cursor=<legacy-cursor>` giữ nguyên.

SSE trả `ready` với cursor, sau đó `events` chứa EventView. Gửi `Last-Event-ID` hoặc query `after` để nối lại. Kết nối mới mặc định nhận event phát sinh sau `ready`; snapshot lấy từ REST.

## Bằng chứng 15/12/2026

- UDP giả lập tạo event `partial` đã commit và outbox sequence 1.
- REST catch-up từ cursor 0 trả event đó và `next_after` sequence 1.
- SSE qua backend và UI proxy phát cùng EventView từ `Last-Event-ID` cursor 0.
- 16 kiểm thử API/normalization pass; `node --check` pass.

## Giới hạn

- SSE poll outbox mỗi giây trên mỗi connection; chưa đo p95 commit-to-FE với burst vài nghìn syslog.
- Chưa có retention/410 `CURSOR_EXPIRED`; outbox tăng theo số event.
- Tối đa 20 stream đồng thời/process, batch 100 item, frame mục tiêu 64 KiB; chưa đo nhiều client.
- Xác thực FE ngoài lab chưa chốt. Lab HTTP bind loopback; FE GitHub chưa tích hợp.
