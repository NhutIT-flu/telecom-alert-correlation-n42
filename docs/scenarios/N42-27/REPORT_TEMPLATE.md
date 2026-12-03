# Báo cáo N42-27 — mẫu chưa chạy

- Run ID / thời gian / QA: TBD
- Môi trường / timezone / backend commit: TBD
- Fixture version / source SHA-256 / manifest: TBD
- Parser version / rule version / config hash: TBD
- Contract đã xác nhận / người xác nhận / ngày / liên kết: TBD
- N / W / epsilon / grouping key / dedup / loại đồng hồ: TBD
- Cách replay / ánh xạ timestamp / reset state: TBD

## Kết quả theo lớp

Đính kèm `execution.csv` do công cụ chuẩn bị tạo ra và điền actual cùng evidence.
Ban đầu các ca đều NOT_RUN; không ghi số liệu đo khi chưa thực thi.

| Lớp | PASS | FAIL | BLOCKED | NOT_RUN | Evidence |
|---|---|---|---|---|---|
| Parser | TBD | TBD | TBD | TBD | TBD |
| Correlation | TBD | TBD | TBD | TBD | TBD |

## Đối soát

- File ánh xạ fixture event ID → system event ID → incident/alert ID: TBD
- Trường parser sai / raw message / source timestamp: TBD
- Luật / grouping key / số incident / bằng chứng dedup: TBD
- Đơn vị tính TP/FP/FN và nhãn chuẩn được duyệt: TBD
- TP / FP / FN, phạm vi ca đã chạy và ca bị loại: TBD
- Ca blocked/not-run và dependency N42-15/N42-45/N42-64: TBD

## Kết luận

**NOT_RUN — đây là mẫu báo cáo, chưa có bằng chứng kiểm thử hệ thống.**

Sau khi chạy: ghi kết luận trong đúng phạm vi evidence; commit/PR nếu có;
phiên bản dữ liệu, actual/expected, liên kết bằng chứng, người review và các việc còn mở.
