# Hướng dẫn diễn tập Demo giao diện (N42-78)

## 1. Thông tin bản dựng & Nguồn dữ liệu

* **Ticket:** `N42-78` – `[FE] [Demo] - Diễn tập luồng trình bày trên giao diện`
* **Backend / QA Lab tham chiếu:**
  * BE2 xác nhận `main` tại `9db0aa2da37f8d11e6b6ce1e08da1f0fe8955877` ngày 21/12/2026 là bản tham chiếu để dựng demo. SHA BE thực chạy vẫn cần ghi theo môi trường ở mục 4.
  * Nhánh tích hợp pipeline: `feature/ingestion-normalization-integration` (lần diễn tập đầu ghi nhận tại commit `1ff59f8`)
  * Commit SHA nền kiểm thử QA (`N42-73` / `N42-35`): `58321465eb986bfeb77d41161282b2d5c9919073`
  * SHA trên là bản nền của bằng chứng QA, chưa xác nhận là SHA BE của lần chạy hiện tại. Ghi SHA checkout BE thực chạy bằng `git rev-parse HEAD` vào biên bản ở mục 4.
  * Lượt bàn giao DB của N42-35 dùng BE `968100b31652f6590f4ab1d52342faff0a63e10f` và manifest `N42-74-v1` ([N42-35, mục 10](../../docs/N42-35_VALIDATION.md#10-gói-bằng-chứng-bàn-giao-n42-73-trên-scope-live)). Đây là SHA của lượt bàn giao DB, chưa xác nhận là SHA BE của lượt retest FE.
  * [N42-73, mục 2](../../docs/N42-73_VALIDATION.md#2-môi-trường-thực-thi) ghi checkout `58321465eb986bfeb77d41161282b2d5c9919073` và môi trường API QA. Đối chiếu checkout hoặc image thực chạy với SHA này trước khi ghi biên bản.
  * Cách chạy: `docker-compose.pipeline.yml` từ thư mục gốc repo (cổng HTTP mặc định `18080`, TimescaleDB `n42_pipeline`)
* **Frontend:**
  * Nhánh: `feature/N42-78-fe-demo-rehearsal`
  * Commit SHA đã được QA retest 3/3 PASS: `b88fbd2755247d10957d5f1bd6e4591db21ffb9f` (`b88fbd2`, bao gồm bản sửa `N42-73` và `N42-34`)
* **Nguồn dữ liệu:** **API Lab** (kết nối trực tiếp Backend FastAPI + TimescaleDB qua Vite proxy `/api`, **không dùng mock**).
* **Hồ sơ bàn giao bộ mẫu chuẩn:**
  * Confluence: [N42-74 – Bàn giao bộ mẫu Cisco UP/DOWN dùng chung cho Sprint 3 v2](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277) (bộ mẫu `N42-74-v1`).
  * Minh chứng kiểm thử trên repo:
    * Retest 3/3 lỗi FE tại `b88fbd2`: [`docs/evidence/n42-73/n42-73-pr60-recheck-20261219T063452Z/retest-results.json`](../../docs/evidence/n42-73/n42-73-pr60-recheck-20261219T063452Z/retest-results.json)
    * Chi tiết cặp bản ghi Cisco UP/DOWN: [`api-detail-XR-001.json`](../../docs/evidence/n42-73/n42-73-20261219T043644Z/api-detail-XR-001.json), [`api-detail-XR-002.json`](../../docs/evidence/n42-73/n42-73-20261219T043644Z/api-detail-XR-002.json)
    * Kiểm thử phân trang keyset: [`api-page-1.json`](../../docs/evidence/n42-73/n42-73-20261219T043644Z/api-page-1.json), [`api-page-2.json`](../../docs/evidence/n42-73/n42-73-20261219T043644Z/api-page-2.json) và lượt test DB cô lập 60 dòng / 12 trang [`n42-73-isolated-manual-20261219/README.md`](../../docs/evidence/n42-73/n42-73-isolated-manual-20261219/README.md)
    * [PR #62](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/62) tổng hợp bằng chứng QA. Kết quả 3/3 là của lượt retest tại `b88fbd2`, chưa xác nhận bản guide hiện tại.

---

## 2. Khởi động môi trường từ DB sạch (từ thư mục gốc repo)

Theo phản hồi BE2, có thể dựng từ `main` tại `9db0aa2` bằng `docker-compose.yml` với profile `full`. Sau khi chuẩn bị cấu hình môi trường theo `.env.example`, chạy `docker compose --profile full up -d --build` và kiểm tra `curl.exe http://localhost:8080/api/health`. API mặc định dùng cổng `8080`. Xác nhận DB `n42` đã có dữ liệu QA trước khi đối chiếu. Khởi động Compose có thể sử dụng volume hiện có, vì vậy cần xác nhận trạng thái DB trước khi coi đây là DB sạch.

Các bước bên dưới dùng phương án `docker-compose.pipeline.yml` tại cổng `18080`. Nếu chọn profile `full` của BE2, đổi cổng `18080` thành `8080` trong lệnh kiểm tra và `VITE_DEV_PROXY_TARGET`.

BE2 xác nhận Storage v2 cùng migration `20261201_n42_storage_v2_fresh.sql` và `20261213_n42_67_events_query_index.sql` cho truy vấn. Các migration tính năng đi kèm được liệt kê ở bước 1.

1. **Chuẩn bị biến môi trường & khởi động Backend (`<repo-root>`):**
   Thiết lập các biến môi trường bắt buộc theo `docker-compose.pipeline.yml` (`N42_LAB_DB_PASSWORD`, `N42_LAB_APP_PASSWORD`, `N42_LAB_OPERATOR_TOKEN`, `N42_LAB_APP_DSN`, `N42_LAB_SOURCE_INVENTORY` — **không commit mật khẩu thật vào repo**).
   ```powershell
   docker compose -p n42-pipeline -f docker-compose.pipeline.yml up -d --build db app
   ```
   > **Migration tự động áp dụng khi khởi tạo DB sạch** (trong `docker/migrations/`):
   > `20261201_n42_storage_v2_fresh.sql`, `20261210_n42_38_activation_guard.sql`, `20261210_n42_38_seed_rules.sql`, `20261210_n42_65_evidence_roles.sql`, `20261213_n42_67_events_query_index.sql`, `20261215_n42_004_event_stream.sql`, `20261215_n42_alert_stream.sql`, `20261215_n42_user_auth.sql`.
   >
   > Kiểm tra dịch vụ sẵn sàng:
   > `GET http://127.0.0.1:18080/api/health` và `GET http://127.0.0.1:18080/api/pipeline/health` trả về `UP` / `running`.

2. **Nạp bộ mẫu Cisco UP/DOWN chuẩn (N42-74 / N42-35 / N42-73):**
   * Để tái hiện đúng UUID, ưu tiên dùng API Lab đã có bộ `N42-35` hoặc xin bản sao lưu DB lab đã bàn giao từ owner QA/BE. Bộ manifest `N42-74-v1` mô tả mẫu đầu vào, không bảo đảm replay tạo lại UUID cũ.
   * Với DB sạch, yêu cầu owner cung cấp bản sao lưu và hướng dẫn khôi phục được phép dùng. Khôi phục vào DB lab cô lập theo hướng dẫn của owner, kết nối API Lab tới DB đó rồi chạy lệnh kiểm tra bên dưới. Không ghi đè DB đang dùng. Nếu chưa có bản sao lưu hoặc không khớp UUID, dừng bước đối chiếu cặp chuẩn và báo owner; guide hiện chưa có lệnh khôi phục đã được xác minh.
   * Tham chiếu cách xử lý mẫu đầu vào và bằng chứng bàn giao tại [`N42-35_DESIGN.md`](../../docs/N42-35_DESIGN.md), mục 10 của [`N42-35_VALIDATION.md`](../../docs/N42-35_VALIDATION.md). Nếu replay tạo ID mới, cần QA xác nhận bộ mới trước khi dùng cho đối chiếu UUID.
   * **Xác nhận API trả về đúng 2 ID bàn giao trước khi mở UI:**
     ```powershell
     curl.exe "http://127.0.0.1:18080/api/v1/events?from=2026-11-13T02:06:45Z&to=2026-11-13T02:06:46Z&hostname=127.0.0.1&vendor=cisco&limit=5"
     ```
     Kỳ vọng HTTP `200`, mảng `items` gồm đúng 2 ID:
     * **UP (`XR-002`):** `e34a8c01-030e-4574-a977-efe984eae166`
     * **DOWN (`XR-001`):** `8a52dc80-99f1-49d4-b218-bcf055bfe49b`

3. **Bật Frontend (`<repo-root>/frontend`):**
   ```powershell
   cd frontend
   npm install
   # Đặt biến cho phiên PowerShell đang chạy Vite.
   $env:VITE_USE_MOCK="false"
   $env:VITE_API_BASE_URL="/api"
   $env:VITE_DEV_PROXY_TARGET="http://127.0.0.1:18080"
   npm run dev
   ```
   Mở `http://localhost:5173`, chọn nguồn **`API Lab`** và xác nhận **`TRẠNG THÁI HỆ THỐNG: HEALTHY`**.

   Trước khi chạy, dùng `git rev-parse HEAD` tại checkout FE và BE tương ứng. Nếu chạy backend bằng container, ghi thêm image/bản dựng thực tế. Không coi SHA của checkout là SHA của container khi chưa đối chiếu. Ghi kết quả tại mục 4.

### Thông tin cần xác nhận khi dựng từ DB sạch

* **QA (Kiệt)** — xác nhận quy trình nạp tạo đúng hai UUID đã bàn giao và cách giữ DB cô lập đủ dữ liệu phân trang. Tham chiếu [N42-74](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277) và [N42-35, mục 10](../../docs/N42-35_VALIDATION.md#10-gói-bằng-chứng-bàn-giao-n42-73-trên-scope-live).
   * **BE2 (Thành)** — đã cung cấp SHA `main` tham chiếu `9db0aa2`, danh sách migration và phương án Compose cổng `8080`. SHA bản dựng thực chạy và cách kết nối với DB QA cần xác nhận theo phiên chạy. [N42-73, mục 2](../../docs/N42-73_VALIDATION.md#2-môi-trường-thực-thi) ghi môi trường đọc QA tại cổng `8000`.
* **FE (Huy)** — ghi lại hướng dẫn đã xác nhận và kết quả kiểm tra hai ID. Khi chưa có quy trình nạp đã xác minh, ghi bước này là còn chờ. Bộ mẫu đầu vào không bảo đảm tự sinh lại UUID cũ.

---

## 3. Các bước diễn tập trên giao diện

1. **Quan sát Biểu đồ thống kê theo thời gian:**
   * Chọn mốc phù hợp với dữ liệu (ví dụ **`1 giờ`**, **Gộp: `5 phút`**).
   * Kiểm tra DevTools Network gọi đúng `GET /api/v1/statistics/events` (không bị lặp `/api/api`), trả HTTP `200` và hiển thị cột thống kê.
   * **Kết quả QA retest (`b88fbd2` — `BUG-02`):** `PASS` (`http_status=200`, `summary.total=2`, bucket `5m`, `chart_canvas=true`).
   * *Lưu ý dữ liệu lịch sử:* vì bộ mẫu `N42-35` có `event_timestamp` ngày `2026-11-13T02:06:45Z`, khi cần chụp cột lịch sử trên biểu đồ theo thời gian thực có thể dịch đồng hồ browser về `2026-11-13T03:00:00Z` (không đổi giờ hệ điều hành hay mã nguồn).

2. **Tìm sự kiện Cisco & lọc theo thiết bị / thời gian UTC:**
   * Mở **Bộ lọc cảnh báo đa chiều**:
     * **Hãng / Vendor:** chọn `Cisco` (FE chuẩn hóa chữ thường gửi `vendor=cisco`).
     * **Thiết bị (Hostname):** nhập `127.0.0.1`.
     * **Start UTC – End UTC:** `2026-11-13T02:06:45Z` → `2026-11-13T02:06:46Z`.
     * Bấm **Áp dụng bộ lọc**.
   * **Kết quả mong đợi & QA retest (`b88fbd2` — `BUG-01`):** `PASS` — HTTP `200`, trả về đúng 2 ID `e34a8c01-030e-4574-a977-efe984eae166` (UP) và `8a52dc80-99f1-49d4-b218-bcf055bfe49b` (DOWN).

3. **Kiểm tra trạng thái lỗi API & Retry (`BUG-03`):**
   * Trong DevTools, chặn tạm request `/api/v1/events` rồi tải lại bảng.
   * **Kết quả mong đợi & QA retest (`b88fbd2` — `BUG-03`):** `PASS` — badge hiển thị `API Lab (Lỗi kết nối)`, KPI **TỔNG SỰ KIỆN** hiển thị `—` (`Lỗi kết nối API`). Sau khi bỏ chặn và bấm Retry: HTTP `200`, KPI quay về `2`, giữ nguyên bộ lọc `hostname`/`vendor`.

4. **Kiểm tra phân trang (`Trang 1 → Trang 2 → Trang 1`):**
   * **Kiểm tra keyset trên cặp mẫu QA (`limit=1`, đã có bằng chứng `api-page-1.json` / `api-page-2.json`):**

   | Bước | Kỳ vọng | Thực tế (`GET /api/v1/events`) |
   | :--- | :--- | :--- |
   | **Trang 1** (`limit=1`, không cursor) | 1 bản ghi UP, `has_more=true`, có `next_cursor` | `e34a8c01-030e-4574-a977-efe984eae166` (`UP`), `has_more=true` |
   | **Trang 2** (dùng `next_cursor` trang 1) | 1 bản ghi DOWN, không trùng ID trang 1, `has_more=false` | `8a52dc80-99f1-49d4-b218-bcf055bfe49b` (`DOWN`), `has_more=false`, `next_cursor=null` |

   * **Kiểm tra nhiều trang trên UI (`5 dòng / trang`, `Trang 1 → Trang 2 → Trang 1`):**
     * Dùng API Lab trỏ tới DB test cô lập đã được QA chuẩn bị với 60 sự kiện `hostname=r-core-01`, khoảng `[2026-11-10T00:00:00Z, 2026-11-11T23:59:59Z)`. Xin QA cấp DB hoặc bản sao lưu được phép khôi phục theo mục 2. Lượt kiểm thử pytest tạo DB tạm và dọn khi kết thúc, vì vậy cần QA giữ riêng DB cho lượt UI.
     * Chọn Vendor và Severity là Tất cả, nhập hostname và khoảng UTC trên. Kiểm tra trước khi mở UI bằng `curl.exe "http://127.0.0.1:18080/api/v1/events?from=2026-11-10T00:00:00Z&to=2026-11-11T23:59:59Z&hostname=r-core-01&limit=5"`. Kỳ vọng HTTP 200, 5 mục và `has_more=true`. Đối chiếu thứ tự với [`isolated-database-expected.json`](../../docs/evidence/n42-73/n42-73-isolated-manual-20261219/isolated-database-expected.json) của lượt QA tham chiếu.
     * Nếu chưa có DB cô lập, ghi mục phân trang UI là chưa kiểm chứng. Cặp Cisco chỉ đủ kiểm tra hai trang ở mức API với `limit=1`.
     * Xác nhận: **Trang 1** (5 UUID) ≠ **Trang 2** (5 UUID khác, không trùng) → bấm quay lại **Trang 1** trả đúng 5 UUID ban đầu theo thứ tự.
     * Đổi bộ lọc từ Trang 2 → UI phải reset về Trang 1 và không gửi kèm cursor cũ.

5. **Đối chiếu 1-1 UI với API Lab Response (Bộ mẫu Cisco UP & DOWN — N42-74 / N42-73):**
   * Nhấn **`F12`** mở DevTools → tab **Network** → lọc **`Fetch/XHR`**.
   * Bấm lần lượt vào dòng **UP** và **DOWN** trên bảng để mở panel chi tiết (**AlertDetailDrawer**). Trong Network, chọn phản hồi detail đúng ID. Bằng chứng QA có `event_timestamp` và `received_at` trong query để định vị bản ghi.
   * Đối chiếu từng trường trên UI khớp 1-1 với JSON Response của `GET /api/v1/events` / `GET /api/v1/events/{id}`:

   | Sự kiện | `id` (Event UUID) | `event_timestamp` (UTC) | `hostname` | `vendor` | `interface` + `state` | `vendor_severity` / `severity` (`severity_label`) | `mnemonic` |
   | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
   | **Cisco UP (`XR-002`)** | `e34a8c01-030e-4574-a977-efe984eae166` | `2026-11-13T02:06:45.832000Z` | `127.0.0.1` | `cisco` | `TenGigE0/1/0/4 (UP)` | `3` / `null` (`UNKNOWN`) | `PKT_INFRA-LINK-3-UPDOWN` |
   | **Cisco DOWN (`XR-001`)** | `8a52dc80-99f1-49d4-b218-bcf055bfe49b` | `2026-11-13T02:06:45.781000Z` | `127.0.0.1` | `cisco` | `TenGigE0/1/0/4 (DOWN)` | `3` / `null` (`UNKNOWN`) | `PKT_INFRA-LINK-3-UPDOWN` |

   * `received_at` của cả 2 bản ghi trong DB lab `N42-35`: `2026-12-17T16:37:20.356451Z`.
   * Kết quả API đã ghi trong [UP](../../docs/evidence/n42-73/n42-73-20261219T043644Z/api-detail-XR-002.json) và [DOWN](../../docs/evidence/n42-73/n42-73-20261219T043644Z/api-detail-XR-001.json) đều HTTP 200. `vendor_severity=3`, `severity=null`, `severity_label=UNKNOWN` theo DTO đã kiểm tra. N42-74 ghi `normalized_severity=MAJOR` ở parser. Ghi riêng nếu UI hiển thị khác DTO.

---

## 4. Biên bản chạy lại nghiệm thu (điền khi thành viên khác diễn tập theo guide)

| Thông tin | Giá trị |
| :--- | :--- |
| FE SHA đã ghi nhận | `ffdd0f8657a05d1fa1c3915047a09fa2c0a8479e` |
| FE SHA bản tích hợp cuối | `ffdd0f8657a05d1fa1c3915047a09fa2c0a8479e` |
| BE SHA thực chạy | Chưa xác minh. BE2 tham chiếu `9db0aa2` trên `main` |
| BE image ID đã ghi nhận | `sha256:b0447713800bc665dee473eb4a05fff78277a3092349f2927837a20af30c1273` |
| Người thực hiện | Điền khi chạy |
| QA/BE phối hợp | Ngô Châu Kiệt (QA), Phạm Tấn Thành (BE2) |
| Thời gian đã ghi nhận | `2026-12-22 22:00 ICT (UTC+7)` |
| Thời gian lượt chạy mới | `2026-12-22 22:00 ICT (UTC+7)` |
| Môi trường đã ghi nhận | API Lab, Compose `n42-pipeline-verify`, HTTP `127.0.0.1:18080` |
| Migration | Storage v2 theo BE2. Phiên bản thực áp dụng chưa xác minh |
| Nguồn DB | `n42` theo BE2. Bộ dữ liệu thực chạy chưa xác minh |
| Đường dẫn bằng chứng lượt mới | Điền thư mục hoặc liên kết |

| Hạng mục | Expected | Actual | Trạng thái | Ảnh / log Network |
| :--- | :--- | :--- | :--- | :--- |
| API Lab | Hiển thị `HEALTHY` | Ảnh hiển thị `API Lab`, `HEALTHY`, SSE đã kết nối và 57 sự kiện | Đạt | `01-api-lab-healthy.png` |
| Cisco UP/DOWN | UI khớp hai ID của bộ mẫu chuẩn N42-74 | Ảnh lọc Cisco với hostname `huawei-core-01`, thời gian 23/12/2026 và hai dòng UP/DOWN. Khác hostname, thời gian và UUID chuẩn | Chưa đạt đối chiếu bộ mẫu chuẩn | `02-cisco-filter.png`; còn thiếu JSON danh sách tương ứng bộ chuẩn |
| Chi tiết UP/DOWN | Trường UI khớp JSON sự kiện chuẩn hóa | UI hiển thị `GigabitEthernet0/1` UP/DOWN. UUID UP `844e5b20-5923-4ac9-9dfd-a91f5bcb771b`, DOWN `d897688f-aead-4197-be54-e2ea6ca5d4ae`. | Đã kiểm chứng | `03-detail-up.png`, `04-detail-down.png`; cần JSON sự kiện chuẩn hóa |
| Phân trang | `1 → 2 → 1`, ID đúng thứ tự, không trùng giữa hai trang | Đã cung cấp video `05-page-1-2-1.mp4` | Đã kiểm chứng | frontend\docs\05-page-1-2-1.mp4 |
| SSE | UI cập nhật theo sự kiện của lượt chạy | Pass | Đã kiểm chứng | stream-200.png |
| Phân quyền | Kết quả theo ma trận quyền đã duyệt | Chưa kiểm chứng | Chưa kiểm chứng | Chưa có bằng chứng |


