# N42 Storage v2 — baseline thiết kế

Thiết kế chi tiết 9 bảng và quan hệ nằm trong [specs/storage-database-design.md](../specs/storage-database-design.md). Ở giai đoạn thiết kế, repo chỉ duy trì một schema cho database tạo mới; không duy trì migration từ N42-16. Database lab cũ cần được sao lưu nếu cần rồi tạo lại, không chạy script v2 lên dữ liệu cũ.

## Tạo database mới

`docker/init-db.sql` nạp [`20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql). DDL tạo extension TimescaleDB, hypertable `events` theo `received_at` và bảng raw với nguồn `udp`, `api` hoặc `file`, trong một giao dịch. PostgreSQL 16 cung cấp `gen_random_uuid()`.

Schema tạo trực tiếp cả chín bảng, gồm cột, default, CHECK và index vòng đời trong `alerts`. Bootstrap dùng volume trống.

Cho lần chạy lab đầu tiên, Compose khai báo volume DB là external. Tạo volume bằng `docker volume create telecom-alert-correlation-n42_n42-db-data` rồi chạy `docker compose up -d db`. Script `docker/init-sonar-db.sql` tạo DB SonarQube riêng sau khi schema nghiệp vụ đã khởi tạo.

## Ghi raw và evidence

Mỗi lượt nhận được commit vào `raw_syslogs` trước khi kiểm tra trùng. Trong transaction chuẩn hóa, ghi event với `creator_raw_id`, rồi cập nhật locator và `parse_status` của raw creator. FK hoãn kiểm tra tới cuối transaction và yêu cầu cả hai phía khớp locator, scope, giờ nhận và kết quả chuẩn hóa. Raw xác nhận trùng dùng trạng thái `reused` và chỉ gắn vào event cùng scope. Checkpoint cũng chỉ trỏ đến event cùng scope. Hash/nội dung chỉ tìm ứng viên, không đủ kết luận trùng.

Alert phải trỏ đến một rule revision và có `first_seen <= last_seen`. Để đóng alert, writer đặt `signal_status='recovered'` và `workflow_status='closed'`. Database sinh `status` tương thích từ hai cột đó. Bảng nối dùng `alert_id` cho alert và `event_id` cho event. Thay đổi nội dung luật cần tạo revision mới. Bật revision yêu cầu handler và thời điểm kích hoạt.

Mỗi `(rule_key,correlation_scope,group_values)` chỉ có một alert chưa đóng. Batch ghi nhiều alert cần khóa các hàng theo thứ tự `alert_id` cố định trước khi ghi evidence. Writer lọc theo scope khi đọc alert, dùng `state_version` cho cập nhật có điều kiện và ghi history với version trả về. History cần actor hoặc nguồn quyết định. CLOSE cần actor đã xác thực. DDL khóa snapshot và evidence của alert sau CLOSE. Trường hợp tái phát tạo alert mới cho nhóm đã đóng.

### Hợp đồng writer và thao tác người dùng

- Writer truyền scope tường minh khi thêm alert hoặc evidence. Dùng cùng hàm chuẩn hóa `group_values` cho alert và checkpoint, gồm kiểu dữ liệu và cách biểu diễn UUID. Engine cần giữ biểu diễn ổn định giữa các revision dùng chung khóa rule. Nếu gặp `23505` từ đúng `uq_alerts_open_group`, rollback savepoint hoặc thử lại giao dịch, đọc và khóa alert đang mở, sau đó tiếp tục luồng tái phát theo revision đang sở hữu nhóm.
- Engine cập nhật với `WHERE state_version = :expected RETURNING state_version`. Khi không có hàng trả về, đọc lại và đánh giá lại. Mỗi fact có một UPDATE gộp rồi INSERT history theo version vừa trả về. Nếu correction và resolve cùng giao dịch, ghi hai cặp theo thứ tự. Cập nhật kỹ thuật có thể làm các phiên bản xuất hiện trong history không liên tiếp. API cung cấp actor đã xác thực cho ACK và CLOSE. Nguồn quyết định của engine là `syslog`, `timer` hoặc `correction`.
- Phương án chờ Lifecycle xác nhận là ACK/CLOSE khóa hàng và kiểm tra trạng thái hiện hành, không lấy phiên bản snapshot từ UI làm điều kiện CAS. ACK xử lý theo workflow hiện hành. CLOSE yêu cầu tín hiệu recovered do hệ thống đã commit, còn retry trên alert đã đóng trả kết quả cũ. Nếu cần bảo vệ ca alert tái phát rồi hồi phục lại trước khi CLOSE cũ đến, so phiên bản fact hồi phục trong history dưới cùng khóa hàng.

`alert_events` giữ một alert nhiều event và một event thuộc nhiều alert; PK chặn cùng cặp evidence lặp. Correction giữ hàng cũ nhưng vô hiệu hóa có thời gian/lý do. FK `RESTRICT` bảo vệ xóa thông thường khi còn tham chiếu. Retention/compression tự động chưa bật; phải chốt thời hạn từng loại dữ liệu và thử xóa chunk trên bản sao trước khi bật.

Tạo alert và evidence đầu tiên trong cùng giao dịch. Khi thêm locator mới, khóa hàng alert rồi cập nhật `event_count` bằng tổng số locator từng liên kết. Trigger kiểm tra tổng ở cuối giao dịch. Correction không giảm tổng lịch sử. Đọc hai số hiện hành từ `alert_evidence_counts`. Baseline chỉ hỗ trợ liên kết trigger `correlated` nên hai số bằng nhau.

Scope hợp lệ là `live` hoặc `replay:<batch-id>`. Dùng cùng mã batch cho raw, event, checkpoint và runtime. Trigger chặn `TRUNCATE` của raw, evidence và history. Cấu hình triển khai vẫn phải tách role sở hữu schema và thu hồi quyền `TRUNCATE` của role ứng dụng.

## Kiểm chứng

Chạy [`20261201_n42_storage_v2_verify.sql`](../docker/migrations/20261201_n42_storage_v2_verify.sql) trên database lab Storage v2 cô lập sau bootstrap. Script xác nhận đúng chín bảng trong `public` và dùng dữ liệu giả trong transaction rồi rollback để kiểm tra hypertable, raw, locator, evidence, khóa ngoại và vòng đời alert.

`tests/test_database_schema.py` kiểm tra hợp đồng schema và mô phỏng một số ràng buộc quan hệ bằng SQLite. SQLite không thay thế kiểm chứng DDL thật trên TimescaleDB.

Chạy [`20261201_n42_storage_v2_commit_verify.sql`](../docker/migrations/20261201_n42_storage_v2_commit_verify.sql) bằng `psql` trên một database lab dùng một lần. Script commit fixture để xác nhận event hợp lệ nằm trong chunk và event thiếu creator bị từ chối ở COMMIT. Dọn database lab sau lần chạy.

### Kiểm chứng FK trên chunk mới

Trên image ghim trong Compose (PostgreSQL 16.15, TimescaleDB 2.31.0), bootstrap và SQL verify đều chạy thành công. Catalog xác nhận ba FK từ bảng thường đến `events` đã được validate. TimescaleDB hỗ trợ chiều tham chiếu này từ [phiên bản 2.16.0](https://github.com/timescale/timescaledb/releases/tag/2.16.0).

Kiểm tra riêng bằng hai giao dịch tạo chunk mới. Giao dịch ghi event rồi cập nhật raw creator đã commit thành công. Giao dịch ghi event thiếu raw creator đi qua lệnh INSERT, sau đó COMMIT bị từ chối với mã `23503` tại `fk_event_creator_v2`. Đọc lại sau rollback xác nhận không có event lỗi.

## Truy vấn và retention

Trước khi chốt phân vùng raw hoặc thêm index hash, đo kích thước payload, tỷ lệ raw/event và chi phí tìm ứng viên trong luồng dedup của BE2. Hash chỉ dùng để tìm ứng viên. Kiểm thử tải theo số evidence trên mỗi alert vì deferred trigger hiện đếm lại liên kết cho mỗi hàng được thêm.

Với truy vấn theo thiết bị hoặc hostname, truyền khoảng `received_at >= :from_received_at AND received_at < :to_received_at` để TimescaleDB loại các chunk ngoài khoảng. Index theo `event_time` tiếp tục phục vụ lọc và sắp xếp theo giờ nguồn trong các chunk còn lại. Caller chọn khoảng nhận phù hợp với độ trễ hoặc replay để tránh bỏ sót log.

Trên TimescaleDB 2.31.0, `drop_chunks` đối với chunk đang được raw, evidence và checkpoint tham chiếu trả `2BP01`. Event, raw, evidence và checkpoint đều còn nguyên sau lần thử. Giữ retention/compression tự động ở trạng thái tắt trong thiết kế này. Trigger chặn DELETE raw và UPDATE/DELETE history. Role ứng dụng khi triển khai phải có quyền tối thiểu và không sở hữu bảng, không có TRUNCATE hoặc quyền quản trị trigger.

Trước khi nhận dữ liệu thật, đo tốc độ ingest trung bình và cao điểm, tỷ lệ raw/event và lượng byte thực tế của bảng cộng index. Ví dụ, tải liên tục 1.000 raw/giây tương ứng 86,4 triệu raw/ngày. Lấy số lượt nhận/ngày nhân kích thước đo được để tính dung lượng giữ theo ngày, rồi cộng ngân sách WAL, backup và dung lượng trống. Định hướng là xuất cùng tập raw, event, evidence và history cần audit sang kho lưu trữ trước khi thu hồi dung lượng. Thử quy trình lưu trữ và khôi phục trên bản sao cùng chủ dữ liệu trước khi chọn thời hạn hoặc bật job. Không dùng CASCADE để vượt qua FK.

## Điều kiện trước tích hợp

`app/api/ingest.py` hiện chỉ xác nhận đưa vào queue RAM; `app/store` chưa có writer/reader TimescaleDB. BE2 cần rà adapter của DTO parser v1 (`event_timestamp`, `raw_payload`, `parse_status`) sang raw-first + event v2, dùng locator tổ hợp và thử luồng API–DB–worker trên DB lab trước cutover. BE2 và QA cần xác nhận kết quả; chính sách giữ/xóa cần chủ sở hữu dữ liệu phê duyệt. Các bước này không được suy ra từ CI xanh.
