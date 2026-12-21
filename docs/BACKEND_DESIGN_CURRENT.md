# Thiết kế kỹ thuật backend N4.2 theo codebase hiện tại

**Mã tài liệu:** N42-BE-DESIGN-CURRENT  
**Phiên bản khảo sát:** checkout `telecom-alert-correlation-n42-ingestion-normalization`, nhánh `feature/ingestion-normalization-integration`, ngày 15/12/2026  
**Trạng thái:** mô tả thiết kế đã thể hiện trong mã nguồn; không thay thế biên bản nghiệm thu hoặc trạng thái Jira.

## Phạm vi và nguyên tắc đọc

Tài liệu mô tả toàn bộ backend trong `app/`, schema và cấu hình chạy kèm theo checkout nêu trên. Mỗi module trình bày trách nhiệm, cách hiện thực, ranh giới dữ liệu và cách code xử lý các tình huống khó. Các feature có cờ `N42_ENABLE_*` chỉ hiện diện ở runtime khi cờ tương ứng được bật. `docker-compose.pipeline.yml` là cấu hình lab tích hợp rõ nhất; `docker-compose.yml` có nhiều profile và không tự động bật toàn bộ pipeline. Những tính năng chỉ có trong tài liệu mục tiêu mà không có trong mã sẽ không được coi là đã triển khai.

Luồng dữ liệu triển khai được tóm tắt như sau:

```mermaid
flowchart LR
  UDP[Syslog UDP] --> Q[Hàng đợi hữu hạn]
  REST[REST / file import] --> Q
  FILE[File tailer] --> Q
  Q --> N[NormalizationRuntime]
  N --> RAW[(raw_syslogs)]
  RAW --> PARSE[Parser và mapper]
  PARSE --> EV[(events hypertable)]
  N --> COV[(pipeline_runtime_status)]
  EV --> RULE[Correlation poller]
  COV --> RULE
  RULE --> STATE[(rule_group_states)]
  RULE --> ALERT[(alerts / evidence / history)]
  EV --> READ[Read API và event stream]
  ALERT --> READ
```

Đây là luồng khi bật `N42_ENABLE_NORMALIZATION=true`. Code còn giữ đường ghi batch `BatchInsertWorker` cũ, nhưng `app/main.py` từ chối bật đồng thời batch writer và normalization runtime để tránh hai consumer tranh cùng nguồn và hai chính sách ghi khác nhau. Rule worker chạy bằng tiến trình riêng `python -m app.workers.correlation_poller`, không chạy ngầm trong FastAPI.

## M1 — Tiếp nhận Syslog và các adapter đầu vào

Module tiếp nhận là `app/receiver/` và `app/api/ingest.py`. UDP mặc định lắng nghe cổng 5514, dùng `asyncio.DatagramProtocol`, nhận dấu thời gian UTC và địa chỉ peer, đóng gói `RawEvent` rồi `put_nowait` vào queue. Callback không parse hoặc truy cập cơ sở dữ liệu, nhờ đó không giữ vòng lặp I/O trong một truy vấn chậm. Queue mặc định có sức chứa 10.000 phần tử; số drop do đầy queue được đếm riêng. Datagram rỗng bị bỏ; payload lớn hơn 8.192 byte mặc định được cắt, gắn `payload_truncated` và kích thước gốc. `SO_RCVBUF` được yêu cầu ở mức 4 MiB và code ghi lại giá trị hệ điều hành thực cấp, vì socket buffer có thể bị kernel giới hạn. UDP vốn không có ACK hoặc backpressure tới sender nên các bộ đếm ứng dụng không chứng minh được không mất gói ở tầng mạng.

REST `POST /api/v1/events/ingest` kiểm tra kích thước tối đa 65.535 byte, nhận token thiết bị khi device cache đang hoạt động và đưa raw vào queue. HTTP 201 cùng `event_id` là **xác nhận đã enqueue trong RAM**, chưa phải cam kết ghi DB; queue đầy trả 503. `POST /api/v1/events/import-file` đọc tối đa 10 MiB, tách dòng, loại dòng rỗng, NUL, quá dài hoặc UTF-8 sai, và báo vị trí dòng lỗi. Số `success` của import cũng chỉ là số dòng vào queue. Middleware `IngestBodyLimit` và các model request bổ sung kiểm soát đầu vào. `FileTailer` theo dõi file lab, đọc theo chunk và giới hạn lượng đọc mỗi lượt, giữ dòng dở, xử lý rename rotation; đường dẫn được resolve và kiểm tra nằm trong thư mục cho phép. Offset chỉ ở RAM, nên restart tuân theo `from_beginning` và cần được hiểu như một chính sách replay, không phải checkpoint bền vững.

Vấn đề chính của adapter là phải giữ nhận nhanh trong khi tải downstream biến động. Cách giải quyết đã áp dụng là giới hạn queue, chính sách drop/backpressure theo kênh, giới hạn kích thước trước enqueue và telemetry riêng. Vấn đề payload bị cắt có thể tạo sự kiện sai được xử lý ở parser bằng fallback với `parse_error=payload_truncated`, thay vì coi bản tin bị cắt là trạng thái thiết bị hợp lệ. Mã liên quan: `app/receiver/protocol.py`, `server.py`, `file_tailer.py`, `app/api/ingest.py`.

### Hợp đồng tiếp nhận và thời điểm xác nhận

| Kênh | Dữ liệu được chốt ở adapter | Phản hồi khi thành công | Xử lý khi không thể enqueue |
| --- | --- | --- | --- |
| UDP | `payload: bytes`, IP peer, `received_at` UTC, `channel=udp`, thông tin cắt payload | Không có ACK ở giao thức UDP | Tăng `udp_queue_full_drops`; datagram bị bỏ. |
| REST ingest | Raw UTF-8, IP request, thời điểm nhận, ID receipt, danh tính thiết bị đã xác thực nếu có | HTTP 201 với ID và giờ nhận; mức bảo đảm là **đã vào RAM** | HTTP 503; không được trả 201. |
| REST import | Mỗi dòng hợp lệ thành một `RawEvent(channel=file)` | HTTP 200 với tổng số dòng, số dòng vào queue, số lỗi và `error_lines` | Dòng bị đánh lỗi; các dòng còn lại vẫn được xét. |
| File tailer | Dòng hoàn chỉnh, nguồn file, offset nội bộ và trạng thái rotation | Không có HTTP ACK | Chính sách `backpressure` hoặc `drop`; metrics ghi lượng bị bỏ. |

`RawEvent` là dataclass bất biến có `payload`, `source_ip`, `received_at`, `channel`, `payload_truncated` và `original_payload_size`. `IngressEnvelope` bọc thêm `authenticated_device_id`, `auth_method` và `receipt_id` cho các kênh cần giữ căn cứ xác thực. Tách dữ liệu transport khỏi kết quả parse giúp cùng một pipeline nhận UDP, REST và file mà không để adapter quyết định `event_type` hoặc `severity`.

Đầu vào HTTP được giới hạn **trước** khi JSON/multipart parser tiêu thụ toàn bộ body: middleware đặt trần 1 MiB cho ingest và $10\,\mathrm{MiB}+65{,}536$ byte cho import, đồng thời đếm body thực nhận để xử lý trường hợp `Content-Length` không đáng tin. Nội dung syslog sau decode còn bị chặn ở 65.535 byte, file ở 10 MiB. `RequestValidationError` được xuất bằng JSON ASCII để một ký tự surrogate lỗi trong request không làm chính handler báo lỗi khi mã hóa thông điệp 422.

