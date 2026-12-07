# Tasks: BGP Peer Down kéo dài

**Input**: [spec.md](spec.md), [plan.md](plan.md), [research.md](research.md), [data-model.md](data-model.md), [handler contract](contracts/bgp-peer-down.md), [quickstart B01–B30](quickstart.md) và constitution hiện hành.

**Prerequisites**: N42-65; contract đầu vào001, engine002 và Lifecycle/storage chung. Các file code dưới đây nằm trong repository ứng dụng `telecom-alert-correlation-n42/`; thư mục specs nằm ngoài repository đó. Mọi file ghi dự kiến chưa tồn tại phải được tạo đúng module/owner, không xem là implementation đã có.

**Tests**: Bắt buộc theo spec FR-017 và SC-001–006. Viết ca có input/expected rõ, xác nhận lỗi đúng hành vi trước khi triển khai rồi chạy lại. Kiểm thử typed input không thay nghiệm thu raw Cisco toàn luồng. Không đánh dấu task hoàn tất bằng kiểm tra tài liệu.

## Format: `[ID] [P?] [Story] Description`

`[P]` chỉ những task khác file có thể làm song song sau khi các phụ thuộc đã hoàn tất. Các task sửa cùng handler/engine/store phải chạy tuần tự. Nhãn `[USn]` gắn story của spec; Setup/Foundational/Polish không có nhãn story.

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Chốt checkout, scope và môi trường trước sửa code.

- [ ] T001 Kiểm tra branch/status repository ứng dụng, bảo toàn thay đổi chưa commit; chuẩn bị checkout N42-65 từ nhánh đích đã cập nhật theo quy trình, ghi branch/commit/Python3.12 vào `telecom-alert-correlation-n42/docs/N42-65_EXECUTION.md`; không triển khai BGP trên nhánh N42-33 đang có thay đổi của người khác.
- [ ] T002 Đồng bộ KB-05 và TC-COR-009 từ 3 DOWN/5 phút sang Cisco hold30/Major, gap cần DOWN mới, mọi reason cùng chính sách; cập nhật `telecom-alert-correlation-n42/docs/scenarios/KB-05-bgp-neighbor-down.md`, `telecom-alert-correlation-n42/docs/TEST_CASE_SPECIFICATION.md`, `telecom-alert-correlation-n42/docs/REQUIREMENTS_TRACEABILITY_MATRIX.md`; ghi liên kết/điều kiện xác nhận N42-65/N42-62 và owner BE2/BE3/QA trong `telecom-alert-correlation-n42/docs/N42-65_EXECUTION.md`, chỉ ghi kết quả Jira nếu thực sự có quyền cập nhật và được thực hiện.
- [ ] T003 Kiểm kê dependency/module thực tế so với plan, ghi lệnh môi trường và chiến lược DB lab/replay trong `telecom-alert-correlation-n42/docs/N42-65_EXECUTION.md`; dùng dependencies của `telecom-alert-correlation-n42/requirements.txt` và driver/repository chung002, không thêm worker/DB driver/BGP database riêng hoặc kết nối thiết bị production.

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Bàn giao engine, event và DB đủ điều kiện cho mọi story.

