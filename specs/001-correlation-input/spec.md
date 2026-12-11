# Feature Specification: Hợp đồng đầu vào module tương quan

**Feature Branch**: `001-correlation-input` (tên đặc tả; chưa tạo nhánh Git)

**Created**: 2026-11-25

**Updated**: 2026-11-30

**Status**: Draft — phương án trình leader duyệt, chưa triển khai

**Input**: User description: "Viết spec cho phần đầu vào của module gom nhóm/tương quan/rule."

**Ranh giới**: Đặc tả này sở hữu điều kiện bàn giao sự kiện đã chuẩn hóa từ [nhóm giám sát](../external-interfaces/monitoring.md) sang [002](../002-rule-engine/spec.md). Nơi lưu do [nhóm dữ liệu](../external-interfaces/storage.md) sở hữu; thuật toán LinkFlap do [003](../003-link-flap/spec.md) sở hữu. Không định nghĩa lại parser, ngưỡng, vòng đời hoặc frontend.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Rule nhận sự kiện cùng nghĩa (Priority: P1)

Người thiết kế rule muốn một hiện tượng mạng có cùng tên trường, kiểu và ý nghĩa dù log đến từ Cisco hay Juniper.

**Why this priority**: Sai nghĩa field làm gom nhóm và cảnh báo sai dù thuật toán đúng.

**Independent Test**: Đối chiếu mẫu Cisco XRv đã gán nhãn tại ranh giới bàn giao. Kiểm chứng tương đương giữa các hãng khi bổ sung adapter và mẫu của hãng tiếp theo.

**Acceptance Scenarios**:

1. **Given** hai log cùng nghĩa trạng thái interface, **When** chuẩn hóa và bàn giao, **Then** chúng có cùng loại sự kiện và cùng quy ước field nghiệp vụ.
2. **Given** lớp tín hiệu chưa xác minh, **When** bàn giao, **Then** không tự điền `physical` để LinkFlap nhận nhầm.

---

### User Story 2 - Xét đủ đầu vào theo từng rule (Priority: P1)

Người thiết kế rule muốn sự kiện thiếu field riêng của một rule vẫn có thể được rule khác đánh giá.

**Why this priority**: Một syslog có thể liên quan nhiều rule với yêu cầu khác nhau.

**Independent Test**: Cho một event thiếu field LinkFlap qua hai rule có yêu cầu khác nhau.

**Acceptance Scenarios**:

1. **Given** event đúng loại nhưng thiếu `interface_name`, **When** xét LinkFlap, **Then** không tạo nhóm giả và ghi lý do; rule khác đủ field vẫn được xét.
2. **Given** không rule nào đăng ký loại event, **When** xét, **Then** ghi kết quả không khớp, không coi là lỗi thực thi.
3. **Given** bản tin có lớp tín hiệu được xác định là `protocol`, **When** dispatcher xét LinkFlap, **Then** ghi nhận bản tin nằm ngoài phạm vi của LinkFlap, kể cả khi thiếu trường khác mà LinkFlap cần.
4. **Given** sự kiện vật lý đủ điều kiện LinkFlap nhưng thiếu `target_ip`, **When** dispatcher xét, **Then** LinkFlap vẫn nhận sự kiện.

---

### User Story 3 - Không kết thúc sai khi thiếu căn cứ (Priority: P1)

Người giám sát muốn kết luận khoảng yên chỉ xảy ra khi các đầu vào liên quan đã được xét và khả năng quan sát được chứng minh.

**Why this priority**: Log chưa đọc hoặc không định danh được có thể che giấu lần chuyển mới.

**Independent Test**: Thử log chưa chốt, sai thời gian và thiếu khóa nhóm trước deadline.

**Acceptance Scenarios**:

1. **Given** event liên quan còn chờ chốt, **When** đến deadline, **Then** nhóm bị ảnh hưởng chưa được kết luận phục hồi.
2. **Given** log có thể thuộc thiết bị nhưng không xác định interface, **When** xét khoảng yên, **Then** phạm vi không chắc chắn được đánh dấu, không tự tính là yên.
3. **Given** log có giờ phát sinh nhưng thiếu múi giờ, **When** parser quy đổi được một thời điểm duy nhất nhờ cấu hình đã xác minh và lưu căn cứ, **Then** LinkFlap có thể dùng thời gian suy ra nếu các kiểm tra thời gian của nguồn đạt yêu cầu.
4. **Given** bản tin chỉ có giờ hệ thống nhận hoặc giờ nguồn còn mơ hồ, **When** dispatcher xét LinkFlap, **Then** bản tin vẫn tra cứu được, có lý do thiếu thời gian đáng tin và được kiểm tra khả năng ảnh hưởng đến kết thúc cảnh báo.
5. **Given** bản tin thiếu dữ liệu có thể ảnh hưởng đến kết thúc LinkFlap và đã được đánh dấu `processed`, **When** đến hạn kết thúc trong lúc điều kiện chặn vẫn còn hiệu lực, **Then** cảnh báo liên quan vẫn `active` và lý do chặn truy vết được theo sự kiện.
6. **Given** một lượt nhận đang chờ hoặc lỗi chuẩn hóa có thể ảnh hưởng LinkFlap, **When** kiểm tra deadline, **Then** timer giữ chặn theo phạm vi có căn cứ, lượt nhận vẫn truy được và handler chưa nhận sự kiện cho lượt đó.

