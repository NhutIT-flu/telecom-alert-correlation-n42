# Data model: Ranh giới đầu vào tương quan

Không tạo bảng mới cho feature 001 ở prototype. Đây là mapping và validation của các entity đã có; schema DB được trình bày ở [thiết kế database](../storage-database-design.md), hợp đồng lưu trữ ở [nhóm dữ liệu](../external-interfaces/storage.md), lifecycle ở [nhóm vòng đời](../external-interfaces/lifecycle.md), checkpoint/receipt ở [002](../002-rule-engine/engine-design.md).

| Entity | Thuộc tính dùng ở ranh giới | Quan hệ / chủ sở hữu |
|---|---|---|
| `raw_syslogs` (ngoài module rule) | raw_id UUID, `(event_id,event_received_at)` NULL hoặc FK, raw_message/raw_bytes, parse_status gồm reused, parse_error, received_at, ingest_source, correlation_scope, ingest_metadata | Nhiều raw xác nhận trùng có thể cùng trỏ một event; nhóm tiếp nhận/chuẩn hóa và dữ liệu sở hữu, rule không truy vấn. |
| `events` | id UUID, normalization_status success/partial, correlation_status, event_type, device_id, event_time/time_status/received_at, correlation_scope, attributes, source_metadata, correlation_details | TimescaleDB phân vùng theo received_at, PK `(id,received_at)`; worker xét event ID trong registry snapshot mà không join raw. |
| `rules` | id, rule_key, version, handler_key/revision, definition, is_enabled, activated_at | Metadata `supported_event_types`, `required_fields`, `required_group_fields` do 002 kiểm tra; chỉ LinkFlap là rule nghiệp vụ đợt đầu |
| `rule_group_states` | rule_id, scope, group_values, state_schema_version, state_payload, checkpoint_version, `(last_event_id,last_event_received_at)`, next_check_at | State theo revision/scope/group; locator cuối là FK tổ hợp, không là kho guard cho device/scope chưa biết group |
| `pipeline_runtime_status` | component, scope, instance_id, heartbeat_at, coverage_started_at, details.inflight | Health và work receipt; không thay diagnostic từng event |
| `alerts`, `alert_events`, `alert_state_history` | Cảnh báo, bằng chứng, audit | nhóm vòng đời và engine 002 sở hữu ghi theo kết luận handler; 001 không ghi trực tiếp |

## Bản chiếu sự kiện

`NormalizedEvent` là object có kiểu trong worker, chiếu từ `events` đã lưu. Xem [bảng trường và schema theo loại](contracts/normalized-event.md#projection-có-kiểu).

## Diagnostic và guard

`events.correlation_details` là JSONB có schema/version, không là kho raw hoặc state thuật toán. Đề xuất shape cấp cao:

```json
{
  "contract_version": 1,
  "registry_rule_ids": ["rule-revision-id"],
  "rule_dispositions": [
    {"rule_id": "rule-revision-id", "kind": "INVALID_FOR_RULE", "reason_code": "MISSING_GROUP_FIELD"}
  ],
  "guards": [
    {"rule_id": "rule-revision-id", "scope_kind": "device", "scope_key": "device-id", "reason_code": "MISSING_GROUP_FIELD", "raised_at": "2026-11-25T00:00:00Z", "released_at": null}
  ]
}
```

Giá trị ID trong ví dụ là nhãn minh họa, không tuyên bố UUID hợp lệ. Thao tác release giữ lý do và mốc audit; không xóa entry cũ. Giới hạn bytes/entry và index cần được đo, không giả rằng JSONB tìm guard nhanh. Nếu một event có nhiều rule ứng viên, disposition phải gắn rule_id cụ thể; rule không đăng ký event_type không cần được ghi thành hàng loạt NOT_APPLICABLE.

**Điều kiện bất biến:** `processed` chỉ khi mọi candidate có disposition cuối, guard cần thiết đã lưu và result/checkpoint/evidence đã commit. Guard còn mở vẫn chặn timer liên quan dù event đã `processed`. Với bản tin thiếu trường, phương án khôi phục căn cứ và gỡ guard theo nhóm thuộc [phạm vi sau prototype](contracts/input-disposition.md#xử-lý-sau-prototype).

## State transitions của event

| Trạng thái hiện tại | Điều kiện | Trạng thái sau |
|---|---|---|
| upstream chưa an toàn | Coverage/backlog chưa chứng minh đủ event trước deadline | Chặn kết luận timer; nhóm tiếp nhận/chuẩn hóa cập nhật tín hiệu khi an toàn |
| correlation pending | success/partial, live hoặc replay chủ động, chưa đủ chốt | pending; chưa đánh giá |
| correlation pending | candidate xét xong và transaction kết quả commit | processed; diagnostic/guard có thể còn |
| correlation pending | search-only lịch sử hoặc không thể áp dụng theo chính sách | skipped kèm lý do |
| correlation pending | Lỗi handler/schema hoặc retry cạn | failed nếu DB ghi được; dừng worker |
| correlation failed | Khôi phục quản trị có quyền và audit | pending, giữ raw/ID/snapshot retry |

Không có trạng thái `processing` lưu dài hạn. Receipt trong `pipeline_runtime_status.details.inflight` giữ đúng các locator `(event_id,received_at)` chưa commit; health writer khóa hàng và không ghi đè receipt. `event_time`, raw, ID và `received_at` không đổi để hợp thức lại thứ tự. Closed alert không bị sửa bởi correction.

## Validation cần đo

- Query guard theo group/device/source/scope trước timer, kể cả event processed và parse-pending/failed. Nếu đường JSONB không đạt tải prototype, thiết kế bảng guard riêng ở revision sau và migration rõ.
- Serialize/restore state, schema version và registry snapshot qua restart; không khởi tạo rỗng khi checkpoint lỗi.
- Chỉ số từ `correlation_details`: số disposition theo mã lý do, guard mở, tuổi guard, tuổi pending; cùng health/backlog nhưng không lẫn thành syslog.
