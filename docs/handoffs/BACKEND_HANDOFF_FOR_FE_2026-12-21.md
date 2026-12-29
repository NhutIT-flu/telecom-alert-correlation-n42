# Bàn giao Backend cho Frontend

Ngày đối chiếu: 21/12/2026. Nguồn: mã nguồn trong repo `telecom-alert-correlation-n42`, nhánh `feature/admin-without-device-management` (thay đổi quyền và một admin đang ở PR #66). Tài liệu này mô tả API hiện có trong nhánh; tính năng trên PR chỉ dùng được ở môi trường đã triển khai nhánh đó. Không lấy thư mục thiết bị lab hay UI test nằm ngang repo làm bằng chứng triển khai Backend.

## 1. Phạm vi giao diện

Hệ thống nội bộ có một người giám sát dùng tài khoản `admin`. Backend nhận syslog qua các nguồn, xử lý và hiển thị sự kiện/cảnh báo. Thiết bị hiện là lab mô phỏng. `admin` được đọc danh sách thiết bị, quản lý nguồn chỉ dùng UDP, ACK/CLOSE cảnh báo, nhập file, xem sự kiện/thống kê/quy tắc và quản lý tài khoản theo quyền hiện tại. Quyền `udp_source.manage` áp dụng cho danh sách nguồn mà Backend chấp nhận. Các route ghi của registry chung và xoay token yêu cầu `device.manage`, nên trả `403 FORBIDDEN` khi admin gọi trong chế độ `local`.

Ứng dụng chỉ cho phép một tài khoản mang role `admin` qua các luồng tạo tài khoản/đổi role/khởi tạo admin trong ứng dụng. Nếu cố tạo admin thứ hai qua API, phản hồi `409` với `detail.code = ADMIN_ALREADY_EXISTS`. FE không cần màn hình tạo admin thứ hai.

Trong giai đoạn phát triển, mỗi thành viên giữ lại một tài khoản admin đang dùng và tự xóa các tài khoản admin dư đã tạo trước đó trong DB phát triển cá nhân.

DB demo dùng chung áp dụng [quy trình kiểm tra và thu hồi admin dư](../runbooks/PR66_ADMIN_OPERATIONS.md), có bước giữ tài khoản quản trị đã xác nhận đăng nhập được, sao lưu, xem trước bằng ROLLBACK và xác minh sau COMMIT.

## 2. Kết nối và cấu hình FE

- Mọi đường dẫn dưới đây bắt đầu bằng `/api`. Ở Vite dev, `/api` được proxy đến `VITE_DEV_PROXY_TARGET`, mặc định `http://127.0.0.1:8000`.
- `frontend/src/services/api.ts` dùng `VITE_API_BASE_URL || '/api'`. Riêng `frontend/src/api/statisticsApi.ts` ghép `${VITE_API_BASE_URL}/api/v1/statistics/events`. Vì vậy, với cấu hình FE hiện tại, nên **để `VITE_API_BASE_URL` trống** và dùng proxy `/api`, hoặc sửa thống nhất client trước khi đặt biến này thành `/api` (nếu không statistics thành `/api/api/...`).
- Không thấy middleware CORS trong `app/main.py`. Triển khai FE và API cùng origin hoặc dùng reverse proxy; API cookie `local` phụ thuộc origin chính xác.
- Kiểm tra `GET /api/health` để biết ứng dụng trả lời. `GET /api/pipeline/health` trong `local` cần `system.health.read`, trừ truy cập loopback theo middleware.

## 3. Đăng nhập và phiên (`N42_USER_AUTH_MODE=local`)

Backend mặc định `N42_USER_AUTH_MODE=prototype`. Muốn dùng đăng nhập người dùng, môi trường Backend phải đặt `N42_USER_AUTH_MODE=local`, `N42_USER_AUTH_ORIGIN` đúng origin FE dạng HTTPS, và có `N42_DATABASE_DSN` hoặc `DATABASE_URL`. Lab HTTP loopback chỉ chạy khi bật thêm `N42_USER_AUTH_ALLOW_HTTP_LOOPBACK=true` và origin là loopback HTTP.

### Lấy tài khoản admin đầu tiên

Backend **không có tài khoản hoặc mật khẩu admin mặc định**. Sau khi áp dụng migration DB xác thực và cấu hình kết nối DB, người vận hành Backend tạo tài khoản đầu tiên trên máy chủ bằng lệnh:

```powershell
python -m app.security.bootstrap_user <ten_dang_nhap> admin
```

Chương trình hỏi mật khẩu và nhập lại mật khẩu ngay trong terminal (tối thiểu 15 ký tự), rồi in ID tài khoản. Mật khẩu này do người vận hành đặt; chương trình không in mật khẩu và không trả mật khẩu qua API. Người giám sát nhận **tên đăng nhập và mật khẩu** qua kênh bàn giao nội bộ từ người vận hành, sau đó đăng nhập bằng `POST /api/auth/login`. Tài khoản tạo bằng lệnh này dùng trực tiếp, **không cần gọi `/api/auth/activate`**. FE không thể tự tạo admin đầu tiên vì API tạo user đòi phiên có quyền `user.manage`.

Nếu đã có admin, lệnh tạo admin thứ hai bị từ chối; không chạy lại để “lấy” mật khẩu cũ. Trường hợp quên mật khẩu cần người vận hành xử lý theo quy trình khôi phục tài khoản, không có endpoint FE để đọc mật khẩu. `POST /api/auth/activate` chỉ dành cho tài khoản được tạo qua `POST /api/v1/users` và nhận `temporary_password` một lần trong phản hồi tạo user.

| API | Body / phản hồi chính | FE cần làm |
| --- | --- | --- |
| `POST /api/auth/login` | `{ "username": "...", "password": "..." }` → `{ "user": { "id", "username" } }` | Gửi từ đúng `Origin`; trình duyệt nhận cookie phiên và CSRF. |
| `POST /api/auth/activate` | `{ "username", "temporary_password", "new_password" }` → `{ "status": "activated" }` | Dùng khi được cấp mật khẩu tạm; mật khẩu mới tối thiểu 15 ký tự. Gửi từ đúng `Origin`. |
| `GET /api/auth/me` | `{ "id", "username", "roles": [...] }` | Gọi khi khởi động/refresh trang để khôi phục phiên và điều khiển UI. |
| `POST /api/auth/logout` | `{ "status": "logged_out" }` | Gửi CSRF; xóa trạng thái FE sau khi thành công. |
| `POST /api/auth/change-password` | `{ "old_password", "new_password" }` → `{ "status": "password_changed" }` | Mật khẩu mới tối thiểu 15 ký tự; phiên hiện tại bị xóa sau khi đổi. |

Cookie phiên là `__Host-n42_session` (HttpOnly, Secure, SameSite=Lax; lab loopback dùng `n42_lab_session`), hết hạn tối đa 8 giờ và có giới hạn không hoạt động 30 phút; cookie `n42_csrf` đọc được bằng JavaScript. FE gửi cookie tự động trong same-origin. Với mọi request ghi có phiên (`POST`, `PUT`, `PATCH`, ...), gửi `X-CSRF-Token` bằng giá trị cookie `n42_csrf`; trình duyệt cũng gửi `Origin` khớp chính xác `N42_USER_AUTH_ORIGIN`. Không lưu token phiên vào localStorage. Đăng nhập/activate không đòi CSRF nhưng vẫn kiểm tra Origin.

`401 LOGIN_REQUIRED`: chuyển về đăng nhập. `403 RECENT_LOGIN_REQUIRED`: yêu cầu đăng nhập lại; API quản lý user cần lần đăng nhập trong 5 phút gần nhất. `403 INVALID_ORIGIN` hoặc `CSRF_TOKEN_REQUIRED`: kiểm tra origin/cookie/header. `503 AUTH_STORE_UNAVAILABLE`: lỗi kho xác thực, nên cho phép thử lại. Khi chế độ `prototype`, các route `/api/auth/*` trả `404 USER_AUTH_DISABLED`.

## 4. Quyền admin và hành vi UI

Role `admin` trên nhánh này có các quyền `event.read`, `alert.read`, `alert.ack`, `alert.close`, `rule.read`, `statistics.read`, `stream.read`, `raw.read`, `system.health.read`, `device.read`, `udp_source.manage`, `ingest.import`, `user.manage`, `audit.read`, `guard.read`. Quyền `audit.read`/`guard.read` hiện không đồng nghĩa đã có route UI tương ứng. Không có `device.manage` và `guard.release`.

Quyền kiểm tra ở Backend theo route, FE chỉ ẩn/hiện thao tác để trải nghiệm rõ ràng; phản hồi `403` vẫn là nguồn quyết định. `GET /api/v1/devices` và `GET /api/v1/devices/{device_id}` là đọc metadata của thiết bị lab, không phải cấu hình thiết bị thật. `POST /api/v1/devices`, `PATCH /api/v1/devices/{device_id}`, `POST /api/v1/devices/{device_id}/rotate-token` không dành cho admin trong `local`.

## 5. API phục vụ các màn hình

Các route trong bảng có trong `app/main.py` theo điều kiện cờ ở mục 7. Cần xử lý `503` nếu DB/store chưa sẵn sàng; route tồn tại không bảo đảm có dữ liệu.

| Màn hình / nghiệp vụ | API | Contract chính |
| --- | --- | --- |
| Sự kiện | `GET /api/v1/events` | Bắt buộc `from`, `to` ISO-8601 có múi giờ UTC; tùy chọn `hostname`, `vendor`, `severity` (0–7), `limit` (1–500), `cursor`. Trả `items`, `next_cursor`, `has_more`, có thể có `total_matched`. Đổi filter thì bỏ cursor cũ. |
| Chi tiết sự kiện | `GET /api/v1/events/{id}?event_timestamp=...&received_at=...` | `event_timestamp` bắt buộc; dùng thêm `received_at` từ item khi mở chi tiết để định vị đúng dòng. Event có `id`, thời gian, `hostname`, `source_ip`, `vendor`, `severity`, `severity_label`, `category`, `message`, `parse_status` và các metadata có thể null. |
| Raw syslog | `GET /api/v1/events/{id}/raws?received_at=...` | Bật riêng; `received_at` bắt buộc, lấy từ event item. Nhận thêm `limit` (1–200), `cursor`. Dữ liệu nhạy cảm, chỉ hiện khi cần truy vết. |
| Cảnh báo | `GET /api/v1/alerts` | Tùy chọn `from`, `to`, `hostname`, `rule_key`, `signal_status` (`active`, `recovered`), `workflow_status` (`new`, `acknowledged`, `closed`), `limit` (1–100), `cursor`. Trả `items`, `next_cursor`, `has_more`. |
| Chi tiết cảnh báo | `GET /api/v1/alerts/{alert_id}` | Có `state_version`, `signal_status`, `workflow_status`, `severity`, `summary`, `event_count`, thời gian và metadata nhóm. |
| Bằng chứng / lịch sử | `GET /api/v1/alerts/{alert_id}/events`; `GET /api/v1/alerts/{alert_id}/history` | Mỗi route nhận `limit` (1–100), `cursor`; trả `items`, `next_cursor`, `has_more`. |
| ACK / CLOSE | `POST /api/v1/alerts/{alert_id}/ack`; `POST /api/v1/alerts/{alert_id}/close` | Body `{ "expected_version": 3 }` lấy từ `state_version` mới nhất. Trả alert mới. `409 ALERT_STATE_CONFLICT`: tải lại alert rồi cho người dùng quyết định tiếp. |
| Thống kê | `GET /api/v1/statistics/events` | Bắt buộc `from`, `to`, `bucket` (`1m`, `5m`, `15m`, `30m`, `1h`, `6h`, `12h`, `1d`); tùy chọn `hostname`, `vendor`, `category`, `severity` nghiệp vụ. Trả `from`, `to`, `bucket`, `points`, `summary`. |
| Quy tắc đọc | `GET /api/v1/rules`; `GET /api/v1/rules/{rule_key}/revisions`; `GET /api/v1/rules/{rule_key}/revisions/{version}` | Chỉ đọc; bật riêng qua cờ. |
| Thiết bị lab | `GET /api/v1/devices`; `GET /api/v1/devices/{device_id}` | Danh sách nhận `status`, `vendor`, `q`; trả `{ "items": [...], "total": n }`. Item có hostname, trạng thái, IP được phép, kênh, `token_prefix`, thời gian và metadata; không trả token bí mật. |
| Nguồn syslog UDP | `GET /api/v1/udp-sources`; `POST /api/v1/udp-sources`; `PATCH /api/v1/udp-sources/{device_id}` | Cần phiên `local` và quyền `udp_source.manage`. GET trả mảng nguồn chỉ dùng UDP. POST nhận `hostname`, `allowed_ips`, `status` mặc định `active`. PATCH nhận `allowed_ips` hoặc `status` (`active`/`disabled`). Trả `device_id`, `hostname`, `allowed_ips`, `status`. Request ghi cần CSRF. |
| Nhập file log | `POST /api/v1/events/import-file` | `multipart/form-data`, field `file`; trả `total`, `success`, `failed`, `error_lines`. Cần CSRF và quyền `ingest.import`. |
| Quản lý tài khoản | `GET /api/v1/users`; `POST /api/v1/users`; `PUT /api/v1/users/{user_id}/roles`; `POST /api/v1/users/{user_id}/disable` | Tất cả cần `user.manage` và đăng nhập gần đây. Tạo user: `{ "username", "display_name", "roles": [...] }` → `201 { "id", "temporary_password" }`; chỉ hiển thị mật khẩu tạm đúng lúc tạo. Đổi role: `{ "roles": [...] }`. |

FE không gọi `POST /api/v1/events/ingest` để lấy dữ liệu dashboard. Đây là đầu vào nguồn log: body `{ "raw_message": "..." }`, dùng `X-Device-Token` hoặc Bearer trong cấu hình có xác thực thiết bị; `201` chỉ xác nhận đã vào hàng đợi, chưa phải commit DB.

### Ví dụ tích hợp đăng nhập và quản lý nguồn UDP

Ví dụ bên dưới dùng origin minh họa `https://n42.internal` và dữ liệu giả lập. Cấu hình Backend `local` với origin FE tương ứng. Các đường dẫn dùng chung origin với FE.

**Đăng nhập bằng `POST /api/auth/login`**

```http
POST /api/auth/login HTTP/1.1
Origin: https://n42.internal
Content-Type: application/json

{"username":"noc-admin","password":"<mat-khau-admin>"}
```

Phản hồi thành công có HTTP `200`. Các giá trị cookie là giá trị minh họa.

```http
Set-Cookie: __Host-n42_session=<session>; HttpOnly; Secure; SameSite=lax; Path=/; Max-Age=28800
Set-Cookie: n42_csrf=<csrf>; Secure; SameSite=lax; Path=/; Max-Age=28800
Content-Type: application/json

{"user":{"id":"11111111-1111-4111-8111-111111111111","username":"noc-admin"}}
```

Trình duyệt lưu cookie và gửi lại cho Backend. FE đọc cookie `n42_csrf` để gửi header cho POST/PATCH. Đăng nhập thành công xong gọi `GET /api/auth/me`, nhận HTTP `200` với dữ liệu sau.

```json
{
  "id": "11111111-1111-4111-8111-111111111111",
  "username": "noc-admin",
  "roles": ["admin"]
}
```

**Thêm nguồn bằng `POST /api/v1/udp-sources`**

```http
POST /api/v1/udp-sources HTTP/1.1
Origin: https://n42.internal
Cookie: __Host-n42_session=<session>; n42_csrf=<csrf>
X-CSRF-Token: <csrf>
Content-Type: application/json

{
  "hostname": "router-lab-1",
  "allowed_ips": ["192.0.2.10"],
  "status": "active"
}
```

Phản hồi HTTP `201` trả một object.

```json
{
  "device_id": "22222222-2222-4222-8222-222222222222",
  "hostname": "router-lab-1",
  "allowed_ips": ["192.0.2.10"],
  "status": "active"
}
```

`hostname` bắt buộc, dài 1–255 ký tự, phải là tên hợp lệ theo schema thiết bị. `allowed_ips` bắt buộc, có 1–32 địa chỉ IPv4 hoặc IPv6 riêng lẻ. Backend chuẩn hóa địa chỉ và loại IP lặp. `status` có thể bỏ qua để dùng `active`. Kênh `udp` được Backend đặt khi tạo. Request chỉ nhận ba trường trên. FE dùng `device_id` từ phản hồi cho các lần cập nhật tiếp theo.

**Lấy danh sách bằng `GET /api/v1/udp-sources`**

Request gửi cookie phiên. Route này trả toàn bộ nguồn chỉ dùng UDP, gồm cả nguồn bị tắt. HTTP `200` trả trực tiếp một mảng.

```json
[
  {
    "device_id": "22222222-2222-4222-8222-222222222222",
    "hostname": "router-lab-1",
    "allowed_ips": ["192.0.2.10"],
    "status": "active"
  }
]
```

Khi chưa có nguồn phù hợp, response là `[]`. FE hiển thị `active` là “Được phép gửi” và `disabled` là “Đã tắt”. Đây là trạng thái cho phép nhận log trong registry, không xác nhận nguồn đang kết nối.

**Đổi IP bằng `PATCH /api/v1/udp-sources/{device_id}`**

Gửi cookie phiên, `Origin`, `Content-Type: application/json` và `X-CSRF-Token` như POST.

```http
PATCH /api/v1/udp-sources/22222222-2222-4222-8222-222222222222 HTTP/1.1
Origin: https://n42.internal
Cookie: __Host-n42_session=<session>; n42_csrf=<csrf>
X-CSRF-Token: <csrf>
Content-Type: application/json

{"allowed_ips":["192.0.2.20","2001:db8::20"]}
```

Phản hồi HTTP `200` trả bản ghi đã cập nhật. `allowed_ips` trong request thay thế toàn bộ danh sách IP cũ.

```json
{
  "device_id": "22222222-2222-4222-8222-222222222222",
  "hostname": "router-lab-1",
  "allowed_ips": ["192.0.2.20", "2001:db8::20"],
  "status": "active"
}
```

**Tắt hoặc bật nguồn bằng cùng API PATCH**

Body tắt nguồn là `{"status":"disabled"}`. HTTP `200` trả object bên trên với `status` là `disabled`. Body bật lại là `{"status":"active"}`, response có `status` là `active`. Có thể gửi đồng thời `allowed_ips` và `status`. PATCH yêu cầu ít nhất một trường có giá trị, không nhận `null`, `hostname` hoặc trường ngoài schema.

**Các phản hồi lỗi cần hiển thị trên FE**

| HTTP | Ví dụ JSON response | Cách xử lý |
| --- | --- | --- |
| 401 | `{"detail":{"code":"LOGIN_REQUIRED"}}` | Yêu cầu đăng nhập lại. |
| 403 | `{"detail":{"code":"FORBIDDEN"}}` | Thông báo tài khoản thiếu quyền. |
| 403 | `{"detail":{"code":"INVALID_ORIGIN"}}` | Kiểm tra origin FE và cấu hình Backend. |
| 403 | `{"detail":{"code":"CSRF_TOKEN_REQUIRED"}}` | Kiểm tra cookie CSRF và header request ghi. |
| 409 | `{"detail":{"code":"DEVICE_CONFLICT","hostname":"router-lab-1"}}` | Hostname đã được đăng ký. |
| 409 | `{"detail":{"code":"DEVICE_CONFLICT","ip":"192.0.2.20"}}` | IP thuộc nguồn UDP active khác. |
| 409 | `{"detail":{"code":"UDP_SOURCE_ONLY"}}` | Bản ghi có kênh khác UDP, tải lại danh sách nguồn. |
| 404 | `{"detail":"Device not found"}` | Bản ghi không còn tồn tại, tải lại danh sách. |
| 503 | `{"detail":"Device registry is unavailable"}` | Registry chưa sẵn sàng, cho phép tải lại. |
| 503 | `{"detail":"Device change committed but cache refresh failed; read device state before retrying"}` | DB đã ghi nhưng cache chưa nạp được. Đọc lại danh sách trước khi gửi lại thao tác. |

Lỗi dữ liệu HTTP `422` trả `detail` dạng mảng. Ví dụ request thêm nguồn bỏ `hostname` có phản hồi với cấu trúc sau. FE dùng `loc` để gắn lỗi vào trường nhập.

```json
{
  "detail": [
    {
      "type": "missing",
      "loc": ["body", "hostname"],
      "msg": "Field required",
      "input": {"allowed_ips": ["192.0.2.10"]}
    }
  ]
}
```

**Ví dụ gọi từ FE bằng fetch**

```typescript
function csrfToken(): string {
  const entry = document.cookie.split('; ')
    .find(cookie => cookie.startsWith('n42_csrf='));
  return entry ? decodeURIComponent(entry.substring('n42_csrf='.length)) : '';
}

const response = await fetch('/api/v1/udp-sources', {
  method: 'POST',
  credentials: 'same-origin',
  headers: {
    'Content-Type': 'application/json',
    'X-CSRF-Token': csrfToken(),
  },
  body: JSON.stringify({
    hostname: 'router-lab-1',
    allowed_ips: ['192.0.2.10'],
    status: 'active',
  }),
});
const result = await response.json();
if (!response.ok) {
  // Hiển thị lỗi theo HTTP status và result.detail trong bảng trên.
  console.error(response.status, result.detail);
} else {
  // Thêm result vào danh sách hoặc tải lại GET /api/v1/udp-sources.
  console.log(result);
}
```

Trình duyệt tự quản lý header `Cookie` và `Origin`. Ví dụ fetch trên dùng đường dẫn cùng origin, đăng nhập trước bằng `/api/auth/login`. Khi dùng Axios client có base URL `/api`, đường dẫn gọi tương ứng là `/v1/udp-sources`.

## 6. Cập nhật trực tiếp (tùy chọn)

Khi bật `N42_ENABLE_EVENT_STREAM=true`, `GET /api/v1/events/stream` là SSE, cần `from`; filter thêm `to`, `hostname`, `vendor`, `severity`. Dùng `GET /api/v1/events?from=...&after=...` để bắt kịp, trả `items`, `next_after`, `has_more`. `after` và `cursor` không dùng chung. Khi bật `N42_ENABLE_ALERT_STREAM=true`, `GET /api/v1/alerts/stream` là SSE và `GET /api/v1/alerts/changes?after=...` trả `{ "items": [...], "removed": [...], "next_after": "...", "has_more": false }`. Luồng alert và Alert REST API bật độc lập theo code.

SSE gửi `ready` kèm cursor, các bản tin thay đổi có `id` cursor; có thể nối lại bằng `Last-Event-ID` hoặc query `after`. Cursor gắn với filter, nên thay filter phải khởi tạo lại. Nếu `410 CURSOR_EXPIRED` hoặc SSE `reset`, tải lại danh sách từ REST rồi mở luồng mới. Trong `local`, SSE dùng cookie phiên như request khác; nếu phiên hết hạn thì quay lại đăng nhập.

## 7. Cờ Backend liên quan FE

| Biến môi trường | Mặc định trong code | Tác động |
| --- | --- | --- |
| `N42_USER_AUTH_MODE` | `prototype` | Đặt `local` để dùng tài khoản, cookie và phân quyền route. |
| `N42_USER_AUTH_ORIGIN` | rỗng | Bắt buộc là origin FE HTTPS ở `local`. |
| `N42_USER_AUTH_ALLOW_HTTP_LOOPBACK` | tắt | Chỉ phục vụ lab HTTP loopback. |
| `N42_ENABLE_DEVICE_REGISTRY_API` | bật | Bật cả registry chung và `/api/v1/udp-sources`. Admin đọc registry chung và quản lý nguồn chỉ dùng UDP qua API riêng. |
| `N42_UDP_ALLOWLIST_ENABLED` | bật | Khi registry cache hoạt động, lọc UDP theo IP nguồn của bản ghi `active` có kênh `udp`. |
| `N42_ENABLE_ALERT_API` | tắt | Bật REST list/detail/ACK/CLOSE alert. |
| `N42_ENABLE_ALERT_STREAM` | tắt | Bật alert SSE và `/changes`, độc lập với Alert REST API. |
| `N42_ENABLE_EVENT_STREAM` | tắt | Bật event SSE và chế độ catch-up `after`. |
| `N42_ENABLE_RAW_READ_API` | tắt | Bật route raw syslog. |
| `N42_ENABLE_RULE_READ_API` | tắt | Bật route đọc rule/revision. |

`GET /api/v1/events`, `GET /api/v1/statistics/events`, auth routes, user routes, ingest và health được đăng ký không qua các cờ trên. Một route có thể vẫn trả `503` nếu DB hoặc thành phần xử lý chưa sẵn sàng. Trước khi FE hiển thị chức năng, xác nhận cờ của môi trường tích hợp với BE; `404` có thể là tính năng chưa bật.

## 8. Quy ước lỗi và checklist tích hợp

Phần lớn lỗi nghiệp vụ có dạng `{ "detail": { "code": "...", "message": "..." } }`; `message` có thể vắng. Một số lỗi validation dùng `detail` là danh sách hoặc chuỗi. FE ưu tiên `detail.code` nếu là object và có fallback theo HTTP status. Mốc thời gian gửi ISO-8601 UTC có timezone; `cursor`/`after` là chuỗi opaque, giữ nguyên và không tự giải mã.

1. BE xác nhận môi trường chạy `local`, origin FE, DB và các cờ alert/stream/raw/rules; FE dùng cùng origin/proxy.
2. FE kiểm tra login → `/auth/me` → refresh trang → logout, CSRF trên request ghi và trường hợp phiên hết hạn.
3. FE tải danh sách event/alert với bộ lọc và cursor; mở chi tiết bằng locator; thử ACK/CLOSE với `expected_version`, xử lý `409`.
4. Khi tích hợp màn hình nguồn syslog UDP, dùng API `/api/v1/udp-sources` để thử thêm nguồn, đổi IP, tắt rồi bật lại. Bật `N42_UDP_ALLOWLIST_ENABLED=true` để Backend lọc gói theo bản ghi. Thao tác quản lý áp dụng cho bản ghi chỉ có kênh `udp`. Registry chung vẫn chỉ đọc với admin.
5. Nếu dùng SSE, thử nối lại, đổi filter, `CURSOR_EXPIRED` và fallback tải lại danh sách.

Contract chi tiết cuối cùng của từng payload có thể đối chiếu từ OpenAPI của chính Backend đang chạy (`/openapi.json`). Tài liệu này đối chiếu mã nguồn, chưa phải kết quả chạy thử FE với một môi trường đã cấu hình đầy đủ.

## 9. Request và response cho toàn bộ endpoint

- [POST /api/auth/activate](#post-apiauthactivate)
- [POST /api/auth/change-password](#post-apiauthchange-password)
- [POST /api/auth/login](#post-apiauthlogin)
- [POST /api/auth/logout](#post-apiauthlogout)
- [GET /api/auth/me](#get-apiauthme)
- [GET /api/health](#get-apihealth)
- [GET /api/pipeline/health](#get-apipipelinehealth)
- [GET /api/v1/alerts](#get-apiv1alerts)
- [GET /api/v1/alerts/changes](#get-apiv1alertschanges)
- [GET /api/v1/alerts/stream](#get-apiv1alertsstream)
- [GET /api/v1/alerts/{alert_id}](#get-apiv1alertsalert_id)
- [POST /api/v1/alerts/{alert_id}/ack](#post-apiv1alertsalert_idack)
- [POST /api/v1/alerts/{alert_id}/close](#post-apiv1alertsalert_idclose)
- [GET /api/v1/alerts/{alert_id}/events](#get-apiv1alertsalert_idevents)
- [GET /api/v1/alerts/{alert_id}/history](#get-apiv1alertsalert_idhistory)
- [GET /api/v1/devices](#get-apiv1devices)
- [POST /api/v1/devices](#post-apiv1devices)
- [GET /api/v1/devices/{device_id}](#get-apiv1devicesdevice_id)
- [PATCH /api/v1/devices/{device_id}](#patch-apiv1devicesdevice_id)
- [POST /api/v1/devices/{device_id}/rotate-token](#post-apiv1devicesdevice_idrotate-token)
- [GET /api/v1/events](#get-apiv1events)
- [POST /api/v1/events/import-file](#post-apiv1eventsimport-file)
- [POST /api/v1/events/ingest](#post-apiv1eventsingest)
- [GET /api/v1/events/stream](#get-apiv1eventsstream)
- [GET /api/v1/events/{event_id}/raws](#get-apiv1eventsevent_idraws)
- [GET /api/v1/events/{id}](#get-apiv1eventsid)
- [GET /api/v1/rules](#get-apiv1rules)
- [GET /api/v1/rules/{rule_key}/revisions](#get-apiv1rulesrule_keyrevisions)
- [GET /api/v1/rules/{rule_key}/revisions/{version}](#get-apiv1rulesrule_keyrevisionsversion)
- [GET /api/v1/statistics/events](#get-apiv1statisticsevents)
- [GET /api/v1/udp-sources](#get-apiv1udp-sources)
- [POST /api/v1/udp-sources](#post-apiv1udp-sources)
- [PATCH /api/v1/udp-sources/{device_id}](#patch-apiv1udp-sourcesdevice_id)
- [GET /api/v1/users](#get-apiv1users)
- [POST /api/v1/users](#post-apiv1users)
- [POST /api/v1/users/{user_id}/disable](#post-apiv1usersuser_iddisable)
- [PUT /api/v1/users/{user_id}/roles](#put-apiv1usersuser_idroles)


Phụ lục đối chiếu toàn bộ 37 operation nghiệp vụ đăng ký trong app khi bật các cờ API. Dữ liệu và ID dưới đây là giả lập. Mọi chuỗi dạng <...> là placeholder cần thay bằng dữ liệu Backend trả về. Ví dụ mô tả schema và hành vi hiện có, chưa phải bản ghi response của môi trường triển khai.

Trong local, request bảo vệ gửi cookie phiên. Request ghi gửi thêm Origin đúng cấu hình và X-CSRF-Token từ cookie n42_csrf. Login/activate chỉ cần Origin. Ingest dùng token thiết bị. Tất cả request JSON gửi Content-Type: application/json. Endpoint auth cần local, các API khác phụ thuộc cờ ở mục 7.

GET có body rỗng. Path parameter phải thay bằng ID/khóa thực tế. Bảng tham số dưới từng route lấy từ OpenAPI của mã nguồn, cột mặc định trống nghĩa là Backend không khai báo mặc định cụ thể.


### POST /api/auth/activate

Public, kiem tra Origin. Sau activate can dang nhap.


```http
POST /api/auth/activate HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "username": "noc-viewer",
  "temporary_password": "<mat-khau-tam>",
  "new_password": "<mat-khau-moi-toi-thieu-15-ky-tu>"
}
```


Response HTTP 200

```json
{
  "status": "activated"
}
```


### POST /api/auth/change-password

Xoa cookie va yeu cau dang nhap lai.


```http
POST /api/auth/change-password HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "old_password": "<mat-khau-cu>",
  "new_password": "<mat-khau-moi-toi-thieu-15-ky-tu>"
}
```


Response HTTP 200

```json
{
  "status": "password_changed"
}
```


### POST /api/auth/login

Public, kiem tra Origin. Set-Cookie phien va n42_csrf nhu muc vi du dang nhap o tren.


```http
POST /api/auth/login HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "username": "noc-admin",
  "password": "<mat-khau>"
}
```


Response HTTP 200

```json
{
  "user": {
    "id": "11111111-1111-4111-8111-111111111111",
    "username": "noc-admin"
  }
}
```


### POST /api/auth/logout

Thu hoi phien va xoa cookie.


```http
POST /api/auth/logout HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "status": "logged_out"
}
```


### GET /api/auth/me


```http
GET /api/auth/me HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "id": "11111111-1111-4111-8111-111111111111",
  "username": "noc-admin",
  "roles": [
    "admin"
  ]
}
```


### GET /api/health

Public. Phan hoi co dinh cua liveness.


```http
GET /api/health HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "status": "UP",
  "service": "n42-api",
  "version": "0.1.0"
}
```


### GET /api/pipeline/health

Vi du pipeline chua bat. Khi chay, tra snapshot runtime voi state, queue_depth, in_flight, recovery_complete, coverage_gap, last_error, coverage_state, metrics va device_registry/udp_auth neu co. HTTP 200 khi running va registry fresh, cac trang thai khac tra 503.


```http
GET /api/pipeline/health HTTP/1.1
Accept: application/json
```


Response HTTP 503

```json
{
  "state": "disabled"
}
```


### GET /api/v1/alerts


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| from | query | Không |  |
| to | query | Không |  |
| hostname | query | Không |  |
| rule_key | query | Không |  |
| signal_status | query | Không |  |
| workflow_status | query | Không |  |
| limit | query | Không | 50 |
| cursor | query | Không |  |


```http
GET /api/v1/alerts HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "items": [
    {
      "id": "22222222-2222-4222-8222-222222222222",
      "incident_name": "Link incident",
      "rule_key": "link-rule",
      "rule_version": "1",
      "group_values": {
        "hostname": "router-lab-1"
      },
      "hostname": "router-lab-1",
      "severity": 3,
      "signal_status": "active",
      "workflow_status": "new",
      "state_version": 1,
      "first_seen": "2026-12-21T08:00:00Z",
      "last_seen": "2026-12-21T08:00:00Z",
      "event_count": 1,
      "summary": {},
      "evidence_review_required": false,
      "created_at": "2026-12-21T08:00:00Z",
      "updated_at": "2026-12-21T08:00:00Z"
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```


### GET /api/v1/alerts/changes

Bat buoc after. removed chi alert roi khoi filter dong, FE loai khoi danh sach dang xem.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| after | query | Có |  |
| from | query | Không |  |
| to | query | Không |  |
| hostname | query | Không |  |
| rule_key | query | Không |  |
| signal_status | query | Không |  |
| workflow_status | query | Không |  |
| limit | query | Không | 100 |


```http
GET /api/v1/alerts/changes?after=<cursor-backend> HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "items": [],
  "removed": [
    {
      "id": "22222222-2222-4222-8222-222222222222",
      "state_version": 2
    }
  ],
  "next_after": "<cursor-backend>",
  "has_more": false
}
```


### GET /api/v1/alerts/stream

SSE text/event-stream, cookie phien. Resume bang Last-Event-ID hoac after, cursor gan voi filter.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| from | query | Không |  |
| to | query | Không |  |
| hostname | query | Không |  |
| rule_key | query | Không |  |
| signal_status | query | Không |  |
| workflow_status | query | Không |  |
| after | query | Không |  |
| last-event-id | header | Không |  |


```http
GET /api/v1/alerts/stream HTTP/1.1
Accept: text/event-stream
```


HTTP 200, Content-Type: text/event-stream. Khung dữ liệu minh họa cấu trúc batch. Khi có dữ liệu, items chứa các object event hoặc alert như response chi tiết tương ứng.

```text
event: ready
data: {"cursor":"<cursor-backend>"}

id: <cursor-backend>
event: alerts
data: {"items": [], "count": 0, "removed": []}

event: reset
data: {"code":"AUTH_EXPIRED"}

```


### GET /api/v1/alerts/{alert_id}


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| alert_id | path | Có |  |


```http
GET /api/v1/alerts/22222222-2222-4222-8222-222222222222 HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "id": "22222222-2222-4222-8222-222222222222",
  "incident_name": "Link incident",
  "rule_key": "link-rule",
  "rule_version": "1",
  "group_values": {
    "hostname": "router-lab-1"
  },
  "hostname": "router-lab-1",
  "severity": 3,
  "signal_status": "active",
  "workflow_status": "new",
  "state_version": 1,
  "first_seen": "2026-12-21T08:00:00Z",
  "last_seen": "2026-12-21T08:00:00Z",
  "event_count": 1,
  "summary": {},
  "evidence_review_required": false,
  "created_at": "2026-12-21T08:00:00Z",
  "updated_at": "2026-12-21T08:00:00Z"
}
```


### POST /api/v1/alerts/{alert_id}/ack

expected_version lay tu state_version moi nhat. 409 ALERT_STATE_CONFLICT khi trang thai khong hop le hoac phien ban cu.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| alert_id | path | Có |  |
| x-lab-operator-token | header | Không |  |


```http
POST /api/v1/alerts/22222222-2222-4222-8222-222222222222/ack HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "expected_version": 1
}
```


Response HTTP 200

```json
{
  "id": "22222222-2222-4222-8222-222222222222",
  "incident_name": "Link incident",
  "rule_key": "link-rule",
  "rule_version": "1",
  "group_values": {
    "hostname": "router-lab-1"
  },
  "hostname": "router-lab-1",
  "severity": 3,
  "signal_status": "active",
  "workflow_status": "acknowledged",
  "state_version": 2,
  "first_seen": "2026-12-21T08:00:00Z",
  "last_seen": "2026-12-21T08:00:00Z",
  "event_count": 1,
  "summary": {},
  "evidence_review_required": false,
  "created_at": "2026-12-21T08:00:00Z",
  "updated_at": "2026-12-21T08:00:00Z"
}
```


### POST /api/v1/alerts/{alert_id}/close

expected_version lay tu state_version moi nhat. 409 ALERT_STATE_CONFLICT khi trang thai khong hop le hoac phien ban cu.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| alert_id | path | Có |  |
| x-lab-operator-token | header | Không |  |


```http
POST /api/v1/alerts/22222222-2222-4222-8222-222222222222/close HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "expected_version": 1
}
```


Response HTTP 200

```json
{
  "id": "22222222-2222-4222-8222-222222222222",
  "incident_name": "Link incident",
  "rule_key": "link-rule",
  "rule_version": "1",
  "group_values": {
    "hostname": "router-lab-1"
  },
  "hostname": "router-lab-1",
  "severity": 3,
  "signal_status": "active",
  "workflow_status": "closed",
  "state_version": 2,
  "first_seen": "2026-12-21T08:00:00Z",
  "last_seen": "2026-12-21T08:00:00Z",
  "event_count": 1,
  "summary": {},
  "evidence_review_required": false,
  "created_at": "2026-12-21T08:00:00Z",
  "updated_at": "2026-12-21T08:00:00Z"
}
```


### GET /api/v1/alerts/{alert_id}/events

Object bang chung theo projection SQL, field khac EventView.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| alert_id | path | Có |  |
| limit | query | Không | 50 |
| cursor | query | Không |  |


```http
GET /api/v1/alerts/22222222-2222-4222-8222-222222222222/events HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "items": [
    {
      "event_id": "22222222-2222-4222-8222-222222222222",
      "event_received_at": "2026-12-21T08:00:00Z",
      "relation_type": "trigger",
      "evidence_active": true,
      "matched_at": "2026-12-21T08:00:00Z",
      "invalidated_at": null,
      "invalidation_reason": null,
      "event_time": "2026-12-21T08:00:00Z",
      "effective_ts": "2026-12-21T08:00:00Z",
      "time_status": "parsed",
      "source_ip": "192.0.2.10",
      "hostname": "router-lab-1",
      "vendor": "cisco",
      "facility": 16,
      "severity": 3,
      "program": null,
      "mnemonic": "LINK-3-UPDOWN",
      "category": "link",
      "message": "Interface down",
      "attributes": {},
      "normalization_status": "success"
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```


### GET /api/v1/alerts/{alert_id}/history

Khi co lich su, item gom state_version, effective_at, recorded_at, actor, decision_source, reason_code, before_state, after_state, changed_event_locators.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| alert_id | path | Có |  |
| limit | query | Không | 50 |
| cursor | query | Không |  |


```http
GET /api/v1/alerts/22222222-2222-4222-8222-222222222222/history HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "items": [],
  "has_more": false,
  "next_cursor": null
}
```


### GET /api/v1/devices


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| status | query | Không |  |
| vendor | query | Không |  |
| q | query | Không |  |


```http
GET /api/v1/devices HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "items": [
    {
      "device_id": "22222222-2222-4222-8222-222222222222",
      "hostname": "router-lab-1",
      "allowed_ips": [
        "192.0.2.10"
      ],
      "status": "active",
      "vendor": "cisco",
      "description": "Nguon lab",
      "channels": [
        "udp"
      ],
      "token_prefix": null,
      "time_policy": {
        "timezone_name": "UTC",
        "reference_year": 2026,
        "clock_margin_ms": 500,
        "clock_verified": true,
        "verified_until": null
      },
      "interface_layer": null,
      "created_at": "2026-12-21T08:00:00Z",
      "updated_at": "2026-12-21T08:00:00Z"
    }
  ],
  "total": 1
}
```


### POST /api/v1/devices

Phan hoi cho admin trong local. Route yeu cau device.manage. Schema thanh cong duoc ghi trong OpenAPI, admin dung udp-sources cho nghiep vu UDP.


```http
POST /api/v1/devices HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "hostname": "router-lab-1",
  "allowed_ips": [
    "192.0.2.10"
  ],
  "channels": [
    "udp"
  ]
}
```


Response HTTP 403

```json
{
  "detail": {
    "code": "FORBIDDEN"
  }
}
```


Response thành công khi caller có quyền device.manage trong ngữ cảnh được hỗ trợ, HTTP 201

```json
{
  "device_id": "22222222-2222-4222-8222-222222222222",
  "hostname": "router-lab-1",
  "status": "active",
  "vendor": null,
  "description": null,
  "allowed_ips": [
    "192.0.2.10"
  ],
  "channels": [
    "udp"
  ],
  "token_prefix": "n42_dev_demo",
  "time_policy": {
    "timezone_name": "UTC",
    "reference_year": 2026,
    "clock_margin_ms": 500,
    "clock_verified": true,
    "verified_until": null
  },
  "interface_layer": null,
  "created_at": "2026-12-21T08:00:00Z",
  "updated_at": "2026-12-21T08:00:00Z",
  "device_token": "<token-chi-tra-khi-tao>"
}
```

### GET /api/v1/devices/{device_id}


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| device_id | path | Có |  |


```http
GET /api/v1/devices/22222222-2222-4222-8222-222222222222 HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "device_id": "22222222-2222-4222-8222-222222222222",
  "hostname": "router-lab-1",
  "allowed_ips": [
    "192.0.2.10"
  ],
  "status": "active",
  "vendor": "cisco",
  "description": "Nguon lab",
  "channels": [
    "udp"
  ],
  "token_prefix": null,
  "time_policy": {
    "timezone_name": "UTC",
    "reference_year": 2026,
    "clock_margin_ms": 500,
    "clock_verified": true,
    "verified_until": null
  },
  "interface_layer": null,
  "created_at": "2026-12-21T08:00:00Z",
  "updated_at": "2026-12-21T08:00:00Z"
}
```


### PATCH /api/v1/devices/{device_id}

Phan hoi cho admin trong local. Route yeu cau device.manage. Schema thanh cong duoc ghi trong OpenAPI, admin dung udp-sources cho nghiep vu UDP.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| device_id | path | Có |  |


```http
PATCH /api/v1/devices/22222222-2222-4222-8222-222222222222 HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "status": "disabled"
}
```


Response HTTP 403

```json
{
  "detail": {
    "code": "FORBIDDEN"
  }
}
```


Response thành công khi caller có quyền device.manage trong ngữ cảnh được hỗ trợ, HTTP 200

```json
{
  "device_id": "22222222-2222-4222-8222-222222222222",
  "hostname": "router-lab-1",
  "status": "disabled",
  "vendor": null,
  "description": null,
  "allowed_ips": [
    "192.0.2.10"
  ],
  "channels": [
    "udp"
  ],
  "token_prefix": "n42_dev_demo",
  "time_policy": {
    "timezone_name": "UTC",
    "reference_year": 2026,
    "clock_margin_ms": 500,
    "clock_verified": true,
    "verified_until": null
  },
  "interface_layer": null,
  "created_at": "2026-12-21T08:00:00Z",
  "updated_at": "2026-12-21T08:00:00Z"
}
```

### POST /api/v1/devices/{device_id}/rotate-token

Phan hoi cho admin trong local. Route yeu cau device.manage. Schema thanh cong duoc ghi trong OpenAPI, admin dung udp-sources cho nghiep vu UDP.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| device_id | path | Có |  |


```http
POST /api/v1/devices/22222222-2222-4222-8222-222222222222/rotate-token HTTP/1.1
Accept: application/json
```


Response HTTP 403

```json
{
  "detail": {
    "code": "FORBIDDEN"
  }
}
```


Response thành công khi caller có quyền device.manage trong ngữ cảnh được hỗ trợ, HTTP 200

```json
{
  "device_id": "22222222-2222-4222-8222-222222222222",
  "hostname": "router-lab-1",
  "token_prefix": "n42_dev_demo",
  "device_token": "<token-moi>",
  "rotated_at": "2026-12-21T08:00:00Z"
}
```

### GET /api/v1/events

Lich su dung from va to. Catch-up dung after, response items/next_after/has_more. Khong ket hop cursor va after.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| from | query | Có |  |
| to | query | Không |  |
| hostname | query | Không |  |
| severity | query | Không |  |
| vendor | query | Không |  |
| limit | query | Không | 50 |
| cursor | query | Không |  |
| after | query | Không |  |


```http
GET /api/v1/events?from=2026-12-21T08:00:00Z HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "items": [
    {
      "id": "22222222-2222-4222-8222-222222222222",
      "event_timestamp": "2026-12-21T08:00:00Z",
      "received_at": "2026-12-21T08:00:00Z",
      "source_ip": "192.0.2.10",
      "hostname": "router-lab-1",
      "facility": 16,
      "severity": 3,
      "vendor_severity": 3,
      "timestamp_origin": "PARSED",
      "interface": "GigabitEthernet0/1",
      "state": "DOWN",
      "severity_label": "ERROR",
      "vendor": "cisco",
      "program": null,
      "mnemonic": "LINK-3-UPDOWN",
      "category": "link",
      "message": "Interface GigabitEthernet0/1, changed state to down",
      "parse_status": "parsed"
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```



Ví dụ bắt kịp dữ liệu sau một cursor stream do Backend cấp

```http
GET /api/v1/events?from=2026-12-21T08:00:00Z&after=<cursor-backend>&limit=50 HTTP/1.1
```

Response HTTP 200 khi đã đọc hết phần mới

```json
{
  "items": [],
  "next_after": "<cursor-tiep-theo-backend-tra>",
  "has_more": false
}
```

Giữ nguyên filter khi dùng cursor. Tiếp tục gọi với next_after nếu has_more là true. Danh sách lịch sử có thể trả thêm next_after hoặc header X-Stream-Cursor khi event stream được bật và store hỗ trợ watermark.

### POST /api/v1/events/import-file

Multipart field file. success la so dong vao queue.


```http
POST /api/v1/events/import-file HTTP/1.1
Accept: application/json
```


Body multipart/form-data có field file với file text. Trình duyệt tự tạo boundary khi dùng FormData.

```typescript
const data = new FormData();
data.append('file', selectedFile);
await fetch('/api/v1/events/import-file', {
  method: 'POST', credentials: 'same-origin',
  headers: { 'X-CSRF-Token': csrfToken() }, body: data,
});
```


Response HTTP 200

```json
{
  "total": 3,
  "success": 2,
  "failed": 1,
  "error_lines": [
    3
  ]
}
```


### POST /api/v1/events/ingest

Dung X-Device-Token hoac Authorization: Bearer <device-token>. Local bat buoc registry, thiet bi active va kenh api. 201 xac nhan vao queue.


```http
POST /api/v1/events/ingest HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "raw_message": "<131>Dec 21 08:00:00 router-lab-1 %LINK-3-UPDOWN: Interface Gi0/1, changed state to down",
  "source": "REST_CLIENT"
}
```


Response HTTP 201

```json
{
  "status": "SUCCESS",
  "event_id": "22222222-2222-4222-8222-222222222222",
  "received_at": "2026-12-21T08:00:00Z"
}
```


### GET /api/v1/events/stream

SSE text/event-stream, cookie phien. Resume bang Last-Event-ID hoac after, cursor gan voi filter.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| from | query | Có |  |
| to | query | Không |  |
| hostname | query | Không |  |
| vendor | query | Không |  |
| severity | query | Không |  |
| after | query | Không |  |
| last-event-id | header | Không |  |


```http
GET /api/v1/events/stream?from=2026-12-21T08:00:00Z HTTP/1.1
Accept: text/event-stream
```


HTTP 200, Content-Type: text/event-stream. Khung dữ liệu minh họa cấu trúc batch. Khi có dữ liệu, items chứa các object event hoặc alert như response chi tiết tương ứng.

```text
event: ready
data: {"cursor":"<cursor-backend>"}

id: <cursor-backend>
event: events
data: {"items": [], "count": 0}

event: reset
data: {"code":"AUTH_EXPIRED"}

```


### GET /api/v1/events/{event_id}/raws


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| event_id | path | Có |  |
| received_at | query | Có |  |
| limit | query | Không | 50 |
| cursor | query | Không |  |


```http
GET /api/v1/events/22222222-2222-4222-8222-222222222222/raws?received_at=2026-12-21T08:00:00Z HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "event_id": "22222222-2222-4222-8222-222222222222",
  "event_received_at": "2026-12-21T08:00:00Z",
  "total": 1,
  "items": [
    {
      "raw_id": "11111111-1111-4111-8111-111111111111",
      "received_at": "2026-12-21T08:00:00Z",
      "ingest_source": "udp",
      "parse_status": "success",
      "parse_error": null,
      "is_creator": true,
      "source_ip": "192.0.2.10",
      "auth_method": null,
      "payload_encoding": "utf-8",
      "raw_payload": "<131>Dec 21 08:00:00 router-lab-1 link down",
      "payload_text": "<131>Dec 21 08:00:00 router-lab-1 link down",
      "payload_truncated": false,
      "original_payload_size": null
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```


### GET /api/v1/events/{id}

Bat buoc event_timestamp, nen gui received_at tu item.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| id | path | Có |  |
| event_timestamp | query | Có |  |
| received_at | query | Không |  |


```http
GET /api/v1/events/22222222-2222-4222-8222-222222222222?event_timestamp=2026-12-21T08:00:00Z HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "id": "22222222-2222-4222-8222-222222222222",
  "event_timestamp": "2026-12-21T08:00:00Z",
  "received_at": "2026-12-21T08:00:00Z",
  "source_ip": "192.0.2.10",
  "hostname": "router-lab-1",
  "facility": 16,
  "severity": 3,
  "vendor_severity": 3,
  "timestamp_origin": "PARSED",
  "interface": "GigabitEthernet0/1",
  "state": "DOWN",
  "severity_label": "ERROR",
  "vendor": "cisco",
  "program": null,
  "mnemonic": "LINK-3-UPDOWN",
  "category": "link",
  "message": "Interface GigabitEthernet0/1, changed state to down",
  "parse_status": "parsed"
}
```


### GET /api/v1/rules


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| limit | query | Không | 50 |
| cursor | query | Không |  |


```http
GET /api/v1/rules HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "items": [
    {
      "rule_key": "link-rule",
      "name": "Link rule",
      "enabled_revision": "1"
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```


### GET /api/v1/rules/{rule_key}/revisions

definition la object theo handler, gia tri trong vi du la minh hoa.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| rule_key | path | Có |  |
| limit | query | Không | 50 |
| cursor | query | Không |  |


```http
GET /api/v1/rules/link-rule/revisions HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "items": [
    {
      "id": "22222222-2222-4222-8222-222222222222",
      "rule_key": "link-rule",
      "version": "1",
      "name": "Link rule",
      "handler_key": "link_flap",
      "handler_revision": "1",
      "definition": {},
      "alert_severity": 3,
      "enabled": true,
      "activated_at": "2026-12-21T08:00:00Z",
      "created_at": "2026-12-21T08:00:00Z"
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```


### GET /api/v1/rules/{rule_key}/revisions/{version}

enabled la cau hinh DB, khong xac nhan worker da ap dung.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| rule_key | path | Có |  |
| version | path | Có |  |


```http
GET /api/v1/rules/link-rule/revisions/1 HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "id": "22222222-2222-4222-8222-222222222222",
  "rule_key": "link-rule",
  "version": "1",
  "name": "Link rule",
  "handler_key": "link_flap",
  "handler_revision": "1",
  "definition": {},
  "alert_severity": 3,
  "enabled": true,
  "activated_at": "2026-12-21T08:00:00Z",
  "created_at": "2026-12-21T08:00:00Z"
}
```


### GET /api/v1/statistics/events

Thong ke alert. severity nghiep vu CRITICAL/MAJOR/WARNING/INFO/DEBUG/UNKNOWN, khac severity event 0-7.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| from | query | Có |  |
| to | query | Có |  |
| bucket | query | Có |  |
| hostname | query | Không |  |
| vendor | query | Không |  |
| category | query | Không |  |
| severity | query | Không |  |


```http
GET /api/v1/statistics/events?from=2026-12-21T08:00:00Z&to=2026-12-21T09:00:00Z&bucket=1h HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "from": "2026-12-21T08:00:00Z",
  "to": "2026-12-21T09:00:00Z",
  "bucket": "1h",
  "points": [
    {
      "timestamp": "2026-12-21T08:00:00Z",
      "counts": {
        "CRITICAL": 0,
        "MAJOR": 0,
        "WARNING": 0,
        "INFO": 0,
        "DEBUG": 0,
        "UNKNOWN": 0
      },
      "total": 0
    }
  ],
  "summary": {
    "CRITICAL": 0,
    "MAJOR": 0,
    "WARNING": 0,
    "INFO": 0,
    "DEBUG": 0,
    "UNKNOWN": 0,
    "total": 0
  }
}
```


### GET /api/v1/udp-sources


```http
GET /api/v1/udp-sources HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
[
  {
    "device_id": "22222222-2222-4222-8222-222222222222",
    "hostname": "router-lab-1",
    "allowed_ips": [
      "192.0.2.10"
    ],
    "status": "active"
  }
]
```


### POST /api/v1/udp-sources


```http
POST /api/v1/udp-sources HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "hostname": "router-lab-1",
  "allowed_ips": [
    "192.0.2.10"
  ],
  "status": "active"
}
```


Response HTTP 201

```json
{
  "device_id": "22222222-2222-4222-8222-222222222222",
  "hostname": "router-lab-1",
  "allowed_ips": [
    "192.0.2.10"
  ],
  "status": "active"
}
```


### PATCH /api/v1/udp-sources/{device_id}


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| device_id | path | Có |  |


```http
PATCH /api/v1/udp-sources/22222222-2222-4222-8222-222222222222 HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "allowed_ips": [
    "192.0.2.20"
  ],
  "status": "disabled"
}
```


Response HTTP 200

```json
{
  "device_id": "22222222-2222-4222-8222-222222222222",
  "hostname": "router-lab-1",
  "allowed_ips": [
    "192.0.2.20"
  ],
  "status": "disabled"
}
```


### GET /api/v1/users

user.manage va dang nhap trong 5 phut gan nhat.


```http
GET /api/v1/users HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "items": [
    {
      "id": "11111111-1111-4111-8111-111111111111",
      "username": "noc-admin",
      "display_name": "Admin",
      "status": "active",
      "must_change_password": false,
      "created_at": "2026-12-21T08:00:00Z",
      "last_login_at": "2026-12-21T08:00:00Z",
      "roles": [
        "admin"
      ]
    }
  ]
}
```


### POST /api/v1/users

user.manage, dang nhap gan day. Cap admin thu hai tra 409 ADMIN_ALREADY_EXISTS.


```http
POST /api/v1/users HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "username": "noc-viewer",
  "display_name": "Viewer",
  "roles": [
    "viewer"
  ]
}
```


Response HTTP 201

```json
{
  "id": "22222222-2222-4222-8222-222222222222",
  "temporary_password": "<mat-khau-tam-do-backend-sinh>"
}
```


### POST /api/v1/users/{user_id}/disable

user.manage, dang nhap gan day. 409 INVALID_USER_STATE neu tu vo hieu hoa hoac vi pham bao ve admin cuoi.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| user_id | path | Có |  |


```http
POST /api/v1/users/11111111-1111-4111-8111-111111111111/disable HTTP/1.1
Accept: application/json
```


Response HTTP 200

```json
{
  "status": "disabled"
}
```


### PUT /api/v1/users/{user_id}/roles

user.manage, dang nhap gan day. ADMIN_ALREADY_EXISTS khi cap admin thu hai.


| Tham số | Vị trí | Bắt buộc | Mặc định |
| --- | --- | --- | --- |
| user_id | path | Có |  |


```http
PUT /api/v1/users/11111111-1111-4111-8111-111111111111/roles HTTP/1.1
Accept: application/json
```


Body request

```json
{
  "roles": [
    "viewer"
  ]
}
```


Response HTTP 200

```json
{
  "status": "updated"
}
```


### Lỗi dùng chung và cách xử lý

| HTTP | Ví dụ response | FE xử lý |
| --- | --- | --- |
| 401 | {"detail":{"code":"LOGIN_REQUIRED"}} | Mở đăng nhập. |
| 401 | {"detail":{"code":"INVALID_CREDENTIALS"}} | Báo thông tin đăng nhập không hợp lệ. |
| 403 | {"detail":{"code":"FORBIDDEN"}} | Báo thiếu quyền. |
| 403 | {"detail":{"code":"RECENT_LOGIN_REQUIRED"}} | Đăng nhập lại trước thao tác nhạy cảm. |
| 403 | {"detail":{"code":"INVALID_ORIGIN"}} | Kiểm tra origin. |
| 403 | {"detail":{"code":"CSRF_TOKEN_REQUIRED"}} | Kiểm tra cookie/header CSRF. |
| 404 | {"detail":{"code":"ALERT_NOT_FOUND"}} | Bản ghi không tồn tại, tải lại danh sách. |
| 409 | {"detail":{"code":"ALERT_STATE_CONFLICT","message":"<ly-do>"}} | Đọc alert mới trước khi thử lại. |
| 409 | {"detail":{"code":"ADMIN_ALREADY_EXISTS"}} | Đã tồn tại tài khoản admin. |
| 410 | {"detail":{"code":"CURSOR_EXPIRED","message":"<ly-do>"}} | Tải lại REST rồi mở stream với cursor mới. |
| 422 | {"detail":{"code":"INVALID_CURSOR"}} | Bỏ cursor cũ và tải lại với cùng filter. |
| 503 | {"detail":{"code":"AUTH_STORE_UNAVAILABLE"}} | Cho phép thử lại khi DB xác thực phục hồi. |

Validation có thể trả detail dạng mảng, xem ví dụ 422 ở phần UDP. Các route registry/ingest cũng có thể trả detail dạng chuỗi. HTTP 429 của ingest yêu cầu tuân thủ Retry-After nếu có, HTTP 413 yêu cầu giảm dung lượng bản tin hoặc file. SSE đã mở có thể gửi reset, FE đọc code trong data.

FastAPI còn cung cấp GET /openapi.json, GET /docs, GET /docs/oauth2-redirect và GET /redoc mặc định. Các endpoint này phục vụ schema JSON và trang tài liệu HTML.
