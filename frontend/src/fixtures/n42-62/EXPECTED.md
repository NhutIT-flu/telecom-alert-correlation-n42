# Bảng đối chiếu dữ liệu mẫu phân trang Cisco — Hợp đồng N42-62

- **Thẻ Jira:** N42-75
- **Phiên bản hợp đồng áp dụng:** `OpenAPI 1.0.0` (`N42-62` / `frontend/src/types/alert.ts` — `EventView`, `EventListResponse`) tham chiếu từ `INTERFACES.md v0.9`
- **Quy tắc sắp xếp & tie-breaker:** `event_timestamp DESC, id DESC` (mới nhất trước; nếu trùng `event_timestamp` thì `id` giảm dần — đã chốt với BE2 theo `docs/N42-62_DESIGN.md` Mục 4.3)

---

## 1. Danh sách ID & Thứ tự mong đợi (Expected)

### Page 1 (`events-page-1.json`)
- `has_more`: `true`
- `total_matched`: `6`
- `next_cursor`: `eyJ0cyI6IjIwMjYtMTItMDRUMDg6MDA6MDArMDA6MDAiLCJpZCI6IjAwMDAwMDAwLTAwMDAtNDAwMC04MDAwLTAwMDAwMDAwMDAwNCJ9`

| STT | `id` | `event_timestamp` | `hostname` | `interface` | `state` | `mnemonic` | `severity` (`severity_label`) | `timestamp_origin` |
|---:|---|---|---|---|---|---|---|---|
| 1 | `00000000-0000-4000-8000-000000000001` | `2026-12-04T08:05:00Z` | `rtr-core-hn-01` | `GigabitEthernet0/0/1` | `DOWN` | `LINK-3-UPDOWN` | `3` (`Error`) | `PARSED` |
| 2 | `00000000-0000-4000-8000-000000000002` | `2026-12-04T08:02:00Z` | `rtr-core-hn-01` | `GigabitEthernet0/0/1` | `DOWN` | `LINEPROTO-5-UPDOWN` | `5` (`Notice`) | `PARSED` |
| 3 | `00000000-0000-4000-8000-000000000004` | `2026-12-04T08:00:00Z` | `sw-dist-hcm-02` | `TenGigabitEthernet1/0/4` | `UP` | `LINEPROTO-5-UPDOWN` | `5` (`Notice`) | `PARSED` |

### Page 2 (`events-page-2.json`)
- `has_more`: `false`
- `total_matched`: `6`
- `next_cursor`: `null`

| STT | `id` | `event_timestamp` | `hostname` | `interface` | `state` | `mnemonic` | `severity` (`severity_label`) | `timestamp_origin` |
|---:|---|---|---|---|---|---|---|---|
| 1 | `00000000-0000-4000-8000-000000000003` | `2026-12-04T08:00:00Z` | `sw-dist-hcm-02` | `TenGigabitEthernet1/0/4` | `UP` | `LINK-3-UPDOWN` | `3` (`Error`) | `PARSED` |
| 2 | `00000000-0000-4000-8000-000000000005` | `2026-12-04T07:55:00Z` | `rtr-edge-dn-01` | `null` | `null` | `SYS-5-CONFIG_I` | `5` (`Notice`) | `INFERRED` |
| 3 | `00000000-0000-4000-8000-000000000006` | `2026-12-04T07:50:00Z` | `rtr-pe-hn-03` | `GigabitEthernet0/1/0` | `DOWN` | `BGP-5-ADJCHANGE` | `5` (`Notice`) | `RECEIVED_FALLBACK` |

> **Điểm kiểm chứng trùng `event_timestamp`:** `00000000-0000-4000-8000-000000000004` (cuối Page 1) và `00000000-0000-4000-8000-000000000003` (đầu Page 2) có cùng `event_timestamp = 2026-12-04T08:00:00Z`. Nhờ tie-breaker `id DESC`, `00000000-0000-4000-8000-000000000004` đứng trước `00000000-0000-4000-8000-000000000003` và không bị lặp hay mất bản ghi khi chuyển trang.

### Empty Page (`events-empty.json`)
- `items`: `[]`
- `next_cursor`: `null`
- `has_more`: `false`
- `total_matched`: `0`

### Error Response (`events-error.json`)
- HTTP Status dự kiến: `400 Bad Request` (hoặc `422 Unprocessable Entity`)
- Format mặc định của FastAPI: `{"detail": "Tham số 'from' phải nhỏ hơn hoặc bằng 'to' và đúng định dạng ISO-8601 UTC."}`

---

## 2. Xác nhận từ BE2 (Thành) — Đã chốt

1. **Định dạng `next_cursor`:** URL-safe Base64-encoded JSON với key `"ts"` và `"id"` (`{"ts":"...","id":"..."}`) theo `encode_cursor` trong `app/schemas/event_contract.py`. FE giữ nguyên nguyên tắc coi `next_cursor` là opaque string.
2. **Quy tắc tie-breaker:** `event_timestamp DESC, id DESC` theo `docs/N42-62_DESIGN.md` Mục 4.3 (`00000000-0000-4000-8000-000000000004` đứng trước `00000000-0000-4000-8000-000000000003`).
3. **Cấu trúc Error Response:** Format mặc định của FastAPI (`{"detail": "..."}` cho 400/404/409/503 và `{"detail": [...]}` cho 422).

---

## 3. Hướng dẫn tái sử dụng cho N42-34 (FE) & N42-73 (QA)

- **FE (N42-34):** Import trực tiếp `FIXTURE_N42_62_PAGE_1`, `FIXTURE_N42_62_PAGE_2`, `FIXTURE_N42_62_EMPTY`, `FIXTURE_N42_62_ERROR` từ `frontend/src/fixtures` hoặc gọi qua `fixtureAdapter.getPaginatedEvents(...)` để kiểm thử phân trang, trạng thái rỗng và trạng thái lỗi.
- **QA (N42-73):** Dùng bảng ID & thứ tự ở Mục 1 làm dữ liệu expected khi đối soát API lab và kiểm thử E2E không mất/lặp ID qua ranh giới trang.
