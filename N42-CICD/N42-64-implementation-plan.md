# N42-64 — Kế hoạch triển khai tương quan xung đột IP

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Chỉ thực thi sau khi người dùng duyệt thiết kế; không tự commit, push hoặc cập nhật Jira/Confluence.

**Goal:** Nhận Cisco Nexus DUPADDR đã chuẩn hóa, tạo/cập nhật sự cố đúng miền mạng và IP, giữ bằng chứng, không nhân đôi khi retry/restart.

**Architecture:** Thêm mapping KB-04, handler thuần và adapter PostgreSQL vào registry/dispatcher/batch hiện có. Dùng DB rule revision, GroupIdentity và giao dịch chung; không dựng engine riêng. Tách khóa nhóm, cửa sổ đếm và kết thúc đợt quan sát.

**Tech Stack:** Python 3.12, Pydantic v2, pytest, PostgreSQL/TimescaleDB, các dependency hiện có.

**Spec:** [N42-64](https://nhutp2945-1793259952237.atlassian.net/browse/N42-64), [KB-04](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/3702847), `docs/ACCEPTANCE_CRITERIA.md`, `specs/002-rule-engine/contracts/handler-worker.md`, thiết kế đề xuất ở mục 1–4 bên dưới. Đây là bản review, chưa là hợp đồng được duyệt.

## Global Constraints

- Baseline: `origin/main` tại `c91da0feb5b513a3ef604cb6fadb6aaa060aa865`; nhánh `feature/N42-64-ip-conflict-rule`.
- Đã chạy 194 test parser/mapping/registry/dispatcher/input/batch preparation đạt trên Python 3.12; chưa chạy DB cho luật mới.
- Giữ model cơ sở Event, schema DB và public API hiện có; các trường tương quan mới ở attributes/source_metadata phải được BE1/BE2/BE3/QA rà trước triển khai.
- Tham số luật nằm trong DB revision; không dùng YAML runtime hoặc hardcode trong handler.
- Không thay ngưỡng, recovery hoặc hợp đồng Link Flap/BGP; không suy MAC, VLAN, VRF, device hay giờ nguồn còn thiếu.
- Rule seed ban đầu `enabled=false`, `activated_at=null`; chỉ kích hoạt sau khi có bằng chứng tích hợp và xác nhận owner.
- Không tự sửa hồ sơ chính thức/nguồn của người khác. Đề nghị sửa tài liệu và expected được ghi trong gói review này trước.

## Review Focus

- Cùng IP/VLAN trên hai VRF hoặc thiết bị: không chung sự cố; chứng minh bằng test Task 1/3/4.
- Thiếu MAC nhưng còn IP/VLAN: giữ trường đọc được và xử lý theo khóa; test Task 2/3.
- Khởi động lại, retry hoặc trả lời commit bị mất: một incident/evidence theo định danh; test Task 4.
- Event mới đúng hạn quiet hoặc pending chưa xử lý: event trước timer, không RECOVER thoáng qua; test Task 3/4.
- GroupIdentity hiện bị chuyển vào restore BGP theo kiểu dữ liệu: phải phân luồng theo handler, không đọc checkpoint IP conflict bằng schema BGP; test Task 4.

## 1. Khóa nhóm đề xuất

Khóa nghiệp vụ: `(device_id, vrf, vlan_id, duplicate_ip)`.
Khóa thực thi đầy đủ còn gồm `correlation_scope`, `rule_key`, rule revision và handler revision theo engine.

| Thành phần | Quy tắc đề xuất |
| --- | --- |
| device_id | UUID nguồn thiết bị đã xác nhận; không dùng IP bị trùng hoặc hostname riêng lẻ làm định danh thiết bị. Không gom nhiều thiết bị trong v1. |
| vrf | Tên/ID VRF trong phạm vi device, so khớp theo giá trị đã xác nhận; không tự lowercase tên VRF. Lấy từ trường đã được parser hỗ trợ hoặc bảng ngữ cảnh mạng tin cậy. |
| vlan_id | Số nguyên 1–4094; `Vlan100` → 100. Không coi interface Ethernet là VLAN nếu chưa có mapping xác nhận. |
| duplicate_ip | IPv4 canonical từ trường parser. V1 theo KB-04 IPv4; IPv6 ghi disposition chưa hỗ trợ thay vì đoán semantics. |
| MAC | Bằng chứng tùy chọn, không thuộc khóa; đổi MAC vẫn thuộc cùng sự cố. Chuẩn hóa dạng chấm/hai chấm/gạch thành một giá trị để thống kê, giữ raw. |

Ví dụ `(device-A, default, 100, 10.10.5.100)` khác cả `(device-A, tenant-B, 100, 10.10.5.100)` và `(device-A, default, 200, 10.10.5.100)`.

Mẫu KB-04 không ghi VRF. Đề xuất cung cấp file ngữ cảnh lab có phiên bản, được operator/owner xác nhận: `(device_id, vlan_id) -> vrf`, kèm `reference` và version. Fixture chuẩn chỉ được gán `default` khi có dòng mapping xác nhận; không dùng mặc định toàn cục. Một cặp có nhiều VRF hoặc dữ liệu log trái mapping phải bị từ chối do mơ hồ/xung đột. Không tự tra cứu thiết bị mạng.

Nếu thiếu device/IP/VLAN/VRF, giữ event/raw, ghi `INVALID_FOR_RULE` cùng lý do cụ thể; không tạo nhóm `unknown/default`. Nếu thiếu giờ nguồn hoặc proof thời gian, không thay bằng received_at. Event chưa qua cutoff được DEFER theo engine. Những disposition này chỉ ảnh hưởng ứng viên IP conflict.

## 2. Cửa sổ, ngưỡng và vòng đời đề xuất

Các giá trị dưới đây là profile lab đề xuất để duyệt, chưa phải thông số đã được QA đo hoặc VNPT xác nhận.

| Thuộc tính | Đề xuất |
| --- | --- |
| subscribed_event_types | `ip_conflict_observation` |
| handler_key / revision | `ip_conflict` / `1` |
| rule_key | `ip_conflict` |
| window_seconds | 60; đếm sự kiện trong `(T−60s, T]` theo event_time UTC. |
| threshold_count | 1; một DUPADDR hợp lệ đã là báo cáo xung đột từ thiết bị, không cần hai MAC khác nhau. |
| alert_severity | 4 (Warning) cho profile v1; giữ riêng severity từng event và mức hãng, không tăng mức theo số log nếu chưa duyệt. |
| recovery | `quiet_period`, `quiet_seconds=300`, outcome `duplicate_reports_quiet`. |
| history | Horizon/lookback 300 giây, không cần baseline UP/DOWN; nếu lịch sử/episode cần kiểm không đủ thì giữ INCOMPLETE và chặn kết luận timer. |

- ACTIVATE tại thời điểm event đủ ngưỡng đã được cutoff chốt. Với profile threshold=1, cảnh báo có thể xuất hiện sau độ trễ xử lý/reorder hiện hữu (engine đang đệm 3 giây), không chờ hết 60 giây.
- Trong khi episode còn active, mọi event đủ khóa cùng nhóm bổ sung bằng chứng và dời quiet deadline; không tạo incident mới chỉ vì vượt cửa sổ 60 giây.
- 60 giây dùng cho đếm/cửa sổ đánh giá, không phải TTL incident. `episode_event_count` là số locator duy nhất của episode; `window_event_count` đếm trong cửa sổ; MAC duy nhất chỉ là thống kê bằng chứng.
- Retry cùng `(event_id, received_at)` không tăng count hoặc evidence. Event khác locator được giữ riêng dù raw giống; không tự nhận đó là retransmission của thiết bị nếu chưa có producer identity.
- RECOVER chỉ khi cutoff >= last_event_time+300s, coverage đủ và không có gap/pending/guard ảnh hưởng. Giữ điều kiện an toàn chung của engine; sau gap không dùng khoảng mất quan sát làm khoảng yên.
- Event đúng quiet deadline được xử lý trước timer và dời hạn. Quiet chỉ kết thúc đợt báo cáo được quan sát, không xác nhận thiết bị hết xung đột. Không tự ACK/CLOSE.
- Tái phát sau RECOVER: giữ ID và ACK của alert chưa CLOSE theo lifecycle hiện hữu; alert đã CLOSE bất biến, episode mới dùng alert mới. Log trễ không tự mở lại alert đã CLOSE.
- Thay đổi tham số tạo revision mới; alert chưa đóng tiếp tục revision owner cũ. Mapping miền mạng cũng được đóng băng theo phiên chạy và ghi version trong event; đổi mapping không tự sửa lại event cũ.

Nếu không chấp nhận recovery theo khoảng yên, phương án thay thế là giữ active tới xác nhận của người vận hành. Phương án này cần thiết kế riêng để tương thích cổng recovery của registry; không được lách bằng `recovery=null` hoặc khai báo hỗ trợ giả.

## 3. Chính sách thiếu/sai MAC

| Đầu vào | Hành vi đề xuất |
| --- | --- |
| IP/VLAN/VRF/device hợp lệ, có MAC hợp lệ | Tạo/cập nhật nhóm và lưu MAC làm bằng chứng. |
| Đủ khóa nhưng thiếu MAC | Vẫn tạo/cập nhật cùng nhóm; parser `partial`, diagnostic `MISSING_MAC`; MAC null, không đòi >=2 MAC. |
| Đủ khóa nhưng MAC sai định dạng | Giữ IP/VLAN, MAC null, diagnostic `INVALID_MAC`; phần raw giữ nguyên. |
| Cùng khóa, MAC thay đổi | Cùng incident; tăng thống kê MAC phân biệt sau chuẩn hóa, không chia nhóm. |
| Thiếu/sai IP hoặc không phân giải được miền mạng | Giữ sự kiện/bằng chứng đầu vào để đối soát, không tương quan; lý do cụ thể. |

Parser hiện khớp IP/VLAN/MAC trong cùng regex nên thiếu MAC làm mất cả IP/VLAN có cấu trúc. Cần sửa tối thiểu phần DUPADDR cùng owner BE1: tách phần IP/interface và phần MAC. Handler chỉ đọc projection đã chốt, không tự parse raw hoặc lấy source MAC làm MAC xung đột.

## 4. Ma trận kiểm chứng bắt buộc

| ID | Ca | Expected chính |
| --- | --- | --- |
| IP01 | Một DUPADDR đủ khóa tại t=0 | ACTIVATE effective_at=0 khi cutoff cho phép; một alert, một evidence. |
| IP02 | Cùng device/VRF/VLAN/IP, khác MAC | Một nhóm, hai evidence. |
| IP03 | Cùng IP, khác VLAN / VRF / device / scope | Các nhóm độc lập. |
| IP04 | Không có VRF trong log | Có mapping xác nhận thì dùng; không có hoặc mapping mơ hồ thì INVALID_FOR_RULE. |
| IP05 | Thiếu hoặc sai MAC | Giữ IP/VLAN; nhóm đúng, MAC null, diagnostic đúng. |
| IP06 | Retry cùng locator; raw giống với locator mới | Retry không tăng; locator mới là event riêng. |
| IP07 | Profile kiểm thử threshold=2: event t=0 và t=59.999 / 60 / 60.001 | Chỉ cặp đầu đạt; tại đúng 60s, event t=0 bị loại do biên trái mở. Profile mặc định vẫn threshold=1. |
| IP08 | Event t=0, không event mới, coverage tốt | Không RECOVER trước 300; RECOVER tại 300. |
| IP09 | Event mới tại 300 | Xử lý event trước timer; vẫn active, deadline 600. |
| IP10 | Gap, stale heartbeat, backlog hoặc event thiếu khóa có thể ảnh hưởng nhóm | Không quiet-recover; guard có scope group/device phù hợp. |
| IP11 | Restart, rollback, commit reply mất | Checkpoint/alert/evidence/progress nhất quán, không nhân đôi. |
| IP12 | Event trễ trong history horizon; ngoài horizon; alert closed | Tính bù/audit khi đủ dữ liệu; thiếu history ghi INCOMPLETE; closed giữ bất biến. |
| IP13 | Mapping version đổi hoặc rule revision đổi | Không trộn nhầm miền mạng/revision owner; event cũ giữ căn cứ mapping cũ. |
| IP14 | Chạy cùng Link Flap/BGP | Không sửa hoặc đọc nhầm checkpoint/timer của hai handler hiện có. |

## 5. Các bước triển khai sau duyệt

### Task 1 — Chốt schema, profile và ngữ cảnh miền mạng

**Create:** `app/models/ip_conflict_rule.py`, `app/pipeline/ip_conflict_mapping.py`, `tests/test_ip_conflict_definition.py`, `tests/test_ip_conflict_mapping.py`.
**Modify:** `app/pipeline/storage_mapping.py`, `app/pipeline/runtime.py`, `app/main.py` để nối mapping có kiểu và snapshot ngữ cảnh được inject.
**Interfaces:** `IpConflictDefinition` gồm subscription/group_by/parameters/recovery; `IpConflictState` chứa episode, last_event_time, bounded observation locators, deadline và version. `NetworkDomainSnapshot` bất biến giữ version/reference và mapping `(device_id, vlan_id) -> vrf`; `load_network_domains(path: str | None) -> NetworkDomainSnapshot`. `map_ip_conflict(event: Event, *, device_id: UUID | None, domains: NetworkDomainSnapshot) -> tuple[dict, tuple[str, ...]]` trả fields/diagnostics. Chỉ caller đã nhận category/mnemonic KB-04 mới gọi.

- [ ] Viết test IP03/IP04/IP13: đổi MAC không đổi khóa; VLAN/VRF/device khác đổi khóa; không mapping không tự thành default; domain ambiguity bị từ chối.
- [ ] Kiểm strict positive integer và reject boolean/extra fields; xác nhận 60/1/300/4 của profile proposal. Definition không chứa executable/SQL.
- [ ] Thêm config file tin cậy `N42_IP_CONFLICT_NETWORK_CONTEXT_FILE`, load tại startup, không tự reload; không có file thì trả snapshot rỗng và event bị thiếu miền mạng, không làm hỏng rule khác. Parse lỗi file cấu hình phải báo startup error rõ ràng.
- [ ] Map event thành `ip_conflict_observation` với fields `duplicate_ip`, `vlan_id`, `vrf`, `mac_address`; metadata giữ domain version/reference và parser diagnostics. MAC null được phép; thiếu khóa vẫn giữ các field đã đọc để disposition/guard có phạm vi đúng.
- [ ] Chạy: `python -m pytest tests/test_ip_conflict_definition.py tests/test_ip_conflict_mapping.py tests/test_normalization_mapping.py -q` trước/sau implementation; expected tests mới fail trước và pass sau.

### Task 2 — Giữ dữ liệu DUPADDR khi thiếu MAC

**Modify:** `app/services/cisco_parser.py`, `tests/parsers/test_cisco.py`; review phối hợp BE1. Không đổi public Event.

- [ ] Test IP05 với RFC3164 và ISO: IP `10.10.5.100`, interface `Vlan100` vẫn giữ khi MAC thiếu/sai; severity 4; raw nguyên trạng.
- [ ] Test IP không hợp lệ, VLAN không hợp lệ, MAC chấm/colon/dash, nhiều phần payload mâu thuẫn; không xuất trường hợp lệ giả.
- [ ] Tách parse IP/interface khỏi MAC; không để một MAC sai làm mất khóa đã đọc được. Chốt mã lỗi/diagnostic với mapping Task 1 và QA, phân biệt error hiện hữu với diagnostic mới.
- [ ] Chạy `python -m pytest tests/parsers/test_cisco.py tests/test_ip_conflict_mapping.py -q`; toàn corpus Cisco cũ và ca mới phải pass.

### Task 3 — Handler thuần và lịch sử theo event time

**Create:** `app/handlers/ip_conflict.py`, `app/services/ip_conflict_history.py`, `tests/test_ip_conflict_core.py`, `tests/test_ip_conflict_history.py`.
**Interfaces:** `IpConflictHandler(definition: IpConflictDefinition)` thực hiện initialize/on_event/on_time/prune/can_evict theo Handler; `replay_ip_conflict(history: HistoryContext, *, definition: IpConflictDefinition, context: EvaluationContext) -> tuple[RuleResult, ...]` trả các fact theo thứ tự nguồn. State codec do schema Task 1 quản lý.

- [ ] Test IP01/IP02/IP06/IP07/IP08/IP09 bằng clock điều khiển được, gồm nhiều event cùng timestamp. Không dùng MAC count làm ngưỡng.
- [ ] Test gap/history thiếu và log trễ IP10/IP12; reducer trả INCOMPLETE thay vì phát sinh recovery không đủ căn cứ. History bắt đầu giữa episode không được tạo một activation mới giả; dùng checkpoint/ranh giới đã commit.
- [ ] Tạo metadata, validators state/result, giới hạn history 300 giây và cache tối đa 512 observation locators; dữ liệu vượt budget không được cắt âm thầm để kết luận. Evidence đầy đủ nằm DB; overflow phải ghi diagnostic/defer có kiểm soát.
- [ ] Handler không IO, không tự ghi lifecycle, không tự tăng revision; prune không đổi tín hiệu hoặc xóa active episode.
- [ ] Chạy `python -m pytest tests/test_ip_conflict_core.py tests/test_ip_conflict_history.py tests/test_handler_contract.py -q`; expected mới fail trước và pass sau.

### Task 4 — Adapter giao dịch, checkpoint, history và timer

**Create:** `app/store/ip_conflict_batch.py`, `tests/test_ip_conflict_postgres.py`, `tests/test_ip_conflict_runtime.py`.
**Modify:** `app/services/correlation_input.py`, `app/models/correlation_batch.py`, `app/workers/correlation_batch.py`, `app/store/correlation_batch.py`, `app/store/postgres_correlation.py`, `app/services/rule_registry.py`; rà owner resolver/timer/guard dùng chung và chỉ sửa nơi test chứng minh cần adapter.
**Interfaces:** `classify_ip_conflict_input(event: NormalizedEvent, *, scope: str, source_cutoff: datetime, time_verified: bool) -> InputDecision`; `restore_ip_conflict_checkpoint(row) -> IpConflictState`; adapter event/timer tạo fact và ghi qua transaction hiện hữu, dùng toàn bộ group identity ở mục 1.

- [ ] Test toàn GroupIdentity IP conflict không vào restore/evaluate/reconcile BGP. Phân luồng theo handler_key/revision đã đăng ký; loại bỏ giả định mọi GroupIdentity đều là BGP tại các điểm nối.
- [ ] Test IP03/IP06/IP10/IP11/IP12/IP13: owner theo đầy đủ khóa, commit/rollback nguyên tử alert+evidence+history+checkpoint+disposition+progress, retry sau commit không rõ, restart và CLOSE.
- [ ] Timer dùng scheduler hiện hữu, load due groups của IP conflict theo handler riêng; event trước timer khi cùng thời điểm, scope guard đúng IP/VLAN/VRF, không mở guard rộng hơn dữ liệu cho phép.
- [ ] Codec/history/cleanup phải hiểu state IP conflict; không gọi đường Link Flap cần interface_state hoặc trường handoff của checkpoint khác kiểu.
- [ ] Đăng ký handler nhưng không bật production/lab rule trước gates. Chạy unit runtime rồi PostgreSQL trên DB disposable theo fixture sẵn có; không dùng DB chia sẻ. Expected không skip các ca DB trong evidence tích hợp.

### Task 5 — Seed draft, hồi quy và gói bàn giao

**Create:** `docker/migrations/20261227_n42_64_ip_conflict_draft.sql`, `tests/test_ip_conflict_bootstrap.py`, `tests/test_ip_conflict_ingest_integration.py`, gói evidence trong `N42-CICD/` khi thực chạy.
**References cần đề nghị cập nhật:** `docs/scenarios/KB-04-ip-conflict.md`, `docs/TEST_CASE_SPECIFICATION.md`, `docs/REQUIREMENTS_TRACEABILITY_MATRIX.md` và các trang Confluence tương ứng; không tự công bố thay đổi khi chưa được giao.

- [ ] Seed profile 60/1/300/4, version `1`, handler revision `1`, recovery outcome đúng mục 2; draft disabled, không thay revision hiện có hoặc tự activation. Chạy lại migration giữ nguyên draft đúng; nội dung trùng identity nhưng khác phải fail.
- [ ] Test luồng RawEvent → parser → normalization → events → poller → alerts/evidence trên fixture KB-04; có IP01–IP14, trong đó IP06/IP11 phải đối soát số bản ghi thực sau restart/retry.
- [ ] Chạy lại 194 test baseline cùng suite IP conflict, handler contract và hồi quy Link Flap/BGP. Phân biệt pass/skip/environment failure; không gọi tất cả là pass nếu ca DB chưa chạy.
- [ ] QA chạy hai lượt replay có hash/manifest cố định trên scope cô lập; đối chiếu nhóm, locator, revision, event/incident count và TP/FP/FN. Không dùng UUID trùng giữa hai run làm điều kiện tái lập.
- [ ] Ghi SHA, Python/dependency, migration/rule/domain-context version, expected/actual, log và người chạy. Sửa đề xuất TC-PAR-003 đang ghi MAJOR/IP_DUPLICATE; bổ sung ca IP riêng thay vì gán nguyên TC-COR-005/006 của Link Flap.
- [ ] Chỉ đề nghị activation sau khi QA/owner xác nhận dữ liệu và semantics, tests tích hợp đạt và người dùng yêu cầu. Không commit/push/PR/cập nhật Jira trong bước lập kế hoạch này.

## 6. Những quyết định cần người dùng review

1. Duyệt khóa `(device_id, vrf, vlan_id, duplicate_ip)` và ngữ cảnh VRF bắt buộc có căn cứ; chưa có VRF không tự default.
2. Duyệt profile lab: N=1, W=60s, severity=4; MAC là bằng chứng tùy chọn, thiếu/sai MAC vẫn xử lý nếu đủ khóa.
3. Duyệt quiet 300s với outcome chỉ nói không ghi nhận DUPADDR mới; không tự ACK/CLOSE. Hoặc chọn phương án xác nhận thủ công, khi đó phải chỉnh thiết kế recovery trước code.
4. Duyệt phạm vi phối hợp BE1/BE2: parser partial giữ IP/VLAN, projection fields và file ngữ cảnh mạng có phiên bản. Không thay model Event, schema DB hoặc API quản trị trong kế hoạch này.

## 7. Tự rà kế hoạch

- Khóa/cửa sổ/MAC/ca đối chứng: Tasks 1–3 và IP01–IP10.
- Incident/revision/evidence/idempotency/late/restart/lifecycle: Tasks 3–4 và IP06/IP08–IP14.
- Dữ liệu có phiên bản, expected/actual, TP/FP/FN và replay: Task 5.
- Không coi kế hoạch hoặc 194 test baseline là bằng chứng luật mới đã chạy. Bản này chưa triển khai hành vi và chưa sửa hồ sơ chính thức.
