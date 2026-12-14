# Kế hoạch kỹ thuật: Biểu đồ thống kê cảnh báo (N42-41)

**Branch**: `feature/N42-41-realtime-chartjs` | **Date**: 2026-12-09 | **Spec**: [spec.md](file:///d:/HKDN/telecom-alert-correlation-n42/specs/001-alert-statistics-chart/spec.md)

## Technical Context

- **Language / Framework**: React `^19.3.1`, TypeScript `~6.0.3`, Vite `^8.3.6`
- **Styling & Icons**: Tailwind CSS `^3.4.19`, `lucide-react` `^1.70.0`
- **HTTP Client**: `axios` `^1.21.0`
- **Charting Library**: `chart.js` + `react-chartjs-2` *(cần xác nhận cài đặt vì chưa có trong `frontend/package.json`)*
- **API Contract**: `GET /api/v1/statistics/events?from=<UTC>&to=<UTC>&bucket=<bucket>` (OpenAPI `review.2`, đang `OPEN - not approved`; thẻ `N42-39` đang `To Do` nên dùng mock fallback tách biệt trong tầng `api`).

## Project Structure (Frontend)

```text
frontend/src/
├── api/
│   ├── statisticsApi.ts       # Gọi GET /api/v1/statistics/events + mock fallback
│   └── mockStatistics.ts      # Dữ liệu mẫu đúng lược đồ AlertEvent / OpenAPI review.2
├── hooks/
│   └── useAlertStatistics.ts  # Quản lý state (loading/empty/error/data), AbortController, polling
├── components/
│   └── AlertStatisticsChart.tsx # Biểu đồ Chart.js + bộ lọc thời gian/bucket + trạng thái UI
└── types/
    └── statistics.ts          # Kiểu dữ liệu StatisticsPoint, Severity, StatisticsQuery
```

## Implementation Phases

### Phase 1: Kiểu dữ liệu & Tầng API (`types/statistics.ts`, `api/statisticsApi.ts`, `api/mockStatistics.ts`)
- Định nghĩa enum `Severity`: `CRITICAL | MAJOR | WARNING | INFO | DEBUG | UNKNOWN` và bảng màu chuẩn (`CRITICAL` đỏ, `MAJOR` cam, `WARNING` vàng, `INFO` xanh).
- Viết hàm `fetchAlertStatistics({ from, to, bucket, signal })` dùng `axios` với `AbortSignal`.
- Cung cấp `mockStatistics` cho phép kiểm thử các kịch bản: dữ liệu bình thường, dữ liệu bằng `0` / rỗng, khoảng thiếu, và lỗi API.

### Phase 2: Custom Hook (`hooks/useAlertStatistics.ts`)
- Quản lý `data`, `isLoading`, `error`, `lastUpdated`.
- Dùng `AbortController` hủy request cũ khi `from`, `to`, `bucket` thay đổi nhanh (tránh race condition).
- Hỗ trợ polling theo chu kỳ cấu hình; tự động `clearInterval` và `abort()` khi component unmount.
- Khi lỗi xảy ra: giữ nguyên `error` state rõ ràng, **không** thay thế bằng giá trị `0`.

### Phase 3: Giao diện Biểu đồ (`components/AlertStatisticsChart.tsx`)
- Render biểu đồ cột/đường theo thời gian bằng `react-chartjs-2` (`Chart.js`), hỗ trợ responsive và tooltip rõ ràng.
- Bộ lọc khoảng thời gian (`from`, `to` quy đổi UTC `[from, to)`) và `bucket` có thể điều khiển bằng bàn phím (`tabIndex`, `aria-label`).
- Hiển thị tách biệt 3 trạng thái: **Đang tải**, **Không có dữ liệu (rỗng)**, và **Lỗi** (kèm nút thử lại).

### Phase 4: Kiểm thử & Đối chiếu (`TC-UI-001`, `TC-UI-006`)
- Chạy `npm run build` và `npm run lint` trong `frontend/`.
- Kiểm tra thủ công các ca biên: dữ liệu `0`, khoảng thiếu, đổi bộ lọc liên tục, tắt/mở màn hình kiểm tra không còn request nền.
