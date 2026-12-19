# Kế hoạch tích hợp tiếp nhận và chuẩn hóa

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Đưa UDP, REST, file qua cùng pipeline raw-first, lưu Storage v2 có thể phục hồi, rồi bàn giao đúng hợp đồng cho correlation.

**Architecture:** Giữ adapter chỉ nhận RawEvent; một runtime quản lý queue hữu hạn và worker chuẩn hóa. Worker commit raw trước, gọi normalize_raw_event, chuyển DTO parser sang Storage v2 và commit event + locator nguyên tử. Correlation tiếp tục poll DB; không gọi trực tiếp handler từ parser.

**Tech Stack:** Python 3.12, asyncio, FastAPI, Pydantic v2, psycopg2 hiện có, PostgreSQL/TimescaleDB, pytest, Docker Compose.

**Spec:** docs/ACCEPTANCE_CRITERIA.md (AC-01/02/08); specs/001-correlation-input/contracts/normalized-event.md; specs/external-interfaces/monitoring.md; specs/external-interfaces/storage.md; docs/N42_STORAGE_V2.md; docs/N42-62_DESIGN.md. Đây là kế hoạch triển khai dựa trên baseline nội bộ, chưa thay thế xác nhận owner/AC của Jira.

## Global Constraints

- Worktree: C:/Projects/vnpt/telecom-alert-correlation-n42-ingestion-normalization; branch feature/ingestion-normalization-integration; base 17832e9.
- Chỉ dữ liệu giả lập, DB lab cô lập; không sửa/xóa DB hiện hành, không tự chạy fresh-schema trên DB có dữ liệu.
- Giữ receiver không parse nghiệp vụ; không thêm TCP, broker, ORM hoặc dependency mới.
- Không đổi RawEvent, AlertEvent, HTTP ACK, severity mapping hay DDL trong bước nối pipeline nếu chưa có căn cứ và xác nhận owner.
- Giữ route hiện hành POST /api/v1/events/ingest riêng với route đích POST /api/v1/events. HTTP 201 SUCCESS hiện hành chỉ xác nhận queue, không phải durable commit.
- IDs, received_at, scope do hệ thống cấp. Retry cùng raw giữ nguyên raw_id và event locator; không khử trùng các lượt nhận độc lập chỉ vì raw giống nhau.
- time_status unknown đi với event_time NULL. Không dùng received_at thay giờ nguồn, không tự gán physical, device_id hoặc clock_verified.
- Không commit/push/PR, không cập nhật Jira, không sửa tài liệu có sẵn trong quá trình thực hiện nếu chưa được giao.
- Mỗi task: thêm test hành vi còn thiếu, quan sát lỗi đúng nguyên nhân, triển khai tối thiểu, chạy lại test; không đổi CI để làm xanh.

## Review Focus

- DB commit thành công nhưng client mất kết nối: retry không tạo raw/event thứ hai cho cùng receipt; Task 2/4.
- Queue rỗng nhưng còn DB write đang chạy: coverage không được tiến sớm; Task 5.
- Dừng ứng dụng hoặc lỗi ở giữa startup: đóng producer trước khi drain, không bỏ task/socket/connection; Task 3/4.
- Log thiếu năm/múi giờ hoặc lớp interface: giữ diagnostic, không tạo dữ kiện giả cho rule; Task 1/5.
- UTF-8 lỗi, NUL, payload bị cắt: giữ bằng chứng nhận được và metadata, không coi phần cắt là bản tin hợp lệ; Task 2/4.

## Baseline đã xác minh

- 282 test + 9 subtest đạt bằng môi trường .test-envs/n42-py312 trên worktree mới; có 2 warning thư viện.
- UDP consumer mặc định tắt, chỉ log khi không có handler. REST/import-file/tailer đưa vào ingest_queue chưa có consumer.
- SyslogReceiverServer đã nhận queue tùy chọn: có thể nối mà không sửa public RawEvent.
- persist_cisco_event_v2 và persist_juniper_event_v2 là công cụ validation: đã có raw-first nhưng chưa là runtime raw-before-parse/recovery tổng quát.
- Mapping Cisco hiện tạo event_type dạng cisco.link_status, attributes interface/state; correlation yêu cầu interface_state_change và interface_name/interface_state/interface_layer.
- project_pending_event cần device_id và source_metadata.normalization_schema_version/parser_revision; không được coi DTO parser là đủ điều kiện gọi rule.
- Có PostgresCoveragePublisher và kiểm tra coverage bảo thủ. pending/failed raw có thể chặn coverage; không sửa publisher để bỏ qua lỗi.
- Compose app chưa expose UDP hoặc cấu hình normalizer. API backend hiện chưa đăng ký route GET events mà frontend mong đợi.
- Chưa đối chiếu ticket Jira/owner/DoD do truy vấn Rovo trước đó hết credit. Không suy trạng thái ticket từ test xanh.

