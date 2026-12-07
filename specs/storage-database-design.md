# Thiết kế cơ sở dữ liệu N42 — Storage v2

**Phạm vi:** N42-33 và các bảng chia sẻ với N42-16/30/62. **Ngày cập nhật:** 02/12/2026. **Trạng thái:** thiết kế đích theo [hướng dẫn Storage v2](../docs/N42_STORAGE_V2.md); PR #28 đang review, BE2 chưa xác nhận cutover API/worker và chính sách thời hạn giữ/xóa chưa được duyệt.

Tài liệu này là bản trình bày tập trung của thiết kế database trong `specs`. DDL cho database tạo mới và script kiểm chứng nằm ở [`20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql) và [`20261201_n42_storage_v2_verify.sql`](../docker/migrations/20261201_n42_storage_v2_verify.sql). Repo chỉ duy trì schema hiện hành trong giai đoạn thiết kế; database lab cũ cần tạo lại. Bản đang chạy trên DB dùng chung có thể khác; không dùng trang này để khẳng định đã cutover.

## Quyết định nền tảng

- PostgreSQL 16 + TimescaleDB; định danh raw, device, event, rule và alert dùng UUID. `events` là hypertable theo `received_at` với chunk 1 ngày.
- `received_at` là giờ hệ thống nhận lượt raw tạo event, không đổi sau commit. `event_time` là giờ nguồn có căn cứ, có thể NULL. `time_status=unknown` đi với `event_time=NULL`; `parsed/inferred` đi với giá trị thời gian.
- Khóa vật lý của event là `(id,received_at)`. Mọi FK trực tiếp đến hypertable dùng đủ hai cột. `event_id` riêng vẫn là định danh logic trong API, nhưng không thay thế locator FK.
- Raw và normalized ở hai bảng. Một hàng raw cho **mỗi lượt nhận**, một event cho **một lần phát sinh đã xác định**. Nội dung hoặc hash giống nhau chưa đủ chứng minh trùng.

## Sơ đồ quan hệ

```mermaid
erDiagram
    devices ||--o{ events : identified_device
    events ||--o{ raw_syslogs : confirmed_receipts
    rules ||--o{ alerts : revision
    rules ||--o{ rule_group_states : checkpoint
    alerts ||--o{ alert_events : evidence
    events ||--o{ alert_events : evidence
    alerts ||--o{ alert_state_history : transitions
    events ||--o{ rule_group_states : last_event
```

`pipeline_runtime_status` lưu tiến độ/receipt theo `(component,correlation_scope)`; locator trong `details.inflight` là JSONB và không có FK vật lý. Sơ đồ biểu diễn quan hệ logic; FK cụ thể ở bảng dưới.

## Bảng, khóa và dữ liệu chính

| Bảng | Khóa và cột chính | Quan hệ, ràng buộc, index quan trọng |
| --- | --- | --- |
| `devices` | `id UUID` PK; `hostname` duy nhất; `source_metadata` JSONB | Event nhận diện được dùng `device_id` FK `RESTRICT`. |
| `raw_syslogs` | `raw_id UUID` PK; `raw_payload`, `received_at`, `ingest_source`, `correlation_scope`, `source_metadata`, `processing_metadata`, `parse_status`, `parse_error`; locator `(event_id,event_received_at)` tùy chọn | Locator cùng NULL/cùng có; FK event `RESTRICT`. `pending/failed` chưa có locator; `success/partial/reused` có locator. Unique có điều kiện trên locator cho `success/partial` bảo đảm tối đa một raw creator/event. Index locator và raw pending theo scope/giờ nhận. Trigger chặn sửa payload, giờ nhận, nguồn và metadata tiếp nhận. |
| `events` | PK `(id UUID,received_at)`; `event_time`, `time_status`, `normalization_status`, `correlation_status`, `device_id`, `event_type`, `attributes`, `source_metadata`, `correlation_details` | Hypertable theo `received_at`; `normalization_status` chỉ `success/partial`; correlation `pending/processed/skipped/failed`. Index worker `(correlation_scope,received_at,id)` lọc event pending đã chuẩn hóa; index tra theo device/hostname và `event_time`. Không chứa raw. |
| `rules` | `id UUID` PK; `(rule_key,version)` duy nhất; `definition`, `handler_key/revision`, `enabled` | Unique có điều kiện trên `rule_key WHERE enabled` để mỗi logic có tối đa một revision bật. |
| `alerts` | `id UUID` PK; `rule_key/version`, trạng thái, `first_seen/last_seen`, `event_count`, `evidence_review_required` | FK revision rule dùng `RESTRICT`; snapshot sự cố và cờ cần rà evidence. |
| `alert_events` | PK `(alert_id,event_id,event_received_at)` | `alert_id` FK alert; `(event_id,event_received_at)` FK event, đều `RESTRICT`. Evidence inactive phải có thời điểm và lý do. |
| `alert_state_history` | `id UUID` PK; `(alert_id,state_version)` duy nhất; before/after, thời gian hiệu lực/ghi, lý do, locator thay đổi | Lịch sử trạng thái để audit; không xóa/sửa alert CLOSED để hợp thức log trễ. Locator trong JSONB cần đối soát khi migration/retention. |
| `rule_group_states` | PK `(rule_id,correlation_scope,group_values)`; `state_payload`, `checkpoint_version`, `(last_event_id,last_event_received_at)`, `next_check_at` | FK rule và event locator `RESTRICT`; locator cùng NULL/cùng có. Index nhóm đến hạn. |
| `pipeline_runtime_status` | PK `(component,correlation_scope)`; heartbeat, coverage, `details`, `row_version` | `details.inflight` giữ batch ID, chính xác các event locator, rule revisions và owner. Writer khóa hàng hoặc kiểm tra version; xóa receipt cùng transaction kết quả. |

## Từ điển dữ liệu chi tiết

Các kiểu, `NOT NULL`, mặc định, CHECK và index dưới đây mô tả DDL bootstrap v2 hiện ở PR #28. Ký hiệu `—` nghĩa là không có mặc định trong DDL; cột không ghi `NOT NULL` cho phép NULL. Mốc thời gian dùng `TIMESTAMPTZ` và được diễn giải theo UTC tại ranh giới ứng dụng.

### 1. `devices` — danh mục thiết bị

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `id` | UUID, PK, `gen_random_uuid()` | Định danh thiết bị. |
| `hostname` | VARCHAR(255), `NOT NULL`, UNIQUE | Tên nhận diện thiết bị trong danh mục. |
| `source_metadata` | JSONB, `NOT NULL`, `{}` | Thông tin nguồn; CHECK phải là object. |
| `created_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Lúc thêm thiết bị. |

`events.device_id` tham chiếu `devices.id` với `ON DELETE RESTRICT`. DDL chưa áp quy tắc chuẩn hóa tên/alias thiết bị; đó là trách nhiệm của nhóm nhận diện thiết bị.

### 2. `raw_syslogs` — từng lượt nhận nguyên bản

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `raw_id` | UUID, PK, `gen_random_uuid()` | ID riêng cho mỗi lượt nhận, kể cả lần truyền lại. |
| `raw_payload` | TEXT, `NOT NULL`, — | Nội dung gốc. DDL hiện lưu text, chưa phải byte array. |
| `received_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Giờ nhận lượt raw này. |
| `ingest_source` | VARCHAR(10), `NOT NULL`, — | Chỉ nhận `udp`, `api`, `file`; nguồn tiếp nhận phải được xác định khi ghi raw. |
| `correlation_scope` | Domain `n42_correlation_scope`, `NOT NULL`, `live` | Nhận `live` hoặc `replay:<batch-id>`. Upstream cấp batch ID. Domain dùng chung cho raw, event, checkpoint và runtime. |
| `source_metadata` | JSONB, `NOT NULL`, `{}` | Metadata tại thời điểm tiếp nhận; CHECK là object. |
| `processing_metadata` | JSONB, `NOT NULL`, `{}` | Căn cứ parse/dedup; CHECK là object, được cập nhật sau tiếp nhận. |
| `parse_status` | VARCHAR(10), `NOT NULL`, `pending` | `pending`, `success`, `partial`, `failed` hoặc `reused`. |
| `parse_error` | TEXT, — | Bắt buộc có nội dung khác khoảng trắng khi `parse_status='failed'`. |
| `event_id` | UUID, — | Phần ID của event được gắn sau chuẩn hóa hoặc xác nhận trùng. |
| `event_received_at` | TIMESTAMPTZ, — | Phần thời gian của locator event được gắn. |

Hai phần locator cùng NULL khi `pending/failed` và cùng có khi `success/partial/reused`. FK kết hợp locator với `correlation_scope` để chặn liên kết khác scope. Raw creator phải có `received_at` bằng giờ nhận của event. Unique index `uq_raw_creator_per_event` giới hạn mỗi event có tối đa một creator. Trigger `trg_raw_immutable_v2` bảo vệ ID, payload, giờ nhận, nguồn, scope và metadata tiếp nhận.

### 3. `events` — sự kiện chuẩn hóa

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `id` | UUID, `NOT NULL`, `gen_random_uuid()` | ID logic của một lần phát sinh. |
| `received_at` | TIMESTAMPTZ, `NOT NULL`, — | Giờ raw creator được nhận; cột phân vùng và phần thứ hai của PK. |
| `creator_raw_id` | UUID, `NOT NULL`, — | Raw tạo ra event. FK kiểm tra locator, scope và trạng thái chuẩn hóa khớp nhau ở cuối giao dịch. |
| `event_time` | TIMESTAMPTZ, — | Giờ nguồn có căn cứ; NULL nếu chưa biết. |
| `time_status` | VARCHAR(10), `NOT NULL`, — | `unknown` khi `event_time` NULL; `parsed/inferred` khi có giá trị. |
| `device_id` | UUID, — | FK tới `devices.id`, `RESTRICT`; NULL nếu chưa nhận diện được. |
| `event_type` | VARCHAR(100), — | Loại sự kiện nghiệp vụ đã xác định, có thể thiếu. |
| `correlation_scope` | Domain `n42_correlation_scope`, `NOT NULL`, `live` | Scope của event, phân biệt live/replay. |
| `normalization_status` | VARCHAR(10), `NOT NULL`, — | Chỉ `success` hoặc `partial`. |
| `correlation_status` | VARCHAR(20), `NOT NULL`, `pending` | `pending`, `processed`, `skipped`, `failed`. |
| `attributes` | JSONB, `NOT NULL`, `{}` | Field nghiệp vụ có kiểu theo `event_type`; CHECK là object. |
| `source_metadata` | JSONB, `NOT NULL`, `{}` | Phiên bản schema/parser và căn cứ nguồn; CHECK là object. |
| `correlation_details` | JSONB, `NOT NULL`, `{}` | Disposition/diagnostic/guard theo rule; CHECK là object. |
| `source_ip` | VARCHAR(45), — | IP nguồn gửi nếu biết. |
| `hostname` | VARCHAR(255), — | Tên host đã tách hoặc nhận diện. |
| `facility` | SMALLINT, — | Nếu có, trong 0–23. |
| `severity` | SMALLINT, — | Nếu có, trong 0–7. |
| `vendor` | VARCHAR(30), — | Hãng đã xác định. |
| `program` | VARCHAR(100), — | Tiến trình/tag của nguồn. |
| `mnemonic` | VARCHAR(100), — | Mã thông điệp của hãng. |
| `category` | VARCHAR(50), `NOT NULL`, `unknown` | Phân loại tổng quát. |
| `message` | TEXT, — | Nội dung thông điệp đã chuẩn hóa. |

PK `(id,received_at)` đáp ứng quy tắc unique của hypertable TimescaleDB theo `received_at`, chunk 1 ngày. `idx_events_pending_v2(correlation_scope,received_at,id)` chỉ chứa `pending` + `success/partial`; hai index tra cứu là `(device_id,event_time DESC)` và `(hostname,event_time DESC)`. Không có `raw_payload`, `event_timestamp` hay `parse_status` trong bảng này. DDL không tự kiểm tra các field JSONB đủ để chạy một rule; dispatcher thực hiện kiểm tra theo contract 001 (trong workspace specs chung).

### 4. `rules` — phiên bản luật

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `id` | UUID, PK, `gen_random_uuid()` | ID riêng của revision. |
| `rule_key` | VARCHAR(100), `NOT NULL`, — | Khóa logic của luật. |
| `version` | VARCHAR(100), `NOT NULL`, — | Phiên bản của khóa logic. |
| `name` | VARCHAR(255), `NOT NULL`, — | Tên hiển thị. |
| `handler_key` | VARCHAR(100), `NOT NULL`, `unassigned` | Handler được đăng ký. |
| `handler_revision` | VARCHAR(100), `NOT NULL`, `unassigned` | Revision handler. |
| `alert_severity` | SMALLINT, — | Nếu có, trong 0–7. |
| `enabled` | BOOLEAN, `NOT NULL`, `false` | Khi bật phải có `handler_key`, `handler_revision` đã gán và `activated_at`. |
| `definition` | JSONB, `NOT NULL`, — | Tham số/metadata rule; CHECK là object. |
| `activated_at` | TIMESTAMPTZ, — | Mốc kích hoạt khi có. |
| `created_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc tạo revision. |

UNIQUE `(rule_key,version)` chống trùng revision; unique index `uq_rules_one_enabled_revision(rule_key) WHERE enabled` giới hạn một revision đang bật cho mỗi `rule_key`. `alerts` tham chiếu cặp key/version; `rule_group_states` tham chiếu `id`. Trigger giữ nội dung revision bất biến, còn `enabled` và `activated_at` có thể cập nhật.

### 5. `alerts` — snapshot sự cố

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `id` | UUID, PK, `gen_random_uuid()` | ID sự cố. |
| `incident_name` | VARCHAR(255), `NOT NULL`, — | Tên sự cố. |
| `rule_key` | VARCHAR(100), `NOT NULL`, — | Luật logic tạo kết luận. |
| `rule_version` | VARCHAR(100), `NOT NULL`, — | Revision tồn tại của rule đã tạo alert. |
| `correlation_scope` | Domain `n42_correlation_scope`, `NOT NULL`, — | Writer truyền scope tường minh cho alert và evidence. |
| `group_values` | JSONB, `NOT NULL`, — | Khóa nhóm theo rule, dạng object. |
| `state_version` | BIGINT, `NOT NULL`, `1` | Trigger đặt phiên bản đầu là 1 và tăng sau mỗi UPDATE. Engine dùng để phát hiện ghi trên snapshot cũ. |
| `hostname` | VARCHAR(255), `NOT NULL`, — | Host chính trong snapshot. |
| `root_cause_type` | VARCHAR(100), `NOT NULL`, — | Phân loại nguyên nhân gốc. |
| `root_cause_alert_id` | UUID, — | FK tới alert cùng scope với `RESTRICT`; NULL nếu chưa xác định. |
| `severity` | SMALLINT, `NOT NULL`, — | Mức 0–7. |
| `status` | VARCHAR(30), generated stored | Chiếu theo thứ tự ưu tiên: workflow closed → CLOSED; signal recovered → RESOLVED; workflow acknowledged → INVESTIGATING; còn lại OPEN. |
| `signal_status` | VARCHAR(12), `NOT NULL`, `active` | Tín hiệu `active` hoặc `recovered`. |
| `workflow_status` | VARCHAR(15), `NOT NULL`, `new` | Tiến độ `new`, `acknowledged` hoặc `closed`. |
| `first_seen` | TIMESTAMPTZ, `NOT NULL`, — | Lần xuất hiện đầu trong snapshot. |
| `last_seen` | TIMESTAMPTZ, `NOT NULL`, — | Lần xuất hiện cuối trong snapshot. |
| `event_count` | INTEGER, `NOT NULL`, `1` | Số event, CHECK ≥1. |
| `summary` | TEXT, — | Tóm tắt sự cố. |
| `evidence` | JSONB, `NOT NULL`, `{}` | Snapshot evidence bổ sung, CHECK object. |
| `evidence_review_required` | BOOLEAN, `NOT NULL`, `false` | Cờ cần rà khi correction làm thay đổi bằng chứng hiện hành. |
| `created_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc tạo. |
| `updated_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Trigger đặt thời điểm của câu lệnh UPDATE. |

FK `(rule_key,rule_version) → rules(rule_key,version)` dùng `ON UPDATE/DELETE RESTRICT`. DDL buộc `first_seen <= last_seen` và chỉ cho đóng alert khi signal đã recovered. Writer ghi alert và ít nhất một liên kết evidence trong cùng giao dịch. `event_count` không được giảm và phải bằng tổng liên kết lịch sử khi commit. View `alert_evidence_counts` tính hai số hiện hành từ liên kết active. JSON `alerts.evidence` chỉ giữ metadata và counters riêng của rule.

### 6. `alert_events` — liên kết bằng chứng alert–event

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `alert_id` | UUID, `NOT NULL`, — | FK tới `alerts.id`. |
| `event_id` | UUID, `NOT NULL`, — | ID của event, phần đầu locator. |
| `correlation_scope` | Domain `n42_correlation_scope`, `NOT NULL`, — | Writer truyền tường minh. FK yêu cầu khớp scope của cả alert và event. |
| `event_received_at` | TIMESTAMPTZ, `NOT NULL`, — | Phần thời gian của locator event. |
| `relation_type` | VARCHAR(50), `NOT NULL`, `correlated` | Baseline chỉ có liên kết trigger `correlated`. Hai số hiện hành bằng nhau cho đến khi có hợp đồng liên kết context. |
| `matched_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc ghi nhận liên kết. |
| `evidence_active` | BOOLEAN, `NOT NULL`, `true` | Bằng chứng còn hiệu lực trong kết luận hiện hành. |
| `invalidated_at` | TIMESTAMPTZ, — | Mốc vô hiệu hóa sau correction. |
| `invalidation_reason` | TEXT, — | Lý do; khi inactive phải có ít nhất một ký tự không phải khoảng trắng. |

PK `(alert_id,event_id,event_received_at)` chặn cùng locator event lặp trong một sự cố. Hai FK đến alert và event dùng `RESTRICT`. Evidence active không có mốc hoặc lý do invalidation. Evidence inactive cần cả hai. Index hỗ trợ tra theo alert hoặc locator event. Một event có thể tham gia nhiều sự cố.

### 7. `alert_state_history` — lịch sử trạng thái sự cố

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `id` | UUID, PK, `gen_random_uuid()` | ID hàng lịch sử. |
| `alert_id` | UUID, `NOT NULL`, — | FK `alerts.id` với `RESTRICT`. |
| `state_version` | BIGINT, `NOT NULL`, — | Phiên bản trạng thái, CHECK >0. |
| `actor` | TEXT, — | Danh tính đã xác thực cho thao tác người dùng. Bắt buộc khi ghi history đóng alert. |
| `decision_source` | TEXT, — | `syslog`, `timer` hoặc `correction` theo hợp đồng engine. Mỗi hàng history cần ít nhất actor hoặc decision source. |
| `effective_at` | TIMESTAMPTZ, `NOT NULL`, — | Mốc kết luận có hiệu lực. |
| `recorded_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc hệ thống ghi lịch sử. |
| `reason_code` | VARCHAR(100), `NOT NULL`, — | Lý do chuyển trạng thái. |
| `before_state` | JSONB, `NOT NULL`, — | Snapshot trước; CHECK là object. |
| `after_state` | JSONB, `NOT NULL`, — | Snapshot sau; CHECK là object. |
| `changed_event_locators` | JSONB, `NOT NULL`, `[]` | Các locator thay đổi; CHECK là array, không có FK vật lý trong JSONB. |

UNIQUE `(alert_id,state_version)` chặn trùng phiên bản và trigger chặn UPDATE/DELETE. Writer khóa alert trước khi cấp phiên bản mới và ghi history trong cùng giao dịch. DDL không cưỡng chế số phiên bản liên tục.

### 8. `rule_group_states` — checkpoint của nhóm/rule

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `rule_id` | UUID, `NOT NULL`, — | FK tới revision `rules.id`, `RESTRICT`. |
| `correlation_scope` | Domain `n42_correlation_scope`, `NOT NULL`, — | Scope live/replay của state. |
| `group_values` | JSONB, `NOT NULL`, — | Các khóa nhóm; CHECK là object. |
| `state_schema_version` | INTEGER, `NOT NULL`, — | Phiên bản payload, CHECK >0. |
| `state_payload` | JSONB, `NOT NULL`, — | State khôi phục; CHECK là object. |
| `checkpoint_version` | BIGINT, `NOT NULL`, — | Phiên bản checkpoint, CHECK ≥0. |
| `last_event_id` | UUID, — | Phần ID của event cuối đã xử lý. |
| `last_event_received_at` | TIMESTAMPTZ, — | Phần thời gian của locator event cuối. |
| `next_check_at` | TIMESTAMPTZ, — | Mốc đánh giá timer kế tiếp. |
| `updated_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc cập nhật checkpoint. |

PK `(rule_id,correlation_scope,group_values)` định danh nhóm của một revision/scope. CHECK buộc hai phần locator cuối cùng cùng NULL/cùng có. FK tới `events` kết hợp locator với scope và dùng `RESTRICT`. Scheduler lọc theo scope và thời điểm đến hạn qua `idx_rule_group_due(correlation_scope,next_check_at)`. Writer dùng transaction/compare-and-swap và lưu receipt để tránh checkpoint lùi.

### 9. `pipeline_runtime_status` — coverage và receipt runtime

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `component` | VARCHAR(100), `NOT NULL`, — | Tên writer/component. |
| `correlation_scope` | Domain `n42_correlation_scope`, `NOT NULL`, — | Scope của dòng trạng thái. |
| `owner_instance_id` | VARCHAR(100), — | Instance đang sở hữu nếu có. |
| `status` | VARCHAR(30), `NOT NULL`, — | Trạng thái runtime do component công bố; phải có ký tự khác khoảng trắng. |
| `heartbeat_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc sống gần nhất. |
| `coverage_started_at` | TIMESTAMPTZ, — | Mốc bắt đầu coverage có căn cứ. |
| `details` | JSONB, `NOT NULL`, `{}` | `safe_received_through`, backlog/gap, clock evidence, `inflight`; CHECK là object. |
| `row_version` | BIGINT, `NOT NULL`, `0` | Phiên bản cập nhật, CHECK ≥0. |

PK `(component,correlation_scope)` bảo đảm một dòng runtime cho mỗi component/scope. `row_version` hỗ trợ compare-and-swap nhưng DDL không tự tăng nó; health writer phải khóa hàng hoặc kiểm tra version và chỉ sửa phần `details` thuộc sở hữu. Xóa `details.inflight` cùng transaction commit kết quả worker. Locator trong JSONB không có FK vật lý, cần đối soát trước migration/retention.

## Luồng ghi raw, chuẩn hóa và phát hiện trùng

1. Commit `raw_syslogs` với `raw_id` riêng, `parse_status=pending` và payload bất biến trước khi kiểm tra trùng.
2. Tìm ứng viên bằng hash/nội dung, sau đó xét scope, nguồn/thiết bị, timestamp hoặc sequence nguồn (nếu có), payload và metadata truyền. Thiếu căn cứ thì coi là lần phát sinh mới.
3. Nếu là event mới, tạo `events` và gắn raw creator `success/partial` trong **một transaction**. Nếu đã xác nhận cùng lần phát sinh, gắn raw mới vào locator cũ với `reused`; không phát lại event. Khóa ứng viên/khóa nhận diện khi xử lý đồng thời và lưu căn cứ quyết định trong `processing_metadata`.
4. Worker chỉ đọc event đã commit có `normalization_status IN (success,partial)` và `correlation_status=pending`; raw pending/failed được upstream phản ánh qua coverage/backlog.

## Evidence, correction và giữ/xóa

- Một alert có nhiều event và một event có thể thuộc nhiều alert. PK bảng nối chặn liên kết trùng; FK chặn locator không tồn tại. Ghi dở phải rollback cả transaction.
- Correction của alert chưa đóng giữ hàng evidence cũ, đổi `evidence_active=false` và ghi thời gian/lý do. Snapshot, history, checkpoint, trạng thái event và receipt được commit cùng giao dịch. Truy vấn audit không lọc evidence inactive.
- Không bật retention/compression tự động. `ON DELETE RESTRICT` bảo vệ thao tác xóa hàng thường; trước `drop_chunks` phải thử trên bản sao với cả FK và locator trong JSONB. Thời hạn raw/event/alert/evidence/history/checkpoint cần owner dữ liệu phê duyệt.

## Tương thích API và triển khai

API/parser hiện vẫn dùng DTO `event_timestamp`, `raw_payload`, `parse_status`, còn API ingest đang xác nhận vào queue RAM; chưa có writer/reader TimescaleDB trong repo. BE2 phải rà adapter để raw được commit trước, không lấy giờ nhận làm giờ nguồn, dùng locator tổ hợp và thử luồng API–DB–worker trên bản sao trước cutover. PR schema và CI xanh chưa chứng minh tương thích API. Contract projection vào engine 001 (trong workspace specs chung) vẫn là nguồn cho shape worker.

## Kiểm chứng và việc cần xác nhận

- DDL tạo mới cần chạy trên PostgreSQL 16 + TimescaleDB; SQL verify kiểm tra FK, nhiều-nhiều evidence, raw bất biến, correction, RESTRICT, rollback và từ chối `ingest_source=unknown`.
- BE2 xác nhận contract N42-16/30/62, adapter/API và khóa ngoại trước tích hợp; QA kết luận theo bằng chứng chạy. Chính sách retention phải có quyết định riêng. Trạng thái Jira/PR là nguồn cho tiến độ, không suy từ tài liệu này.