### Vòng đời UDP và file

`SyslogReceiverServer.start()` tạo datagram endpoint, thử đặt `SO_RCVBUF`, kiểm tra kích thước socket thực tế rồi công bố trạng thái. `stop()` đóng transport khi ứng dụng dừng. Dữ liệu rỗng, IP peer không hợp lệ, thiết bị bị vô hiệu hóa hoặc IP không nằm trong allowlist được ghi ở các nhánh telemetry riêng. Giới hạn datagram được áp **sau** kiểm tra nguồn; payload quá giới hạn vẫn có thể được lưu dưới dạng raw bị cắt để điều tra, nhưng sẽ không được tính là một quan sát chuẩn hóa hợp lệ.

`FileTailerConfig` kiểm tra tính hữu hạn của khoảng poll, giới hạn line/chunk/byte mỗi lượt, encoding, IP nguồn, mode rotation và đường dẫn. Với `allowed_dir`, đường dẫn tuyệt đối đã resolve phải nằm dưới thư mục cho phép. Mode mặc định `rename` theo file identity và đọc vét file cũ; mode `rename_or_truncate` phục vụ copytruncate nhưng code thừa nhận không thể chứng minh không sót dòng nếu truncate rồi ghi bù đủ nhanh giữa hai lượt poll. Đây là giới hạn quan sát của polling, không thể loại bỏ chỉ bằng thay đổi parser.

## M2 — Parser, chuẩn hóa và nhận diện nguồn

`app/receiver/consumer.py` định tuyến bản tin có dấu hiệu Cisco IOS/IOS XR/Nexus tới `CiscoNormalizer`, Juniper tới `JuniperNormalizer`, còn lại tới parser RFC 3164. Nhận diện vendor xét cả marker trong bản tin lỗi header/timestamp để tránh gán nhầm facility và severity của parser chung. Parser dùng múi giờ nguồn khi bản tin không tự mang timezone; Cisco và Juniper có xử lý timestamp thiếu năm, rồi đưa thời gian về UTC. Payload không giải mã được hoặc bị cắt tạo fallback có chẩn đoán, không tạo ra một sự kiện có độ tin cậy giả. `app/pipeline/storage_mapping.py` chuyển `AlertEvent` sang hàng `events`, tách `time_status` (`parsed`, `inferred`, `unknown`), `normalization_status` (`success`, `partial`) và danh sách diagnostics. Bản tin không thể tạo event vẫn giữ raw với `parse_status=failed`.

Danh tính nguồn do `SourceInventory` hoặc `DeviceRegistryCache` cung cấp. Với API, ID thiết bị được chốt ở thời điểm xác thực và đi cùng `IngressEnvelope`; với UDP, cache tra IP nguồn; với file, cache tra hostname sau parse. Thiết bị không active hoặc chưa bật kênh tương ứng được ghi chẩn đoán và không gán `device_id`. Mapping giữ `correlation_scope` (`live` hoặc replay) để các phiên phân tích không trộn trạng thái. Kiểu/độ dài cột được kiểm tra trước INSERT; giá trị vượt giới hạn trả trạng thái failed thay vì để lỗi DB lặp vô hạn. Mã liên quan: `app/receiver/consumer.py`, `app/services/{parser,cisco_parser,juniper_parser}.py`, `app/pipeline/{source_context,storage_mapping}.py`.

### Tách kết quả parse và kết quả đủ điều kiện cho rule

Một parser nhận ra cú pháp syslog chưa có nghĩa đã chứng minh được danh tính thiết bị, thời gian nguồn hoặc lớp interface. Mapper gắn `normalization_schema_version=1` và `parser_revision`, đồng thời đưa các kết quả chuyên biệt vào `attributes`/`source_metadata`. Với sự kiện `link_status`, `event_type=interface_state_change`; trường `interface`, `state` được đổi thành `interface_name`, `interface_state`. `interface_layer` được suy từ mnemonic/định dạng interface của Cisco, marker Juniper khi danh tính đã rõ, hoặc cấu hình nguồn; nếu vẫn chưa có căn cứ, mapper ghi `AMBIGUOUS_INTERFACE_LAYER`.

`time_status=parsed` chỉ dùng khi timestamp thực sự do nguồn cung cấp. `inferred` đòi nguồn nhận diện được, múi giờ và năm tham chiếu có căn cứ, phép chuyển đổi UTC duy nhất và timestamp xuất hiện trong raw; metadata giữ `source_timestamp`, `context_reference`, `resolved_event_time`, `clock_check_passed` và các thành phần bổ sung. Trường hợp không thỏa, `event_time=NULL`, `time_status=unknown` và có `UNKNOWN_EVENT_TIME`. Nếu đồng hồ thiết bị bị đánh dấu không hợp lệ, mapper hủy event time đã suy trước đó. Như vậy giờ nhận `received_at` không được tráo thành giờ xảy ra sự kiện chỉ để rule tiếp tục chạy.

| Kết quả mapper | Hàng `raw_syslogs` | Hàng `events` | Ý nghĩa đối với downstream |
| --- | --- | --- | --- |
| `success` | Có locator tới event | Được tạo, `normalization_status=success` | Có thể xét điều kiện rule, nhưng vẫn phải qua guard của rule. |
| `partial` | Có locator tới event | Được tạo, `normalization_status=partial` | Giữ diagnostics; rule chỉ nhận nếu các trường và proof của chính rule đủ. |
| `failed` | Có lý do lỗi, không có locator | Không tạo | Raw vẫn được giữ cho điều tra/khôi phục; coverage coi failed raw là backlog cần xử lý có kiểm soát. |

`NormalizedEvent` dùng cho worker là projection bất biến từ event **đã commit**, với validator yêu cầu UTC có timezone, scope `live` hoặc `replay:<UUID>`, và tính nhất quán giữa `time_status`/`event_time`. Parser output đơn lẻ không được coi là projection hợp lệ cho rule. Việc phân loại tiếp tục ở `classify_rule_input`: `APPLY`, `NOT_APPLICABLE`, `INVALID_FOR_RULE`, `DEFER`. Ví dụ event chưa tới cutoff được defer; thiếu device/interface/time proof là invalid cho LinkFlap; khác scope hoặc loại event là không áp dụng. Ranh giới này ngăn sự kiện `partial` bị hiểu chung là hợp lệ hoặc không hợp lệ cho mọi luật.

## M3 — Hàng đợi, pipeline bền vững và coverage

`NormalizationRuntime` dùng một `ReceiptQueue` hữu hạn và một `ThreadPoolExecutor(max_workers=1)` cho các thao tác psycopg2 đồng bộ. Hàng đợi theo dõi cả phần tử đang xử lý (`pending`), nên mốc raw sớm nhất chưa commit không bị mất khỏi phép tính coverage khi worker đã `get()` nó. Trình tự xử lý là: lấy raw từ queue, ghi `raw_syslogs` với `parse_status=pending`, chuẩn hóa, rồi trong một transaction chèn `events` và cập nhật raw thành `success`/`partial`, hoặc chỉ cập nhật raw thành `failed`. `task_done()` chỉ xảy ra sau trạng thái cuối bền vững. Khi khởi động, runtime lấy advisory lock theo scope và xử lý lại raw `pending` trong DB trước khi nhận công việc RAM mới. Nếu DB mất kết nối, runtime đánh dấu `degraded`, đóng connection và retry với backoff; `finalize` khóa raw và bỏ qua nếu trạng thái đã được commit, xử lý trường hợp reply commit không rõ. `raw_id` được dùng làm event ID cho bản ghi creator để giữ tính idempotent.

