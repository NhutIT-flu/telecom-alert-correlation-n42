# N42-65 — nhật ký triển khai

Ngày kiểm tra: 2026-12-10. Nguồn thiết kế: `C:/Projects/vnpt/specs/004-bgp-peer-down/`. Trạng thái hiện tại: lõi BGP đã nối vào batch worker, writer và Lifecycle dùng chung; kiểm thử PostgreSQL trên database riêng đạt. Rule vẫn disabled; chưa nghiệm thu parser/Cisco raw toàn luồng. Các phần bên dưới ghi lịch sử tiến triển theo thời điểm.

- Checkout ứng dụng: `feature/N42-38-db-rule-revision-reload`, HEAD `f0ddba80cb0c5363ce1a8ba3c6a2ceeb2d888b3c`. Có thay đổi chưa commit của công việc khác; không chuyển nhánh hoặc ghi đè.
- Python mặc định: 3.14.2; plan yêu cầu 3.12. Chưa xác nhận môi trường 3.12.
- KB-05, TC-COR-009 và RTM đã được chuyển sang dẫn về `specs/004-bgp-peer-down` làm nguồn thiết kế duy nhất. Đây là cập nhật tài liệu, không phải QA PASS hay xác nhận Jira.
- N42-62 trên Jira là Done; chưa xác nhận corpus/parser BGP Cisco, publisher sự kiện, DB lab và hợp đồng BE2/BE3/QA theo gate của plan.
- Không tạo nhánh/commit/PR, không đổi trạng thái Jira, không bật rule.

Việc tiếp theo: chuẩn bị checkout N42-65 riêng từ nhánh đích đã cập nhật; xác nhận môi trường Python 3.12 và corpus Cisco IOS XRv có manifest/version/hash; hoàn tất kiểm kê dependency trong `N42-65_DEPENDENCIES.md` rồi chạy các task Foundation theo thứ tự.

## Lõi thử nghiệm ngày 2026-12-10

Đã thêm `app/models/bgp_rule.py`, `app/handlers/bgp_peer_down.py`, `app/services/bgp_rule_draft.yaml` và `tests/test_bgp_peer_down_core.py`. Bản nháp cấu hình giữ `enabled: false`; handler chưa đăng ký vào runtime để tránh công bố trước gate tích hợp.

Lõi có checkpoint có kiểu/locator, hold30, biên Established29/30, ACTIVATE30→RECOVER31 qua hai lần gọi scheduler, DOWN lặp giữ hạn, gap→UNCERTAIN và DOWN mới, kiểm nhóm/scope, duplicate lượt cuối, serialize/restore và mặc định không evict. ACK/CLOSE vẫn do engine/Lifecycle.

Giới hạn chưa hoàn tất: evidence history cho nhiều DOWN trước activation (trả INCOMPLETE để không mất evidence), late/same-timestamp ordering, reason-only linking, inferred time có proof, restart/revision integration, bounded history và result committer/read-model. Metadata history 86400 giây là giới hạn tạm cho handler chưa đăng ký, không là cam kết horizon BGP; cần thay bằng policy ảnh hưởng facts sống theo spec trước tích hợp. Chưa có raw Cisco end-to-end hoặc PostgreSQL nghiệm thu.

Kiểm chứng: `python -m pytest tests/test_bgp_peer_down_core.py tests/test_handler_contract.py tests/test_coverage.py tests/test_correlation_input.py tests/test_rule_registry.py -q`: 115 passed, 1 skipped trên Python3.14.2. Hai cảnh báo pytest về tùy chọn asyncio không nhận diện. `git diff --check` đạt; Black chưa cài trong môi trường. Không đánh dấu các task tích hợp/QA hoàn tất.

## Hoàn thiện history/diagnostic và đánh giá runtime — 2026-12-10

Thay thế giới hạn lõi trước đó bằng:

