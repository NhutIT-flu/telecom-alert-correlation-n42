# KB-01 Link Flap

**Phiên bản:** 1.1 · **QA đặc tả/chạy tích hợp:** Ngô Châu Kiệt — QA Lead · **Code owner theo module (dự kiến):** Nguyễn Duy Minh — BE3 (rule, grouping, incident/dedup); Phạm Hoàng Long — BE1 (Cisco IOS/Nexus parser, Jira N42-23; currently To Do); BE2 Phạm Tấn Thành (AlertEvent schema dependency, N42-15; To Do) · **Trạng thái:** Đặc tả; chưa chạy; BLOCKED chờ implementation/contract · **Liên kết:** TC-COR-001–004; AC-05/AC-06; FR-09

## Phân công theo vai trò

- **Code implementation:** Nguyễn Duy Minh — BE3 (rule, grouping, incident/dedup); Phạm Hoàng Long — BE1 (Cisco IOS/Nexus parser, Jira N42-23; currently To Do); BE2 Phạm Tấn Thành (AlertEvent schema dependency, N42-15; To Do). Mỗi BE/FE tự viết và chạy unit/component test cho phần code mình phụ trách, ghi commit và evidence trên Jira.
- **Chuẩn bị fixture, test case, chạy tích hợp/replay và lưu evidence:** Ngô Châu Kiệt — QA Lead; QA xác nhận kết quả sau khi dependencies sẵn sàng, không thay BE/FE viết logic nghiệp vụ.
- **Điều phối tài liệu và quyết định:** Phạm Minh Nhựt — TL/PM ghi nhận scope/acceptance đã được chủ yêu cầu và code owner xác nhận; không tự chốt contract, ngưỡng hoặc semantics kỹ thuật.
- **Lưu ý giao việc:** đây là owner theo phân công module trong tài liệu dự án, không khẳng định Jira đã gán ticket; TL cần đối chiếu Jira trước khi bắt đầu. Không tự ghi PASS khi chưa chạy và có evidence.


> **Hiện trạng baseline:** repo hiện chưa có pipeline nghiệp vụ tương ứng với kịch bản này; đây là đặc tả, không phải báo cáo chạy. Trạng thái thực thi hiện tại: `BLOCKED / NOT RUN`. Chỉ bỏ Blocked khi code/dependency và contract nêu trong case đã sẵn sàng.

> **Đối chiếu Jira (09/11/2026):** xem ticket được nêu tại phần phân công; trạng thái Jira là ảnh chụp tại ngày này, không tự đồng bộ khi ticket đổi trạng thái. Ticket đang `To Do`/`In Progress` không có nghĩa code đã xong.

## Mục tiêu
Xác nhận chuỗi thay đổi trạng thái của cùng thiết bị/giao diện được gom theo đúng cửa sổ thời gian và ngưỡng.

## Tiền điều kiện và reset
Dùng rule version đã được duyệt, có `threshold_count=5`, `window_seconds=60` theo AC. Xóa dữ liệu thử hoặc dùng `run_id` riêng; đồng hồ và múi giờ được ghi nhận.

## Dữ liệu đầu vào
Xem [fixture và đối soát N42-12](../N42-12_REPLAY.md). Ca cơ bản dùng một quan sát `UP` ở T−1 giây làm trạng thái ban đầu, rồi gửi 5 quan sát đổi trạng thái tại T+0, 10, 20, 30, 40 giây. Bộ fixture có biến thể 4/5/6 lần chuyển và lần chuyển thứ 5 tại T+59/60/61 giây.

## Kết quả mong đợi
Kỳ vọng QA cho N42-12 theo review PR #31: lần `UP → DOWN` đầu tiên sau baseline là lần chuyển số 1. Đủ 5 lần trong `(T−60, T]` tạo đúng một incident. Ở ca giây 60, lần chuyển tại giây 0 bị loại và chỉ còn 4 lần, nên không tạo incident. Đối soát 5 event gây chuyển trạng thái khi đạt ngưỡng và ghi riêng ID của quan sát làm baseline.

Ca `KB01-W60-CONTINUE` kích hoạt ở giây 59. Nếu cảnh báo còn hoạt động, các lần chuyển sau giây 60 được nối vào cùng incident ID. Ca này đối soát cả thời điểm số lần chuyển giảm dưới 5 rồi đạt lại ngưỡng.

Hai ca thao tác độc lập trên web router lab được theo dõi riêng ở [N42-70](https://nhutp2945-1793259952237.atlassian.net/browse/N42-70) và [N42-72](https://nhutp2945-1793259952237.atlassian.net/browse/N42-72). Ca Down bắt đầu khi cổng Up và kỳ vọng cổng chuyển Down; ca Up bắt đầu khi cổng Down và kỳ vọng cổng chuyển Up. Với từng ca, lưu router/cổng, thời điểm thao tác, trạng thái trước/sau, raw router phát, raw BE1 nhận và trường đã chuẩn hóa. Với Juniper, đối chiếu trạng thái vận hành qua `ifOperStatus`. Hồ sơ replay UDP local của N42-12 chưa có bằng chứng cho hai ca trên. [KB-01 trên Confluence](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/3440805)

## Thực hiện và evidence
Replay theo seed; lưu rule/config hash, sent/accepted/persisted IDs, incident ID, matched event IDs, timestamps và log. Ghi PASS chỉ khi có run record gắn commit/môi trường.


