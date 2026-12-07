# Feature Specification: BGP Peer Down kéo dài

**Feature Branch**: Chưa tạo nhánh riêng N42-65; thư mục đặc tả độc lập với nhánh Git.

**Created**: 2026-12-03

**Status**: Draft — chưa triển khai hoặc nghiệm thu.

**Input**: User description: "Thiết kế lại rule BGP Down để tránh tạo cảnh báo ngay từ một DOWN; chờ 30 giây quan sát an toàn, hồi phục bằng Established, kế thừa engine và vòng đời. Viết specs theo nội dung đã thảo luận."

**Truy vết**: N42-65 / KB-05; FR-09, FR-13, AC-05, AC-06. Phạm vi này thay ví dụ đếm 3 DOWN/5 phút trong TC-COR-009. Jira và baseline QA chưa được tự động cập nhật; phải đồng bộ trước triển khai/nghiệm thu.

## Clarifications

### Session 2026-12-03

- Q: Sau khoảng mất dữ liệu không thể dựng lại, có cần DOWN mới để bắt đầu chờ 30 giây không? → A: Có. Chờ DOWN mới thuộc đoạn quan sát an toàn; DOWN cũ không đủ để lập hạn mới. Established mới kết thúc lần theo dõi cũ.
- Q: Bản đầu nghiệm thu với log qua parser hay chỉ sự kiện chuẩn hóa giả lập? → A: Nghiệm thu toàn luồng với Cisco lab, gồm parser DOWN và Established; chỉ bật định dạng Cisco đã kiểm chứng. Juniper và các hãng khác ngoài phạm vi nghiệm thu bản đầu.

- Q: Người giám sát được CLOSE trong điều kiện nào? → A: Chỉ khi hệ thống đã xác nhận và commit recovered; engine/Lifecycle kiểm tra trạng thái DB hiện hành trong cùng giao dịch ghi, không chấp nhận active hoặc snapshot cũ. Đây là ràng buộc chung cho mọi rule.

- Q: DOWN do shutdown/reset chủ động có bắt đầu chờ cảnh báo không? → A: Có. Mọi DOWN hợp lệ đều bắt đầu chờ 30 giây, không tự loại hoặc hạ mức theo nguyên nhân. Giữ lý do nguồn và nội dung gốc để điều tra; không suy bảo trì từ log DOWN.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Lọc gián đoạn thoáng qua (Priority: P1)

Người giám sát chỉ muốn nhận cảnh báo khi peer được báo DOWN và chưa ghi nhận hồi phục sau 30 giây quan sát an toàn.

**Why this priority**: Một DOWN có thể là bản tin duy nhất của gián đoạn dài; chờ số log có thể bỏ sót, còn cảnh báo ngay tạo nhiễu.

**Independent Test**: Phát các chuỗi DOWN/Established với giờ nguồn cố định, nguồn lành mạnh và đối chiếu số cảnh báo/thời điểm hiệu lực.

**Acceptance Scenarios**:

1. **Given** DOWN t=0, **When** Established t=29, **Then** không tạo cảnh báo; giữ quan sát để tra cứu.
2. **Given** DOWN t=0, **When** Established đúng t=30, **Then** xét sự kiện trước hạn cùng mốc và không tạo cảnh báo.
3. **Given** DOWN t=0 và quan sát đủ căn cứ, **When** chốt t=30 mà chưa có Established đến mốc đó, **Then** tạo đúng một cảnh báo Major hiệu lực t=30, ghi riêng thời điểm phát hiện thực tế.
4. **Given** DOWN t=0,10,20, **When** chốt t=30, **Then** hạn vẫn 30, chỉ một lần phát sinh và các báo cáo bổ sung là bằng chứng cùng đợt.
5. **Given** DOWN 0 và Established 31, **When** xử lý cả chuỗi kể cả sau backlog, **Then** giữ phát sinh hiệu lực 30 rồi hồi phục 31; không bỏ đợt chỉ vì lúc xử lý đã nhận hồi phục.
6. **Given** DOWN hợp lệ với lý do shutdown chủ động, reset chủ động, hết hold timer hoặc chưa rõ, **When** qua cùng điều kiện chờ 30 giây an toàn không có Established, **Then** đều phát sinh Major; giữ lý do nguồn, không tự loại hoặc hạ mức. Nếu hồi phục trước/đúng hạn thì không alert như các ca khác.
7. **Given** bản tin chỉ bổ sung lý do cho một DOWN đã biết và không tự xác nhận thêm quan sát phiên, **When** chuẩn hóa/bàn giao, **Then** bổ sung truy vết theo contract, không tạo một lần gián đoạn mới chỉ từ bản tin lý do.

