# N42 Storage v2 — baseline thiết kế

Thiết kế chi tiết 9 bảng và quan hệ nằm trong [specs/storage-database-design.md](../specs/storage-database-design.md). Ở giai đoạn thiết kế, repo chỉ duy trì một schema cho database tạo mới; không duy trì migration từ N42-16. Database lab cũ cần được sao lưu nếu cần rồi tạo lại, không chạy script v2 lên dữ liệu cũ.

## Tạo database mới

`docker/init-db.sql` tạo extension TimescaleDB/pgcrypto và nạp [`20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql). Script này tạo `events` hypertable theo `received_at` và bảng raw riêng; `ingest_source` của raw chỉ nhận `udp`, `api` hoặc `file`. Không có giá trị `unknown` hoặc dữ liệu lịch sử được dựng lại.

Schema tạo trực tiếp cả chín bảng, gồm cột, default, CHECK và index vòng đời trong `alerts`. Bootstrap dùng volume trống.

## Ghi raw và evidence

Mỗi lượt nhận được commit vào `raw_syslogs` trước khi kiểm tra trùng. Trong transaction chuẩn hóa, ghi event với `creator_raw_id`, rồi cập nhật locator và `parse_status` của raw creator. FK hoãn kiểm tra tới cuối transaction và yêu cầu cả hai phía khớp locator, scope, giờ nhận và kết quả chuẩn hóa. Raw xác nhận trùng dùng trạng thái `reused` và chỉ gắn vào event cùng scope. Checkpoint cũng chỉ trỏ đến event cùng scope. Hash/nội dung chỉ tìm ứng viên, không đủ kết luận trùng.

Alert phải trỏ đến một rule revision và có `first_seen <= last_seen`. Để đóng alert, writer ghi `status='CLOSED'`, `signal_status='recovered'` và `workflow_status='closed'` trong cùng câu lệnh. Thay đổi nội dung luật cần tạo revision mới.

`alert_events` giữ một alert nhiều event và một event thuộc nhiều alert; PK chặn cùng cặp evidence lặp. Correction giữ hàng cũ nhưng vô hiệu hóa có thời gian/lý do. FK `RESTRICT` bảo vệ xóa thông thường khi còn tham chiếu. Retention/compression tự động chưa bật; phải chốt thời hạn từng loại dữ liệu và thử xóa chunk trên bản sao trước khi bật.

## Kiểm chứng

Chạy [`20261201_n42_storage_v2_verify.sql`](../docker/migrations/20261201_n42_storage_v2_verify.sql) trên database lab Storage v2 cô lập sau bootstrap. Script xác nhận đúng chín bảng trong `public` và dùng dữ liệu giả trong transaction rồi rollback để kiểm tra hypertable, raw, locator, evidence, khóa ngoại và vòng đời alert.

`tests/test_database_schema.py` kiểm tra hợp đồng schema và mô phỏng một số ràng buộc quan hệ bằng SQLite. SQLite không thay thế kiểm chứng DDL thật trên TimescaleDB.

### Kiểm chứng FK trên chunk mới

Trên image ghim trong Compose (PostgreSQL 16.15, TimescaleDB 2.31.0), bootstrap và SQL verify đều chạy thành công. Catalog xác nhận ba FK từ bảng thường đến `events` đã được validate. TimescaleDB hỗ trợ chiều tham chiếu này từ [phiên bản 2.16.0](https://github.com/timescale/timescaledb/releases/tag/2.16.0).

Kiểm tra riêng bằng hai giao dịch tạo chunk mới. Giao dịch ghi event rồi cập nhật raw creator đã commit thành công. Giao dịch ghi event thiếu raw creator đi qua lệnh INSERT, sau đó COMMIT bị từ chối với mã `23503` tại `fk_event_creator_v2`. Đọc lại sau rollback xác nhận không có event lỗi.

## Điều kiện trước tích hợp

`app/api/ingest.py` hiện chỉ xác nhận đưa vào queue RAM; `app/store` chưa có writer/reader TimescaleDB. BE2 cần rà adapter của DTO parser v1 (`event_timestamp`, `raw_payload`, `parse_status`) sang raw-first + event v2, dùng locator tổ hợp và thử luồng API–DB–worker trên DB lab trước cutover. BE2 và QA cần xác nhận kết quả; chính sách giữ/xóa cần chủ sở hữu dữ liệu phê duyệt. Các bước này không được suy ra từ CI xanh.
