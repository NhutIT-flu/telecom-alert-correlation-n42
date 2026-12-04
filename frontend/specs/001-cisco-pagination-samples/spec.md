# Feature Specification: Bộ dữ liệu mẫu phân trang cảnh báo Cisco (N42-75)

**Feature Branch**: `001-cisco-pagination-samples`

**Created**: 2026-12-04

**Status**: Draft

**Input**: User description: "Thực hiện thẻ Jira N42-75: Chuẩn bị bộ dữ liệu mẫu phân trang theo hợp đồng API Cisco (N42-62) cho FE và QA."

## Clarifications

### Session 2026-12-04

- Q: Định dạng của `next_cursor` trong dữ liệu mẫu phân trang N42-62? → A: Opaque base64-encoded JSON (ví dụ: `eyJ0cyI6Ii4uLiIsImlkIjoiLi4uIn0=`) để không lộ cấu trúc nội bộ nhưng vẫn xác định được điểm cắt trong kiểm thử (ghi nhận là giả định chờ BE2 xác nhận).
- Q: Quy tắc sắp xếp và tie-breaker khi các bản ghi trùng `event_timestamp`? → A: `event_timestamp DESC, id ASC` (mới nhất trước; nếu trùng `event_timestamp` thì `id` tăng dần) để đảm bảo phân trang ổn định qua ranh giới trang.
- Q: Cấu trúc `error response` mẫu theo hợp đồng N42-62? → A: Chuẩn `{ "error": { "code": "...", "message": "...", "details": ... } }` kèm HTTP 400/422 (ghi nhận là giả định chờ BE2 xác nhận theo N42-62).
- Q: Nơi lưu trữ file fixture JSON và bảng đối chiếu expected để dùng chung cho N42-34 (FE) và N42-73 (QA)? → A: Thư mục dùng chung ở root: `fixtures/n42-62/` (chứa các file JSON mẫu và `EXPECTED.md`).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Bộ mẫu phân trang 2 trang với bản ghi trùng timestamp (Priority: P1)

Nhóm Frontend (FE) và QA cần một bộ dữ liệu phản hồi mẫu gồm 2 trang liên tiếp (page 1 và page 2) tuân thủ đúng cấu trúc phân trang (`items`, `next_cursor`, `has_more`) và schema `EventView` của hợp đồng API Cisco (N42-62), sử dụng dữ liệu cảnh báo Cisco thực tế (port UP/DOWN, severity, hostname, interface, mnemonic, `timestamp_origin`). Trong bộ mẫu phải có ít nhất một nhóm bản ghi có cùng `event_timestamp` nằm ở ranh giới hoặc trong danh sách để kiểm chứng thứ tự sắp xếp ổn định, đảm bảo không bị mất hoặc lặp ID khi chuyển trang.

**Why this priority**: Đây là dữ liệu cốt lõi để FE phát triển và kiểm thử luồng phân trang (N42-34) cũng như QA đối soát tính toàn vẹn dữ liệu qua các trang (N42-73).

**Independent Test**: Có thể kiểm thử độc lập bằng cách nạp 2 trang mẫu vào giao diện/bộ kiểm thử và xác minh tổng số bản ghi, thứ tự ID, không trùng lặp và không thiếu sót ID nào.

**Acceptance Scenarios**:

1. **Given** bộ dữ liệu mẫu gồm page 1 và page 2 theo schema `EventView`, **When** người dùng hoặc hệ thống kiểm thử đọc lần lượt page 1 (`has_more = true`, `next_cursor != null`) rồi dùng `next_cursor` để đọc page 2 (`has_more = false`, `next_cursor = null`), **Then** toàn bộ ID thu được khớp 100% với danh sách ID và thứ tự mong đợi (expected), không có ID nào bị lặp hoặc bị bỏ sót.
2. **Given** nhóm bản ghi có cùng `event_timestamp` trong bộ mẫu, **When** sắp xếp và phân trang qua ranh giới page 1 và page 2, **Then** thứ tự các bản ghi trùng timestamp được giữ ổn định theo quy tắc tie-breaker đã định nghĩa.