---

### User Story 2 - Hồi phục và tái phát giữ quyền xử lý (Priority: P1)

Người giám sát muốn giữ ACK khi mạng hồi phục và nhận diện đúng đợt tái phát.

**Why this priority**: Hồi phục phiên và đóng công việc là hai việc độc lập.

**Independent Test**: Dùng alert đã ACK, phát Established rồi DOWN mới; kiểm tra trước/sau CLOSE.

**Acceptance Scenarios**:

1. **Given** active/acknowledged, **When** Established hợp lệ, **Then** recovered/acknowledged cùng ID và có evidence hồi phục.
2. **Given** recovered chưa closed, **When** DOWN mới chỉ 29 giây rồi Established, **Then** giữ recovered và ACK, không tái kích hoạt.
3. **Given** recovered chưa closed, **When** DOWN mới đủ 30 giây an toàn, **Then** active cùng ID, giữ ACK, ghi đợt mới.
4. **Given** closed, **When** đợt mới đủ hạn, **Then** tạo alert mới; bản closed bất biến.
5. **Given** chưa có alert, **When** Established hoặc Established lặp, **Then** chỉ ghi trạng thái nền, không tạo alert/recovery giả.
6. **Given** active hoặc UI còn hiện recovered nhưng hệ thống đã commit tái phát active, **When** yêu cầu CLOSE, **Then** từ chối, không đổi trạng thái hay ghi lịch sử đóng thành công. Chỉ recovered hiện hành và actor có quyền mới CLOSE được; retry closed không thêm history. ACK đồng thời với hồi phục phải giữ được cả hai thay đổi.

---

### User Story 3 - Phân biệt mất quan sát với gián đoạn (Priority: P1)

Người giám sát cần thấy lý do thiếu căn cứ thay vì nhận kết luận từ khoảng mất dữ liệu.

**Why this priority**: Thiếu log hồi phục có thể do pipeline lỗi.

**Independent Test**: Tạo gap, backlog, lỗi thời gian quanh hạn rồi phục hồi nguồn.

**Acceptance Scenarios**:

1. **Given** DOWN 0, gap 10–40 không dựng lại được, **When** an toàn từ 40 và chưa có Established, **Then** không cảnh báo tại 30 hoặc 70 chỉ dựa trên DOWN cũ; giữ trạng thái chưa đủ căn cứ. Nếu có DOWN mới tại 50 trong đoạn quan sát an toàn, hạn mới là 80; Established mới trước/đúng 80 hủy lần chờ. Giữ gap và bằng chứng cũ để tra cứu.
2. **Given** hạn 30 và còn dữ liệu trước hạn chưa xử lý, **When** đồng hồ qua hạn, **Then** trì hoãn kết luận; nếu xử lý được Established 20 thì không alert.
3. **Given** thời gian không rõ, clock chưa xác minh hoặc hai trạng thái trái ngược cùng timestamp thiếu sequence, **When** xét hạn, **Then** giữ diagnostic/guard, không đoán thứ tự nhận hoặc phát sinh/hồi phục từ dữ liệu mơ hồ.
4. **Given** gap được dựng lại đầy đủ, **When** lịch sử chứng minh điều kiện tại hạn gốc, **Then** có thể kết luận hiệu lực tại hạn gốc với audit và thời điểm ghi thực tế.

