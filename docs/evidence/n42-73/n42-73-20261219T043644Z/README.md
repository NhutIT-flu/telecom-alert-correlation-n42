# N42-73 – Minh chứng ca kiểm thử 19/12/2026

Run `n42-73-20261219T043644Z` · SHA `58321465eb986bfeb77d41161282b2d5c9919073`.

Backend HTTP `http://127.0.0.1:18000` (`--lifespan off`), Vite `http://127.0.0.1:18173` (API Lab), DB lab `n42` tại `192.168.79.130:5432`, scope `live`. Sử dụng hai locator bàn giao N42-35. Các ảnh là ảnh mới thu trực tiếp từ trình duyệt Chrome headless trên cùng checkout, ngày 19/12/2026; ảnh QA gửi trong phiên trước được mô tả tại [biên bản](../../../N42-73_VALIDATION.md). CDP Network JSON lưu request, status và body, không lưu cookie, header xác thực hoặc DSN. Ghi rõ nguồn fixture ở ảnh phân trang.

## Database và API

| Minh chứng | Nội dung |
| --- | --- |
| [database.json](database.json) | Câu lệnh SQL, metadata schema, locator, raw/hash của cả hai mẫu, thời điểm đọc |
| [api-list.json](api-list.json) | GET list 200, hai mẫu đúng thứ tự |
| [api-detail-XR-001.json](api-detail-XR-001.json) | GET detail DOWN 200 |
| [api-detail-XR-002.json](api-detail-XR-002.json) | GET detail UP 200 |
| [api-page-1.json](api-page-1.json) | Limit 1, UP, có `next_cursor` đầy đủ |
| [api-page-2.json](api-page-2.json) | Limit 1, DOWN, dùng cursor trang 1, kết thúc |
| [api-empty-host.json](api-empty-host.json) | Hostname chưa có, 200 và items rỗng |
| [api-severity-3.json](api-severity-3.json) | Mức PRI 3 loại hai mẫu thiếu PRI, 200 và items rỗng |
| [api-invalid-cursor.json](api-invalid-cursor.json) | 422 INVALID_CURSOR |
| [api-cursor-source.json](api-cursor-source.json) | Token lấy từ bộ lọc ban đầu |
| [api-cursor-mismatch.json](api-cursor-mismatch.json) | 422 CURSOR_FILTER_MISMATCH khi đổi hostname |
| [api-reversed-time.json](api-reversed-time.json) | 422 với from > to |
| [api-missing-locator.json](api-missing-locator.json) | 404 EVENT_NOT_FOUND với received_at sai |
| [statistics-path-check.json](statistics-path-check.json) | URL lặp `/api` trả 404 và URL đúng trả 200 |

## Giao diện

| Minh chứng | Nội dung |
| --- | --- |
| [ui-table.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-table.png`) | Hai mẫu trong API Lab, biểu đồ thống kê báo 404 |
| [ui-modal-up.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-modal-up.png`) | Modal XR-002 UP, UUID và trường chuẩn hóa |
| [ui-modal-down.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-modal-down.png`) | Modal XR-001 DOWN, UUID và trường chuẩn hóa |
| [ui-devtools-network.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-devtools-network.png`) | Ảnh panel DevTools Network, request Events 200 và statistics 404 |
| [ui-network.json](ui-network.json) | Trace Network API Lab, trạng thái, request/response, hủy request cũ và retry |
| [ui-results.json](ui-results.json) | Kết quả quan sát từng bước giao diện |
| [ui-vendor-defect-before.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-vendor-defect-before.png`) | Cisco IOS-XE trả 0 bản ghi trước khi sửa |
| [ui-empty-host.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-empty-host.png`) | UI thông báo không có bản ghi khi lọc hostname chưa có |
| [ui-rapid-filter.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-rapid-filter.png`) | Kết quả hostname mới sau thay đổi liên tiếp, request cũ bị hủy |
| [ui-api-error.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-api-error.png`) | UI hiển thị lỗi khi chặn request Events tại browser |
| [ui-api-retry.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-api-retry.png`) | Bỏ chặn rồi retry, 2 bản ghi, giữ bộ lọc |
| [ui-fixture-page-2.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-fixture-page-2.png`) | Chuyển trang bằng dữ liệu mẫu, do lab live chỉ có hai event trong khoảng đã kiểm tra |
| [ui-fixture-cursor-reset.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-20261219T043644Z/ui-fixture-cursor-reset.png`) | Dữ liệu mẫu, đổi bộ lọc từ trang 2 đặt lại trang 1 |

## Tự động hóa và hồi quy

| Minh chứng | Kết quả |
| --- | --- |
| [pytest-live.txt](pytest-live.txt) | 9 PASS; HTTP thực tế và SQL đọc độc lập |
| [pytest-regression-n42-67.txt](pytest-regression-n42-67.txt) | 15 PASS; hồi quy N42-67 trên store mô phỏng và kiểm tra SQL |
| [pytest-timescaledb-isolated.txt](pytest-timescaledb-isolated.txt) | 2 SKIPPED do Docker Engine/DSN test cô lập chưa sẵn sàng; hai ca vẫn BLOCKED |
| [lint.txt](lint.txt), [lint-result.txt](lint-result.txt) | Black và flake8 đều có exit code 0 |

Ảnh trước sửa của hai lỗi FE có trong ca này. Bằng chứng sau sửa sẽ bổ sung khi nhận được bản dựng FE đã sửa. Không dùng fixture để kết luận API Lab có nhiều trang và không tạo dữ liệu trên DB `live` dùng chung cho ca tie-breaker.
