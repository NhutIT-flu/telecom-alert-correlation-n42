# Danh sách công việc (Tasks): Biểu đồ thống kê cảnh báo (N42-41)

**Input**: [spec.md](file:///d:/HKDN/telecom-alert-correlation-n42/specs/001-alert-statistics-chart/spec.md), [plan.md](file:///d:/HKDN/telecom-alert-correlation-n42/specs/001-alert-statistics-chart/plan.md)  
**Branch**: `feature/N42-41-realtime-chartjs`

## Phase 1: Thiết lập (Setup)

- [x] T001 Tạo nhánh `feature/N42-41-realtime-chartjs` từ nhánh hiện tại
- [x] T002 Cài đặt `chart.js` và `react-chartjs-2` trong `frontend/package.json`

## Phase 2: Nền tảng dữ liệu & API (Foundational)

- [x] T003 [P] Định nghĩa kiểu dữ liệu `Severity`, `StatisticsBucket`, `StatisticsQuery`, `AlertStatisticsPoint`, `AlertStatisticsResponse` và `SEVERITY_META` trong `frontend/src/types/statistics.ts`
- [x] T004 [P] Tạo dữ liệu giả lập tuân thủ OpenAPI `review.2` trong `frontend/src/api/mockStatistics.ts`
- [x] T005 Tạo tầng gọi API `fetchAlertStatistics` (hỗ trợ `AbortSignal` và mock fallback) trong `frontend/src/api/statisticsApi.ts`

## Phase 3: User Story 1 & 2 — Biểu đồ, Bộ lọc & Trạng thái UI (P1)

- [x] T006 Tạo custom hook `useAlertStatistics` quản lý `loading`/`empty`/`error`/`data` trong `frontend/src/hooks/useAlertStatistics.ts`
- [x] T007 Tạo component `AlertStatisticsChart` dùng `react-chartjs-2` với bộ lọc thời gian, `bucket` và 3 trạng thái `loading`/`empty`/`error` trong `frontend/src/components/AlertStatisticsChart.tsx`
- [x] T008 Gắn `AlertStatisticsChart` vào trang Dashboard chính trong `frontend/src/`

## Phase 4: User Story 3 — Polling & Kiểm thử biên (P2)

- [x] T009 Triển khai polling theo chu kỳ cấu hình, `AbortController` hủy request chồng nhau và cleanup khi unmount trong `frontend/src/hooks/useAlertStatistics.ts`
- [x] T010 Chạy `npm run build` và `npm run lint` trong `frontend/` sau khi tích hợp Dashboard
- [ ] T011 Kiểm thử thủ công theo `TC-UI-001` và `TC-UI-006` (dữ liệu `0`, khoảng thiếu, đổi bộ lọc liên tục, trạng thái lỗi không thay bằng `0`, thao tác bàn phím/focus)