---

### User Story 4 - Log trễ, retry và khôi phục có thể giải thích (Priority: P2)

Người giám sát muốn giữ lịch sử đúng khi dữ liệu đến trễ hoặc hệ thống khởi động lại.

**Why this priority**: Thứ tự nhận khác nhau không được tạo bản trùng hoặc sửa lịch sử đã đóng.

**Independent Test**: Hoán vị thời điểm nhận và dừng/khôi phục lúc chờ, active và recovered.

**Acceptance Scenarios**:

1. **Given** alert hiệu lực 30 chưa closed, **When** Established 20 đến trễ và đủ history, **Then** tính bù, giữ ID và audit; nếu activation cũ không còn chứng minh được và chưa có kết thúc hợp lệ thì giữ alert, đặt cờ cần xem xét theo 002, không tự RECOVER/CLOSE/xóa chỉ từ việc thiếu trigger. Sau đó, nếu rebuild đầy đủ đến frontier F≥30 xác nhận Established20 là trạng thái cuối và không guard/backlog/ambiguity hoặc DOWN mới hơn, hệ thống resolve review và recovered tại F với audit riêng; giữ ID/ACK, rồi người có quyền mới CLOSE được. Thiếu căn cứ giữ active/review.
2. **Given** DOWN 0 và Established 40 đã xử lý, **When** DOWN 20 đến trễ, **Then** thêm evidence đợt cũ, không tái kích hoạt ở hiện tại.
3. **Given** alert closed, **When** log trễ xung đột, **Then** giữ alert/evidence/history và ghi xung đột riêng.
4. **Given** đang chờ hoặc active, **When** restart/retry cùng event/hạn, **Then** giữ hạn/đợt/ID/ACK và không thêm kết quả trùng.
5. **Given** thiếu history hoặc vượt phạm vi tính bù có thể chứng minh, **When** xét correction, **Then** ghi rõ thiếu căn cứ/ngoài phạm vi; không giả như đã dựng lại đầy đủ.

---

### User Story 5 - Tách đúng phiên và truy vết được lý do (Priority: P2)

Người giám sát cần các phiên độc lập và phân biệt số báo cáo DOWN với số đợt gián đoạn.

**Why this priority**: Gom sai có thể hồi phục nhầm phiên.

**Independent Test**: Dùng cùng peer ở nhiều thiết bị/instance/scope và xem bằng chứng.

**Acceptance Scenarios**:

1. **Given** cùng IP peer khác device/instance, **When** DOWN một nhóm và Established nhóm khác, **Then** không tác động chéo.
2. **Given** thiếu peer/device/instance có căn cứ, **When** nhận event, **Then** lưu lý do, không gom nhóm unknown/default giả.
3. **Given** một đợt dưới hạn và hai đợt đủ hạn, **When** reviewer xem kết quả, **Then** nhận diện đúng hai đợt cảnh báo, báo cáo DOWN, evidence và lý do lọc đợt ngắn.
4. **Given** cùng phiên trong live/replay, **When** hồi phục ở replay, **Then** live không đổi.

### Edge Cases