- Checkpoint có cache evidence giới hạn512 locator; nhiều DOWN không dời hạn hoặc tăng episode. Replay hỗ trợ tối đa20.000 observations, checkpoint chỉ giữ phần cache cần thiết và counters; activation giữ toàn bộ locator trong facts, không cắt evidence theo cache.
- `bgp_history.py`: replay prefix đã áp dụng, event trước timer cùng mốc, ACTIVATE30 rồi RECOVER31 trong backlog; log trễ, invalidation/review và recovery tại frontier khi đủ căn cứ. History thiếu/timeout/ambiguity trả INCOMPLETE không công bố facts tạm. History đọc DB có timeout2s/savepoint và chỉ lấy processed/APPLY. Không dùng horizon một ngày để bỏ facts sống; bổ sung policy live_fact_history vào hợp đồng chung.
- `bgp_runtime.py`: bộ điều phối thuần cho event/deadline và history loader, giữ chuỗi facts có thứ tự; chưa là writer PostgreSQL hoặc worker chạy nền.
- Diagnostic verified linked thêm supporting_reason, không tăng DOWN/episode, không dời hạn hoặc tái kích hoạt recovered. Unlinked/unverified không tạo group; linked history được đối chiếu locator và episode.
- Dispatcher input có nhánh BGP, grouping dùng GroupIdentity. Registry có binding BGP/schema nhưng chỉ chấp nhận unpublished Major draft, chặn enable/publication trước gate. `bgp_rule_draft.yaml` vẫn enabled=false; không thêm YAML fallback vào nguồn cấu hình runtime.

Kiểm thử liên quan: 149 passed, 2 skipped; hai cảnh báo cấu hình pytest asyncio. Bộ PostgreSQL/result committer/worker: 3 module skipped vì thiếu psycopg2. Thực thi trên Python3.14.2, chưa xác nhận Python3.12. git diff --check đạt.

**Chưa hoàn tất yêu cầu tích hợp runtime bền vững:** batch checkpoint/apply/reconcile/timer hiện còn gắn LinkFlap; chưa nối BgpRuntime vào BatchExecutor/ResultCommitter và cache swap sau commit. Schema alert_events hiện CHECK relation_type='correlated', chưa có các vai trigger/supporting_down/recovery/supporting_reason; writer Lifecycle cũng chưa có thao tác resolve evidence review riêng. Cần nâng hợp đồng/schema/writer chung và kiểm thử PostgreSQL trước khi gỡ gate. Không xem unit replay/SQL cursor test là nghiệm thu DB hoặc Cisco end-to-end; chưa đánh dấu task runtime/QA hoàn thành.


## Tích hợp batch/writer/Lifecycle — kết quả cuối 2026-12-10

- `app/store/bgp_batch.py` nối BgpRuntime vào BatchExecutor hiện có. Checkpoint dùng schema/generation BGP; deadline được scheduler chung xét trước event muộn hơn, event đúng hạn đi trước timer. State/evidence/history/progress và receipt vẫn trong transaction chung; cache chỉ công bố sau commit. Reload sau mất phản hồi/khởi động lại dùng checkpoint DB, lỗi restore không khởi tạo rỗng.
- `app/store/bgp_results.py` ghi facts qua `ResultCommitter.apply_bgp`: kiểm đủ locator/scope/session; giữ owner/ID/ACK khi tái phát; snapshot version1 và audit khi counts đổi. Diagnostic thêm supporting_reason cho recovered mà không đổi signal. Bản closed không nhận sửa evidence; đợt mới sau cutoff có ID mới.
- `ResultCommitter.resolve_evidence_review` là thao tác nội bộ, yêu cầu execution READY/complete có Established cuối cùng, frontier không trước activation, đúng event/phiên và evidence recovery hiện hành; ghi recovery source=correction và audit resolution riêng, giữ ACK. CLOSE chặn review chưa giải quyết. Retry resolution cùng frontier/evidence không thêm history.
- Migration chung `docker/migrations/20261210_n42_65_evidence_roles.sql`: thêm trigger/supporting_down/recovery/supporting_reason bên cạnh correlated; view đếm trigger tương thích Link Flap. Snapshot current counts có schema version1, nguyên không âm và cho phép0; event_count lịch sử vẫn khớp số locator đã liên kết. Fresh bootstrap đã tham chiếu migration. Migration chỉ áp trong database thử nghiệm riêng; database lab hiện hành không được migrate trong lượt này.
- Bản nháp cấu hình vẫn enabled=false; registry mặc định tiếp tục chặn publication BGP trước gate Cisco. Các publication enabled trong test chỉ tồn tại trong database ngẫu nhiên do fixture tạo và dọn; test thay binding của riêng store thử nghiệm.

