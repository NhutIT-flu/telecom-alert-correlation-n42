# Đề xuất thiết kế xác thực và phân quyền người dùng N4.2

Trạng thái: **backend triển khai opt-in, chưa bật trên lab đang chạy**. Cập nhật role `admin` trong repo ngày 21/12/2026: admin có thể ACK/CLOSE cảnh báo và đọc metadata thiết bị, nhưng không có `device.manage`. Hệ thống chỉ dùng trong mạng nội bộ và hiện chưa có IdP/SSO; tài khoản người dùng do ứng dụng quản lý. UI test độc lập đã được nối đăng nhập, FE chính trong repo không đổi. Token của thiết bị gửi syslog REST, allowlist UDP và tài khoản DB của worker là các danh tính máy riêng. Phân vùng thiết bị, MFA, quyền guard chuyên biệt và vận hành LAN vẫn là đề xuất.

## Bối cảnh và mục tiêu

Trong chế độ `prototype`, `app/api/admin_auth.py` có thể trả actor cố định `prototype-admin`; vì vậy các route quản trị thiết bị và import file chưa xác thực người dùng riêng. ACK/CLOSE theo luồng prototype trong `app/api/alerts.py` dùng một `N42_LAB_OPERATOR_TOKEN` chung và actor `lab-operator`; không thể quy trách nhiệm cho từng người. Chế độ `local` dùng phiên người dùng và RBAC. Raw syslog và thao tác gỡ guard vẫn cần quyền hẹp hơn đọc dashboard.

Thiết kế cần: xác định đúng **ai** đang thao tác; quyết định họ được làm **gì trên tài nguyên nào** ở từng request; ghi lịch sử truy vết; thu hồi quyền/phiên nhanh; giữ luồng SSE hoạt động qua trình duyệt; và không biến token thiết bị thành quyền người dùng. Mọi route mới mặc định từ chối cho tới khi có policy cụ thể. Đây là nguyên tắc được [OWASP Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html) khuyến nghị.

## Phương án danh tính

