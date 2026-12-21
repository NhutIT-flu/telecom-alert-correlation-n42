# Vận hành xác thực người dùng nội bộ

Backend có chế độ `N42_USER_AUTH_MODE=local`. Chế độ mặc định `prototype` giữ hành vi lab cũ để có thể chuyển đổi từng bước; **không mở prototype trên mạng nội bộ cho người dùng**. Không bật `local` trước khi có HTTPS reverse proxy, migration và tài khoản admin đầu tiên.

## Chuẩn bị

1. Dùng tài khoản chủ DB áp dụng `docker/migrations/20261215_n42_user_auth.sql` trên DB đích, theo quy trình migration của môi trường. File compose lab gắn migration này cho DB mới; volume DB đã tồn tại phải áp dụng riêng.
2. Tạo admin đầu tiên trên máy chủ bằng `python -m app.security.bootstrap_user <username> admin`. Chương trình hỏi mật khẩu tương tác; không truyền mật khẩu qua command line hoặc lưu vào repo. Mật khẩu tối thiểu 15 ký tự.
3. Đặt `N42_USER_AUTH_MODE=local`, `N42_USER_AUTH_ORIGIN=https://<host-noi-bo>` và `N42_DATABASE_DSN` qua cơ chế secret của môi trường. TLS phải bao phủ trình duyệt tới reverse proxy. Cookie `Secure` sẽ không hoạt động trên HTTP LAN.
4. UI test ở `C:/Projects/vnpt/n42-lab-ui` hỗ trợ login/activate qua proxy. **Chỉ để kiểm thử trên loopback**, có thể đặt `N42_USER_AUTH_ALLOW_HTTP_LOOPBACK=true` và `N42_USER_AUTH_ORIGIN=http://127.0.0.1:18081`; cookie đổi sang `n42_lab_session` không Secure. Không dùng cờ này khi mở trên LAN.
5. Chuyển caller sang `/api/auth/login` và session cookie trước khi mở truy cập LAN. Sau khi chuyển xong, loại `N42_LAB_OPERATOR_TOKEN` khỏi cấu hình và không bật `N42_REQUIRE_REST_DEVICE_AUTH=false`.

## Luồng tài khoản

- Ứng dụng chỉ cho phép một tài khoản giữ role `admin` chưa bị thu hồi. Bootstrap, tạo user và đổi role đều dùng chung khóa giao dịch để chặn admin thứ hai, kể cả khi chạy đồng thời. API trả `409 ADMIN_ALREADY_EXISTS`; bootstrap báo lỗi rõ ràng. Admin hiện tại có thể giữ lại role của chính mình; không thể gỡ role hoặc khóa admin cuối cùng. Quy tắc này nằm ở tầng ứng dụng, không phải ràng buộc SQL chống sửa trực tiếp DB. Dữ liệu cũ có nhiều admin cần được người vận hành rà soát; bản cập nhật không tự xóa hoặc thu hồi tài khoản cũ.

- Admin tạo user qua `POST /api/v1/users` với `username`, `display_name`, `roles`; backend trả `temporary_password` một lần. Chuyển bí mật này cho người nhận bằng kênh riêng, không ghi log. User gọi `POST /api/auth/activate` với mật khẩu tạm và mật khẩu mới, rồi `POST /api/auth/login`.
- Login trả cookie `__Host-n42_session` (HttpOnly, Secure) và `n42_csrf` (JS đọc được); riêng chế độ HTTP loopback test dùng `n42_lab_session` không Secure. Với các request ghi, gửi `Origin` đúng `N42_USER_AUTH_ORIGIN` và `X-CSRF-Token` bằng giá trị cookie CSRF. `GET /api/auth/me` trả user/roles. `POST /api/auth/logout` thu hồi phiên.
- User đổi mật khẩu qua `POST /api/auth/change-password` với mật khẩu cũ/mới; mọi phiên cũ của user bị thu hồi. Admin thay role qua `PUT /api/v1/users/{id}/roles` hoặc khóa qua `POST /api/v1/users/{id}/disable`; phiên đang mở mất hiệu lực. Tài khoản admin có thể ACK/CLOSE cảnh báo và đọc metadata thiết bị, nhưng không có quyền tạo/sửa thiết bị hoặc xoay device token. Hệ thống không cho gỡ/khóa admin cuối cùng.
- Đăng nhập sai 5 lần khóa tài khoản 15 phút. Reverse proxy cần giới hạn request đăng nhập theo nguồn để bảo vệ cả username không tồn tại. Theo dõi `n42_security_audit` mà không trích xuất mật khẩu/cookie.

## Giới hạn triển khai hiện tại

- Chỉ UI test độc lập được nối đăng nhập; FE trong repo chưa thay đổi theo yêu cầu. UI cần cùng origin với API hoặc proxy cùng origin để dùng cookie/SSE; xử lý 401 (đăng nhập lại) và 403 (không có quyền).
- Quyền hiện áp dụng cho scope `live` theo role. Phân vùng thiết bị/nhóm và MFA chưa triển khai; không tuyên bố đã đáp ứng chính sách quyền theo từng đội NOC.

## Trạng thái lab ngày 15/12/2026

- Volume DB của `n42-pipeline-verify` đã áp dụng migration trên. API lab đang chạy image `n42-pipeline-verify-app:auth-lab` với `N42_USER_AUTH_MODE=local`, origin `http://127.0.0.1:18081` và cờ HTTP loopback. UI test chạy trên cổng `18081`; đây là cấu hình chỉ dành cho máy thử nghiệm.
- Tài khoản quản trị đầu tiên là `n42-admin`. Mật khẩu ngẫu nhiên được lưu bằng Windows DPAPI CurrentUser trong `C:/Projects/vnpt/n42-lab-ui/.admin-bootstrap.dpapi`, không lưu dạng rõ trong repo. Người vận hành cùng tài khoản Windows có thể giải mã vào clipboard bằng lệnh sau, dán vào trang đăng nhập và đổi mật khẩu ngay:

  ```powershell
  $blob = [Convert]::FromBase64String([IO.File]::ReadAllText('C:\Projects\vnpt\n42-lab-ui\.admin-bootstrap.dpapi'))
  [Text.Encoding]::UTF8.GetString([Security.Cryptography.ProtectedData]::Unprotect($blob, $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)) | Set-Clipboard
  ```

- Image lab được tạo bởi `scratch/ingestion-normalization/Dockerfile.user-auth-lab` trên image API cũ để không đưa các thay đổi backend khác đang làm dở vào lab. Cấu hình chạy nằm trong `scratch/ingestion-normalization/docker-compose.user-auth-lab.yml`. Khi khởi động lại bằng Compose, phải truyền cả file override này; chạy chỉ với compose gốc có thể trả API về chế độ `prototype`.
- Health check Docker truy cập `/api/pipeline/health` từ loopback của container. Quyền đọc endpoint này từ mạng vẫn yêu cầu đăng nhập và quyền `system.health.read`.