- [ ] T004 Đối chiếu và xác nhận bàn giao các phần002 registry/dispatcher, worker, event-time scheduler, history, atomic result committer và Lifecycle actor/CLOSE; ghi capability thực có, test evidence và dependency còn thiếu vào `telecom-alert-correlation-n42/docs/N42-65_DEPENDENCIES.md`; nếu thiếu thì chặn story tích hợp và hoàn tất task tương ứng của002 thay vì viết bản riêng trong004. Gate này chỉ yêu cầu core002 có sẵn; extension coverage ACTIVATE được hoàn tất trong Foundation ngay sau task này, không chờ US3.
- [ ] T005 Viết và chạy test guard ACTIVATE/RECOVER ở `telecom-alert-correlation-n42/tests/test_timer_guard_activation.py`, rồi mở rộng context/guard tại các module chung `telecom-alert-correlation-n42/app/services/coverage.py` và `telecom-alert-correlation-n42/app/services/input_guard.py` với owner001/002: guard cho time-based ACTIVATE lẫn RECOVER, cung cấp gap refs/epoch/safe_since/clock/frontier và xét trước event/timer sau khi source safe; không giả healthy thành coverage hoặc phát syslog health giả, không release guard chỉ vì processed/thời gian qua.
- [ ] T006 Thu corpus Cisco IOS XRv lab sạch và lập `telecom-alert-correlation-n42/tests/fixtures/bgp/manifest.json`, `telecom-alert-correlation-n42/tests/fixtures/bgp/cisco_xrv.jsonl`, `telecom-alert-correlation-n42/tests/fixtures/bgp/expected.json`; ghi image/OS version thực tế, timezone/year/clock policy, inventory/instance, logging config, hash và nhãn DOWN/Up/notification-only/topology/partial; không bịa phiên bản hoặc dùng mẫu Juniper làm bằng chứng Cisco.
- [ ] T007 Viết kiểm thử schema/adapter dựa corpus ở `telecom-alert-correlation-n42/tests/test_bgp_input_contract.py`: giữ envelope001; trích đúng identity/time/state/reason, giữ unknown/partial và provenance. Kiểm tra `routing_instance` "String không rỗng, tối đa255 ký tự", `session_state` "DOWN hoặc ESTABLISHED", peer_as "Integer1–4294967295 tùy chọn, không nhận bool", IP canonical; thiếu lý do không loại DOWN, chưa xác minh default instance không tự điền. Test diagnostic linked/unlinked, link mơ hồ/khác scope/target chưa commit, reason-only không tăng số DOWN/đợt và không sửa event đã commit.
- [ ] T008 Triển khai adapter profile Cisco BGP trong `telecom-alert-correlation-n42/app/services/cisco_bgp_adapter.py` và tích hợp dispatch ở `telecom-alert-correlation-n42/app/services/parser.py` với BE2; chỉ ánh xạ session-level DOWN/Up có chứng cứ, giữ old/raw reason, phân loại administrative_shutdown/user_reset/hold_timer_expired/unknown. Idle/Connect/Active/OpenSent/OpenConfirm, topology removed và reason-only không tự tạo DOWN; không sửa DTO AlertEvent để lách schema hoặc sửa event đã commit. Xuất observation hoặc bgp_session_diagnostic theo schema001; diagnostic chỉ liên kết duy nhất bằng token/sequence nhân quả đã xác minh và cùng identity/scope, không ghép theo peer/time đơn thuần; thiếu link giữ unlinked. Chạy T007 và ghi profile hỗ trợ.
- [ ] T009 Tích hợp adapter với producer/typed projection qua module chung `telecom-alert-correlation-n42/app/store/normalized_event_publisher.py` và `telecom-alert-correlation-n42/app/models/normalized_event.py`: raw-first, events.attributes→fields, normalization_schema_version/parser_revision, nguồn parsed/inferred verified, scope được cấp đúng và locator `(event_id,received_at)`; phối hợp BE2, tái dùng publisher hiện hữu nếu đã bàn giao và ghi mapping file trong dependency record. Kiểm tra nhiều raw xác nhận trùng chỉ tạo một event; không enrich muộn bằng cách sửa sự kiện đã commit.
- [ ] T010 Xác nhận schema trên DB lab mới tạo bằng `telecom-alert-correlation-n42/docker/init-db.sql` và quyền/writer hai trạng thái đúng theo Lifecycle. Kiểm thử raw→event đã commit và bằng chứng FK locator trong `telecom-alert-correlation-n42/tests/test_bgp_input_persistence.py`. Lưu kết quả/gate T004–T010 vào `telecom-alert-correlation-n42/docs/N42-65_DEPENDENCIES.md`.

**Checkpoint**: Chỉ chuyển sang triển khai story khi Foundation đã có evidence. Có thể soạn unit fixture trong lúc chờ, nhưng chưa gọi là nghiệm thu feature.