## Phạm vi và thứ tự

Mốc A (Task 1–4): ba nguồn -> parser -> DB, lỗi có truy vết và phục hồi.
Mốc B (Task 5–6): adapter/coverage đủ bằng chứng -> correlation -> chạy lab.
Mốc C: API query + dashboard là kế hoạch tiếp theo, không gộp phát triển UI vào thay đổi M1/M2 này.

## Task 1: Đóng hợp đồng adapter và nguồn dữ liệu

**Files:** Create app/pipeline/contracts.py, app/pipeline/source_context.py, app/pipeline/storage_mapping.py, app/pipeline/__init__.py; test tests/test_normalization_mapping.py. Đọc các contract trong Spec; không sửa chúng.

**Interfaces dự kiến:**
- SourceContext: scope, device_id tùy chọn, source_timezone, parser_revision, bằng chứng clock/year và căn cứ interface layer. Resolver chỉ dùng inventory/cấu hình lab đã xác minh; không tạo device từ hostname/IP tùy tiện.
- map_normalized_event(raw: RawEvent, event: AlertEvent, *, context: SourceContext) -> MappedNormalization. Kết quả gồm trạng thái raw, lý do, event row tùy chọn; không truy cập DB.
- EventReceipt(raw_id: UUID, received_at: datetime, scope: str) là envelope nội bộ sau raw commit; không thay public RawEvent.

- [ ] Đối chiếu AC-01/02, mapping existing, nullable fields và phạm vi vendor; ghi bảng input/expected cho Cisco XR/IOS/Nexus, Juniper, RFC3164 Linux/Huawei/generic.
- [ ] Test parsed/partial/fallback; PRI thiếu giữ None; không gán mức severity mới ở adapter.
- [ ] Test chuyển link state đã chứng minh sang interface_state_change, interface_name, interface_state; phân biệt physical/protocol theo chữ ký đã xác minh. Thiếu hoặc mâu thuẫn giữ partial/diagnostic.
- [ ] Test event_type không biết -> NULL và attributes nghiệp vụ rỗng; metadata truy vết parser lưu riêng. Với loại ngoài LinkFlap chỉ bàn giao type đã có contract.
- [ ] Test missing inventory -> device_id NULL; thiếu căn cứ inference -> time_status unknown/event_time NULL. Cấu hình nguồn đáng tin mới được tạo time_inference đầy đủ theo contract.
- [ ] Triển khai mapper, tận dụng logic parser/mapping hiện có; không sửa công cụ validation để tránh phá evidence cũ.
- [ ] Chạy pytest tests/test_normalization_mapping.py tests/test_correlation_input.py tests/test_event_contract.py tests/parsers -q.

**Điều kiện qua:** mapping dựng được project_pending_event; input đủ bằng chứng được classify_link_flap_input trả APPLY, thiếu bằng chứng trả diagnostic đúng. Owner BE1/BE2/BE3 xác nhận policy source identity/time/layer trước khi bật correlation live.

## Task 2: Writer raw-first và khôi phục receipt

**Files:** Create app/store/normalization.py; tests/test_normalization_store.py, tests/test_normalization_store_integration.py.

**Interfaces:** NormalizationStore.append_raw(raw: RawEvent, *, raw_id: UUID, scope: str) -> EventReceipt; load_pending(scope: str, limit: int) -> list[EventReceipt]; finalize(receipt: EventReceipt, mapped: MappedNormalization) -> None. Các thao tác DB đồng bộ chạy ở writer thread riêng, không chặn asyncio loop; không chia sẻ connection đồng thời.

