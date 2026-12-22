# Kế hoạch kỹ thuật: Tách quyền thay đổi thiết bị khỏi admin

**Branch**: `feature/admin-without-device-management`
**Date**: 2026-12-21
**Spec**: [spec.md](spec.md)
**Status**: Role mapping và tài liệu đã cập nhật; ba file test liên quan: 34 passed, 0 skipped

## Summary

Giữ role `admin`, bổ sung `alert.ack`/`alert.close` cho xử lý cảnh báo và loại `device.manage` khỏi role này. Giữ quyền đọc device registry cùng các quyền admin khác. Route middleware tiếp tục yêu cầu `device.manage` cho POST/PATCH/rotate, vì vậy user admin không thể thay đổi registry. Không thay DB schema, API payload, token thiết bị, cache hoặc ingest.

## Technical Context

- **Language/runtime**: Python 3.12, FastAPI.
- **Authorization source**: `app/security/local_auth.py` định nghĩa role-to-permission mapping; `app/security/http_policy.py` phân loại route.
- **Device routes**: `app/api/devices.py`: GET list/detail, POST create, PATCH update, POST rotate-token.
- **User/session routes**: `app/api/user_auth.py`, `app/api/users.py`; session local có CSRF và kiểm tra recent authentication cho thao tác nhạy cảm.
- **Device ingest**: `app/api/ingest.py` xác thực token thiết bị riêng, không dùng quyền user.
- **Data/schema**: Không thay đổi migration hoặc bảng database.
- **Test locations**: `tests/test_user_auth.py`, `tests/test_pr51_closure.py`.
- **Scope**: Chỉ repo backend; không sửa simulator hay UI test.

## Design

### Permission mapping

- Giữ `device.read` trong `ROLES["admin"]`.
- Bỏ `device.manage` khỏi `ROLES["admin"]`.
- Thêm `alert.ack` và `alert.close` vào `ROLES["admin"]`; giữ chúng trong `ROLES["operator"]`.
- Giữ `_permission()` map GET `/api/v1/devices...` sang `device.read`, phương thức ghi sang `device.manage`.
- Giữ fail-closed behavior: user thiếu quyền nhận 403 trước handler và không gọi registry store.
- Không thay đổi `require_admin_actor` cho prototype path hoặc device routes; local mode phải bị chặn bởi middleware trước khi route chạy. Mọi route path mới tiếp tục default-deny.

### Compatibility and behavior

- Role name `admin`, login/session, UI me response và user management không đổi. Admin được thêm quyền ACK/CLOSE; các role khác giữ nguyên.
- Admin vẫn cần đăng nhập mới đọc được thiết bị.
- Prototype admin behavior không thay đổi trong feature này; deployment configuration không phải scope.
- Device auth cho ingest không đổi.

### Một tài khoản admin duy nhất

`create_user`, `provision_user` và `set_user_roles` dùng chung khóa giao dịch PostgreSQL để kiểm tra role admin trước khi ghi. API tạo user/đổi role trả `409 ADMIN_ALREADY_EXISTS`; bootstrap báo lỗi. Dữ liệu cũ có nhiều admin không tự bị thu hồi. Không có thay đổi schema.

## Constitution / Project Principles Check

Không tìm thấy `.specify/memory/constitution.md` hoặc thư mục `.specify/` trong checkout. Đối chiếu với `AGENTS.md` và quy tắc dự án hiện có:

| Nguyên tắc | Cách đáp ứng |
|---|---|
| Giữ phạm vi ticket, không tự mở rộng | Chỉ đổi role mapping trong backend; không sửa simulator/UI test/deployment |
| Route mới mặc định từ chối | Giữ deny-by-default và policy theo permission cho mọi route |
| Không làm yếu bảo mật | Bỏ quyền device mutation khỏi admin; giữ kiểm tra session/CSRF/recent login hiện tại |
| Không tự đổi schema/hợp đồng chưa chốt | Không đổi DB schema, route payload hoặc ingest contract |
| Phân biệt kế hoạch với kết quả | Tài liệu đang ở trạng thái draft/plan; chưa nhận là đã triển khai |

**Gate**: Không thấy xung đột với nguyên tắc dự án đọc được. Constitution Spec Kit chính thức chưa có trong repo nên không thể đánh giá theo constitution đó.

### Validation

- Auth unit tests xác nhận `admin` có `device.read`, không có `device.manage`.
- Auth unit tests xác nhận `admin` có `alert.ack` và `alert.close`.
- Route tests xác nhận admin GET devices được phép, POST/PATCH/rotate bị 403; không có phiên vẫn 401.
- Các route quản trị user và giám sát giữ behavior cũ.
- Device ingest tests xác nhận session admin không thay thế device token.

## Project Structure

```text
specs/005-admin-device-permission-separation/
├── spec.md
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── tasks.md
├── contracts/
│   └── device-authorization.md
└── checklists/
    └── requirements.md
```

## Risks

- Các caller nội bộ có thể đang dựa vào admin để tạo/sửa device registry. Việc từ chối là chủ đích theo yêu cầu; caller đó sẽ cần permission cấp riêng nếu có nhu cầu thực tế.
- Chế độ `prototype` không đi qua local RBAC; thay đổi này không biến prototype thành xác thực đầy đủ.
- Nếu API thiết bị có route mới sau này, route policy phải mặc định từ chối cho tới khi phân loại permission rõ ràng.

## As-built status

- `ROLES["admin"]` hiện có `alert.ack` và `alert.close`, giữ `device.read`, và không còn `device.manage`.
- `app/security/http_policy.py` vẫn yêu cầu `device.manage` cho POST/PATCH/rotate-token; do đó user admin bị middleware từ chối trong local mode trước khi route handler chạy.
- Ingest vẫn dùng device token; không sửa schema hoặc cấu hình deployment.
- Test liên quan chạy bằng `.venv-test`: `tests/test_user_auth.py`, `tests/test_pr51_closure.py`, `tests/test_device_auth_channels.py` — 34 passed, 0 skipped trên container TimescaleDB riêng với `N42_TEST_DB_DSN`. Báo cáo: `N42-CICD/single-admin-tests.xml`.

## Gates

- Không có thay đổi schema, deployment, contract payload hoặc module ngoài backend.
- Cả test route/RBAC và các test PostgreSQL trong ba file liên quan đã qua; có hai cảnh báo deprecation từ dependency.
- Cần cập nhật as-built docs sau khi implementation hoàn tất; không ghi nhận role mới là đã có trước khi code thay đổi.