- Biên 29/30/31 giây dùng độ chính xác giờ nguồn; không làm tròn để đổi kết quả.
- DOWN lặp không kéo dài hạn; Established lặp không tạo đợt/audit giả.
- Gap không dựng lại được vô hiệu hóa lần chờ dựa trên DOWN trước gap; chỉ DOWN mới trong đoạn quan sát an toàn được bắt đầu hạn mới. Event có giờ nguồn nằm trong/trước gap dù đến sau cũng không phải DOWN mới. Established có căn cứ sau gap kết thúc lần theo dõi cũ. Alert đã active trước gap giữ active/ACK/ID, không tự recover hoặc lập lại alert vì gap.
- Chỉ một DOWN vẫn đủ bắt đầu theo dõi nếu nguồn xác nhận peer down; không yêu cầu thêm log hoặc baseline Established trước đó.
- Active im lặng không tự hồi phục; sức khỏe nguồn hiển thị riêng.
- Identity chưa đủ phân biệt nhiều session cùng peer: chặn bật nguồn đó cho đến khi định danh đủ.
- Đổi revision, cold-load, retry và dọn state không được làm mất hạn/ranh giới hoặc quyền người giám sát.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Rule MUST chờ 30 giây quan sát an toàn sau DOWN trước khi ACTIVATE; bản đầu mức Major. Một DOWN chỉ bắt đầu theo dõi.
- **FR-002**: Thời gian chờ MUST là tham số nguyên dương có phiên bản; không dùng số log/retry/chuyển trạng thái làm ngưỡng. Thay revision theo engine chung.
- **FR-003**: Nhóm MUST phân biệt scope, device, routing instance và peer IP chuẩn hóa; default instance chỉ dùng khi có căn cứ, không áp dụng khi identity thiếu.
- **FR-004**: Đầu vào MUST là DOWN/Established chuẩn hóa từ format xác minh, có ID/locator, identity, giờ nguồn/căn cứ và phiên bản nguồn. Không tự coi trạng thái kết nối trung gian là DOWN/hồi phục. Với DOWN, giữ nguyên lý do nguồn và phân loại shutdown chủ động, reset chủ động, hết hold timer hoặc chưa rõ khi có căn cứ; thiếu/mơ hồ lý do không làm DOWN đủ các trường khác bị loại. Chỉ suy lý do từ định dạng đã xác minh, không suy người thao tác hoặc bảo trì từ trạng thái DOWN. Bản tin chỉ nêu lý do dùng loại diagnostic riêng, không tự là quan sát DOWN mới; normalizer chỉ gắn locator observation khi profile chứng minh quan hệ nhân quả và có duy nhất một observation đúng phiên/nguồn. Thiếu căn cứ thì giữ diagnostic không liên kết, không đổi state hoặc tạo guard giả cho một bản tin đã được xác nhận chỉ là diagnostic.
- **FR-005**: Dữ liệu thiếu/mâu thuẫn MUST được giữ kèm lý do/guard; không lấy giờ nhận thay giờ nguồn hoặc đoán điều kiện từ dữ liệu tự do.
- **FR-006**: Mọi DOWN hợp lệ MUST bắt đầu/tiếp tục cùng chính sách chờ, gồm shutdown/reset chủ động và nguyên nhân không rõ; không tự loại hay hạ mức theo lý do. DOWN đầu MUST đặt hạn; DOWN lặp bổ sung evidence không reset hạn. Established trước/đúng hạn MUST kết thúc lần chờ không alert.
- **FR-007**: Hạn MUST được xét cả khi không có log mới, chỉ khi watermark/clock/coverage/backlog/guard đủ an toàn theo 002. Event đúng hạn xét trước timer cùng mốc.
- **FR-008**: Sau gap không dựng lại được, lần chờ chưa phát sinh MUST chuyển thành chưa đủ căn cứ, không lập hạn mới từ DOWN cũ. Chỉ DOWN có giờ nguồn thuộc đoạn quan sát an toàn sau gap mới bắt đầu hạn mới bằng giờ DOWN đó cộng thời gian chờ cấu hình. Established hợp lệ sau gap kết thúc lần theo dõi cũ. Giữ gap và bằng chứng cũ để audit; không báo gián đoạn liên tục xuyên gap. Alert đã active giữ tín hiệu/ACK/ID cho đến recovery có căn cứ, không tạo thêm alert vì gap.
- **FR-009**: Active gặp Established hợp lệ tiếp theo MUST đề nghị RECOVER tại giờ nguồn, giữ ACK/ID. Im lặng/dọn state không tự RECOVER; recovery không tự ACK/CLOSE.
- **FR-010**: DOWN sau hồi phục MUST chờ đủ hạn mới tái kích hoạt. Trước CLOSE giữ ID/ACK; sau CLOSE tạo alert mới khi đủ điều kiện và giữ closed bất biến.
- **FR-011**: Log trễ MUST dùng tính bù 002, đủ baseline/ngữ cảnh và xét mọi kết luận bị ảnh hưởng; thiếu history, ngoài horizon hoặc thứ tự mơ hồ phải có lý do. Không cam kết dựng lại mọi lịch sử; horizon/giới hạn được cụ thể hóa ở kế hoạch.
- **FR-012**: Correction MUST có before/after, evidence, mốc hiệu lực/ghi; activation không còn đủ căn cứ mà chưa kết thúc hợp lệ phải giữ alert/ID và cờ review, không tự xóa/đóng/phục hồi. Nếu có Established hợp lệ là trạng thái cuối được chứng minh bằng rebuild đầy đủ đến frontier không trước activation cũ, hệ thống MUST giải quyết review theo thao tác nội bộ của Lifecycle, RECOVER tại frontier và giữ audit/ACK; không tạo recovery trước activation. Thiếu bằng chứng giữ review và chặn CLOSE. Closed conflict chỉ diagnostic.
- **FR-013**: Đầu ra MUST nêu phiên, Major, revision, DOWN đầu đợt, hạn, thời điểm phát hiện, hồi phục nếu có, evidence và căn cứ/gap quan sát. Đầu ra MUST giữ lý do nguồn và phân loại nguyên nhân có căn cứ hoặc chưa rõ. Không kết luận mất lưu lượng, nguyên nhân vật lý hoặc bảo trì được phê duyệt chỉ từ BGP log.
- **FR-014**: Số báo cáo DOWN MUST tách số đợt đủ điều kiện; recovery không tăng số DOWN, đợt dưới hạn không tăng số đợt cảnh báo. event_count là tổng locator đã liên kết trong lịch sử; số evidence/trigger hiện hành riêng có thể0 sau correction.
- **FR-015**: Retry/restore MUST giữ hạn/ranh giới/owner/ACK/CLOSE; state, evidence, history và tiến độ cùng hiệu lực theo 002. Không nhân đôi sự kiện/hạn hoặc phát tác động trung gian khi rebuild.
- **FR-016**: Rule MUST kế thừa đệm 3 giây, lịch, lifecycle và dọn chung; không cộng đệm riêng. Đang chờ hạn/active phải bảo toàn; recovered chưa closed chỉ evict khi đủ guard chung. 30 giây là điều kiện hiệu lực, không là SLA hiển thị.
- **FR-017**: Bản đầu MUST nghiệm thu toàn luồng bằng log Cisco lab: tiếp nhận, parser/chuẩn hóa DOWN và Established của cùng phiên, lưu sự kiện, đánh giá rule, cảnh báo/evidence/history và hồi phục. Chỉ bật định dạng Cisco đã kiểm chứng identity/time/coverage/lifecycle; kiểm thử sự kiện chuẩn hóa riêng không thay thế nghiệm thu toàn luồng. Replay MUST tách live và có điểm kết thúc/phạm vi quan sát rõ. Juniper và hãng khác ngoài phạm vi nghiệm thu bản đầu.
- **FR-018**: Trước triển khai/nghiệm thu MUST đồng bộ N42-65, KB-05, TC-COR-009 và RTM theo phạm vi mới; không xem spec như PASS hoặc bằng chứng parser/migration đã bàn giao.

