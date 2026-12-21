# Nghiên cứu: Tách quyền thay đổi thiết bị khỏi admin

**Feature**: [spec.md](spec.md)
**Date**: 2026-12-21

## R1 — Role hiện tại và route policy

**Decision**: Giữ role `admin`, nhưng bỏ permission `device.manage` khỏi tập permission của role. Giữ `device.read`. API device registry tiếp tục map GET sang quyền đọc; các method ghi sang quyền quản lý riêng.

**Rationale**: Người dùng yêu cầu giữ admin và không cấu hình thiết bị. Route policy đã phân biệt đọc với ghi, nên tách tập permission giải quyết mục tiêu mà không đổi route/API contract.

**Alternatives considered**: Tạo role supervisor mới; không chọn vì người dùng yêu cầu giữ role admin hiện tại. Ẩn nút trên UI; không đủ vì quyền phải được kiểm tra backend. Xóa toàn bộ device API; không chọn vì admin vẫn có nhu cầu xem danh mục thiết bị lab.

## R1a — Quyền xử lý cảnh báo

**Decision**: Bổ sung `alert.ack` và `alert.close` cho role `admin`, giữ các quyền này trên `operator`.

**Rationale**: Người giám sát duy nhất cần xử lý cảnh báo; role admin hiện tại chưa có hai permission này. Quyết định được người dùng xác nhận trong bước clarify.

**Alternatives considered**: Giữ nguyên admin và không cho ACK/CLOSE; không đáp ứng nhu cầu giám sát đã làm rõ.

## R2 — Permission quản lý thiết bị

**Decision**: Giữ `device.manage` là permission độc lập, nhưng không gán mặc định cho role `admin`. Chưa tạo role/grant mới trong feature này.

**Rationale**: Giữ tên permission hiện tại giảm thay đổi policy; tách permission khỏi role admin làm cho thao tác ghi bị từ chối. Không có nhu cầu quản lý thiết bị trong phạm vi hiện tại.

**Alternatives considered**: Đổi tên thành `device.configure`; không cần thiết vì behavior hiện tại đã map mutation vào `device.manage`.

## R3 — Lưu trữ và ingest

**Decision**: Không đổi DB schema, token thiết bị, cache registry hay contract ingest.

**Rationale**: Quyết định là ánh xạ permission ở backend. Device token là danh tính máy và vẫn được kiểm tra độc lập.

## R4 — Xác minh

**Decision**: Bổ sung kiểm tra policy theo role/route trong test suite hiện có và dùng quickstart để chạy xác minh.

**Rationale**: Acceptance phụ thuộc cả quyền được giữ và quyền bị thu hồi; cần kiểm tra cả hai phía cùng side effect.

## R5 — Một admin duy nhất

**Decision**: Dùng cùng khóa giao dịch cho bootstrap, provision và đổi role; từ chối khi role `admin` còn hiệu lực trên tài khoản khác. Không tự sửa dữ liệu admin đã có.

**Rationale**: Kiểm tra chỉ bằng câu lệnh đếm trước khi ghi có thể cho hai yêu cầu đồng thời cùng tạo admin. Khóa giao dịch tuần tự hóa các đường cấp quyền trong ứng dụng.