- [ ] Test append commit raw pending trước khi normalizer được gọi; hệ thống cấp stable raw_id trước lần ghi đầu tiên.
- [ ] Test finalize ghi event và cập nhật creator locator/raw status trong cùng transaction, đúng received_at/scope và FK Storage v2.
- [ ] Test fallback chỉ raw failed + lý do, không tạo event. Giữ cả source metadata, received_at, channel, truncation và original size.
- [ ] Với raw UTF-8 hợp lệ giữ chuỗi nguyên trạng. Với NUL/bytes không biểu diễn được trong PostgreSQL TEXT, dùng biểu diễn base64 có đánh dấu encoding trong metadata hiện có và test decode khôi phục đúng byte; thống nhất representation với BE2 trước triển khai phần này.
- [ ] Test mất kết nối sau commit: đọc lại raw_id/locator trước retry, không INSERT mới; rollback giữa finalize còn raw pending và chưa có event dở dang.
- [ ] Test restart load_pending xử lý lại cùng receipt. Chuẩn bị event UUID ổn định theo receipt khi retry; xác minh scope trước upsert/read-back.
- [ ] Triển khai SQL tham số hóa, connection lifecycle và retry classification; không tự CREATE/ALTER schema lúc khởi động app.
- [ ] Chạy unit test và DB integration trên database lab được tạo riêng bằng fixture; skip vì thiếu DB được báo là chưa kiểm chứng.

**Điều kiện qua:** raw đã commit luôn truy được sau lỗi/restart; cùng receipt không nhân đôi event; transaction thật qua FK/deferred trigger.

## Task 3: Nối ba nguồn vào runtime chung

**Files:** Create app/pipeline/runtime.py, app/workers/normalization.py; modify app/main.py, app/api/ingest.py; tests/test_normalization_runtime.py; cập nhật tests/test_api_ingest.py/test_udp_ingestion.py/test_file_tailer.py theo dependency injection.

**Interfaces:** NormalizationRuntime.start() / stop(); runtime.queue: asyncio.Queue[RawEvent]; runtime.snapshot() -> dict. NormalizationWorker nhận store, mapper, source-context resolver, và normalizer callable mặc định normalize_raw_event(raw, *, source_timezone=None).

- [ ] Viết test integration lifecycle nhận UDP, REST, file import, tailer: mỗi input tới cùng handler, giữ channel/IP/received_at và raw payload.
- [ ] Tạo queue theo application lifespan; API lấy runtime queue từ request.app.state thay vì dùng queue global làm nguồn chính. Giữ contract HTTP hiện hành; điều chỉnh fixture thay vì để test vô tình bỏ qua lifespan.
- [ ] Truyền queue vào SyslogReceiverServer và FileTailer. Trong chế độ pipeline chỉ có worker normalization rút queue; không chạy thêm consumer log trên cùng queue.
- [ ] Worker append_raw commit trước rồi normalize/finalize. Cho phép inject fake store để unit test không cần DB; chỉ test parsed không được bỏ qua fallback.
- [ ] Test receiver tắt nhưng REST/file vẫn có worker; timezone được đọc ngoài nhánh enable_udp; cấu hình lỗi fail startup rõ ràng.
- [ ] Dừng theo thứ tự: ngừng nhận HTTP/producer, dừng UDP/tailer, drain queue hữu hạn, đóng worker và DB. Dùng try/finally bảo vệ cả lỗi startup sau khi bind socket.
- [ ] Chạy pytest tests/test_normalization_runtime.py tests/test_api_ingest.py tests/test_udp_ingestion.py tests/test_file_tailer.py -q.

**Điều kiện qua:** ba nguồn đều tạo raw/event trên test DB, ứng dụng tắt không còn task/socket sống; không có hai consumer tranh queue.

## Task 4: Chống mất dữ liệu âm thầm và quan sát vận hành

**Files:** Modify app/workers/normalization.py, app/pipeline/runtime.py; create app/api/pipeline_health.py; tests/test_normalization_failure.py, tests/test_pipeline_health.py.

**Policy đề xuất:** DB tạm lỗi retry exponential 0.25/0.5/1/2/4 giây, cap 5 giây, giữ cùng receipt; sau 5 lần chuyển degraded và tiếp tục giữ/retry có giới hạn bộ nhớ. Không retry parse fallback như lỗi DB. Lỗi SQL/schema không transient: dừng nhận mới và báo unavailable, để pending bền vững phục hồi. Các giá trị là lựa chọn triển khai, không KPI nghiệm thu.

