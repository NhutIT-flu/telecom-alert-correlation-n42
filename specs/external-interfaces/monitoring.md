# Ranh giới với tiếp nhận, chuẩn hóa và giám sát

**Chủ sở hữu:** nhóm tiếp nhận/normalizer/API/health. Module rule không nhận UDP/API/tệp, không parse raw, không sửa giao diện.

## Event bàn giao

- Raw được lưu trước khi chuẩn hóa. Nhóm chuẩn hóa tạo `events` và gắn raw tạo event với `success`/`partial` trong cùng giao dịch PostgreSQL; raw xác nhận trùng được gắn vào event cũ với `reused`, không tạo event mới; lỗi parse ghi `failed` kèm lý do, không tạo event. Worker chỉ poll `events` đã commit có `correlation_status=pending` và scope được phép; không cần normalizer gọi handler trực tiếp hoặc đọc raw. `events.id` là định danh xử lý/retry/bằng chứng của rule.
- Adapter ánh xạ các hãng về cùng `event_type`, `interface_name`, `interface_state` UP/DOWN và `interface_layer` khi có căn cứ. Field cũ và chuẩn mâu thuẫn, lớp chưa rõ, thời gian không tin cậy phải có diagnostic; không mặc định `physical` hoặc điền field giả.
- `event_time` parsed/inferred chỉ dùng cho LinkFlap khi nguồn, timezone/year inference và clock policy đã xác minh, căn cứ được lưu. `received_at` và event ID không thay giờ nguồn. Search-only history có scope riêng, không vào live.
- Nhóm tiếp nhận/chuẩn hóa sở hữu tiêu chí xác nhận bản gửi trùng và liên kết raw–event. Contract với rule chỉ yêu cầu `event_id` ổn định: raw gắn thêm vào event cũ không tạo việc mới cho rule; các event có ID khác nhau được xét độc lập.

## Health và quan sát an toàn

- Mỗi component/scope công bố instance, status, heartbeat và đầu đoạn healthy liên tục (`coverage_started_at`) ở dữ liệu bền vững. Giá trị thử lab: heartbeat 1 giây, stale sau 3 giây; chưa phải SLA.
- Theo từng `correlation_scope`, nhóm tiếp nhận/chuẩn hóa công bố trong `pipeline_runtime_status.details` mốc nhận đã xử lý đầy đủ (`safe_received_through`), backlog còn có thể tạo event trước mốc đó và lý do/đoạn coverage không an toàn. `safe_received_through=R` chỉ được tiến khi mọi lượt nhận có `received_at ≤ R` đã tạo event cần thiết và commit, hoặc đoạn không thể chứng minh được ghi thành gap; không suy an toàn chỉ từ `healthy`. Khi không có lượt nhận mới, upstream vẫn tiến R dựa trên receiver còn hoạt động và không có việc đang bay trước cutoff; không tiến chỉ vì không thấy syslog. Việc commit event cùng parse status và việc công bố mốc phải đúng thứ tự, để engine không thấy mốc an toàn trước event. Tín hiệu phải bền vững qua restart, không ghi đè `details.inflight` của correlator.
- Nhóm tiếp nhận/chuẩn hóa công bố `details.clock_margin_ms` (số không âm) và `details.clock_verified=true` theo `correlation_scope` trong cùng bản ghi health/coverage. Giá trị là giới hạn sai lệch tuyệt đối đã xác minh, bao phủ nguồn lệch nhiều nhất có thể ảnh hưởng scope; upstream sở hữu phép đo, tập nguồn và việc cập nhật khi tập nguồn/đồng hồ đổi. Giá trị chỉ còn hiệu lực khi heartbeat của bản ghi còn mới và `clock_verified=true`; thiếu giá trị, cờ xác minh hoặc nguồn ngoài phạm vi đã kiểm chứng thì engine giữ timer chờ với lý do, không tự đặt `clock_margin_ms=0`.
- Engine dùng khoảng đệm chung `W=3 giây` và giờ UTC tin cậy `N` để đặt cutoff giờ nhận `C=N−W`. Chỉ khi `R≥C`, heartbeat còn mới, backlog trước/đúng C bằng không, không có gap chưa xử lý và clock contract còn hiệu lực thì đoạn đã nhận mới đủ điều kiện chốt. Lấy `δ=clock_margin_ms/1000` giây, engine dùng mốc giờ nguồn bảo thủ `source_cutoff=C−δ`. Timer deadline `D` chỉ được xét khi `source_cutoff≥D`, mọi event tại D đã xử lý và commit, không còn guard/backlog liên quan. Đây là bảo đảm cho dữ liệu **đã nhận**; UDP chưa tới hoặc log tới sau C vẫn đi qua tính bù nếu có ảnh hưởng.
- Raw `pending/failed` do upstream xử lý: nếu có thể che một event liên quan, upstream giữ mốc an toàn hoặc công bố gap và mốc bắt đầu quan sát an toàn mới. Không được dùng `R` đã đi qua gap để kết luận đoạn yên cũ là đầy đủ. Khi không có căn cứ thu hẹp, gap áp ở scope. Engine không truy vấn raw; thiếu, stale hoặc không chắc chắn thì giữ timer chưa kết luận. Sau gap không dựng lại được, rule cần đủ trọn quiet period từ `safe_since` mới. Restart riêng correlator không tự xóa coverage upstream còn chứng minh được.
- Health writer không ghi đè `details.inflight` hoặc rebuild request. Mất kết nối DB làm heartbeat stale; không báo pipeline an toàn theo im lặng.

## API/đo đầu cuối

Frontend đọc snapshot đã commit; chu kỳ poll 1 giây là mục tiêu thử lab. Phép đo rule tách `received→đủ chốt` và `đủ chốt→hiển thị`; đoạn thứ hai cần timestamp/snapshot từ module giám sát. Replay/rebuild/đưa lại event lỗi là thao tác có quyền, request ID và audit; rule không tự mở API hay cấp quyền.

**Điều cần đối chiếu khi tích hợp:** schema projection v1; policy thời gian/clock theo nguồn; cách nhóm upstream ghi `safe_received_through`, backlog/gap và bảo toàn receipt; timestamp hiển thị và contract retry/rebuild. Các quyết định nghiệp vụ và ranh giới trách nhiệm ở trên là baseline của prototype.
