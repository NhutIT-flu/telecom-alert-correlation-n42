# Đặc tả: Giữ quyền admin, tách quyền thay đổi thiết bị

**Feature**: `005-admin-device-permission-separation`
**Created**: 2026-12-21
**Status**: Đã triển khai; ba file test liên quan chạy với PostgreSQL riêng: 34 passed, 0 skipped
**Input**: Tài khoản giám sát duy nhất giữ role `admin`; hệ thống nhận syslog và xử lý, không dùng tài khoản này để cấu hình thiết bị.

## Phạm vi

Giữ role `admin` cho tài khoản giám sát và giữ các quyền quản trị hiện có ngoài thao tác thay đổi thiết bị. Tách quyền thay đổi thiết bị khỏi role `admin`; tài khoản này vẫn được xem danh mục thiết bị lab nếu cần. API thiết bị phải từ chối thao tác tạo, cập nhật cấu hình và xoay token khi người dùng chỉ có role `admin`.

Phạm vi chỉ gồm repo backend `telecom-alert-correlation-n42`. Không thay đổi phần mô phỏng thiết bị hoặc UI test. Ingest syslog tiếp tục dùng danh tính/token thiết bị độc lập với phiên người dùng.

## User Scenarios & Testing

### US1 — Giám sát bằng tài khoản admin hiện tại (P1)

Người giám sát đăng nhập bằng role `admin` và truy cập các chức năng giám sát, quản lý tài khoản, xem log thô, xác nhận và đóng cảnh báo.

**Independent Test**: Dùng phiên local của user có role `admin`; các route giám sát và quản trị user được phép tiếp tục hoạt động theo policy hiện có.

**Acceptance Scenarios**:

1. Given user có role `admin` và phiên hợp lệ, When đọc event, alert, statistics, raw data hoặc stream, Then backend cho phép theo quyền tương ứng hiện có.
2. Given user có role `admin` và phiên hợp lệ, When thực hiện ACK/CLOSE hoặc quản lý user, Then backend cho phép theo policy tương ứng.
3. Given user có role `admin`, When đọc danh sách hoặc chi tiết thiết bị lab, Then backend cho phép đọc nếu quyền `device.read` còn được cấp.

### US2 — Không cho admin cấu hình thiết bị (P1)

Người giám sát không thể thay đổi danh mục hay thông tin xác thực thiết bị từ tài khoản giám sát.

**Independent Test**: Gửi request có phiên admin hợp lệ tới mọi route ghi của device registry; mỗi request bị từ chối trước khi store thay đổi dữ liệu hoặc cache.

**Acceptance Scenarios**:

1. Given user chỉ có role `admin`, When POST tạo thiết bị, Then backend trả 403 và không tạo thiết bị.
2. Given user chỉ có role `admin`, When PATCH cập nhật thiết bị, Then backend trả 403 và không cập nhật DB/cache.
3. Given user chỉ có role `admin`, When POST rotate-token, Then backend trả 403, token hiện tại không đổi và không trả token mới.
4. Given user không có phiên hoặc phiên hết hạn, When gọi route đọc/ghi thiết bị, Then backend trả 401.

### US3 — Không làm gián đoạn xác thực nguồn syslog (P1)

Thiết bị lab tiếp tục gửi syslog qua cơ chế xác thực thiết bị; quyền của tài khoản admin không thay thế token ingest.

**Independent Test**: Kiểm tra chính sách route ingest và device token; yêu cầu ingest thiếu/sai token vẫn bị từ chối trong local mode, token thiết bị hợp lệ được xử lý theo trạng thái/channel hiện có.

**Acceptance Scenarios**:

1. Given request ingest không có device token hợp lệ, When gọi REST ingest ở local mode, Then backend từ chối như hiện tại.
2. Given user có session admin nhưng không có token thiết bị, When gọi REST ingest, Then session người dùng không được coi là danh tính thiết bị.
3. Given token thiết bị hợp lệ cho thiết bị active và channel API bật, When ingest syslog, Then luồng ingest không phụ thuộc quyền quản lý device registry của user.

### US4 — Chỉ một tài khoản admin (P1)

Người vận hành tạo tài khoản admin đầu tiên bằng bootstrap. Sau đó hệ thống từ chối mọi cách cấp role `admin` cho tài khoản khác, kể cả hai yêu cầu đồng thời. Admin hiện tại vẫn có thể giữ role của mình; hệ thống không cho thu hồi hoặc khóa admin cuối cùng.

**Acceptance Scenarios**:

