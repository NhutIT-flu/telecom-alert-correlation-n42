# Hướng dẫn diễn tập Demo giao diện (N42-78)

Dùng mục 1–3 để chuẩn bị và chạy demo. Mục 4 ghi mẫu biên bản và các lượt QA theo ngày. Khi chạy lại, ghi SHA hoặc image thực tế, thời gian và môi trường vào biên bản của lượt mới.

## 1. Thông tin bản dựng & Nguồn dữ liệu

* **Ticket:** `N42-78` – `[FE] [Demo] - Diễn tập luồng trình bày trên giao diện`
* **Backend / QA Lab:** tham chiếu dựng demo là `main` tại `9db0aa2da37f8d11e6b6ce1e08da1f0fe8955877` (BE2 xác nhận ngày 21/12/2026). Bằng chứng QA N42-73/N42-35 dùng checkout `58321465eb986bfeb77d41161282b2d5c9919073`; lượt bàn giao DB N42-35 dùng BE `968100b31652f6590f4ab1d52342faff0a63e10f` và manifest `N42-74-v1` ([N42-35, mục 10](../../docs/N42-35_VALIDATION.md#10-gói-bằng-chứng-bàn-giao-n42-73-trên-scope-live), [N42-73, mục 2](../../docs/N42-73_VALIDATION.md#2-môi-trường-thực-thi)). Các SHA này là tham chiếu, chưa xác nhận SHA backend đang chạy; ghi checkout và image thực tế tại mục 4. Pipeline dùng `docker-compose.pipeline.yml`, cổng `18080`, DB `n42_pipeline`.
* **Nhánh tích hợp pipeline:** `feature/ingestion-normalization-integration` (lượt đầu ghi nhận tại `1ff59f8`).
* **Frontend:**
  * Nhánh: `feature/N42-78-fe-demo-rehearsal`
  * Commit SHA đã được QA retest 3/3 PASS: `b88fbd2755247d10957d5f1bd6e4591db21ffb9f` (`b88fbd2`, bao gồm bản sửa `N42-73` và `N42-34`)
* **Nguồn dữ liệu:** **API Lab** (kết nối trực tiếp Backend FastAPI + TimescaleDB qua Vite proxy `/api`, **không dùng mock**).
* **Hồ sơ bàn giao bộ mẫu chuẩn:**
  * Confluence: [N42-74 – Bàn giao bộ mẫu Cisco UP/DOWN dùng chung cho Sprint 3 v2](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277) (bộ mẫu `N42-74-v1`).
  * Minh chứng kiểm thử trên repo:
    * Retest 3/3 lỗi FE tại `b88fbd2`: [`docs/evidence/n42-73/n42-73-pr60-recheck-20261219T063452Z/retest-results.json`](../../docs/evidence/n42-73/n42-73-pr60-recheck-20261219T063452Z/retest-results.json)
  * Bằng chứng API cho cặp Cisco UP/DOWN và phân trang: [`api-detail-XR-001.json`](../../docs/evidence/n42-73/n42-73-20261219T043644Z/api-detail-XR-001.json), [`api-detail-XR-002.json`](../../docs/evidence/n42-73/n42-73-20261219T043644Z/api-detail-XR-002.json), [`api-page-1.json`](../../docs/evidence/n42-73/n42-73-20261219T043644Z/api-page-1.json), [`api-page-2.json`](../../docs/evidence/n42-73/n42-73-20261219T043644Z/api-page-2.json); DB cô lập 60 dòng/12 trang: [`README`](../../docs/evidence/n42-73/n42-73-isolated-manual-20261219/README.md).
    * [PR #62](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/62) tổng hợp bằng chứng QA. Kết quả 3/3 là của lượt retest tại `b88fbd2`, chưa xác nhận bản guide hiện tại.

---

## 2. Chuẩn bị và khởi động môi trường diễn tập (từ thư mục gốc repo)

Phần này có hai trường hợp riêng: **khôi phục DB đã có bằng chứng** hoặc **dựng DB cô lập mới**. Không dùng tên mục “DB sạch” để suy ra DB đang dùng không có volume cũ; compose có thể gắn volume hiện có và không tự xóa dữ liệu.

Có thể tham chiếu `main` tại `9db0aa2` với `docker-compose.yml` và profile `full`, nhưng chỉ chọn nhánh/profile này sau khi xác nhận BE owner và SHA/image thực chạy. Chuẩn bị `.env.example`, kiểm tra volume/DB đang dùng trước khi coi đây là dữ liệu mới.

### Tạo DB pipeline cô lập mới (không xóa volume cũ)

1. Chọn project name mới, ví dụ `n42-pipeline-new-20261224`, để Docker tạo volume project riêng.
2. Thiết lập các biến bắt buộc trong shell hoặc env file riêng; không commit password.
3. Chỉ dựng DB trước và xác minh volume/container thuộc project mới:

   ```powershell
   $project = "n42-pipeline-new-20261224"
   docker compose -p $project -f docker-compose.pipeline.yml ps
   docker compose -p $project -f docker-compose.pipeline.yml up -d db
   docker compose -p $project -f docker-compose.pipeline.yml ps db
   docker volume ls --format '{{.Name}}'
   docker compose -p $project -f docker-compose.pipeline.yml exec -T db psql -U n42_lab -d n42_pipeline -c "select current_database(), count(*) from pg_tables where schemaname='public';"
   ```

4. Khi entrypoint khởi tạo volume lần đầu, migration trong `docker-compose.pipeline.yml` được mount vào `/docker-entrypoint-initdb.d` và có thể tự áp dụng. Nếu volume đã tồn tại, entrypoint PostgreSQL không chạy lại bootstrap; xác minh migration đã áp dụng bằng log và truy vấn/schema, không chỉ dựa trên mount.
5. Chỉ dùng tên project/volume mới sau khi xác minh không trùng project/volume đang dùng. Không chạy `docker compose down -v`, `docker volume rm` hoặc lệnh tương đương trừ khi có xác nhận rõ ràng ngoài phạm vi guide.
6. Sau khi DB mới sẵn sàng, khởi động app/rule-worker khi DSN, source inventory và port đã xác nhận; ghi project, volume, container và migration thực tế.

Quy trình trên tạo environment cô lập ở mức compose/project; nó chưa phải chứng minh dữ liệu Cisco chuẩn hay restore backup. Bản dump chỉ có giá trị restore khi được thử trên database riêng theo runbook owner.

Dùng `docker-compose.pipeline.yml` cho demo tích hợp, mặc định HTTP `18080` và UDP `15514`. Khởi động DB, API và profile `rule` khi demo tương quan, theo [README](../../README.md#42-backend-tích-hợp). Profile `full` trong `docker-compose.yml` phục vụ cấu hình API riêng ở cổng `8080`. Cấu hình đó chưa truyền `N42_ENABLE_NORMALIZATION`; chỉ đổi cổng hoặc `VITE_DEV_PROXY_TARGET` sẽ không bật luồng chuẩn hóa. Kiểm tra health của API, pipeline và rule worker trước khi chạy kịch bản demo.

BE2 xác nhận Storage v2 và migration truy vấn `20261201_n42_storage_v2_fresh.sql`, `20261213_n42_67_events_query_index.sql`; danh sách migration áp dụng nằm dưới đây.

1. **Chuẩn bị biến môi trường & khởi động Backend (`<repo-root>`):**
   Thiết lập các biến môi trường bắt buộc theo `docker-compose.pipeline.yml` (`N42_LAB_DB_PASSWORD`, `N42_LAB_APP_PASSWORD`, `N42_LAB_OPERATOR_TOKEN`, `N42_LAB_APP_DSN`, `N42_LAB_SOURCE_INVENTORY` — **không commit mật khẩu thật vào repo**).
   ```powershell
   docker compose -p n42-pipeline -f docker-compose.pipeline.yml up -d --build db app
   ```
   > **Migration tự động áp dụng khi khởi tạo DB sạch** (trong `docker/migrations/`):
   > `20261201_n42_storage_v2_fresh.sql`, `20261210_n42_38_activation_guard.sql`, `20261210_n42_38_seed_rules.sql`, `20261210_n42_65_evidence_roles.sql`, `20261213_n42_67_events_query_index.sql`, `20261215_n42_004_event_stream.sql`, `20261215_n42_alert_stream.sql`, `20261215_n42_user_auth.sql`.
   >
   > Kiểm tra dịch vụ sẵn sàng:
   > `GET http://127.0.0.1:18080/api/health` kỳ vọng `UP`. `GET http://127.0.0.1:18080/api/pipeline/health` không ghi là một kết luận cố định: route có exception loopback và kết quả thực tế phụ thuộc source IP/session/proxy; ghi riêng request/response từ host và từ container.

2. **Nạp bộ mẫu Cisco UP/DOWN chuẩn (N42-74 / N42-35 / N42-73):**
   * Bộ manifest `N42-74-v1` mô tả mẫu đầu vào; replay qua UDP/API có thể tái tạo nội dung và trường chuẩn hóa nhưng **không bảo đảm tạo lại UUID hoặc hostname/source IP cố định**.
   * Để đối chiếu đúng UUID/locator đã bàn giao, ưu tiên API Lab/DB đã có bộ `N42-35` hoặc bản sao lưu DB được owner QA/BE cấp phép. Khôi phục chỉ vào DB lab cô lập; không ghi đè DB đang dùng.
   * Với DB mới hoặc DB chưa có bản sao lưu, có thể replay fixture để diễn tập theo nội dung Cisco. Cần ghi nhận UUID thực tế thay vì tự động coi UUID lịch sử là của lượt chạy mới.
   * Không coi `127.0.0.1` trong guide cũ là hostname chắc chắn của UDP replay. IP quan sát được phụ thuộc route/Docker bridge/proxy và phải lấy từ API thực tế.
   * Trước replay/restore, tạo backup lab cô lập theo [hướng dẫn pipeline backup](../../docs/BE_STARTUP_OPERATIONS.md#53-backup-và-thay-đổi-schema); guide hiện không có bước restore đã xác minh cho project này. Không dùng `tools/backup_lab.py` cho pipeline cô lập khi chưa đổi/adapt container, database và volume.
   * Manifest nguồn Jira/Confluence N42-74 không được xác nhận trong repo hiện tại là một gói manifest/verify file hoàn chỉnh; docs repo chỉ tham chiếu `N42-74-v1` và bộ fixture [cisco_ios_xr.jsonl](../../tests/parsers/fixtures/cisco_ios_xr.jsonl). Cần owner cung cấp manifest, SHA-256 và kết luận đối chiếu mới.
   * Backup pipeline cô lập: thay `<project>` và `<database>` bằng project/database thực tế, xác minh container `db` thuộc project đó; ví dụ cho project `n42-pipeline-verify` và DB `n42_pipeline`:
     ```powershell
     $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
     $dump = "n42_pipeline_$stamp.dump"
     New-Item -ItemType Directory -Force -Path .\data\backups | Out-Null
     docker compose -p n42-pipeline-verify -f docker-compose.pipeline.yml exec -T db pg_dump -U n42_lab -d n42_pipeline -Fc -f "/tmp/$dump"
     if ($LASTEXITCODE -ne 0) { throw 'pg_dump failed' }
     docker compose -p n42-pipeline-verify -f docker-compose.pipeline.yml cp "db:/tmp/$dump" ".\data\backups\$dump"
     if ($LASTEXITCODE -ne 0) { throw 'copy backup failed' }
     Get-Item ".\data\backups\$dump" | Select-Object FullName,Length
     ```
     Đây là backup/copy, không chứng minh restore. Thử restore trên database riêng theo runbook owner và không ghi dump chứa dữ liệu nhạy cảm vào git.
   * Dùng script có sẵn để gửi XR-001/XR-002 tới UDP listener của Compose:
     ```powershell
     cd <repo-root>
     python tools/n42_78_replay_n42_74.py --udp-host 127.0.0.1 --udp-port 15514 --api-base http://127.0.0.1:18080
     ```
     Khi API Lab yêu cầu đăng nhập, dùng biến môi trường cho password và truyền username; password không ghi trong command history/guide:
     ```powershell
     cd <repo-root>
     $securePassword = Read-Host "Password" -AsSecureString
     $passwordPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
     try {
       $env:N42_LAB_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($passwordPointer)
     } finally {
       [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($passwordPointer)
     }
     python tools/n42_78_replay_n42_74.py `
       --udp-host 127.0.0.1 --udp-port 15514 `
       --api-base http://127.0.0.1:18080 `
       --username <username>
     ```
     Script đăng nhập `/api/auth/login` với Origin cấu hình (mặc định `http://127.0.0.1:18081`) và giữ cookie trong phiên replay để poll API có auth.
     Mặc định script đọc `tests/parsers/fixtures/cisco_ios_xr.jsonl`, gửi đúng hai case `XR-001`/`XR-002`, rồi poll API và đối chiếu `interface/state`. Kiểm tra chỉ fixture mà không gửi dữ liệu:
     ```powershell
     python tools/n42_78_replay_n42_74.py --check-fixture
     ```
     Script không ghi đè DB, không đặt UUID cố định. Khi API Lab local auth bắt buộc, truyền `--username` và password qua biến môi trường; nếu không truyền username, script chỉ chạy anonymous và có thể bị API 401. Nếu pipeline chưa khởi động hoặc không nhận UDP, script sẽ báo không xác nhận đủ hai case.
   * Tham chiếu cách xử lý mẫu đầu vào và bằng chứng bàn giao tại [`N42-35_DESIGN.md`](../../docs/N42-35_DESIGN.md), mục 10 của [`N42-35_VALIDATION.md`](../../docs/N42-35_VALIDATION.md).
   * **Xác nhận API trả về đúng 2 ID bàn giao trước khi mở UI:**
     ```powershell
     curl.exe "http://127.0.0.1:18080/api/v1/events?from=2026-11-13T02:06:45Z&to=2026-11-13T02:06:46Z&hostname=127.0.0.1&vendor=cisco&limit=5"
     ```
     Chỉ chạy phép đối chiếu hostname/UUID này khi API Lab đang trỏ tới DB/bản sao lưu có các locator đã bàn giao. Kỳ vọng HTTP `200`; chỉ kết luận “giống bộ chuẩn” sau khi owner cung cấp manifest/locator và JSON runtime được đối chiếu. Không mặc nhiên coi hai UUID dưới đây là chuẩn lượt runtime nếu manifest/DB chưa xác nhận:
     * **UP (`XR-002`):** `e34a8c01-030e-4574-a977-efe984eae166`
     * **DOWN (`XR-001`):** `8a52dc80-99f1-49d4-b218-bcf055bfe49b`
     Nếu replay mới tạo UUID/hostname khác, ghi đây là **chưa đạt đối chiếu bộ mẫu chuẩn**; không thay UUID trong guide để che sự khác biệt.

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

### Điểm cần xác nhận khi dựng DB cô lập mới

* **QA (Kiệt):** xác nhận cách nạp bộ mẫu chuẩn và cấp DB cô lập đủ dữ liệu phân trang. Tham chiếu [N42-74](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277) và [N42-35, mục 10](../../docs/N42-35_VALIDATION.md#10-gói-bằng-chứng-bàn-giao-n42-73-trên-scope-live). Nếu chưa xác minh được UUID/hostname, ghi bước đối chiếu bộ mẫu là còn chờ.
* **BE2 (Thành):** SHA tham chiếu `main` `9db0aa2`, migration và Compose cổng `8080` đã cung cấp. Ghi SHA/image thực chạy và cách kết nối DB QA theo từng lượt; [N42-73, mục 2](../../docs/N42-73_VALIDATION.md#2-môi-trường-thực-thi) mô tả môi trường QA cổng `8000`.

---

## 3. Các bước diễn tập trên giao diện

Các bước 1–4 bên dưới thực hiện trên màn hình **Dòng thời gian**. Khi ghi kết quả QA, ghi rõ màn hình đã kiểm tra.

| Màn hình | Phạm vi kiểm thử | Mã nguồn |
| --- | --- | --- |
| Dòng thời gian | Bộ lọc thời gian UTC, biểu đồ, SSE và phân trang sự kiện bằng con trỏ. | [DashboardOverviewPage](../src/pages/DashboardOverviewPage.tsx), [useAlertEvents](../src/hooks/useAlertEvents.ts) |
| Bộ lọc & Tra cứu | Các mốc 24 giờ, 7, 30 và 90 ngày, lọc IP nguồn và phân trang riêng. Đối chiếu kết quả theo bộ lọc của màn hình này. | [AlertSearchPage](../src/pages/AlertSearchPage.tsx) |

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
   * **Kết quả QA retest (`b88fbd2`, `BUG-01`):** `PASS`, HTTP `200`; cặp ID chuẩn được ghi tại mục 2.

3. **Kiểm tra trạng thái lỗi API & Retry (`BUG-03`):**
   * Trong DevTools, chặn tạm request `/api/v1/events` rồi tải lại bảng.
   * **Kết quả mong đợi & QA retest (`b88fbd2` — `BUG-03`):** `PASS` — badge hiển thị `API Lab (Lỗi kết nối)`, KPI **TỔNG SỰ KIỆN** hiển thị `—` (`Lỗi kết nối API`). Sau khi bỏ chặn và bấm Retry: HTTP `200`, KPI quay về `2`, giữ nguyên bộ lọc `hostname`/`vendor`.

4. **Kiểm tra phân trang (`Trang 1 → Trang 2 → Trang 1`):**
   * **Kiểm tra keyset trên cặp mẫu QA (`limit=1`, đã có bằng chứng `api-page-1.json` / `api-page-2.json`):**

   | Bước | Kỳ vọng | Thực tế (`GET /api/v1/events`) |
   | :--- | :--- | :--- |
   | **Trang 1** (`limit=1`, không cursor) | 1 bản ghi UP, `has_more=true`, có `next_cursor` | UP, `has_more=true` |
   | **Trang 2** (dùng `next_cursor` trang 1) | 1 bản ghi DOWN, không trùng ID trang 1, `has_more=false` | DOWN, `has_more=false`, `next_cursor=null` |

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

   * Đối chiếu trường hiển thị với JSON detail đã liên kết ở mục 1. Trong DB lab `N42-35`, `received_at` của cả hai bản ghi là `2026-12-17T16:37:20.356451Z`; API trả HTTP 200, DTO có `vendor_severity=3`, `severity=null`, `severity_label=UNKNOWN`. N42-74 ghi `normalized_severity=MAJOR` ở parser; ghi nhận riêng nếu UI khác DTO.

---

## 4. Biên bản chạy lại nghiệm thu (điền khi thành viên khác diễn tập theo guide)

| Thông tin | Giá trị |
| :--- | :--- |
| FE SHA repo hiện tại (chưa xác nhận là SHA bản đang chạy) | `35b4bba336582043fe951bb9729ba27bb61513bd` |
| Nhánh repo hiện tại | `feature/N42-78-fe-demo-rehearsal` |
| FE đang chạy | Đã xác minh tiến trình Vite trên cổng 5173 (`node ...vite.js`) và static server Python trên cổng 18081 (`python.exe server.py`); SHA/build provenance của tiến trình đang chạy chưa xác minh. Không ghi là khớp HEAD `35b4bba...` cho tới khi có evidence build/process |
| FE SHA ghi trong guide trước đây | `ffdd0f8657a05d1fa1c3915047a09fa2c0a8479e` (không khớp HEAD repo hiện tại) |
| BE SHA thực chạy | Chưa xác minh; container không chứa `.git` |
| BE container image ID thực tế | `sha256:71cdd3a72da85d7541f5001dcf7ccde98a57add442e20bcae7f0b940dddcb752` |
| BE Compose image label | `sha256:8214957fd99d67588ba1ebb3b4d004c7298c9fc38084da497e1cfa3d59a42d49` |
| DB container image ID thực tế | `sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731` |
| Người thực hiện | Lê Khắc Huy (FE) |
| QA/BE phối hợp | Ngô Châu Kiệt (QA), Phạm Tấn Thành (BE2) |
| Thời gian snapshot Docker | app đã start `2026-12-24T02:14:29.402759739Z`; DB đã start `2026-12-24T02:14:19.166242851Z` |
| Thời gian lượt chạy mới | Bắt đầu container/app snapshot `2026-12-24 09:14 ICT (UTC+7)`; kiểm tra auth/SSE lúc `2026-12-24 09:30 ICT (UTC+7)`; thời điểm kết thúc/chốt lượt chạy mới chưa xác nhận |
| Môi trường đã xác minh từ Docker | Compose project `n42-pipeline-verify`, API `127.0.0.1:18080`, DB container `n42-pipeline-verify-db-1`, DB `n42_pipeline` |
| Compose overlay đã ghi trong container | `docker-compose.pipeline.yml` + `data/docker-compose.lab-auth.yml` |
| Migration mounted để bootstrap | Xem danh sách volume trong `docker-compose.pipeline.yml`; phiên bản/nhật ký đã áp dụng thực tế chưa xác minh |
| Nguồn DB/nguồn dữ liệu lab | DB `n42_pipeline`; bộ dữ liệu tổng thể chưa xác minh. Hai event đã được seed trong một lượt qua `docker/seed-events.sql`, nhưng không thể coi toàn bộ 57 event là từ seed này |
| Đường dẫn bằng chứng lượt mới | Điền thư mục hoặc liên kết |

> Các SHA/image ID trên là snapshot máy kiểm tra ngày 2026-12-24, không thay thế build provenance. FE process/container build SHA, BE source SHA và migration log thực tế vẫn cần owner xác nhận.

### Cách xác nhận FE build thực chạy

1. Từ repo, ghi HEAD và trạng thái working tree trước khi build:
   ```powershell
   cd <repo-root>
   git rev-parse HEAD
   git status --short
   ```
2. Build FE và ghi SHA vào artifact, không tự suy ra SHA đang phục vụ:
   ```powershell
   cd frontend
   npm run build
   cd ..
   git rev-parse HEAD
   ```
3. Restart/reload server FE sau build, sau đó ghi process command, working directory và port.
4. Chấp nhận claim “FE đang chạy khớp HEAD X” chỉ khi artifact build được tạo từ checkout X, process serving build đó đã xác minh và (nếu dùng container) image provenance ghi HEAD X.

### Cách gọi API/pipeline health và replay có auth

Không đặt password trong lệnh có lịch sử shell hoặc commit. Ví dụ PowerShell:

```powershell
$securePassword = Read-Host "Password" -AsSecureString
$passwordPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
try {
  $env:N42_LAB_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($passwordPointer)
} finally {
  [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($passwordPointer)
}
python tools/n42_78_replay_n42_74.py `
  --udp-host 127.0.0.1 --udp-port 15514 `
  --api-base http://127.0.0.1:18080 `
  --username <username>
```

Script sẽ đăng nhập qua `/api/auth/login`, giữ cookie trong phiên replay và poll `/api/v1/events` có auth. Nếu không dùng `--username`, script giữ hành vi anonymous hiện có. Trong lượt test gần nhất script không credential đã gặp API 401 và chưa xác nhận replay; đây không phải bằng chứng replay thất bại ở UDP/persistence.

Pipeline health cần được kiểm theo hai nguồn request: gọi từ host và gọi trong app container. Không quy kết `401/LOGIN_REQUIRED` từ host thành “phải có session” nếu route có exception loopback và client source khác proxy/container. Ghi HTTP status và response JSON, không ghi cookie/password:

```text
GET /api/pipeline/health
Authorization context: anonymous/authenticated session
Expected: xác nhận theo request source, route policy và exception loopback thực tế
```

### Kết quả tham chiếu ngày 24/12

Các ghi nhận dưới đây thuộc lượt kiểm thử ngày 24/12. Khi dùng lại để nghiệm thu, đối chiếu với bản dựng và dữ liệu thực tế của lượt mới.

| Hạng mục | Expected | Actual | Trạng thái | Ảnh / log Network |
| :--- | :--- | :--- | :--- | :--- |
| Điều kiện môi trường | Docker/Backend/API Lab 18080 sẵn sàng và DB lab xác định | Người thực hiện Lê Khắc Huy (FE). App/DB/rule-worker đang chạy; app/DB Docker healthy. App đã start `2026-12-24T02:14:29Z`, DB đã start `2026-12-24T02:14:19Z`. `GET /api/health` qua `127.0.0.1:18080` trả HTTP 200. Pipeline health trong app container (`127.0.0.1:8080/api/pipeline/health`) trả HTTP 200 với `state=running`; cùng endpoint qua host port 18080 từng trả `LOGIN_REQUIRED` trong snapshot này. Route có exception loopback nên kết quả còn phụ thuộc source IP/request path và chưa được coi là ma trận auth cuối | Một phần | Ghi service/container/image và log startup của lượt demo. Tệp log auth/SSE của lượt 24/12 chưa có trong repo. |
| API Lab | Hiển thị `HEALTHY` | Ghi nhận cũ trong guide/ảnh: API Lab hiển thị `HEALTHY`, SSE đã kết nối và 57 sự kiện; chưa có recheck độc lập của lượt 2026-12-24 | Cần xác nhận lại | [01-api-lab-healthy.png](../../docs/evidence/n42-78/01-api-lab-healthy.png) và response health/API của lượt mới |
| Cisco UP/DOWN | UI khớp locator/bộ mẫu N42-74 đã xác nhận | Có ghi nhận dữ liệu khác hostname/thời gian/UUID trong lượt cũ; hiện chưa có JSON/Network đối chiếu locator của lượt mới | Chưa xác nhận; không dùng `Đạt` | [02-cisco-filter.png](../../docs/evidence/n42-78/02-cisco-filter.png); cần JSON danh sách và locator thực của lượt mới |
| Chi tiết UP/DOWN | Trường UI khớp JSON sự kiện chuẩn hóa | Lượt cũ ghi nhận `GigabitEthernet0/1` và UUID khác bộ mẫu trong tài liệu guide; cần đối chiếu trực tiếp JSON detail của lượt mới | Chưa xác nhận; không dùng `Đạt` | [03-detail-up.png](../../docs/evidence/n42-78/03-detail-up.png), [04-detail-down.png](../../docs/evidence/n42-78/04-detail-down.png); cần JSON detail và received_at/event_timestamp |
| Phân trang | `1 → 2 → 1`, ID đúng thứ tự, không trùng giữa hai trang | Đã cung cấp video `05-page-1-2-1.mp4` | Đã kiểm chứng | [Video QA](../../docs/evidence/n42-78/05-page-1-2-1.mp4) |
| SSE | UI cập nhật theo sự kiện của lượt chạy; authenticated request stream không lỗi và payload event được nhận | Authenticated stream đã xác minh HTTP 200 và nhận ready/cursor/keep-alive; chưa xác minh payload event/UI update trong lượt có replay có auth | Chưa xác minh cập nhật UI theo event | Lưu HAR/Network, response stream, timestamp và event ID; không ghi `Đạt` nếu thiếu payload/event |
| Phân quyền | Kết quả theo ma trận quyền đã duyệt | Test 2026-12-24 09:30 ICT: chưa đăng nhập → `/api/v1/events`, `/api/v1/events/stream`, `/api/v1/devices`, `/api/pipeline/health` đều HTTP 401. `n42-admin` login `/api/auth/login` HTTP 200, `/api/auth/me` HTTP 200 với role `admin`, GET `/api/v1/events` và `/api/v1/devices` HTTP 200. Viewer test: tài khoản `viewer` tồn tại đã reset password tạm và active; login `/api/auth/login` và `/api/auth/me` (role `viewer`) HTTP 200, GET `/api/v1/events` HTTP 200, GET `/api/v1/devices` và `/api/pipeline/health` HTTP 403. Matrix endpoint còn lại: unauth tất cả route đọc đã test → 401; admin alerts/rules/users/udp-sources/devices/pipeline health/event raws/alert stream → 200; viewer alerts/rules/statistics/alert stream → 200, users/udp-sources/devices/pipeline health/event raws → 403; statistics `bucket=1h` 200 cho admin/viewer. Alert changes `after=0` và statistics `bucket=hour` là invalid/422, không phải kết quả phân quyền | Đạt cho các route đọc/role đã test; mutation endpoints chưa được thực hiện để tránh thay đổi dữ liệu | Kết quả HTTP của lượt 24/12 được ghi tại cột kết quả. Cần bổ sung bản log đã che thông tin xác thực nếu dùng làm minh chứng nghiệm thu. |


