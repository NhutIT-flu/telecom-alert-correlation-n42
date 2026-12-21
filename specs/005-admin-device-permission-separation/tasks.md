# Danh sách công việc: Tách quyền thay đổi thiết bị khỏi admin

**Input**: [spec.md](spec.md), [plan.md](plan.md)
**Trạng thái**: Code và tài liệu đã cập nhật; test liên quan đã chạy với PostgreSQL riêng (31 passed, 0 skipped)

## Phase 1: Setup

Không cần khởi tạo cấu trúc hoặc dependency mới; backend và test suite hiện có.

## Phase 2: Foundational — ánh xạ quyền

- [x] T001 Bỏ `device.manage` và thêm `alert.ack`/`alert.close` trong `ROLES["admin"]`, giữ `device.read` và các quyền còn lại trong `app/security/local_auth.py`.

## Phase 3: Quyền giám sát admin (US1, P1)

**Independent test**: Admin tiếp tục có quyền giám sát, user management và đọc metadata thiết bị.

- [x] T002 [US1] Xác nhận route policy của GET device list/detail vẫn yêu cầu `device.read` trong `app/security/http_policy.py`.

## Phase 4: Chặn thay đổi thiết bị (US2, P1)

**Independent test**: Admin chỉ có role admin nhận 403 với mọi route ghi thiết bị và không tạo side effect.

- [x] T003 [US2] Xác nhận POST create, PATCH update và POST rotate-token tiếp tục yêu cầu `device.manage` trong `app/security/http_policy.py`.
- [x] T004 [US2] Xác nhận middleware từ chối request thiếu permission trước khi handler gọi registry store trong `app/security/http_policy.py` và `app/api/devices.py`.

## Phase 5: Giữ ranh giới ingest (US3, P1)

**Independent test**: User session không xác thực REST ingest thay cho token thiết bị.

- [x] T005 [US3] Giữ xác thực device token độc lập với user session trong `app/api/ingest.py`.
- [x] T006 [US3] Giữ kiểm tra trạng thái thiết bị và channel API theo registry trong `app/api/ingest.py`.

## Phase 6: Hoàn thiện tài liệu

- [x] T007 [P] Cập nhật bảng role và route trong `docs/USER_AUTHENTICATION_AUTHORIZATION_DESIGN.md` để phản ánh admin không có quyền thay đổi thiết bị.
- [x] T008 [P] Cập nhật hướng dẫn vận hành liên quan trong `docs/USER_AUTH_OPERATIONS.md`; bỏ mô tả gây hiểu rằng role admin giám sát được phép rotate token.
- [x] T009 Đồng bộ trạng thái spec/plan/tasks với kết quả triển khai trong `specs/005-admin-device-permission-separation/`.

## Phase 7: Kiểm tra theo yêu cầu người dùng

- [x] T010 [US1] Thêm regression test xác nhận admin có ACK/CLOSE và device.read nhưng không có device.manage, đồng thời kiểm tra GET device list cho phép và POST/PATCH/rotate-token bị từ chối trong `tests/test_user_auth.py`.
- [x] T011 Chạy `pytest tests/test_user_auth.py tests/test_pr51_closure.py tests/test_device_auth_channels.py -q -rs --junitxml=N42-CICD/admin-device-permissions-tests.xml` với `N42_TEST_DB_DSN` trỏ tới container DB test riêng; 31 passed, 0 skipped, 2 warnings.

## Bổ sung: Một tài khoản admin duy nhất

- [x] T012 Chặn admin thứ hai trong bootstrap/provision/change-role bằng khóa giao dịch chung tại `app/security/local_auth.py`.
- [x] T013 Trả `409 ADMIN_ALREADY_EXISTS` qua `app/api/users.py` và thông báo dễ hiểu qua `app/security/bootstrap_user.py`.
- [x] T014 Kiểm tra ba đường cấp admin, tạo đồng thời, giữ admin hiện tại và bảo vệ admin cuối cùng trong `tests/test_user_auth.py`.
- [x] T015 Chạy lại ba file test liên quan với PostgreSQL riêng: 34 passed, 0 skipped; báo cáo `N42-CICD/single-admin-tests.xml`.

Quy tắc cấp admin được thực thi ở tầng ứng dụng; không thêm schema/migration hoặc tự xử lý các tài khoản admin dư trong DB cũ.

## Dependencies

- T001 trước T002–T004.
- T005–T006 xác nhận ranh giới ingest, không phụ thuộc thay đổi role mapping.
- T007–T009 sau khi implementation hoàn tất.
- T010 sau T001–T004; T011 sau T010.

```mermaid
flowchart TD
    T001[Foundational: role mapping] --> T002[US1: giữ quyền đọc]
    T001 --> T003[US2: policy route ghi]
    T003 --> T004[US2: chặn trước side effect]
    T005[US3: token thiết bị độc lập] --> T006[US3: trạng thái và channel]
    T002 --> T007[Docs: design]
    T004 --> T007
    T006 --> T007
    T002 --> T008[Docs: operations]
    T004 --> T008
    T006 --> T008
    T007 --> T009[Đồng bộ trạng thái]
    T008 --> T009
    T001 --> T010[Regression test]
    T004 --> T010
    T010 --> T011[Chạy test liên quan]
```

## Parallel opportunities

- T005 và T006 nằm cùng file, nên làm tuần tự để tránh chồng lấn.
- Sau khi code và xác minh xong, T007 và T008 có thể làm song song vì sửa hai tài liệu khác nhau.
- T002 và T003 có thể rà soát song song sau T001; không sửa cùng file nguồn nếu một task chỉ xác nhận policy hiện có.

## Implementation strategy

MVP là US1 + US2: giữ admin cho giám sát, chặn mutation của device registry. US3 xác nhận không ảnh hưởng ingest. Không thay schema hoặc deployment.