---

### User Story 4 - Truy vết kết quả bàn giao (Priority: P2)

Người kiểm thử cần biết vì sao event được xét, chưa chốt, không thuộc rule hoặc thiếu dữ liệu, kể cả sau restart.

**Why this priority**: Không có alert không đồng nghĩa rule đã xử lý thành công.

**Independent Test**: So khớp ID, lý do và tiến độ trước/sau worker restart.

**Acceptance Scenarios**:

1. **Given** event thiếu field của một rule, **When** rule đó bỏ qua, **Then** có mã lý do ổn định gắn với event/rule và raw không đổi.
2. **Given** đánh giá chưa commit, **When** worker restart, **Then** event vẫn cần xét và không bị báo hoàn tất.

### Edge Cases

- `events.normalization_status=partial`: rule đủ field vẫn được xét; rule khác có lý do riêng.
- Field cũ và chuẩn mâu thuẫn, hoặc lớp tín hiệu không rõ: không chọn tùy tiện.
- Thiếu device, interface alias chưa xác minh hoặc tên interface trùng giữa thiết bị: không tạo nhóm chung giả.
- Thời gian thiếu, quá tương lai hoặc mâu thuẫn: không dùng giờ nhận hay ID để giả thứ tự nguồn.
- Event chưa chốt hoặc backlog chưa đọc: không ghi đã xử lý hay tính im lặng là khoảng yên.
- Quan sát trạng thái lặp vẫn được bàn giao nếu rule cần baseline/tính bù.
- Lịch sử search-only và replay chủ động không trộn với live.
- JSON đã chuẩn hóa không được giả là raw syslog thiết bị.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Module MUST chỉ nhận sự kiện đã lưu bền vững, có ID ổn định và trạng thái chuẩn hóa đủ điều kiện xét; raw tiếp tục truy vết được.
- **FR-002**: Hợp đồng MUST phân biệt dữ liệu tối thiểu để lưu bản tin, dữ liệu bắt buộc trong bản bàn giao và dữ liệu cần cho từng rule. Bản bàn giao MUST phân biệt ID, loại event, scope, device, thời gian sinh/nhận, căn cứ thời gian và field nghiệp vụ. Loại event, thiết bị hoặc giờ phát sinh chưa biết phải được biểu diễn rõ và có lý do khi thiếu dữ kiện chuẩn hóa.
- **FR-003**: Mỗi loại event MUST có quy ước tên field, kiểu và enum chung giữa các hãng khi ngữ nghĩa tương đương; chi tiết hãng không giả làm field chung.
- **FR-004**: `interface_state_change` MUST chỉ sử dụng `interface_name` không rỗng, `interface_state` thuộc `UP/DOWN` và `interface_layer` thuộc `physical/protocol` khi có căn cứ; không tự điền field thiếu để đạt điều kiện rule.
- **FR-005**: Điều kiện đủ MUST được xét theo từng rule: loại event, field cần, field tạo nhóm, scope và yêu cầu thời gian; không áp một bộ field cho mọi rule.
- **FR-006**: Một event MUST được xét bởi mọi rule liên quan trong lượt; thiếu field cho một rule MUST không chặn rule khác. Mỗi revision liên quan được xét tối đa một lần trong lượt.
- **FR-007**: Kết quả đầu vào theo event/rule MUST phân biệt áp dụng, không thuộc rule, thiếu/mâu thuẫn và chưa đủ căn cứ; thiếu đầu vào không được ghi thành handler thành công. Khi các rule đủ dữ liệu đã xét xong, event có thể hoàn tất với diagnostic của rule thiếu dữ liệu; guard ảnh hưởng timer MUST được lưu bền vững trước khi coi event hoàn tất.
- **FR-008**: Khóa nhóm MUST chỉ lấy field đã xác minh; không gộp NULL, alias chưa xác minh, interface trùng tên ở thiết bị khác hoặc lớp tín hiệu khác nghĩa.
- **FR-009**: Rule thời gian MUST dùng thời gian sinh có căn cứ. Thời gian suy ra chỉ đủ cho LinkFlap khi bản tin có thành phần giờ nguồn, ngữ cảnh nguồn đã xác minh xác định được một thời điểm duy nhất, căn cứ được lưu để truy vết và kết quả qua kiểm tra thời gian của nguồn. Giờ nhận và event ID không được dùng thay thế giờ sinh.
- **FR-010**: Event chưa đủ chốt MUST giữ chưa hoàn tất; event/backlog liên quan chưa xét MUST chặn kết luận khoảng yên của phạm vi ảnh hưởng.
- **FR-011**: Đầu vào thiếu/mâu thuẫn có thể ảnh hưởng timer MUST có diagnostic về mức chắc chắn và phạm vi; không tự coi là không có thay đổi trạng thái.
- **FR-012**: Phạm vi chặn MUST thu hẹp theo căn cứ có được: nhóm nếu đủ khóa, thiết bị nếu chỉ biết thiết bị, nguồn/scope nếu chỉ biết nguồn. Không có căn cứ thu hẹp thì báo phạm vi chưa chứng minh và chặn kết luận liên quan.
- **FR-013**: Hệ thống MUST có mã lý do ổn định cho thiếu thiết bị/field nhóm, enum hoặc lớp mâu thuẫn, thời gian không rõ, chưa chốt, scope không được xét và loại event không được rule hỗ trợ; không sửa raw.
- **FR-014**: Event chuẩn hóa một phần MUST được xét bởi rule đủ dữ liệu. Lượt nhận không chuẩn hóa được MUST vẫn tìm kiếm được và không được ghi là đã tham gia rule.
- **FR-015**: Chỉ đánh dấu hoàn tất sau khi kết quả, diagnostic cần giữ, state/alert và tiến độ có hiệu lực nhất quán; restart hoặc xét lại cùng ID không tạo kết quả kép.
- **FR-016**: Lịch sử mặc định chỉ tra cứu; replay chủ động MUST có scope riêng, không làm bằng chứng cho live.
- **FR-017**: Hợp đồng MUST phân biệt thuộc tính lưu bền vững với bản có kiểu đưa cho rule; đổi cách lưu/tối ưu sau này không tạo hai nguồn chuẩn mâu thuẫn.
- **FR-018**: Hệ thống MUST thống kê được số event theo kết quả bàn giao, mã lý do và tuổi tồn đọng để phân biệt không khớp với chưa thể xét.
- **FR-019**: Bản bàn giao MUST dùng định danh sự kiện chuẩn hóa. Rule MUST chỉ xét `events`; trước timer, engine MUST dùng coverage/backlog do nhóm tiếp nhận và chuẩn hóa công bố để biết luồng event đã đầy đủ và an toàn, không đọc raw trực tiếp.

