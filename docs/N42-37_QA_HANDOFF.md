# N42-37 — Bằng chứng kiểm chứng LinkFlap

Baseline bàn giao ban đầu: ngày 2026-12-07, commit `a38dd5b` trên nhánh
`feature/N42-37-sliding-window-engine`. Specs chuẩn nằm ngoài repo ứng dụng tại
`C:\Projects\vnpt\specs\003-link-flap\` và engine tại
`C:\Projects\vnpt\specs\002-rule-engine\`.

## Khôi phục receipt sát 1 MiB — review ngày 2026-12-09

Đã tái hiện lỗi: receipt hợp lệ có thể vượt 1 MiB sau khi thêm owner trước đó
và bộ đếm adoption; lần restore tiếp theo dừng với `receipt budget exceeded`.

- Dùng cùng JSON compact để tính byte khi prepare, ghi tham số JSONB và restore.
  Không thay đổi schema v2, fingerprint, event locator hay registry snapshot.
- Batch mới chừa 4 KiB trong giới hạn 1 MiB cho metadata owner/retry/failure.
  Hai owner VARCHAR(100) có thể chiếm 2.400 byte khi escape Unicode; phần còn
  lại dành cho bộ đếm và failure context. Trước mọi lần lưu receipt, store kiểm
  tổng byte thực tế và rollback nếu vượt giới hạn.
- Receipt cũ được đọc lại từ JSONB và mã hóa compact, tránh từ chối chỉ vì
  khoảng trắng của cách mã hóa trước đây; không tách hoặc chọn lại workset.
- Ba ca hồi quy mới đã chạy trên lab: reserve cho hai owner Unicode dài tối đa
  và failure metadata; receipt cũ trong 14 byte sát ngưỡng 1 MiB qua hai lần đổi
  kết nối/owner và counter 9 → 10; receipt quá lớn bị từ chối mà input vẫn pending.
  Ca restart kiểm chứng `CorrelationPoller.run_once()` xử lý đúng workset và
  batch ID đã cố định, xóa receipt khi hoàn tất và không tạo alert giả.

Kiểm chứng ngày 2026-12-10: toàn bộ pytest trên Python 3.12.16/PostgreSQL 16
đạt **676 passed, 5 skipped, 669 subtests passed** trong 276,88 giây; ba cảnh
báo deprecation đã có. Black kiểm đủ 114 file, flake8 và sensitive scan đạt.
AI-kit validator đạt 0 lỗi, 5 cảnh báo tài liệu có sẵn (chạy với output UTF-8
trên Windows). PR #35 tiếp tục chờ TL review lại; không merge.

## Metric đầu vào T032

`app/services/input_metrics.py` tổng hợp dữ liệu đã lưu theo scope và đưa vào
`CorrelationMetrics.snapshot()` tại `input_contract`. Log định kỳ hiện có
(`N42_CORRELATION_METRICS_SECONDS`, mặc định Compose 30 giây) xuất thêm phần này.
Không thêm truy vấn thống kê vào mỗi event/handler, không sửa kết quả nghiệp vụ.

- `unique_event_ids`: số ID khác nhau trong các event success/partial của scope.
- `locators`: số công việc vật lý `(id,received_at)` theo input/processed/pending/
  failed/skipped và tuổi pending lâu nhất. Khóa `durable` cũ dùng cùng số liệu
  này để giữ tương thích; một ID có nhiều locator không bị nhập thành một job.
- `dispositions`: kết quả đang lưu theo rule/kind/reason, tách số locator với
  số ID duy nhất trong mỗi bucket. Không cộng các bucket để suy ra tổng event.
- `awaiting_evaluation_locators`: pending chưa có disposition nào; không tự
  suy ra rule chưa đi qua là NOT_APPLICABLE. `no_candidate_locators` ghi riêng
  kết quả hoàn tất không có candidate.
- `guards`: chỉ tính BLOCKED_FOR_QUIET chưa released, ưu tiên mảng `guards`,
  fallback alias `guard` cho schema cũ; khử bản ghi trùng trong mảng. Có tổng,
  số event/locator có guard, bucket theo rule/reason/phạm vi và tối đa 20 mẫu
  event locator để truy vết trong DB. `group_guard_targets` chỉ đếm đích group
  cụ thể; không suy diễn số nhóm chịu ảnh hưởng từ guard device/source/scope.

Số liệu input/guard/disposition cùng một câu SQL, có `observed_at`. Tổng vẫn
đầy đủ khi output giới hạn 128 bucket; `total_buckets` và `truncated` báo phần
bị lược. Label dài có cờ `labels_truncated`. Query có timeout 2 giây; lỗi đọc
được logger báo, không xuất snapshot số 0 giả và không làm worker dừng xử lý.
Chi phí trên dữ liệu dài hạn còn thuộc đo tải/T033, chưa chứng minh SLA.

Bộ đếm attempts/retry/CPU/rate trong `worker` vẫn thuộc phiên chạy và reset
khi khởi động lại; snapshot nghiệp vụ từ DB không reset. Phần này phản ánh
trạng thái/disposition hiện tại, không phải bộ đếm lịch sử tích lũy mọi lần DEFER.

15 ca PostgreSQL tại `tests/test_input_metrics.py` đã đạt: 100 event/5 rule,
owner và kết nối mới, rollback/retry, failed barrier, ID khác locator, guard
4 phạm vi/schema cũ-mới/released/alias, no-candidate/NOT_APPLICABLE/chưa xét,
INVALID_FOR_RULE đã processed vẫn có guard, scope isolation và giới hạn bucket.

Hồi quy toàn dự án: **673 passed, 5 skipped, 669 subtests passed** trong
241,05 giây, ba cảnh báo deprecation đã có. Nhóm metric cuối chạy riêng đạt
15 passed. Black kiểm đủ 114 file, flake8 và sensitive scan đạt. T032 được
cập nhật trong specs ngoài repo; T031/T033 và nghiệm thu tải vẫn mở.

## Rule worker trong Docker Compose

Service `rule-worker` dùng Dockerfile hiện có và entrypoint
`python -m app.workers.correlation_poller`. Profile `rule` tách khỏi app/QA.
Không mở port mới, không tự tạo rule hoặc công bố coverage thay upstream.

Đặt `N42_RULE_DATABASE_DSN` trong môi trường riêng: DSN phải trỏ đúng DB
Storage v2 đã khởi tạo; trong mạng Compose dùng hostname `db`. Không commit DSN.
Sau đó chạy từ thư mục repo:

```powershell
docker compose --profile rule up -d --build rule-worker
docker compose logs -f rule-worker
docker compose exec rule-worker python -m app.workers.rule_health
docker compose stop rule-worker
```

Nếu dùng DB đã chạy ở project khác, đặt DSN tới địa chỉ container truy cập
được (Docker Desktop thường dùng `host.docker.internal`), rồi dùng
`docker compose --profile rule up -d --no-deps --build rule-worker` để
không tạo lại service DB đang được quản lý ở project khác.

Các biến tùy chọn: `N42_CORRELATION_SCOPE=live`,
`N42_COVERAGE_COMPONENT=normalizer`, `N42_CORRELATION_POLL_SECONDS=0.2`,
`N42_CORRELATION_CACHE_GROUPS=1024`, `N42_CORRELATION_METRICS_SECONDS=30`,
`N42_RULE_HEARTBEAT_SECONDS=5`, `N42_RULE_HEALTH_MAX_AGE=120`.
Tuổi heartbeat tối đa cần lớn hơn thời gian batch/retry được phép khi điều chỉnh tải.

Heartbeat ghi vào component `correlation` của đúng scope, chỉ cập nhật phần
`details.worker`, owner và heartbeat; không xóa receipt/audit/failed barrier.
Probe đọc instance ID trong file tạm của container và đối chiếu owner DB.
Tuổi heartbeat dùng đồng hồ DB. `waiting_coverage` là healthy nhưng chưa sẵn
sàng chốt dữ liệu; thiếu/stale heartbeat, sai owner, failed hoặc stopped trả
exit 1. Compose restart khi tiến trình lỗi; healthcheck unhealthy tự nó không
khởi động lại container. SIGTERM có grace 30 giây trong worker, Compose cho 45 giây.

Đã sửa entrypoint dùng context đóng kết nối thay cho context transaction
bao ngoài, để các thao tác store tự sở hữu transaction và không bị lỗi
`connection cannot be re-entered recursively`.

Smoke dùng dữ liệu giả lập, DB/container tạm riêng, không đụng DB ứng dụng:
đặt `N42_TEST_DB_DSN` có quyền tạo DB lab, rồi chạy
`python -m tests.rule_worker_container_smoke`. Từ container, host DB mặc định
là `host.docker.internal`; đổi `N42_DOCKER_DB_HOST` nếu lab dùng địa chỉ khác.
Kết quả đã chạy: chờ coverage vẫn healthy và giữ pending; có proof thì xử lý;
SIGTERM ghi stopped/exit 0; restart giữ checkpoint và xử lý event tiếp đúng một lần.

Hồi quy cuối với PostgreSQL lab: **658 passed, 5 skipped, 669 subtests passed**,
199,71 giây; ba cảnh báo deprecation đã có. Black kiểm đủ 112 file, flake8,
sensitive scan và `docker compose --profile rule config --quiet` đạt.
Image cuối đã build và chạy smoke thành công. DB/container thử nghiệm được dọn sau test.

## Hồi quy hai interface trong cùng lượt poll — 2026-12-09

Bổ sung bằng chứng cho điều kiện TL giữ lại trong review PR #35 trên
`67d8b3a` và `fef7bbe`. Test nằm tại
`tests/test_postgres_correlation_integration.py`, hàm
`test_poller_defers_timestamp_conflict_and_processes_other_interface_in_same_call`.

Setup xử lý baseline Gi0/0=UP tại T=10 và commit trước. Sau đó thêm Gi0/0=DOWN
cũng tại T=10 cùng một event hợp lệ của Gi0/1, công bố coverage và gọi đúng
một `run_once(T=30)` cho hai input mục tiêu. Hai biến thể dùng Gi0/1 tại T=9
(trước conflict) và T=11 (sau conflict) theo thứ tự thời gian nguồn.

| Expected trong cùng lời gọi mục tiêu | Actual cả hai biến thể |
|---|---|
| Không thoát bằng exception, Gi0/1 hoàn tất | `run_once` trả 1, Gi0/1 `processed` |
| Gi0/0 chờ đối soát và có guard nhóm | `pending`, `HISTORY_ORDERING_AMBIGUOUS`, `BLOCKED_FOR_QUIET` |
| Giữ checkpoint/cache Gi0/0 đã commit | Bằng baseline ban đầu, version 1 |
| Rollback rồi chọn lại không ghi trùng Gi0/1 | Checkpoint Gi0/1 version 1, đúng event locator |
| Không ghi alert/history ngoài kết quả hợp lệ | alerts/evidence/history đều 0 với dữ liệu baseline này |
| Giải phóng receipt và giữ worker chạy | runtime `running`, không còn `inflight` |

Hai ca đạt trên PostgreSQL lab với runtime hiện tại; không cần sửa code app.
Kiểm tra âm tính trong tiến trình test riêng mô phỏng dừng sau defer làm cả
hai ca thất bại tại `run_once` (trả 0 thay vì 1). Đã gỡ mô phỏng trước khi
chạy hồi quy toàn bộ. Đây là bằng chứng bổ sung để TL xác nhận lại, chưa tự
đóng review hoặc đổi trạng thái Jira.

Hồi quy đầy đủ với PostgreSQL lab đạt **646 passed, 5 skipped, 669 subtests
passed** trong 184,34 giây, ba cảnh báo deprecation đã có. Black kiểm đủ
109 file, flake8 và sensitive scan đạt. Đợt này chỉ thêm test và bằng chứng
QA; không chạy pilot tải mới.

## Sửa lỗi tồn đọng trước khi đo tải tiếp — 2026-12-09

- Worker một event bắt `AmbiguousOrdering` ở cả nhánh append và rebuild. Event
  giữ pending, ghi `HISTORY_ORDERING_AMBIGUOUS` cùng guard `BLOCKED_FOR_QUIET`,
  giải phóng receipt và báo `LateRebuildRequired` theo hợp đồng defer hiện có.
  Checkpoint/cache/alert/history đã commit giữ nguyên; caller xử lý defer bằng
  exception này, không coi đó là kết quả NONE thành công.
- Codec checkpoint từ chối hơn 10.000 observation trước khi tạo đối tượng
  Observation. Cùng một giới hạn được dùng khi đọc và ghi; không thay dữ liệu
  lỗi bằng checkpoint rỗng. Đã kiểm đúng 10.000 round-trip và 10.001 bị từ chối.
- Test PostgreSQL kiểm guard qua worker restart, recovery bị chặn và interface
  khác vẫn xử lý. Test handler vượt 256 KiB kiểm rollback toàn batch, không
  công bố cache và giữ failed barrier sau restart. Fail-stop theo scope vẫn
  là chính sách lỗi thực thi hiện hành, không đổi thành bỏ qua riêng nhóm.
- Hồi quy toàn bộ với PostgreSQL lab: **573 passed, 5 skipped, 653 subtests
  passed**, 149,14 giây. Hai cảnh báo deprecation từ dependency. Black kiểm
  đủ 92 file, flake8 và sensitive scan đạt. Test dùng requirements pin Python
  3.12; đặt `GIT_CONFIG_COUNT=0` riêng trong tiến trình chạy test trên Windows.
- Review TL hiện có trên PR #35 thuộc HEAD `7d97b3d`; bản sửa mới cần reviewer
  xác nhận lại. Chưa có approval mới. PR không được merge.
- Các phụ thuộc UDP/API, công bố revision có phân quyền/audit và hiển thị UI
  vẫn mở. Chưa chạy lại pilot tải hoặc tối ưu hiệu năng trong đợt sửa lỗi này.

## Tiến độ hiệu năng sau sửa lỗi — 2026-12-09

Prepare receipt đã bỏ việc hash lại toàn bộ danh sách sau mỗi event. Đã kiểm
giới hạn byte chính xác và batch 500 event/5 rule. Cặp pilot steady/1 rule
cùng cấu hình tăng 2.200 lên 2.500 event hoàn tất, còn 4.500 pending; chưa
đạt tải phát 250 transition/giây. Bảng so sánh và profile gốc ở
[README tải](../tests/performance/README.md). T062/T053 tiếp tục mở.

Hồi quy toàn bộ mới nhất với PostgreSQL lab đạt **579 passed, 5 skipped,
653 subtests passed**, 143,74 giây, hai cảnh báo deprecation. Black kiểm
đủ 93 file, flake8 và sensitive scan đạt. Chưa chạy PostgreSQL một giờ/UI.

## Tiến độ SQL claim/timer — 2026-12-09

Claim khóa và kiểm hash/status toàn bộ tối đa 500 locator trong một câu SQL,
rồi lưu receipt cùng giao dịch. Đường đánh giá vẫn đọc/khóa và kiểm lại input.
Timer gộp failed barrier với receipt dưới khóa runtime, giữ thứ tự deadline.
Tám ca PostgreSQL mới kiểm số round-trip, khóa qua hai kết nối, rollback và
input bị sửa/thiếu/trùng. Claim 100 input giảm 106 xuống 7 câu; timer chưa có
deadline đến hạn giảm 3 xuống 2 câu.

Cặp pilot steady/1 rule cùng cấu hình tăng 2.900 lên 3.300 event hoàn tất,
còn 3.700 pending; đủ 7.000 raw/event, không có lỗi worker/disposition sai.
Xem [báo cáo tải](../tests/performance/README.md) và JSON T062-claim-before/after.
T062/T053 vẫn mở, chưa đạt tải phát 250 transition/giây, chưa chạy một giờ/UI.

Hồi quy trước khi đồng bộ main với PostgreSQL lab: **587 passed, 5 skipped, 653 subtests
passed**, 148,15 giây, hai cảnh báo deprecation. Black kiểm đủ 93 file, flake8
và sensitive scan đạt. Không bỏ qua kiểm thử DB do thiếu kết nối.

Sau khi rebase bản tối ưu lên commit đồng bộ main `fef7bbe`, chạy lại toàn
bộ được **644 passed, 5 skipped, 669 subtests passed** trong 188,86 giây.
Ba cảnh báo deprecation từ dependency/công cụ generator mới trên main.
Black kiểm đủ 109 file, flake8 và sensitive scan đạt. Cặp pilot phía trên
được đo trước đồng bộ; các adapter correlation nền không đổi trong lần đồng bộ.

## Môi trường và lệnh kiểm chứng

- Windows 11 build 26300, CPython 3.12.16; PostgreSQL 16/TimescaleDB lab trong
  container `n42-db` ở trạng thái healthy. Mỗi ca tích hợp tạo DB tạm từ Storage v2
  rồi xóa sau khi chạy; toàn bộ event là dữ liệu giả lập.
- Đặt `N42_TEST_DB_DSN` đến PostgreSQL lab, sau đó chạy. Nếu thiếu biến này,
  pytest sẽ skip ca DB và không tạo bằng chứng tích hợp:

  ```powershell
  uv run --no-project --python 3.12 --with-requirements requirements.txt python -m pytest -q
  ```

- Kết quả lịch sử tại `a38dd5b`: **155 passed**, 2 cảnh báo cấu hình pytest do môi trường đo không
  cài `pytest-asyncio` (`asyncio_default_fixture_loop_scope`, `asyncio_mode`).
  `git diff --check` sạch. `black` và `flake8` đã qua ở lần bàn giao trước;
  chưa chạy lại trên commit này vì môi trường hiện không có hai công cụ đó.

## Expected / Actual cho TC-COR-001–007

Các kết quả dưới đây là unit hoặc PostgreSQL integration với event chuẩn hóa giả lập.
Chúng chưa phải phép chạy UDP/API → parser → Storage v2 → dashboard.

| Ca | Expected theo specs/003 | Actual trên commit `a38dd5b` | Phạm vi |
|---|---|---|---|
| TC-COR-001 | Baseline + 5 chuyển trong 60 giây tạo 1 alert, đủ bằng chứng | Alert tạo ở chuyển thứ năm; `alert_events=6` gồm baseline và 5 chuyển | PostgreSQL pass |
| TC-COR-002 | Baseline + 4 chuyển không tạo alert | 5 event được xử lý; `alerts=0` | PostgreSQL pass |
| TC-COR-003 | Chuyển thứ năm ở giây 61, chuyển ở giây 0 hết cửa sổ | Tại `T=61`, count=4, threshold=false | Unit pass |
| TC-COR-004 | Mốc trái `T-60` bị loại; mốc phải `T` được tính | Chuỗi 0/15/30/45/60 có count=4; 1/15/30/45/60 có count=5 | Unit pass |
| TC-COR-005 | Hai interface trên cùng thiết bị không cộng chung | Mỗi interface baseline + 3 chuyển; không alert, state tách nhóm | PostgreSQL pass |
| TC-COR-006 | Cùng tên interface ở hai thiết bị không cộng chung | Hai thiết bị cùng `Gi0/0` có state riêng; không alert | PostgreSQL pass |
| TC-COR-007 | 20 chuyển liên tiếp giữ 1 alert ID | 1 alert active, `alert_events=21`, `event_count=21` gồm baseline | PostgreSQL pass |

Ca bổ sung cho hai lỗi vừa sửa: sau recovery, trạng thái trước ranh giới làm baseline
và chuyển đầu tiên sau ranh giới được tính; 5 chuyển mới tái phát ở chuyển thứ năm.
Poller áp deadline cũ trước event nguồn muộn hơn, còn event đúng deadline được xét
trước timer. Event pending có `event_time` trước deadline chặn timer kể cả khi
`received_at` sau source cutoff.

Hai ca hồi quy bổ sung trên commit `a38dd5b`:

| Ca | Expected | Actual | Phạm vi |
|---|---|---|---|
| Prune sau recovery | Khi quan sát đầu sau ranh giới đã trượt khỏi state nóng, baseline mới là quan sát liền trước phần giữ lại; không tạo cạnh nhảy cóc từ baseline cũ | Với `DOWN@5`, boundary 65, `UP@100/150/250/350`: count lần lượt 1/1/0/0; `last_transition_at=100`, deadline=160, state bắt đầu tại 150 | Unit + PostgreSQL pass |
| Pending thiếu khóa nhóm | Event chưa được poller chốt, thiếu `device_id` hoặc `interface_name` có thể che chuyển trạng thái trước deadline và phải chặn timer | Cả hai biến thể còn `pending`, chưa có guard; timer không recover alert active | PostgreSQL pass |

Test stream 300 event xác nhận state nóng sau prune không còn giữ baseline tại ranh
giới quá khứ khi quan sát đầu sau ranh giới đã bị cắt.

## Phép đo riêng bộ máy cửa sổ

Lệnh đã chạy lúc 14:36:46 UTC trên commit `e2c7189`; script không đổi ở
`d2a32ae`:

```powershell
python -m tools.benchmark_link_flap_engine --groups 1000 --observations-per-group 122 --iterations 2000
```

| Cache groups | Quan sát trong cache | Python bytes tăng theo `tracemalloc` |
|---:|---:|---:|
| 100 | 12.200 | 3.749.552 |
| 500 | 61.000 | 18.737.856 |
| 1.000 | 122.000 | 37.480.540 (35,74 MiB) |

Trên 2.000 lần tính cửa sổ 122 quan sát: p50 **112,1 µs**, p95 **116,5 µs**,
p99 **161,7 µs**, thông lượng **8.807,66 phép tính/giây**. Đây là một lần chạy
CPython trên host lab, không phải SLA. `tracemalloc` đo cấp phát Python trong cache,
không đo RSS, PostgreSQL, toàn worker hoặc toàn pipeline. Cache hiện chỉ được ghi và
evict, còn đường xử lý event đọc checkpoint từ DB. Bộ 122.000 quan sát này là toàn
state làm việc giả lập; không đồng nhất với giới hạn 5.000 mốc đệm ngưỡng trong
SC-008. Chưa chạy tải 900.000 chuyển/giờ, burst 1.000 event hoặc đo độ trễ hai chặng
tiếp nhận→đủ chốt và đủ chốt→hiển thị của SC-006/007.

## Cập nhật convergence ngày 2026-12-08

PR hiện tại: [#35](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/35).
Đã bổ sung typed source-time proof, handler contract, cache policy,
registry/dispatcher và batch nguyên tử nhiều candidate. Lượt hồi quy mới nhất:
**273 passed, 2 warnings**, không bỏ qua test DB, Python 3.12/PostgreSQL 16 lab.
Black/flake8 trên `app tests tools` và quét dữ liệu nhạy cảm đạt. Hai cảnh báo
pytest do môi trường tập trung không cài pytest-asyncio; validator AI kit có
0 lỗi và 5 cảnh báo tài liệu có sẵn. Kết quả TC-COR bên trên là hồ sơ lịch sử;
bằng chứng và giới hạn của đợt mới tại [N42-37_ATOMIC_BATCH.md](N42-37_ATOMIC_BATCH.md).
Chưa có kết quả tải toàn pipeline hay nghiệm thu UDP/API; không merge PR.

## Vòng đời alert T058

`app/services/result_committer.py` dùng chung cách ghi history và phát thông báo
cho ACTIVATE, RECOVER, correction, ACK và CLOSE. Timer và batch dùng cùng transaction
với checkpoint và tiến độ xử lý. PostgreSQL phát tín hiệu `n42_alert_changed` sau
commit để consumer đọc snapshot mới nhất.

ACK/CLOSE là thao tác nội bộ. Caller cung cấp actor đã xác thực và hàm kiểm quyền
theo action/scope. CLOSE kiểm signal và lịch sử recovery trong DB dưới khóa hàng,
đối chiếu `state_version` người gọi đã đọc, và trả lại phiên bản closed khi retry.
Recovery giữ ACK. Alert đã closed giữ nguyên khi nhóm phát sinh đợt mới.

Correction nhận locator đã được xác định từ kết quả tính bù. Writer kiểm revision
owner và phiên bản dưới cùng khóa hàng, ghi các locator mất hiệu lực vào history,
giữ bằng chứng cũ và bật cờ review khi trigger mất hiệu lực. Hợp đồng API và
tích hợp UI do nhóm Lifecycle xác nhận riêng.

Hồi quy correlation trên Python 3.12 và PostgreSQL 16/TimescaleDB lab đạt
**278 passed**, gồm năm ca T058. Hai cảnh báo pytest liên quan đến cấu hình
pytest-asyncio trong môi trường không cài plugin. Black/flake8 và quét dữ liệu
nhạy cảm đạt.

## Tính bù lịch sử T059

`source_scheduler` giữ thứ tự theo thời gian nguồn. Deadline nhỏ hơn thời gian
event chạy trước. Tại đúng deadline, các event liên quan được xét trước timer.
Engine nạp lát lịch sử theo scope, revision, group và layer. Chỉ quan sát đã áp
dụng cùng event đang xét được dùng làm bằng chứng. Lượt dựng lại đọc baseline từ
DB, xét mọi endpoint bị ảnh hưởng và có giới hạn số dòng, vòng mở rộng và timeout
truy vấn theo chính sách handler.

LinkFlap ghi nhận phát hiện muộn theo thời điểm nguồn đủ ngưỡng. Correction cập
nhật evidence và history trong cùng giao dịch với checkpoint và tiến độ. Nếu
trigger cũ mất hiệu lực, alert giữ ID/ACK và có cờ cần xem xét. Một transition
trong khoảng quiet đã chốt có thể vô hiệu hóa recovery đầu tiên khi chưa có
quan sát sau ranh giới. Bản closed chỉ nhận diagnostic trên event.

Khi baseline, coverage, thời gian hoặc giới hạn không cho phép kết luận, event
giữ pending có guard và lý do. Recovery qua nhiều episode cần thêm bằng chứng để
khôi phục ranh giới trước đó. Khôi phục các ca vẫn thiếu chứng cứ cần quy trình
có audit. Các kết quả ngoài horizon được lưu dưới dạng diagnostic.

Hồi quy correlation trên PostgreSQL 16/TimescaleDB lab đạt **284 passed**,
không bỏ qua test DB. Sáu ca mới kiểm correction và retry, recovery mất hiệu lực,
alert closed, ngoài horizon, giới hạn số quan sát và request không mở rộng.
Hai cảnh báo pytest do môi trường thiếu pytest-asyncio. Black/flake8 và quét dữ
liệu nhạy cảm đạt.

## Quyền sở hữu revision T060

`RevisionOwner` đọc alert chưa đóng theo rule, group và scope từ DB. Alert
recovered tiếp tục ghim revision cũ qua restart hoặc mất cache. Batch kiểm lại
owner dưới khóa hàng trước khi đánh giá. Nếu CLOSE xảy ra sau khi ghi receipt,
batch rollback lượt đánh giá, giữ input pending và chọn lại revision.

Sau CLOSE, revision đang bật dựng checkpoint từ một baseline đủ điều kiện
trong cùng group, layer và vùng coverage. Checkpoint giữ locator alert đã đóng
và mốc handoff để lần xử lý sau tiếp tục đúng episode. Transition phải có giờ
nguồn lớn hơn `activated_at`, mốc handoff và ranh giới recovery áp dụng. Event
tại hoặc trước mốc có thể làm baseline khi phù hợp. Handoff chỉ mượn quan sát,
không copy bộ đếm của revision cũ.

Registry từ chối mốc chuyển đổi có group key hoặc layer khác khi cùng rule còn
alert chưa đóng. Phải restart owner có kiểm soát sau khi công bố revision. Đổi
group key cần migration có phê duyệt. Replay giữ scope riêng và không lấy mốc
kích hoạt live làm ranh giới dữ liệu.

Hồi quy ngày 2026-12-09 trên PostgreSQL 16/TimescaleDB lab đạt **289 passed**.
Năm ca mới kiểm cold owner, đổi revision sau CLOSE, activation tại đúng mốc,
CLOSE sau claim, đổi layer có owner cũ và tính bù quanh baseline mượn. Black,
flake8 và quét dữ liệu nhạy cảm đạt. Hai cảnh báo pytest do môi trường thiếu
pytest-asyncio.

## Coverage theo scope T061

Publisher giữ receipt upstream và watermark nhận đã chứng minh gần nhất. Raw
chưa chuẩn hóa hoặc receipt có thể che event trước hay đúng cutoff giữ worker
chờ. Reader kiểm heartbeat, gap và clock margin trong cùng một bản ghi theo
scope. Batch và timer xác minh lại bản ghi dưới khóa trước khi ghi kết luận.

Gap epoch và `safe_since` được lưu bền vững. Sau mất quan sát 30–100, quiet
60 giây chỉ cho RECOVER có hiệu lực từ giây 160. Với clock margin bằng 0 đã
xác minh, worker chốt được mốc này ở giây 163. ACTIVATE ngừng ghép transition
xuyên gap và giữ event trước epoch hiện tại kèm mã diagnostic. History RECOVER
ghi epoch, `safe_since` và source cutoff đã dùng.

Các ca lab dùng publisher và fixture tổng hợp. Producer UDP/API thực tế vẫn
cần xác nhận khả năng công bố proof bao phủ tất cả nguồn.

Hồi quy ngày 2026-12-09 trên PostgreSQL 16/TimescaleDB lab đạt **296 passed**,
không bỏ qua test DB. Bảy ca mới kiểm gap qua restart và nâng cấp bản ghi cũ,
receipt trước và sau cutoff, proof đổi trước commit, raw backlog và event tại
deadline, cùng ACTIVATE sau gap. Hai cảnh báo pytest do môi trường thiếu
pytest-asyncio. Black, flake8 và quét dữ liệu nhạy cảm đạt.

## Chỉ số và pilot tải T062

Đã bổ sung metric worker và bộ phát tải Storage v2. Bốn pilot 1.000 interface
ở 1/5 rule đều ghi đủ 7.000 input. Worker hoàn tất 400–1.100 event và còn
5.900–6.600 pending sau thời gian chờ. Lượt smoke năm rule đối soát đủ 22
event, 110 disposition và 10 alert. T062/T053 còn mở cho phép đo một giờ và
độ trễ hiển thị. Xem [bảng pilot và cách tái lập](../tests/performance/README.md).

Toàn bộ pytest local đạt **626 passed, 5 skipped**, cùng 653 subtests passed.
Đã chạy với PostgreSQL lab. Black/flake8 và sensitive scan đạt. Các cảnh báo
deprecation và cấu hình Git riêng cho test Windows được ghi trong README tải.

## Phụ thuộc trước nghiệm thu end-to-end

1. API/UDP hiện đưa `RawEvent` vào queue; parser trả `AlertEvent` với `interface`
   và `state`. Chưa có producer được xác minh ghi `raw_syslogs`/`events` Storage v2
   với `device_id`, `interface_name`, `interface_state`, `interface_layer`, thời gian
   nguồn và metadata của hợp đồng 001; cũng chưa có bằng chứng coverage từ queue.
   Đã kiểm tra `origin/main` tại `3b03229` ngày 2026-12-07; thay đổi mới thuộc
   generator N42-11, chưa cung cấp adapter này.
2. Runtime đọc revision từ DB `rules`, không fallback về YAML. Phải xác minh
   contract producer, công bố và kích hoạt revision trước khi chạy end-to-end.
   Registry hỗ trợ nhiều candidate nhưng storage adapter nghiệp vụ hiện thuộc
   họ LinkFlap; handler/lifecycle cho các họ rule khác vẫn cần triển khai riêng.
3. Event `BLOCKED_REBUILD` vẫn pending khi T059 không chứng minh được lịch sử
   hoặc giới hạn bị vượt. Guard bảo vệ nhóm liên quan, các nhóm khác tiếp tục.
   Trước khi đưa lại event này vào luồng, cần bổ sung chứng cứ và audit.
4. Sau khi các phụ thuộc trên sẵn sàng, chạy lại TC-COR-001–007 từ UDP/API và
   tải SC-006–008, ghi riêng số event nhận, xử lý, bỏ sót, backlog, CPU/RAM/WAL,
   cùng độ trễ từng chặng. Kết quả synthetic ở trên không thay thế nghiệm thu này.