Một vấn đề khó của tương quan theo thời gian là timer không được chạy khi upstream chưa chứng minh đã nhận đủ các event trước mốc quyết định. `NormalizationCoverage` và `PostgresCoveragePublisher` công bố heartbeat, khoảng an toàn, gap epoch, hàng đợi và raw backlog vào `pipeline_runtime_status`. Lượt publish đầu tiên đánh dấu gap; drop, clock lùi hoặc producer chết làm coverage không an toàn. Mốc xử lý nguồn ở rule worker chỉ hợp lệ khi heartbeat tươi, clock được xác minh, không còn backlog/inflight ở trước mốc và không có unresolved gap. Công thức trong `app/services/source_coverage.py` là

$$
t_{\mathrm{cutoff}} = t_{\mathrm{now}} - \Delta_{\mathrm{reorder}} - \Delta_{\mathrm{clock}},
\qquad \Delta_{\mathrm{reorder}} = 3\,\mathrm{s}.
$$

Khi bằng chứng không đủ, code giữ mốc cũ để báo trạng thái nhưng đặt `timer_allowed=false`; mốc cũ không được dùng như giấy phép chạy timer. Vấn đề RAM còn lại khi dừng đột ngột vẫn tồn tại: raw chưa append DB có thể mất. Runtime ghi `shutdown_uncommitted` để lộ rõ giới hạn này. Mã liên quan: `app/pipeline/{runtime,coverage,contracts}.py`, `app/store/normalization.py`, `app/workers/coverage_publisher.py`, `app/services/source_coverage.py`.

Đường batch cũ (`app/workers/batch_insert.py`, `app/store/batch_writer.py`) gom theo batch size/flush interval, retry lỗi vận hành, cô lập hàng lỗi dữ liệu và ghi dead letter/quarantine, đồng thời có bước đối soát commit không rõ. Nó là chế độ thay thế do cấu hình, không phải một giai đoạn nối tiếp sau `NormalizationRuntime`.

### Thứ tự ghi và tính idempotent

```mermaid
sequenceDiagram
  participant A as Adapter
  participant Q as ReceiptQueue
  participant R as NormalizationRuntime
  participant D as PostgreSQL
  A->>Q: put_nowait(RawEvent/IngressEnvelope)
  R->>D: INSERT raw_syslogs(pending)
  D-->>R: EventReceipt(raw_id, received_at, scope)
  R->>R: parse + map
  R->>D: BEGIN; khóa raw; INSERT events nếu có; UPDATE raw; COMMIT
  D-->>R: trạng thái cuối
  R->>Q: task_done()
```

`append_raw` giữ payload gốc theo UTF-8 khi hợp lệ; byte không decode được hoặc có NUL được mã hóa base64 vào cột TEXT, với `payload_encoding` trong source metadata để khôi phục chính xác. Lần nhận được phân biệt bằng `raw_id`; cùng payload không mặc nhiên là cùng một sự kiện. `finalize` khóa receipt bằng `FOR UPDATE`, kiểm tra receipt từ DB trùng với đầu vào, và chỉ xử lý khi còn `pending`. Khi commit thành công nhưng caller không nhận được reply, retry thấy raw đã có trạng thái cuối và dừng, tránh chèn event lần hai. Đối với `live` và khi bật event stream, outbox event được thêm trong cùng transaction chốt normalization.

Runtime dùng một connection owner theo scope bằng advisory lock, ngăn hai instance cùng xử lý raw của cùng scope. Executor một thread giữ thứ tự các lệnh DB từ pipeline này, còn các API khác có connection riêng. `load_pending` đọc tối đa 100 raw mỗi lượt lúc phục hồi. Sau khi hàng pending cũ hết, `_recovered=true` mới cho coverage coi hàng đợi đã được rút sạch theo chế độ bình thường. Việc chuyển sang `degraded` chỉ áp dụng cho `OperationalError`/`InterfaceError`; lỗi dữ liệu khác làm runtime `failed` với `last_error` có loại lỗi và stage, đồng thời giữ raw đã commit để xử lý tiếp sau restart.

### Chứng minh nguồn đã đi qua mốc an toàn

Coverage không phải là số event đã tương quan. Nó là bằng chứng rằng upstream đã nhận, chuẩn hóa và chốt tất cả raw đến một mốc `received_at` nhất định. `ReceiptQueue.pending` bao gồm cả item worker đang giữ, vì `queue.qsize()` riêng sẽ báo 0 ngay sau `get()` dù DB chưa commit. Khi có pending raw với giờ $t_p$, mốc an toàn cao nhất của queue chỉ có thể nhỏ hơn $t_p$ (code dùng $t_p-1\,\mu\mathrm{s}$). Publisher còn truy vấn DB để tìm `raw_syslogs` `pending/failed` trước mốc; đây là lớp kiểm tra thứ hai chống việc tin nhầm vào trạng thái RAM. Publisher cũng kiểm tra receipt upstream trong `pipeline_runtime_status`, heartbeat, clock proof, monotonicity và `safe_since`/`gap_epoch`. Clock lùi làm publish bị chặn và đánh dấu gap thay vì lùi cutoff đã chứng nhận.

Ngưỡng timer ở rule worker là một mệnh đề đủ điều kiện: heartbeat còn tươi **và** không có raw backlog/inflight ở trước cutoff **và** không có gap chưa giải quyết **và** đồng hồ được chứng minh. `advance_source_cutoff` trừ delay sắp xếp 3 giây và sai số clock đã công bố; nếu bất kỳ mệnh đề nào không đúng, `timer_allowed=false`. Quyết định này giải quyết trường hợp một sự kiện UP đến chậm sau khi hệ thống đã đóng alert vì tưởng không còn bản tin trong khoảng yên lặng.

### Chế độ batch thay thế

`BatchInsertWorker` cho phép cấu hình `batch_size`, chu kỳ flush, giới hạn buffer, số lần retry/backoff và đường dead-letter fallback. Nó có nhánh cô lập lỗi dữ liệu vĩnh viễn từng item, lưu bản ghi quarantine, phục hồi raw `pending`, đối soát commit không rõ và báo số item chưa bền vững khi shutdown. Chế độ này giải quyết bài toán ghi hàng loạt của luồng cũ nhưng không cung cấp cùng hợp đồng coverage/owner như `NormalizationRuntime`; `main.py` cấm bật cả hai. Tài liệu vận hành phải ghi rõ chế độ nào đang chạy trước khi diễn giải chỉ số pipeline.

## M4 — Lưu trữ, migration và danh mục thiết bị

Schema bootstrap trong `docker/migrations/20261201_n42_storage_v2_fresh.sql` dùng PostgreSQL 16 + TimescaleDB. `events` là hypertable theo `received_at`, chunk một ngày, khóa vật lý `(id, received_at)`. `raw_syslogs` lưu từng lượt nhận gốc; `events` lưu kết quả chuẩn hóa. FK hai chiều dạng trì hoãn và unique creator ràng buộc event với đúng raw tạo ra nó; các cột nhận raw được trigger bảo vệ khỏi sửa/xóa. `event_time` là giờ nguồn khi có căn cứ, có thể NULL; `received_at` là giờ hệ thống nhận. Hai thời gian không được hoán đổi. Các index phục vụ pending correlation, tra theo device/hostname và truy vấn thời gian. `rules`, `rule_group_states`, `alerts`, `alert_events`, `alert_state_history` và `pipeline_runtime_status` lưu cấu hình, checkpoint, kết quả và chứng cứ xử lý. `correlation_scope` đi qua các bảng để tách live/replay.

