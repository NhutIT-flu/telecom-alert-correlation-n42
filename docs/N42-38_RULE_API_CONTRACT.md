# N42-38 — Hợp đồng API đọc cấu hình rule v1

## Phạm vi và truy cập

Quyết định trong phiên làm việc: database là nguồn cấu hình duy nhất; API chỉ đọc, không có API tạo/sửa/xóa/validate/kích hoạt. Không có prefix admin hoặc hệ thống phân quyền riêng trong ticket này. Nguồn biên soạn sau khởi tạo là DB, không dùng rules.yaml.

Mặc định các route rule không được đăng ký, kể cả trong OpenAPI. Chỉ operator lab bật `N42_ENABLE_RULE_READ_API=true`; Compose chuyển biến này vào app. `N42_API_DATABASE_DSN` là DSN riêng cho API trong Compose; chạy trực tiếp dùng N42_DATABASE_DSN hoặc DATABASE_URL. Kết nối mỗi request dùng READ ONLY và không sở hữu advisory lock worker.

Flag là quyết định triển khai, không phải xác thực hoặc phân quyền người dùng. Chỉ bật trong mạng/host lab đã kiểm soát truy cập; triển khai có nhiều người dùng ngoài lab cần hợp đồng xác thực/phân quyền chung được review riêng. Không tự thay đổi quyền của các API ingest hiện có. Health API hoạt động khi rule API tắt hoặc thiếu DSN.

## Routes và response

| Method/path | Response 200 |
|---|---|
| GET /api/v1/rules | Page logical rule: rule_key, name, enabled_revision (string hoặc null) |
| GET /api/v1/rules/{rule_key}/revisions | Page revision detail của một logical rule |
| GET /api/v1/rules/{rule_key}/revisions/{version} | Một revision detail |

Page: `{items,next_cursor,has_more}`. Limit mặc định 50, trong 1..100. Cursor opaque gắn với collection; thứ tự rule_key theo collation C, revision theo (version collation C,id), version là chuỗi. Collection rỗng trả 200, cursor sai/sai collection trả 422. Rule hoặc revision không tồn tại trả 404. Thiếu DSN/mất DB trả 503 với `detail.code=RULE_STORE_UNAVAILABLE`, không lộ connection/credential. Khi tắt API, request rule trả 404.

Revision detail: id UUID, rule_key/version/name, handler_key/handler_revision, definition JSON object, alert_severity (0..7 hoặc null), enabled bool, activated_at (timestamp UTC hoặc null cho draft), created_at UTC.

`enabled`/`enabled_revision` phản ánh cấu hình được yêu cầu trong bảng rules. Nó không xác nhận một worker/scope đã áp dụng. Worker lưu publication thực sự đã chấp nhận trong pipeline_runtime_status.details.accepted_registry theo scope. Không cung cấp runtime_version khi chưa có acknowledgment.

Không đăng ký method ghi. POST/PUT/PATCH/DELETE vào resource có thật trả 405; đường /activate hoặc /reload không tồn tại trả 404. GET không đổi registry, receipt, checkpoint hoặc vòng đời alert. OpenAPI runtime sinh từ các DTO/route này và chỉ có ba operation GET khi được bật.

## Acceptance

Test tại tests/test_rule_read_api.py chứng minh default-off, opt-in, thiếu DSN, response, pagination/cursor, empty/not-found/unavailable và không có operation ghi. Query DB thật kiểm tại tests/test_n42_38_reload.py. Contract này nằm trong PR để reviewer có thể đối chiếu trực tiếp, thay cho tài liệu kế hoạch ngoài repo.
