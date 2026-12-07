# N42-24 — Đối chiếu dữ liệu Cisco IOS XR UP/DOWN trên TimescaleDB (Storage v2)

- **Ticket Jira:** [N42-24](https://nhutp2945-1793259952237.atlassian.net/browse/N42-24)
- **Phụ trách:** Phạm Tấn Thành (BE2)
- **Nhánh triển khai:** `feature/N42-24-cisco-xr-storage-validation`
- **Base Commit SHA:** `5474efd38735da0053534f62b3cbfc9a2df50de8` (`5474efd`)
- **Phiên bản Schema:** `n42-storage-v2` ([`docker/migrations/20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql))
- **Môi trường DB lab đã kiểm chứng:** `PostgreSQL 16.15` + `TimescaleDB 2.31.0` (image `timescale/timescaledb:latest-pg16`)
- **Phụ thuộc:**
  - `N42-23` (`Done`): [`app/services/cisco_parser.py`](../app/services/cisco_parser.py)
  - `N42-30` (`Done`): [`docker/migrations/20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql)
  - `N42-62` (`Done`): [`app/schemas/event_contract.py`](../app/schemas/event_contract.py)
  - `N42-26` (`In Progress`): giữ nguyên `events.facility = NULL`, `events.severity = NULL` khi bản tin thiếu `<PRI>` theo hợp đồng, không tự điền `vendor_severity` vào cột `severity`.

---

## 1. Bảng ánh xạ đầu ra Parser (`CiscoAlertEvent`) → Cột lưu trữ Storage v2

Thực thi tại [`app/store/cisco_xr_validation.py`](../app/store/cisco_xr_validation.py) (`map_cisco_event_to_storage_v2`, `persist_cisco_event_v2`):

| Trường `CiscoAlertEvent` (N42-23) | Bảng đích Storage v2 | Cột / Đường dẫn lưu trữ | Quy tắc ánh xạ & Ghi chú |
| :--- | :--- | :--- | :--- |
| `id` | `events` | `id` (`UUID`) | Kết hợp với `received_at` thành PK tổ hợp `(id, received_at)` (locator) |
| `received_at` | `events` & `raw_syslogs` | `events.received_at`, `raw_syslogs.received_at`, `raw_syslogs.event_received_at` | Partition key của hypertable `events`; phải trùng khớp hai bảng (`ck_raw_creator_time_v2`) |
| `raw_payload` | `raw_syslogs` | `raw_payload` (`TEXT`) | Bảng `events` không có cột `raw_payload`; lưu nguyên trạng tại `raw_syslogs` và liên kết qua `events.creator_raw_id` |
| `source_ip` | `events` | `source_ip` (`VARCHAR(45)`) | IP nguồn gửi gói tin (`192.0.2.10`) |
| `hostname` | `events` | `hostname` (`VARCHAR(255)`) | Khi log thiếu hostname, parser gán `source_ip` (`192.0.2.10`); không nhận nhầm `LC/0/1/CPU0` |
| `event_timestamp` | `events` | `event_time` (`TIMESTAMPTZ`) | Mốc thời gian sự kiện đã chuẩn hóa về UTC |
| `timestamp_inferred` / `timestamp_origin` | `events` | `time_status` (`VARCHAR(10)`) + `attributes->>'timestamp_origin'` | `inferred` khi suy diễn năm; giữ `INFERRED` trong `attributes` |
| `facility` | `events` | `facility` (`SMALLINT`) | `NULL` khi bản tin thiếu `<PRI>` |
| `severity` | `events` | `severity` (`SMALLINT`) | `NULL` khi bản tin thiếu `<PRI>` (không tự điền `vendor_severity`) |
| `vendor_severity` | `events` | `attributes->>'vendor_severity'` | Giá trị gốc từ mã Cisco (`3` trong `PKT_INFRA-LINK-3-UPDOWN`) |
| `normalized_severity` / `severity_source` / `severity_conflict` | `events` | `attributes` (`JSONB`) | Lưu `MAJOR` / `VENDOR` / `false`; `severity_label = "UNKNOWN"` khi `severity IS NULL` |
| `interface` | `events` | `attributes->>'interface'` | Tên cổng (`TenGigE0/1/0/4`) |
| `state` | `events` | `attributes->>'state'` | Trạng thái vận hành (`DOWN` hoặc `UP`) |
| `card_location` | `events` | `attributes->>'card_location'` | Vị trí card phần cứng (`LC/0/1/CPU0`) |
| `vendor` / `program` / `mnemonic` / `category` / `message` | `events` | `vendor`, `program`, `mnemonic`, `category`, `message` | Lưu trực tiếp tại các cột tương ứng (`category = 'link_status'`) |
| `parse_status` | `events` & `raw_syslogs` | `events.normalization_status`, `raw_syslogs.parse_status` | `parsed` → `'success'`; `partial` → `'partial'`; `fallback` → không ghi `events`, cập nhật `raw_syslogs.parse_status = 'failed'` và `parse_error` |

> **Xử lý nhánh lỗi (Raw-first & Fallback):**
> - `persist_cisco_event_v2` commit `raw_syslogs` (`parse_status = 'pending'`) ở giao dịch 1 trước khi ghi `events` ở giao dịch 2. Nếu ghi `events` thất bại, giao dịch 2 rollback nhưng bản tin gốc trong `raw_syslogs` vẫn được bảo toàn.
> - Bản tin `fallback` không được chèn vào `events` (tránh vào hàng đợi `correlation_status = 'pending'`) mà chỉ cập nhật `raw_syslogs` sang `parse_status = 'failed'` kèm `parse_error`.

---

## 2. Dữ liệu đầu vào (2 mẫu Cisco IOS XR UP/DOWN)

- **Bối cảnh giả lập:** `source_ip = "192.0.2.10"`, `source_timezone = UTC+07:00`, `received_at = 2026-11-13T02:06:46Z`, `ingest_source = "udp"`, `correlation_scope = "live"`.
- **Mẫu 1 (`ios_xr_port_down`):**
  `LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: %PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down`
- **Mẫu 2 (`ios_xr_port_up`):**
  `LC/0/1/CPU0:Nov 13 09:06:45.832 +07: ifmgr[193]: %PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Up`

---

## 3. Truy vấn đối soát trên DB lab

Truy vấn từ bảng `events` qua locator `(e.id, e.received_at)` và đối chiếu bản tin gốc tại `raw_syslogs` qua `e.creator_raw_id`:

```sql
SELECT
    e.id::text AS event_id,
    e.received_at,
    e.event_time,
    e.time_status,
    e.source_ip,
    e.hostname,
    e.facility,
    e.severity,
    e.vendor,
    e.program,
    e.mnemonic,
    e.category,
    e.normalization_status,
    e.correlation_scope,
    e.message,
    e.attributes,
    e.creator_raw_id::text AS creator_raw_id,
    r.raw_payload,
    r.ingest_source,
    r.parse_status AS raw_parse_status,
    r.event_id::text AS raw_event_id,
    r.event_received_at AS raw_event_received_at
FROM public.events e
JOIN public.raw_syslogs r
  ON r.raw_id = e.creator_raw_id
 AND r.event_id = e.id
 AND r.event_received_at = e.received_at
 AND r.correlation_scope = e.correlation_scope
WHERE e.id = %s::uuid
  AND e.received_at = %s;
```

---

## 4. Bảng đối soát Expected / Actual (trên TimescaleDB 2.31.0 / PostgreSQL 16.15)

| Trường đối chiếu | Expected (DOWN) | Actual (DOWN) | Expected (UP) | Actual (UP) | Kết quả |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `source_ip` | `192.0.2.10` | `192.0.2.10` | `192.0.2.10` | `192.0.2.10` | Khớp |
| `hostname` (thiếu hostname) | `192.0.2.10` | `192.0.2.10` | `192.0.2.10` | `192.0.2.10` | Khớp |
| `attributes.card_location` | `LC/0/1/CPU0` | `LC/0/1/CPU0` | `LC/0/1/CPU0` | `LC/0/1/CPU0` | Khớp |
| `attributes.interface` | `TenGigE0/1/0/4` | `TenGigE0/1/0/4` | `TenGigE0/1/0/4` | `TenGigE0/1/0/4` | Khớp |
| `attributes.state` | `DOWN` | `DOWN` | `UP` | `UP` | Khớp |
| `event_time` | `2026-11-13 02:06:45.781000+00:00` | `2026-11-13 02:06:45.781000+00:00` | `2026-11-13 02:06:45.832000+00:00` | `2026-11-13 02:06:45.832000+00:00` | Khớp |
| `received_at` | `2026-11-13 02:06:46+00:00` | `2026-11-13 02:06:46+00:00` | `2026-11-13 02:06:46+00:00` | `2026-11-13 02:06:46+00:00` | Khớp |
| `time_status` | `inferred` | `inferred` | `inferred` | `inferred` | Khớp |
| `facility` (thiếu PRI) | `NULL` | `null` | `NULL` | `null` | Khớp |
| `severity` (thiếu PRI) | `NULL` | `null` | `NULL` | `null` | Khớp |
| `attributes.vendor_severity` | `3` | `3` | `3` | `3` | Khớp |
| `attributes.severity_label` | `UNKNOWN` | `UNKNOWN` | `UNKNOWN` | `UNKNOWN` | Khớp |
| `vendor` / `program` / `mnemonic` | `cisco` / `ifmgr` / `PKT_INFRA-LINK-3-UPDOWN` | `cisco` / `ifmgr` / `PKT_INFRA-LINK-3-UPDOWN` | `cisco` / `ifmgr` / `PKT_INFRA-LINK-3-UPDOWN` | `cisco` / `ifmgr` / `PKT_INFRA-LINK-3-UPDOWN` | Khớp |
| `category` | `link_status` | `link_status` | `link_status` | `link_status` | Khớp |
| `raw_syslogs.raw_payload` | Bản tin gốc DOWN | Khớp nguyên trạng | Bản tin gốc UP | Khớp nguyên trạng | Khớp |
| `raw_syslogs.ingest_source` / `parse_status` | `udp` / `success` | `udp` / `success` | `udp` / `success` | `udp` / `success` | Khớp |

> **Lưu ý cho N42-35 (QA) và N42-62:** `cisco_parser.py` trả `category = "link_status"` (khác với giá trị minh họa `"interface_status"` trong fixture tĩnh `tests/fixtures/contract_v1/event_view_ios_xr.json`).

---

## 5. Lệnh chạy lại và kết quả kiểm chứng

```powershell
pytest tests/test_n42_24_cisco_xr_storage_validation.py -v
```

```text
tests/test_n42_24_cisco_xr_storage_validation.py::test_map_cisco_xr_up_down_to_storage_v2_unit PASSED [ 50%]
tests/test_n42_24_cisco_xr_storage_validation.py::test_cisco_xr_up_down_storage_v2_timescaledb_validation PASSED [100%]

2 passed in 10.50s
```