`DeviceRegistryStore` quản lý danh mục thiết bị, hostname, metadata nguồn, trạng thái, kênh và token; API `/api/v1/devices` hỗ trợ tạo, xem, sửa, xoay token. Cache làm mới định kỳ và dùng snapshot cho xác thực REST/allowlist IP UDP. Token được so khớp qua cache; cờ cấu hình có thể tắt yêu cầu token REST hoặc allowlist UDP. Các thao tác cấu hình thiết bị ghi actor trong API, nhưng `app/api/admin_auth.py` hiện trả cố định `prototype-admin`; đây là điểm nối quyền bản thử nghiệm, chưa phải RBAC hay xác thực người quản trị thực. Khi trình bày bảo mật, không được coi endpoint quản trị đã có phân quyền production.

`docker/init-db.sql` nạp Storage v2, các migration rule/evidence/index và seed khi tạo volume mới. Riêng migration outbox event/alert stream ngày 15/12 được nạp trong `docker-compose.pipeline.yml`, nhưng không được `docker/init-db.sql` gọi trong cấu hình compose chính. Vì vậy bật cờ stream trên DB được tạo bằng compose chính đòi hỏi áp migration tương ứng trước; đây là ranh giới triển khai có thể kiểm tra trực tiếp, không phải tự động bảo đảm. Mã liên quan: `app/store/{database,device_registry}.py`, `app/pipeline/device_cache.py`, `docker/migrations/`, `docker-compose*.yml`.

### Lược đồ và các bất biến dữ liệu

| Đối tượng | Khóa / quan hệ | Bất biến quan trọng |
| --- | --- | --- |
| `devices` | UUID; hostname unique | Metadata nguồn là JSON object; event tham chiếu bằng FK hạn chế xóa. |
| `raw_syslogs` | `raw_id` UUID; locator event `(event_id,event_received_at)` | Một hàng cho một lượt nhận; raw bất biến; `pending/failed` không có locator; creator `success/partial` có locator và cùng thời điểm nhận với event. |
| `events` | PK `(id,received_at)`; FK creator raw trì hoãn | Chỉ lưu normalization `success/partial`; `unknown` phải đi với `event_time=NULL`; JSON metadata/attributes phải là object. |
| `rules` | UUID và unique `(rule_key,version)` | Tối đa một revision enabled cho một rule key; revision đã kích hoạt không được đổi definition tùy tiện. |
| `rule_group_states` | Rule + scope + group values | `state_payload`, checkpoint version, event cuối và deadline tiếp theo phục vụ resume/timer. |
| `alerts` | UUID, rule revision, scope/group | Tách signal và workflow; unique có điều kiện cho alert đang mở cùng nhóm. |
| `alert_events` | Alert + locator event | Evidence thuộc event thực; trạng thái active/inactive cho phép đối soát kết quả trễ. |
| `alert_state_history` | Alert + `state_version` | Ghi lịch sử append-only; version phải theo thứ tự; phục vụ audit và outbox. |
| `pipeline_runtime_status` | Component + scope | Heartbeat, coverage, receipt đang xử lý, owner và row version. |

PK hypertable phải chứa partition key `received_at`; vì vậy một `event_id` đơn lẻ không phải locator vật lý đủ cho FK. Các repository ghi/đọc nội bộ dùng cặp `(id,received_at)` và scope. Migration tạo `event_stream_outbox`/`alert_stream_outbox` tách khỏi bảng nghiệp vụ; sequence là thứ tự công bố của stream, không thay cho `event_time` hay `received_at`. Không thấy migration retention/compression của hypertable được bật trong bootstrap; tác vụ retention trong `main.py` chỉ dọn locator outbox stream theo giờ cấu hình.

### Danh mục thiết bị và giới hạn xác thực

Registry lưu các thuộc tính mở rộng trong `devices.source_metadata`, gồm trạng thái, channel, IP cho phép, timezone/time policy, lớp interface và hash token. Token tạo bằng `secrets.token_urlsafe`, lưu SHA-256 và prefix, chỉ trả token đầy đủ khi tạo thiết bị hoặc rotate. Mutation dùng advisory transaction lock để kiểm tra trùng hostname, IP UDP đang active và token digest trong một vùng tới hạn; sau commit API yêu cầu cache reload ngay. Nếu commit thành công nhưng reload lỗi, API trả 503 kèm thông điệp phải đọc lại trạng thái thiết bị trước khi retry, nhằm tránh tạo trùng do client hiểu nhầm transaction chưa thành công.

Cache xác thực REST bằng token và UDP bằng IP nguồn. IP UDP chỉ là chính sách allowlist lab, không phải bằng chứng mật mã về thiết bị gửi; gói UDP có thể bị giả mạo trong mạng không tin cậy. `N42_REQUIRE_REST_DEVICE_AUTH` và `N42_UDP_ALLOWLIST_ENABLED` là cờ có thể nới chính sách cho môi trường thử nghiệm. Các endpoint tạo/sửa/rotate dùng `require_admin_actor`, nhưng dependency này hiện là stub. Đây là giới hạn bảo mật hiện hữu của backend, cần được ghi rõ khi chuyển từ lab sang môi trường có người dùng thật.

## M5 — Cấu hình luật, registry và dispatcher

`RuleRegistry` tải các revision từ bảng `rules`, kiểm tra định danh, schema cấu hình Pydantic, metadata handler, sự tương thích với checkpoint/receipt còn bắt buộc và chỉ công bố snapshot mới sau khi toàn bộ validation thành công. Điều này ngăn một revision lỗi làm thay đổi nửa chừng tập rule đang chạy. Một `rule_key` chỉ có tối đa một revision bật theo ràng buộc DB; version là phần của identity, không bị âm thầm đổi cấu hình cùng revision. `RuleDispatcher` chọn candidate theo event type và trường bắt buộc. API chỉ đọc `/api/v1/rules`, revisions và revision cụ thể được bật riêng bằng `N42_ENABLE_RULE_READ_API`.

Handler contract trong `app/services/handler_contract.py` quy định `initialize`, `on_event`, `on_time`, `prune`, `can_evict`, schema state, history policy, decision và evidence. Core hiện đăng ký `link_flap/1` và `bgp_peer_down/1`. BGP có handler và schema nhưng `activation_supported=False`; registry buộc revision BGP ở trạng thái draft chưa công bố. Do đó BGP là lõi thuật toán/kiểm thử trong checkout này, không được mô tả như rule đã chạy live. Mã liên quan: `app/services/{rule_registry,rule_dispatcher,handler_contract,rule_bootstrap}.py`, `app/models/{rule_config,bgp_rule}.py`, `app/api/rules.py`.

### Vòng đời một revision

Một row trong `rules` chứa `rule_key`, `version`, `handler_key`, `handler_revision`, `definition`, `alert_severity`, `enabled` và `activated_at`. `RuleRegistry` phân biệt draft (`enabled=false`, `activated_at=NULL`) với revision từng được công bố. Draft được giữ để đọc/kiểm tra nhưng không đi vào dispatcher. Revision được bật phải có thời điểm kích hoạt UTC, handler đã đăng ký, schema definition hợp lệ, subscription và group field phù hợp metadata, chính sách recovery được hỗ trợ và severity. Tập rule thực thi được dựng trong staging; chỉ khi mọi row hợp lệ, snapshot RAM mới đổi.

