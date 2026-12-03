# Kiểm tra bộ chuẩn bị N42-27 — 03/12/2026

Phạm vi: kiểm tra công cụ xuất file và tính nhất quán fixture, trên Python 3.12.10 cục bộ.
Không chạy ingest, parser hoặc luật tương quan; không phải kết quả nghiệm thu N42-27.

Đã kiểm tra thành công:

- 22 ca / 50 lượt log; ID QA không trùng, nhãn và expected khớp giữa JSON/CSV.
- Xuất toàn bộ thành 22 file raw log và 44 dòng kết quả NOT_RUN (parser/correlation); actual và TP/FP/FN để trống.
- Hai lần xuất ở hai thư mục khác nhau cho nội dung giống nhau từng byte, gồm manifest và CSV.
- SHA-256 nguồn và từng file khớp; thứ tự raw log và ID QA khớp manifest.
- Ca bản ghi trùng giữ nguyên raw/timestamp, không tự loại trùng.
- Xuất riêng KB04-02 khớp ca tương ứng trong gói đầy đủ.
- Từ chối thư mục đã tồn tại, giữ nguyên nội dung; từ chối mã ca không tồn tại trước khi tạo thư mục.

Đầu ra cục bộ nằm trong `reports/N42-27/prep-20261203-01`,
`prep-20261203-02` và `kb04-02-20261203-01` (Git ignore).
Khi fixture/công cụ thay đổi phải kiểm tra lại; kết quả này chỉ áp dụng bản chuẩn bị hiện tại.

**Kiểm thử hệ thống: NOT_RUN.** Điều kiện luật, parser và expected cuối cùng chờ nhóm xác nhận.
