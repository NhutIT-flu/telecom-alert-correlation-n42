# Checklist bàn giao rule theo specs — 2026-12-11

Kết luận phần rule: **READY FOR RULE HANDOFF**; không còn implementation/resource task đang mở trong scope đã giao. BGP **enabled=false**. Feature toàn luồng/Jira chưa được đánh dấu Done.

`DONE_RULE_SCOPE`: logic/contract typed-input/shared runtime hoặc tài liệu đã kiểm. `PARTIAL_EXTERNAL`: phần rule xong, nguyên task còn điều kiện integration/owner khác. `EXTERNAL_GATE_PENDING`: task raw/profile/toàn luồng ngoài scope. `ADMIN_NOT_REQUESTED`: checkout/commit/PR chưa được người dùng giao.

## Tên file kế hoạch và implementation thực

| Kế hoạch | Implementation/test tương đương đang dùng |
|---|---|
| test_link_flap_detection/late/recovery/cleanup/restart.py | test_sliding_window.py, test_handler_contract.py, test_correlation_history.py, test_postgres_correlation_integration.py, test_revision_owner.py, test_rule_group_isolation.py, test_rule_resources.py |
| test_bgp_peer_down/history/lifecycle/restart_revision/cleanup/coverage.py | test_bgp_peer_down_core.py, test_bgp_history_runtime.py, test_bgp_postgres.py, test_bgp_completeness.py, test_rule_completeness_postgres.py |
| services/coverage.py, input_guard.py, group_owner.py | source_coverage.py, store/coverage.py, correlation_input.py, models/correlation_batch.py, revision_owner.py, store/bgp_batch.py |
| services/rules.yaml là config | DB rules là nguồn runtime; docker/default-rules.sql chỉ bootstrap khi bảng rỗng; BGP draft không executable trước gate |
| alert_repository.py/read view | alerts.evidence + alert_events + alert_evidence_counts, snapshots qua shared writer; shape ở docs/N42-65_HANDOVER.md, endpoint consumer còn ngoài scope |
| README/hồ sơ handover | docs/N42-65_HANDOVER.md và RULE_RESOURCE_HANDOVER.md lưu kết quả/giới hạn hiện hành |

## Trạng thái từng task