`RuleRegistry` còn lưu digest nội dung của revision đã công bố. Nếu DB sửa definition dưới cùng `(rule_key,version)` hoặc đổi thời điểm kích hoạt đầu tiên, reload bị từ chối; muốn thay luật phải tạo revision mới. Ràng buộc SQL `uq_rules_one_enabled_revision` chặn hai revision enabled của cùng rule key. `PostgresCorrelationStore.load_rule_registry()` đọc DB trong transaction `REPEATABLE READ`, giữ các revision còn được checkpoint, alert chưa đóng hoặc receipt đang xử lý tham chiếu, và ghi `accepted_registry` vào runtime status trước khi chuyển snapshot RAM. Nếu reload mới lỗi nhưng có accepted snapshot trước đó, code cố giữ publication đã chấp nhận. Điều này giải quyết tình huống operator bật một definition lỗi trong DB khiến worker đang chạy mất khả năng phục hồi trạng thái cũ.

Dispatcher fan-out theo `event_type`. Với mỗi logical rule, nó ưu tiên revision đang sở hữu nhóm/alert tồn tại; nếu chưa có owner, nó chọn revision enabled để tạo nhóm mới. Candidate mang `allow_new_group`, vì revision cũ có thể vẫn xử lý nhóm của nó sau khi revision mới đã được bật. Visitor nhận bản sao sâu của `NormalizedEvent` và chỉ tạo facts; transaction ngoài cùng chịu trách nhiệm commit toàn batch. Một candidate invalid không được làm mất quyền xem xét của candidate khác, trừ khi cần rollback cả workset do lỗi hệ thống.

### Hợp đồng handler và kiểm soát state

`HandlerMetadata` khai báo loại event hỗ trợ, trường bắt buộc, group fields, schema tham số/state, phiên bản state, kết quả recovery và history policy. `EvaluationContext` cung cấp group identity, source cutoff, mode, thời gian đánh giá, coverage epoch, `safe_since` và activation floor. `RuleResult` chứa state mới, quyết định, evidence IDs, thời điểm hiệu lực, deadline hoặc yêu cầu history. Worker gọi `validate_result` trước khi ghi; handler không tự mở transaction. Tách này cho phép đánh giá thuật toán thuần, kiểm tra evidence và rollback nguyên tử trong store.

| Trạng thái/đầu ra | Hành động của worker | Lý do thiết kế |
| --- | --- | --- |
| `READY` với `ACTIVATE`/`RECOVER`/không đổi | Stage checkpoint, alert/evidence/history rồi commit cùng event disposition | Tránh alert có nhưng checkpoint chưa tiến. |
| `NEEDS_HISTORY` | Defer và tải/replay lịch sử theo policy | Event đến trễ không thể suy từ cache hiện tại. |
| `INCOMPLETE` hoặc guard input | Ghi reason, không tự phát sinh tín hiệu | Thiếu dữ liệu không được diễn giải thành UP/DOWN hoặc hết lỗi. |
| State schema/version không khớp | Chặn publication/khôi phục, giữ receipt | Không âm thầm giải mã state cũ bằng handler mới. |

API rule chỉ là read model. `enabled=true` trong bảng `rules` không đồng nghĩa worker đã chấp nhận reload; trạng thái `accepted_registry` và heartbeat mới phản ánh khả năng thực thi. Endpoint rule không cung cấp thao tác ghi/kích hoạt revision.

## M6 — Tương quan, state và vòng đời cảnh báo

Rule worker đọc `events` đã commit và `correlation_status=pending` theo scope. `CorrelationPoller` đọc coverage, kiểm tra receipt tồn đọng trước khi claim workset mới và giới hạn batch tối đa 500 event. `BatchExecutor` cùng `PostgresBatchStore` lưu một receipt bền vững trong `pipeline_runtime_status.details.inflight`, gắn tập event locator và rule revision cố định. Trước đánh giá, transaction khóa đầu vào và revision; khi hoàn tất, checkpoint, disposition của event, alert/evidence/history và việc xóa receipt được commit cùng ranh giới giao dịch. Nếu restart giữa chừng, receipt được nhận lại; nếu coverage đổi hoặc history thiếu, batch được defer; nếu thất bại cứng, failed barrier chặn việc claim tiếp cho đến khi có thao tác phục hồi có kiểm soát. Cache checkpoint của worker chỉ được cập nhật sau commit, và chỉ evict state khi handler lẫn DB xác nhận nhóm đã an toàn.

LinkFlap nhóm theo `(rule_key, version, scope, device_id, interface_name)`. Handler đếm chuyển trạng thái UP↔DOWN trong cửa sổ mở trái, đóng phải: $(t-W,t]$. Cấu hình mặc định là $W=60\,\mathrm{s}$ và ngưỡng $N=5$ chuyển; điều kiện kích hoạt là $C(t)\ge N$. Cùng trạng thái lặp lại không phải chuyển trạng thái. Recovery dựa trên khoảng yên lặng và chỉ được thực thi khi coverage cho phép. Event đến trễ có thể làm đổi kết quả lịch sử: code yêu cầu replay slice bị ảnh hưởng và đối soát alert/evidence thay vì nối thêm vào state hiện tại; timestamp bằng nhau nhưng trạng thái mâu thuẫn bị đánh dấu thứ tự mơ hồ. Khi thiếu baseline hoặc clock/source proof, đầu vào được defer/incomplete, không kết luận âm tính giả. BGP handler mô hình hóa trạng thái DOWN, hold down mặc định 30 giây, ESTABLISHED để phục hồi và supporting diagnostics, nhưng rào kích hoạt nêu trên vẫn áp dụng.

`ResultCommitter` quản lý hai trục trạng thái alert: tín hiệu của rule và quy trình thao tác của người dùng, kèm `state_version` và hàng lịch sử. Evidence nằm ở `alert_events`; sửa kết quả do log trễ hoặc recovery dùng lịch sử và version để giữ khả năng kiểm toán. API alert hỗ trợ danh sách, chi tiết, event, history, ACK và close khi `N42_ENABLE_ALERT_API=true`. Mã liên quan: `app/workers/{correlation_poller,correlation_batch,correlation,recovery_timer}.py`, `app/store/{postgres_correlation,correlation_batch,bgp_batch,bgp_results}.py`, `app/handlers/`, `app/services/{sliding_window,result_committer,correlation_history,bgp_history}.py`.

### Một lượt poll và batch transaction

`CorrelationPoller` là entrypoint tiến trình riêng. Nó khởi tạo owner instance ID, chiếm advisory lock theo scope, bootstrap rule mặc định, nạp registry rồi bắt đầu vòng poll. Mỗi lượt kiểm tra receipt cũ/failed barrier trước, đọc snapshot coverage, tính `CutoffDecision`, sau đó mới lấy pending workset. Nếu coverage không an toàn, worker ở `waiting_coverage` và không claim event mới. Khi không còn event hoặc batch liên tục bị defer, worker vẫn thử recovery timer để deadline không bị starvation; recovery timer lại kiểm tra pending/inflight trước deadline.

Receipt batch chứa `batch_id`, scope, owner, số attempt, danh sách locator, snapshot rule và digest definition, cutoff và clock proof. Receipt có giới hạn kích thước, số input tối đa 500, và khi restore được kiểm lại từng UUID, timestamp UTC, candidate, rule digest và identity. `PostgresBatchStore` lưu receipt dưới `pipeline_runtime_status.details.inflight`, dùng row lock/owner kiểm tra, rồi khóa các hàng event tương ứng trước đánh giá. Khi kết quả commit, `finish_event` và `finish` ghi trạng thái event, checkpoint và alert trong transaction và xóa receipt. Nếu tiến trình chết, batch được nhận lại với workset và revision đã pin, không tái lựa chọn rule theo trạng thái mới của DB.