---

### User Story 2 - Mẫu phản hồi trang rỗng và phản hồi lỗi (Priority: P2)

Nhóm FE và QA cần 1 mẫu phản hồi trang rỗng (`items` rỗng, `has_more = false`, `next_cursor = null`) và 1 mẫu phản hồi lỗi theo hợp đồng N42-62 để kiểm thử các trạng thái biên (empty state, error state) trên giao diện và luồng xử lý lỗi.

**Why this priority**: Đảm bảo giao diện và kiểm thử E2E xử lý đúng khi không có dữ liệu cảnh báo hoặc khi API trả về lỗi thay vì chỉ kiểm thử trường hợp có dữ liệu.

**Independent Test**: Có thể kiểm thử độc lập bằng cách nạp mẫu trang rỗng và mẫu lỗi vào luồng hiển thị của FE/QA và xác minh trạng thái hiển thị tương ứng.

**Acceptance Scenarios**:

1. **Given** mẫu phản hồi trang rỗng, **When** FE/QA xử lý phản hồi này, **Then** hệ thống nhận diện `items` có độ dài 0, `has_more = false`, `next_cursor = null` và hiển thị trạng thái không có dữ liệu.
2. **Given** mẫu phản hồi lỗi theo hợp đồng N42-62, **When** FE/QA xử lý phản hồi này, **Then** hệ thống nhận diện đúng mã lỗi/thông điệp lỗi theo cấu trúc hợp đồng.

---

### User Story 3 - Bảng đối chiếu expected, phiên bản hợp đồng và giả định (Priority: P2)

Nhóm FE, QA và BE2 (Thành) cần một tài liệu/bảng đối chiếu ghi rõ: danh sách ID và thứ tự mong đợi (expected) cho từng trang, phiên bản hợp đồng N42-62 đang áp dụng, và các giả định nếu còn điểm chờ BE2 xác nhận/duyệt, để tái sử dụng trực tiếp trong N42-34 (FE) và N42-73 (QA).

**Why this priority**: Giúp đồng bộ kỳ vọng giữa FE, QA và BE2, tránh hiểu nhầm về thứ tự sắp xếp hoặc định dạng trường khi kiểm tra API lab và E2E.

**Independent Test**: Có thể kiểm thử độc lập bằng cách đối chiếu trực tiếp bảng expected với 2 trang mẫu và xác nhận mọi ID, thứ tự, phiên bản hợp đồng và giả định đều được ghi nhận đầy đủ.

**Acceptance Scenarios**:

1. **Given** tài liệu đối chiếu đi kèm bộ mẫu, **When** FE (N42-34) hoặc QA (N42-73) sử dụng để kiểm tra API lab / E2E, **Then** họ có thể tra cứu ngay danh sách ID, thứ tự mong đợi của từng trang, phiên bản hợp đồng và các điểm giả định cần lưu ý.

---

### Edge Cases

