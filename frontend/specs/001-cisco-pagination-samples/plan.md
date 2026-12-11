# Implementation Plan: Bộ dữ liệu mẫu phân trang cảnh báo Cisco (N42-75)

**Branch**: `001-cisco-pagination-samples` | **Date**: 2026-12-04 | **Spec**: [spec.md](file:///d:/HKDN/telecom-alert-correlation-n42/specs/001-cisco-pagination-samples/spec.md)
**Input**: Feature specification from `specs/001-cisco-pagination-samples/spec.md`

## Summary

Chuẩn bị bộ dữ liệu mẫu phân trang theo hợp đồng API Cisco (N42-62, OpenAPI `1.0.0`) trong `frontend/src/fixtures/` gồm:
- 2 trang phản hồi mẫu (`page 1`, `page 2`) khớp kiểu `EventListResponse` và `EventView` trong `frontend/src/types/alert.ts`, có nhóm bản ghi trùng `event_timestamp` vắt ngang ranh giới 2 trang.
- 1 mẫu phản hồi trang rỗng (`items: []`, `has_more: false`, `next_cursor: null`).
- 1 mẫu phản hồi lỗi API theo hợp đồng N42-62.
- Tài liệu đối chiếu (`EXPECTED.md`) ghi rõ danh sách ID, thứ tự mong đợi (`event_timestamp DESC, id ASC`), phiên bản hợp đồng N42-62 và các giả định chờ BE2 (Thành) xác nhận, phục vụ trực tiếp cho N42-34 (FE) và N42-73 (QA).

## Technical Context

**Language/Version**: TypeScript 5.x + JSON fixtures (Frontend React + Vite)
**Primary Dependencies**: React, Vite, `frontend/src/types/alert.ts` (`EventView`, `EventListResponse`)
**Storage**: Static JSON files trong `frontend/src/fixtures/`
**Testing**: TypeScript type-check (`tsc --noEmit`), Vitest/unit test kiểm tra schema & thứ tự phân trang (nếu có)
**Target Platform**: Web (Frontend Vite/React) & QA E2E / API Lab
**Project Type**: Frontend fixture & documentation package
**Constraints**:
- Dữ liệu hoàn toàn giả lập (RFC 1918 / TEST-NET `203.0.113.0/24`), không chứa credential, log thật hoặc thông tin thiết bị production.
- Không tự ý sửa `EventView` / `EventListResponse` trong `frontend/src/types/alert.ts` nếu chưa có TL phê duyệt.

## Constitution Check

*GATE: Passed.*
- Tuân thủ `AGENTS.md`: dùng dữ liệu giả lập, không push thẳng `main`, bám sát hợp đồng `N42-62` và `frontend/src/types/alert.ts`.

## Project Structure

### Documentation (this feature)

```text
specs/001-cisco-pagination-samples/
├── plan.md              # Kế hoạch triển khai này
├── spec.md              # Đặc tả yêu cầu N42-75
└── checklists/
    └── requirements.md  # Checklist chất lượng đặc tả
```

### Source Code (repository root)

```text
frontend/src/
├── types/
│   └── alert.ts                      # Kiểu EventView, EventListResponse (đã có)
├── services/
│   └── fixtureAdapter.ts             # Bộ chuyển đổi fixture hiện có (đối chiếu/mở rộng nếu cần)
└── fixtures/
    ├── n42-62/
    │   ├── events-page-1.json        # Trang 1 (has_more: true, next_cursor != null)
    │   ├── events-page-2.json        # Trang 2 (has_more: false, next_cursor: null, có trùng timestamp)
    │   ├── events-empty.json         # Trang rỗng (items: [], has_more: false, next_cursor: null)
    │   ├── events-error.json         # Phản hồi lỗi API theo N42-62
    │   └── EXPECTED.md               # Bảng đối chiếu ID, thứ tự, phiên bản hợp đồng & giả định
    └── index.ts                      # Export hiện có
```

## Phase 1: Design & Verification Plan

1. **Đối chiếu schema**: Kiểm tra từng trường của `EventView` và `EventListResponse` trong `frontend/src/types/alert.ts` để đảm bảo 100% JSON fixture hợp lệ về kiểu dữ liệu.
2. **Thiết kế dữ liệu 2 trang mẫu**:
   - Tổng số bản ghi mẫu: 6 bản ghi Cisco (port `UP`/`DOWN`, `severity`, `hostname`, `interface`, `mnemonic`, `timestamp_origin`).
   - Chia làm 2 trang (mỗi trang 3 bản ghi): `page 1` (`has_more: true`, `next_cursor` base64), `page 2` (`has_more: false`, `next_cursor: null`).
   - Có nhóm bản ghi trùng `event_timestamp` nằm vắt ngang ranh giới giữa cuối `page 1` và đầu `page 2` để kiểm chứng tie-breaker `event_timestamp DESC, id ASC`.
3. **Thiết kế trang rỗng & phản hồi lỗi**:
   - `events-empty.json`: `{ "items": [], "next_cursor": null, "has_more": false, "total_matched": 0 }`.
   - `events-error.json`: `{ "error": { "code": "INVALID_TIME_RANGE", "message": "...", "details": { ... } } }`.
4. **Tạo tài liệu đối chiếu `EXPECTED.md`**:
   - Ghi rõ phiên bản hợp đồng N42-62 (`OpenAPI 1.0.0` / `INTERFACES.md v0.9`).
   - Bảng danh sách ID và thứ tự mong đợi cho từng trang.
   - Các giả định chờ BE2 (Thành) xác nhận (định dạng `next_cursor`, tie-breaker `id ASC`, cấu trúc `error`).
5. **Kiểm tra hợp lệ**: Chạy `npm run build` hoặc `npx tsc --noEmit` trong `frontend/` để đảm bảo không có lỗi TypeScript.
