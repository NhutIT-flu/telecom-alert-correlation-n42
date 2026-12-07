# Tasks: Hợp đồng đầu vào module tương quan

**Input**: `specs/001-correlation-input/` (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/`, `quickstart.md`) và `.specify/memory/constitution.md`.

**Đường dẫn**: mọi đường dẫn code dưới đây nằm trong repository ứng dụng `telecom-alert-correlation-n42/` hiện có trong workspace. Xác minh branch, driver DB và các quyết định liên nhóm trước khi chạy task code.

**Kiểm thử**: spec yêu cầu kịch bản Independent Test/Acceptance Scenarios; các task pytest hiện thực các kịch bản đó.

## Phase 1: Setup

**Mục tiêu**: chuẩn bị checkout và môi trường cho feature.

- [ ] T001 Xác minh checkout ứng dụng, Python 3.12/pytest và ghi đường dẫn/branch thực tế theo plan trong `telecom-alert-correlation-n42/pyproject.toml`.
- [ ] T002 Đối chiếu contract/quickstart của feature với code hiện có, ghi các quyết định khác biệt trước khi sửa trong `telecom-alert-correlation-n42/README.md`.

## Phase 2: Foundational

**Mục tiêu**: hoàn tất điều kiện chung chặn các user story.

- [ ] T003 Đối chiếu normalized-event.md với producer nhóm giám sát và handler-worker.md của 002; chốt field/version liên nhóm trong `telecom-alert-correlation-n42/app/models/correlation_event.py`.

## Phase 3: User Story 1 — Rule nhận sự kiện cùng nghĩa (P1)

**Goal**: Rule nhận sự kiện cùng nghĩa.

**Independent Test**: Đối chiếu mẫu Cisco XRv đã gán nhãn tại ranh giới bàn giao. Kiểm chứng tương đương giữa các hãng khi bổ sung adapter và mẫu của hãng tiếp theo.

- [ ] T004 [P] [US1] Viết pytest cho acceptance scenarios của US1: Đối chiếu mẫu Cisco XRv đã gán nhãn tại ranh giới bàn giao, chọn event `success`/`partial` đã commit theo scope/schema, bỏ event pending/failed và không join raw; kiểm chứng tương đương giữa các hãng khi bổ sung adapter trong `telecom-alert-correlation-n42/tests/test_correlation_event_contract.py`.
- [ ] T005 [US1] Tạo projection typed theo event_type, giữ provenance thời gian và không tự suy ra physical trong `telecom-alert-correlation-n42/app/models/correlation_event.py`.
- [ ] T006 [US1] Tích hợp US1 với contract và dữ liệu liên quan; chạy pytest của US1, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_correlation_event_contract.py`.

## Phase 4: User Story 2 — Xét đủ đầu vào theo từng rule (P1)

**Goal**: Xét đủ đầu vào theo từng rule.

**Independent Test**: Cho một event thiếu field LinkFlap qua hai rule có yêu cầu khác nhau.

- [ ] T007 [P] [US2] Viết pytest cho acceptance scenarios của US2: Cho một event thiếu field LinkFlap qua hai rule có yêu cầu khác nhau. trong `telecom-alert-correlation-n42/tests/test_input_disposition.py`.
- [ ] T008 [US2] Xét eligible/missing/out_of_scope theo từng rule; thiếu field LinkFlap không loại rule khác trong `telecom-alert-correlation-n42/app/services/input_disposition.py`.
- [ ] T009 [US2] Tích hợp US2 với contract và dữ liệu liên quan; chạy pytest của US2, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_input_disposition.py`.

## Phase 5: User Story 3 — Không kết thúc sai khi thiếu căn cứ (P1)

**Goal**: Không kết thúc sai khi thiếu căn cứ.

**Independent Test**: Thử log chưa chốt, sai thời gian và thiếu khóa nhóm trước deadline.

- [ ] T010 [P] [US3] Viết pytest cho acceptance scenarios của US3: Thử log chưa chốt, sai thời gian và thiếu khóa nhóm trước deadline. trong `telecom-alert-correlation-n42/tests/test_input_guard.py`.
- [ ] T011 [US3] Tính phạm vi guard hẹp nhất có căn cứ theo group/device/source/scope từ event; trước timer xét guard mở, event backlog và coverage/backlog do nhóm tiếp nhận/chuẩn hóa công bố, chặn khi upstream chưa chứng minh an toàn trong `telecom-alert-correlation-n42/app/services/input_guard.py`.
- [ ] T012 [US3] Ghi diagnostic/guard theo event/rule vào `events.correlation_details` có schema version và causal_event_id; receipt batch chưa commit nằm ở `pipeline_runtime_status.details.inflight`; 002 commit guard cùng disposition/checkpoint/kết quả và đúng event_ids hoàn tất trong một giao dịch toàn batch, giữ guard mở sau processed/restart trong `telecom-alert-correlation-n42/app/store/correlation_receipts.py`.
- [ ] T013 [US3] Kiểm thử restart trước commit, sau commit, event đã processed nhưng guard còn mở, upstream báo backlog/coverage không an toàn và timer sau deadline; không kết luận quiet khi guard liên quan hoặc coverage chưa an toàn trong `telecom-alert-correlation-n42/tests/test_input_guard.py`.
- [ ] T014 [US3] Ghi hợp đồng lưu/truy vấn guard theo group/device/source/scope trên `events.correlation_details`, tín hiệu `safe_received_through`/backlog/gap upstream đủ bao quát lượt nhận chưa thành event và receipt batch trên `pipeline_runtime_status.details.inflight`; ghi điểm contract/schema/index cần nhóm sở hữu đối chiếu, không truy vấn `raw_syslogs` từ rule trong `telecom-alert-correlation-n42/docs/correlation-input-storage-contract.md`.

## Phase 6: User Story 4 — Truy vết kết quả bàn giao (P2)

**Goal**: Truy vết kết quả bàn giao.

**Independent Test**: So khớp ID, lý do và tiến độ trước/sau worker restart.

- [ ] T015 [P] [US4] Viết pytest cho acceptance scenarios của US4: So khớp ID, lý do và tiến độ trước/sau worker restart. trong `telecom-alert-correlation-n42/tests/test_correlation_receipts.py`.
- [ ] T016 [US4] Ghi mã lý do ổn định theo event/rule; trong giao dịch kết quả toàn batch của 002 chỉ đánh dấu processed cho đúng event_ids có mọi candidate disposition cuối và diagnostic/guard/checkpoint/kết quả đã commit, không xóa guard còn mở trong `telecom-alert-correlation-n42/app/store/correlation_receipts.py`.
- [ ] T017 [US4] Thống kê riêng số event_id duy nhất theo trạng thái bàn giao, số disposition theo rule/kết quả/mã lý do, guard mở, tuổi guard và tuổi pending từ `events.correlation_details` cùng receipt/health bền vững; không đếm một event nhiều lần khi có nhiều rule và phân biệt NOT_APPLICABLE với chưa xét trong `telecom-alert-correlation-n42/app/services/input_metrics.py`.
- [ ] T018 [US4] Kiểm thử event qua nhiều rule, event không khớp, event chưa chốt, guard mở, restart và retry cùng event_id; xác nhận event count duy nhất, disposition count theo rule và tuổi tồn đọng đúng trong `telecom-alert-correlation-n42/tests/test_input_metrics.py`.

## Phase 7: Polish & Cross-Cutting Concerns

- [ ] T019 Đo query guard theo group/device/source/scope và metric trên tải prototype; ghi chi phí/index, đề xuất migration riêng để nhóm dữ liệu duyệt nếu JSONB không đạt tải trong `telecom-alert-correlation-n42/tests/performance/test_guard_lookup.py`.
- [ ] T020 Chạy toàn bộ pytest và đối chiếu các ca trong quickstart.md của feature 001, gồm restart trước/sau commit và coverage upstream chưa an toàn trong `telecom-alert-correlation-n42/tests/`.
- [ ] T021 Ghi kết quả nghiệm thu, giới hạn lab và quyết định chưa chốt vào tài liệu chạy ứng dụng trong `telecom-alert-correlation-n42/README.md`.

## Traceability FR/SC → tasks

| Yêu cầu | Task chính | Điều kiện kiểm chứng |
|---|---|---|
| FR-001–006, FR-017; SC-001, SC-008 | T003–T006 | Projection typed đúng event_type/layer/time provenance; không suy giá trị thiếu. |
| FR-007–008, FR-016; SC-002–003 | T007–T009 | Disposition từng rule và scope riêng; không tạo nhóm NULL/alias giả. |
| FR-009–012, FR-014, FR-019; SC-004, SC-009 | T010–T014 | Guard theo căn cứ event và tín hiệu coverage/backlog upstream; timer chặn khi thiếu an toàn. |
| FR-013, FR-015; SC-005, SC-007 | T012–T016, T018 | Mã lý do, receipt và guard commit nhất quán; restart/retry không nhân đôi. |
| FR-018; SC-006 | T017–T019, 002 T041, 003 T019 | Đếm event duy nhất và disposition theo rule, guard/tuổi tồn đọng; đo truy vấn và độ trễ trên tải LinkFlap. |

Các dải mã chỉ định nơi triển khai/kiểm chứng; acceptance scenarios trong `spec.md` vẫn là tiêu chí đạt. T014 là bước đối chiếu với nhóm sở hữu schema dữ liệu; task này không tự thêm bảng. Phép đo nhận→hiển thị của SC-006 phụ thuộc timestamp từ nhóm giám sát và harness 002/003.

## Dependencies

- Phase 1 → Phase 2 → từng user story → Polish.
- Thứ tự ưu tiên story: US1 → US2 → US3 → US4. Các story có thể triển khai độc lập sau Foundational khi không sửa chung một file.
- Phụ thuộc giữa feature: Nhóm dữ liệu cung cấp schema; nhóm giám sát cung cấp producer/health; feature 001 cung cấp input contract; engine 002 điều phối; LinkFlap 003 dùng engine; nhóm vòng đời áp kết luận. Chốt contract liên nhóm trước tích hợp.
- T012–T014 dùng schema nhóm dữ liệu đã được nhóm sở hữu xác nhận; `rule_group_states` không chứa guard khi thiếu khóa nhóm. 002 sở hữu transaction/worker và gọi guard trước timer; nhóm giám sát sở hữu producer/health/raw. Không tự sửa schema hoặc module của nhóm khác từ feature 001.

## Parallel execution examples

- US1: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_correlation_event_contract.py` song song với review contract cho `telecom-alert-correlation-n42/app/models/correlation_event.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US2: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_input_disposition.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/input_disposition.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US3: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_input_guard.py` song song với review contract cho `telecom-alert-correlation-n42/app/services/input_guard.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US4: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_correlation_receipts.py` song song với review contract cho `telecom-alert-correlation-n42/app/store/correlation_receipts.py`; chỉ tích hợp sau khi task implementation hoàn tất.

## Implementation strategy

- MVP: Phase 1–2 và US1 (Rule nhận sự kiện cùng nghĩa); chạy Independent Test trước khi mở rộng.
- Bổ sung các US P1 còn lại, sau đó P2; chạy kiểm chứng riêng từng story và hồi quy khi tích hợp.
- Giữ các ngưỡng lab, schema và thuật toán đúng tài liệu thiết kế của feature; không coi checklist chất lượng đặc tả là test đã chạy.