## Phase 3: User Story 1 - Lọc gián đoạn thoáng qua (Priority: P1)

**Goal**: Một DOWN bắt đầu chờ; chỉ phát sinh Major sau30 giây an toàn, không đếm số báo cáo.

**Independent Test**: B01–B07; DOWN0 với Established29/30 không alert, Established31 giữ ACTIVATE30 rồi RECOVER31; DOWN0/10/20 giữ hạn30; mọi reason cùng kết quả.

### Tests for User Story 1

- [ ] T011 [P] [US1] Viết kiểm thử metadata/config trong `telecom-alert-correlation-n42/tests/test_bgp_rule_config.py`: `rule_key=bgp_peer_down`, handler_revision/version1, subscription/group/recovery đúng, `enabled=false`, alert_severity3/Major; "hold_down_seconds là integer1–86400; revision đầu chọn30", từ chối boolean/field lạ/enum sai hoặc bật khi profile/handler chưa đạt gate.
- [ ] T012 [P] [US1] Viết test state/deadline B01–B07 trong `telecom-alert-correlation-n42/tests/test_bgp_peer_down.py`, đủ biên29/30/31, một DOWN không cần baseline, DOWN lặp không dời hạn, reason-only không sinh đợt, timer lặp và input sâu không bị mutation. Cả bốn nhóm reason cho cùng kết quả Major.

### Implementation for User Story 1

- [ ] T013 [US1] Tạo schema cấu hình/state BGP tại `telecom-alert-correlation-n42/app/models/bgp_rule.py` và thêm union trong `telecom-alert-correlation-n42/app/models/rule_config.py`: bám nguyên constraints T011, phase "UNKNOWN / ESTABLISHED / WAITING / UNCERTAIN / ACTIVE", candidate "NULL hoặc started_at, start_locator, deadline, coverage_epoch, down_report_count", timestamp UTC, locator đủ hai phần. `next_check_at` phải bằng deadline khi WAITING và NULL ở phase khác; không lưu ACK/CLOSE như nguồn chuẩn. Restore lỗi không được khởi tạo rỗng.
- [ ] T014 [US1] Triển khai initial_state/evaluate/on_time thuần trong `telecom-alert-correlation-n42/app/handlers/bgp_peer_down.py`: dùng5 thao tác002, DOWN đầu→WAITING, DOWN lặp→bổ sung không reset, Established trước/đúng hạn hủy, timer đủ chốt→ACTIVATE effective_at=deadline; outcomes bgp_down_persistent/bgp_session_established, không IO hoặc timer riêng.
- [ ] T015 [US1] Đăng ký metadata/schema BGP qua registry chung `telecom-alert-correlation-n42/app/services/rule_registry.py` và thêm draft disabled tại `telecom-alert-correlation-n42/app/services/rules.yaml`; giữ một snapshot nguồn cấu hình bất biến, không thay mẫu BGP Flapping thành rule mới hoặc bật profile chưa kiểm chứng. Hợp tác owner002 cho phần registry còn thiếu ở T004.
- [ ] T016 [US1] Tích hợp handler với scheduler chung tại `telecom-alert-correlation-n42/app/services/source_scheduler.py` để timer d<t trước event t, d==t xét mọi event trước timer, reorder3 chỉ một lần; kiểm tra B05 giữ cả ACTIVATE30 và RECOVER31 khi backlog chứ không chỉ snapshot cuối, không tạo syslog giả cho timer.
- [ ] T017 [US1] Chạy T011–T016 và bộ Cisco raw B01–B07 qua parser→events→worker trong `telecom-alert-correlation-n42/tests/test_bgp_peer_down_integration.py`; đối chiếu Major numeric3, deadline/effective/recorded, append evidence và số đợt. Nếu backend002 chưa thực sự chạy thì ghi BLOCKED, không thay toàn luồng bằng mock để báo đạt.

**Checkpoint**: US1 chứng minh bộ lọc thời gian. Rule vẫn disabled để tiếp tục hoàn thiện safety stories.

## Phase 4: User Story 2 - Hồi phục và tái phát giữ quyền xử lý (Priority: P1)