### Kiểm chứng

Lệnh pytest (với psycopg2-binary và N42_TEST_DB_DSN trỏ PostgreSQL lab có quyền tạo database thử nghiệm):

```powershell
python -m pytest tests/test_bgp_postgres.py tests/test_postgres_correlation_integration.py tests/test_result_committer.py tests/test_worker_retry.py tests/test_bgp_peer_down_core.py tests/test_bgp_history_runtime.py tests/test_handler_contract.py tests/test_rule_registry.py tests/test_rule_dispatcher.py tests/test_correlation_input.py tests/test_coverage.py tests/test_correlation_history.py -q
```

Kết quả cuối: **267 passed, 0 skipped**, 172.02 giây, 2 cảnh báo pytest về tùy chọn asyncio chưa có plugin tương ứng. Python3.14.2; PostgreSQL/TimescaleDB container n42-db, mọi fixture tạo database riêng và dọn sau test. Trong đó19 ca PostgreSQL BGP bao phủ biên29/30/31,520 DOWN, vai trò/counts evidence, correction/resolve review, ACK/CLOSE/race, rollback/requeue, crash sau commit, draft disabled, gap và tương thích Link Flap sau migration.

Black đã định dạng file thay đổi; Flake8 và git diff --check đạt. Dependency kiểm thử nằm trong `.test-deps/` được gitignore; không ghi DSN/credential vào repository.

### Phạm vi còn mở

Chưa nghiệm thu Cisco raw→parser→event→alert; chưa xác nhận Python3.12 hoặc chạy benchmark1000 phiên. Các mục này tiếp tục là gate bật rule, không được coi là PASS từ test normalized-event/PostgreSQL. Chưa commit/push hoặc cập nhật Jira.

## Yêu cầu áp migration lên lab hiện hành — preflight 2026-12-10

Chưa áp migration. Lab n42 hiện dùng baseline cũ (alert_events.incident_id/alert_id, thiếu event_id/scope; alerts thiếu hai trạng thái/state_version/group_values; thiếu actor/decision_source và view counts). Cả9 bảng nghiệp vụ đều0 bản ghi, không có rule BGP. Việc đọc schema không thay đổi database. Kết quả và phương án khởi tạo lại baseline trước BGP nằm tại `docs/evidence/N42-65/LAB_MIGRATION_PLAN.md` và `lab-migration-preflight.json`. Chờ xác nhận phạm vi thay baseline Storage/Lifecycle trên database hiện hành.

## SQL cấu hình mặc định khi khởi động — 2026-12-10

`docker/default-rules.sql` là nguồn seed ban đầu: Link Flap5 chuyển/60s theo baseline và BGP hold30/Major dưới dạng draft enabled=false, activated_at=NULL. Nếu public.rules có bất kỳ bản ghi nào, bỏ qua toàn bộ seed; không tự thêm lại cấu hình thiếu hoặc bật revision đã tắt.

API lifespan và entrypoint rule-worker gọi `app/services/rule_bootstrap.py` trước khi phục vụ/xử lý. Chỉ đọc SQL nếu DB trống; khóa bảng và kiểm tra lại dưới khóa để hai startup không tạo trùng. Lỗi SQL rollback toàn bộ. DB chưa cấu hình DSN thì API tiếp tục chế độ không DB như trước; DSN được cấu hình nhưng bootstrap lỗi thì startup dừng. Fresh Docker bootstrap mount và đọc cùng file SQL. DB hiện hành chưa được thay đổi trong lượt này.

