# Contract: Phân quyền device registry

## User routes in local auth mode

| Method/route | Permission | Kết quả với user chỉ có role `admin` |
|---|---|---|
| `GET /api/v1/devices` | `device.read` | Cho phép |
| `GET /api/v1/devices/{device_id}` | `device.read` | Cho phép |
| `POST /api/v1/devices` | `device.manage` | 403 |
| `PATCH /api/v1/devices/{device_id}` | `device.manage` | 403 |
| `POST /api/v1/devices/{device_id}/rotate-token` | `device.manage` | 403 |

Phiên chưa đăng nhập hoặc hết hạn trả 401 cho mọi route trên. Thiếu permission trả 403 trước route handler, không thực hiện DB write/cache refresh, không phát token mới.

## Alert actions

`POST /api/v1/alerts/{alert_id}/ack` yêu cầu `alert.ack`; `POST /api/v1/alerts/{alert_id}/close` yêu cầu `alert.close`. Role `admin` được cấp cả hai permission để người giám sát xử lý cảnh báo. Giữ kiểm tra phiên, Origin, CSRF và expected version hiện hành.

## Single-admin account policy

Bootstrap và `POST /api/v1/users` / `PUT /api/v1/users/{user_id}/roles` chỉ được cấp role `admin` khi chưa có admin khác. API trả `409` với `detail.code=ADMIN_ALREADY_EXISTS` nếu đã có admin. Quy tắc áp dụng cả khi hai request chạy đồng thời; không tự sửa dữ liệu admin cũ.

## Ingest identity boundary

`POST /api/v1/events/ingest` dùng device token qua `X-Device-Token` hoặc Bearer. User cookie không thay thế token thiết bị. Giữ kiểm tra token, trạng thái thiết bị và channel hiện hành.

## Error contract

- `401 LOGIN_REQUIRED`: không có phiên hợp lệ.
- `403 FORBIDDEN`: phiên hợp lệ nhưng thiếu permission route.
- Không thay đổi schema response thành công hoặc payload route.