### Key Entities *(include if feature involves data)*

- **Lượt nhận**: Bản gốc và kết quả chuẩn hóa của một lần tiếp nhận. Có thể đang chờ hoặc chưa có sự kiện tương ứng.
- **Sự kiện đã lưu**: Kết quả chuẩn hóa truy vết được về lượt nhận, với định danh bàn giao, scope và trạng thái xét luật theo hợp đồng nhóm dữ liệu.
- **Bản bàn giao**: Cách nhìn có kiểu của event đã lưu, không phải bản sao lưu trữ thứ hai.
- **Schema loại sự kiện**: Quy ước tên, kiểu, enum và ý nghĩa field theo `event_type`.
- **Yêu cầu rule**: Loại event, field, nhóm và căn cứ thời gian do handler 002 khai báo.
- **Kết quả kiểm tra đầu vào**: Nhãn và mã lý do theo event/rule, khác kết luận cảnh báo.
- **Phạm vi quan sát an toàn**: Nhóm/thiết bị/nguồn hoặc scope có căn cứ để xét timer theo 002/nhóm giám sát.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Với ít nhất 40 mẫu Cisco XRv đã gán nhãn cho prototype, 100% field chung và giá trị chưa biết khớp schema mong đợi. Phân loại sai lớp hoặc trạng thái không được gây cảnh báo giả.
- **SC-002**: Với ít nhất 100 event và 5 rule có yêu cầu khác nhau, 100% rule liên quan được xét một lần hoặc có lý do đúng nhãn; thiếu field của một rule không làm bỏ rule khác.
- **SC-003**: Với 1.000 nhóm interface có tên trùng giữa thiết bị, 100% event đủ định danh vào đúng nhóm; không có nhóm NULL/alias suy đoán.
- **SC-004**: Mọi ca thử chưa chốt, backlog, thiếu thời gian/khóa nhóm và mất quan sát đều không tạo kết luận phục hồi sai; lý do và phạm vi chặn khớp nhãn.
- **SC-005**: Tại các điểm gián đoạn trước/sau ghi kết quả, 100% event đã lưu tiếp tục đúng; xét lại cùng ID 10 lần không tạo kết quả nghiệp vụ kép.
- **SC-006**: Trên tải thử LinkFlap của 003, báo cáo riêng nhận→đủ chốt, đủ chốt→hiển thị và số event chờ/thiếu căn cứ; mục tiêu lab của 002 chưa là SLA được chốt.
- **SC-007**: Với 100% event bị bỏ qua/trì hoãn trong bộ thử, người kiểm thử truy được ID, rule, mã lý do và phạm vi ảnh hưởng mà không phải đoán từ việc thiếu alert.
- **SC-008**: Toàn bộ ca thử về thời gian suy ra có căn cứ, thiếu hoặc mâu thuẫn căn cứ và chỉ có giờ nhận đều cho đúng kết quả bàn giao. Ca không đủ căn cứ không được tính vào cửa sổ LinkFlap.
- **SC-009**: Khi nguồn chuẩn hóa chưa chứng minh được coverage hoặc còn backlog có thể ảnh hưởng deadline, 100% ca thử không kết luận khoảng yên; handler chỉ nhận event đã bàn giao. Raw lỗi được nhóm tiếp nhận/chuẩn hóa truy vết ngoài module rule.

