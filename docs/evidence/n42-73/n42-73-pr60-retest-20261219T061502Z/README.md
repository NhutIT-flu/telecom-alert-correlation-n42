# N42-73 – Retest ba lỗi Frontend trên PR #60

Mã lượt `n42-73-pr60-retest-20261219T061502Z`, ngày 19/12/2026. FE checkout `b88fbd2755247d10957d5f1bd6e4591db21ffb9f` ([PR #60](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/60)); SHA đầu PR được xác minh bằng `git ls-remote`. Bản dựng BE trên cùng checkout, diff so với SHA nền `5832146` chỉ thay đổi mã/tài liệu Frontend. PR chưa hợp nhất vào main tại thời điểm xác minh.

Môi trường Windows, Vite của QA `http://localhost:5173` proxy tới Uvicorn `http://127.0.0.1:8000` (`--lifespan off`), kết nối đọc DB lab `n42` tại `192.168.79.130:5432`. Kiểm tra bằng Chrome headless với profile riêng, cache tắt và nguồn API Lab. Khi khởi động FE ban đầu, proxy báo `ECONNREFUSED 127.0.0.1:8000` vì Backend chưa chạy. Sau khi khởi động BE, `/api/health`, `/api/v1/events` và `/api/v1/statistics/events` đều trả 200 qua Vite.

## Expected/Actual

| Lỗi | Expected | Actual sau sửa | Kết quả |
| --- | --- | --- | --- |
| BUG-01 – Vendor | Chọn Cisco IOS-XE, URL truyền `vendor=cisco`, trả đúng hai locator bàn giao | HTTP 200, UI hiện UP và DOWN đúng UUID | PASS |
| BUG-02 – URL thống kê | URL duy nhất `/api/v1/statistics/events`, HTTP 200, biểu đồ sử dụng dữ liệu API | HTTP 200, summary.total=2, biểu đồ thể hiện 2 sự kiện tại bucket 09:05 ICT | PASS |
| BUG-03 – Trạng thái khi Events lỗi | Giữ nguồn API Lab, badge lỗi, KPI `—`; bỏ chặn Retry giữ filter và khôi phục dữ liệu | `API Lab (Lỗi kết nối)`, KPI `—`, Retry 200 khôi phục KPI 2 và đúng hai sự kiện, filter Cisco/hostname giữ nguyên | PASS |

BUG-02 được kiểm tra bằng cách dịch đồng hồ `Date.now` trong profile headless riêng tới ngày `2026-11-13T03:00:00Z` để bộ chọn tương đối 1 giờ bao phủ thời gian của hai mẫu Cisco. Đồng hồ tiếp tục chạy để biểu đồ có thể render animation. Request thực tế dùng khoảng UTC `2026-11-13T02:00:00.302Z`–`2026-11-13T03:00:00.302Z`, bucket `5m` và lấy dữ liệu thật từ DB lab. Không thay đổi đồng hồ hệ điều hành hoặc mã nguồn FE để thực hiện ca này. Biểu đồ và bảng có bộ lọc thời gian độc lập.

BUG-03 mô phỏng lỗi bằng DevTools Protocol chặn request Events trong trình duyệt kiểm thử. Sau khi bỏ chặn, Retry trả HTTP 200. Backend và DB lab vẫn chạy trong toàn bộ lượt kiểm thử.

## File minh chứng

| File | Nội dung |
| --- | --- |
| [bug-01-vendor.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-01-vendor.png`) | Cisco IOS-XE được chọn, 2 bản ghi hiện đúng UP/DOWN |
| [bug-02-chart.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-02-chart.png`) | Chart thống kê hiện cột 2 sự kiện tại bucket 09:05 ICT, Backend online |
| [bug-03-error.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-03-error.png`) | Badge API Lab lỗi, KPI tổng sự kiện `—`, hệ thống DEGRADED |
| [bug-03-retry.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-retest-20261219T061502Z/bug-03-retry.png`) | Retry khôi phục nguồn API Lab, KPI 2, đúng hai bản ghi và giữ filter |
| [retest-network.json](retest-network.json) | Network thực tế của cả ba ca, status, response, query vendor và request bị chặn |
| [retest-results.json](retest-results.json) | Kết quả PASS ba ca và giá trị thực tế |

Minh chứng trước sửa giữ tại [ca kiểm thử ban đầu](../n42-73-20261219T043644Z/README.md). Kết quả trên áp dụng cho SHA PR #60 đã retest. Sau hợp nhất, cần xác nhận SHA bản dựng tích hợp cho hồ sơ nghiệm thu N42-73/N42-79.
