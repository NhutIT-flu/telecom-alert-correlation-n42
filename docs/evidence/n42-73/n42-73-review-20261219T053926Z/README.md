# N42-73 – Minh chứng xử lý Request Changes lần 1

Lượt review `n42-73-review-20261219T053926Z`, ngày 19/12/2026. Baseline `58321465eb986bfeb77d41161282b2d5c9919073`, thay đổi P1 nằm trong cây làm việc QA. Backend HTTP `http://127.0.0.1:18000`, cùng DB live và hai locator bàn giao. Các JSON expected được truy vấn SQL độc lập theo bộ lọc API; không đặt LIMIT trong truy vấn expected. Xem [biên bản, mục 13](../../../N42-73_VALIDATION.md#13-xử-lý-request-changes-sau-review-lần-1-19122026).

## Đối chiếu DB và API

| Minh chứng | Nội dung |
| --- | --- |
| [database.json](database.json) | Metadata, hai locator chính thức và raw/hash |
| [database-expected-list.json](database-expected-list.json) | SQL và toàn bộ tập expected cho bộ lọc list |
| [api-list-1.json](api-list-1.json) | HTTP list 200 khớp tập expected |
| [api-detail-XR-001.json](api-detail-XR-001.json) | Detail DOWN 200 |
| [api-detail-XR-002.json](api-detail-XR-002.json) | Detail UP 200 |
| [database-expected-pagination.json](database-expected-pagination.json) | SQL ordered expected toàn bộ tập lọc |
| [api-page-1.json](api-page-1.json) | Trang 1, limit=1, có cursor |
| [api-page-2.json](api-page-2.json) | Trang 2 sử dụng token trang 1, `next_cursor=null` |
| [database-expected-empty-host.json](database-expected-empty-host.json) | SQL expected hostname duy nhất chưa có |
| [api-empty-host-1.json](api-empty-host-1.json) | 200, items rỗng khớp SQL |
| [database-expected-severity-3.json](database-expected-severity-3.json) | SQL expected áp dụng severity=3; không dựa vào số dòng cố định |
| [api-severity-3-1.json](api-severity-3-1.json) | API lọc severity=3 trả 0 dòng hiện tại, khớp SQL |
| [api-invalid-cursor.json](api-invalid-cursor.json) | 422 INVALID_CURSOR |
| [api-cursor-source.json](api-cursor-source.json) | Cursor hợp lệ trước khi đổi filter |
| [api-cursor-mismatch.json](api-cursor-mismatch.json) | 422 CURSOR_FILTER_MISMATCH |
| [api-reversed-time.json](api-reversed-time.json) | 422 from > to |
| [api-missing-locator.json](api-missing-locator.json) | 404 EVENT_NOT_FOUND |

## Test, chất lượng và điều kiện chạy lại

| Minh chứng | Nội dung |
| --- | --- |
| [pytest-live-review.txt](pytest-live-review.txt) | 10 PASS; 9 ca trên DB/HTTP thật, một test P1 MockTransport với 8 dòng (2 trang limit=5, 8 trang limit=1, severity=3 có 6 dòng qua 2 trang) |
| [pytest-regression-n42-67.txt](pytest-regression-n42-67.txt) | 15 PASS, 1 warning deprecation |
| [lint.txt](lint.txt), [lint-result.txt](lint-result.txt) | Black và flake8 exit code 0 |
| [pytest-timescaledb-isolated.txt](pytest-timescaledb-isolated.txt) | 2 SKIPPED do chưa có Docker/DSN cô lập, benchmark deselected |
| [isolated-environment.txt](isolated-environment.txt) | Docker Linux Engine không phản hồi; WSL2 `HCS_E_HYPERV_NOT_INSTALLED` |
| [live-dataset-size.json](live-dataset-size.json) | SQL xác nhận toàn bộ scope live của DB hiện có hai sự kiện; page size UI tối thiểu 5 |
| [remote-sha.txt](remote-sha.txt) | Cả main và nhánh QA remote cùng SHA nền `5832146`; chưa có bản sửa FE được xác minh |

## Bằng chứng FE P2

Sử dụng [ảnh UI API Events lỗi](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-api-error.png`), [Network](../n42-73-20261219T043644Z/ui-network.json) và [ảnh Retry thành công](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-api-retry.png`) đã thu trong ca trước trên cùng SHA. Badge nguồn hiển thị Dữ liệu mẫu khi API Lab gặp lỗi và KPI giữ 2 từ snapshot trước. Giao FE xác nhận/xử lý, QA retest sau khi có bản sửa. Minh chứng trước sửa của hai lỗi trước nằm trong [danh mục ca đầu](../n42-73-20261219T043644Z/README.md).