| Biên lỗi | Cách code phản ứng | Hệ quả được giữ |
| --- | --- | --- |
| Coverage thay đổi trước khi đánh giá | Pause/defer attempt; không tiêu hao retry cho attempt chưa bắt đầu | Không quyết định theo proof cũ. |
| Thiếu history hoặc thứ tự nguồn mơ hồ | Persist guard/defer và yêu cầu rebuild | Pending input không bị đánh dấu `processed` sai. |
| Cache đầy | Chỉ evict nhóm handler và DB xác nhận an toàn; nếu không, dừng claim lượt này | Không mất checkpoint/alert active khỏi ngữ cảnh. |
| Exception khi transaction chưa commit | Rollback toàn batch, receipt tồn tại để retry | Không có kết quả nửa chừng giữa nhiều rule. |
| Retry thất bại cứng | Ghi `FAILED` barrier; không tự bỏ qua workset | Cần thao tác phục hồi có actor/reason/request ID. |

`CorrelationWorker` trong `app/workers/correlation.py` còn thể hiện đường xử lý một event LinkFlap với claim/commit riêng. Đường `CorrelationPoller` dùng `BatchExecutor` làm phối hợp batch chính. Cả hai chia sẻ nguyên tắc checkpoint cache chỉ được publish sau DB commit; không nên đọc việc tồn tại coordinator đơn lẻ thành hai worker được chạy đồng thời trên một scope.

### Thuật toán LinkFlap và log đến trễ

`evaluate_link_flap_window` sắp các quan sát trong cùng nhóm theo `event_time`, kiểm tra baseline đầy đủ, dedup theo event ID và đếm chỉ những lần state đổi. Với tập quan sát $O_g$ của nhóm $g$ và trạng thái trước mỗi mẫu $s_{i-1}$, số chuyển trong cửa sổ là

$$
C_g(t)=\sum_{i:\,t-W<t_i\le t}\mathbf{1}[s_i\ne s_{i-1}],
\qquad \operatorname{activate}(g,t)\iff C_g(t)\ge N.
$$

Mốc biên episode/activation ngăn evidence của một giai đoạn cũ kích hoạt revision mới. Nhiều mẫu cùng state không tăng $C_g(t)$. Hai state khác nhau ở đúng cùng timestamp mà không có thứ tự nguồn đáng tin làm `AmbiguousOrdering`; code yêu cầu history/reconciliation thay vì tùy tiện sắp bằng ID. Event cũ chèn vào giữa chuỗi có thể thay số chuyển ở nhiều endpoint; handler tải slice lịch sử bị ảnh hưởng, dựng lại các điểm quyết định và đối soát evidence. Recovery sau khoảng yên lặng $Q=60\,\mathrm{s}$ mặc định chỉ là một candidate deadline: timer phải được coverage chứng minh rằng không còn bản tin cũ có thể thay đổi kết quả.

### Vòng đời alert và bằng chứng

Alert tách `signal_status` (tín hiệu rule active/recovered) khỏi `workflow_status` (thao tác của operator). `activate`, `recover`, `acknowledge`, `close` và `correct` trong `ResultCommitter` đều dùng phiên bản state và thêm hàng `alert_state_history`. Điều này cho phép một tín hiệu được phục hồi trong khi workflow vẫn cần người vận hành xem, và ngăn một request cũ ghi đè thao tác mới. `alert_events` giữ locator của event chứng minh, thời điểm match, vai trò và khả năng inactive khi sửa kết quả; view `alert_evidence_counts` hỗ trợ số lượng chứng cứ hiện hành. Alert đã đóng không được tùy tiện mở lại chỉ vì log đến trễ; nhánh correction/review giữ dấu vết thay đổi.

ACK/close HTTP dùng `expected_version` để phát hiện xung đột và `N42_LAB_OPERATOR_TOKEN` so bằng `hmac.compare_digest`. Đây là token vận hành lab, tách với device token dùng cho ingest. API trả 503 nếu token vận hành chưa cấu hình, 401 nếu sai, 409 khi trạng thái hoặc version xung đột. Nó không thay thế một hệ thống tài khoản/ủy quyền production.

## M7 — Truy vấn, stream và bề mặt API

`app/main.py` lắp FastAPI, middleware giới hạn body, exception handler và lifespan khởi động/dừng receiver, tailer, normalization, batch writer, device cache, các tác vụ retention. `GET /api/health` kiểm tra process; `GET /api/pipeline/health` đọc trạng thái pipeline. Event read API `/api/v1/events` tra cứu theo bộ lọc và cursor keyset; route chi tiết yêu cầu `id` và `event_timestamp` hiệu dụng, có `received_at` tùy chọn để phân biệt khi nhiều hàng trùng hai giá trị đầu. Bên trong DB vẫn dùng locator vật lý `(id,received_at)`. Cursor được gắn hash bộ lọc, nên dùng lại với bộ lọc khác bị từ chối. Raw read API nằm dưới `/api/v1/events/{event_id}/raws` và chỉ bật qua `N42_ENABLE_RAW_READ_API`, vì raw payload nhạy cảm hơn event chuẩn hóa. API statistics và alerts phụ thuộc cờ alert API.

Event stream và alert stream là Server-Sent Events, không phải WebSocket. Event outbox được ghi cùng transaction chuẩn hóa; alert outbox được trigger từ `alert_state_history`. Cả hai có endpoint `/stream`, cursor có sequence và xử lý cursor hết hạn bằng 410/reset. Alert stream có thêm `GET /api/v1/alerts/changes` để catch-up. `app/api/event_stream.py` có hàm `catch_up` nhưng không gắn decorator route riêng; thay vào đó `GET /api/v1/events?from=...&after=...` gọi hàm này. Khi không truyền `after`, cùng path dùng truy vấn lịch sử keyset và yêu cầu cả `from`/`to`. SSE giới hạn 20 kết nối đang mở và giới hạn kích thước frame 64 KiB; tiến trình retention chạy mỗi giờ khi cờ stream bật. Với kết nối mới không có cursor, code bắt đầu tại watermark hiện tại; client cần giữ cursor từ phiên trước hoặc gọi `GET /api/v1/events` với `after` để lấy event đã bỏ lỡ. Các outbox chỉ chứa live scope theo code hiện tại. Mã liên quan: `app/api/{events,event_raws,event_stream,alerts,alert_stream,statistics,rules,pipeline_health}.py`, `app/store/{event_read,event_stream,alert_stream,rule_read}.py`.

### Danh mục HTTP của backend

