# N42 storage v2 — TimescaleDB và UUID

Thiết kế nguồn: [từ điển database trong specs](../specs/storage-database-design.md), quyết định ngày 01/12/2026. Tài liệu N42-16 và N42-33 ngày 30/11 là lịch sử của schema trước chuyển đổi.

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

**Bảo vệ dữ liệu lịch sử:** Hàng cũ có `parse_status=fallback` được giữ để tra cứu nhưng chuyển thành `normalization_status=partial`, `time_status=unknown`, `event_time=NULL`; nếu còn `correlation_status=pending` thì chuyển `skipped` và ghi `correlation_details.migration_skip_reason=LEGACY_FALLBACK_UNVERIFIED`. Raw creator của hàng này cũng là `partial`, kể cả khi DDL cũ từng ghi `success`. Đây là cách ly dữ liệu lịch sử chưa đủ căn cứ khỏi worker, không phải kết luận parser mới đã chuẩn hóa thành công. Hàng khác có `normalization_status=NULL` làm migration dừng để BE2/owner dữ liệu phân loại bằng bằng chứng; không dùng mặc định `success`. Sau khi đối soát, nếu cần xử lý lại thì tạo luồng replay riêng theo contract, không tự đổi hàng lịch sử thành `pending` trong scope live.

Migration giữ `parse_status`, `parse_error`, `timestamp_inferred`, `schema_version` và `event_timestamp` cũ trong `raw_syslogs.processing_metadata.legacy_event`. Cột `raw_syslogs.parse_error` của creator tạo từ event cũ cũng giữ mã lỗi gốc. Adapter API có thể đọc nguồn truy vết này; không đặt lại các cột tương thích vào hypertable `events`.

Raw được dựng từ event cũ **không có hàng raw gốc** nhận `ingest_source=unknown` và `source_metadata.migration=n42-storage-v2`; migration không suy ra `api`, `udp` hay `file`. Ràng buộc DB chỉ cho `unknown` với dấu vết migration này. Raw đã tồn tại giữ nguyên `ingest_source` thật. `unknown` không phải giá trị hợp lệ cho writer tiếp nhận mới.

Điều kiện CHECK dùng `IS TRUE` để marker vắng mặt hoặc JSON `null` không lọt qua quy tắc ba giá trị SQL. [`20261201_n42_storage_v2_source_verify.sql`](../docker/migrations/20261201_n42_storage_v2_source_verify.sql) thử cả schema tạo mới và nâng cấp: từ chối `{}`, `{"migration":null}` và marker sai; chấp nhận marker đúng.

Migration dừng nếu có receipt đang xử lý, history chứa locator JSONB, hoặc checkpoint/diagnostic JSONB chứa tham chiếu `event_id` chưa thể chuyển tự động. Cần giải quyết các hàng đó bằng migration dữ liệu riêng trước khi chạy lại. Rollback của transaction SQL tự phục hồi schema cũ nếu lỗi; sau commit phải restore backup nếu cần quay lại, không dùng hai migration 20261130 để downgrade.

### Tương thích API và điều kiện cutover

`app/api/ingest.py` hiện chỉ trả kết quả đưa vào queue RAM; `app/store` chưa có writer hoặc API đọc TimescaleDB. Vì vậy CI HTTP hiện tại không chứng minh producer đã ghi raw trước hoặc API đọc được schema v2. `app/models/alert_event.py` vẫn là DTO parser v1 với `event_timestamp`, `raw_payload`, `parse_status`; không ghi trực tiếp object đó vào `events` v2 và không dùng `event_timestamp` làm locator mới.

Trước khi chuyển DB dùng chung, BE2 cần xác nhận và kiểm thử adapter theo bảng sau cùng BE1/API và worker:

| Dữ liệu/luồng cũ | Contract lưu trữ v2 | Kiểm tra cutover |
| --- | --- | --- |
| `raw_payload`, nguồn, giờ nhận | Commit vào `raw_syslogs` trước chuẩn hóa, giữ `raw_id` riêng mỗi lượt | HTTP 201 hiện chỉ xác nhận vào RAM; không công bố là đã lưu DB |
| `event_timestamp`/`timestamp_inferred` | `events.event_time` và `time_status` chỉ khi có căn cứ nguồn; `received_at` là partition/locator | Fallback không lấy giờ nhận làm giờ nguồn |
| `parse_status=parsed/fallback` | Raw `success/partial/failed/reused`; event `success/partial` khi tạo mới | Parser fallback/thiếu field không được giả thành `success` |
| ID và FK event | `(events.id,events.received_at)` | Đọc alert/evidence/checkpoint và API mới join đủ hai cột |

Chỉ cutover sau khi test luồng ingest → raw → event → API/worker trên bản sao DB, kiểm tra DTO đọc và rollback cùng BE2. `docker/init-db.sql` dùng v2 cho volume **mới**; volume cũ không tự chạy lại script này. Không suy ra đã có tích hợp API/worker chỉ từ kiểm thử DDL.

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
- Nâng cấp dữ liệu giả ban đầu giữ 2 event, 1 evidence, 1 checkpoint; raw tăng từ 2 lên 3 vì event cũ thứ hai thiếu raw creator. Bài verify sau nâng cấp cũng qua.
- Chưa thử DB dùng chung, tải lớn, tích hợp producer/API/worker hay xóa chunk. Test SQLite trong `tests/test_database_schema.py` chỉ kiểm tra các ràng buộc quan hệ có thể mô phỏng; SQL verify trên TimescaleDB là bằng chứng cho DDL thật.

### Rà đầu ra N42-33 sau bootstrap trực tiếp

Ngày 01/12/2026, container lab cô lập `n42-33-v2-review-lab` chạy image TimescaleDB trong Compose, không mở cổng và không dùng volume ứng dụng. `docker/init-db.sql` trả exit 0; `20261201_n42_storage_v2_verify.sql` trả exit 0 với `BEGIN`, `DO`, `ROLLBACK`. Bộ verify dùng dữ liệu giả, kiểm tra raw-first, raw bất biến, một raw creator/event, raw reused, locator FK đúng/sai, một alert nhiều event, một event thuộc hai alert, liên kết trùng, correction thiếu lý do, xóa alert/event đang có bằng chứng và rollback ghi dở.

Đọc riêng DB ứng dụng `n42-db` cùng ngày: hypertable `events` phân vùng `received_at`, có `raw_syslogs.event_received_at`; `events`, `raw_syslogs`, `alert_events` đều có 0 hàng và không có retention/compression job. Đây là kiểm tra schema hiện tại, không là bằng chứng đã nâng cấp dữ liệu thật hoặc đã tích hợp producer/worker.

PR #28 đã mở trên branch `feature/N42-33-incidents-schema`; CI của commit `008c2c8` xanh. Vòng review tiếp theo bổ sung thử nâng cấp 4 event giả, gồm 2 fallback lịch sử, trên DB lab riêng cùng [`20261201_n42_storage_v2_upgrade_verify.sql`](../docker/migrations/20261201_n42_storage_v2_upgrade_verify.sql): giữ 4 event, 1 evidence, 1 checkpoint; 2 fallback thành `partial/skipped/unknown`, không lọt hàng đợi worker. Cần BE2 xác nhận adapter và khóa ngoại, QA kết luận, thử tích hợp producer/worker và duyệt thời hạn giữ/xóa trước khi coi task Done.
