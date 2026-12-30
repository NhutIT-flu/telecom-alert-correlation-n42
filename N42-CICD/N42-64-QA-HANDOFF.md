# Bàn giao QA — N42-64: Tương quan xung đột IP Cisco Nexus

**Người nhận:** Ngô Châu Kiệt — QA. **Đầu mối triển khai:** Nguyễn Duy Minh — BE3. Phối hợp BE1 về parser, BE2 về hợp đồng dữ liệu và DB.

| Nội dung | Giá trị bàn giao |
| --- | --- |
| Jira | [N42-64](https://nhutp2945-1793259952237.atlassian.net/browse/N42-64) |
| QA liên quan | [N42-27 — Đối soát KB-04](https://nhutp2945-1793259952237.atlassian.net/browse/N42-27) |
| Kịch bản | [KB-04](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/3702847) |
| Nhánh | `feature/N42-64-ip-conflict-rule` |
| Commit cần kiểm | `c768c21ef826cc18c17b4e1f712870b7c079bb1c` |
| Mã nguồn | [Commit trên GitHub](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/commit/c768c21ef826cc18c17b4e1f712870b7c079bb1c) |
| Rule / handler | `ip_conflict`, rule version `1`, handler revision `1` |
| Trạng thái bàn giao | Đề nghị QA kiểm thử độc lập; chưa nghiệm thu QA, chưa tạo PR |
| Kích hoạt | Seed mặc định **disabled**; chưa áp migration hoặc bật luật trên DB dùng chung |

Tài liệu này là hướng dẫn QA cho commit nêu trên. Không dùng trạng thái Jira hoặc kết quả DEV để điền sẵn kết quả QA.

## 1. Mục tiêu kiểm thử

Xác nhận bản tin Cisco Nexus `%IP-4-DUPADDR` được chuẩn hóa và tương quan thành đúng sự cố, đúng miền mạng, có bằng chứng truy xuất được. Kiểm cả đường thành công, dữ liệu thiếu/sai, log trễ, retry/restart và khoảng mất quan sát.

Không bao gồm xác minh thiết bị Nexus thật đã khắc phục xung đột, benchmark W13 hoặc kết luận toàn bộ AC-02/05/06 đã đạt.

## 2. Quy tắc dùng làm expected

| Hạng mục | Kết quả mong đợi |
| --- | --- |
| Khóa nhóm | `(device_id, vrf, vlan_id, duplicate_ip)`; engine tách thêm scope và revision. Không gom chéo thiết bị, VLAN, VRF hoặc live/replay. |
| IP | IPv4 bị trùng trong message, không phải IP nguồn gửi Syslog. |
| VLAN | `Vlan100` → số nguyên `100` trong event attributes; giá trị trong `group_values` được mã hóa thành chuỗi `"100"`. |
| VRF | Lấy từ mapping tin cậy `(device_id, vlan_id) → vrf`, có version/reference. Không tự gán `default` khi thiếu mapping. Commit này chưa có parser VRF riêng trong message DUPADDR. |
| MAC | Bằng chứng tùy chọn; không thuộc khóa. MAC hợp lệ chuẩn hóa thành 12 ký tự hex thường. MAC đổi vẫn cùng nhóm. |
| Thiếu/sai MAC | Giữ IP/VLAN đọc được, MAC null; vẫn tương quan nếu đủ khóa, thiết bị và thời gian tin cậy. Có diagnostic tương ứng. |
| Ngưỡng / cửa sổ | 1 sự kiện hợp lệ; cửa sổ đếm `(T−60s,T]` theo thời gian nguồn UTC. Không chờ hết 60 giây mới cảnh báo. |
| Mức độ | PRI 132 → facility 16, Syslog severity 4. Alert profile hiện tại là Warning 4. |
| Tiếp diễn | Log mới cùng khóa cập nhật sự cố và thêm evidence; không tạo sự cố mới chỉ vì vượt cửa sổ 60 giây. |
| Retry | Cùng locator `(event_id, received_at)` không tăng count/evidence. Cùng UUID nhưng khác `received_at` là locator khác. Raw giống nhưng locator khác không tự bị loại là trùng. |
| Quiet | 300 giây từ `max(last_event_time, safe_since)` với coverage an toàn, không có guard/pending liên quan. Event đúng deadline xử lý trước timer. |
| RECOVER | Outcome `duplicate_reports_quiet`: không ghi nhận DUPADDR mới trong khoảng đã quan sát; không chứng minh thiết bị hết xung đột. Không tự ACK/CLOSE. |
| Tái phát | Alert chưa CLOSE giữ ID/ACK theo lifecycle; alert đã CLOSE bất biến, lần phát sinh mới dùng alert mới. |
| Dữ liệu không đủ | Lưu raw/event phù hợp, ghi disposition/diagnostic. Không tạo khóa giả; không lấy `received_at` thay giờ nguồn để chạy luật. |

Lưu ý thời gian: engine có đệm sắp xếp lại 3 giây và phụ thuộc cutoff/coverage. Khi đo deadline, đối chiếu `effective_at`; thời điểm quan sát được trên DB/UI có thể muộn hơn.

## 3. Nhận mã và kiểm môi trường

Thực hiện trong bản clone QA riêng để tránh ảnh hưởng công việc đang làm:

```powershell
git clone --branch feature/N42-64-ip-conflict-rule https://github.com/NhutIT-flu/telecom-alert-correlation-n42.git n42-64-qa
Set-Location n42-64-qa
git checkout --detach c768c21ef826cc18c17b4e1f712870b7c079bb1c
git rev-parse HEAD
git status --short

py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Expected: SHA khớp bản bàn giao; chưa có thay đổi mã trước chạy. DEV đã kiểm bằng Python 3.12.16, pytest 9.2.0, Pydantic 2.14.3, psycopg2 2.9.10 và PostgreSQL 16/TimescaleDB. QA ghi phiên bản thực tế; lỗi dependency được báo riêng, không sửa requirement để vượt kiểm thử.

## 4. Chạy bộ tự động trên DB tạm

### 4.1. Điều kiện

- Có instance PostgreSQL 16/TimescaleDB **dành riêng cho QA**, địa chỉ được xác nhận trước khi chạy.
- DSN trỏ DB quản trị của instance QA; user có quyền CREATE/DROP DATABASE. Fixture tạo DB `n42_n37_test_<UUID>` và tự xóa sau mỗi ca. Prefix này được kế thừa từ fixture engine, không phải chạy nhầm task.
- Không cần chạy API hoặc worker nền cho nhóm test này. Các fixture tự seed rule enabled trong DB disposable; seed bàn giao cho lab vẫn disabled.
- Không có `N42_TEST_DB_DSN` thì các ca DB có thể SKIP. SKIP không chứng minh tích hợp đạt.

### 4.2. Lệnh PowerShell

Nhập DSN QA qua môi trường của máy chạy; không đưa DSN có mật khẩu vào evidence hoặc ảnh chụp. Cổng 65464 dưới đây chỉ là ví dụ cho một instance lab đã được chuẩn bị:

```powershell
# Thay host/port/user theo instance QA đã được xác nhận.
# Nếu cần mật khẩu, dùng cơ chế cấp credential của lab thay vì ghi vào báo cáo.
$env:N42_TEST_DB_DSN = 'host=127.0.0.1 port=65464 user=postgres dbname=postgres connect_timeout=3'
$qaRun = Get-Date -Format 'yyyyMMdd-HHmmss'
$qaEvidence = Join-Path 'N42-CICD' ('QA-N42-64-' + $qaRun)
New-Item -ItemType Directory -Path $qaEvidence -Force | Out-Null
$qaTests = @(Get-ChildItem -LiteralPath tests -Filter 'test_ip_conflict*.py' | ForEach-Object { $_.FullName })

& .\.venv\Scripts\python.exe -m pytest @qaTests -q -ra --tb=short `
  --junitxml="$qaEvidence/ip-conflict.xml" *> "$qaEvidence/ip-conflict.log"
$qaExit = $LASTEXITCODE
Get-Content "$qaEvidence/ip-conflict.log" -Tail 25
if ($qaExit -ne 0) { throw 'Bộ N42-64 chưa đạt; giữ log để đối soát.' }
```

Expected: exit code 0, không FAIL/ERROR; các ca PostgreSQL thực sự chạy. QA kiểm cả mục SKIP trong log/XML. Không cố định tổng số case bằng con số 385: con số đó thuộc bộ hồi quy rộng hơn, có cả test Link Flap/BGP.

### 4.3. Hồi quy phần dùng chung

Chạy sau khi nhóm N42-64 đạt; dùng cùng instance QA và thư mục evidence:

```powershell
$qaRegression = @(
  'tests/parsers/test_cisco.py',
  'tests/test_normalization_mapping.py', 'tests/test_normalization_runtime.py',
  'tests/test_batch_preparation.py', 'tests/test_rule_registry.py',
  'tests/test_rule_dispatcher.py', 'tests/test_rule_definition.py',
  'tests/test_correlation_input.py', 'tests/test_handler_contract.py',
  'tests/test_worker_retry.py', 'tests/test_postgres_correlation_integration.py',
  'tests/test_bgp_postgres.py'
)
& .\.venv\Scripts\python.exe -m pytest @qaRegression -q -ra --tb=short `
  --junitxml="$qaEvidence/regression.xml" *> "$qaEvidence/regression.log"
$qaExit = $LASTEXITCODE
Get-Content "$qaEvidence/regression.log" -Tail 25
if ($qaExit -ne 0) { throw 'Hồi quy chưa đạt; giữ log để đối soát.' }
```

Không lấy tổng hai lượt cộng vào kết quả cũ của DEV. Khi chạy trên build khác, ghi SHA mới và so sánh kết quả riêng.

## 5. Ma trận ca QA cần đối chiếu

Điền kết quả thực tế trong [N42-64-QA-results.csv](N42-64-QA-results.csv). Mọi dòng ban đầu là **Chưa chạy**. Tên file dưới đây là điểm bắt đầu truy vết, không có nghĩa mọi biến thể lab đã được tự động hóa.

| ID | Đầu vào / thao tác | Expected chính | Tham chiếu |
| --- | --- | --- | --- |
| Q64-01 | Một DUPADDR đủ khóa; mapping device/VLAN/VRF hợp lệ | Một alert IP_CONFLICT, severity 4; đúng locator, revision và evidence. | core; ingest_integration |
| Q64-02 | Cùng device/VRF/VLAN/IP, MAC khác | Một nhóm; hai locator khác nhau được giữ. | core; postgres |
| Q64-03 | Cùng IP, đổi VLAN, VRF, thiết bị hoặc scope | Không gom chéo. VRF khác kiểm bằng projection fixture hoặc mapping lab khác đã xác nhận; không suy field VRF từ raw. Biến thể khác thiết bị cần QA bổ sung trên lab. | postgres; ingest_integration |
| Q64-04 | Thiếu mapping VRF; mapping trùng/mơ hồ | Không tự dùng default. Thiếu: diagnostic/disposition; file trùng/mơ hồ: lỗi cấu hình, không âm thầm chọn một dòng. | mapping; runtime |
| Q64-05 | Thiếu MAC; MAC sai; MAC chấm/colon/dash | IP/VLAN vẫn giữ khi đọc được; thiếu/sai MAC là null và có lý do; MAC hợp lệ chuẩn hóa thống nhất. | parser; mapping |
| Q64-06 | Cùng locator gửi lại; cùng UUID khác received_at; raw giống với locator mới | Retry cùng locator không tăng count; locator khác giữ riêng. Chạy cả live processing và late replay. | core; postgres; ingest_integration |
| Q64-07 | Profile test N=2, W=60; hai mốc 0 và 59.999/60/60.001 | Chỉ cặp 0–59.999 đủ ngưỡng; biên trái mở loại mốc 0 ở T=60. Profile mặc định vẫn N=1. | core |
| Q64-08 | Không log mới; đủ coverage tới deadline 300 | Không RECOVER sớm; RECOVER theo effective_at khi đủ điều kiện; workflow không tự CLOSE. | core; postgres |
| Q64-09 | Event mới đúng deadline | Event trước timer; không RECOVER thoáng qua; dời deadline theo event mới. | core; postgres |
| Q64-10 | Gap kết thúc tại 200 sau last=0; event mới 350 hoặc guard ở giữa 300–500 | Khoảng mất quan sát không được tính quiet. Event hợp lệ tiếp tục active; guard liên quan chặn RECOVER. | postgres |
| Q64-11 | Restart; lỗi giữa transaction; mất phản hồi commit | Khôi phục checkpoint; alert/evidence/history/progress nhất quán; không nhân đôi. | postgres |
| Q64-12 | Đã xử lý t=100, nhận trễ t=50; nhận trễ sau RECOVER | Tính bù có audit; count, last_event_time và signal cuối nhất quán; không chọn sai locator cùng UUID. | history; postgres |
| Q64-13 | Dữ liệu ngoài horizon hoặc không đủ lịch sử | Không suy kết quả; ghi incomplete/blocked để đối soát. QA thu reason/guard và điều kiện chạy lại. | handler/adapter; QA bổ sung ca giới hạn |
| Q64-14 | ACK → RECOVER → tái phát trước CLOSE; sau đó CLOSE và phát sinh mới | Trước CLOSE giữ ID/ACK; sau CLOSE không sửa alert cũ, tạo alert mới khi đủ điều kiện. | postgres |
| Q64-15 | Hai clause Duplicate address mâu thuẫn trong một message | partial, ambiguous_conflict_fields, không xuất khóa đầu để tạo nhóm sai. | parser |
| Q64-16 | Miền mạng sai có thể ảnh hưởng device; đối chứng guard của VLAN khác hợp lệ | Guard mơ hồ chặn ở device/scope phù hợp; guard của VLAN khác không chặn nhầm nhóm đủ khóa. | postgres |
| Q64-17 | Seed draft chạy hai lần; seed xung đột nội dung | Idempotent, enabled=false/activated_at=null; xung đột báo lỗi, không ghi đè revision. | bootstrap |
| Q64-18 | Hai lượt replay cùng corpus, scope khác | Summary nghiệp vụ tương đương; không evidence chéo scope; đối soát TP/FP/FN theo nhóm. | ingest_integration |
| Q64-19 | Vượt cache observation 512 hoặc giới hạn lịch sử | Incomplete/guard có lý do; không cắt dữ liệu âm thầm để kết luận đạt. | handler/adapter; QA bổ sung ca giới hạn |
| Q64-20 | Chạy cùng các chức năng hiện có | Hồi quy parser/normalization/registry/Link Flap/BGP đạt; không giải mã checkpoint IP bằng codec BGP. | bộ hồi quy mục 4.3 |

## 6. Kiểm thử trên lab tích hợp của QA

Sau bộ tự động, QA cùng BE xác nhận môi trường, device đã đăng ký, quyền nhận log, ngữ cảnh đồng hồ và mapping mạng. Không dùng trực tiếp fixture clock/device tin cậy của unit test làm bằng chứng lab đã cấu hình đúng.

### 6.1. Mapping mạng

Đặt `N42_IP_CONFLICT_NETWORK_CONTEXT_FILE` tới file JSON đọc được từ tiến trình normalization. Ví dụ tổng hợp:

```json
{
  "version": "qa-kb04-network-v1",
  "reference": "QA-va-owner-xac-nhan-topology-lab",
  "entries": [
    {"device_id": "00000000-0000-4000-8000-000000000001", "vlan_id": 100, "vrf": "default"},
    {"device_id": "00000000-0000-4000-8000-000000000001", "vlan_id": 200, "vrf": "default"}
  ]
}
```

Thay UUID và giá trị theo lab đã xác nhận. Mapping được đọc một lần lúc normalization khởi động; thay file cần restart. Một cặp device/VLAN không được khai báo nhiều VRF trong snapshot này. Ghi version/hash file vào evidence; không đổi mapping giữa hai lượt replay so sánh.

### 6.2. Rule và tiến trình

1. BE/QA ghi DB đích và SHA trước khi áp seed `docker/migrations/20261227_n42_64_ip_conflict_draft.sql` trên lab riêng. Seed này chưa nằm trong bootstrap mặc định và không tự bật luật.
2. Đọc lại `rules`: `rule_key=ip_conflict`, version `1`, handler `ip_conflict/1`, definition N=1/W=60/quiet=300, severity 4.
3. Để kiểm tương quan trên lab, người phụ trách cấu hình phải công bố/kích hoạt revision theo quy trình lab và ghi người thực hiện, thời điểm, `activated_at`, ID revision. Khi luật còn disabled, ghi ca tương quan **Bị chặn**, không kết luận lỗi detection. Tài liệu này không thực hiện kích hoạt DB dùng chung.
4. API normalization dùng `N42_ENABLE_NORMALIZATION=true`; không bật đồng thời BatchInsertWorker. Ghi cơ chế nhận thực tế UDP/API/file, device identity và clock proof. Không coi phản hồi enqueue RAM là đã lưu DB.
5. Worker dùng cùng DB/scope; `N42_COVERAGE_COMPONENT` trỏ publisher thực tế của normalization, không tự tạo watermark an toàn để vượt test. Đối chiếu heartbeat, backlog, guard và clock khi timer chưa chạy.

### 6.3. Mẫu đầu vào

Thay timestamp bằng giờ nguồn UTC thuộc lượt chạy và phù hợp coverage của lab:

```text
<132>2026-12-28T09:00:00Z nexus-qa %IP-4-DUPADDR: Duplicate address 10.10.5.100 on Vlan100, sourced by aabb.ccdd.1234
<132>2026-12-28T09:00:01Z nexus-qa %IP-4-DUPADDR: Duplicate address 10.10.5.100 on Vlan100
<132>2026-12-28T09:00:02Z nexus-qa %IP-4-DUPADDR: Duplicate address 10.10.5.100 on Vlan200, sourced by aabb.ccdd.5678
```

Expected parser: vendor cisco, mnemonic IP-4-DUPADDR, facility 16, severity 4; IP bị trùng và interface đúng. Dòng thiếu MAC trả partial với `missing_mac`; projection có `MISSING_MAC`, MAC null. Projection tương quan dùng event_type `ip_conflict_observation`, attributes gồm IP/VLAN/VRF/MAC; giữ metadata version/reference mapping.

QA giữ riêng kết quả parser, lưu DB, worker và API/UI. Nếu chỉ chạy unit/direct DB fixtures thì không ghi UDP hoặc UI end-to-end đã đạt.

## 7. SQL đọc bằng chứng trên lab

Chạy bằng psql hoặc công cụ DB đã được cấp quyền. Với psql, đặt scope đúng lượt chạy; không dùng `live` nếu đang kiểm replay:

```sql
\set qa_scope 'live'

SELECT id, rule_key, version, handler_key, handler_revision,
       enabled, activated_at, alert_severity, definition
FROM rules WHERE rule_key = 'ip_conflict';

SELECT id, received_at, event_time, time_status, device_id, event_type,
       normalization_status, correlation_status, attributes,
       source_metadata->>'network_domain_version' AS network_version,
       source_metadata->>'network_domain_reference' AS network_reference,
       correlation_details
FROM events
WHERE correlation_scope = :'qa_scope'
  AND event_type = 'ip_conflict_observation'
ORDER BY event_time, received_at, id;

SELECT id, rule_version, group_values, signal_status, workflow_status,
       event_count, first_seen, last_seen, evidence, state_version
FROM alerts
WHERE correlation_scope = :'qa_scope' AND rule_key = 'ip_conflict'
ORDER BY first_seen, id;

SELECT ae.alert_id, ae.event_id, ae.event_received_at,
       ae.evidence_active, e.event_time, e.attributes
FROM alert_events ae
JOIN alerts a ON a.id = ae.alert_id
JOIN events e ON (e.id, e.received_at) = (ae.event_id, ae.event_received_at)
WHERE a.correlation_scope = :'qa_scope' AND a.rule_key = 'ip_conflict'
ORDER BY ae.alert_id, e.event_time, ae.event_received_at;

SELECT h.alert_id, h.state_version, h.effective_at, h.reason_code,
       h.before_state, h.after_state, h.changed_event_locators
FROM alert_state_history h JOIN alerts a ON a.id = h.alert_id
WHERE a.correlation_scope = :'qa_scope' AND a.rule_key = 'ip_conflict'
ORDER BY h.alert_id, h.state_version;

SELECT s.group_values, s.checkpoint_version, s.next_check_at, s.state_payload
FROM rule_group_states s JOIN rules r ON r.id = s.rule_id
WHERE s.correlation_scope = :'qa_scope' AND r.rule_key = 'ip_conflict';

SELECT component, status, heartbeat_at, details
FROM pipeline_runtime_status WHERE correlation_scope = :'qa_scope';
```

Expected: mọi evidence đọc lại được bằng đủ locator; đúng device/scope/miền mạng và revision. Count của alert khớp các liên kết sự kiện; summary/checkpoint không mâu thuẫn sau replay. Không dùng tổng event_count tích lũy của alert thay cho số sự kiện trong cửa sổ 60 giây.

## 8. Evidence và kết luận QA

Mỗi lượt cần: `run_id`, người chạy, giờ UTC, SHA, phiên bản Python/dependency/DB, migration, rule ID/version/handler revision, scope, mapping version/reference/hash, fixture/hash/timeline, cấu hình thời gian, log/XML, expected/actual, incident ID và event locator. Che credential khỏi mọi artifact chia sẻ.

Corpus replay tự động có hai nhóm dương: VLAN100 và VLAN200 cùng IP; VLAN300 không có mapping là đối chứng không tạo nhóm. Mỗi run kỳ vọng TP=2, FP=0, FN=0 theo **đơn vị nhóm sự cố**, không phải số dòng raw. UUID có thể khác giữa hai run; so khóa nghiệp vụ, số nhóm và evidence mapping. Kết quả corpus này không chứng minh KPI phát hiện toàn dự án.

Quy ước trạng thái:

- **Đạt:** đã chạy, expected/actual khớp và có artifact truy xuất.
- **Không đạt:** đã chạy, có khác biệt; gắn bug, bước tái hiện và evidence.
- **Bị chặn:** thiếu rule activation, mapping, build hoặc điều kiện cần; ghi owner/điều kiện chạy lại.
- **Chưa chạy:** chưa có lần thực thi; không chuyển thành Đạt từ kết quả DEV.

Mẫu kết luận:

```text
N42-64 / KB-04 — run_id:
SHA / môi trường / rule revision / network-context version / scope:
Tổng ca: ... ; Đạt: ... ; Không đạt: ... ; Bị chặn: ... ; Chưa chạy: ...
Đơn vị nhãn: incident_group ; TP: ... ; FP: ... ; FN: ...
Đã chứng minh tới lớp: parser / DB / worker / UDP / API / UI
Bug và rủi ro còn mở:
Liên kết thư mục evidence:
Kết luận QA / người xác nhận / thời điểm:
```

Điều kiện đề nghị review tiếp: các ca trong scope đã chạy/đối soát đầy đủ, không còn lỗi chặn về gom sai miền mạng, mất/nhân đôi evidence, recovery sai hoặc rollback không nhất quán. Các ca giới hạn/hợp đồng chưa có expected được xác nhận phải ghi Bị chặn. QA gửi kết quả để BE3 xử lý; việc tạo PR và bật luật được quyết định riêng.

## 9. Tài liệu và kết quả DEV tham khảo

- [Bàn giao kỹ thuật](N42-64-handover.md), [kế hoạch đã duyệt](N42-64-implementation-plan.md).
- [Manifest phiên bản và hash](N42-64-manifest.json).
- [Log hồi quy DEV](N42-64-final-tests.log): 385 passed, 2 dependency deprecation warnings, không skip trong bộ đó.
- [Log tích hợp/replay bổ sung](N42-64-replay-tests.log): 2 passed; không cộng cơ học vào tổng trên vì có ca trùng phạm vi.
- [Bảng ghi kết quả QA](N42-64-QA-results.csv): QA điền sau khi chạy.

**Nội dung chuyển tiếp gợi ý:** “Kiệt kiểm thử giúp N42-64 tại commit c768c21 theo tài liệu này. Nhờ ghi riêng kết quả parser/DB/worker và các ca thiếu MAC, khác miền mạng, retry/restart, log trễ, gap/quiet; gửi lại bảng kết quả cùng evidence. Rule seed đang disabled; phần lab chưa đủ điều kiện ghi Bị chặn.”