### Key Entities *(include if feature involves data)*

- **Phiên BGP**: thiết bị, routing instance, peer và scope có identity xác minh.
- **Quan sát phiên**: DOWN/Established, ID/locator, giờ nguồn/căn cứ, phiên bản chuẩn hóa; DOWN có lý do nguồn nguyên bản và phân loại có căn cứ hoặc chưa rõ, không bắt buộc biết nguyên nhân để xét thời gian chờ.
- **Đợt gián đoạn**: DOWN đầu, thời gian chờ/đoạn an toàn, hạn, evidence và hồi phục.
- **Cảnh báo BGP**: các đợt đủ hạn trước CLOSE, mức độ/revision, tín hiệu/workflow độc lập, cờ review.
- **Bằng chứng/lịch sử**: trigger/supporting/recovery, căn cứ chốt thời gian, correction, mốc hiệu lực/ghi và actor thao tác người.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% chuỗi lab hồi phục trước/đúng 30 không alert; vượt hạn và đủ quan sát có đúng một phát sinh mỗi đợt với hạn hiệu lực đúng; cùng kết quả cho shutdown/reset chủ động, hết hold timer và nguyên nhân chưa rõ, giữ đúng lý do nguồn mà không loại/hạ mức (US1; FR-001/002/004/006/007).
- **SC-002**: 100% ca DOWN lặp giữ hạn đầu, recovery giữ ACK; tái phát trước/sau CLOSE cho đúng ID/lịch sử và không cho CLOSE active (US 2; FR-009/010/014).
- **SC-003**: 100% ca gap/backlog/clock/thứ tự không an toàn không kết luận sai; gap 10–40 không dựng lại được và DOWN 0 không phát sinh chỉ từ DOWN cũ; DOWN mới 50 có hạn 80 nếu quan sát an toàn liên tục (US 3; FR-005/007/008).
- **SC-004**: 100% bộ log trễ/restart/retry cho kết quả có giải thích hoặc lý do thiếu căn cứ, không bản trùng và không sửa closed (US 4; FR-011/012/015/016).
- **SC-005**: 100% ca khác device/instance/peer/scope độc lập; thiếu identity không tạo nhóm giả (US 5; FR-003/004/017).
- **SC-006**: Reviewer đối chiếu đúng phiên, lý do tạo/lọc/hồi phục và số báo cáo/đợt trên toàn bộ fixture chuẩn; mỗi kết luận truy được evidence, revision và mốc hiệu lực/ghi. Bộ Cisco lab MUST chứng minh toàn luồng ít nhất đợt ngắn dưới hạn, đợt đủ hạn rồi hồi phục và tái phát; kết quả từng trường khớp dự kiến (US5; FR-013/014/017/018).

