# Hướng dẫn diễn tập Demo giao diện (N42-78)

## 1. Thông tin bản dựng & Nguồn dữ liệu

* **Ticket:** `N42-78` – `[FE] [Demo] - Diễn tập luồng trình bày trên giao diện`
* **Backend:**
  * Nhánh: `feature/ingestion-normalization-integration`
  * Commit SHA: `1ff59f8`
  * Cách chạy: `docker-compose.pipeline.yml` (cổng HTTP `18080`, TimescaleDB `n42_pipeline`)
* **Frontend:**
  * Nhánh hiện tại: `feature/N42-78-fe-demo-rehearsal` (tách từ `feature/N42-47-incident-drilldown-table` đã merge `origin/main`)
  * Commit SHA: `21d38fb`
* **Nguồn dữ liệu:** **API Lab** (kết nối trực tiếp Backend FastAPI + TimescaleDB qua Vite proxy `/api`, **không dùng mock**).

---

## 2. Khởi động môi trường chạy Demo

1. **Bật Backend (`D:\HKDN\n42-be`):**
   ```powershell
   docker compose -p n42-pipeline -f docker-compose.pipeline.yml up -d --build db app
   ```
   Kiểm tra `/api/health` và `/api/pipeline/health` trả về `UP` / `running`.

2. **Bật Frontend (`D:\HKDN\telecom-alert-correlation-n42\frontend`):**
   ```powershell
   $env:VITE_DEV_PROXY_TARGET="http://127.0.0.1:18080"
   npm run dev
   ```
   Mở `http://localhost:5173`, chọn tab **`API Lab`** và xác nhận **`TRẠNG THÁI HỆ THỐNG: HEALTHY`**.

---

## 3. Các bước diễn tập trên giao diện

1. **Quan sát Biểu đồ thống kê theo thời gian:**
   * Chọn mốc **`15 phút`** và **Gộp: `1 phút`**.
   * Kiểm tra các cột thống kê phân bố theo nhóm mức độ (`CRITICAL`, `MAJOR`, `WARNING`, `INFO`, `DEBUG`) từ `GET /api/v1/statistics/events`.

2. **Tìm sự kiện Cisco & lọc theo thiết bị / thời gian UTC:**
   * Mở **Bộ lọc cảnh báo đa chiều**:
     * Lọc theo **Hãng / Vendor** (ví dụ `Cisco IOS-XE`, `Huawei VRP`).
     * Lọc theo **Thiết bị (Hostname)** (ví dụ `cisco-core-01`) → bấm **Áp dụng bộ lọc**.
     * Lọc theo khoảng **Start UTC – End UTC** (ví dụ `2026-12-19T02:35:00Z` → `2026-12-19T02:40:00Z`) → bấm **Áp dụng bộ lọc**.

3. **Kiểm tra phân trang:**
   * Xóa bộ lọc về mặc định (`5 dòng / trang`).
   * Bấm chuyển **Trang 1 ↔ Trang 2** ở cuối bảng, xác nhận các bản ghi trên 2 trang khác nhau và **không trùng ID**.

4. **Đối chiếu 1-1 UI với API Lab Response:**
   * Nhấn **`F12`** mở DevTools → tab **Network** → lọc **`Fetch/XHR`**.
   * Bấm vào 1 dòng sự kiện Cisco trên bảng để mở panel chi tiết (**AlertDetailDrawer**).
   * Đối chiếu 4 trường trên UI khớp với JSON Response của `/api/v1/events`:
     * **ID:** `Event UUID` (ví dụ `26d72324-e8f1-4fd3-b9d8-1b583ab2ced7`) ↔ `"id"`
     * **Thiết bị:** `cisco-core-01` ↔ `"hostname"`
     * **Trạng thái:** `TenGigE0/0/0/0 (DOWN)` ↔ `"interface"` + `"state"`
     * **Nhãn severity:** `Notice (5)` ↔ `"severity"` + `"severity_label"`
