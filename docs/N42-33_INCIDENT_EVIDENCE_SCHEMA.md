# N42-33 — Dữ liệu sự cố và liên kết bằng chứng

> Tài liệu lịch sử cho migration 30/11. Thiết kế đích và migration mới ngày 01/12 ở [N42_STORAGE_V2.md](N42_STORAGE_V2.md); locator `(id,event_timestamp)` và `ON DELETE CASCADE` bên dưới không còn là schema đích.

Ngày thiết kế: 2026-11-30. Trạng thái: migration đã chạy trên TimescaleDB lab ngày 01/12/2026; chờ BE2/TL xác nhận contract trước tích hợp.

## Baseline và quyết định phạm vi

`events` là hypertable với khóa `(id UUID, event_timestamp TIMESTAMPTZ)`. `alerts.id` là UUID; `alert_events` nối `incident_id` với đúng locator sự kiện `(alert_id, event_timestamp)`. Đây là schema hiện có của N42-16 đã được chủ task xác nhận tên bảng. Đề xuất `events.id BIGINT` trong `specs/` chưa được duyệt để thay thế UUID/khóa tổ hợp. Vì vậy migration này không đổi định danh sự kiện hoặc tên cột hiện hành.

Migration [20261130_n42_33_incident_evidence.sql](../docker/migrations/20261130_n42_33_incident_evidence.sql) tạo `rules` với `id UUID`, khóa duy nhất `(rule_key, version)`, handler/revision, definition và severity; rồi bổ sung `alerts.rule_version` và FK `(rule_key, rule_version)` đến revision đó. Dữ liệu incident cũ có `rule_version=NULL` cần đối soát trước khi có thể bắt buộc NOT NULL. M5 chịu trách nhiệm validate/publish và bảo đảm revision bất biến. `rule_group_states` là checkpoint của engine, được bổ sung bởi [migration storage chung](../docker/migrations/20261130_n42_storage_contract.sql).

Migration còn bổ sung `alerts.evidence_review_required` và `alert_events.evidence_active`/`invalidated_at`. Một liên kết mất hiệu lực vẫn tồn tại để truy vết. `CHECK` yêu cầu cặp trạng thái/thời gian nhất quán. PK `(incident_id, alert_id, event_timestamp)` ngăn trùng; FK tổ hợp đến `events` ngăn locator không tồn tại và ngăn xóa sự kiện còn được tham chiếu. Cùng một sự kiện có thể thuộc nhiều sự cố khác nhau. Index có điều kiện hỗ trợ đọc bằng chứng hiện hành.

Không bật retention tự động. FK `ON DELETE RESTRICT` của sự kiện giữ bằng chứng khi xóa sự kiện bằng `DELETE`; việc drop chunk/retention của TimescaleDB cần kiểm tra riêng trước khi phê duyệt. FK incident hiện là `ON DELETE CASCADE` theo N42-16 và migration không thay đổi chính sách đó. Lifecycle không được xóa sự cố cần giữ bằng chứng khi chưa có quyết định lưu trữ/audit. `event_count` hiện là số lượng đã ghi theo schema N42-16, không được suy là số bằng chứng hiện hành sau correction; truy vấn phải đếm `evidence_active`.

## Áp dụng và kiểm chứng

Trên DB lab đã có N42-16, sao lưu trước khi chạy. Lệnh chạy:

```sh
psql -X -v ON_ERROR_STOP=1 -d n42 -f docker/migrations/20261130_n42_33_incident_evidence.sql
psql -X -v ON_ERROR_STOP=1 -d n42 -f docker/migrations/20261130_n42_33_verify.sql
```

Migration có thể chạy lại: cột, constraint và index được kiểm tra trước khi thêm. Script verify tạo dữ liệu giả lập trong giao dịch rồi `ROLLBACK`; khi thành công `psql` trả exit 0. Các ca gồm một sự cố có nhiều sự kiện, một sự kiện trong nhiều sự cố, liên kết trùng, locator không tồn tại, trạng thái bằng chứng sai, xóa sự kiện đang tham chiếu và rollback ghi dở. Chạy bằng PostgreSQL/TimescaleDB thực tế, không dùng SQLite làm bằng chứng tương đương phân vùng.

Ví dụ đọc bằng chứng hiện hành:

```sql
SELECT a.id AS incident_id, a.rule_key, a.rule_version,
       e.id AS event_id, e.event_timestamp, e.message
FROM alerts AS a
JOIN alert_events AS ae ON ae.incident_id = a.id AND ae.evidence_active
JOIN events AS e ON e.id = ae.alert_id
                   AND e.event_timestamp = ae.event_timestamp
WHERE a.id = :incident_id
ORDER BY e.event_timestamp, e.id;
```

Ví dụ ghi phải nằm trong cùng transaction với kết quả rule/checkpoint. Sau khi có event thật:

```sql
BEGIN;
INSERT INTO rules (rule_key, version, name, definition)
VALUES ('link_flap', 'v1', 'Link flap', '{}'::jsonb);
INSERT INTO alerts (incident_name, rule_key, rule_version, hostname,
                    root_cause_type, severity, first_seen, last_seen)
VALUES ('Link flap lab', 'link_flap', 'v1', 'lab-router',
        'LINK_FLAP', 4, :event_timestamp, :event_timestamp)
RETURNING id;
-- Dùng id vừa trả về làm :incident_id; :event_id/:event_timestamp là locator có thật.
INSERT INTO alert_events (incident_id, alert_id, event_timestamp)
VALUES (:incident_id, :event_id, :event_timestamp);
COMMIT;
```

## Đối chiếu và việc còn mở

- FR-09/10, AC-04/05, TC-DB-004, TC-INT-002: migration và SQL verify mới kiểm tra dữ liệu; chưa chứng minh pipeline, lifecycle, API hoặc QA tích hợp.
- BE2 xác nhận locator UUID/timestamp, FK với hypertable và cách triển khai trên DB dùng chung. TL/Lifecycle xác nhận retention, hành vi xóa incident và representation lịch sử/correction trước tích hợp.
- M5 xác nhận tên bảng/contract revision, shape `params`, cơ chế publish bất biến và đối soát `rule_version` cho incident cũ; không coi bảng này là implementation hoàn chỉnh của M5.
- Kết quả TimescaleDB lab và expected/actual được lưu tại [bằng chứng N42-33 ngày 01/12/2026](evidence/N42-33/lab-20261201/README.md). Chưa có xác nhận BE2 hoặc kết luận QA.