## Assumptions

- Đây là thiết kế prototype để leader duyệt, chưa có implementation hoặc SLA đã nghiệm thu.
- Phần khác sở hữu thu thập, lưu raw và chuẩn hóa theo nhóm dữ liệu/giám sát; module này không nhận UDP/API/tệp trực tiếp hay parse raw.
- `attributes` là dữ liệu lưu trong event; `fields` là bản chiếu có kiểu cho rule, không phải cột/bảng hoặc nguồn chuẩn thứ hai.
- Tên mã lý do và cách ghi diagnostic cụ thể được chốt ở thiết kế kỹ thuật; các loại kết quả và khả năng truy vết là bắt buộc.
- Trong prototype, FR-012 xử lý sơ bộ bản tin thiếu dữ liệu: lưu lý do và duy trì chặn timer trong phạm vi ảnh hưởng khi còn thiếu căn cứ. Luồng có dữ liệu và điều kiện quan sát đủ vẫn kết thúc theo LinkFlap 003.
- Rule nghiệp vụ triển khai trong đợt prototype đầu là LinkFlap. Hợp đồng engine vẫn cho phép nhiều rule; các ca dùng nhiều rule trong tài liệu là kiểm chứng khả năng mở rộng bằng handler thử, không là cam kết triển khai 5 rule nghiệp vụ.
- Log quá đệm 3 giây được tính bù trong vùng ảnh hưởng có thể chứng minh của LinkFlap; ngoài vùng có diagnostic rõ, không sửa cảnh báo đã đóng.
- Lỗi code/checkpoint không đọc được làm dừng tiến độ tương quan, giữ event chưa hoàn tất và báo sức khỏe lỗi; không lặng lẽ bỏ rule.
- Cấu hình rule do nhóm phát triển công bố dưới dạng phiên bản trong prototype; người giám sát chỉ xem rule, không đăng ký loại log hoặc sửa tham số qua giao diện.
- Module rule chỉ nhận event đã chuẩn hóa với `event_id` ổn định. Engine xử lý lại cùng `event_id` theo FR-015 và không tự xét lại event đã hoàn tất chỉ vì quan hệ raw–event ở upstream thay đổi. LinkFlap chỉ đếm lần đổi trạng thái theo 003.

## Phạm vi phát triển sau prototype

- Xử lý lại syslog thiếu trường để xác định interface và tính lại đoạn lịch sử bị ảnh hưởng, có lưu dấu vết quyết định.
- Dùng syslog hợp lệ mới của từng interface để xác lập lại mốc quan sát an toàn và gỡ chặn timer cho đúng nhóm.
- Hiển thị lý do chưa thể xác nhận hết flap trên giao diện giám sát. Chi tiết bảo toàn điều kiện quan sát nằm trong [hợp đồng xử lý đầu vào](contracts/input-disposition.md#xử-lý-sau-prototype).