**Goal**: Giữ ACK/ID đúng trước/sau CLOSE, chỉ recovered hiện hành mới đóng.

**Independent Test**: B08–B12; recovery không tự ACK/CLOSE, đợt mới dưới hạn không reactivation, đủ hạn cùng ID trước CLOSE và ID mới sau CLOSE.

### Tests for User Story 2

- [ ] T018 [P] [US2] Viết test Lifecycle B08–B12 trong `telecom-alert-correlation-n42/tests/test_bgp_peer_down_lifecycle.py`: ACK+RECOVER đồng thời, CLOSE active, client giả recovered, UI recovered cũ sau tái phát, actor thiếu quyền, CLOSE/ACTIVATE hai thứ tự commit và retry closed không thêm history; áp FR-063/C13 của002.
- [ ] T019 [P] [US2] Viết test vai evidence/counters trong `telecom-alert-correlation-n42/tests/test_bgp_evidence.py`: trigger/supporting_down/recovery theo locator, down_report_count tách qualified_episode_count và event_count; Established không tăng số DOWN, append không tăng số đợt, cảnh báo gom nhiều đợt trước CLOSE. event_count là tổng locator lịch sử≥1 không giảm khi invalidate; current_evidence_count/current_trigger_count nguyên≥0 có thể0. Diagnostic supporting_reason không đổi down/episode count hoặc tái kích hoạt recovered.

### Implementation for User Story 2

- [ ] T020 [US2] Hoàn thiện recovery/tái phát tại `telecom-alert-correlation-n42/app/handlers/bgp_peer_down.py`: ACTIVE+Established→RECOVER, giữ quyền Lifecycle; DOWN sau recovery chờ30 mới ACTIVATE, DOWN khi active chỉ append evidence. Diagnostic linked chỉ append supporting_reason vào đúng episode; NONE/evidence_ids cho recovered chưa closed không làm ACTIVATE, unlinked không tạo group, closed chỉ diagnostic ngoài snapshot. Không tự hồi phục từ im lặng/gap/prune hoặc tự đọc workflow từ checkpoint.
- [ ] T021 [US2] Tích hợp facts BGP vào writer chung `telecom-alert-correlation-n42/app/services/result_committer.py`: kiểm tra owner/snapshot DB và serialize bằng khóa/version cùng đường CLOSE; lưu evidence từng event/đợt, history effective/recorded và counters có schema trong snapshot chung, đủ locator, commit cùng checkpoint/progress. Candidate trước kích hoạt phải nạp đủ evidence có giới hạn, không cắt bằng chứng để tạo kết quả chưa đủ.
- [ ] T022 [US2] Chạy T018–T021 trên PostgreSQL lab và bổ sung raw→alert B08–B12 vào `telecom-alert-correlation-n42/tests/test_bgp_peer_down_integration.py`; đối chiếu CLOSE do actor hợp lệ chỉ khi recovered đã commit, giữ ACK khi tái phát và closed bất biến; lưu evidence thực vào `telecom-alert-correlation-n42/docs/evidence/N42-65/lifecycle.md`.

## Phase 5: User Story 3 - Phân biệt mất quan sát với gián đoạn (Priority: P1)

**Goal**: Không kích hoạt bằng DOWN cũ xuyên gap hoặc khi dữ liệu chưa chốt.

**Independent Test**: B13–B18/B28; DOWN0 gap10–40 không alert30/70, DOWN mới50 hạn80, event nguồn nằm trong gap dù đến sau không đủ; active giữ ACK/ID qua gap.

### Tests for User Story 3

- [ ] T023 [P] [US3] Viết test gap/backlog/health epoch B13–B16/B18/B28 trong `telecom-alert-correlation-n42/tests/test_bgp_coverage.py`: stale chỉ trì hoãn, gap không dựng được hủy candidate deadline, DOWN mới theo event_time sau safe_since lập hạn mới, gap dựng đủ xét lại hạn gốc, alert active không tự recover.
- [ ] T024 [P] [US3] Viết test eligibility/ordering B17/B23 trong `telecom-alert-correlation-n42/tests/test_bgp_disposition.py`: thiếu time/identity, source inferred chưa verified, nhiều trạng thái cùng timestamp thiếu sequence, nhóm/device/source/scope guard hẹp nhất; không dùng UUID/receive order để chọn trạng thái.

