# KB-02 Power Supply Failure

**Phiên bản:** 1.2 · **QA đặc tả/chạy tích hợp:** Ngô Châu Kiệt — QA Lead · **Code owner theo module (dự kiến):** Phạm Tấn Thành — BE2 (Huawei parser, N42-24); Nguyễn Duy Minh — BE3 (mapping N42-26 và rule N42-45) · **Trạng thái:** UDP và parser đã đối soát trên lab local; mapping nghiệp vụ và incident chờ xác nhận · **Liên kết:** TC-COR-010; TC-PAR-004; AC-02/AC-05; FR-04/FR-09

## Phân công theo vai trò

- **Code implementation:** Phạm Tấn Thành — BE2 (Huawei parser, Jira N42-24; To Do); Nguyễn Duy Minh — BE3 (severity/mnemonic mapping N42-26 and rule format N42-17; both To Do; incident single-hit only if approved). Mỗi BE/FE tự viết và chạy unit/component test cho phần code mình phụ trách, ghi commit và evidence trên Jira.
- **Chuẩn bị fixture, test case, chạy tích hợp/replay và lưu evidence:** Ngô Châu Kiệt — QA Lead; QA xác nhận kết quả sau khi dependencies sẵn sàng, không thay BE/FE viết logic nghiệp vụ.
- **Điều phối tài liệu và quyết định:** Phạm Minh Nhựt — TL/PM ghi nhận scope/acceptance đã được chủ yêu cầu và code owner xác nhận; không tự chốt contract, ngưỡng hoặc semantics kỹ thuật.
- **Lưu ý giao việc:** đây là owner theo phân công module trong tài liệu dự án, không khẳng định Jira đã gán ticket; TL cần đối chiếu Jira trước khi bắt đầu. Không tự ghi PASS khi chưa chạy và có evidence.


> **Phạm vi hiện tại:** giữ nguyên bản tin gốc và dùng RFC 3164 làm mốc hồi quy parser tạm thời. Khi có định dạng nghiệm thu, cập nhật fixture và expected cùng đợt. Mapping và luật tương quan vẫn `BLOCKED`.

> **Đối chiếu Jira (09/11/2026):** xem ticket được nêu tại phần phân công; trạng thái Jira là ảnh chụp tại ngày này, không tự đồng bộ khi ticket đổi trạng thái. Ticket đang `To Do`/`In Progress` không có nghĩa code đã xong.

## Mục tiêu
Kiểm tra cảnh báo lỗi nguồn nghiêm trọng được parse, giữ nguyên raw và đưa vào xử lý đúng severity.

## Tiền điều kiện và reset
Dùng fixture Huawei NE40E giả lập; cấu hình rule single-hit nếu rule này được phê duyệt. Dùng `run_id` riêng và không gửi tới thiết bị thật.

## Dữ liệu đầu vào
Seed `KB-02-v1`; một bản tin: `<131>2026-11-06T15:01:00+07:00 ne40e-bras-01 %%01DEVM/2/POWER_SUPPLY_FAILED(l): Power supply module 2 was failed.`

## Kết quả mong đợi

| Ca | Mốc đối soát hiện tại | Trạng thái |
| --- | --- | --- |
| `KB02-SCENARIO` | Receiver giữ raw ISO. Parser hiện trả `fallback / unsupported_format` và giữ nguyên raw. | UDP PASS. Kiểm được fallback. Parse nghiệp vụ chờ hỗ trợ ISO hoặc xác nhận định dạng nghiệm thu. |
| `KB02-RFC3164` | Giữ raw của biến thể, nhận đúng vendor Huawei, mnemonic `POWER_SUPPLY_FAILED`, nội dung lỗi, giờ nguồn và severity syslog `3` từ PRI `131`. | Parser PASS cho mốc hồi quy tạm thời. |
| Mapping nghiệp vụ | Chưa gán mức nghiệp vụ. PRI cho severity syslog `3`; mã hãng `/2/` là nguồn mức độ riêng. | Hoãn trong đợt Cisco/Juniper; chờ mapping được duyệt khi chạy lại. |
| Incident single-hit | Nếu rule được duyệt và bật, một bản tin tạo một incident có ID và liên kết đến source event ID. | BLOCKED: chờ quyết định, phiên bản rule và build lab. |

## Thực hiện và evidence
Lưu parser version, expected/actual từng trường, rule version, event/incident IDs và log.

[Kết quả local của N42-12](../N42-12_REPLAY.md#kb-02-mất-nguồn) ghi riêng bản tin gốc có timestamp ISO, đang trả `unsupported_format` nhưng giữ raw, và biến thể RFC 3164 parse được với severity syslog 3. Mapping nghiệp vụ và incident vẫn chờ cấu hình được duyệt.