1. Given chưa có admin, When bootstrap tạo admin, Then tài khoản được tạo.
2. Given đã có admin, When bootstrap, tạo user hoặc đổi role để cấp thêm admin, Then thao tác bị từ chối và dữ liệu không đổi.
3. Given hai yêu cầu tạo admin đồng thời khi chưa có admin, When cả hai hoàn tất, Then chỉ một tài khoản được cấp role admin.

## Functional Requirements

- **FR-001**: Hệ thống MUST tiếp tục nhận diện người dùng qua phiên local và role `admin` hiện tại.
- **FR-002**: Role `admin` MUST giữ các quyền hiện có phục vụ giám sát, quản lý user và đọc thiết bị, ngoại trừ quyền thay đổi thiết bị được tách riêng.
- **FR-003**: Role `admin` MUST có `alert.ack` và `alert.close` để người giám sát xử lý cảnh báo.
- **FR-004**: Role `admin` MUST NOT tự cấp quyền tạo, cập nhật cấu hình hoặc xoay token thiết bị.
- **FR-005**: Mọi API ghi device registry MUST kiểm tra quyền riêng cho thao tác thay đổi thiết bị ở backend trước khi gọi store/cache.
- **FR-006**: API đọc device registry MUST tiếp tục yêu cầu xác thực và quyền đọc thiết bị.
- **FR-007**: Danh tính user session MUST NOT thay thế danh tính device token tại REST ingest.
- **FR-008**: Chế độ `prototype` MUST không được diễn giải là đã đáp ứng chính sách xác thực người dùng; phạm vi thay đổi này không tự đổi cấu hình deployment.
- **FR-009**: Từ chối quyền MUST không làm thay đổi DB, token thiết bị hoặc registry cache.
- **FR-010**: Hệ thống MUST chỉ cho phép một tài khoản giữ role `admin` chưa bị thu hồi qua tất cả đường cấp quyền của ứng dụng, kể cả yêu cầu đồng thời.
- **FR-011**: Hệ thống MUST từ chối cấp admin thứ hai bằng lỗi rõ ràng và giữ bảo vệ admin cuối cùng.

## Key Entities

- **User session**: Phiên local đã xác thực, gắn với user và tập permission được resolve từ role.
- **Admin role**: Role hiện tại, tiếp tục đại diện quyền quản trị ứng dụng; không còn bao hàm quyền sửa device registry.
- **Device registry permission**: Quyền đọc thiết bị và quyền thay đổi registry là hai quyền khác nhau. Quyền thay đổi cần được cấp độc lập với `admin`.
- **Device identity**: Token thiết bị dùng riêng cho ingest; tách biệt với user session.

## Success Criteria

- **SC-001**: 100% route POST/PATCH/rotate-token của device registry từ chối user chỉ có role `admin` trước khi thay đổi dữ liệu.
- **SC-002**: User `admin` vẫn truy cập thành công các chức năng giám sát và quản trị user được role này cho phép.
- **SC-003**: Các route GET device registry tiếp tục yêu cầu phiên xác thực và quyền đọc thiết bị.
- **SC-004**: Token/session người dùng không được chấp nhận thay cho device token ở REST ingest.
- **SC-005**: Không phát sinh thay đổi schema DB hoặc quyền deployment ngoài phạm vi tách permission ở backend.
- **SC-006**: User `admin` có thể ACK/CLOSE cảnh báo qua các route hiện có.
- **SC-007**: Khi hai yêu cầu cấp admin chạy đồng thời trên DB chưa có admin, đúng một tài khoản nhận role admin; các đường cấp admin tiếp theo đều bị từ chối.

## Assumptions

- Có một tài khoản giám sát duy nhất và tài khoản đó giữ role `admin`.
- Admin được phép đọc metadata thiết bị lab nhưng không được sửa metadata hay credential/token.
- Admin được phép xác nhận và đóng cảnh báo; `operator` vẫn giữ quyền này theo role hiện tại.
- Không có nhu cầu thêm user role quản lý thiết bị trong đợt này; permission thay đổi thiết bị được tách để có thể cấp riêng nếu cần về sau.
- Vai trò và scope thiết bị hiện tại không được mở rộng thành phân quyền theo từng nhóm thiết bị.

## Dependencies and Constraints

- Phụ thuộc vào session/RBAC local hiện có và route policy device/alert hiện có trong backend.
- Không phụ thuộc schema DB mới, thiết bị thật, UI test hoặc thay đổi cấu hình triển khai.
- Giữ default-deny cho route chưa có policy; permission được kiểm tra ở backend.