### Implementation for User Story 3

- [ ] T025 [US3] Triển khai WAITING→UNCERTAIN có deadline NULL và fresh-DOWN tại `telecom-alert-correlation-n42/app/handlers/bgp_peer_down.py`; kiểm tra epoch trước evaluate/on_time, DOWN trước/trong gap không lập hạn mới, Established sau gap kết thúc candidate cũ, active giữ tín hiệu/ACK/ID. Lưu thay đổi context/deadline và diagnostic qua checkpoint chung, không chỉ RAM.
- [ ] T026 [US3] Chạy T023–T025 và thêm raw/coverage B13–B18/B28 vào `telecom-alert-correlation-n42/tests/test_bgp_peer_down_integration.py`, kiểm tra guard bền vững sau restart và pipeline chờ parse không bị xem là im lặng an toàn; lưu expected/actual trong `telecom-alert-correlation-n42/docs/evidence/N42-65/coverage.md`.

## Phase 6: User Story 4 - Log trễ, retry và khôi phục có thể giải thích (Priority: P2)

**Goal**: Hiệu chỉnh bounded có audit, không nhân đôi hoặc sửa closed; giữ đúng revision khi candidate/alert sống.

**Independent Test**: B19–B22/B24–B27, gồm mất trigger cũ, nhiều facts backlog, restart trước/sau commit, cold-load và thay revision khi WAITING.

### Tests for User Story 4

- [ ] T027 [P] [US4] Viết test B19–B21/B24 trong `telecom-alert-correlation-n42/tests/test_bgp_peer_down_history.py`: late Established20 vô hiệu activation30, review có đủ bằng chứng tích cực được hệ thống resolve tại frontier F≥30 rồi recovered/CLOSE hợp lệ; incomplete/ambiguity/DOWN mới hơn giữ review và chặn CLOSE; retry resolution không trùng history; baseline cũ có thể đổi facts, DOWN20 không tái phát sau recovery40, thiếu context/closed conflict; test request không tiến triển, giới hạn3 vòng/20.000 observations/query2s theo002 và không apply state tạm.
- [ ] T028 [P] [US4] Viết test PostgreSQL B22/B26/B27 trong `telecom-alert-correlation-n42/tests/test_bgp_restart_revision.py`: retry event/hạn10 lần, crash trước/sau commit trước cache swap, registry receipt cũ, candidate cũ hủy có audit/generation, DOWN mới sau activated_at, alert cũ recovered/cold giữ owner, rollback candidate switch không làm hai timer cùng hiệu lực.
- [ ] T029 [P] [US4] Viết test prune/restore/evict B25 trong `telecom-alert-correlation-n42/tests/test_bgp_cleanup.py`: giữ nóng WAITING/ACTIVE; UNKNOWN/ESTABLISHED/UNCERTAIN chỉ evict khi đủ guard/cold-load, checkpoint lỗi không state rỗng, updated generation hủy eviction, không xóa evidence hoặc đổi workflow.

### Implementation for User Story 4