| Nhóm | Route chính | Điều kiện / ý nghĩa |
| --- | --- | --- |
| Health | `GET /api/health`, `GET /api/pipeline/health` | Liveness và trạng thái normalization; pipeline disabled trả 503. |
| Ingest | `POST /api/v1/events/ingest`, `POST /api/v1/events/import-file` | Nhận raw vào queue; import dùng admin dependency bản thử nghiệm. |
| Device | `POST/GET /api/v1/devices`, `GET/PATCH /api/v1/devices/{device_id}`, `POST .../rotate-token` | Bật mặc định theo `N42_ENABLE_DEVICE_REGISTRY_API`; store/cache phải sẵn sàng. |
| Event | `GET /api/v1/events`, `GET /api/v1/events/{id}` | Chỉ live scope; danh sách có keyset cursor hoặc `after` stream catch-up. |
| Raw | `GET /api/v1/events/{event_id}/raws` | Opt-in bằng `N42_ENABLE_RAW_READ_API`, bắt buộc `received_at`. |
| Rule | `GET /api/v1/rules`, `GET .../{rule_key}/revisions`, `GET .../{rule_key}/revisions/{version}` | Chỉ đọc; opt-in bằng `N42_ENABLE_RULE_READ_API`. |
| Alert | `GET /api/v1/alerts`, `GET .../{id}`, `GET .../{id}/events`, `GET .../{id}/history`, `POST .../{id}/ack`, `POST .../{id}/close` | Opt-in bằng `N42_ENABLE_ALERT_API`; action cần lab operator token. |
| Statistics | `GET /api/v1/statistics/events` | Cùng cờ alert API; đếm event theo bucket `received_at`. |
| Stream | `GET /api/v1/events/stream`, `GET /api/v1/alerts/stream`, `GET /api/v1/alerts/changes` | Cờ stream riêng; alert stream còn phụ thuộc alert API. |

### Truy vấn event, phân trang và snapshot

Event read dùng `effective_ts` của schema để trình bày giờ hiệu dụng, sắp giảm dần theo `(effective_ts,received_at,id)`. Keyset cursor chứa bộ ba này và fingerprint của bộ lọc `from/to/hostname/severity/vendor`; truy vấn kế tiếp thêm điều kiện bộ ba nhỏ hơn cursor. `limit+1` xác định `has_more` mà không cần `COUNT(*)` toàn bộ hypertable; `total_matched` vì thế để trống. Connection đọc ở `REPEATABLE READ`, read-only và statement timeout 3 giây. Detail lookup theo `(id,effective_ts)` có thể mơ hồ nên trả 409 `AMBIGUOUS_EVENT_LOCATOR`, yêu cầu thêm `received_at`. Raw lookup luôn yêu cầu cả event ID và `received_at`, và hiển thị encoding/truncation từ raw metadata.

Statistics dùng `date_bin` trên `received_at` với bucket 1 phút đến 1 ngày, nhóm severity thành `CRITICAL/MAJOR/WARNING/INFO/DEBUG/UNKNOWN`, trả cả bucket rỗng để đồ thị liên tục và chặn quá 2.000 bucket. Nó đo tần suất tiếp nhận theo giờ hệ thống, không phải phân bố `event_time` nguồn. Alert list/history dùng cursor riêng và giới hạn trang; API đọc DB trực tiếp, không trả từ cache của worker.

### Stream: thứ tự, khôi phục và giới hạn

Outbox event có `publish_sequence` được cấp qua counter trong cùng transaction tạo normalized event. Outbox alert được trigger sau khi thêm history, lưu snapshot JSON của alert tại version đó. Đọc outbox và watermark trong cùng snapshot `REPEATABLE READ` để không phát một cursor cao hơn dữ liệu mà query vừa nhìn thấy. Cursor event mã hóa sequence cùng fingerprint bộ lọc; cursor alert mã hóa sequence với scope cố định. Khi retention đã xóa phần trước cursor, endpoint catch-up trả 410; SSE đang mở gửi `reset` rồi kết thúc. Một frame quá 64 KiB cũng reset thay vì cắt mất dữ liệu; client phải xử lý reset/catch-up. Retention xóa locator outbox cũ, không xóa event hay alert gốc.

## M8 — Vận hành, quan sát và kiểm chứng

Cấu hình runtime qua biến môi trường, với nhiều nhánh bật/tắt độc lập trong `app/main.py`. `docker-compose.pipeline.yml` dựng lab cô lập gồm DB và API, còn rule worker ở profile `rule`; profile này phải được bật để có tương quan. `docker-compose.yml` phục vụ cụm lab/CI rộng hơn. `app/workers/rule_health.py`, receiver metrics, snapshot của normalization runtime, coverage heartbeat và correlation metrics cung cấp điểm quan sát. Các công cụ `tools/` tạo log giả, kiểm tra UDP buffer, benchmark và smoke test; `tests/` có unit/integration cho adapter, parser, normalization, DB, rule, API và stream. Tài liệu này được đối chiếu tĩnh với mã; không suy ra rằng mọi phép thử hay mục tiêu thông lượng đã chạy thành công trong môi trường hiện tại.

Những giới hạn cần mang vào quyết định triển khai gồm: ACK REST trước DB commit; UDP và offset file không bảo đảm bền vững trước raw append; một số API và worker cần bật cờ/profile riêng; quyền admin hiện là stub; BGP chưa được công bố; migration stream chưa có trong bootstrap compose chính. Các điểm này là trạng thái thiết kế/code có thể xác minh, không phải lời khẳng định về sự cố đã xảy ra ở lab.

### Topology tiến trình và thứ tự khởi động

`Dockerfile` chạy Uvicorn một ứng dụng FastAPI ở cổng 8080. Trong lifespan, ứng dụng tạo rule read store, bootstrap rule từ môi trường, dựng normalization store và nguồn danh mục, khởi động cache, normalization runtime, UDP server, file tailer, batch writer nếu được chọn, rồi stream retention. Khi shutdown, các tác vụ retention bị cancel, UDP/tailer dừng nhận mới, consumer/worker được stop và pipeline cố drain queue trong giới hạn thời gian. Thứ tự này giảm việc có producer mới trong khi downstream đã dừng; nó vẫn không bảo đảm giữ được item chỉ tồn tại trong RAM nếu process bị kill hoặc hết thời gian chờ.

DB phải khỏe trước khi API hoặc rule worker dùng các repository. `docker-compose.pipeline.yml` tạo volume DB riêng, nạp các migration Storage v2, rule, evidence, index và hai outbox stream; API bật normalization, rule read, alert API, stream và raw read cho lab. `rule-worker` ở profile `rule` nên phải chạy profile đó riêng. `docker-compose.yml` chính mở thêm Jenkins/Sonar/QA generator theo profile, dùng volume ngoài, và cờ API khác; chạy profile `full` không đồng nghĩa với topology pipeline cô lập. Hai compose file không được dùng lẫn với một giả định schema/cờ chung.

### Ma trận cấu hình có ảnh hưởng đến thiết kế