## Assumptions

- Người dùng giao quyền chọn thiết kế; bản này chọn 30 giây/Major, không khẳng định VNPT phê duyệt hoặc hệ thống đã chạy đạt.
- Kết luận dựa trên log đã nhận và coverage chứng minh được, không bảo đảm trạng thái thiết bị thực tế hoặc UDP giao đủ.
- Kế thừa [001 đầu vào](../001-correlation-input/spec.md), [002 engine](../002-rule-engine/spec.md), [Lifecycle](../external-interfaces/lifecycle.md), [monitoring](../external-interfaces/monitoring.md) và [storage](../external-interfaces/storage.md). Không đổi cơ chế chung hay áp thông số LinkFlap.
- Nguồn nghiệm thu bản đầu là Cisco lab, không coi mọi dòng sản phẩm/phiên bản Cisco được hỗ trợ mặc nhiên. Bộ mẫu phải xác định rõ dòng hệ điều hành/phiên bản nguồn và cặp format DOWN/Established; mapping phải qua N42-62. Parser BGP Cisco chưa được xem là đã bàn giao. Mẫu Juniper cũ của KB-05 cần thay/bổ sung truy vết Cisco trước triển khai, không dùng làm bằng chứng parser Cisco.
- Không phát hiện retry/flapping, đo mất lưu lượng, tìm nguyên nhân vật lý, polling/cấu hình thiết bị, quản lý lịch bảo trì hoặc xây UI quản trị mới. Người giám sát không thao tác tắt BGP qua hệ thống; thao tác quản trị trên router/công cụ khác vẫn có thể sinh DOWN được rule xét bình thường.
- Đây là WHAT/WHY. Shape input chi tiết, state/horizon/rebuild/prune/restore và ngân sách tài nguyên thuộc thiết kế/kế hoạch sau; không mặc định kế thừa giới hạn 24 giờ/100.000 quan sát của phương án cũ.