- [ ] Test outage trước raw commit: giữ item in-flight trong RAM, không task_done giả thành công; queue có giới hạn, REST đầy trả 503, UDP drop tăng counter/gap. Kill trước raw commit vẫn có thể mất dữ liệu: ghi rõ giới hạn RAM/UDP.
- [ ] Test outage sau raw commit: restart xử lý pending, không nhân đôi event; nhận lại kết quả commit khi lỗi ACK DB.
- [ ] Test poison input -> raw failed + diagnostic rồi xử lý bản tiếp theo; lỗi hệ thống không bị nuốt dưới dạng parse fallback.
- [ ] Snapshot có queue depth, in-flight, raw committed, normalized success/partial/failed, DB retry/error, UDP drops và worker state. Phân biệt liveness với readiness/degraded; không đưa payload/DSN vào health.
- [ ] Shutdown hết timeout: raw pending bền vững được giữ; item chưa commit phải có counter và log mất dữ liệu/gap rõ ràng. Không tuyên bố zero loss qua process kill.
- [ ] Chạy pytest tests/test_normalization_failure.py tests/test_pipeline_health.py tests/test_normalization_store_integration.py -q.

**Điều kiện qua:** không còn nhánh handler exception rồi âm thầm bỏ item; số nhận/commit/failed/drop/in-flight đối soát được.

## Task 5: Coverage và bàn giao correlation

**Files:** Create app/pipeline/coverage.py; modify app/pipeline/runtime.py; reuse app/workers/coverage_publisher.py; tests/test_normalization_coverage.py, tests/test_ingest_correlation_integration.py.

**Interfaces:** NormalizationCoverage.snapshot(now_utc: datetime) -> CoverageProof; publish qua PostgresCoveragePublisher hiện có sau commit, scope riêng, không ghi đè details.inflight.

- [ ] Dựng barrier theo timestamp/sequence lượt nhận, pending DB và in-flight; snapshot không suy ingress_drained chỉ từ queue.empty().
- [ ] Test commit ordering: coverage không vượt item cũ chưa finalize; backlog/retry/raw failed/UDP drops/receiver chết tạo unsafe hoặc gap đúng policy.
- [ ] Test idle receiver còn sống có thể tiến cutoff sau barrier; restart giữ gap epoch và safe_since. Heartbeat chu kỳ lab 1 giây, freshness theo contract hiện có.
- [ ] Không đặt clock_verified=true/clock_margin_ms=0 để worker chạy. Nhận bằng chứng clock/source inventory đã xác minh; thiếu thì giữ waiting_coverage và công bố lý do.
- [ ] Test chuỗi sáu quan sát luân phiên UP/DOWN, năm chuyển trạng thái trong 60 giây, cùng device/interface/layer đã xác minh -> worker tạo một alert và evidence đúng locator.
- [ ] Test thiếu device/layer/time -> diagnostic; scope replay không ảnh hưởng live; gửi thêm raw vào receipt/event đã finalize không xử lý lại event.
- [ ] Test raw failed có thể chặn publisher hiện tại: giữ fail-closed. Cơ chế giải quyết/quarantine và mở đoạn coverage mới cần owner chốt; không bỏ điều kiện raw backlog để demo thành công.
- [ ] Chạy pytest tests/test_normalization_coverage.py tests/test_ingest_correlation_integration.py tests/test_coverage.py tests/test_worker_restart.py tests/test_worker_retry.py -q trên DB lab.

**Điều kiện qua:** không cần seed event trực tiếp để có alert; test gửi qua adapter thật. Timer không tự hồi phục alert qua đoạn mất dữ liệu hoặc clock không xác minh.

## Task 6: Compose và bằng chứng chạy lab

**Files:** Create docker-compose.pipeline.yml (override lab), tests/test_pipeline_compose.py, tools/smoke_normalization_pipeline.py. Chỉ sửa docker-compose.yml tối thiểu nếu override không biểu diễn được; không thay Jenkins/CI.

- [ ] Dùng Compose project lab riêng, volume/cổng riêng; override container_name cố định để tránh đụng n42-app/n42-db hiện có.
- [ ] Bootstrap Storage v2 trên DB mới bằng script hiện có; kiểm tra schema trước runtime. Không dựa vào init-db.sql cũ như bằng chứng schema đã đúng, không mount fresh SQL vào DB đang dùng.
- [ ] Expose UDP lab 127.0.0.1:15514 -> 5514/udp, HTTP 127.0.0.1:18080 -> 8080; chuyển thành cấu hình được. Truyền receiver/normalizer/DSN/source timezone, cùng scope/component cho rule-worker.
- [ ] Đọc DSN/password từ biến môi trường; không lưu credential thật vào override, log hoặc kết quả smoke. Healthcheck kiểm tra dependency/readiness thích hợp.
- [ ] Smoke gửi corpus có ID cho UDP/REST/import/tailer, gồm malformed/Unicode/oversize; đối soát raw, event, diagnostic và kết quả rule. Xuất evidence vào N42-CICD hoặc thư mục evidence được người dùng chọn.
- [ ] Chạy baseline 282 test, test mới, toàn suite backend; Black --check và Flake8 theo cấu hình repo. DB test skip phải ghi riêng, không tính pass.
- [ ] Đo smoke nhỏ trước; sau đó QA phát 200/500/1000 msg/s, mỗi mốc 10 phút, chỉ trên lab. Bài 1000 msg/s 1 giờ theo AC là nghiệm thu riêng; không suy đạt từ burst 500 gói hay unit test.

