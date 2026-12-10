# Tasks: Rule LinkFlap

**Input**: `specs/003-link-flap/` (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/`, `quickstart.md`) và `.specify/memory/constitution.md`.

**Đường dẫn**: mọi đường dẫn code dưới đây nằm trong repository ứng dụng `telecom-alert-correlation-n42/` hiện có trong workspace. Xác minh branch, driver DB và các quyết định liên nhóm trước khi chạy task code.

**Kiểm thử**: spec yêu cầu kịch bản Independent Test/Acceptance Scenarios; các task pytest hiện thực các kịch bản đó.

## Phase 1: Setup

**Mục tiêu**: chuẩn bị checkout và môi trường cho feature.

- [ ] T001 Xác minh checkout ứng dụng, Python 3.12/pytest và ghi đường dẫn/branch thực tế theo plan trong `telecom-alert-correlation-n42/pyproject.toml`.
- [ ] T002 Đối chiếu contract/quickstart của feature với code hiện có, ghi các quyết định khác biệt trước khi sửa trong `telecom-alert-correlation-n42/README.md`.

## Phase 2: Foundational

**Mục tiêu**: hoàn tất điều kiện chung chặn các user story.

- [ ] T003 Định nghĩa revision LinkFlap theo link-flap.md; giữ disabled đến khi registry 002 kiểm tra thành công trong `telecom-alert-correlation-n42/app/services/rules.yaml`.

## Phase 3: User Story 1 — Phát hiện đúng interface đang flap (P1)

**Goal**: Phát hiện đúng interface đang flap.

**Independent Test**: Đưa các chuỗi xen kẽ cho A/Gi0/0, A/Gi0/1 và B/Gi0/0; đối chiếu định danh, thời điểm đạt ngưỡng và bằng chứng.

- [ ] T004 [P] [US1] Viết pytest cho acceptance scenarios của US1: Đưa các chuỗi xen kẽ cho A/Gi0/0, A/Gi0/1 và B/Gi0/0; đối chiếu định danh, thời điểm đạt ngưỡng và bằng chứng. trong `telecom-alert-correlation-n42/tests/test_link_flap_detection.py`.
- [ ] T005 [US1] Đếm chuyển UP/DOWN theo thiết bị/interface/layer vật lý và ngưỡng cửa sổ cấu hình trong `telecom-alert-correlation-n42/app/handlers/link_flap.py`.
- [ ] T006 [US1] Tích hợp US1 với contract và dữ liệu liên quan; chạy pytest của US1, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_link_flap_detection.py`.

## Phase 4: User Story 2 — Giữ kết quả đúng khi log đến trễ (P1)

**Goal**: Giữ kết quả đúng khi log đến trễ.

**Independent Test**: Hoán vị thứ tự nhận trong và ngoài khoảng chờ 3 giây; thử chèn giữa chuỗi, thay baseline và cần thêm lịch sử.

- [ ] T007 [P] [US2] Viết pytest cho acceptance scenarios của US2: Hoán vị thứ tự nhận trong và ngoài khoảng chờ 3 giây; thử chèn giữa chuỗi, thay baseline và cần thêm lịch sử. Thử ACTIVATE cũ mất đủ 5 chuyển sau tính bù: giữ episode/alert ID, trả trigger đổi hiệu lực và cờ review, không tự RECOVER/CLOSE; tính bù sau đủ 5 chuyển hợp lệ mới đề nghị gỡ cờ trong `telecom-alert-correlation-n42/tests/test_link_flap_late.py`.
- [ ] T008 [US2] Tính bù log trễ với baseline/lookback và audit kết quả thay đổi trong `telecom-alert-correlation-n42/app/handlers/link_flap.py`.
- [ ] T009 [US2] Tích hợp US2 với contract và dữ liệu liên quan; chạy pytest của US2, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_link_flap_late.py`.

## Phase 5: User Story 3 — Kết thúc điều kiện flap với trạng thái cuối rõ ràng (P1)

**Goal**: Kết thúc điều kiện flap với trạng thái cuối rõ ràng.

**Independent Test**: Mở cảnh báo rồi để yên 60 giây với mỗi trạng thái cuối, thêm log đúng hạn và mô phỏng pipeline không an toàn.

- [ ] T010 [P] [US3] Viết pytest cho acceptance scenarios của US3: Mở cảnh báo rồi để yên 60 giây với mỗi trạng thái cuối, thêm log đúng hạn và mô phỏng pipeline không an toàn. trong `telecom-alert-correlation-n42/tests/test_link_flap_recovery.py`.
- [ ] T011 [US3] Kết thúc bằng deadline có coverage và trả end_state UP/DOWN rõ ràng trong `telecom-alert-correlation-n42/app/handlers/link_flap.py`.
- [ ] T012 [US3] Tích hợp US3 với contract và dữ liệu liên quan; chạy pytest của US3, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_link_flap_recovery.py`.

## Phase 6: User Story 5 — Tiếp tục đúng khi nguồn gián đoạn hoặc state lạnh (P1)

**Goal**: Tiếp tục đúng khi nguồn gián đoạn hoặc state lạnh.

**Independent Test**: Cho gap 30–100, cold-load recovered và kích hoạt revision mới khi alert cũ chưa đóng.

- [ ] T013 [P] [US5] Viết pytest cho acceptance scenarios của US5: Cho gap 30–100, cold-load recovered và kích hoạt revision mới khi alert cũ chưa đóng. trong `telecom-alert-correlation-n42/tests/test_link_flap_restart.py`.
- [ ] T014 [US5] Giữ kết luận khi mất quan sát, cold-load state và tiếp tục deadline đúng trong `telecom-alert-correlation-n42/app/handlers/link_flap.py`.
- [ ] T015 [US5] Tích hợp US5 với contract và dữ liệu liên quan; chạy pytest của US5, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_link_flap_restart.py`.

## Phase 7: User Story 4 — Thu hồi cửa sổ nhàn rỗi và tiếp tục đúng (P2)

**Goal**: Thu hồi cửa sổ nhàn rỗi và tiếp tục đúng.

**Independent Test**: Có ba chuyển tại 5,10,20 rồi im lặng; dọn, nạp lại với UP tại 90, thử lỗi lưu và gián đoạn sau chuyển thứ tư.

- [ ] T016 [P] [US4] Viết pytest cho acceptance scenarios của US4: Có ba chuyển tại 5,10,20 rồi im lặng; dọn, nạp lại với UP tại 90, thử lỗi lưu và gián đoạn sau chuyển thứ tư. trong `telecom-alert-correlation-n42/tests/test_link_flap_cleanup.py`.
- [ ] T017 [US4] Prune cửa sổ và cho phép eviction an toàn khi state còn khôi phục được trong `telecom-alert-correlation-n42/app/handlers/link_flap.py`.
- [ ] T018 [US4] Tích hợp US4 với contract và dữ liệu liên quan; chạy pytest của US4, sửa sai khác trong `telecom-alert-correlation-n42/tests/test_link_flap_cleanup.py`.

## Phase 8: Polish & Cross-Cutting Concerns

- [ ] T019 Dùng harness T040–T041 của 002 với workload LinkFlap 1.000 interface UP 5 giây/DOWN 3 giây: đối chiếu 900.000 chuyển/giờ và bằng chứng/kết quả; đo tải đều/dồn, tối đa 5.000 mốc ngưỡng, riêng toàn state/lưu trữ, received→đủ chốt và đủ chốt→hiển thị với p95/p99; ghi rõ phần chưa đo được nếu contract nhóm giám sát chưa có timestamp trong `telecom-alert-correlation-n42/tests/performance/test_link_flap_load.py`.
- [ ] T020 Chạy toàn bộ pytest, đối chiếu LF21–LF26 và quickstart.md của feature trong `telecom-alert-correlation-n42/tests/`.
- [ ] T021 Ghi kết quả nghiệm thu, giới hạn lab và quyết định chưa chốt vào tài liệu chạy ứng dụng trong `telecom-alert-correlation-n42/README.md`.

## Traceability FR/SC → tasks

| Yêu cầu | Task chính | Điều kiện kiểm chứng |
|---|---|---|
| FR-001–008, FR-027–029; SC-001–002 | T003–T006 | Projection 001, nhóm/lớp đúng, baseline/quan sát lặp và ngưỡng 5 chuyển trong (T-60,T]. |
| FR-009–013, FR-019–021, FR-031; SC-003 | T007–T009 | Reorder do 002 áp một lần; tính bù theo baseline/history, giữ closed bất biến. |
| FR-014–018, FR-030; SC-004 | T010–T015 | Deadline đủ coverage, UP/DOWN rõ, gap không tính vào quiet; không ACK/CLOSE. |
| FR-022–026, FR-032; SC-005, SC-009 | T013–T018, T020 | Prune/eviction/cold-load giữ episode, owner revision và bằng chứng. |
| SC-006–008 | T019–T021 | Đối chiếu 900.000 chuyển/giờ, hai kiểu tải, hai đoạn độ trễ và ngân sách bộ nhớ. |

Các dải mã chỉ định nơi triển khai/kiểm chứng; acceptance scenarios trong `spec.md` vẫn là tiêu chí đạt. T019 dùng engine/harness 002; dữ liệu hiển thị để đo đầu cuối do contract nhóm giám sát cung cấp.

## Dependencies

- Phase 1 → Phase 2 → từng user story → Polish.
- Thứ tự ưu tiên story: US1 → US2 → US3 → US5 → US4. Các story có thể triển khai độc lập sau Foundational khi không sửa chung một file.
- Phụ thuộc giữa feature: Nhóm dữ liệu cung cấp schema; nhóm giám sát cung cấp producer/health; feature 001 cung cấp input contract; engine 002 điều phối; LinkFlap 003 dùng engine; nhóm vòng đời áp kết luận. Chốt contract liên nhóm trước tích hợp.
- T019 dùng harness của 002 sau khi worker, scheduler và LinkFlap hoàn tất; timestamp hiển thị do contract nhóm giám sát cung cấp để đo đoạn đủ chốt→hiển thị, không chỉnh frontend trong phạm vi LinkFlap.

## Parallel execution examples

- US1: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_link_flap_detection.py` song song với review contract cho `telecom-alert-correlation-n42/app/handlers/link_flap.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US2: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_link_flap_late.py` song song với review contract cho `telecom-alert-correlation-n42/app/handlers/link_flap.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US3: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_link_flap_recovery.py` song song với review contract cho `telecom-alert-correlation-n42/app/handlers/link_flap.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US4: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_link_flap_cleanup.py` song song với review contract cho `telecom-alert-correlation-n42/app/handlers/link_flap.py`; chỉ tích hợp sau khi task implementation hoàn tất.
- US5: chuẩn bị fixture/pytest trong `telecom-alert-correlation-n42/tests/test_link_flap_restart.py` song song với review contract cho `telecom-alert-correlation-n42/app/handlers/link_flap.py`; chỉ tích hợp sau khi task implementation hoàn tất.

## Implementation strategy

- MVP: Phase 1–2 và US1 (Phát hiện đúng interface đang flap); chạy Independent Test trước khi mở rộng.
- Bổ sung các US P1 còn lại, sau đó P2; chạy kiểm chứng riêng từng story và hồi quy khi tích hợp.
- Giữ các ngưỡng lab, schema và thuật toán đúng tài liệu thiết kế của feature; không coi checklist chất lượng đặc tả là test đã chạy.