- [ ] T030 [US4] Khai báo history_policy và bổ sung rebuild trong `telecom-alert-correlation-n42/app/handlers/bgp_peer_down.py`, tích hợp fetch qua `telecom-alert-correlation-n42/app/services/correlation_history.py`: anchor trước late event và episode bị ảnh hưởng, coverage/revision/recovery/closed boundaries đến frontier; không lấy hold30 làm horizon, không bỏ chỉ vì timestamp cũ, không append history vào checkpoint đã chứa nó. Kế thừa3 rounds/20.000 observations/query2s, budget payload262.144byte; NEEDS_HISTORY/INCOMPLETE theo002, diagnostic/guard phải bền vững.
- [ ] T031 [US4] Hoàn thiện reconciliation correction trong `telecom-alert-correlation-n42/app/services/result_committer.py`: so facts cuối, cập nhật hiệu lực evidence và counters/history before/after trong một transaction; activation bị vô hiệu mà chưa có kết thúc hợp lệ giữ ID/cờ review kể cả trigger hiện hành0, không RECOVER20 trước activation hợp lệ; triển khai thao tác nội bộ RESOLVE_EVIDENCE_REVIEW theo Lifecycle: READY/complete, Established cuối cùng, coverage đủ đến F≥activation, không DOWN mới hơn/guard/backlog/ambiguity; recovered hiệu lựcF, source=correction, giữ ACK/ID và audit riêng, không RECOVER20. Không đủ điều kiện giữ review; không sửa closed hay gỡ review bằng ACK/CLOSE thông thường. event_count giữ lịch sử, hai số current trong snapshot version1 được đối soát kể cả0.
- [ ] T032 [US4] Tích hợp thay revision và cold-load qua module chung `telecom-alert-correlation-n42/app/services/rule_registry.py` và `telecom-alert-correlation-n42/app/services/group_owner.py`: tìm alert owner từ DB kể cả recovered/cold; candidate chưa alert bị hủy dưới lock/generation với audit khi enable revision thay thế hoặc restart chuyển registry, cần DOWN mới sau activated_at. Nếu không bảo đảm nguyên tử thì từ chối enable; không hot-reload ngoài khả năng002. Hoàn thiện prune/evict handler trong `telecom-alert-correlation-n42/app/handlers/bgp_peer_down.py` theo T029.
- [ ] T033 [US4] Chạy T027–T032 và tích hợp B19–B22/B24–B27 trong `telecom-alert-correlation-n42/tests/test_bgp_peer_down_integration.py`; đối chiếu event/evidence/history/checkpoint/progress toàn transaction, replay dùng evaluation_start_at thay live activated_at, ghi bằng chứng tại `telecom-alert-correlation-n42/docs/evidence/N42-65/history-restart.md`.

## Phase 7: User Story 5 - Tách đúng phiên và truy vết được lý do (Priority: P2)

**Goal**: Không tác động chéo device/instance/peer/scope, giải thích được số báo cáo và số đợt từ raw đến alert.

**Independent Test**: B23 và bộ một đợt ngắn/hai đợt đủ hạn; reviewer tra ngược đúng phiên, lý do và bằng chứng. Hồi phục replay không đổi live.

### Tests for User Story 5

- [ ] T034 [P] [US5] Viết test identity/replay B23 tại `telecom-alert-correlation-n42/tests/test_bgp_identity.py`: IP canonical IPv4/IPv6, cùng peer khác device/instance/scope, default chỉ có căn cứ, không đổi alias/case instance, link-local/nhiều local endpoint chưa đủ identity bị chặn; mỗi session-level event không bị nhân thành các address-family topology.
- [ ] T035 [P] [US5] Viết test kết quả/read-model tại `telecom-alert-correlation-n42/tests/test_bgp_alert_view.py`: phiên, Major snapshot, revision, DOWN đầu/hạn/recorded/recovery, reason nguyên bản/unknown, gap/review và counters đúng; liên kết trigger/supporting/recovery đủ locator, không hiển thị trigger lịch sử mất hiệu lực như hiện hành hoặc kết luận bảo trì/mất lưu lượng.

### Implementation for User Story 5

