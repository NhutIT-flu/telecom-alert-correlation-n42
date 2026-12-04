# Thiết kế cơ sở dữ liệu N42 — Storage v2

**Phạm vi:** N42-33 và các bảng chia sẻ với N42-16/30/62. **Ngày cập nhật:** 02/12/2026. **Trạng thái:** thiết kế đích theo [hướng dẫn Storage v2](../docs/N42_STORAGE_V2.md); PR #28 đang review, BE2 chưa xác nhận cutover API/worker và chính sách thời hạn giữ/xóa chưa được duyệt.

Tài liệu này là bản trình bày tập trung của thiết kế database trong `specs`. DDL thực thi và kiểm chứng nằm ở [`docker/migrations/20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql), [`20261201_n42_storage_v2.sql`](../docker/migrations/20261201_n42_storage_v2.sql) và [`20261201_n42_storage_v2_verify.sql`](../docker/migrations/20261201_n42_storage_v2_verify.sql). Bản đang chạy trên DB dùng chung có thể khác; không dùng trang này để khẳng định đã cutover.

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
| `alert_events` | PK `(incident_id,alert_id,event_received_at)` | `incident_id` FK alert; `(alert_id,event_received_at)` FK event, đều `RESTRICT`. Tên `alert_id` trong bảng nối là **event ID** theo schema hiện có. `evidence_active=false` phải có `invalidated_at` và `invalidation_reason`; index bằng chứng hiện hành và index theo event locator. |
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
| `ingest_source` | VARCHAR(10), `NOT NULL`, — | `udp`, `api`, `file`; `unknown` chỉ cho raw dựng từ dữ liệu cũ có `source_metadata.migration=n42-storage-v2`. |
| `correlation_scope` | VARCHAR(100), `NOT NULL`, `live` | Phạm vi live hoặc replay do upstream quản lý. |
| `source_metadata` | JSONB, `NOT NULL`, `{}` | Metadata tại thời điểm tiếp nhận; CHECK là object. |
| `processing_metadata` | JSONB, `NOT NULL`, `{}` | Căn cứ parse/dedup và dấu vết migration; CHECK là object, được cập nhật sau tiếp nhận. |
| `parse_status` | VARCHAR(10), `NOT NULL`, `pending` | `pending`, `success`, `partial`, `failed` hoặc `reused`. |
| `parse_error` | TEXT, — | Mã/lý do lỗi khi có; DDL chưa bắt buộc non-NULL cho `failed`. |
| `event_id` | UUID, — | Phần ID của event được gắn sau chuẩn hóa hoặc xác nhận trùng. |
| `event_received_at` | TIMESTAMPTZ, — | Phần thời gian của locator event được gắn. |

CHECK buộc hai phần locator cùng NULL hoặc cùng có; `pending/failed` không có locator, `success/partial/reused` phải có locator. FK `(event_id,event_received_at) → events(id,received_at)` dùng `RESTRICT`. Unique index `uq_raw_creator_per_event` trên locator với điều kiện `parse_status IN ('success','partial')` chỉ cho **tối đa** một creator/event; DDL chưa bảo đảm mọi event luôn có creator. `idx_raw_event_locator` hỗ trợ tìm mọi raw đã gắn; `idx_raw_pending_scope_time` hỗ trợ backlog `pending/failed`. Trigger `trg_raw_immutable_v2` chặn UPDATE `raw_id`, payload, giờ nhận, nguồn, scope và `source_metadata`; các cột trạng thái, locator, `processing_metadata` được phép đổi theo luồng xử lý.

### 3. `events` — sự kiện chuẩn hóa

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `id` | UUID, `NOT NULL`, `gen_random_uuid()` | ID logic của một lần phát sinh. |
| `received_at` | TIMESTAMPTZ, `NOT NULL`, — | Giờ raw creator được nhận; cột phân vùng và phần thứ hai của PK. |
| `event_time` | TIMESTAMPTZ, — | Giờ nguồn có căn cứ; NULL nếu chưa biết. |
| `time_status` | VARCHAR(10), `NOT NULL`, — | `unknown` khi `event_time` NULL; `parsed/inferred` khi có giá trị. |
| `device_id` | UUID, — | FK tới `devices.id`, `RESTRICT`; NULL nếu chưa nhận diện được. |
| `event_type` | VARCHAR(100), — | Loại sự kiện nghiệp vụ đã xác định, có thể thiếu. |
| `correlation_scope` | VARCHAR(100), `NOT NULL`, `live` | Scope của event, phân biệt live/replay. |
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
| `category` | VARCHAR(50), `unknown` | Phân loại tổng quát. |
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
| `enabled` | BOOLEAN, `NOT NULL`, `false` | Revision đang bật cho nhóm mới. |
| `definition` | JSONB, `NOT NULL`, — | Tham số/metadata rule; CHECK là object. |
| `activated_at` | TIMESTAMPTZ, — | Mốc kích hoạt khi có. |
| `created_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc tạo revision. |

UNIQUE `(rule_key,version)` chống trùng revision; unique index `uq_rules_one_enabled_revision(rule_key) WHERE enabled` giới hạn một revision đang bật cho mỗi `rule_key`. `alerts` tham chiếu cặp key/version; `rule_group_states` tham chiếu `id`. DDL hiện chưa có trigger chặn UPDATE revision đã công bố; tính bất biến revision là quy tắc writer/owner rule phải thực hiện và kiểm chứng khi tích hợp.

### 5. `alerts` — snapshot sự cố

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `id` | UUID, PK, `gen_random_uuid()` | ID sự cố. |
| `incident_name` | VARCHAR(255), `NOT NULL`, — | Tên sự cố. |
| `rule_key` | VARCHAR(100), `NOT NULL`, — | Luật logic tạo kết luận. |
| `rule_version` | VARCHAR(100), — | Revision tương ứng; có thể NULL cho lịch sử chưa đối soát. |
| `hostname` | VARCHAR(255), `NOT NULL`, — | Host chính trong snapshot. |
| `root_cause_type` | VARCHAR(100), `NOT NULL`, — | Phân loại nguyên nhân gốc. |
| `root_cause_alert_id` | UUID, — | ID tham chiếu nguyên nhân nếu có; DDL hiện **không có FK** cho cột này. |
| `severity` | SMALLINT, `NOT NULL`, — | Mức 0–7. |
| `status` | VARCHAR(30), `NOT NULL`, `OPEN` | `OPEN`, `INVESTIGATING`, `RESOLVED`, `CLOSED`. |
| `first_seen` | TIMESTAMPTZ, `NOT NULL`, — | Lần xuất hiện đầu trong snapshot. |
| `last_seen` | TIMESTAMPTZ, `NOT NULL`, — | Lần xuất hiện cuối trong snapshot. |
| `event_count` | INTEGER, `NOT NULL`, `1` | Số event, CHECK ≥1. |
| `summary` | TEXT, — | Tóm tắt sự cố. |
| `evidence` | JSONB, `NOT NULL`, `{}` | Snapshot evidence bổ sung; DDL không áp CHECK object ở bảng này. |
| `evidence_review_required` | BOOLEAN, `NOT NULL`, `false` | Cờ cần rà khi correction làm thay đổi bằng chứng hiện hành. |
| `created_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc tạo. |
| `updated_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc cập nhật do writer quản lý. |

FK `(rule_key,rule_version) → rules(rule_key,version)` dùng `ON UPDATE/DELETE RESTRICT`; khi `rule_version=NULL`, FK tổ hợp không kiểm tra revision. Index `idx_incidents_status_last_seen`, `idx_incidents_host_last_seen`, `idx_incidents_severity` phục vụ tra cứu. DDL chưa cưỡng chế `first_seen <= last_seen`, `updated_at` tự tăng, hoặc trạng thái `CLOSED` bất biến; đó là điều kiện cần kiểm tra ở writer/lifecycle.

### 6. `alert_events` — liên kết bằng chứng alert–event

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `incident_id` | UUID, `NOT NULL`, — | FK tới `alerts.id`; đây là ID sự cố. |
| `alert_id` | UUID, `NOT NULL`, — | Tên lịch sử; thực tế là `events.id`. |
| `event_received_at` | TIMESTAMPTZ, `NOT NULL`, — | Phần thời gian của locator event. |
| `relation_type` | VARCHAR(50), `correlated` | Cách liên kết; có thể NULL vì DDL không ghi `NOT NULL`. |
| `matched_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc ghi nhận liên kết. |
| `evidence_active` | BOOLEAN, `NOT NULL`, `true` | Bằng chứng còn hiệu lực trong kết luận hiện hành. |
| `invalidated_at` | TIMESTAMPTZ, — | Mốc vô hiệu hóa sau correction. |
| `invalidation_reason` | TEXT, — | Lý do; bắt buộc không rỗng khi inactive. |

PK `(incident_id,alert_id,event_received_at)` chặn cùng locator event lặp trong một sự cố. FK `incident_id → alerts.id` và `(alert_id,event_received_at) → events(id,received_at)` đều `RESTRICT`. CHECK buộc evidence active không có mốc/lý do invalidation; inactive phải có cả hai. `idx_alert_events_current(incident_id,matched_at DESC) WHERE evidence_active` phục vụ màn hình hiện hành; `idx_alert_events_event_v2(alert_id,event_received_at)` phục vụ truy vết ngược. DDL cho phép một event tham gia nhiều sự cố.

### 7. `alert_state_history` — lịch sử trạng thái sự cố

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `id` | UUID, PK, `gen_random_uuid()` | ID hàng lịch sử. |
| `alert_id` | UUID, `NOT NULL`, — | FK `alerts.id` với `RESTRICT`. |
| `state_version` | BIGINT, `NOT NULL`, — | Phiên bản trạng thái, CHECK >0. |
| `effective_at` | TIMESTAMPTZ, `NOT NULL`, — | Mốc kết luận có hiệu lực. |
| `recorded_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc hệ thống ghi lịch sử. |
| `reason_code` | VARCHAR(100), `NOT NULL`, — | Lý do chuyển trạng thái. |
| `before_state` | JSONB, `NOT NULL`, — | Snapshot trước; CHECK là object. |
| `after_state` | JSONB, `NOT NULL`, — | Snapshot sau; CHECK là object. |
| `changed_event_locators` | JSONB, `NOT NULL`, `[]` | Các locator thay đổi; CHECK là array, không có FK vật lý trong JSONB. |

UNIQUE `(alert_id,state_version)` bảo đảm một phiên bản cho mỗi alert. `idx_alert_history_recorded(alert_id,recorded_at DESC)` phục vụ audit theo giờ ghi. Ý định thiết kế là append-only; DDL hiện chưa có trigger cấm UPDATE/DELETE nên writer/quyền DB phải bảo vệ quy tắc này.

### 8. `rule_group_states` — checkpoint của nhóm/rule

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `rule_id` | UUID, `NOT NULL`, — | FK tới revision `rules.id`, `RESTRICT`. |
| `correlation_scope` | VARCHAR(100), `NOT NULL`, — | Scope live/replay của state. |
| `group_values` | JSONB, `NOT NULL`, — | Các khóa nhóm; CHECK là object. |
| `state_schema_version` | INTEGER, `NOT NULL`, — | Phiên bản payload, CHECK >0. |
| `state_payload` | JSONB, `NOT NULL`, — | State khôi phục; CHECK là object. |
| `checkpoint_version` | BIGINT, `NOT NULL`, — | Phiên bản checkpoint, CHECK ≥0. |
| `last_event_id` | UUID, — | Phần ID của event cuối đã xử lý. |
| `last_event_received_at` | TIMESTAMPTZ, — | Phần thời gian của locator event cuối. |
| `next_check_at` | TIMESTAMPTZ, — | Mốc đánh giá timer kế tiếp. |
| `updated_at` | TIMESTAMPTZ, `NOT NULL`, `now()` | Mốc cập nhật checkpoint. |

PK `(rule_id,correlation_scope,group_values)` định danh nhóm của một revision/scope. CHECK buộc hai phần locator cuối cùng cùng NULL/cùng có; FK tổ hợp tới `events` dùng `RESTRICT`. `idx_rule_group_due(next_check_at) WHERE next_check_at IS NOT NULL` phục vụ scheduler. DDL không tự ngăn checkpoint version lùi; writer dùng transaction/compare-and-swap và lưu receipt để bảo đảm thứ tự.

### 9. `pipeline_runtime_status` — coverage và receipt runtime

| Cột | Kiểu / mặc định | Ý nghĩa và ràng buộc |
| --- | --- | --- |
| `component` | VARCHAR(100), `NOT NULL`, — | Tên writer/component. |
| `correlation_scope` | VARCHAR(100), `NOT NULL`, — | Scope của dòng trạng thái. |
| `owner_instance_id` | VARCHAR(100), — | Instance đang sở hữu nếu có. |
| `status` | VARCHAR(30), `NOT NULL`, — | Trạng thái runtime do component công bố; DDL chưa giới hạn tập giá trị. |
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

## Nâng cấp từ N42-16 và tương thích API

DB cũ có `events.event_timestamp` làm cột phân vùng và `events.raw_payload`. Migration tạo hypertable mới theo `received_at`, chuyển locator raw/evidence/checkpoint, đối soát số hàng và rollback nếu lỗi. Không tự coi `normalization_status=NULL` là `success`: fallback lịch sử chuyển `partial`, `time_status=unknown`, `event_time=NULL`, `correlation_status=skipped` nếu còn pending; hàng khác chưa phân loại làm migration dừng. Dấu vết parser cũ được giữ trong `raw_syslogs.processing_metadata.legacy_event`. Xem [hướng dẫn migration và ca lab](../docs/N42_STORAGE_V2.md).

Khi event cũ không có hàng raw, migration dựng raw creator để bảo toàn payload và gắn `ingest_source=unknown` cùng marker migration. CHECK chỉ chấp nhận marker đúng khi phép so sánh là `TRUE`; metadata `{}`, marker JSON `null` hoặc marker sai đều bị từ chối. Không gán kênh `api` nếu lịch sử không chứng minh điều đó. Hàng raw cũ đã có kênh được giữ nguyên.

API/parser hiện vẫn dùng DTO `event_timestamp`, `raw_payload`, `parse_status`, còn API ingest đang xác nhận vào queue RAM; chưa có writer/reader TimescaleDB trong repo. BE2 phải rà adapter để raw được commit trước, không lấy giờ nhận làm giờ nguồn, dùng locator tổ hợp và thử luồng API–DB–worker trên bản sao trước cutover. PR schema và CI xanh chưa chứng minh tương thích API. Contract projection vào engine 001 (trong workspace specs chung) vẫn là nguồn cho shape worker.

## Kiểm chứng và việc cần xác nhận

- DDL mới và upgrade cần chạy trên PostgreSQL 16 + TimescaleDB; SQL verify kiểm tra FK, nhiều-nhiều evidence, raw bất biến, correction, RESTRICT và rollback. Fixture nâng cấp kiểm tra fallback lịch sử không lọt hàng đợi worker; ca dữ liệu chưa phân loại phải dừng và giữ schema cũ.
- BE2 xác nhận contract N42-16/30/62, adapter/API và khóa ngoại trước tích hợp; QA kết luận theo bằng chứng chạy. Chính sách retention phải có quyết định riêng. Trạng thái Jira/PR là nguồn cho tiến độ, không suy từ tài liệu này.

