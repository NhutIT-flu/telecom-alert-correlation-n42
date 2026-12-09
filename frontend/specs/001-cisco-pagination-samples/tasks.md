# Tasks: Bộ dữ liệu mẫu phân trang cảnh báo Cisco (N42-75)

**Input**: Design documents from `specs/001-cisco-pagination-samples/`
**Prerequisites**: `plan.md` (required), `spec.md` (required)

## Phase 1 (Ngày 1): Tạo dữ liệu mẫu 2 trang, trang rỗng và phản hồi lỗi (N42-62)

- [x] T001 Tạo thư mục `frontend/src/fixtures/n42-62/`
- [x] T002 [P] Tạo `frontend/src/fixtures/n42-62/events-page-1.json` theo schema `EventListResponse` & `EventView` (`has_more: true`, `next_cursor` base64, 3 bản ghi Cisco giả lập, bản ghi cuối trùng `event_timestamp` với đầu trang 2)
- [x] T003 [P] Tạo `frontend/src/fixtures/n42-62/events-page-2.json` theo schema `EventListResponse` & `EventView` (`has_more: false`, `next_cursor: null`, 3 bản ghi Cisco giả lập, bản ghi đầu trùng `event_timestamp` với cuối trang 1 để kiểm chứng tie-breaker `event_timestamp DESC, id ASC`)
- [x] T004 [P] Tạo `frontend/src/fixtures/n42-62/events-empty.json` (`items: []`, `has_more: false`, `next_cursor: null`, `total_matched: 0`)
- [x] T005 [P] Tạo `frontend/src/fixtures/n42-62/events-error.json` theo cấu trúc `{ "error": { "code": "...", "message": "...", "details": ... } }`

## Phase 2 (Ngày 2): Bảng đối chiếu Expected, Giả định & Kiểm tra tương thích FE

- [ ] T006 Tạo `frontend/src/fixtures/n42-62/EXPECTED.md` ghi rõ danh sách ID và thứ tự mong đợi (`event_timestamp DESC, id ASC`) cho Page 1, Page 2, Empty, Error; phiên bản hợp đồng N42-62 (`OpenAPI 1.0.0` / `INTERFACES.md v0.9`); và các giả định chờ BE2 (Thành) xác nhận
- [ ] T007 Export các fixture N42-62 trong `frontend/src/fixtures/n42-62/index.ts` và `frontend/src/fixtures/index.ts` với kiểu `EventListResponse` từ `frontend/src/types/alert.ts`
- [ ] T008 Kiểm tra tương thích với `frontend/src/services/fixtureAdapter.ts` (đảm bảo đọc được phản hồi phân trang N42-62 mà không phá vỡ `getEvents` hiện tại)
- [ ] T009 Chạy kiểm tra TypeScript & build FE (`npx tsc --noEmit` / `npm run build` trong `frontend/`) để xác nhận toàn bộ fixture và adapter hợp lệ về kiểu dữ liệu

## Phase 3 (Ngày 3): Đối chiếu xác nhận của BE2, Kiểm tra tái sử dụng & Bàn giao

- [ ] T010 Đối chiếu & cập nhật fixture / `EXPECTED.md` theo phản hồi xác nhận từ Thành (BE2) về trường, thứ tự tie-breaker, định dạng `next_cursor` và `error`
- [ ] T011 Kiểm tra khả năng dùng lại trực tiếp bộ mẫu và `EXPECTED.md` cho N42-34 (FE kiểm tra API lab) và N42-73 (QA đối soát E2E)
- [ ] T012 Hoàn thiện checklist bàn giao và cập nhật trạng thái trên thẻ Jira N42-75

## Dependencies & Execution Order

- **Phase 1 (Ngày 1: T001–T005)** → **Phase 2 (Ngày 2: T006–T009)** → **Phase 3 (Ngày 3: T010–T012)**.
- Các task `[P]` trong Phase 1 có thể thực hiện song song sau khi `T001` hoàn thành.
