# N42-25 — Đối chiếu dữ liệu Juniper vMX/vJunos UP/DOWN trên TimescaleDB (Storage v2)

- **Ticket Jira:** [N42-25](https://nhutp2945-1793259952237.atlassian.net/browse/N42-25)
- **Phụ trách:** Phạm Tấn Thành (BE2)
- **Nhánh triển khai:** `feature/N42-25-juniper-storage-validation`
- **Base Commit SHA:** `ddafb02583f2599c8ed51c2deab46d4e66c01f9c` (`ddafb02`)
- **Phiên bản Schema:** `n42-storage-v2` ([`docker/migrations/20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql))
- **Môi trường DB lab đã kiểm chứng:** `PostgreSQL 16.15` + `TimescaleDB 2.31.0` (image `timescale/timescaledb:latest-pg16`)
- **Phụ thuộc:**
  - `N42-68` (`Done`): [`app/services/juniper_parser.py`](../app/services/juniper_parser.py)
  - `N42-30` (`Done`): [`docker/migrations/20261201_n42_storage_v2_fresh.sql`](../docker/migrations/20261201_n42_storage_v2_fresh.sql)
  - `N42-62` (`Done`): [`app/schemas/event_contract.py`](../app/schemas/event_contract.py)
  - `N42-26` (`In Progress`): giữ nguyên `events.facility = NULL`, `events.severity = NULL` khi bản tin thiếu `<PRI>`, ưu tiên mức `<PRI>` khi có xung đột với `vendor_severity`.

---

## 1. Phạm vi định dạng vMX/vJunos thực sự có mẫu và đã chạy

- **Định dạng đã chạy kiểm chứng:** Syslog Juniper định dạng `%DAEMON-<4|5>-SNMP_TRAP_LINK_<DOWN|UP>: ifIndex <N>, ifAdminStatus <state>, ifOperStatus <state>, ifName <iface>` trích từ bộ mẫu mentor & corpus đã kiểm chứng của `N42-68` ([`tests/parsers/fixtures/juniper_vmx_vjunos.jsonl`](../tests/parsers/fixtures/juniper_vmx_vjunos.jsonl)), bao gồm:
  - 2 mẫu mentor `vMX` (`MX2010_RE0`, thiếu `<PRI>`, có sẵn ca `ifAdminStatus up(1)` khác `ifOperStatus down(2)`).
  - 1 mẫu đối chứng `vMX` có `ifAdminStatus testing(3)` khác `ifOperStatus down(2)`.
  - 1 mẫu đối chứng `vJunos` (`vjunos-pe-01`) có `<134>` (`PRI`) và múi giờ tường minh `+07:00`.
- **Giới hạn phạm vi:** Chưa thu thập/chạy trên bản tin raw chụp trực tiếp từ node vJunos thực tế trên PNETLab; việc đối soát thực địa trên lab sẽ thực hiện bổ sung khi hạ tầng PNETLab sẵn sàng.

---

## 2. Bảng ánh xạ đầu ra Parser (`JuniperAlertEvent`) → Cột lưu trữ Storage v2

Thực thi tại [`app/store/juniper_validation.py`](../app/store/juniper_validation.py) (`map_juniper_event_to_storage_v2`, `persist_juniper_event_v2`):

| Trường `JuniperAlertEvent` (N42-68) | Bảng đích Storage v2 | Cột / Đường dẫn lưu trữ | Quy tắc ánh xạ & Ghi chú |
| :--- | :--- | :--- | :--- |
| `id` | `events` | `id` (`UUID`) | Kết hợp với `received_at` thành PK tổ hợp `(id, received_at)` (locator) |
| `received_at` | `events` & `raw_syslogs` | `events.received_at`, `raw_syslogs.received_at`, `raw_syslogs.event_received_at` | Partition key của hypertable `events`; phải trùng khớp hai bảng (`ck_raw_creator_time_v2`) |
| `raw_payload` | `raw_syslogs` | `raw_payload` (`TEXT`) | Bảng `events` không có cột `raw_payload`; lưu nguyên trạng tại `raw_syslogs` và liên kết qua `events.creator_raw_id` |
| `source_ip` | `events` | `source_ip` (`VARCHAR(45)`) | IP nguồn gửi gói tin (`192.0.2.20` hoặc `192.0.2.21`) |
| `hostname` | `events` | `hostname` (`VARCHAR(255)`) | Tên thiết bị Juniper (`MX2010_RE0`, `vjunos-pe-01`) |
| `event_timestamp` | `events` | `event_time` (`TIMESTAMPTZ`) | Mốc thời gian sự kiện đã chuẩn hóa về UTC |
| `timestamp_inferred` / `timestamp_origin` | `events` | `time_status` (`VARCHAR(10)`) + `attributes->>'timestamp_origin'` | `inferred` khi thiếu múi giờ (áp `source_timezone`); `parsed` khi có đủ năm + offset |
| `facility` | `events` | `facility` (`SMALLINT`) | `NULL` khi thiếu `<PRI>`; `16` khi `<134>` (`134 // 8`) |
| `severity` | `events` | `severity` (`SMALLINT`) | `NULL` khi thiếu `<PRI>`; `6` khi `<134>` (`134 % 8`, không tự điền `vendor_severity`) |
| `vendor_severity` | `events` | `attributes->>'vendor_severity'` | Giá trị gốc từ mã Juniper (`4` hoặc `5` trong `%DAEMON-<N>-...`) |
| `normalized_severity` / `severity_source` / `severity_conflict` | `events` | `attributes` (`JSONB`) | Lưu mức nghiệp vụ (`WARNING`/`INFO`), nguồn (`VENDOR`/`PRI`), cờ xung đột (`true` khi `PRI != vendor_severity`); `severity_label = "UNKNOWN"` khi `severity IS NULL`, `"INFORMATIONAL"` khi `severity = 6` |
| `interface` | `events` | `attributes->>'interface'` | Tên cổng trích từ `ifName` (`ge-3/2/4`, `ge-2/2/5`, `ge-2/2/6`, `ge-0/0/3`) |
| `state` | `events` | `attributes->>'state'` | Trạng thái vận hành trích **duy nhất** từ `ifOperStatus` (`DOWN` hoặc `UP`) |
| `if_admin_status` | `events` | `attributes->>'if_admin_status'` | Trạng thái quản trị tách riêng từ `ifAdminStatus` (`UP`, `TESTING`, ...) |
| `if_index` | `events` | `attributes->>'if_index'` | Chỉ số giao diện SNMP trích từ `ifIndex` (`1646`, `568`, `569`, `803`) |
| `vendor` / `program` / `mnemonic` / `category` / `message` | `events` | `vendor`, `program`, `mnemonic`, `category`, `message` | Lưu trực tiếp tại các cột tương ứng (`vendor = 'juniper'`, `program = 'mib2d'`, `category = 'link_status'`) |
| `parse_status` | `events` & `raw_syslogs` | `events.normalization_status`, `raw_syslogs.parse_status` | `parsed` → `'success'`; `partial` → `'partial'`; `fallback` → không ghi `events`, cập nhật `raw_syslogs.parse_status = 'failed'` và `parse_error` |

> **Xử lý nhánh lỗi (Raw-first & Fallback):**
> - `persist_juniper_event_v2` commit `raw_syslogs` (`parse_status = 'pending'`) ở giao dịch 1 trước khi ghi `events` ở giao dịch 2. Nếu ghi `events` thất bại, giao dịch 2 rollback nhưng bản tin gốc trong `raw_syslogs` vẫn được bảo toàn.
> - Bản tin `fallback` không được chèn vào `events` mà chỉ cập nhật `raw_syslogs` sang `parse_status = 'failed'` kèm `parse_error`.

---

## 3. Dữ liệu đầu vào (4 mẫu Juniper vMX/vJunos UP/DOWN & đối chứng)

- **Bối cảnh giả lập:** `source_timezone = UTC+07:00`, `received_at = 2026-11-11T02:00:00Z`, `ingest_source = "udp"`, `correlation_scope = "live"`.
- **Mẫu 1 (`juniper_vmx_port_down` — Mentor DOWN, `ifAdminStatus != ifOperStatus`):**
  `Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4` (`source_ip = "192.0.2.20"`)
- **Mẫu 2 (`juniper_vmx_port_up` — Mentor UP):**
  `Nov 10 04:40:54.213 2026 MX2010_RE0 mib2d[11256]: %DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 568, ifAdminStatus up(1), ifOperStatus up(1), ifName ge-2/2/5` (`source_ip = "192.0.2.20"`)
- **Mẫu 3 (`juniper_vmx_admin_testing_oper_down` — Đối chứng `ifAdminStatus testing(3)` vs `ifOperStatus down(2)`):**
  `Nov 11 08:15:05.200 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 569, ifAdminStatus testing(3), ifOperStatus down(2), ifName ge-2/2/6` (`source_ip = "192.0.2.20"`)
- **Mẫu 4 (`juniper_vjunos_pri_conflict` — Đối chứng vJunos có `<PRI>` & timezone tường minh):**
  `<134>Nov 11 08:15:30.500 2026 +07:00 vjunos-pe-01 mib2d[3200]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 803, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-0/0/3` (`source_ip = "192.0.2.21"`)

---

## 4. Truy vấn đối soát trên DB lab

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

## 5. Bảng đối soát Expected / Actual (trên TimescaleDB 2.31.0 / PostgreSQL 16.15)

| Trường đối chiếu | Mẫu 1 (`vMX DOWN`) | Mẫu 2 (`vMX UP`) | Mẫu 3 (`testing/down`) | Mẫu 4 (`vJunos + PRI`) | Kết quả (Expected = Actual) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `source_ip` | `192.0.2.20` | `192.0.2.20` | `192.0.2.20` | `192.0.2.21` | Khớp |
| `hostname` | `MX2010_RE0` | `MX2010_RE0` | `MX2010_RE0` | `vjunos-pe-01` | Khớp |
| `attributes.interface` (`ifName`) | `ge-3/2/4` | `ge-2/2/5` | `ge-2/2/6` | `ge-0/0/3` | Khớp |
| `attributes.state` (`ifOperStatus`) | `DOWN` | `UP` | `DOWN` | `DOWN` | Khớp |
| `attributes.if_admin_status` (`ifAdminStatus`) | `UP` | `UP` | `TESTING` | `UP` | Khớp |
| `attributes.if_index` (`ifIndex`) | `1646` | `568` | `569` | `803` | Khớp |
| `event_time` (UTC) | `2026-11-04 16:55:38.522000+00:00` | `2026-11-09 21:40:54.213000+00:00` | `2026-11-11 01:15:05.200000+00:00` | `2026-11-11 01:15:30.500000+00:00` | Khớp |
| `received_at` (UTC) | `2026-11-11 02:00:00+00:00` | `2026-11-11 02:00:00+00:00` | `2026-11-11 02:00:00+00:00` | `2026-11-11 02:00:00+00:00` | Khớp |
| `time_status` | `inferred` | `inferred` | `inferred` | `parsed` | Khớp |
| `facility` / `severity` | `NULL` / `NULL` | `NULL` / `NULL` | `NULL` / `NULL` | `16` / `6` | Khớp |
| `attributes.vendor_severity` | `4` | `5` | `4` | `4` | Khớp |
| `attributes.normalized_severity` | `WARNING` | `INFO` | `WARNING` | `INFO` | Khớp |
| `attributes.severity_source` / `conflict` | `VENDOR` / `false` | `VENDOR` / `false` | `VENDOR` / `false` | `PRI` / `true` | Khớp |
| `attributes.severity_label` | `UNKNOWN` | `UNKNOWN` | `UNKNOWN` | `INFORMATIONAL` | Khớp |
| `vendor` / `program` / `category` | `juniper` / `mib2d` / `link_status` | `juniper` / `mib2d` / `link_status` | `juniper` / `mib2d` / `link_status` | `juniper` / `mib2d` / `link_status` | Khớp |
| `raw_syslogs.raw_payload` | Khớp nguyên trạng | Khớp nguyên trạng | Khớp nguyên trạng | Khớp nguyên trạng | Khớp |
| `raw_syslogs.ingest_source` / `parse_status` | `udp` / `success` | `udp` / `success` | `udp` / `success` | `udp` / `success` | Khớp |

---

## 6. Lệnh chạy lại và kết quả kiểm chứng

```powershell
pytest tests/test_n42_25_juniper_storage_validation.py -v
```

```text
tests/test_n42_25_juniper_storage_validation.py::test_map_juniper_up_down_to_storage_v2_unit PASSED [ 33%]
tests/test_n42_25_juniper_storage_validation.py::test_map_juniper_partial_and_fallback_to_storage_v2_unit PASSED [ 66%]
tests/test_n42_25_juniper_storage_validation.py::test_juniper_up_down_storage_v2_timescaledb_validation PASSED [100%]

3 passed in 10.85s
```