- [ ] T036 [US5] Ràng buộc normalized fields/grouping qua `telecom-alert-correlation-n42/app/services/correlation_input.py` và adapter `telecom-alert-correlation-n42/app/services/cisco_bgp_adapter.py` với owner001/BE2: group_values chỉ device_id/routing_instance/peer_ip, scope/revision ở envelope, reason không bắt buộc, unsupported profile giữ diagnostic; kiểm tra T034 và regression interface001 không đổi nghĩa.
- [ ] T037 [US5] Cung cấp BGP read-model qua repository/query chung `telecom-alert-correlation-n42/app/store/alert_repository.py` và contract tích hợp giám sát: đủ trường T035, evidence hiện hành/lịch sử tách biệt, counters không đồng nhất với raw count, chỉ kết quả commit; không tự thêm UI/API điều khiển router. Ghi shape bàn giao trong `telecom-alert-correlation-n42/docs/N42-65_HANDOVER.md` để owner giám sát tích hợp endpoint chung hiện hành.
- [ ] T038 [US5] Chạy T034–T037 và nghiệm thu Cisco raw→parser→event→engine→alert/evidence/history bằng `telecom-alert-correlation-n42/tests/test_bgp_peer_down_integration.py`; reviewer đối chiếu một đợt dưới hạn và hai đợt đủ hạn, reason-only/partial, live/replay và truy ngược locator; lưu manifest/hash/expected/actual tại `telecom-alert-correlation-n42/docs/evidence/N42-65/end-to-end.md`.

## Phase 8: Polish & Cross-Cutting Concerns

**Purpose**: Chứng minh vận hành sau correctness, hoàn thiện baseline và điều kiện bật.

- [ ] T039 Đo workload plan/quickstart bằng harness002 với1000 phiên,1000 DOWN đồng thời, hồi phục trước/đúng/sau hạn, tải đều/burst10 phút trong `telecom-alert-correlation-n42/tests/performance/test_bgp_load.py`; đối soát toàn bộ event/episode/pending, đo received→đủ chốt/đủ chốt→hiển thị, deadline lag, RSS/CPU/payload/DB/WAL/backlog và limit/rebuild, so p95≤2s/p99≤5s sau chốt như mục tiêu thử chưa SLA. Không bỏ dữ liệu/evict active để làm đẹp kết quả.
- [ ] T040 Chạy hồi quy001/002/003 cùng toàn bộ B01–B30 và các test004 trong `telecom-alert-correlation-n42/tests/`; kiểm tra lệnh quickstart thật, template config/schema, rollback, CLOSE/replay và giới hạn; ghi mọi NOT RUN/BLOCKED hoặc lỗi chưa sửa vào `telecom-alert-correlation-n42/docs/N42-65_EXECUTION.md`, không đồng nhất test tài liệu với runtime PASS.
- [ ] T041 Hoàn thiện `telecom-alert-correlation-n42/docs/N42-65_HANDOVER.md` với fixture/config/commit/environment hash, alert/event/history locator, TP/FP/FN, limitations và kết quả đo; cập nhật KB-05/TC-COR-009/RTM bằng bằng chứng đã chạy, xác nhận bàn giao BE2/BE3/QA và trạng thái Jira thực tế theo quyền, không tự ghi Done khi chưa đủ quy trình.
- [ ] T042 Rà gate bật Cisco profile, tính bất biến revision, compatibility và đường rollback về snapshot trước tại `telecom-alert-correlation-n42/app/services/rules.yaml` và `telecom-alert-correlation-n42/docs/N42-65_HANDOVER.md`; chỉ công bố revision mới sau điều kiện T004–T041 có bằng chứng và review theo quy trình. Nếu chưa đủ giữ disabled và ghi blocker; không coi enable là mặc định của việc hoàn thành code.

## Dependencies & Execution Order

### Phase Dependencies

- Setup T001→T002→T003; Foundation T004→T005→T006→T007→T008→T009→T010. T005 sở hữu shared guard/context và test, US3 chỉ bind policy gap riêng BGP. T004 ghi engine chưa có thì các task engine/shared được chuyển cho dependency002, không dựng bản fork để bỏ chặn.
- Sau Foundation: US1→US2→US3 (cùng ưu tiên P1) →US4→US5 (P2) →Polish. Logic có liên hệ nên không tuyên bố mọi story có thể triển khai đồng thời trên cùng handler.
- Test riêng của US2/US3/US4/US5 có thể chuẩn bị từ Foundation với fixtures chuẩn, nhưng integration chờ implementation của story và các story trước. T017/T022/T026/T033/T038 sửa cùng integration file nên tuần tự.
- T013 trước T014/T015; T016/T017 sau schema/handler/register. T021 trước DB evidence T022; T005 trước T025; T030→T031→T032→T033. T039 sau T038, T040 sau phép đo/sửa lỗi phát hiện; T042 sau T041 và điều kiện review thật.
- Các phần parser/normalizer/DB/Lifecycle thuộc owner liên nhóm; N42-65 ghi bằng chứng bàn giao và extension BGP, không tự nhận đã hoàn thành dependency từ kế hoạch tài liệu.