| Feature/task | Trạng thái | Phần còn chờ |
|---|---|---|
| 003-link-flap/T001 | DONE_RULE_SCOPE | — |
| 003-link-flap/T002 | DONE_RULE_SCOPE | — |
| 003-link-flap/T003 | DONE_RULE_SCOPE | — |
| 003-link-flap/T004 | DONE_RULE_SCOPE | — |
| 003-link-flap/T005 | DONE_RULE_SCOPE | — |
| 003-link-flap/T006 | DONE_RULE_SCOPE | — |
| 003-link-flap/T007 | DONE_RULE_SCOPE | — |
| 003-link-flap/T008 | DONE_RULE_SCOPE | — |
| 003-link-flap/T009 | DONE_RULE_SCOPE | — |
| 003-link-flap/T010 | DONE_RULE_SCOPE | — |
| 003-link-flap/T011 | DONE_RULE_SCOPE | — |
| 003-link-flap/T012 | DONE_RULE_SCOPE | — |
| 003-link-flap/T013 | DONE_RULE_SCOPE | — |
| 003-link-flap/T014 | DONE_RULE_SCOPE | — |
| 003-link-flap/T015 | DONE_RULE_SCOPE | — |
| 003-link-flap/T016 | DONE_RULE_SCOPE | — |
| 003-link-flap/T017 | DONE_RULE_SCOPE | — |
| 003-link-flap/T018 | DONE_RULE_SCOPE | — |
| 003-link-flap/T019 | PARTIAL_EXTERNAL | latency nhận→chốt→hiển thị/đường tích hợp timestamp |
| 003-link-flap/T020 | DONE_RULE_SCOPE | — |
| 003-link-flap/T021 | DONE_RULE_SCOPE | — |
| 003-link-flap/T022 | DONE_RULE_SCOPE | — |
| 003-link-flap/T023 | DONE_RULE_SCOPE | — |
| 003-link-flap/T024 | DONE_RULE_SCOPE | — |
| 003-link-flap/T025 | DONE_RULE_SCOPE | — |
| 003-link-flap/T026 | PARTIAL_EXTERNAL | nghiệm thu hai đoạn latency/full pipeline |
| 003-link-flap/T027 | DONE_RULE_SCOPE | — |
| 003-link-flap/T028 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T001 | ADMIN_NOT_REQUESTED | checkout/commit/PR riêng theo quy trình; user cho phép tiếp tục workspace hiện hành |
| 004-bgp-peer-down/T002 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T003 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T004 | PARTIAL_EXTERNAL | xác nhận bàn giao liên nhóm |
| 004-bgp-peer-down/T005 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T006 | EXTERNAL_GATE_PENDING | Cisco corpus/manifest |
| 004-bgp-peer-down/T007 | EXTERNAL_GATE_PENDING | Cisco raw parser tests |
| 004-bgp-peer-down/T008 | EXTERNAL_GATE_PENDING | Cisco adapter/parser |
| 004-bgp-peer-down/T009 | EXTERNAL_GATE_PENDING | producer/normalizer/raw-first publisher |
| 004-bgp-peer-down/T010 | PARTIAL_EXTERNAL | raw publisher integration; schema/locator đã kiểm |
| 004-bgp-peer-down/T011 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T012 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T013 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T014 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T015 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T016 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T017 | EXTERNAL_GATE_PENDING | Cisco raw US1 integration |
| 004-bgp-peer-down/T018 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T019 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T020 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T021 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T022 | EXTERNAL_GATE_PENDING | Cisco raw lifecycle integration |
| 004-bgp-peer-down/T023 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T024 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T025 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T026 | EXTERNAL_GATE_PENDING | raw/coverage publisher integration |
| 004-bgp-peer-down/T027 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T028 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T029 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T030 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T031 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T032 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T033 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T034 | PARTIAL_EXTERNAL | source profile chứng nhận multi-local-endpoint/topology |
| 004-bgp-peer-down/T035 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T036 | PARTIAL_EXTERNAL | adapter/normalizer của owner001/BE2 |
| 004-bgp-peer-down/T037 | PARTIAL_EXTERNAL | endpoint/query consumer của nhóm giám sát; snapshot/shape đã bàn giao |
| 004-bgp-peer-down/T038 | EXTERNAL_GATE_PENDING | Cisco raw reviewer acceptance |
| 004-bgp-peer-down/T039 | PARTIAL_EXTERNAL | raw→display latency/backlog/WAL toàn pipeline |
| 004-bgp-peer-down/T040 | PARTIAL_EXTERNAL | Cisco full-chain acceptance; hồi quy rule đã qua |
| 004-bgp-peer-down/T041 | PARTIAL_EXTERNAL | xác nhận BE2/QA và Jira theo quyền |
| 004-bgp-peer-down/T042 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T043 | PARTIAL_EXTERNAL | xác nhận bàn giao liên nhóm |
| 004-bgp-peer-down/T044 | EXTERNAL_GATE_PENDING | Cisco corpus/adapter/publisher |
| 004-bgp-peer-down/T045 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T046 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T047 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T048 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T049 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T050 | EXTERNAL_GATE_PENDING | Cisco full-chain acceptance/latency/DB/WAL |
| 004-bgp-peer-down/T051 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T052 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T053 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T054 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T055 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T056 | DONE_RULE_SCOPE | — |
| 004-bgp-peer-down/T057 | DONE_RULE_SCOPE | — |

Evidence cho từng yêu cầu/test: [50FR/15SC/56cases](rule-spec-traceability.json), [524-test regression](resource-rule-regression-py312.xml), [resource report](RULE_RESOURCE_HANDOVER.md). Không tạo stub theo tên file kế hoạch để làm checklist xanh.