| Cấu hình | Giá trị/hiệu lực trong code | Tác động cần kiểm tra khi vận hành |
| --- | --- | --- |
| `N42_ENABLE_NORMALIZATION` | Mặc định `false` trong `main.py`; pipeline compose đặt `true` | Bật raw-first runtime và coverage publisher. |
| `N42_ENABLE_BATCH_WRITER` | Mặc định `false` | Chế độ batch thay thế; bật cùng normalization gây lỗi startup. |
| `N42_DATABASE_DSN` | Cần cho normalization/rule worker và các API đọc DB | Không có DSN thì feature tương ứng không sẵn sàng hoặc startup lỗi. |
| `N42_ENABLE_UDP_RECEIVER`, `N42_UDP_PORT`, `N42_UDP_QUEUE_SIZE` | UDP bật mặc định, cổng 5514, queue 10.000 | Bind socket, tải queue và bộ đếm drop. |
| `N42_UDP_MAX_PAYLOAD_BYTES`, `N42_UDP_SO_RCVBUF` | 8.192 byte và 4 MiB mặc định | Cắt datagram; kernel có thể cấp buffer nhỏ hơn. |
| `N42_ENABLE_FILE_TAILER`, `N42_FILE_TAILER_PATH`, `N42_LAB_LOGS_DIR` | Tailer tắt mặc định; cần path | Chọn file lab, ràng buộc đường dẫn và chính sách replay/rotation. |
| `N42_SOURCE_INVENTORY`, `N42_SOURCE_TIMEZONE` | Inventory file hoặc registry cache, timezone mặc định UTC | Chứng minh danh tính và phép suy thời gian nguồn. |
| `N42_CORRELATION_SCOPE`, `N42_COVERAGE_COMPONENT` | Scope mặc định `live`; worker cần component coverage | Đảm bảo upstream và worker cùng scope/component. |
| `N42_ENABLE_RULE_READ_API`, `N42_ENABLE_ALERT_API`, `N42_ENABLE_RAW_READ_API` | Opt-in riêng | Công bố bề mặt đọc rule/alert/raw; raw nhạy cảm hơn. |
| `N42_ENABLE_EVENT_STREAM`, `N42_ENABLE_ALERT_STREAM` | Opt-in riêng | Cần outbox migrations và retention; alert stream còn cần alert API. |
| `N42_REQUIRE_REST_DEVICE_AUTH`, `N42_UDP_ALLOWLIST_ENABLED` | Chính sách mặc định bật khi device cache có mặt | Nới cờ làm thay đổi ranh giới tin cậy của ingest. |

Các giá trị trên là default trong code hoặc cấu hình lab, không phải khuyến nghị hiệu năng. Ví dụ batch size/queue/socket buffer phải đo theo tải và tài nguyên máy thật trước khi cố định làm cấu hình vận hành.

### Health và khả năng quan sát

`GET /api/health` chỉ chứng minh API process trả lời. `GET /api/pipeline/health` trả 200 khi normalization runtime ở `running`, còn `disabled`, `degraded` hoặc `failed` trả 503. Snapshot gồm queue depth, in-flight, recovery complete, coverage state/gap, raw committed, số normalized theo trạng thái, số DB retries, số item RAM chưa commit khi dừng và lỗi cuối. UDP receiver có snapshot riêng về socket buffer, queue và các bộ đếm nhận/cắt/drop/lỗi. Coverage row của DB mới là bằng chứng nguồn an toàn để rule worker chạy timer.

Probe của rule worker (`python -m app.workers.rule_health`) đọc owner instance ID đã ghi ở file tạm và so với owner trong DB, kiểm tra status, heartbeat age và worker state. `waiting_coverage` có thể vẫn được coi là **healthy process** nếu heartbeat tươi; nó không có nghĩa correlation đang được phép tiến. Cần đọc đồng thời health và reason coverage để phân biệt worker chết với worker chủ động chờ dữ liệu an toàn. Correlation metrics theo dõi poll errors, số event/candidate/handler attempt, coverage-blocked polls, timer recovery và CPU của thread; log metrics theo chu kỳ cấu hình.

### Đối chiếu thiết kế với bộ kiểm thử có sẵn

| Phạm vi | Bộ kiểm thử/kiểm tra trong checkout | Bất biến được nhắm tới |
| --- | --- | --- |
| Tiếp nhận | `tests/test_udp_ingestion.py`, `test_api_ingest.py`, `test_file_tailer.py`, `test_udp_buffer_preflight.py` | Giới hạn payload, queue, rotation, trạng thái UDP. |
| Parser/mapper | `tests/test_parser.py`, `tests/parsers/`, `test_normalization_mapping.py`, `test_normalization_coverage.py` | Vendor parsing, fallback, time/identity proof, coverage. |
| Raw-first và DB | `tests/test_normalization_runtime.py`, `test_normalization_store_integration.py`, `test_database_schema.py`, `test_timescaledb_integration.py` | Receipt, recovery, transaction và ràng buộc schema. |
| Rule/correlation | `tests/test_rule_registry.py`, `test_rule_dispatcher.py`, `test_correlation_input.py`, `test_sliding_window.py`, `test_postgres_correlation_integration.py`, `test_bgp_*.py` | Publication, dispatch, window, history, alert/evidence. |
| API/stream | `tests/test_events_query_api.py`, `test_event_stream_api.py`, `test_alert_stream_api.py`, `test_rule_read_api.py`, `test_device_registry.py` | Cursor, route, response, registry. |
| Tích hợp/hiệu năng | `tests/test_ingest_correlation_integration.py`, `tests/performance/`, `tools/smoke_normalization_pipeline.py` | Luồng qua nhiều module và phép đo lab. |

Bảng này chỉ cho biết test **có tồn tại** và quan hệ với thiết kế. Tài liệu không khẳng định trạng thái pass của test, coverage, thông lượng $\ge 1{,}000\,\mathrm{msg/s}$ hay các chỉ số latency, vì lượt viết tài liệu này không chạy stack và không tạo biên bản đo. Khi dùng tài liệu làm hồ sơ nghiệm thu, cần gắn commit, cấu hình, dữ liệu thử, lệnh chạy và kết quả thực tế.

### Các vấn đề còn mở thể hiện bởi codebase

1. **Độ bền trước raw append.** Queue REST/UDP/file là RAM; crash trước `append_raw` có thể mất item. Hiện code ghi metrics/giới hạn và phân biệt ACK enqueue với commit DB. Nếu yêu cầu ACK bền vững, cần thay đổi hợp đồng phản hồi hoặc thêm tầng journal bền vững; đây chưa phải hành vi đã có.
2. **Quyền quản trị thiết bị.** `require_admin_actor` trả hằng `prototype-admin`, nên CRUD/rotate token của device registry chưa có xác thực admin thực. Token thiết bị bảo vệ REST ingest, còn `N42_LAB_OPERATOR_TOKEN` bảo vệ ACK/close alert; ba cơ chế này không tương đương.
3. **BGP live.** Handler, state schema và test đã có, nhưng registry từ chối kích hoạt revision BGP (`activation_supported=False`). Muốn công bố cần thay đổi gate sau khi các điều kiện tích hợp được chứng minh; chỉ sửa DB `enabled=true` sẽ bị từ chối.
4. **Bootstrap stream khác nhau giữa compose.** Pipeline compose nạp hai migration outbox, bootstrap chính không nạp. Cờ stream mà không có bảng/counter tương ứng có thể làm writer/read API lỗi; cần đồng bộ migration với topology được chọn.
5. **Replay và clock.** Scope replay đã có trong contract/schema, nhưng API read và outbox stream hiện chỉ đọc `live`. Nguồn clock thiếu proof hoặc có gap làm timer dừng; đây là lựa chọn bảo toàn tính đúng, có thể tăng độ trễ xử lý.
6. **Giới hạn quan sát file/UDP.** Polling file dùng offset RAM và UDP không có ACK; các trường hợp mất gói ở kernel hoặc copytruncate sát giữa hai poll không thể chứng minh từ counter ứng dụng đơn lẻ. Các phép đo cần kèm số gửi từ generator và thống kê socket/kernel khi có thể.

## Nguồn đối chiếu chính

Tài liệu dựa trên `app/main.py`, các thư mục `app/api/`, `app/receiver/`, `app/pipeline/`, `app/services/`, `app/handlers/`, `app/workers/`, `app/store/`, các migration trong `docker/migrations/`, `docker/init-db.sql`, `docker-compose.yml` và `docker-compose.pipeline.yml` của đúng checkout nêu đầu tài liệu. Khi thay đổi contract hoặc trạng thái feature, cập nhật tài liệu theo code và migration cùng phiên bản.
