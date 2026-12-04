# N42-68 — Thiết kế bộ phân tích cảnh báo trạng thái cổng Juniper vMX và vJunos

- **Ticket Jira:** [N42-68](https://nhutp2945-1793259952237.atlassian.net/browse/N42-68)
- **Nhánh Git:** `feature/N42-68-juniper-link-parser`
- **Owner triển khai:** Phạm Hoàng Long (BE1) | **Kiểm chứng:** Ngô Châu Kiệt (QA — [N42-70](https://nhutp2945-1793259952237.atlassian.net/browse/N42-70))
- **Phụ thuộc & phối hợp:** [N42-62](https://nhutp2945-1793259952237.atlassian.net/browse/N42-62) (Hợp đồng DTO/API — Thành/BE2), [N42-26](https://nhutp2945-1793259952237.atlassian.net/browse/N42-26) (Bảng ánh xạ mức độ — Minh/BE3), [N42-23](https://nhutp2945-1793259952237.atlassian.net/browse/N42-23) (Parser Cisco — Long/BE1), [N42-16](https://nhutp2945-1793259952237.atlassian.net/browse/N42-16) (DDL `events`), [N42-13](https://nhutp2945-1793259952237.atlassian.net/browse/N42-13) (UDP Receiver), [N42-11](https://nhutp2945-1793259952237.atlassian.net/browse/N42-11) (Generator CLI).
- **Căn cứ kỹ thuật:** Confluence [Thu thập và chuẩn hóa Syslog lên/xuống cổng Cisco IOS XR và Juniper (v7)](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/7602179), `docs/N42-15_DESIGN.md`, `docs/N42-23_DESIGN.md`, `n42-ai-kit/docs/INTERFACES.md`.

---

## 1. Phạm vi và giới hạn vai trò BE1

1. Giữ nguyên `parse_syslog_rfc3164` trong `app/services/parser.py` (`N42-15`) và `parse_cisco_syslog` / `CiscoNormalizer` trong `app/services/cisco_parser.py` (`N42-23`).
2. Triển khai bộ phân tích chuyên biệt cho **Juniper vMX và vJunos** trong `app/services/juniper_parser.py` (`parse_juniper_syslog` và `JuniperNormalizer`).
3. Không sửa DDL DB (`docker/init-db.sql`), hợp đồng API/DTO (`app/schemas/`), luật tương quan (`app/services/rules.yaml`), receiver (`app/receiver/`) hay công cụ sinh dữ liệu (`tools/generator.py`) trong phạm vi BE1.

---

## 2. Mô hình `JuniperAlertEvent(AlertEvent)` tương thích ngược với DDL

Để giữ nguyên 17 trường chuẩn của `AlertEvent` khớp 100% với bảng `events` trong `docker/init-db.sql` (`N42-16` `test_model_parity_with_ddl`), `app/models/alert_event.py` bổ sung `"juniper"` vào `VendorType` và định nghĩa lớp con `JuniperAlertEvent(AlertEvent)` (kèm `.to_alert_event()` tương tự `CiscoAlertEvent`):

| Trường mở rộng | Kiểu | Ý nghĩa |
|---|---|---|
| `interface` | `Optional[str]` | Tên cổng trích từ `ifName` (ví dụ `ge-3/2/4`, `ge-2/2/5`) |
| `state` | `Optional[Literal["UP", "DOWN"]]` | Trạng thái vận hành trích **duy nhất** từ `ifOperStatus` |
| `if_admin_status` | `Optional[str]` | Trạng thái quản trị tách riêng từ `ifAdminStatus` (`UP`, `DOWN`, `TESTING`, ...) |
| `if_index` | `Optional[int]` (`>= 0`) | Chỉ số giao diện SNMP trích từ `ifIndex` |
| `vendor_severity` | `Optional[int]` (`0..7`) | Mức gốc trong mã Juniper (ví dụ `4` hoặc `5` trong `%DAEMON-4-...`) |
| `normalized_severity` | `Optional[NormalizedSeverityType]` | Mức nghiệp vụ `CRITICAL / MAJOR / WARNING / INFO / DEBUG / UNKNOWN` |
| `severity_conflict` | `bool` | `True` nếu có `<PRI>` và `severity != vendor_severity` |
| `severity_source` | `Optional[Literal["PRI", "VENDOR", "UNKNOWN"]]` | Nguồn xác định mức chuẩn hóa (`PRI`, `VENDOR`, hoặc `UNKNOWN`) |
| `timestamp_origin` | `Optional[TimestampOriginType]` | `PARSED`, `INFERRED`, hoặc `RECEIVED_FALLBACK` |

---

## 3. Quy tắc phân tích Juniper vMX / vJunos

### 3.1 Hai mẫu mentor chuẩn (Confluence `7602179`)
- **DOWN:** `Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4`
- **UP:** `Nov 10 04:40:54.213 2026 MX2010_RE0 mib2d[11256]: %DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 568, ifAdminStatus up(1), ifOperStatus up(1), ifName ge-2/2/5`

### 3.2 Quy tắc chi tiết
1. **Bảo toàn bản tin gốc & xuống dòng logic:** Giữ nguyên `raw_payload = raw`. Cho phép tối đa 1 newline cuối (`\r\n`/`\n`) và tối đa 1 xuống dòng giữa `process[pid]:` và `%DAEMON-...:` khi đầu vào thuộc cùng một record logic. Mọi ký tự điều khiển (`\x00`, ASCII `< 32`) hoặc newline ở vị trí khác đều trả `fallback` (`malformed_header`).
2. **PRI tùy chọn & ánh xạ mức độ (`N42-26`):**
   - Có `<PRI>` hợp lệ (`0..191`): tính `facility = pri // 8`, `severity = pri % 8`; ưu tiên dùng mức từ `<PRI>` làm `normalized_severity` (`severity_source = "PRI"`), giữ riêng `vendor_severity` và đặt `severity_conflict = (severity != vendor_severity)`.
   - Không có `<PRI>`: giữ `facility = None`, `severity = None` (không tự bịa), dùng mức hãng làm `normalized_severity` (`severity_source = "VENDOR"`).
3. **Thời gian & múi giờ:**
   - Hỗ trợ năm `YYYY` đứng sau giờ (`Nov 4 23:55:38.522 2026 ...`), năm trước giờ và ISO-8601; chặn `OverflowError` ở biên năm `0001`/`9999`.
   - Khi log thiếu múi giờ → áp `source_timezone` (mặc định UTC, fixture `+07:00`), quy đổi UTC và đặt `timestamp_inferred = True`, `timestamp_origin = "INFERRED"`. Khi có đủ năm + offset → `timestamp_inferred = False`, `timestamp_origin = "PARSED"`.
4. **Cổng & trạng thái:**
   - Đọc `interface` từ `ifName`; đọc `state` (`UP`/`DOWN`) từ `ifOperStatus` (`up(1)`/`down(2)`).
   - Tách riêng `ifAdminStatus` vào `if_admin_status` và `ifIndex` vào `if_index`. Không bao giờ suy `state` từ `ifAdminStatus`.

---

## 4. Xử lý thiếu trường, mâu thuẫn & cô lập lỗi

| Tình huống | `parse_status` | `parse_error` | `interface` / `state` | Ghi chú |
|---|---|---|---|---|
| Đầy đủ `ifName` + `ifOperStatus` khớp mnemonic | `"parsed"` | `None` | Có giá trị hợp lệ | `category = "link_status"` |
| Thiếu `ifName` hoặc thiếu/không hợp lệ `ifOperStatus` | `"partial"` | `"missing_interface_or_state"` | `None` / `None` | Không tạo khóa rỗng cho Link Flap; vẫn giữ `if_admin_status`, `if_index`, `raw_payload` |
| Mnemonic (`LINK_DOWN`/`LINK_UP`) mâu thuẫn `ifOperStatus` (`up(1)`/`down(2)`) | `"partial"` | `"state_mnemonic_mismatch"` | `ifName` / `None` | Không âm thầm chọn một phía; chặn tạo chuyển trạng thái sai ở Link Flap |
| Payload rỗng / quá 2048B / PRI sai / timestamp sai / header sai / ngoài định dạng `SNMP_TRAP_LINK_UP/DOWN` | `"fallback"` | `empty_input` / `payload_too_large` / `invalid_pri` / `invalid_timestamp` / `malformed_header` / `unsupported_format` | `None` / `None` | Không tự điền `facility`/`severity` từ PRI (`None`, `severity_source = "UNKNOWN"`); không giả định hỗ trợ mọi định dạng Junos; không ảnh hưởng bản tin hợp lệ tiếp theo |

---

## 5. Hồ sơ dữ liệu mẫu & kiểm chứng (AC-02)

- **Phiên bản parser / bảng ánh xạ:** `JUNIPER_PARSER_VERSION = "0.1.0-n42-68"`, `JUNIPER_SEVERITY_MAP_VERSION = "0.9-n42-68"`.
- **Corpus giả lập:** `tests/parsers/fixtures/juniper_vmx_vjunos.jsonl` (210 mẫu có nhãn từng trường, chỉ dùng IP TEST-NET `192.0.2.0/24`, `198.51.100.0/24` và RFC1918 `10.10.x.x`), manifest `tests/parsers/fixtures/juniper_corpus_manifest.json` (SHA-256 chuẩn hóa LF: `1e1f5ff7114fae61227e178a6be14c7cced15b423d56e7f2b24fcc4fbc9371b5`).
- **Bộ kiểm thử:** `tests/parsers/test_juniper.py` (`TC-JNP-01..16`), bao gồm luồng tích hợp UDP qua `SyslogReceiverServer` trên `127.0.0.1` (`N42-13` -> `JuniperNormalizer`). Đối soát thực tế trên PNETLab sẽ thực hiện khi lab sẵn sàng theo `N42-70`.
