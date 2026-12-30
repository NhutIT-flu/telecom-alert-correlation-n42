# N42-110 — Hồ sơ tích hợp & Bàn giao đồng thời nguồn Syslog Cisco IOS XR và Juniper vMX/vJunos

| Nội dung | Thông tin |
| --- | --- |
| Ticket | [N42-110](https://nhutp2945-1793259952237.atlassian.net/browse/N42-110) — `[BE1] [Tích hợp] - Tích hợp đồng thời nguồn Syslog Cisco IOS XR và Juniper vMX/vJunos` |
| Người thực hiện | Phạm Hoàng Long (BE1) |
| Ngày thực hiện | 30/12/2026 (cập nhật theo review vòng 3 PR #72 — trạng thái xả hàng đợi & timeout) |
| Nhánh làm việc | `feature/N42-110-multi-vendor-source-integration` |
| Git Commit SHA cơ sở | `98473c0` (`origin/main` mới nhất, đã gồm PR #77 `N42-50`, PR #75 `N42-112`, PR #79 `N42-9`, PR #76 `N42-78`, PR #69 `N42-55`, PR #70 và PR #68 `N42-83`) |
| Môi trường kiểm chứng | Windows (PowerShell 5.1) · `Python 3.14.7` · `pytest 9.2.0` · Docker · PostgreSQL `16.15` / TimescaleDB `2.31.0` · PNETLab (`xrv` + `JVRR`) |
| Schema DB đối chiếu | `docker/migrations/20261201_n42_storage_v2_fresh.sql` (`PRIMARY KEY (id, received_at)`, `fk_event_creator_v2`) |
| Phụ thuộc & truy vết | `N42-83` · `N42-68` · `N42-25` · `FR-01/04/06` · `KB-01` |
| Bên nhận bàn giao | **Kiệt (QA)** cho **`N42-116`** (Link Flap E2E) và **`N42-88`** (Corpus AC-02) trước `08/01/2027`; phục vụ thêm **`N42-117`** (Bảo mật nguồn) |
| Script & Runbook tái chạy | `tools/n42_110_multi_vendor_runner.py` · `N42-CICD/N42-110_RUNBOOK.md` |
| Bằng chứng đi kèm | `N42-CICD/N42-110_SOURCE_MANIFEST_STAGE1.json` · `N42-CICD/evidence/n42-110/n42-110-stage1-timeout-evidence.json` · `N42-CICD/N42-110_PNETLAB_LIVE_EVIDENCE.json` · `N42-CICD/N42-110_PNETLAB_RECONCILED.json` · `N42-CICD/evidence/n42-110/` |

---

## 1. Đối chiếu Acceptance Criteria Jira (`N42-110`)

| Tiêu chí nghiệm thu | Trạng thái | Tóm tắt bằng chứng |
| --- | :---: | --- |
| Hai nguồn có `source_ip`, `device/scope` và `received_at` đúng; **cùng tên cổng trên hai thiết bị không bị trộn** | **ĐẠT** | **Giai đoạn 1 (Fixture / TimescaleDB thật):** `test_n42_110_multi_vendor_integration.py` (**14/14 PASS**, gồm 3 ca TimescaleDB thật và đầy đủ test âm cho timeout/hàng đợi/field chuẩn hóa/hardening) + runner `N42-110_SOURCE_MANIFEST_STAGE1.json` (`HTTP 200`, `queue_depth=0`, `in_flight=false`, `drained=true`, `exit_code=0`) và bằng chứng ca timeout `n42-110-stage1-timeout-evidence.json` (`HTTP 200`, `pending_rows=0`, `queue_depth=12`, `in_flight=true`, `timed_out=true`, `exit_code=1`). **Giai đoạn 2 (PNETLab thật 30/12/2026):** thu đồng thời từ 2 router thật `n42-11-xrv` (`127.0.0.1`, 10 raw, 6 sự kiện Link gồm 3 DOWN + 2 UP trên `GigabitEthernet0/0/0/0` và 1 UP trên `MgmtEth0/0/CPU0/0`) và `n42-11-jvrr` (`127.0.0.2`, 1 raw thật `%DAEMON-3-JTASK_SCHED_SLIP_KEVENT`), tách biệt 100% theo `device_id` (`device_mapping_mismatches=0`, `drained=true`, `exit_code=0`). |
| Đối soát từng `raw` và `event` theo locator `(id, received_at)`, `event_time` là thời điểm từ log; mỗi bản tin có trạng thái xử lý rõ | **ĐẠT** | Toàn bộ event `success` và `partial` ở cả 2 giai đoạn đều khớp `raw_id == events.id == creator_raw_id`, `raw_syslogs.received_at == events.received_at`, `event_time` trích từ log (không lấy giờ máy), và truy xuất `GET /api/v1/events/{id}/raws?received_at=...` trả `200 OK`, `is_creator=true` (**8/8** ở Giai đoạn 1 và **10/10** — gồm **5/5** sự kiện `GigabitEthernet0/0/0/0` DOWN/UP thật của `n42-11-xrv` — ở Giai đoạn 2). |
| Chạy mẫu hợp lệ, thiếu metadata, log lỗi và nguồn chưa đăng ký theo hợp đồng; ghi `expected/actual`, `counts`, loại log thật/fixture | **ĐẠT** | Bảng `Expected vs Actual` và `counts` đầy đủ tại Mục 4, phân tách rõ `source_type="real_pnetlab"` (Giai đoạn 2) và `source_type="fixture"` (Giai đoạn 1). |
| Bàn giao cấu hình lab, script phát và log có thể tái hiện; ca Juniper không có router thật ghi rõ fixture và giới hạn | **ĐẠT** | Đầy đủ cấu hình PNETLab (`xrv` + `JVRR`), script tái hiện `tools/n42_110_multi_vendor_runner.py`, runbook `N42-CICD/N42-110_RUNBOOK.md`, và ghi rõ **giới hạn thực nghiệm của node `JVRR`** tại Mục 3. |
| Đồng bộ Sprint 5–10: Long bàn giao manifest nguồn, seed, ID và nhóm scope/thiết bị cho Kiệt (`N42-116`, `N42-88`) trước `08/01` | **ĐẠT** | Đóng gói tại Mục 5 + `N42-CICD/N42-110_SOURCE_MANIFEST_STAGE1.json` + `N42-CICD/N42-110_PNETLAB_LIVE_EVIDENCE.json`, phân biệt rõ `raw_id` với locator `events.(id, received_at)`, `correlation_scope`, trạng thái xử lý và SHA-256 corpus 210 mẫu/hãng cho `N42-88`. |

---

## 2. Cấu hình Lab PNETLab & Pipeline Raw-first (Storage v2)

### 2.1. Cấu hình 2 Router thật trên PNETLab
- **Router 1 — Cisco IOS XRv (`n42-11-xrv`):**
  - `MgmtEth0/0/CPU0/0`: `192.168.79.191` (`Up/Up`, DHCP `Cloud-Management`; các lượt trước: `.180` / `.171`, `ping 192.168.79.128` 100%)
  - `GigabitEthernet0/0/0/0`: `10.10.10.1` (`Up/Up`, nối trực tiếp `JVRR em1`)
  - Múi giờ router: `UTC`
  - Cấu hình Syslog:
    ```text
    logging trap informational
    logging 192.168.79.128 vrf default port 5514
    logging hostnameprefix n42-11-xrv
    ```
- **Router 2 — Juniper JVRR (`n42-11-jvrr`, JUNOS `23.4R2-S3.9`):**
  - `em0.0`: `192.168.79.172/24` (`up/up`, nối `Cloud-Management`, `ping 192.168.79.128` 0% loss)
  - `em1.0`: `10.10.10.2/24` (`up/down`, nối trực tiếp `xrv Gi0/0/0/0`)
  - Múi giờ router: `UTC`
  - Cấu hình Syslog:
    ```text
    set system host-name n42-11-jvrr
    set system syslog time-format year millisecond
    set system syslog host 192.168.79.128 any info
    set system syslog host 192.168.79.128 port 5514
    set system syslog host 192.168.79.128 explicit-priority
    set snmp community n42-lab authorization read-only
    ```

### 2.2. Tuyến truyền thực tế & Cấu hình Server N42
- **Tuyến truyền qua Relay lab dùng chung:**
  - `n42-11-xrv (192.168.79.191)` → `Relay PNETLab (192.168.79.128:5514)` → `Tailscale Relay (<PNETLAB_RELAY_TAILSCALE>:5514)` → `Local Demux Forwarder (127.0.0.1)` → `Receiver (0.0.0.0:5514)`.
  - `n42-11-jvrr (192.168.79.172)` → `Relay PNETLab (192.168.79.128:5514)` → `Tailscale Relay (<PNETLAB_RELAY_TAILSCALE>:5514)` → `Local Demux Forwarder (127.0.0.2)` → `Receiver (0.0.0.0:5514)`.
  - *Ghi chú minh bạch:* Local Demux Forwarder giữ nguyên 100% payload gốc, chỉ bind 2 loopback source IP riêng (`127.0.0.1` và `127.0.0.2`) do relay Tailscale dùng chung không bảo toàn source IP gốc của từng router. Trong môi trường mạng nội bộ không qua NAT/relay, `allowed_ips` đã khai báo sẵn cả IP management (`192.168.79.191`/`192.168.79.180` và `192.168.79.172`).
- **Biến môi trường Server N42 (PR #51 raw-first):**
  - `N42_ENABLE_NORMALIZATION=true`, `N42_ENABLE_BATCH_WRITER=false` (không bật đồng thời)
  - `N42_ENABLE_UDP_RECEIVER=true`, `N42_UDP_HOST=0.0.0.0`, `N42_UDP_PORT=5514`, `N42_UDP_SO_RCVBUF=4194304`
  - `N42_ENABLE_RAW_READ_API=true`, `N42_UDP_ALLOWLIST_ENABLED=true`, `N42_REQUIRE_REST_DEVICE_AUTH=true`

---

## 3. Giới hạn thực nghiệm đối với nút Juniper `JVRR` trên PNETLab
- Nút `JVRR` trên PNETLab hiện chạy image **Junos vRR `23.4R2-S3.9`** (Route Reflector thuần control-plane, **không có Packet Forwarding Engine / PFE** như vMX/vJunos-router nên không có cổng data-plane `ge-0/0/0`).
- Cổng `em1` trên `JVRR` ở trạng thái vật lý `up / down`; do đó dù hệ thống **đã thu được log thật từ `n42-11-jvrr`** vào `raw_syslogs` (lượt 30/12/2026: **1 raw thật** `%DAEMON-3-JTASK_SCHED_SLIP_KEVENT` từ `l2cpd[21387]`; snapshot lượt đầu: 541 raw `mgd`/`cron`), `mib2d` không phát sinh trap `SNMP_TRAP_LINK_DOWN` / `SNMP_TRAP_LINK_UP` vì trạng thái vận hành `ifOperStatus` không chuyển đổi `up ↔ down`.
- **Biện pháp kiểm chứng bù (đúng theo AC #4):** Toàn bộ sự kiện `SNMP_TRAP_LINK_DOWN` / `SNMP_TRAP_LINK_UP` của Juniper (gồm cả cổng `em1` và ca **cùng tên cổng `GigabitEthernet0/0/0/0`** với Cisco, tách `ifOperStatus` khỏi `ifAdminStatus`) được kiểm chứng đầy đủ bằng **fixture chuẩn `N42-68`** qua đúng pipeline UDP raw-first + TimescaleDB Storage v2 thật (gắn nhãn `source_type="fixture"` trong `N42-110_SOURCE_MANIFEST_STAGE1.json` và `tests/test_n42_110_multi_vendor_integration.py`).
- **Điều kiện chạy lại với Juniper Link UP/DOWN thật:** Khi PNETLab triển khai node **vMX/vJunos-router có PFE** (cổng `ge-0/0/0` ở trạng thái `up/up`), dùng lại đúng cấu hình `system syslog` ở Mục 2.1 và script `tools/n42_110_multi_vendor_runner.py --mode pnetlab`.

---

## 4. Kết quả kiểm thử & Đối chiếu `Expected vs Actual`

### 4.1. Kiểm thử tự động (Pytest + Lint + Security)
- `pytest tests/test_n42_110_multi_vendor_integration.py tests/test_normalization_runtime.py tests/test_normalization_api.py tests/parsers/test_cisco.py tests/parsers/test_juniper.py -v` trên TimescaleDB 16 thật: **136 passed, 0 failed, 0 skipped** (`N42-CICD/evidence/n42-110/n42-110-stage1-pytest.txt`, đã gồm **14/14** test của N42-110 với 3 ca TimescaleDB thật và đầy đủ test hồi quy cho timeout/xả hàng đợi/field chuẩn hóa/fail-closed/hardening).
- `flake8`: **0 lỗi** · `black --check`: **0 lỗi** · `tools/check_sensitive.py`: **AN TOÀN (0 rò rỉ)**.

### 4.2. Giai đoạn 1 — Fixture tái hiện đầy đủ 4 nhóm ca & kiểm chứng xả hàng đợi/timeout (`source_type="fixture"`, seed `n42-110-seed-20261223`)
- **Ca xả hàng đợi thành công (`exit_code=0`):** `N42-CICD/N42-110_SOURCE_MANIFEST_STAGE1.json` — `HTTP 200`, `drain_status={"drained": true, "timed_out": false, "queue_depth": 0, "in_flight": false, "pending_rows": 0, "finalized_rows": 10, "elapsed_seconds": 0.162}`, `verification_passed=true`, `case_reconciliation` 11/11 matched, `raw_total=10`, `success=6`, `partial=2`, `failed=2`, `raw_api_verified=8/8`, `rejected_unregistered_delta=1`, `unregistered_raw_rows=0`, `unregistered_event_rows=0`.
- **Ca timeout xả hàng đợi trên TimescaleDB thật (`exit_code=1`):** `N42-CICD/evidence/n42-110/n42-110-stage1-timeout-evidence.json` — `HTTP 200`, DB `pending_rows=0`, `finalized_rows=10`, nhưng `queue_depth=12`, `in_flight=true` (`--wait-seconds 0.5`) → `drain_status={"drained": false, "timed_out": true, "reason": "drain timeout after 0.5s: queue_depth=12, in_flight=True"}`, `verification_passed=false`, thoát đúng mã **`1`**.

| Nhóm ca | Số bản tin gửi | Loại log | Expected | Actual (TimescaleDB Storage v2) | Kết quả |
| --- | ---: | --- | --- | --- | :---: |
| Hợp lệ đồng thời Cisco + Juniper (`em1` + cùng cổng `GigabitEthernet0/0/0/0`) | 6 | `fixture` | `raw_committed=6`, `normalized_success=6`; cùng tên cổng tách riêng theo `device_id`/`source_ip`/`vendor`; đúng `interface_name`/`interface_state`/`event_time`; drill-down `200 OK` | Khớp 100% từng bản tin (`case_reconciliation`): `6/6 success`, `2` Cisco (`6fa5f776-...`, `127.0.0.1`) và `2` Juniper (`6dbd3d9d-...`, `127.0.0.2`) cùng `GigabitEthernet0/0/0/0` không trộn; `2` Juniper `em1` có `interface_layer='physical'`; `6/6` API `/raws` `200 OK` | **ĐẠT** |
| Thiếu metadata (Juniper thiếu `ifName`; Cisco thiết bị `clock_verified=false`) | 2 | `fixture` | `normalized_partial=2`, diagnostics `MISSING_GROUP_FIELD`/`missing_interface_or_state` và `UNKNOWN_EVENT_TIME`/`UNVERIFIED_DEVICE_CLOCK` (`event_time IS NULL`, `time_status='unknown'`) | Khớp 100%: `2/2 partial`, đủ `diagnostics` theo từng ca, `2/2` API `/raws` `200 OK` | **ĐẠT** |
| Log lỗi (`<199>` `invalid_pri`, payload rác) | 2 | `fixture` | `raw_syslogs.parse_status='failed'`, `parse_error='invalid_pri'`, `event_id=NULL`, không chặn gói hợp lệ tiếp theo | Khớp 100%: `2/2 failed`, `event_id=NULL`, `parse_error='invalid_pri'` khớp từng ca | **ĐẠT** |
| Nguồn chưa đăng ký (`127.0.0.3`) | 1 | `fixture` | Bị UDP allowlist chặn, `rejected_unregistered_delta=1`, 0 bản ghi DB | Khớp 100%: `rejected_unregistered_delta=1` (`before=0`, `after=1`), `reason='unregistered_ip'`, `unregistered_raw_rows=0`, `unregistered_event_rows=0` | **ĐẠT** |
| Hàng đợi chưa xả xong khi hết timeout (`HTTP 200`, DB `pending=0`, `queue_depth=12`, `in_flight=true`) | 11 | `fixture` | `drained=false`, `timed_out=true`, ghi rõ lý do timeout, `verification_passed=false`, `exit_code=1` | Khớp 100%: `n42-110-stage1-timeout-evidence.json` báo 3 lỗi (`queue_depth=12`, `in_flight=True`, `drain timeout after 0.5s`), `exit_code=1` | **ĐẠT** |

### 4.3. Giai đoạn 2 — Thực nghiệm PNETLab thật (`source_type="real_pnetlab"`, chạy lại ngày 30/12/2026)
Bằng chứng chi tiết: Đối soát trực tiếp từ runner mới (`--mode pnetlab --cisco-interface GigabitEthernet0/0/0/0 --fixture-manifest N42-CICD/N42-110_SOURCE_MANIFEST_STAGE1.json`, `HTTP 200`, `drain_status={"drained": true, "timed_out": false, "queue_depth": 0, "in_flight": false, "pending_rows": 0, "finalized_rows": 11}`, `verification_passed=true`, **`exit_code=0`**) tại `N42-CICD/N42-110_PNETLAB_RECONCILED.json` (`raw_total=11`, `pending=0`, `events_total=10`, `raw_api_verified=10/10`, `device_mapping_mismatches=0`) · Snapshot gốc lượt đầu: `N42-CICD/N42-110_PNETLAB_LIVE_EVIDENCE.json` · Log server UTF-8: `N42-CICD/evidence/n42-110/n42-110-stage2-server.txt`.

- **Tổng hợp tách riêng 3 hạng mục trong `pnetlab_summary`:**
  1. **Cisco Link UP/DOWN thực tế (`real_pnetlab`):** `n42-11-xrv` (`127.0.0.1`, `device_id=4a5348b5-9a1c-41ce-94c7-0c6b6656798c`, `allowed_ips=["127.0.0.1", "192.168.79.180", "192.168.79.191"]`) thu được **10 raw** (`10 success`, `0 failed`), gồm **6 sự kiện `interface_state_change`** (`3 DOWN`, `2 UP` trên `GigabitEthernet0/0/0/0` và `1 UP` trên `MgmtEth0/0/CPU0/0`, `correlation_scope="live"`, `interface_layer="physical"`, `6/6` API `/raws` `200 OK`) và 4 bản tin cấu hình `DB_COMMIT`/`CONFIG_I`.
  2. **Juniper raw thực tế (`real_pnetlab`):** `n42-11-jvrr` (`127.0.0.2`, `device_id=a246c6cc-b80a-4f7e-8733-3531760ff903`, `allowed_ips=["127.0.0.2", "192.168.79.172"]`) thu được **1 raw thật** (`%DAEMON-3-JTASK_SCHED_SLIP_KEVENT` từ `l2cpd[21387]`, `parse_status="failed"`/`unsupported_format`, **0** sự kiện `interface_state_change` do giới hạn nút vRR không có PFE đã nêu ở Mục 3).
  3. **Juniper Link UP/DOWN bằng fixture (`fixture`):** tham chiếu fail-closed trong `pnetlab_summary.juniper_fixture_link_up_down` tới `N42-CICD/N42-110_SOURCE_MANIFEST_STAGE1.json` (seed `n42-110-seed-20261223`, các case `N42-110-JUNIPER-01..04`, `fixture_verification_passed=true`).
- **Đối soát đủ 5 sự kiện `interface_state_change` trên `GigabitEthernet0/0/0/0` của `n42-11-xrv` (lượt 30/12/2026 trong `N42-110_PNETLAB_RECONCILED.json`):**

| `raw_id` = `events.id` = `creator_raw_id` | `received_at` (UTC) | `event_time` (từ log, UTC) | `interface_name` | `interface_state` | `interface_layer` | API `/raws` |
| --- | --- | --- | --- | :---: | :---: | :---: |
| `995bde91-cc93-400b-bcc2-5694e4a71491` | `2026-12-30T05:28:46.401198Z` | `2026-12-30T05:28:30.535Z` | `GigabitEthernet0/0/0/0` | `DOWN` | `physical` | `200 OK` |
| `b2c66ec7-2f39-4047-89ab-c4e3ea9146fb` | `2026-12-30T05:28:47.237164Z` | `2026-12-30T05:28:31.375Z` | `GigabitEthernet0/0/0/0` | `DOWN` | `physical` | `200 OK` |
| `028467a7-1efc-4c54-b880-578962abb54d` | `2026-12-30T05:28:47.320499Z` | `2026-12-30T05:28:31.375Z` | `GigabitEthernet0/0/0/0` | `DOWN` | `physical` | `200 OK` |
| `667d8c8b-637d-4146-8538-ccb767788d0a` | `2026-12-30T05:28:47.397689Z` | `2026-12-30T05:28:31.415Z` | `GigabitEthernet0/0/0/0` | `UP` | `physical` | `200 OK` |
| `7666aa99-3142-4d28-ac31-f1bc320b255e` | `2026-12-30T05:28:47.482884Z` | `2026-12-30T05:28:31.415Z` | `GigabitEthernet0/0/0/0` | `UP` | `physical` | `200 OK` |

---

## 5. Danh mục bàn giao cho QA — Kiệt (`N42-116`, `N42-88`) trước `08/01/2027`

1. **Manifest nguồn, Seed, ID & Scope/Thiết bị:**
   - **Seed tái hiện:** `n42-110-seed-20261223` (trong `tools/n42_110_multi_vendor_runner.py`).
   - **Correlation scope:** `live` (khớp trên cả `raw_syslogs.correlation_scope` và `events.correlation_scope`).
   - **Phân biệt định danh Storage v2:**
     - `raw_id` = `public.raw_syslogs.raw_id` (định danh bản tin thô; luôn ghi trước khi parse).
     - Event locator = `public.events.(id, received_at)` (khóa chính hỗn hợp hypertable; đối chiếu raw gốc qua `events.creator_raw_id = raw_syslogs.raw_id` và `GET /api/v1/events/{id}/raws?received_at={ISO-8601-UTC}`).
     - Trạng thái xử lý: `raw_syslogs.parse_status` (`success` / `failed` + `parse_error`) và `events.normalization_status` (`success` / `partial` + `source_metadata.diagnostics`).
   - **Nhóm thiết bị mẫu (Giai đoạn 1 — tái hiện offline, đồng bộ `N42-110_SOURCE_MANIFEST_STAGE1.json`):**
     - `xrv` (`cisco`, `allowed_ips=["127.0.0.1"]`, `interface_layer="physical"`, `device_id=6fa5f776-7ae0-44c6-b3fc-adda5a54a202`)
     - `JVRR` (`juniper`, `allowed_ips=["127.0.0.2"]`, `interface_layer="physical"`, `device_id=6dbd3d9d-c736-440b-9bac-3b1e55a335ea`)
     - `xrv-unverified` (`cisco`, `allowed_ips=["127.0.0.4"]`, `clock_verified=false`, `device_id=58bff779-e0d5-4ac8-a88b-17bd9ffd31e2`)
     - Nguồn chưa đăng ký: `127.0.0.3` (không nằm trong `public.devices`).
   - **Nhóm thiết bị PNETLab (Giai đoạn 2 — đồng bộ `N42-110_PNETLAB_RECONCILED.json`):**
     - `n42-11-xrv` (`cisco`, `allowed_ips=["127.0.0.1", "192.168.79.180", "192.168.79.191"]`, `device_id=4a5348b5-9a1c-41ce-94c7-0c6b6656798c`)
     - `n42-11-jvrr` (`juniper`, `allowed_ips=["127.0.0.2", "192.168.79.172"]`, `device_id=a246c6cc-b80a-4f7e-8733-3531760ff903`)
2. **Corpus đóng băng cho `N42-88` (AC-02 — ≥200 mẫu/hãng):**
   - `tests/parsers/fixtures/cisco_ios_xr.jsonl` (`210` mẫu, SHA-256: `6f4efe07c6e236c22e75f79a279b07146f45e656d4b508aa15f2bdd3109ba2e`)
   - `tests/parsers/fixtures/juniper_vmx_vjunos.jsonl` (`210` mẫu, SHA-256: `8e46a5d2ea85983e2e4d2a12e18dad8fae0d3fc08030b96b89e5c91c262d4659`)
