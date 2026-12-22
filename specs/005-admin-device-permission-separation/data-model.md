# Data model: Quyền admin và device registry

Feature này không thêm hoặc sửa bảng database.

## Authorization concepts

| Khái niệm | Nguồn hiện tại | Quy tắc sau feature |
|---|---|---|
| Role `admin` | `n42_user_roles.role` và `ROLES` | Giữ nguyên tên role; giữ quyền hiện có, thêm `alert.ack`/`alert.close` và `device.read`; không chứa `device.manage` |
| Permission `device.read` | `app/security/local_auth.py` | Cần phiên hợp lệ để đọc list/detail device |
| Permission `device.manage` | `app/security/local_auth.py` | Quyền độc lập cho POST/PATCH/rotate; không được role `admin` mặc định cấp |
| User session | `n42_web_sessions` | Opaque cookie, server-side validation, quyền resolve từ role |
| Device identity | Device token hash trong registry/cache | Chỉ dùng cho REST ingest; không cấp quyền cho user API |

Role `admin` chỉ được gắn cho một `user_id` chưa bị thu hồi qua các đường thao tác của ứng dụng. Kiểm tra này dùng khóa giao dịch chung với thay đổi role và khóa tài khoản; không thêm ràng buộc schema.

## State / decision rules

1. Middleware resolve session; session invalid trả 401.
2. Route policy yêu cầu permission theo method/path.
3. Thiếu permission trả 403 trước khi handler/store chạy.
4. GET device routes cần `device.read`; mutation routes cần `device.manage`.
5. Device ingest tiếp tục xác thực device token độc lập với user session.