**Điều kiện qua:** từ môi trường lab sạch chạy được ba nguồn -> DB -> LinkFlap; có lệnh tái lập và đối soát, không can thiệp stack/volume hiện hành.

## Lệnh kiểm thử tham chiếu

Chạy tại worktree; PowerShell:

```powershell
$pipelinePython = 'C:\Projects\vnpt\.test-envs\n42-py312\Scripts\python.exe'
& $pipelinePython -m pytest tests/test_udp_ingestion.py tests/test_udp_buffer_preflight.py tests/test_api_ingest.py tests/test_file_tailer.py tests/test_parser.py tests/parsers tests/test_event_contract.py -q --tb=short
& $pipelinePython -m pytest -q --tb=short
```

DB integration dùng N42_TEST_DB_DSN trỏ server lab riêng; fixture có CREATE/DROP DATABASE nên phải kiểm tra đích lab trước chạy. Không in DSN ra terminal. Lệnh Compose chính xác bổ sung trong Task 6 sau khi có override và xác nhận cấu hình, không hướng người dùng chạy một file chưa tồn tại.

## Điểm cần đóng trước triển khai phần tương ứng

1. Ticket/owner/AC: BE1 phụ trách nguồn nhận; BE2 raw-first/normalizer/storage; BE3 xác nhận projection/coverage; QA test/evidence. Chưa tự gán tiến độ Jira.
2. Inventory lab, múi giờ/năm và clock evidence: thiếu vẫn làm được Mốc A với diagnostic, chưa công bố Mốc B tích hợp thành công.
3. Chốt representation raw binary/NUL và cách xử lý raw failed gây gap. Không đổi DDL hoặc quy tắc coverage để lách thiếu dữ liệu.
4. RFC5424 tổng quát/Fortinet, thay đổi fallback severity, tăng trần parser là thay đổi hành vi độc lập. Giữ fallback có lý do trong đợt tích hợp; đưa thành task riêng khi scope vendor/contract được xác nhận.
5. Quy tắc semantic dedup các lượt nhận độc lập chưa chốt: không gộp chỉ vì cùng chuỗi, không làm mất quan sát UP/UP hoặc burst thật.

## Sau Mốc B

Lập kế hoạch riêng N42-67/query và N42-34/dashboard: GET danh sách/chi tiết theo N42-62, kiểm tra locator event_timestamp API với received_at lưu trữ, chạy frontend ở API mode và không lấy dữ liệu mock làm bằng chứng. Hoàn thiện target POST/ACK cũng là task API riêng; không đổi route hiện hành âm thầm.

## Handoff

Đề xuất thực hiện tuần tự trong phiên hiện tại bằng executing-plans, từng task có kết quả test và diff để review. Đây mới là kế hoạch; chưa triển khai mã, chưa chạy stack lab hay migration. Bắt đầu bằng Task 1 rồi Task 2; ưu tiên chứng minh raw-first và recovery trước khi nối nguồn thật vào writer.

## Kết quả triển khai ngày 14/12/2026

Phần triển khai và kiểm chứng sau đây cập nhật trạng thái của kế hoạch ở trên:

