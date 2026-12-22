# Quickstart xác minh quyền admin và thiết bị

## Mục tiêu

Xác nhận role `admin` giữ quyền giám sát và đọc thiết bị, nhưng không sửa device registry; xác nhận user session không được dùng làm device token.

## Prerequisites

- Backend local auth và database test đã được cấu hình theo hướng dẫn dự án.
- Có user role `admin` và phiên đăng nhập hợp lệ.
- Device registry test có thể dùng trong test suite; không dùng thiết bị production.

## Scenarios

1. Đăng nhập bằng user admin; đọc event/alert/statistics, xem raw theo quyền admin và `GET /api/v1/devices` thành công theo cấu hình route.
2. Gọi ACK/CLOSE alert với phiên admin, Origin và CSRF hợp lệ; thao tác được phép theo expected version.
3. Gọi `POST /api/v1/devices`, `PATCH /api/v1/devices/{id}` và `POST /api/v1/devices/{id}/rotate-token` bằng phiên admin; nhận 403.
4. Xác nhận sau mỗi request bị từ chối, device row, token prefix/hash và registry cache không đổi.
5. Gọi các route thiết bị trên không có phiên; nhận 401.
6. Gọi ingest bằng user cookie nhưng không có device token; không được xác thực như thiết bị.
7. Chạy các kiểm tra liên quan trong `tests/test_user_auth.py` và `tests/test_pr51_closure.py`; lưu kết quả theo quy trình CI hiện hành.
8. Trên DB test riêng, tạo admin đầu tiên, thử tạo admin thứ hai qua bootstrap/API/đổi role và thử hai lần bootstrap đồng thời; xác nhận chỉ một admin tồn tại, API trả `409 ADMIN_ALREADY_EXISTS` và admin cuối cùng không thể bị khóa.

## Expected result

Admin vẫn dùng được chức năng giám sát và quản lý user, có thể ACK/CLOSE cảnh báo, chỉ đọc được thiết bị; mọi thao tác thay đổi thiết bị bị từ chối trước side effect. Device token vẫn là danh tính riêng cho ingest.