Phương án hiện tại là **tài khoản nội bộ + phiên cookie phía backend**. Mỗi người có tài khoản riêng; chỉ admin được tạo/khóa tài khoản và gán vai trò. Mật khẩu băm bằng Argon2id với salt riêng; không lưu hoặc log mật khẩu thô. Chống dò mật khẩu bằng giới hạn số lần đăng nhập lỗi theo tài khoản và nguồn, phản hồi lỗi đồng nhất, audit và khóa tạm thời có thời hạn. Mật khẩu khởi tạo phải đổi khi đăng nhập lần đầu; không có tài khoản admin/mật khẩu mặc định trong image. Tham chiếu [OWASP Password Storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) và [NIST SP 800-63B](https://pages.nist.gov/800-63-4/sp800-63b.html).

Nếu sau này tổ chức triển khai SSO nội bộ, có thể thay tầng kiểm tra mật khẩu bằng OIDC Authorization Code + PKCE S256 mà vẫn giữ phiên và RBAC của ứng dụng. Khi đó backend ánh xạ `(issuer, sub)` tới user nội bộ; không dùng email làm khóa hay nhận role tự khai từ token. OIDC chỉ là hướng mở rộng, không là điều kiện để vận hành hiện tại ([RFC 9700](https://www.rfc-editor.org/rfc/rfc9700.html), [OIDC Core](https://openid.net/specs/openid-connect-core-1_0.html)).

Phiên dùng cookie opaque `__Host-n42_session`, `Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`; chỉ truyền qua HTTPS, kể cả trong mạng nội bộ. Giá trị cookie là bí mật ngẫu nhiên, DB chỉ lưu hash. Cookie cùng origin cho REST và SSE `EventSource`, không đặt token trong URL, `localStorage`, frame SSE hoặc log. Logout thu hồi phiên ở server và xóa cookie. Đề xuất timeout không hoạt động 30 phút, hạn tuyệt đối 8 giờ; đây là tham số chính sách cần owner vận hành chốt. Phiên bị thu hồi khi tài khoản khóa, đổi mật khẩu hoặc đổi quyền. Quản lý phiên và xác thực lại tham chiếu [NIST SP 800-63B](https://pages.nist.gov/800-63-4/sp800-63b.html) và [OWASP Session Management](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html).

Các POST/PATCH/DELETE dùng CSRF token ràng buộc phiên, kiểm tra `Origin`/`Referer` theo allowlist và giới hạn CORS. `SameSite` chỉ là lớp bổ sung, không thay kiểm tra CSRF ([OWASP CSRF Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)). TLS chấm dứt tại proxy tin cậy; backend chỉ tin `Forwarded`/`X-Forwarded-*` từ proxy đã cấu hình. Không chấp nhận header tự khai như `X-User` để nhận diện người dùng.

Khóa danh tính là UUID nội bộ, username duy nhất không dùng email hoặc tên hiển thị làm khóa. Tài khoản có trạng thái `active/disabled` và vai trò được cấp. Chế độ prototype chỉ được giữ trên loopback cho đến khi tất cả caller chuyển sang phiên người dùng; không dùng `prototype-admin` hoặc operator token chung khi mở truy cập trên LAN.

## Mô hình phân quyền

RBAC cấp vai trò cho user; mỗi vai trò chứa permission rõ ràng. Quyết định cuối còn kiểm tra `correlation_scope` và, khi triển khai phân vùng thiết bị, tập device/group được giao. Quyền đọc một alert không tự suy ra quyền đọc raw syslog của nó. `admin` không được bỏ qua kiểm tra tài nguyên hoặc audit. Không dựa vào nút ẩn trên FE; FastAPI kiểm tra mọi request.

| Vai trò đề xuất | Permission chính |
| --- | --- |
| `viewer` | `event.read`, `alert.read`, `rule.read`, `statistics.read`, `stream.read` trong scope được cấp |
| `operator` | Quyền viewer, `alert.ack`, `alert.close` |
| `auditor` | `audit.read`, `raw.read`, đọc lịch sử guard trong scope được cấp; không sửa trạng thái |
| `admin` | `event.read`, `alert.read`, `alert.ack`, `alert.close`, `rule.read`, `statistics.read`, `stream.read`, `raw.read`, `system.health.read`, `device.read`, `ingest.import`, `user.manage`, `audit.read`, `guard.read`; **không có `device.manage` hoặc `guard.release`** |
| `guard_resolver` | `guard.read`, `guard.release` theo scope, chỉ khi có lý do và bằng chứng; quyền này cấp riêng, không mặc định cho mọi operator |

Ma trận route đầu tiên:

| Route/nhóm route hiện có | Chính sách đề xuất |
| --- | --- |
| `/api/health` | Công khai, chỉ trả liveness tối thiểu |
| `/api/pipeline/health` | `system.health.read`; che thông tin nội bộ với người không được cấp |
| `GET /api/v1/events`, event detail, event SSE/catch-up | `event.read` hoặc `stream.read`, lọc scope/device ở DB |
| `GET /api/v1/events/{id}/raws` | `raw.read`, audit mỗi lượt đọc |
| `GET /api/v1/alerts`, detail, evidence/history, statistics, alert SSE/catch-up | `alert.read`/`statistics.read`/`stream.read`, lọc scope/device ở DB |
| `POST /api/v1/alerts/{id}/ack`, `/close` | `alert.ack`/`alert.close`, CSRF, `expected_version`, actor thật |
| `GET /api/v1/rules...` | `rule.read` trong scope được phép |
| `GET /api/v1/devices...` | `device.read`; role `admin` được đọc metadata thiết bị |
| `POST/PATCH /api/v1/devices...`, rotate-token | `device.manage`; role `admin` giám sát không được cấp quyền này nên các thao tác ghi nhận 403 trong local mode |
| `POST /api/v1/events/import-file` | `ingest.import`, CSRF, audit; dữ liệu test không đi vào `live` mặc định |
| `POST /api/v1/events/ingest` | Chỉ dùng danh tính **device** như hiện tại; user session không cấp quyền gửi log thay thiết bị |
| API guard được đề xuất | `guard.read` cho blocker, `guard.release` cho thao tác có bằng chứng |

Nếu sau này có API rule write, bắt đầu với permission riêng `rule.publish`; không tái sử dụng `rule.read` hoặc `device.manage`. Permission `device.manage` được giữ tách biệt và không nằm trong role `admin` hiện tại.

## Thành phần backend và dữ liệu

Một dependency chung `current_user()` kiểm tra cookie/phiên, lấy user và trạng thái; `require_permission(permission, resource)` quyết định quyền trong scope. Router khai báo permission, tầng service kiểm tra lại tài nguyên sau khi load để chặn đổi ID trong URL. Truy vấn danh sách phải lọc tài nguyên ngay trong SQL, không lấy toàn bộ rồi lọc ở FE. Trả `401` khi chưa xác thực/phiên hết hạn, `403` khi đã xác thực nhưng thiếu quyền; với đối tượng ngoài scope có thể dùng `404` để tránh lộ tồn tại. Cần chuẩn hóa `detail.code` cho FE.

Migration hiện có trong `docker/migrations/20261215_n42_user_auth.sql`: `n42_users`, `n42_user_roles`, `n42_web_sessions`, `n42_security_audit`. Username unique; mật khẩu là hash Argon2id; session chỉ lưu hash token/CSRF; role gắn `correlation_scope='live'`. Audit lưu actor, action, target, quyết định và lý do, không lưu cookie, token hay mật khẩu; app role không được update/delete audit. Khi role đổi, `authz_version` tăng để phiên cũ mất hiệu lực. `resource_filter` theo thiết bị, metadata audit phong phú và retention audit chưa triển khai.

Luồng ACK/CLOSE truyền `actor_user_id` thật vào `ResultCommitter`; history giữ định danh ổn định và snapshot quyền/role cần thiết cho hậu kiểm. Thao tác gỡ guard trong [ghi chú công việc](GUARD_RECOVERY_FOLLOWUP.md) dùng cùng lớp danh tính nhưng permission `guard.release` riêng. Sự kiện bảo mật cần audit: login/logout, login lỗi đáng chú ý, từ chối quyền, cấp/thu hồi role, ACK/CLOSE, đọc raw, import, quản trị thiết bị, rotate token, release guard.

SSE phải xác thực trước khi mở kết nối, áp cùng bộ lọc quyền như REST catch-up và kiểm tra lại phiên/quyền theo chu kỳ hoặc khi reconnect; kết nối bị đóng khi phiên hết hạn hoặc quyền bị thu hồi. Cursor là vị trí dữ liệu, không phải credential. Nếu session hoặc store quyền không sẵn sàng, route bảo vệ trả lỗi và không phát dữ liệu.

## Triển khai theo giai đoạn và kiểm chứng

1. **Đã có trong code:** migration, bootstrap admin tương tác, tạo/kích hoạt/khóa tài khoản, đổi mật khẩu, phiên cookie, CSRF, RBAC route, actor thật cho ACK/CLOSE, kiểm tra lại phiên SSE và UI test riêng. Chế độ `prototype` vẫn là mặc định để lab không gián đoạn; `local` chỉ bật sau khi chuẩn bị theo [runbook](USER_AUTH_OPERATIONS.md).
2. **Cần trước khi mở trên LAN:** HTTPS reverse proxy, admin đầu tiên, migration lên DB đích, giới hạn đăng nhập theo nguồn ở proxy, quyết định ai cấp quyền và kiểm thử luồng qua UI test. Ngừng dùng operator token chung và quyền prototype sau khi caller đã chuyển.
3. **Cần cho phân quyền chi tiết:** lọc thiết bị/nhóm ngay trong SQL, MFA, retention audit và giới hạn đăng nhập theo nguồn ở proxy. Kiểm tra phiên mới trong 5 phút cho cấp quyền/xoay token và bảo vệ admin cuối cùng đã có. Bổ sung quyền guard/API lý do chặn sau khi hợp đồng guard được chốt; test ma trận role × route × device, IDOR và revocation SSE.

Điểm cần quyết định trước khi mở trên LAN: định nghĩa scope của từng đội NOC; chính sách MFA/timeout; chính sách retention audit; ai được phép bootstrap và cấp role. Chưa có IdP nội bộ; OIDC chỉ cần xem lại nếu tổ chức bổ sung SSO.