- Trường hợp các bản ghi có cùng `event_timestamp` nằm vắt ngang ranh giới giữa page 1 và page 2: thứ tự phải ổn định nhờ tie-breaker (ví dụ theo `id`) để không bị lặp hoặc mất bản ghi khi phân trang bằng cursor.
- Trường hợp trang cuối cùng (page 2) có `has_more = false` và `next_cursor = null`.
- Trường hợp trang rỗng trả về `items: []`, `has_more: false`, `next_cursor: null`.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Bộ dữ liệu mẫu PHẢI cung cấp 2 trang phản hồi liên tiếp (page 1 và page 2) tuân thủ cấu trúc phân trang (`items`, `next_cursor`, `has_more`) và schema `EventView` của hợp đồng N42-62.
- **FR-002**: Dữ liệu trong `items` PHẢI là dữ liệu cảnh báo Cisco giả lập (bao gồm thông tin port UP/DOWN, severity, hostname, interface, mnemonic, `timestamp_origin`), không chứa credential, log thật hoặc thông tin thiết bị production.
- **FR-003**: Bộ dữ liệu mẫu PHẢI có ít nhất một nhóm bản ghi trùng `event_timestamp` (khuyến nghị đặt tại ranh giới giữa page 1 và page 2) để kiểm chứng tính ổn định của sắp xếp và phân trang.
- **FR-004**: Bộ dữ liệu mẫu PHẢI bao gồm 1 mẫu phản hồi trang rỗng (`items: []`, `has_more: false`, `next_cursor: null`).
- **FR-005**: Bộ dữ liệu mẫu PHẢI bao gồm 1 mẫu phản hồi lỗi theo cấu trúc `{ "error": { "code": "...", "message": "...", "details": ... } }` (HTTP 400/422) của hợp đồng N42-62.
- **FR-006**: Tài liệu đối chiếu (`EXPECTED.md`) PHẢI ghi rõ danh sách ID và thứ tự mong đợi (`event_timestamp DESC, id ASC`) cho từng trang, phiên bản hợp đồng đang áp dụng, và các giả định nếu còn điểm chờ BE2 (Thành) xác nhận/duyệt.
- **FR-007**: Bộ mẫu và bảng đối chiếu PHẢI được lưu tại thư mục dùng chung `fixtures/n42-62/` để tái sử dụng trực tiếp trong N42-34 (FE) và N42-73 (QA).

### Key Entities *(include if feature involves data)*

- **EventView**: Bản ghi cảnh báo Cisco đã chuẩn hóa theo hợp đồng N42-62, chứa các trường định danh (`id`), thời gian (`event_timestamp`, `timestamp_origin`), mức độ (`severity`), thiết bị (`hostname`, `interface`), mã sự kiện (`mnemonic`) và trạng thái cổng (port UP/DOWN).
- **PaginatedResponse**: Cấu trúc phản hồi phân trang gồm danh sách `items` (các `EventView`), `next_cursor` (chuỗi hoặc `null`) và `has_more` (boolean).
- **ErrorResponse**: Cấu trúc phản hồi lỗi theo hợp đồng N42-62.
- **ExpectedComparisonTable**: Bảng đối chiếu ghi nhận thứ tự ID mong đợi của từng trang, phiên bản hợp đồng và các giả định.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% các trường trong 2 trang mẫu, trang rỗng và mẫu lỗi khớp với schema `EventView` và cấu trúc phân trang/lỗi của hợp đồng N42-62.
- **SC-002**: 0 bản ghi bị mất hoặc bị lặp ID khi duyệt từ page 1 sang page 2, kể cả với nhóm bản ghi trùng `event_timestamp`.
- **SC-003**: Tài liệu đối chiếu liệt kê đầy đủ 100% ID và thứ tự mong đợi của cả 2 trang, kèm phiên bản hợp đồng và danh sách giả định chờ BE2 xác nhận.
- **SC-004**: FE (N42-34) và QA (N42-73) có thể sử dụng trực tiếp bộ mẫu và bảng đối chiếu mà không cần tự tạo lại dữ liệu giả lập.

## Assumptions

- Hợp đồng API Cisco (N42-62) sử dụng phân trang dạng cursor (`items`, `next_cursor`, `has_more`) và schema `EventView` như đã mô tả trong `n42-ai-kit/docs/INTERFACES.md` (phiên bản đề xuất v0.9 hoặc phiên bản mới nhất được chốt với BE2).
- Khi các bản ghi có cùng `event_timestamp`, quy tắc sắp xếp phụ (tie-breaker) mặc định là sắp xếp ổn định theo `id` (tăng dần hoặc giảm dần theo quy ước của BE2); điểm này sẽ được ghi rõ trong mục giả định để BE2 (Thành) xác nhận.
- Dữ liệu sử dụng hoàn toàn là dữ liệu giả lập (mock/synthetic data), tuân thủ quy định repo không đưa dữ liệu production hay thông tin nhạy cảm vào mã nguồn.