- Đã thêm adapter chung, writer raw-first, queue theo lifecycle, retry/recovery và pipeline health. Chế độ DB bật bằng `N42_ENABLE_NORMALIZATION=true` và bắt buộc có `N42_DATABASE_DSN`; chế độ logging cũ vẫn được giữ khi chưa bật.
- Raw được commit trước parse. `raw_id` ổn định cũng là ID event do writer tạo; retry đọc lại receipt trước finalize. Bytes lỗi/NUL được lưu base64 có metadata để phục hồi đúng bytes, không đổi DDL. Raw `failed` không tạo event và giữ coverage unsafe.
- UDP, REST, file import và file tailer dùng một queue/worker trong chế độ DB. Consumer logging cũ không tranh queue với worker DB.
- Giới hạn route hiện hành: raw message tối đa 65.535 UTF-8 bytes, file import 10 MiB; middleware chặn cả request chunked quá lớn. ACK hiện hành vẫn chỉ xác nhận enqueue, không đổi sang contract persisted của route đích.
- Bản chiếu dùng type/schema contract 001. Không mặc định lớp physical cho Vlan/Loopback/Bundle/subinterface, không chứng nhận time inference khi inventory thiếu hoặc có timezone rỗng. Device phải tồn tại trong inventory đã xác minh và bảng devices; runtime không tự tạo identity.
- Coverage theo prefix đã commit, bao gồm item in-flight, không cần queue rỗng hoàn toàn. Startup ghi gap trước khi bật producer. Clock proof phải có reference, margin và hạn xác minh còn hiệu lực; thiếu thì giữ unsafe. Gap/failed raw không được tự xóa chỉ để timer chạy.
- Review độc lập đã phát hiện và xác nhận sửa các vấn đề lớp interface, RAM còn lại khi worker failed và coverage khi stream liên tục.

**Bằng chứng:** backend 625 passed / 158 skipped / 3.186 subtests passed; bộ DB cuối 17 passed, gồm smoke HTTP/UDP/file thật, UDP -> một LinkFlap alert/sáu evidence và reconnect sau mất phản hồi commit không tạo trùng. Bộ DB rộng hơn trước đó 111 passed. Skip trong backend không được tính là đã kiểm chứng. Black/Flake8 trên file sửa, diff check và secret scanner đạt.

Compose độc lập `docker-compose.pipeline.yml` đã validate; bootstrap trên project/volume lab mới tạo đúng 9 bảng Storage v2, role ứng dụng không có superuser/createdb/delete raw và ghi raw được. Chưa build/chạy app container từ Compose; app đã được kiểm chứng qua Uvicorn/HTTP thật bằng Python 3.12 trên host. Chưa đo KPI 1.000 msg/s một giờ hoặc kiểm chứng network blackhole; shutdown timeout không phải giới hạn tuyệt đối nếu I/O hệ điều hành treo.

### Chạy lab riêng

Chạy tại worktree bằng PowerShell. Các lệnh sau tạo mật khẩu **lab mới** trong môi trường phiên hiện tại; không dùng credential hệ thống đang vận hành:

```powershell
New-Item -ItemType Directory -Force scratch/pipeline-lab | Out-Null
'[]' | Set-Content scratch/pipeline-lab/sources.json
$env:N42_LAB_DB_PASSWORD = [guid]::NewGuid().ToString('N')
$env:N42_LAB_APP_PASSWORD = [guid]::NewGuid().ToString('N')
$env:N42_LAB_APP_DSN = "host=db dbname=n42_pipeline user=n42_pipeline_app password=$env:N42_LAB_APP_PASSWORD"
$env:N42_LAB_SOURCE_INVENTORY = './scratch/pipeline-lab/sources.json'
docker compose -p n42-pipeline -f docker-compose.pipeline.yml up -d --build db app
Invoke-RestMethod http://127.0.0.1:18080/api/pipeline/health
```

Giữ lại cấu hình mật khẩu lab an toàn nếu dùng lại volume; tạo giá trị mới ở mỗi phiên không đổi được mật khẩu của volume đã bootstrap. Không dùng lệnh xóa volume để xử lý lỗi thông thường.

Inventory rỗng cho phép nhận/chuẩn hóa/lưu với diagnostic, chưa cho phép coverage xác minh và tạo alert. Để chạy rule, seed thiết bị/rule đã chốt vào DB lab và khai báo nguồn trong JSON dạng danh sách, mỗi entry có `channel`, `source_ip`, `device_id`, `hostname`, `reference`, `timezone_name` rõ ràng; inference thêm `reference_year`; clock proof cần `clock_margin_ms` và `verified_until` ISO có timezone. Không sao chép bằng chứng clock giả từ fixture sang live. Sau khi dữ kiện hợp lệ, bật worker bằng cùng file Compose và thêm `--profile rule`.

Health: `GET /api/pipeline/health`; HTTP lab 18080, UDP lab 15514. Công cụ `tools/smoke_normalization_pipeline.py` dùng `N42_SMOKE_DB_DSN` trỏ DB lab để đối soát ba receipt sau khi gửi dữ liệu giả lập, không chạy migration. API query/dashboard và target POST/ACK vẫn thuộc mốc tiếp theo.
