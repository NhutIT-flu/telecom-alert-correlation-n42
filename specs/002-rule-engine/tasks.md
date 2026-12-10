# Tasks: Điều phối và tương quan rule

**Input**: `specs/002-rule-engine/` (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/`, `quickstart.md`) và `.specify/memory/constitution.md`.

**Đường dẫn**: mọi đường dẫn code dưới đây nằm trong repository ứng dụng `telecom-alert-correlation-n42/` hiện có trong workspace. Xác minh branch, driver DB và các quyết định liên nhóm trước khi chạy task code.

**Kiểm thử**: spec yêu cầu kịch bản Independent Test/Acceptance Scenarios; các task pytest hiện thực các kịch bản đó.

## Phase 1: Setup

**Mục tiêu**: chuẩn bị checkout và môi trường cho feature.

- [ ] T001 Xác minh checkout ứng dụng, Python 3.12/pytest và ghi đường dẫn/branch thực tế theo plan trong `telecom-alert-correlation-n42/pyproject.toml`.
- [ ] T002 Đối chiếu contract/quickstart của feature với code hiện có, ghi các quyết định khác biệt trước khi sửa trong `telecom-alert-correlation-n42/README.md`.

## Phase 2: Foundational

**Mục tiêu**: hoàn tất điều kiện chung chặn các user story.

- [ ] T003 Ràng buộc contract handler-worker.md và projection 001; dùng schema/checkpoint nhóm dữ liệu trong `telecom-alert-correlation-n42/app/services/handler_contract.py`.

## Phase 3: User Story 1 — Công bố rule có cấu hình kiểm tra được (P1)

**Goal**: Công bố rule có cấu hình kiểm tra được.

**Independent Test**: Nạp hai định nghĩa cùng loại xử lý với ngưỡng khác nhau, một định nghĩa thiếu trường và một định nghĩa sai kiểu; đối chiếu các rule được công bố và lý do từ chối.

- [ ] T004 [P] [US1] Viết pytest cho acceptance scenarios của US1: Nạp hai định nghĩa cùng loại xử lý với ngưỡng khác nhau, một định nghĩa thiếu trường và một định nghĩa sai kiểu; đối chiếu các rule được công bố và lý do từ chối. trong `telecom-alert-correlation-n42/tests/test_rule_registry.py`.
- [ ] T005 [US1] Kiểm tra metadata/schema handler, config và revision bất biến trước kích hoạt trong `telecom-alert-correlation-n42/app/services/rule_registry.py`.
- [ ] T006 [US1] Tích hợp US1 với contract và dữ liệu liên quan; chạy pytest của US1, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_rule_registry.py`.

## Phase 4: User Story 2 — Đưa sự kiện đến đủ các rule liên quan (P1)

**Goal**: Đưa sự kiện đến đủ các rule liên quan.

**Independent Test**: Đăng ký hai rule cùng loại sự kiện, một rule không liên quan và một phiên bản cũ còn cảnh báo chưa đóng; đối chiếu danh sách rule thực nhận.

- [ ] T007 [P] [US2] Viết pytest cho acceptance scenarios của US2: Đăng ký hai rule cùng loại sự kiện, một rule không liên quan và một phiên bản cũ còn cảnh báo chưa đóng; đối chiếu danh sách rule thực nhận. trong `telecom-alert-correlation-n42/tests/test_rule_dispatcher.py`.
- [ ] T008 [US2] Phân phối event cho mọi revision đăng ký, từng revision tối đa một lần trong `telecom-alert-correlation-n42/app/services/rule_dispatcher.py`.
- [ ] T009 [US2] Tích hợp US2 với contract và dữ liệu liên quan; chạy pytest của US2, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_rule_dispatcher.py`.

## Phase 5: User Story 3 — Tách trạng thái đúng đối tượng (P1)

**Goal**: Tách trạng thái đúng đối tượng.

**Independent Test**: Đưa dữ liệu xen kẽ cho A/Gi0/0, A/Gi0/1 và B/Gi0/0 cùng nhiều phiên bản/ngữ cảnh; đối chiếu kết quả từng nhóm.

- [ ] T010 [P] [US3] Viết pytest cho acceptance scenarios của US3: Đưa dữ liệu xen kẽ cho A/Gi0/0, A/Gi0/1 và B/Gi0/0 cùng nhiều phiên bản/ngữ cảnh; đối chiếu kết quả từng nhóm. trong `telecom-alert-correlation-n42/tests/test_group_owner.py`.
- [ ] T011 [US3] Tạo khóa nhóm từ revision/scope/device/interface/layer đã xác minh; tuần tự hóa cập nhật trong `telecom-alert-correlation-n42/app/services/group_owner.py`.
- [ ] T012 [US3] Tích hợp US3 với contract và dữ liệu liên quan; chạy pytest của US3, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_group_owner.py`.

## Phase 6: User Story 5 — Tiếp tục chính xác sau gián đoạn (P1)

**Goal**: Tiếp tục chính xác sau gián đoạn.

**Independent Test**: Dừng trước lúc đủ điều kiện, giữa ghi kết quả và sau ghi trước phản hồi; phục hồi rồi cung cấp bằng chứng còn thiếu, đối chiếu trạng thái/bằng chứng/lịch sử.

- [ ] T013 [P] [US5] Viết pytest cho acceptance scenarios của US5: Dừng trước lúc đủ điều kiện, giữa ghi kết quả và sau ghi trước phản hồi; phục hồi rồi cung cấp bằng chứng còn thiếu, đối chiếu trạng thái/bằng chứng/lịch sử. trong `telecom-alert-correlation-n42/tests/test_worker_restart.py`.
- [ ] T014 [US5] Nạp checkpoint và tiếp tục đúng tập event chưa hoàn tất sau restart trong `telecom-alert-correlation-n42/app/workers/correlation.py`.
- [ ] T015 [US5] Tích hợp US5 với contract và dữ liệu liên quan; chạy pytest của US5, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_worker_restart.py`.

## Phase 7: User Story 6 — Kết hợp đúng vòng đời giám sát (P1)

**Goal**: Kết hợp đúng vòng đời giám sát.

**Independent Test**: Phát kết luận tạo/phục hồi/tái phát trong khi xác nhận hoặc đóng; đối chiếu với nhóm vòng đời và thử dữ liệu lịch sử riêng.

- [ ] T016 [P] [US6] Viết pytest cho acceptance scenarios của US6: Phát kết luận tạo/phục hồi/tái phát trong khi xác nhận hoặc đóng; đối chiếu với nhóm vòng đời và thử dữ liệu lịch sử riêng. Thử correction làm mọi trigger hiện hành mất hiệu lực: giữ alert ID/cờ review, current_trigger_count bằng0 nhưng event_count lịch sử≥1, liên kết cũ còn truy vết nhưng không hiển thị như trigger hiện hành, history chứa event IDs đổi hiệu lực; lỗi ghi phải rollback đồng thời alert/evidence/history/checkpoint/progress trong `telecom-alert-correlation-n42/tests/test_result_committer.py`.
- [ ] T017 [US6] Áp dụng kết luận handler vào lifecycle và phát thông báo sau commit trong `telecom-alert-correlation-n42/app/services/result_committer.py`.
- [ ] T018 [US6] Tích hợp US6 với contract và dữ liệu liên quan; chạy pytest của US6, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_result_committer.py`.

## Phase 8: User Story 7 — Sắp thứ tự và hiệu chỉnh có kiểm soát (P1)

**Goal**: Sắp thứ tự và hiệu chỉnh có kiểm soát.

**Independent Test**: Hoán vị thứ tự nhận trong/ngoài khoảng chờ 3 giây, thử dữ liệu mâu thuẫn và hiệu chỉnh bằng chứng.

- [ ] T019 [P] [US7] Viết pytest cho reorder trong/vượt đệm chung 3 giây, event đúng deadline được xét trước timer, log trễ cần thêm baseline, NEEDS_HISTORY đủ/thiếu/lặp/vượt giới hạn và đánh giá lại từ snapshot không phát side effect trong `telecom-alert-correlation-n42/tests/test_source_scheduler.py`.
- [ ] T020 [US7] Sắp event/deadline theo thời gian nguồn, reorder một lần và tính bù có giới hạn trong `telecom-alert-correlation-n42/app/services/source_scheduler.py`.
- [ ] T021 [US7] Nạp HistoryContext theo revision/scope/group và history_policy có giới hạn; với NEEDS_HISTORY đánh giá lại từ snapshot ban đầu, không commit state/kết quả tạm; trả INCOMPLETE có reason khi thiếu baseline, request không tiến triển hoặc vượt giới hạn trong `telecom-alert-correlation-n42/app/services/correlation_history.py`.

## Phase 9: User Story 9 — Thêm handler theo hợp đồng có thể kiểm chứng (P1)

**Goal**: Thêm handler theo hợp đồng có thể kiểm chứng.

**Independent Test**: Kiểm tra một handler có nhiều nhóm, xử lý sự kiện/thời gian/dọn state, serialize–restore và dựng lại không phát side effect.

- [ ] T022 [P] [US9] Viết pytest cho acceptance scenarios của US9: Kiểm tra một handler có nhiều nhóm, xử lý sự kiện/thời gian/dọn state, serialize–restore và dựng lại không phát side effect. trong `telecom-alert-correlation-n42/tests/test_handler_contract.py`.
- [ ] T023 [US9] Định nghĩa initialize/on_event/on_time/prune/can_evict và xác thực kết quả handler trong `telecom-alert-correlation-n42/app/services/handler_contract.py`.
- [ ] T024 [US9] Tích hợp US9 với contract và dữ liệu liên quan; chạy pytest của US9, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_handler_contract.py`.

## Phase 10: User Story 10 — Nhận việc và thử lại có kiểm soát (P1)

**Goal**: Nhận việc và thử lại có kiểm soát.

**Independent Test**: Mô phỏng không có việc, backlog nhiều batch, lỗi tạm và failed qua restart.

- [ ] T025 [P] [US10] Viết pytest cho acceptance scenarios của US10: Mô phỏng không có việc, backlog nhiều batch, lỗi tạm và failed qua restart. trong `telecom-alert-correlation-n42/tests/test_worker_retry.py`.
- [ ] T026 [US10] Claim batch từ nguồn bền vững và commit receipt gồm batch_id/các locator `(event_id,received_at)`/registry_rule_ids trước đánh giá; xử lý tuần tự trên state tạm rồi commit checkpoint, alert/evidence/history, diagnostic/guard, đúng event locators hoàn tất và xóa receipt trong một giao dịch cho toàn batch; health writer không ghi đè receipt; chỉ swap cache sau commit, rollback/retry toàn batch khi lỗi tạm, fail-stop khi lỗi logic/hết retry trong `telecom-alert-correlation-n42/app/workers/correlation.py`.
- [ ] T027 [US10] Kiểm tra lỗi một candidate rollback toàn batch, retry giữ registry snapshot và event_ids, commit không rõ thành bại phải đọc lại receipt/progress, failed chặn tiến độ qua restart và shutdown không báo hoàn tất dở trong `telecom-alert-correlation-n42/tests/test_worker_retry.py`.

## Phase 11: User Story 11 — Chặn kết thúc khi thiếu quan sát (P1)

**Goal**: Chặn kết thúc khi thiếu quan sát.

**Independent Test**: Giữ log trước deadline chưa chuẩn hóa, clock mâu thuẫn và mất quan sát rồi khôi phục.

- [ ] T028 [P] [US11] Viết pytest cho `N=10:01:03`, `W=3s`, deadline 10:01:00: upstream còn event 10:00:58 chưa commit phải giữ `R<C`; sau commit mới chốt. Kiểm tra `clock_margin_ms=0` đã xác minh và giá trị dương, thiếu/âm/`clock_verified=false`, heartbeat stale hoặc nguồn ngoài phạm vi xác minh, backlog trước cutoff, gap rồi quan sát lại đủ quiet period; event đúng deadline trước timer, late input sau cutoff phải tính bù; engine không đọc raw trong `telecom-alert-correlation-n42/tests/test_coverage.py`.
- [ ] T029 [US11] Chụp `N` và coverage nhất quán theo scope, tính `C=N−3s`; chỉ khi `R≥C`, backlog trước/đúng C bằng không, heartbeat mới, không gap chưa xử lý và upstream có `clock_verified=true` cùng `clock_margin_ms≥0` bao phủ scope thì suy `source_cutoff=C−clock_margin_ms/1000`. Chặn timer với lý do khi không đủ căn cứ, xét hết event trước/đúng deadline rồi mới cho on_time trong `telecom-alert-correlation-n42/app/services/coverage.py`.
- [ ] T030 [US11] Tích hợp US11 với contract và dữ liệu liên quan; chạy pytest của US11, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_coverage.py`.

## Phase 12: User Story 12 — Đổi revision và giới hạn cache an toàn (P1)

**Goal**: Đổi revision và giới hạn cache an toàn.

**Independent Test**: Bật revision mới, cold-load recovered, chạm ngân sách và yêu cầu bổ sung lịch sử.

- [ ] T031 [P] [US12] Viết pytest cho acceptance scenarios của US12: Bật revision mới, cold-load recovered, chạm ngân sách và yêu cầu bổ sung lịch sử. trong `telecom-alert-correlation-n42/tests/test_revision_owner.py`.
- [ ] T032 [US12] Giữ revision cũ cho nhóm mở, chặn mở nhóm mới và cold-load sau eviction trong `telecom-alert-correlation-n42/app/services/revision_owner.py`.
- [ ] T033 [US12] Tích hợp US12 với contract và dữ liệu liên quan; chạy pytest của US12, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_revision_owner.py`.

## Phase 13: User Story 4 — Quản lý tài nguyên theo nhu cầu (P2)

**Goal**: Quản lý tài nguyên theo nhu cầu.

**Independent Test**: Chạy nhóm nóng và nhóm lạnh của nhiều loại rule; đo dữ liệu giữ lại, lỗi quá tải và kết quả sau nạp lại.

- [ ] T034 [P] [US4] Viết pytest cho acceptance scenarios của US4: Chạy nhóm nóng và nhóm lạnh của nhiều loại rule; đo dữ liệu giữ lại, lỗi quá tải và kết quả sau nạp lại. trong `telecom-alert-correlation-n42/tests/test_state_cache.py`.
- [ ] T035 [US4] Nạp state theo nhu cầu và giới hạn bộ nhớ không làm mất checkpoint trong `telecom-alert-correlation-n42/app/services/state_cache.py`.
- [ ] T036 [US4] Phát metric input/s, evaluated/s, candidates/event, nhóm nóng/lạnh, nạp/evict, backlog count/oldest age, lỗi revision, batch duration, RSS/CPU và kích thước checkpoint từ worker/cache/scheduler để bài tải đọc được; đối chiếu với receipt/progress trong `telecom-alert-correlation-n42/app/services/correlation_metrics.py`.

## Phase 14: User Story 8 — Dọn chung theo chính sách từng rule (P2)

**Goal**: Dọn chung theo chính sách từng rule.

**Independent Test**: Cho các handler có chính sách giữ dữ liệu khác nhau; thử hết hạn, checkpoint lỗi, pending và cập nhật trong lúc dọn.

- [ ] T037 [P] [US8] Viết pytest cho acceptance scenarios của US8: Cho các handler có chính sách giữ dữ liệu khác nhau; thử hết hạn, checkpoint lỗi, pending và cập nhật trong lúc dọn. trong `telecom-alert-correlation-n42/tests/test_cleanup_manager.py`.
- [ ] T038 [US8] Prune và eviction theo chính sách handler cùng guard chung trong `telecom-alert-correlation-n42/app/services/cleanup_manager.py`.
- [ ] T039 [US8] Tích hợp US8 với contract và dữ liệu liên quan; chạy pytest của US8, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_cleanup_manager.py`.

## Phase 15: Polish & Cross-Cutting Concerns

- [ ] T040 [P] Tạo bộ dữ liệu/tải theo SC-005 của 002 và SC-006 của 003: 1.000 interface, 900.000 chuyển/giờ, tải đều và dồn, nhiều mức rule ứng viên; đối chiếu số event nhận/xét/hoàn tất và kết quả LinkFlap trong `telecom-alert-correlation-n42/tests/performance/correlation_workload.py`.
- [ ] T041 Đo riêng received→đủ chốt và đủ chốt→hiển thị, p95/p99, backlog, candidate count, CPU/RAM và số kết quả thiếu; so với mục tiêu lab đề xuất mà không gọi là SLA trong `telecom-alert-correlation-n42/tests/performance/test_correlation_load.py`.
- [ ] T042 Ghi máy thử, cấu hình, kích thước dữ liệu, tỷ lệ đủ chốt/hiển thị và kết quả từng mức tải để tái lập phép đo trong `telecom-alert-correlation-n42/tests/performance/README.md`.
- [ ] T043 Chạy toàn bộ pytest, rà soát transaction/rollback và đối chiếu quickstart.md của feature trong `telecom-alert-correlation-n42/tests/`.
- [ ] T044 Ghi kết quả nghiệm thu, giới hạn lab và quyết định chưa chốt vào tài liệu chạy ứng dụng trong `telecom-alert-correlation-n42/README.md`.

## Traceability FR/SC → tasks

| Yêu cầu | Task chính | Điều kiện kiểm chứng |
|---|---|---|
| FR-001–006, FR-028; SC-001 | T004–T006 | Registry từ chối cấu hình/schema/revision sai, không công bố một phần. |
| FR-007–009, FR-031, FR-037; SC-002 | T007–T009 | Mọi revision ứng viên được xét đúng một lần; thiếu field của một rule không loại rule khác. |
| FR-010–011, FR-013, FR-018, FR-029; SC-003 | T010–T012, T025–T027 | Khóa nhóm/revision/scope riêng; một owner cập nhật tuần tự. |
| FR-012, FR-014, FR-043–045, FR-062; SC-012 | T003, T022–T024 | Handler có metadata, năm thao tác, state có phiên bản và không có side effect. |
| FR-015–016, FR-039–042; SC-004, SC-011 | T031–T039 | Cache/prune/eviction riêng; cold-load giữ baseline và checkpoint. |
| FR-017, FR-027, FR-046, FR-061; SC-008 | T016–T018 | Kết luận rule qua nhóm vòng đời; replay không ảnh hưởng live; hiển thị đọc kết quả đã commit. |
| FR-019–024, FR-049–053; SC-007, SC-009, SC-013 | T013–T015, T025–T027 | Receipt bền vững, giao dịch chung toàn batch, retry/rollback và failed qua restart. |
| FR-025, FR-032–038, FR-047–048, FR-058; SC-010, SC-016 | T016, T019–T021, T028–T030, T031–T033 | Reorder/time/late/history có giới hạn; T016 kiểm chứng alert còn mở khi trigger hiện hành về 0, history, hiển thị bằng chứng và rollback nguyên tử. |
| FR-026, FR-030, FR-059; SC-005–006 | T034–T036, T040–T042 | Instrument engine rồi đo input/outcome, ứng viên, backlog, độ trễ và tài nguyên trên tải lab. |
| FR-054–055; SC-014 | T028–T030 | Coverage và gap chặn quiet recovery. |
| FR-056–057, FR-060; SC-015 | T031–T033 | Owner revision cũ, mốc kích hoạt, cold-load recovered. |

Các dải mã ở bảng chỉ là ánh xạ kế hoạch; từng acceptance scenario trong `spec.md` vẫn là tiêu chí đạt. SC-005/006 cần timestamp và health từ contract nhóm giám sát để đo đầu cuối; khi chưa có, báo cáo tách rõ phép đo engine đã thực hiện và phần tích hợp còn chờ.

## Dependencies

- Phase 1 → Phase 2 → từng user story → Polish.
- Thứ tự ưu tiên story: US1 → US2 → US3 → US5 → US6 → US7 → US9 → US10 → US11 → US12 → US4 → US8. Các story có thể triển khai độc lập sau Foundational khi không sửa chung một file.
- Phụ thuộc giữa feature: Nhóm dữ liệu cung cấp schema; nhóm giám sát cung cấp producer/health; feature 001 cung cấp input contract; engine 002 điều phối; LinkFlap 003 dùng engine; nhóm vòng đời áp kết luận. Chốt contract liên nhóm trước tích hợp.
- Bản đầu áp FR-024 theo thiết kế 002 mục 7/13: receipt và giao dịch kết quả cho toàn batch; một candidate lỗi rollback toàn batch, không retry độc lập từng rule. SC-005/006 chỉ đo sau khi các story P1 và harness LinkFlap 003 sẵn sàng; dữ liệu hiển thị/health do nhóm giám sát cung cấp qua contract, không sửa module nhóm giám sát tại đây.

## Parallel execution examples

- US1: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_rule_registry.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/rule_registry.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US2: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_rule_dispatcher.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/rule_dispatcher.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US3: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_group_owner.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/group_owner.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US4: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_state_cache.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/state_cache.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US5: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_worker_restart.py` song song với review contract cho `telecom-alert-correlation-n42/app/workers/correlation.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US6: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_result_committer.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/result_committer.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US7: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_source_scheduler.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/source_scheduler.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US8: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_cleanup_manager.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/cleanup_manager.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US9: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_handler_contract.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/handler_contract.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US10: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_worker_retry.py` song song với review contract cho `telecom-alert-correlation-n42/app/workers/correlation.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US11: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_coverage.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/coverage.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US12: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_revision_owner.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/revision_owner.py`; chỉ tích hợp sau khi task implementation hoàn tất.

## Implementation strategy

- MVP: Phase 1–2 và US1 (Công bố rule có cấu hình kiểm tra được); chạy Independent Test trước khi mở rộng.
- Bổ sung các US P1 còn lại, sau đó P2; chạy kiểm chứng riêng từng story và hồi quy khi tích hợp.
- Giữ các ngưỡng lab, schema và thuật toán đúng tài liệu thiết kế của feature; không coi checklist chất lượng đặc tả là test đã chạy.
