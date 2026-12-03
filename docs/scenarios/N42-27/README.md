# N42-27 — Khung kiểm thử KB-03 / KB-04

Ngày chuẩn bị: **03/12/2026**. Trạng thái: **DRAFT — chờ nhóm review; kiểm thử hệ thống NOT_RUN**.

Nguồn phạm vi: [N42-27](https://nhutp2945-1793259952237.atlassian.net/browse/N42-27),
[KB-03](../KB-03-syn-flood.md), [KB-04](../KB-04-ip-conflict.md).
Các trạng thái implementation trong tài liệu scenario cũ là ảnh chụp lịch sử, cần kiểm tra lại trước khi chạy.

## Hồ sơ đã chuẩn bị

- `cases.csv`: ma trận ca, liên kết truy vết, điều kiện, expected độc lập và phụ thuộc.
- `fixtures.json`: dữ liệu tổng hợp phiên bản `N42-27-draft-v1`; mỗi lần phát có ID QA riêng, timestamp, nhãn và raw log. Đây là envelope của QA, không phải schema của API/event.
- `../../../tools/n42_27_prepare.py`: xuất raw log UTF-8 từng ca theo thứ tự cố định, manifest SHA-256 và báo cáo trống hai lớp parser/correlation. Không gọi backend, không gửi mạng, không tự đánh giá PASS.
- `REPORT_TEMPLATE.md`: mẫu kết luận sau khi chạy và danh sách quyết định cần nhóm xác nhận.
- [PREPARATION_CHECK.md](PREPARATION_CHECK.md): kết quả kiểm tra cục bộ của công cụ chuẩn bị, tách khỏi kiểm thử hệ thống.

Toàn bộ thiết bị, địa chỉ và log là giả lập, không lấy từ production. Log Fortinet là mẫu dự thảo; khả năng parser đọc được phải được xác nhận bằng bài chạy riêng. Mẫu Cisco dựa trên ví dụ trong KB-04 hiện có.

## Giả định tạm để tạo dữ liệu

**N=3, W=10 giây, epsilon=1 giây** chỉ để minh họa N-1/N/N+1 và W-1/W/W+1. Chưa phải cấu hình luật được duyệt. Tất cả ca tương quan vẫn chờ xác nhận N42-45/N42-64 và parser liên quan N42-15. Không dùng bộ này làm kết luận nghiệm thu cho đến khi sửa theo luật được Minh/owner xác nhận.

`expected_parser` ghi giá trị cần đối chiếu theo raw log; tên trường chuẩn hóa, cách biểu diễn MAC/VLAN và chính sách thiếu trường còn TBD.
`expected_correlation` là kỳ vọng dự thảo, có điều kiện; không được sinh từ actual. Nhãn `candidate_positive`, `candidate_negative`, `boundary`, `policy_pending` phục vụ thiết kế ca, chưa phải nhãn chuẩn đã ký duyệt.

## Các điểm cần thống nhất

| Điểm còn mở | Người xác nhận / phụ thuộc | Cần cập nhật sau khi chốt |
|---|---|---|
| Định dạng log, trường bắt buộc, mapping timestamp và đầu ra parser | Owner parser / N42-15 | Raw log và expected_parser |
| Tín hiệu SYN thật; deny TCP có đủ điều kiện hay chỉ là đối chứng | Minh / N42-45 | Ca KB03-01/05 và nhãn các ca ngưỡng |
| Ngưỡng N, toán tử >= hoặc >, W và event-time/processing-time | Minh / N42-45 | Dữ liệu N-1/N/N+1 và thời gian |
| Biên W đóng/mở, độ chính xác timestamp, dữ liệu đến muộn | Minh / N42-45, N42-64 | Expected ca biên, epsilon và lịch replay |
| Grouping key theo thiết bị/source/destination/VLAN/miền; TTL và dedup | Minh / N42-45, N42-64 | Ca khác khóa, bản ghi lặp, số incident |
| KB-04 thiếu IP/VLAN/MAC: reject, fallback hay giữ riêng | Owner parser + Minh / N42-64 | Expected parser/luật cho từng ca thiếu trường |
| API/file replay, reset state, cách tra event/incident/alert/evidence | Owner ingest/store + QA | Hướng dẫn replay và record môi trường |

## Chuẩn bị log và báo cáo cục bộ

Chạy tại gốc repo, Python 3.12, chỉ cần thư viện chuẩn:

```powershell
python tools/n42_27_prepare.py --output reports/N42-27/prep-01
python tools/n42_27_prepare.py --case KB04-02 --output reports/N42-27/kb04-02-prep-01
```

Thư mục đầu ra phải chưa tồn tại, để tránh ghi đè bằng chứng đã điền. `reports/` được Git ignore; cần chủ động lưu gói evidence khi bàn giao. Mã thoát 0 chỉ xác nhận xuất dữ liệu, **không xác nhận hệ thống phát hiện đúng**. Công cụ giữ nguyên timestamp cố định; khi cần đổi thời gian, sửa fixture có phiên bản mới và tạo lại hash.

## Trình tự thực thi sau khi nhóm xác nhận

1. Chốt những điểm trên, cập nhật expected/nhãn trước khi xem actual, ghi người xác nhận và ngày. Tăng version nếu sửa fixture hoặc nhãn.
2. Ghi commit backend, parser/rule version, rule config/hash, N/W/grouping/dedup, timezone, môi trường và nguồn thời gian của luật. Xuất gói mới bằng lệnh trên.
3. Chạy từng ca riêng trên lab. Reset state theo hướng dẫn owner giữa các ca; ca duplicate phải giữ state trong cùng ca. Lưu bằng chứng reset.
4. Phát đúng từng dòng theo thứ tự manifest qua file replay được owner xác nhận; nếu dùng UDP/REST phải có adapter được kiểm tra theo contract. Công cụ hiện tại chỉ xuất file, chưa phát vào hệ thống. Với processing-time phải phát theo khoảng thời gian fixture hoặc ánh xạ đã xác nhận, không gửi dồn rồi kết luận biên W.
5. Đối chiếu parser trước: raw, source timestamp và trường giá trị mong đợi. Sau đó đối chiếu luật: event IDs, grouping key, incident/alert IDs, rule version và evidence. ID QA trong fixture khác ID do hệ thống cấp; lưu bảng ánh xạ trong evidence.
6. Điền `execution.csv` riêng từng lớp. `PASS` cần actual + evidence và expected đã được duyệt; `FAIL` chỉ khi đã chạy và lệch expected được duyệt. `BLOCKED` ghi dependency cụ thể; `NOT_RUN` ghi lý do chưa chạy. Parser PASS không suy ra correlation PASS.
7. Chỉ tính TP/FP/FN trên ca có nhãn chuẩn đã duyệt và thực sự chạy. Ca pending/blocked không đưa vào mẫu số. Sao chép mẫu báo cáo vào gói evidence, điền kết luận và công việc còn mở.

## Truy vết

Tiền tố `KB03-*` / `KB04-*` là ID nội bộ của bộ fixture, không thay các ID test case baseline.
Đối chiếu [TCS](../../TEST_CASE_SPECIFICATION.md) và [RTM](../../REQUIREMENTS_TRACEABILITY_MATRIX.md):
KB-03 → FR-09/13, AC-05/06, TC-COR-008, TC-REP-001;
KB-04 → TC-PAR-003, TC-COR-005/006 trong dải TC-COR-001–012, TC-REP-001.
Chưa khẳng định đạt FR/AC hoặc hoàn tất ticket.
