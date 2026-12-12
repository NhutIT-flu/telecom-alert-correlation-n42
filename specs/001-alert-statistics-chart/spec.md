# Đặc tả tính năng: Biểu đồ thống kê cảnh báo (N42-41)

**Feature Branch**: `feature/N42-41-realtime-chartjs`

**Created**: 2026-12-09

**Status**: Draft

**Input**: Jira `N42-41` (`[FE] [Giao diện] - Hiển thị biểu đồ thống kê cảnh báo`) và tài liệu Confluence (`Đặc tả API và cấu trúc dữ liệu trao đổi`, `Đặc tả ca kiểm thử`).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Xem biểu đồ thống kê cảnh báo theo thời gian và mức độ (Priority: P1)

Người vận hành mở màn hình Dashboard để quan sát xu hướng số lượng cảnh báo (`AlertEvent`) theo từng khoảng thời gian (`bucket`) và phân loại theo mức độ nghiêm trọng (`CRITICAL`, `MAJOR`, `WARNING`, `INFO`, `DEBUG`, `UNKNOWN`).

**Why this priority**: Đây là chức năng cốt lõi của thẻ N42-41, giúp người vận hành nắm bắt nhanh tình trạng mạng và mức độ cảnh báo theo thời gian.

**Independent Test**: Có thể kiểm thử độc lập bằng dữ liệu mẫu (mock) hoặc API `GET /api/v1/statistics/events` với bộ lọc `from`, `to`, `bucket` xác định, đối chiếu giá trị từng điểm và tổng số trên biểu đồ với dữ liệu đầu vào (`TC-UI-001`).

**Acceptance Scenarios**:

1. **Given** hệ thống có dữ liệu thống kê cảnh báo hợp lệ trong khoảng `[from, to)`, **When** người vận hành mở màn hình hoặc chọn khoảng thời gian và `bucket`, **Then** biểu đồ hiển thị đúng trục thời gian (UTC quy đổi nhất quán), nhãn và số lượng cảnh báo theo từng mức độ (`CRITICAL` đỏ, `MAJOR` cam, `WARNING` vàng, `INFO` xanh, v.v.).
2. **Given** biểu đồ đang hiển thị dữ liệu, **When** đối chiếu tổng số và giá trị từng khoảng với phản hồi API/dữ liệu mẫu, **Then** các giá trị khớp chính xác và không nhầm lẫn giữa `event` và `incident`.

---

### User Story 2 - Xử lý trạng thái tải, rỗng, lỗi và thao tác bàn phím (Priority: P1)

Khi mạng chậm, không có dữ liệu hoặc API trả lỗi, người vận hành vẫn nhận được phản hồi rõ ràng trên giao diện mà không bị hiểu nhầm dữ liệu.

**Why this priority**: Đáp ứng trực tiếp yêu cầu chất lượng `TC-UI-006` và tiêu chí hoàn thành của `N42-41` (tránh thay lỗi bằng số `0` gây hiểu nhầm).

**Independent Test**: Mô phỏng các trạng thái phản hồi chậm, mảng rỗng, và mã lỗi HTTP (`400`, `401`, `403`, `404`, `422`, `429`, `500`, `503`) để kiểm tra UI hiển thị đúng trạng thái và hỗ trợ điều hướng bàn phím/focus.

**Acceptance Scenarios**:

1. **Given** yêu cầu API đang xử lý, **When** màn hình chờ phản hồi, **Then** hiển thị trạng thái đang tải (`loading`) rõ ràng.
2. **Given** khoảng thời gian đã chọn không có cảnh báo nào (dữ liệu bằng `0` hoặc rỗng), **When** API trả về thành công, **Then** hiển thị trạng thái rỗng (`empty`) rõ ràng, không gây hiểu nhầm là lỗi.
3. **Given** API trả về lỗi hoặc mất kết nối, **When** giao diện xử lý lỗi, **Then** hiển thị thông báo lỗi phù hợp (hoặc dữ liệu cũ kèm cảnh báo trạng thái lỗi nếu có), tuyệt đối không thay thế lỗi bằng giá trị `0` và không hiển thị dữ liệu cũ như kết quả mới của bộ lọc vừa chọn.
4. **Given** người vận hành sử dụng bàn phím, **When** di chuyển qua các điều khiển lọc thời gian/làm mới, **Then** thứ tự focus và thao tác bàn phím hoạt động đầy đủ.

---

### User Story 3 - Tự động làm mới theo hợp đồng và dọn dẹp khi rời màn hình (Priority: P2)

