# Bảng đối chiếu dữ liệu mẫu phân trang Cisco — Hợp đồng N42-62

- **Thẻ Jira:** N42-75
- **Phiên bản hợp đồng áp dụng:** `OpenAPI 1.0.0` (`N42-62` / `frontend/src/types/alert.ts` — `EventView`, `EventListResponse`) tham chiếu từ `INTERFACES.md v0.9`
- **Quy tắc sắp xếp & tie-breaker:** `event_timestamp DESC, id ASC` (mới nhất trước; nếu trùng `event_timestamp` thì `id` tăng dần)

---

## 1. Danh sách ID & Thứ tự mong đợi (Expected)

### Page 1 (`events-page-1.json`)
- `has_more`: `true`
- `total_matched`: `6`
- `next_cursor`: `eyJldmVudF90aW1lc3RhbXAiOiIyMDI2LTEyLTA0VDA4OjAwOjAwWiIsImlkIjoiZXZ0LWNpc2NvLTAwMDMifQ==`

| STT | `id` | `event_timestamp` | `hostname` | `interface` | `state` | `mnemonic` | `severity` (`severity_label`) | `timestamp_origin` |
|---:|---|---|---|---|---|---|---|---|
| 1 | `evt-cisco-0001` | `2026-12-04T08:05:00Z` | `rtr-core-hn-01` | `GigabitEthernet0/0/1` | `DOWN` | `LINK-3-UPDOWN` | `3` (`Error`) | `PARSED` |
| 2 | `evt-cisco-0002` | `2026-12-04T08:02:00Z` | `rtr-core-hn-01` | `GigabitEthernet0/0/1` | `DOWN` | `LINEPROTO-5-UPDOWN` | `5` (`Notice`) | `PARSED` |
| 3 | `evt-cisco-0003` | `2026-12-04T08:00:00Z` | `sw-dist-hcm-02` | `TenGigabitEthernet1/0/4` | `UP` | `LINK-3-UPDOWN` | `3` (`Error`) | `PARSED` |

### Page 2 (`events-page-2.json`)
- `has_more`: `false`
- `total_matched`: `6`
- `next_cursor`: `null`

| STT | `id` | `event_timestamp` | `hostname` | `interface` | `state` | `mnemonic` | `severity` (`severity_label`) | `timestamp_origin` |
|---:|---|---|---|---|---|---|---|---|
| 1 | `evt-cisco-0004` | `2026-12-04T08:00:00Z` | `sw-dist-hcm-02` | `TenGigabitEthernet1/0/4` | `UP` | `LINEPROTO-5-UPDOWN` | `5` (`Notice`) | `PARSED` |
| 2 | `evt-cisco-0005` | `2026-12-04T07:55:00Z` | `rtr-edge-dn-01` | `null` | `null` | `SYS-5-CONFIG_I` | `5` (`Notice`) | `INFERRED` |
| 3 | `evt-cisco-0006` | `2026-12-04T07:50:00Z` | `rtr-pe-hn-03` | `GigabitEthernet0/1/0` | `DOWN` | `BGP-5-ADJCHANGE` | `5` (`Notice`) | `RECEIVED_FALLBACK` |

> **Điểm kiểm chứng trùng `event_timestamp`:** `evt-cisco-0003` (cuối Page 1) và `evt-cisco-0004` (đầu Page 2) có cùng `event_timestamp = 2026-12-04T08:00:00Z`. Nhờ tie-breaker `id ASC`, `evt-cisco-0003` đứng trước `evt-cisco-0004` và không bị lặp hay mất bản ghi khi chuyển trang.

### Empty Page (`events-empty.json`)
- `items`: `[]`
- `next_cursor`: `null`
- `has_more`: `false`
- `total_matched`: `0`

### Error Response (`events-error.json`)
- HTTP Status dự kiến: `400 Bad Request` (hoặc `422 Unprocessable Entity`)
- `error.code`: `INVALID_TIME_RANGE`
- `error.message`: `"Tham số 'from' phải nhỏ hơn hoặc bằng 'to' và đúng định dạng ISO-8601 UTC."`

---

## 2. Các giả định chờ BE2 (Thành) xác nhận

1. **Định dạng `next_cursor`:** Sử dụng opaque base64-encoded JSON (`{"event_timestamp":"...","id":"..."}`). Nếu BE2 dùng định dạng khác (ví dụ HMAC token hoặc keyset khác), FE/QA chỉ cần giữ nguyên tính chất opaque string.
2. **Quy tắc tie-breaker:** Giả định `event_timestamp DESC, id ASC`. Nếu BE2 dùng `id DESC`, cần cập nhật lại thứ tự `evt-cisco-0004` và `evt-cisco-0003`.
3. **Cấu trúc Error Response:** Giả định `{ "error": { "code": string, "message": string, "details"?: object } }`.

---

## 3. Hướng dẫn tái sử dụng cho N42-34 (FE) & N42-73 (QA)

- **FE (N42-34):** Import trực tiếp `FIXTURE_N42_62_PAGE_1`, `FIXTURE_N42_62_PAGE_2`, `FIXTURE_N42_62_EMPTY`, `FIXTURE_N42_62_ERROR` từ `frontend/src/fixtures` hoặc gọi qua `fixtureAdapter.getPaginatedEvents(...)` để kiểm thử phân trang, trạng thái rỗng và trạng thái lỗi.
- **QA (N42-73):** Dùng bảng ID & thứ tự ở Mục 1 làm dữ liệu expected khi đối soát API lab và kiểm thử E2E không mất/lặp ID qua ranh giới trang.