Kiểm chứng:97 passed trên bộ test bootstrap PostgreSQL, startup/API/registry và lõi/history BGP;4 cảnh báo từ pytest/dependency. Flake8 và git diff --check đạt. Schema lab cũ vẫn cần bước nâng Storage/Lifecycle đã ghi ở preflight trước khi bootstrap vào DB đó.


## Khởi tạo lab thực theo xác nhận người dùng — 2026-12-10

Đã thực hiện trên container n42-db/database n42 (PostgreSQL16.15), sau khi kiểm đếm lại cả9 bảng nghiệp vụ đều0 bản ghi. Lưu pg_dump schema cũ trước thao tác; khóa các bảng và kiểm tra owner correlation trước reset. Storage v2, activation guard, migration BGP evidence roles và SQL mặc định được áp trong cùng một transaction đã commit. Khôi phục các quyền bảng có sẵn; không xóa volume hoặc tác động database khác.

Cấu hình sau commit: interface_link_flap/version1 enabled=true theo default baseline; bgp_peer_down/version1 enabled=false, activated_at=NULL. Hai lần khởi động HTTP API thực trên localhost đều health=UP, GET catalog có đúng2 rule và GET revision BGP xác nhận disabled. Khởi động entrypoint worker trong probe một lượt nạp1 handler thực thi Link Flap và1 draft BGP; processed0, waiting_coverage/COVERAGE_UNSAFE vì chưa có normalizer coverage. Các tiến trình kiểm thử được dừng sau probe, worker heartbeat cuối là stopped.

Kiểm tra schema: đủ cột Lifecycle/locator/scope/history actor-source, hypertable events, không constraint chưa validate; bộ Storage v2 rollback verifier đạt. Probe5 vai evidence/counts đạt; invalidate evidence cho current counts0 vẫn giữ event_count lịch sử; count âm bị từ chối; evidence của alert closed bất biến. Toàn bộ fixture rollback; sau kiểm tra không còn raw/event/device/alert/evidence/history/checkpoint thử nghiệm. Cấu hình DB giữ nguyên qua startup và bỏ qua SQL ngay cả khi đường dẫn SQL không tồn tại.

Bằng chứng: `docs/evidence/N42-65/lab-reset-preflight.json`, bản schema backup được chỉ ra trong đó, `lab-reset-applied.json` và `lab-post-startup-checks.json` (status PASS). Các báo cáo preflight BLOCKED trước đây là lịch sử trước lần reset đã được người dùng xác nhận.

## Kiểm chứng tài nguyên và chốt checklist rule — 2026-12-11

Đã bổ sung đệm ngưỡng Link Flap tối đaN reference trong checkpoint, optional codec cache đọc được checkpoint cũ; baseline/evidence/history giữ riêng. Full steady/burst1000 nhóm900000 transitions UP5/DOWN3 xác nhận tối đa5000 mốc,32000 observations, state graph không tăng từ450000 đến900000 transitions; cold prune còn1000 baseline. Đã đo high-water working set cuối process, deep graph, compact/default writer JSON và actual PostgreSQL checkpoint/evidence JSONB/TOAST trong DB disposable.

Stress BGP1000×512DOWN bảo toàn counters/evidence, prune cache512→256 và recovery; rebuild20000rows đủ facts,20001 INCOMPLETE. Python3.12.16/PostgreSQL16.15:524tests pass,0fail/error/skip;12resource invariants/compatibility/boundary/floor/replay cases included. BGP lab vẫn enabled=false, registry activation_supported=false qua kiểm tra read-only.

Hồ sơ hiện hành: `N42-65_HANDOVER.md`, `evidence/N42-65/RULE_RESOURCE_HANDOVER.md`, `RULE_HANDOVER_CHECKLIST.md`, `rule-handover-checklist.json`, `resource-rule-regression-py312.xml`. Task logic/resource đã đối chiếu và đóng theo scope; task trộn raw/UI/coverage/ack giữ mở đúng dependency. Không commit/push/PR/Jira/enable.