Biểu đồ tự động làm mới dữ liệu theo tần suất cấu hình (polling) và dừng mọi yêu cầu nền khi người vận hành đóng hoặc chuyển khỏi màn hình.

**Why this priority**: Đảm bảo dữ liệu cập nhật kịp thời cho vận hành nhưng không tạo quá nhiều yêu cầu nền hoặc rò rỉ bộ nhớ/request.

**Independent Test**: Bật màn hình, quan sát chu kỳ gọi API theo cấu hình, sau đó unmount component và xác nhận không còn request nào được gửi đi.

**Acceptance Scenarios**:

1. **Given** màn hình biểu đồ đang mở, **When** hết chu kỳ làm mới theo cấu hình, **Then** hệ thống gọi lại API thống kê với tham số hiện tại.
2. **Given** người vận hành chuyển sang màn hình khác hoặc đóng tab/component, **When** component unmount, **Then** timer làm mới bị hủy và các request đang chờ (nếu có) được hủy bỏ (`AbortController`).

---

### Edge Cases

- **Dữ liệu bằng 0 hoặc khoảng thời gian thiếu:** Biểu đồ vẫn giữ trục thời gian liên tục hoặc hiển thị trạng thái rỗng phù hợp, không bị vỡ layout.
- **Đổi khoảng thời gian liên tục (nhiều request chồng nhau):** Request cũ phải được hủy hoặc bỏ qua kết quả khi request mới hơn đã được gửi, tránh race condition làm hiển thị dữ liệu cũ.
- **Lệch múi giờ:** Tham số `from`, `to` gửi lên API phải là UTC (`Z` hoặc `+00:00`, `from < to`, nửa khoảng `[from, to)`), hiển thị nhãn trên UI nhất quán theo múi giờ người dùng.
- **Hợp đồng API chưa sẵn sàng (N42-39 còn `To Do`):** Trước khi BE2 hoàn tất `N42-39`, FE sử dụng lớp mock dữ liệu tuân thủ đúng lược đồ `AlertEvent` / OpenAPI `review.2` và tách biệt khỏi UI qua `api.js`.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Hệ thống MUST hiển thị biểu đồ thống kê cảnh báo theo thời gian (`bucket`) và mức độ (`severity`) bằng thư viện Chart.js.
- **FR-002**: Hệ thống MUST tách biệt tầng gọi API (`api.js`) khỏi UI component, sử dụng React function component + hooks.
- **FR-003**: Hệ thống MUST ánh xạ đúng enum mức độ nghiệp vụ (`CRITICAL`, `MAJOR`, `WARNING`, `INFO`, `DEBUG`, `UNKNOWN`), không dùng số Syslog thô.
- **FR-004**: Hệ thống MUST hỗ trợ đầy đủ 3 trạng thái: đang tải (`loading`), rỗng (`empty`), và lỗi (`error`), không thay thế lỗi bằng số `0`.
- **FR-005**: Hệ thống MUST hủy request cũ khi người dùng đổi bộ lọc nhanh và dừng polling/request khi component unmount.
- **FR-006**: Hệ thống MUST tuân thủ hợp đồng `GET /api/v1/statistics/events` với `from`, `to` (UTC, `from < to`) và `bucket` (hoặc mock tương ứng khi `N42-39` chưa sẵn sàng).

### Key Entities *(include if feature involves data)*

- **AlertStatisticsPoint**: Một điểm dữ liệu trên trục thời gian, gồm mốc thời gian (`timestamp` / `bucketStart`) và số lượng cảnh báo theo từng `severity`.
- **StatisticsQuery**: Tham số truy vấn gồm `from` (UTC), `to` (UTC), `bucket` (khoảng gộp).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Giá trị từng khoảng thời gian và tổng số trên biểu đồ khớp 100% với dữ liệu mẫu / phản hồi API (`TC-UI-001`).
- **SC-002**: Tất cả các trạng thái `loading`, `empty`, `error` và thao tác bàn phím hoạt động đúng theo `TC-UI-006`, không hiển thị số `0` giả khi API lỗi.
- **SC-003**: Không còn request nền nào được gửi sau khi rời màn hình biểu đồ.

## Assumptions

- API `GET /api/v1/statistics/events` thuộc thẻ `N42-39` hiện đang ở trạng thái `To Do`, nên giai đoạn đầu sẽ dùng mock data/mock API đúng lược đồ để phát triển và kiểm thử UI.
- Không tự ý thêm endpoint ngoài hợp đồng OpenAPI `review.2`; nếu thiếu trường dữ liệu sẽ trao đổi với TL/BE2.
