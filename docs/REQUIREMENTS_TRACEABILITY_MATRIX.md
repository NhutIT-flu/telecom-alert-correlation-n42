# MA TRẬN TRUY VẾT YÊU CẦU — N4.2

Ma trận này là kế hoạch bao phủ FR/NFR đến tiêu chí nghiệm thu, mã ca kiểm thử và evidence cần thu. Mã test trong ma trận là mã đặc tả trong `TEST_CASE_SPECIFICATION.md`; không đồng nghĩa đã tự động hóa hoặc đã chạy.

## 1. Quy ước trạng thái

- **Đặc tả:** Có mô tả ca kiểm thử, chưa có bằng chứng chạy.
- **Một phần hiện thực:** Có code cho một phần yêu cầu; cần test đúng contract hiện tại.
- **Gap:** Chưa có ca cụ thể hoặc chưa đủ acceptance/evidence để kết luận.
- Chỉ ghi **PASS/FAIL** trong execution record có commit SHA, thời gian, môi trường, input/version và artifact. Không ghi kết quả dự kiến như kết quả thực tế.

## 2. Truy vết yêu cầu chức năng

| Requirement | AC | Owner | Mã ca kiểm thử đặc tả | Evidence cần thu | Hiện trạng repo | Jira |
|---|---|---|---|---|---|---|
| FR-01 UDP ingest | AC-01 | BE1 | TC-ING-001–006, 014–015; TC-INT-001, 004 | Fixture/IDs gửi nhận, counters, raw/event đã lưu, log | Chỉ health endpoint; receiver chưa có | [N42-13](https://nhutp2945-1793259952237.atlassian.net/browse/N42-13), [N42-32](https://nhutp2945-1793259952237.atlassian.net/browse/N42-32) |
| FR-02 REST ingest | AC-01 | BE1/BE2 | TC-ING-007–010, 016; TC-INT-004; N42-62-CONTRACT-09 | Request/response, status, event ID/locator và persistence result | N42-62 đang review contract API v1. Route hiện hành `/api/v1/events/ingest` là enqueue RAM; route đích `/api/v1/events` và ACK persisted/queued cần N42-14/N42-31 triển khai | [N42-14](https://nhutp2945-1793259952237.atlassian.net/browse/N42-14), [N42-31](https://nhutp2945-1793259952237.atlassian.net/browse/N42-31), [N42-62](https://nhutp2945-1793259952237.atlassian.net/browse/N42-62) |
| FR-03 File import | AC-01, AC-07 | BE1/QA | TC-ING-011–013; TC-SEC-006 | File fixture, report theo dòng, encoding/duplicate/path cases | Chưa có importer; quy tắc encoding/idempotency cần chốt | [N42-22](https://nhutp2945-1793259952237.atlassian.net/browse/N42-22) |
| FR-04 Parser/normalization | AC-02 | BE2 | TC-PAR-001–009, 012 | Corpus ≥200 mẫu/format đã chốt; expected/actual từng field, error counts | Main có parser N42-15. Corpus nghiệm thu AC-02 cần kết quả riêng | [N42-15](https://nhutp2945-1793259952237.atlassian.net/browse/N42-15), [N42-23](https://nhutp2945-1793259952237.atlassian.net/browse/N42-23), [N42-24](https://nhutp2945-1793259952237.atlassian.net/browse/N42-24), [N42-25](https://nhutp2945-1793259952237.atlassian.net/browse/N42-25) |
| FR-05 Parse fallback | AC-02 | BE2 | TC-PAR-010–011; TC-ING-003 | Malformed input, raw giữ nguyên, parse status, không crash | Main có fallback trong parser N42-15. Tích hợp và evidence theo build | [N42-15](https://nhutp2945-1793259952237.atlassian.net/browse/N42-15) |
| FR-06 Durable storage | AC-07 | BE2 | TC-DB-001–004; TC-INT-001, 003 | Migration, write/read/restart/restore, ID reconciliation | N42-16 hoàn thành DDL TimescaleDB, hypertable 1-day, index B-tree và test TC-DB-001..004; repo runtime chờ N42-30 | [N42-16](https://nhutp2945-1793259952237.atlassian.net/browse/N42-16), [N42-30](https://nhutp2945-1793259952237.atlassian.net/browse/N42-30), [N42-31](https://nhutp2945-1793259952237.atlassian.net/browse/N42-31), [N42-55](https://nhutp2945-1793259952237.atlassian.net/browse/N42-55) |
| FR-07 Query/filter/pagination | AC-03 | BE2/FE | TC-UI-002–003; TC-SEC-004; TC-PERF-008 | Dataset/version, filter correctness, pagination ổn định, latency/config | Chưa có query endpoint | [N42-28](https://nhutp2945-1793259952237.atlassian.net/browse/N42-28), [N42-34](https://nhutp2945-1793259952237.atlassian.net/browse/N42-34), [N42-67](https://nhutp2945-1793259952237.atlassian.net/browse/N42-67) |
| FR-08 Statistics | AC-04 | BE2/FE | TC-UI-001; TC-DB-003 | Known dataset, expected aggregates, API actual | Chưa có statistics endpoint | [N42-39](https://nhutp2945-1793259952237.atlassian.net/browse/N42-39), [N42-41](https://nhutp2945-1793259952237.atlassian.net/browse/N42-41) |
| FR-09 Correlation | AC-05, AC-06 | BE3 | TC-COR-001–011; TC-INT-002 | Rule/version, event/evidence IDs, TP/FP/FN, raw/incident/standalone counts | Engine chưa có; semantics time-boundary, late event và multi-rule cần chốt | [N42-18](https://nhutp2945-1793259952237.atlassian.net/browse/N42-18), [N42-37](https://nhutp2945-1793259952237.atlassian.net/browse/N42-37), [N42-44](https://nhutp2945-1793259952237.atlassian.net/browse/N42-44), [N42-45](https://nhutp2945-1793259952237.atlassian.net/browse/N42-45), [N42-48](https://nhutp2945-1793259952237.atlassian.net/browse/N42-48), [N42-64](https://nhutp2945-1793259952237.atlassian.net/browse/N42-64), [N42-65](https://nhutp2945-1793259952237.atlassian.net/browse/N42-65), [N42-66](https://nhutp2945-1793259952237.atlassian.net/browse/N42-66) |
| FR-09 / N42-65 BGP Peer Down | AC-05, AC-06 | BE3 + QA | TC-COR-009; KB-05 | Nguồn thiết kế/expected duy nhất: [`specs/004-bgp-peer-down/spec.md`](../../specs/004-bgp-peer-down/spec.md), FR-001–018 và SC-001–006. Evidence runtime theo fixture/phiên bản khi chạy | Draft, chưa nghiệm thu Cisco lab; không dùng baseline 3 DOWN/5 phút. Rule giữ disabled trước gate | [N42-65](https://nhutp2945-1793259952237.atlassian.net/browse/N42-65) |
| FR-10 Incident lifecycle | AC-04 | BE3/FE | TC-COR-007, 012; TC-DB-004; TC-INT-002 | State transition, actor/time/audit, persistence và API result | Lifecycle/audit chưa có; bổ sung mutation tests sau khi contract được duyệt | [N42-33](https://nhutp2945-1793259952237.atlassian.net/browse/N42-33), [N42-44](https://nhutp2945-1793259952237.atlassian.net/browse/N42-44), [N42-46](https://nhutp2945-1793259952237.atlassian.net/browse/N42-46), [N42-47](https://nhutp2945-1793259952237.atlassian.net/browse/N42-47) |
| FR-11 Dashboard | AC-04 | FE | TC-UI-001–006; TC-INT-001–002; TC-SEC-005 | Checklist UI, API contract, recording, loading/error/empty, keyboard and XSS evidence | Main có mã nguồn frontend. Tích hợp query phụ thuộc N42-67 | [N42-20](https://nhutp2945-1793259952237.atlassian.net/browse/N42-20), [N42-28](https://nhutp2945-1793259952237.atlassian.net/browse/N42-28), [N42-34](https://nhutp2945-1793259952237.atlassian.net/browse/N42-34), [N42-41](https://nhutp2945-1793259952237.atlassian.net/browse/N42-41), [N42-47](https://nhutp2945-1793259952237.atlassian.net/browse/N42-47), [N42-53](https://nhutp2945-1793259952237.atlassian.net/browse/N42-53) |
| FR-12 Health/diagnostics | AC-08 | BE1/BE2 | TC-HLT-001–004; TC-SEC-003 | Liveness/readiness, dependency failure, field allowlist, metric deltas | Có `GET /api/health` liveness với 2 unit checks; chưa có readiness/dependency/counters | [N42-13](https://nhutp2945-1793259952237.atlassian.net/browse/N42-13) |
| FR-13 Deterministic replay | AC-01, AC-05 | QA | TC-REP-001 | Seed, fixture version, deterministic payload/order, expected labels and result | [KB-01/02 đã đối chiếu file và parser qua hai lượt local](N42-12_REPLAY.md); chưa kiểm đầu ra tương quan và ID trên lab | [N42-11](https://nhutp2945-1793259952237.atlassian.net/browse/N42-11), [N42-12](https://nhutp2945-1793259952237.atlassian.net/browse/N42-12), [N42-54](https://nhutp2945-1793259952237.atlassian.net/browse/N42-54) |
| FR-14 Export | AC-04, AC-08 | FE/BE | TC-EXP-001 | Filter equivalence, delimiter/quote/newline escaping, size limit, file integrity | Chưa có contract/export endpoint; format/limit cần chốt, test blocked | [N42-63](https://nhutp2945-1793259952237.atlassian.net/browse/N42-63) |
| FR-15 Rule configuration | AC-05 | BE3 | TC-RUL-001–007 | DB bootstrap/revision, invalid cases, snapshot/receipt/owner trước và sau reload | N42-38: SQL seed DB mới, reload tại biên batch, API GET-only; actual theo docs/evidence/N42-38/README.md | [N42-17](https://nhutp2945-1793259952237.atlassian.net/browse/N42-17), [N42-38](https://nhutp2945-1793259952237.atlassian.net/browse/N42-38) |

## 3. Truy vết yêu cầu phi chức năng

| Requirement | AC | Mã ca kiểm thử đặc tả | Evidence/định nghĩa đo | Hiện trạng | Jira |
|---|---|---|---|---|---|
| NFR-01 Throughput | AC-01 | TC-PERF-001, 002, 004 | ≥1,000 msg/s trong checkpoint 10 phút và final 1 giờ; generator/receiver IDs, config, commit | Chưa có receiver/load runner; không có kết quả đo | [N42-57](https://nhutp2945-1793259952237.atlassian.net/browse/N42-57) |
| NFR-02 Latency | AC-03 | TC-PERF-003 | Xác định rõ start/end timestamp; báo P50/P99, không lấy thời gian generator gửi đơn lẻ | Chưa có pipeline để đo | [N42-52](https://nhutp2945-1793259952237.atlassian.net/browse/N42-52), [N42-57](https://nhutp2945-1793259952237.atlassian.net/browse/N42-57) |
| NFR-03 Observed drops | AC-01 | TC-ING-014; TC-PERF-001, 002 | Gửi/nhận/persisted ID reconciliation và OS/socket counters; 0.00% ở final | Chưa đo; UDP loss chỉ có thể báo là observed theo giới hạn đo | [N42-32](https://nhutp2945-1793259952237.atlassian.net/browse/N42-32), [N42-57](https://nhutp2945-1793259952237.atlassian.net/browse/N42-57) |
| NFR-04 Resource use | AC-01 | TC-PERF-001, 002, 005 | CPU/RAM, core quota, process/container scope, warm-up và sampling | Chưa đo | [N42-57](https://nhutp2945-1793259952237.atlassian.net/browse/N42-57), [N42-58](https://nhutp2945-1793259952237.atlassian.net/browse/N42-58) |
| NFR-05 Parser/query | AC-02, AC-03 | TC-PAR-001–012; TC-PERF-008; TC-DB-003 | ≥200 labeled samples/format; query dataset 1M; expected/actual và cấu hình | Parser/DB/query chưa có | [N42-23](https://nhutp2945-1793259952237.atlassian.net/browse/N42-23), [N42-24](https://nhutp2945-1793259952237.atlassian.net/browse/N42-24), [N42-25](https://nhutp2945-1793259952237.atlassian.net/browse/N42-25), [N42-30](https://nhutp2945-1793259952237.atlassian.net/browse/N42-30), [N42-67](https://nhutp2945-1793259952237.atlassian.net/browse/N42-67) |
| NFR-06 Safe synthetic data | AC-08 | TC-SEC-001–003; TC-HLT-003; TC-OPS-002 | Scan report gắn commit; rà fixtures/config; isolated lab evidence | Có script scan nhưng hiện không trả non-zero exit khi tìm thấy finding; cần sửa trước khi dùng làm CI gate. Chưa có report chạy gắn commit | [N42-10](https://nhutp2945-1793259952237.atlassian.net/browse/N42-10), [N42-50](https://nhutp2945-1793259952237.atlassian.net/browse/N42-50), [N42-60](https://nhutp2945-1793259952237.atlassian.net/browse/N42-60) |
| NFR-07 Install/recovery | AC-07 | TC-INT-003; TC-PERF-007; TC-OPS-001, 003 | Clean install/restart/restore, thời gian, config/commit, ID reconciliation | Chưa có persistence/runtime stack và gói bàn giao hoàn chỉnh để chạy drill | [N42-55](https://nhutp2945-1793259952237.atlassian.net/browse/N42-55), [N42-59](https://nhutp2945-1793259952237.atlassian.net/browse/N42-59), [N42-61](https://nhutp2945-1793259952237.atlassian.net/browse/N42-61) |
| NFR-08 Bounded processing | AC-01, AC-07 | TC-ING-014, 016; TC-PERF-004, 006 | Queue depth, saturation/backpressure/drop policy, recovery, resource samples | Ca queue đầy theo N42-14; ca recovery theo build persistence | [N42-13](https://nhutp2945-1793259952237.atlassian.net/browse/N42-13), [N42-14](https://nhutp2945-1793259952237.atlassian.net/browse/N42-14), [N42-31](https://nhutp2945-1793259952237.atlassian.net/browse/N42-31), [N42-32](https://nhutp2945-1793259952237.atlassian.net/browse/N42-32), [N42-57](https://nhutp2945-1793259952237.atlassian.net/browse/N42-57) |

## 4. Bao phủ bàn giao và chất lượng dự án

Các mục sau không phải FR của sản phẩm, nhưng xuất hiện trong Charter, QA role, architecture và handover checklist nên cần bằng chứng trước khi đóng dự án.

| Cổng dự án | Nguồn | Mã ca/evidence | Tiêu chí kiểm tra | Hiện trạng |
|---|---|---|---|---|
| Build/CI gate | QA role, kickoff minutes, CONTRIBUTING | TC-OPS-002 | Sau khi QA triển khai workflow, đối chiếu checks với policy lint/test/security, xác nhận chúng chạy trên PR và lưu evidence; branch protection/required checks chỉ ghi là bật khi đã kiểm chứng | Owner: QA Lead (phối hợp DevOps/code owners); implementation được lên kế hoạch, chưa hoàn thành. Repo snapshot hiện chưa có `.github/workflows/ci.yml`. QA cần tạo workflow, ghi checks thực tế, chạy pass/fail có kiểm soát; branch protection/required checks chỉ ghi là bật khi đã kiểm chứng. |
| Docker/runtime | Handover, README, compose | TC-OPS-003 | Dựng đúng profile/service, health endpoint, dependency health, cấu hình/port/secret và dừng/khởi động lại | Compose hiện có DB và app profile scaffold; app chỉ health, DB chưa được nối. DB port map `5432:5432` và app `8080:8080` bind mọi interface; `POSTGRES_PASSWORD` có giá trị local hardcode, cần giới hạn loopback/lab và externalize trước khi dùng ngoài máy cô lập |
| Cài đặt sạch | AC-07, handover #2 | TC-OPS-001 | Máy sạch cài từ đúng gói bàn giao ≤1 giờ; demo pass; lưu video, commit, cấu hình và log | Chưa có pipeline nghiệp vụ/gói bàn giao hoàn chỉnh |
| Bộ scenario/replay | Charter, QA role, AC-05 | TC-REP-001; KB-01–08 | 8–10 scenario versioned, deterministic seed, expected labels và replay result | Có đặc tả KB-01..08; replay harness, fixture/generator đầy đủ và nhãn chuẩn chưa có. QA Lead sở hữu chuẩn bị/run tích hợp; code owner là BE theo module của từng KB; các KB hiện BLOCKED/NOT RUN do pipeline nghiệp vụ chưa sẵn sàng |
| Export/report | AC-04, FR-14, FE role | TC-EXP-001 | Export đúng filter đang xem; escaping/limit; nội dung đối chiếu được với query; format phải chốt | Export UI/API chưa có; PDF/CSV scope cần chốt |
| Tài liệu và sign-off | Document control, handover #3–8 | TC-OPS-004 | Tài liệu cùng baseline/version; report không ghi trạng thái chưa có evidence; approvals và package links thực | Có xung đột lịch/role/status liệt kê ở gap phía dưới; kickoff vẫn là draft |
| Bảo vệ dữ liệu | AC-08, architecture security | TC-SEC-001–003; TC-HLT-003 | Synthetic fixtures; loopback chỉ dùng local; không có secret/production data; scanner findings được review | Scanner hiện không trả exit code khác 0 khi có finding; cần remediation trước CI gate |

## 5. Baseline đã làm rõ và gap còn mở

- **Mốc thực tế.** Kickoff ngày 06/11/2026. Sprint 1 bắt đầu ngày 09/11/2026, trong W2 (08–14/11).
- **Phân module:** dùng FR + owner làm khóa truy vết. Mapping M1–M8 đã được đồng bộ giữa Charter, TDD và role files; cập nhật Jira trước khi tạo dependency liên module.
- **Kênh TCP:** SRS/AC baseline hiện gồm UDP, REST và file. TCP không nằm trong test nghiệm thu; chỉ thêm sau khi có decision, cập nhật FR/AC/RTM và Jira.
- **Workflow/release evidence:** `.github/workflows/ci.yml` chưa có trong repo hiện tại; QA Lead sẽ triển khai theo kế hoạch. Sau khi có workflow, đối chiếu checks, kết quả gắn commit, required status và bằng chứng release.
- **Scenario assets:** đã có đặc tả KB-01..08 với version, seed, input, expected outcome, phân công code owner theo module và QA runner. Fixture/generator/replay vẫn là công việc riêng; cả 8 case hiện BLOCKED/NOT RUN theo baseline, đặc tả không chứng minh scenario đã được chạy. Jira assignee phải được TL đối chiếu riêng.

## 6. Gap cần xử lý trước khi gọi đây là baseline kiểm thử hoàn chỉnh

### Đề xuất thiết kế N42-15 (09/11/2026)

[Bản thiết kế N42-15](N42-15_DESIGN.md) liên kết FR-04/FR-05 và AC-02 với các nhóm ca cục bộ N15-01..24, contract parser, corpus và evidence dự kiến. Trạng thái DRAFT / NEEDS OWNER REVIEW / NOT RUN; chưa thay thế TC-PAR chính thức, chưa chốt interface v0.9 và không thay đổi trạng thái Jira hoặc hiện trạng implementation trong các bảng trên. QA Lead review coverage; BE2 xác nhận expected output; TL cùng các owner xác nhận contract trước code hành vi.

1. **Điều kiện chạy ca tích hợp.** Ca N42-14 ghi commit và route RAM được kiểm thử. Ca target cần hợp đồng đã duyệt và build có chức năng tương ứng. N42-67 là đầu vào cho N42-34. Ca WebSocket phụ thuộc quyết định phạm vi và hợp đồng transport.
2. **Hoàn tất coverage còn thiếu:** Thực thi TC-REP-001, TC-EXP-001, TC-OPS-001–004 sau khi contract/gói bàn giao được chốt; bổ sung lifecycle audit/mutation, queue saturation/recovery, file import limits/encoding và query pagination edge cases.
3. **Parser corpus:** 5 fixture mẫu trong đặc tả chỉ là smoke examples, không đáp ứng 200 mẫu mỗi format ở AC-02.
4. **Correlation labels:** Đóng băng tập scenario, expected labels và quy tắc đếm TP/FP/FN; tránh coi mỗi event trong một chuỗi là một positive case nếu AC chưa định nghĩa.
5. **Execution:** Repo hiện có `tests/test_health.py` với 2 kiểm tra health route/service. Chưa có automated tests cho ingest, parser, storage/query, correlation hay rules. Tất cả các ca đó đang là đặc tả, chưa chạy/đạt.

## 7. Cách duy trì

Khi FR, API/schema, rule hoặc AC đổi, cập nhật SRS, thiết kế dữ liệu/API, acceptance criteria, test plan, test-case specification và ma trận trong cùng work item. Mỗi test phải truy ngược tới ít nhất một requirement; requirement chưa có test phải được ghi rõ là gap, owner và milestone.


## N42-17: crosswalk review draft ngày 12/11/2026

Giữ nguyên mã lịch sử; bảng sau là đề xuất ánh xạ theo hành vi, chờ TL/QA đồng bộ
nguồn chuẩn. Không renumber toàn RTM. SRS Confluence page3375211 v13, RTM page3440729 v7,
TCS page3375173 v11; corpus đủ61 trang trong báo cáo review cùng ngày.

| Namespace / version | Requirement nguồn | Hành vi | AC / TC | Jira / evidence hoặc gap |
|---|---|---|---|---|
| SRS page3375211 v13 | FR21/FR22 | cấu hình/validation luật | AC05; TC-RUL001–005 | N42-17; loader/schema/tests; QA nguồn kép pending |
| SRS page3375211 v13 | FR23 | reload luật | AC05; TC-RUL006/007 | N42-38; NOT RUN, không thuộc loader stateless |
| RTM page3440729 v7 / Jira N42-17 | FR15 | config và reload đang gộp | AC05/06; TC-RUL001–007 | cần tách evidence N17/N38, chưa nghiệm thu toàn dòng |
| Feature local 001-n42-rule-config | FR001–014, SC001–006 | contract/fixture/truy vết N17 | spec và manifest theo từng FR/SC | local evidence hoặc dependency, không phải ID SRS |

N42-17 có 3 mẫu disabled; số5 luật/KPI detector là mục tiêu dự án. Field missing
interface/link_state/psu_slot/peer/session_state chờ N23/24/26/62/65.
Fixture review không chứng minh engine N44/45/65 hoặc reload N38 chạy đạt.
Các dòng khác trong RTM là baseline lịch sử; không suy trạng thái của module khác từ
checkout riêng N17. CI chỉ được xác nhận theo run/commit; cached main có workflow nhưng
nhánh N17 baseline883d048 chưa có workflow. Không dùng số unit tests thay coverage nghiệp vụ.


## Implementation amendment N42-17 — 12/11/2026

Local FR15/AC05 → TC-RUL008–011: bounded schema/severity, enabled field contract, optional SHA256 pin. Owner BE3; code/tests hiện có theo ủy quyền user, QA/TL sign-off sau. Không renumber nguồn; catalog0.1.1/MAJOR vẫn disabled.

Local FR15/AC05 → TC-RUL012: startup dùng loader thật, valid→state catalog, invalid→startup fail; BE3; QA acceptance pending.


## Implementation amendment N42-16 — 13/11/2026 (Cập nhật xử lý Review 22/11/2026)

Local FR-06/AC-07 → TC-DB-001–005: DDL TimescaleDB (`docker/init-db.sql`) dùng bảng sự kiện `events`, cảnh báo `alerts`, bảng nối `alert_events` sau đổi tên 30/11/2026; giữ phân vùng `event_timestamp`, chunk 1 ngày, index và `ON DELETE CASCADE` hiện hành. Chi tiết tại `docs/N42-16_DESIGN.md`. Các tên trong EXPLAIN cũ bên dưới là bằng chứng lịch sử trước đổi tên.

Đã xử lý toàn bộ 4 nội dung theo yêu cầu rà soát (Request Changes) của Technical Lead:
1. **Gỡ bỏ Retention & Compression khỏi bootstrap:** Toàn bộ lệnh `add_retention_policy` và `add_compression_policy` đã được chuyển thành comment tài liệu mẫu trong `docker/init-db.sql`, đảm bảo DB bootstrap không tự ý kích hoạt tác vụ xóa dữ liệu.
2. **Chốt Locator bản ghi và thống nhất với N42-62:** Khóa chính `(id, event_timestamp)` chứa cột phân vùng. API lấy một sự kiện bắt buộc truyền đủ `id` và `event_timestamp`; truy vấn chỉ theo `id` có thể trả nhiều dòng và không phải bộ định vị duy nhất. Cursor phân trang là hợp đồng riêng, không thay thế điều kiện locator chi tiết.
3. **Bổ sung bằng chứng nghiệm thu:** Bổ sung ca kiểm thử tự động TC-DB-005 xác thực EXPLAIN query plan và đối soát dữ liệu locator.
4. **Giải quyết triệt để conflict:** Hoàn tất rebase trên nhánh `main`, cây thư mục sạch sẽ.

Bộ kiểm thử tự động `tests/test_database_schema.py` (12 checks) xác thực 100% đạt chuẩn:
- **TC-DB-001**: Khóa chính composite `(id, event_timestamp)` và ràng buộc Unique.
- **TC-DB-002**: Ràng buộc `NOT NULL` trên các trường bắt buộc (`event_timestamp`, `received_at`, `source_ip`, `hostname`, `vendor`, `message`, `raw_payload`); `facility`/`severity` nullable theo review 30/11 để lưu log thiếu PRI.
- **TC-DB-003**: Ràng buộc `CHECK` giá trị miền (`facility` 0–23, `severity` 0–7, `status` sự cố) và kiểm chứng Query Plan tận dụng B-tree index.
- **TC-DB-004**: Tính toàn vẹn tham chiếu khóa ngoại và cơ chế `ON DELETE CASCADE` tự động thu dọn liên kết sự cố mà vẫn bảo toàn cảnh báo gốc.
- **TC-DB-005**: Kiểm chứng chiến lược định vị bản ghi `(id, event_timestamp)` thống nhất với N42-62, bao gồm ca **cùng `id`, khác `event_timestamp`** và `EXPLAIN (ANALYZE, BUFFERS)` thực tế trên TimescaleDB lab sạch (`PostgreSQL 16.15`, `timescaledb 2.31.0`, `Index Scan using "1_pk_alert_events" on _hyper_1_1_chunk`, `0.018 ms`).
- **Kiểm tra an toàn DDL**: Xác thực không chứa lệnh `add_retention_policy` hoặc `add_compression_policy` kích hoạt chủ động trong bootstrap.
Owner: BE2 (Phạm Tấn Thành); QA/TL nghiệm thu và kết nối DB runtime tại N42-30.

### Bổ sung review N42-16 ngày 30/11/2026

FR-06/AC-07 -> ca bổ sung cục bộ **N42-16-DDL-RECOVERY-01** (không thay mã TC-DB chính thức):
Lần kiểm chứng N42-16 lịch sử chạy runner trên container TimescaleDB riêng, không dùng volume hoặc container `n42-db`; runner không còn thuộc bộ test Storage v2 hiện hành.
Gây lỗi unique index thiếu `event_timestamp` sau khi đã tạo hypertable/chỉ mục; psql thoát 3, schema còn dở dang.
Áp lại DDL gốc, đối chiếu ba bảng, tám index tường minh, khóa chính, không có job retention/compression;
áp lại lần hai cho public schema giống hệt, kiểm tra negative constraints và locator theo cặp khóa.
Run 30/11/2026: PASS, PostgreSQL 16.15 / TimescaleDB 2.31.0; bộ test gồm 12 ca SQLite/static và một ca TimescaleDB thực đạt 13/13.
[Evidence và phạm vi khôi phục](evidence/N42-16/recovery-20261130/README.md) có SHA nền thực, hash DDL/runner và transcript.
Đây là khôi phục bootstrap bằng tái áp dụng script trên lab sạch/dở dang, không chứng minh backup/restore production hay hoàn thành toàn TC-INT-003.

### Toàn vẹn dữ liệu N42-16 theo review tiếp theo, 30/11/2026

FR-06/AC-07 → `N42-16-DB-INTEGRITY-01/02` (bổ sung TC-DB-002/003/004): lưu log thiếu PRI với facility/severity NULL và raw_payload nguyên trạng; miền số giữ nguyên. FK `(alert_id, event_timestamp)` đến `events(id, event_timestamp)` từ chối liên kết mồ côi, sai timestamp và bảo vệ bản tin đang làm bằng chứng; cascade từ alerts vẫn giữ.
Script integrity từng nâng cấp DB N42-16 sau khi đổi tên bảng trong một transaction. [Evidence lịch sử](evidence/N42-16/recovery-20261130/README.md) ghi phiên bản, SHA nền và hash script. Schema hiện hành là Storage v2.

### Đổi tên bảng N42-16 ngày 30/11/2026

Chủ task xác nhận đổi ba tên thành `events`/`alerts`/`alert_events`. FR-06/AC-07, TC-DB-001..005 giữ UUID và locator cũ. Ca cục bộ N42-16-DDL-RECOVERY-01 mở rộng kiểm chứng script rename trên DB có dữ liệu: giữ OID/số dòng/hypertable/FK/CASCADE, chạy lại no-op, mixed names bị từ chối và bootstrap sau rename không đổi schema. [Thiết kế và hướng dẫn chuyển đổi](N42-16_DESIGN.md#6-đổi-tên-bảng-ngày-30112026). Không suy ra các thay đổi ID, field hoặc bỏ phân vùng theo toàn bộ proposal BE3 đã được duyệt.

## Implementation amendment N42-62 — 16/11/2026 (Cập nhật Review 27/11/2026)

Local FR-02/AC-01 & FR-07/AC-03 → TC-ING-007..010, TC-UI-002: Hoàn thành hợp đồng API & Sự kiện phiên bản `1.0.0` đồng bộ giữa `docs/N42-62_DESIGN.md`, `docs/openapi-v1.yaml`, `app/schemas/event_contract.py` và `tests/fixtures/contract_v1/`:
- **DEC-01 (Entity/DTO):** Thống nhất `Event` (trước đây là `AlertEvent`; UTC timestamp, `hostname`) và `EventView` (lược bỏ `raw_payload`, bổ sung `severity_label`).
- **DEC-02 (REST Ingest & ACK Contract):** Chốt `POST /api/v1/events`, header `Idempotency-Key`, ràng buộc bắt buộc ID theo từng loại ACK: `201 persisted` (chỉ trả sau commit DB bền vững, bắt buộc `event_id`) và `202 queued` (hàng đợi RAM, bắt buộc `receipt_id`), cùng mã lỗi 400/409/422/503.
- **DEC-03 (Query, Filter & Event Locator):** Chốt `GET /api/v1/events` với tham số `from`/`to` (bắt buộc timezone-aware và `from <= to`) + cursor `(event_timestamp, id)`. Chốt locator chi tiết `GET /api/v1/events/{id}?event_timestamp={ts}` dùng cặp khóa `(id, event_timestamp)` thống nhất 100% với N42-16.
- **Hiện thực hóa & Kiểm thử:** Xác thực bằng `tests/test_event_contract.py` (bao gồm các ca từ chối ACK thiếu ID, datetime thiếu múi giờ, khoảng thời gian đảo `from > to`, và đối soát phiên bản OpenAPI `1.0.0`). Owner: BE2 (Phạm Tấn Thành).

### Bổ sung review N42-62 ngày 30/11/2026

Vòng 02/12/2026: FR-04/05/AC-02, TC-PAR/TC-UI → `N42-62-CONTRACT-08`. Test raw mentor → parse_cisco_syslog → EventView.from_alert_event(event) mặc định → JSON/list, không bơm lại metadata bằng tay. Adapter giữ vendor_severity/interface/state và origin từ producer, null/0 và override theo quy tắc rõ ràng; base model vẫn tương thích. Input/expected tại Test Case Specification; [evidence mục 10](N42-62_DESIGN.md#10-review-02122026-adapter-mặc-định-giữ-metadata-parser). BE2 thực thi, QA/TL sign-off chờ review; API/TimescaleDB đầu cuối và đồng bộ main chưa được xác nhận từ ca này.

Vòng 01/12/2026: FR-04/05/AC-02 và FR-07/AC-03 → `N42-62-CONTRACT-05/06/07`. EventView/OpenAPI/fixture giữ vendor_severity, timestamp_origin, interface/state của hai mẫu XR; không bịa PRI hoặc mức nghiệp vụ. SQL cursor tham chiếu events thay bảng nối alert_events; test SQLite chạy đoạn SQL trong thiết kế. Query DTO từ chối UTC overflow bằng ValidationError (string/datetime, hai biên), giữ biên hợp lệ. Input/expected tại Test Case Specification, evidence mới [mục 9 N42-62_DESIGN.md](N42-62_DESIGN.md#9-review-01122026-giữ-thông-tin-xr-đúng-bảng-sql-an-toàn-biên-utc); BE2 unit test, QA/TL review. Parser/store/API runtime metadata XR và mapping severity N42-26 vẫn là dependency, không được xác nhận hoàn thành bởi test DTO.

Vòng raw/batch: FR-02/AC-01 và FR-05/AC-02 → `N42-62-CONTRACT-03/04` (TC-ING-007..010/TC-PAR-011). DTO giữ nguyên raw_message sau JSON decode ở cả đơn/lô; IP chuẩn hóa riêng. Batch ACK ánh xạ đúng index 0..N-1 theo input, đủ locator mỗi persisted hoặc receipt mỗi queued, cùng status và đối chiếu số kết quả với request. Thành công toàn lô, không trả ACK đơn/thành công một phần cho batch. DTO, OpenAPI, fixture và test đồng bộ; expected/dependency ở Test Case Specification, evidence mục 8 N42-62_DESIGN.md. Hợp đồng all-or-nothing chờ TL duyệt; chưa khẳng định queue/transaction runtime đã hiện thực.

FR-02/AC-01 và FR-07/AC-03 → ca cục bộ `N42-62-CONTRACT-01/02`, bổ sung TC-ING-007..010/TC-UI-002: EventView cho phép facility/severity null nhưng vẫn yêu cầu key và giữ miền số RFC; danh sách fixture gồm event có/thiếu PRI. ACK persisted bắt buộc đủ `(event_id, event_timestamp)` timezone-aware dùng cho GET chi tiết; queued chỉ có receipt_id, không trộn locator. DTO/OpenAPI/fixture đồng bộ 1.0.0.
Input/expected/boundary/dependency tại phần bổ sung N42-62 trong Test Case Specification; thực thi tại `tests/test_event_contract.py`, evidence trong [thiết kế N42-62 mục 7](N42-62_DESIGN.md#7-review-toàn-vẹn-contract-ngày-30112026). BE2 thực thi; QA review coverage/TL sign-off chờ review. Đây là kiểm thử hợp đồng, không chứng minh runtime ACK sau DB commit, query API hay parser nullable đã triển khai.

### Đồng bộ tên model `Event` theo bảng `events` ngày 16/12/2026 (PR #54)

Thực hiện thống nhất theo xác nhận của Technical Lead ngày 16/12/2026 (PR #54 làm PR tích hợp chính đồng bộ với N42-23 / PR #53): model cơ sở chuẩn là `Event` (`app/models/event.py`) để khớp bảng `events`, thay thế ghi chú giữ `AlertEvent` ngày 30/11/2026 (biên bản 02/12 và 04/12 không phải nguồn phê duyệt đổi tên; Confluence v23 cần cập nhật đồng bộ). Giữ nguyên `CiscoAlertEvent(Event)`, `JuniperAlertEvent(Event)`, `to_alert_event()` và `EventView.from_alert_event()`. `app/models/alert_event.py` được giữ làm shim tương thích deprecated (`AlertEvent = Event`, `AlertEvent is Event`) kèm test chuyển tiếp trong giai đoạn chuyển đổi; toàn bộ code chính, hợp đồng (`n42-ai-kit/docs/INTERFACES.md`), nhật ký quyết định (`docs/DECISIONS.md`) và tài liệu thiết kế đã cập nhật sang `Event`. Tại PR #65 (21/12/2026), giai đoạn chuyển tiếp kết thúc: `app/pipeline/bgp_mapping.py` và `app/pipeline/storage_mapping.py` đã chuyển hẳn sang `Event`, đồng thời module shim `app/models/alert_event.py` và alias `AlertEvent` đã được loại bỏ chính thức.
