# Research: BGP Peer Down kéo dài

Ngày: 2026-12-03. N42-65. Quyết định thiết kế, chưa phải kết quả chạy.

## R1. Thuật toán

- **Decision**: Handler trạng thái `bgp_peer_down`, chờ `hold_down_seconds=30`, hồi phục bằng Established; không đếm 3 log/5 phút. Mọi DOWN hợp lệ kể cả admin shutdown/reset đều cùng điều kiện và Major.
- **Rationale**: Một DOWN có thể là log duy nhất. Chờ thời gian lọc gián đoạn ngắn mà không đòi log lặp.
- **Alternatives considered**: Cảnh báo ngay tạo nhiễu; đếm log phụ thuộc tần suất nguồn; đếm retry cần dữ liệu khác.

## R2. Cisco lab và đầu vào

- **Decision**: Profile đầu chọn Cisco IOS XRv trong lab, phù hợp nguồn prototype 001. Manifest fixture ghi chính xác image/OS version, timezone, cấu hình logging, device/instance mapping và cặp định dạng adjacency DOWN/Up được xác minh. Không giả định mọi IOS/XE/XR dùng cùng parser. Chỉ bật profile có manifest và corpus pass.
- **Rationale**: Người dùng chốt Cisco end-to-end; định dạng thực tế phải được thu trong lab trước bật, không bịa image/version hiện có. Không cần quyết định lại semantics rule khi thay corpus.
- **Alternatives considered**: Juniper KB-05 cũ khác phạm vi; tất cả Cisco ngay bản đầu quá rộng; canonical fixtures đơn thuần không chứng minh parser.
- **Evidence**: Checkout app tại nhánh `feature/N42-33-incidents-schema` có `app/services/parser.py` và `app/models/normalized_event.py`; không có `app/services/cisco_parser.py`. Parser chưa bóc BGP identity/state. Adapter BGP và publisher typed là công việc phải triển khai với BE2/N42-62.

## R3. Nguồn chuẩn và khả năng engine

- **Decision**: Envelope/provenance/schema BGP tại [001](../001-correlation-input/contracts/normalized-event.md); handler/state/cấu hình tại 004. Engine 002 giữ worker, reorder3, timer, history, transaction, cleanup và lifecycle. Không dùng Pipeline.subscribe của interface cũ làm runtime song song.
- **Rationale**: Constitution III–VII yêu cầu tách trách nhiệm và một nguồn chuẩn. Đầu vào handler phải là event đã commit.
- **Alternatives considered**: Parse raw trong rule hoặc bảng BGP riêng vi phạm ranh giới; timer riêng lặp cơ chế engine.
- **Dependency**: Guard/coverage phải áp cho time-based ACTIVATE của BGP, không chỉ quiet RECOVER. Bổ sung ràng buộc ở nguồn 002 và contract disposition001.

## R4. Gap, đồng thời và recovery

- **Decision**: Gap không dựng được làm lần chờ chưa active thành `UNCERTAIN`, deadline NULL. Cần DOWN mới có event_time trong đoạn an toàn sau gap để lập hạn; không lấy DOWN trước gap cộng safe_since. Active vẫn giữ active và ACK. Established mới có căn cứ sau gap được recover theo quan sát, không suy trạng thái trong gap.
- **Rationale**: Quyết định clarify trực tiếp; tránh dùng DOWN đã cũ khi hồi phục có thể bị mất trong gap.
- **Alternatives considered**: Chờ lại từ safe_since mà không cần DOWN mới bị người dùng loại. DOWN/Established cùng timestamp thiếu sequence tạo ambiguity guard, không chọn theo event ID.

## R5. History có giới hạn

- **Decision**: Horizon ảnh hưởng là episode/state còn liên quan, không cố định 300 giây/24 giờ. Lấy baseline có chứng cứ trước điểm bị ảnh hưởng, mọi event/deadline/gap đến frontier đã commit, ranh giới activate/recover/closed và cutoff revision. Bắt đầu từ anchor trước cả điểm trễ và mốc mở episode cần hiệu chỉnh. Nếu không có anchor hợp lệ thì INCOMPLETE.
- **Rationale**: Một Established trễ có thể thay ranh giới nhiều đợt, và DOWN lâu ngày còn active không được bỏ chỉ vì cũ. Không đọc vô hạn.
- **Limits**: Kế thừa engine17: tối đa3 vòng nạp,20.000 observation/rebuild, timeout query2s và ngân sách state262.144byte/group; giá trị thử lab phải đo. Vượt/thiếu context giữ state đã commit, ghi diagnostic và guard bền vững; yêu cầu rebuild riêng có audit sau khi khắc phục. Không áp state tạm.
- **Alternatives considered**: Chỉ xét cửa sổ30 giây bỏ ranh giới; replay toàn đời không giới hạn gây quá tải.

## R6. Lưu trữ, severity và kiểm chứng

- **Decision**: Dùng bảng chung và locator `(event_id,received_at)`. Major của revision đầu được biểu diễn `alert_severity=3` (RFC Error), là lựa chọn mapping riêng revision này; giữ severity syslog nguồn riêng. Không thay chuẩn mapping toàn hệ thống. Không lưu cả tập event lâu ngày trong checkpoint; evidence ở kho, state giữ anchors/counters/refs có giới hạn.
- **Rationale**: Thang lưu0–7 không có giá trị tên Major; revision phải khai báo mapping có thể kiểm tra. Checkpoint không phải kho audit.
- **Alternatives considered**: Lấy PRI từng log làm severity alert làm cảnh báo thay mức không nhất quán; giữ mọi evidence trong RAM gây phình state.
- **Testing**: Unit typed input, timer/state/restore; integration transaction/lifecycle/CLOSE; cuối cùng Cisco raw→normalizer→events→engine→alerts/evidence/history. Mẫu reason-only không tạo observation DOWN giả; không sửa event đã commit để enrich muộn.

## Kết luận research

Không còn lựa chọn kiến trúc chưa quyết định. Image/version lab, corpus thực thu, coverage producer, driver chung của engine và phép đo tải là deliverable/gate triển khai, không được coi đã có. Giới hạn phục hồi bằng dữ liệu thiếu tuân002, không thêm trạng thái hủy alert hoặc tự đóng.

## R7. Khắc phục analyze trước implementation

- **Decision**: Guard/context cho ACTIVATE là Foundation; không yêu cầu Foundation chờ task US3 thực hiện nó. US3 chỉ bind policy fresh-DOWN riêng BGP.
- **Decision**: Hệ thống resolve evidence review bằng rebuild hoàn chỉnh và Established tích cực đến frontier F, theo Lifecycle; không nới quyền operator CLOSE/đặt recovered.
- **Decision**: event_count giữ tổng lịch sử≥1; current_evidence_count/current_trigger_count riêng≥0. Không cần sửa CHECK SQL.
- **Decision**: Reason-only là bgp_session_diagnostic, BE2 xác nhận liên kết duy nhất bằng căn cứ nhân quả; unlinked tra cứu, không giả DOWN. Handler subscribe diagnostic để append supporting_reason không đổi vòng đời.
- **Rationale**: Loại vòng phụ thuộc, tránh active/review không có đường kết thúc, giữ tương thích DB và định nghĩa đầy đủ đường nhận log nguyên nhân.
- **Alternatives considered**: Operator ép recovered vi phạm quyền; giảm CHECK mà không rõ nghĩa count không cần thiết; ghép log chỉ theo peer/time có thể nhầm đợt.
