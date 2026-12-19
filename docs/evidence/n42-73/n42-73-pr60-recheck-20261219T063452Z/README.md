# N42-73 – Xác minh lại PR #60 sau khi QA tự khởi động Backend

Ngày 19/12/2026, khoảng 13:35 ICT. Commit FE đang checkout `b88fbd2755247d10957d5f1bd6e4591db21ffb9f` (PR #60), Vite `http://localhost:5173`, API `http://127.0.0.1:8000`. QA tự khởi động Backend sau khi phiên Uvicorn trước được dừng để giải phóng cổng 8000. Health trực tiếp và qua Vite đều trả 200. Kiểm tra source Vite phục vụ xác nhận có bản sửa vendor và base URL; test chạy trong Chrome với profile riêng, tắt cache.

| Lỗi | Actual | Kết quả | Minh chứng |
| --- | --- | --- | --- |
| BUG-01 | Chọn Cisco, URL `vendor=cisco`, HTTP 200 đúng hai locator UP và DOWN | PASS | [Ảnh](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-recheck-20261219T063452Z/bug-01-vendor.png`) |
| BUG-02 | `/api/v1/statistics/events` HTTP 200, `summary.total=2`, chart render cột 2 | PASS | [Ảnh](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-recheck-20261219T063452Z/bug-02-chart.png`) |
| BUG-03 | Chặn Events trong DevTools Protocol, badge `API Lab (Lỗi kết nối)`, KPI `—`; bỏ chặn Retry HTTP 200, KPI 2, giữ hostname/Cisco | PASS | [Ảnh lỗi](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-recheck-20261219T063452Z/bug-03-error.png`), [ảnh retry](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-pr60-recheck-20261219T063452Z/bug-03-retry.png`) |

Biểu đồ có dữ liệu lịch sử nhờ dịch đồng hồ browser headless tới 03:00 UTC ngày 13/11/2026, giống phương án tại [lượt retest trước](../n42-73-pr60-retest-20261219T061502Z/README.md). Thời gian hệ điều hành và mã nguồn không thay đổi. Dữ liệu được đọc từ API lab thật. Ảnh biểu đồ thể hiện bucket 09:05 ICT có hai sự kiện; bảng có bộ lọc riêng.

Minh chứng đầy đủ: [retest-network.json](retest-network.json), [retest-results.json](retest-results.json). Kết quả xác nhận lặp lại 3/3 PASS trên đúng commit, chưa phải xác nhận merge main. [Biên bản N42-73](../../../N42-73_VALIDATION.md).
