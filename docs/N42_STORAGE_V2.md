# N42 storage v2 — TimescaleDB và UUID

Thiết kế nguồn: [`specs/external-interfaces/storage.md`](../../specs/external-interfaces/storage.md), quyết định ngày 01/12/2026. Tài liệu N42-16 và N42-33 ngày 30/11 là lịch sử của schema trước chuyển đổi.

## Schema đích

- Chín bảng logic giữ nguyên. `events` là hypertable phân vùng `received_at TIMESTAMPTZ NOT NULL`, khóa `(id UUID, received_at)`; `event_time` là giờ nguồn có thể NULL.
- `raw_syslogs` lưu nội dung gốc; trigger chặn sửa raw, giờ nhận, nguồn và metadata tiếp nhận sau commit. `processing_metadata` lưu căn cứ xử lý có thể cập nhật. `events` không còn `raw_payload`, `event_timestamp`, `parse_status` hay `timestamp_inferred`. Raw được commit trước, sau chuẩn hóa được gắn bằng `(event_id,event_received_at)`.
- `alert_events` và `rule_group_states` dùng locator event tổ hợp. FK từ alert tới evidence là `RESTRICT`; correction cần `invalidation_reason` cùng `invalidated_at`. Runtime có `row_version` để hỗ trợ cập nhật có kiểm soát; writer vẫn phải khóa hàng/kiểm tra phiên bản trong transaction.
- Chưa bật retention hoặc compression. Dọn chunk chỉ sau khi có chính sách lưu trữ và thử trên bản sao với tất cả tham chiếu.

## Triển khai

Bootstrap volume mới chạy `docker/init-db.sql` và tạo trực tiếp schema v2 bằng [`20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql). Các migration 20261130 chỉ phục vụ DB cũ; không chạy chúng trên schema v2.

DB đã có dữ liệu: dừng producer/worker, sao lưu và thử restore, chạy hai migration 20261130 nếu chưa áp, rồi chạy:

```sh
psql -X -v ON_ERROR_STOP=1 -d n42 -f docker/migrations/20261201_n42_storage_v2.sql
psql -X -v ON_ERROR_STOP=1 -d n42 -f docker/migrations/20261201_n42_storage_v2_verify.sql
```

Migration khóa các bảng liên quan, kiểm tra locator và job retention, dựng hypertable mới, chuyển raw/evidence/checkpoint, đối chiếu số event rồi mới xóa hypertable cũ trong cùng transaction. Event cũ thiếu raw creator được tạo raw từ `events.raw_payload` với dấu vết migration. Dữ liệu `event_time` chỉ giữ khi có căn cứ; fallback cũ chuyển thành `unknown/NULL`. Correction cũ thiếu lý do nhận mã `LEGACY_CORRECTION_REASON_UNKNOWN` để không giả lập nguyên nhân.

Migration dừng nếu có receipt đang xử lý, history chứa locator JSONB, hoặc checkpoint/diagnostic JSONB chứa tham chiếu `event_id` chưa thể chuyển tự động. Cần giải quyết các hàng đó bằng migration dữ liệu riêng trước khi chạy lại. Rollback của transaction SQL tự phục hồi schema cũ nếu lỗi; sau commit phải restore backup nếu cần quay lại, không dùng hai migration 20261130 để downgrade.

## Ví dụ ghi và đọc bằng chứng

Ví dụ dùng UUID và thời điểm giả lập. Raw đã commit trước; bước chuẩn hóa tạo event và gắn raw trong cùng transaction. Rule revision phải tồn tại trước khi tạo alert.

```sql
INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source)
VALUES ('00000000-0000-4000-8000-000000000501','<syslog lab>',
        '2050-01-01T00:00:01Z','udp');

BEGIN;
INSERT INTO events(id,received_at,event_time,time_status,normalization_status,
                   event_type,hostname,message)
VALUES ('00000000-0000-4000-8000-000000000502','2050-01-01T00:00:01Z',
        '2050-01-01T00:00:00Z','parsed','success','interface_state_change',
        'lab-router','interface down');
UPDATE raw_syslogs SET parse_status='success',
       event_id='00000000-0000-4000-8000-000000000502',
       event_received_at='2050-01-01T00:00:01Z'
WHERE raw_id='00000000-0000-4000-8000-000000000501' AND parse_status='pending';
COMMIT;

-- Sau khi revision rule và alert tương ứng đã được tạo:
INSERT INTO alert_events(incident_id,alert_id,event_received_at)
VALUES (:alert_id,'00000000-0000-4000-8000-000000000502','2050-01-01T00:00:01Z');

SELECT a.id, ae.alert_id AS event_id, ae.event_received_at,
       e.event_time, ae.evidence_active, ae.invalidation_reason
FROM alerts a
JOIN alert_events ae ON ae.incident_id=a.id
JOIN events e ON e.id=ae.alert_id AND e.received_at=ae.event_received_at
WHERE a.id=:alert_id
ORDER BY ae.matched_at,ae.alert_id;
```

`evidence_active=true` lọc bằng chứng hiện hành; bỏ điều kiện đó khi đọc audit. Không dùng `event_time` làm locator vật lý.

## Bằng chứng lab

Kiểm chứng ngày 01/12/2026 trên PostgreSQL 16.15 / TimescaleDB 2.31.0, container `n42-33-schema-lab`, database lab cô lập:

- Bootstrap sạch tạo trực tiếp schema v2; bài [`20261201_n42_storage_v2_verify.sql`](../docker/migrations/20261201_n42_storage_v2_verify.sql) trả `BEGIN`, `DO`, `ROLLBACK`.
- Nâng cấp dữ liệu giả từ [`20261201_n42_storage_v2_legacy_fixture.sql`](../docker/migrations/20261201_n42_storage_v2_legacy_fixture.sql) giữ 2 event, 1 evidence, 1 checkpoint; raw tăng từ 2 lên 3 vì event cũ thứ hai thiếu raw creator. Bài verify sau nâng cấp cũng qua.
- Chưa thử DB dùng chung, tải lớn, tích hợp producer/API/worker hay xóa chunk. Test SQLite N42-16 trong `tests/test_database_schema.py` là kiểm thử lịch sử của schema cũ, không xác nhận TimescaleDB v2.

### Rà đầu ra N42-33 sau bootstrap trực tiếp

Ngày 01/12/2026, container lab cô lập `n42-33-v2-review-lab` chạy image TimescaleDB trong Compose, không mở cổng và không dùng volume ứng dụng. `docker/init-db.sql` trả exit 0; `20261201_n42_storage_v2_verify.sql` trả exit 0 với `BEGIN`, `DO`, `ROLLBACK`. Bộ verify dùng dữ liệu giả, kiểm tra raw-first, raw bất biến, một raw creator/event, raw reused, locator FK đúng/sai, một alert nhiều event, một event thuộc hai alert, liên kết trùng, correction thiếu lý do, xóa alert/event đang có bằng chứng và rollback ghi dở.

Đọc riêng DB ứng dụng `n42-db` cùng ngày: hypertable `events` phân vùng `received_at`, có `raw_syslogs.event_received_at`; `events`, `raw_syslogs`, `alert_events` đều có 0 hàng và không có retention/compression job. Đây là kiểm tra schema hiện tại, không là bằng chứng đã nâng cấp dữ liệu thật hoặc đã tích hợp producer/worker.

Chưa có commit/PR cho thay đổi v2 trong working tree, xác nhận rà cùng BE2, kết luận QA hoặc phê duyệt chính sách thời hạn lưu/xóa. Không ghi N42-33 là Done cho đến khi các bằng chứng bàn giao này được bổ sung.