### Parallel Opportunities / Examples

- US1: T011 và T012 viết test ở hai file độc lập sau Foundation; implementation schema/state tiếp theo tuần tự.
- US2: T018 và T019 kiểm thử lifecycle và evidence ở hai file; cùng chờ T020/T021 để nghiệm thu.
- US3: T023 và T024 chuẩn bị test coverage/eligibility độc lập; không sửa coverage và handler song song nếu contract context chưa thống nhất.
- US4: T027/T028/T029 ở ba file độc lập; T030–T032 sửa handler/committer/registry phải theo thứ tự được ghi.
- US5: T034 và T035 độc lập sau Foundation; identity và read-model integration cần kết quả story trước.
- Không có task thực thi agent ngầm từ các ví dụ này; đây là cơ hội phân công cho đội triển khai.

## Traceability FR/SC → tasks

| Requirement | Tasks | Acceptance |
|---|---|---|
| FR-001–002, FR-006; SC-001 | T011–T017 | Hold30/Major, biên29/30/31, không count threshold, mọi reason cùng chính sách |
| FR-003–005; SC-005 | T006–T010, T024, T034–T036 | Cisco typed fields/provenance, identity/instance/IP/time, diagnostic/guard |
| FR-007–008; SC-003 | T004–T005, T016, T023–T026 | Timer coverage cho ACTIVATE, gap fresh-DOWN, stale/backlog không suy im lặng |
| FR-009–010; SC-002 | T018–T022, T028, T032 | Recovery/tái phát/ACK/CLOSE, owner và bản closed bất biến |
| FR-011–012; SC-004 | T027, T030–T031, T033 | Rebuild bounded, review/invalidated evidence, không sửa closed |
| FR-013–014; SC-006 | T019, T021, T035, T037–T038 | Output/evidence/episode count, reason/gap và giải thích end-to-end |
| FR-015–016; SC-004 | T010, T016, T028–T033 | Atomicity/retry/restore/prune/eviction/generation, không timer riêng |
| FR-017; SC-001–006 | T004–T010, T017, T022, T026, T033, T038–T042 | Cisco full chain, replay riêng, gate disabled và evidence nghiệm thu |
| FR-018; SC-006 | T002, T040–T042 | Baseline/Jira/KB/QA/RTM đồng bộ theo evidence thực tế |

### Coverage B01–B30

| Cases | Test tasks chính |
|---|---|
| B01–B07 | T007, T011–T012, T017 |
| B08–B12 | T018–T019, T022 |
| B13–B18, B28 | T023–T024, T026 |
| B19–B22, B24–B27 | T027–T029, T033 |
| B23 | T024, T034–T035, T038 |
| B29–B30 | T007–T009, T018–T021, T027, T031, T033, T038 |

## Implementation Strategy

MVP để review: Setup + Foundation + US1, chứng minh raw Cisco và hold30 trên lab, giữ disabled. MVP này chưa cho phép bỏ US2/US3 safety và US4 recovery để bật live. Bổ sung US2/US3 rồi US4/US5, chạy bộ quickstart và đo tải trước review bật rule. Có thể nghiệm thu từng story độc lập bằng test của nó sau dependency, nhưng chỉ công bố toàn rule khi đủ gate tất cả story.

Không tạo implementation/commit/push/PR hoặc tự đổi trạng thái Jira trong bước tasks. Tất cả42 task khởi tạo chưa hoàn tất; thông số hiệu năng là mục tiêu lab, không kết quả đo hoặc SLA. Bước tiếp theo: `$speckit-analyze` để rà spec/plan/tasks trước `$speckit-implement`.
