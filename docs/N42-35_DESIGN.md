# N42-35 — Thiết kế kiểm thử tích hợp Syslog UDP đến TimescaleDB

| Mục | Giá trị |
| --- | --- |
| Ticket | [N42-35](https://nhutp2945-1793259952237.atlassian.net/browse/N42-35) |
| Phụ trách | Ngô Châu Kiệt (QA). Phạm Hoàng Long hỗ trợ receiver/parser, Phạm Tấn Thành hỗ trợ writer và DB lab. |
| Nhánh | `feature/N42-35-e2e-pipeline-tests` |
| Mã nguồn tham chiếu | `5040ff5`. Khi chạy, ghi SHA đầy đủ của bản dựng thực tế. |
| Hồ sơ kiểm thử | [Tiến độ, kết quả thực thi và bằng chứng bàn giao](N42-35_VALIDATION.md) |

## 1. Mục tiêu và phạm vi

Chứng minh mỗi datagram hợp lệ trong bộ mẫu cố định đi qua receiver, được chuẩn hóa và tạo đúng một event đọc được từ TimescaleDB sau `COMMIT`. QA đối soát theo từng mẫu, kiểm tra bản ghi thiếu hoặc trùng và bàn giao locator cho N42-73. Ghi kết quả API/UI tại [N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73).

N42-35 thực hiện lượt mới với đường ghi DB hoạt động và lấy toàn bộ số liệu từ chính lượt đó. Truy vết `FR-01/04/06`, `AC-01/02` theo Jira. Đặc tả dùng `TC-INT-001` cho luồng tích hợp rộng hơn và `TC-INT-003` cho restart/bền vững. Ma trận truy vết gắn riêng lưu bền vững `FR-06` với `AC-07`. [Bàn giao N42-74 v2, mục 8.4](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277) · [Đặc tả ca kiểm thử](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/3375173) · [Ma trận truy vết](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/3440729)

## 2. Đường chạy tích hợp

```mermaid
flowchart LR
    A[Fixture Cisco XR] -->|UDP thật| B[SyslogReceiverServer]
    B --> C[UDP queue]
    C --> D[BatchInsertWorker]
    D --> E[normalize_raw_event]
    E --> F[TimescaleBatchEventStore]
    F -->|COMMIT| G[(raw_syslogs và events)]
    G -->|Kết nối đọc độc lập| H[Đối soát và xuất locator]
```

- Đề xuất tạo `tests/test_n42_35_udp_to_db.py`. Dùng `create_app()` và vòng đời FastAPI để khởi động receiver và writer thật trong bài kiểm thử. Phát fixture qua socket UDP trên loopback và dùng TimescaleDB thật. Tái sử dụng cách khởi động receiver trong [test UDP](../tests/test_udp_ingestion.py) và cách kiểm tra TimescaleDB trong [test Cisco Storage v2](../tests/test_n42_24_cisco_xr_storage_validation.py).
- [Lifespan](../app/main.py) nối `BatchInsertWorker` trực tiếp với UDP queue. [Worker](../app/workers/batch_insert.py) gọi `normalize_raw_event`, ánh xạ sang Storage v2 và gọi [store](../app/store/batch_writer.py). `N42_ENABLE_UDP_CONSUMER` điều khiển consumer ghi log riêng. Tắt consumer này để chỉ writer đọc UDP queue. Lifespan từ chối khi cả hai cùng bật trên queue đó.
- Theo đề xuất của TL, chạy N42-35 trên DB `n42` thuộc instance lab riêng của QA. Kiểm tra từ máy chạy app rằng DSN của writer và kết nối đối soát trỏ đến cùng instance. Ghi phiên bản PostgreSQL/TimescaleDB, image/digest nếu chạy container và migration thực tế của DB. Khi app và DB nằm trên hai máy, dùng endpoint lab hoặc SSH tunnel đã xác nhận.

| Cấu hình | Giá trị đề xuất |
| --- | --- |
| Receiver | `N42_ENABLE_UDP_RECEIVER=true`, `N42_UDP_HOST=127.0.0.1`, `N42_UDP_PORT=0`. Lấy cổng được cấp sau khi bind. |
| Writer | `N42_ENABLE_BATCH_WRITER=true`, `N42_BATCH_WRITER_SOURCE=udp`, `N42_ENABLE_UDP_CONSUMER=false`. |
| Nền tảng nghiệm thu | Theo quyết định của TL, chạy đủ sáu ca pytest trên cả Windows và Linux. App receiver và pytest chạy trên nền tảng đang kiểm thử. Ghi phiên bản Python và event loop của từng lượt. |
| Kết nối DB | `N42_DATABASE_DSN` trỏ tới `n42` trên instance lab của QA. Giữ thông tin xác thực trong cấu hình lab. |
| Scope | Dùng `replay:<run-id>` cho lượt thử và ca biên. Dùng `live` cho lượt bàn giao nếu API N42-73 vẫn chỉ đọc scope `live`. Ghi mã lượt và đối soát theo locator, hash và thời gian nhận. |
| Batch và thời hạn | Chọn batch size và flush interval tường minh. Ví dụ ca hai mẫu chạy với `N42_BATCH_SIZE=10`, `N42_BATCH_FLUSH_INTERVAL=1` để hàng dưới ngưỡng được ghi theo timer. Ghi cấu hình retry và deadline theo từng ca. |

Nếu chạy app trong container, kiểm tra cấu hình truyền biến môi trường và expose cổng UDP của môi trường đó. Service `app` trong [Compose](../docker-compose.yml) hiện công bố cổng HTTP, nên bài tự động ưu tiên chạy app trên host và dùng container DB.

## 3. Bộ mẫu và giá trị mong đợi

Dùng payload `XR-001` và `XR-002` trong [fixture Cisco IOS XR](../tests/parsers/fixtures/cisco_ios_xr.jsonl). Lấy trường `raw`, mã hóa UTF-8 và kiểm kích thước/SHA-256 theo `N42-74-v1` trước khi gửi. Giữ `Sample ID` trong nhật ký bên gửi. Dùng IP nguồn mà receiver quan sát được và ghi riêng giờ nguồn, giờ nhận và múi giờ cấu hình. Giờ nguồn dưới đây dựa trên ngữ cảnh năm 2026 của fixture và lượt replay tham chiếu.

| Sample ID | Kích thước | Cổng | Trạng thái | Giờ nguồn dự kiến (UTC, ngữ cảnh 2026) |
| --- | ---: | --- | --- | --- |
| `XR-001` | 123 byte | `TenGigE0/1/0/4` | `DOWN` | `2026-11-13T02:06:45.781000Z` |
| `XR-002` | 121 byte | `TenGigE0/1/0/4` | `UP` | `2026-11-13T02:06:45.832000Z` |

So `vendor=cisco`, `program=ifmgr`, `mnemonic=PKT_INFRA-LINK-3-UPDOWN`, `category=link_status`, IP nguồn, hostname theo quy tắc parser, message và raw. Với hai mẫu Cisco thiếu PRI, kỳ vọng `facility=NULL`, `severity=NULL`, `vendor_severity=3`, `severity_source=VENDOR`, `normalized_severity=MAJOR`, `severity_conflict=false`. Đọc thuộc tính mở rộng từ `events.attributes` theo mapping của writer. Giữ kỳ vọng nhãn hiển thị theo hợp đồng DTO tại N42-73 và quyết định N42-26. Giá trị `facility=1`, `severity=6` chỉ dùng khi kiểm trực tiếp đúng nhánh fallback RFC3164 của parser. Với writer Storage v2, fallback được lưu thành raw `failed` có lý do. [Thiết kế tích hợp](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/3440785) · [Bàn giao N42-74 v2](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277) · [N42-26](https://nhutp2945-1793259952237.atlassian.net/browse/N42-26)

## 4. Trình tự đối soát

1. Tạo `run_id`, lưu manifest, cấu hình đã bỏ thông tin xác thực, SHA, DB/migration và ảnh chụp bộ đếm ban đầu. Kiểm tra scope của lượt chưa có raw/event. Khởi động app và đợi receiver bind cổng cùng với writer hoạt động.
2. Gửi từng datagram từ manifest, lưu `sample_id`, thời điểm gửi, số byte và SHA-256 của payload. Chụp delta `udp_received_total`, `udp_enqueued_total`, số drop/truncate, `normalized_total`, `fallback_total`, `persisted_total`, retry và số pending để định vị sai lệch.
3. Poll DB qua kết nối độc lập có snapshot mới ở mỗi truy vấn, dùng deadline theo đồng hồ monotonic. Sau dấu hiệu flush/commit, đọc lại theo scope và locator. Khi timeout, lưu kết quả đọc cuối cùng, queue/buffer pending và lỗi worker. Nếu trạng thái commit chưa rõ, đọc lại DB trước khi quyết định chạy lại. Với Storage v2, raw `pending` có thể đã tồn tại trong DB trước khi event được commit.
4. Gắn mẫu với raw theo scope, SHA-256 và thời điểm nhận khi cần phân biệt. Dùng `raw_id` để lần tới locator của event. Kiểm tra từng mẫu có đúng một raw creator và đúng một event hợp lệ trong ca thành công. So cả tập locator để phát hiện bản ghi ngoài dự kiến, thiếu hoặc trùng. Báo riêng raw `failed`, `pending` và `reused` nếu xuất hiện. Giữ cả kết quả query và log để giải thích chênh lệch giữa bộ đếm và DB.

| Schema thực tế | Locator trong `events` | Giờ nguồn và raw |
| --- | --- | --- |
| Storage v2 | `(id, received_at)` | `events.event_time` là giờ nguồn, có thể `NULL` theo hợp đồng. `raw_syslogs.raw_payload` là raw. Join raw creator theo `creator_raw_id`, rồi đối soát `event_id`, `event_received_at`, scope và trạng thái ở hai phía. |
| Baseline N42-16 | `(id, event_timestamp)` | Đọc `events.event_timestamp` và `events.raw_payload`. Đối chiếu các trường còn lại theo DDL và bản dựng tương ứng. |

Với Storage v2, ca hợp lệ kỳ vọng raw `parse_status=success`, event `normalization_status=success`, cùng scope và giờ nhận giữa raw creator và event. Khi trao tay, ghi cả hai phần locator và `raw_id` nếu có. [Thiết kế dữ liệu trên Confluence](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/5308557) · [DDL Storage v2](../docker/migrations/20261201_n42_storage_v2_fresh.sql) · [Baseline N42-16](N42-16_DESIGN.md)

## 5. Ma trận ca kiểm thử

| Ca | Dữ liệu và cách chạy | Kết quả mong đợi |
| --- | --- | --- |
| Luồng chính | Phát `XR-001` và `XR-002` bằng UDP với số mẫu nhỏ hơn batch size. Đọc DB sau flush theo timer. | `2 gửi → 2 nhận → 2 parse → 2 event đã commit`. Hai locator riêng, từng trường khớp, 0 thiếu, 0 trùng. |
| Log lỗi xen log hợp lệ | Gửi `XR-001`, một payload lỗi không rỗng có ID mẫu riêng và mã lỗi đã xác định trên build, rồi `XR-002`. | Receiver tiếp nhận cả ba. Storage v2 có 2 event hợp lệ và 1 raw `failed` có lý do, locator event của raw lỗi là `NULL`. Mẫu hợp lệ sau lỗi vẫn commit. |
| Tập rỗng | Chạy hết cửa sổ quan sát với manifest rỗng. | 0 gửi, 0 nhận, 0 raw và 0 event trong scope. |
| Datagram 0 byte | Gửi một gói 0 byte rồi một mẫu hợp lệ. | `udp_received_total` tăng cho cả hai, `udp_dropped_empty` tăng 1. Chỉ mẫu hợp lệ vào queue và có event đã commit. |
| Bản tin sát cuối lượt | Phát mẫu cuối ngay trước khi đóng cửa sổ gửi. Giữ riêng thời hạn chờ flush/commit và kiểm tra mẫu cuối theo ID sau khi gửi. | Mẫu cuối xuất hiện đúng một lần trong DB sau commit. Nếu hết hạn, ghi mẫu đang ở chặng nào và trạng thái pending hoặc lỗi. |
| Ràng buộc raw creator | Chạy [commit verify SQL](../docker/migrations/20261201_n42_storage_v2_commit_verify.sql) trên DB v2 dùng một lần. | Event có creator hợp lệ đọc lại được. Event thiếu creator bị từ chối tại `COMMIT` với `23503` và truy vấn sau đó trả 0 bản ghi lỗi. |
| Restart và bền vững (`TC-INT-003`) | Sau khi xác nhận commit, khởi động lại app trên cùng DB và truy vấn lại theo locator. Nếu thử thêm dữ liệu pending hoặc retry, ghi rõ trạng thái trước restart và cơ chế phục hồi đã chọn. | Locator đã commit vẫn truy xuất được và mỗi mẫu có đúng một event. Ghi kết quả pending/retry theo hợp đồng và điều kiện chạy thực tế. |

## 6. Yêu cầu lưu bằng chứng và tiêu chí bàn giao

- Lưu một hồ sơ cho mỗi `run_id`, gồm manifest và SHA-256, SHA bản dựng, môi trường, schema/migration, cấu hình receiver/writer, log gửi/nhận, delta counters, truy vấn và kết quả đọc sau commit. Với thay đổi mã, thêm PR và kết quả chạy pytest trên môi trường đã ghi.
- Bảng bàn giao cho [N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73) gồm định danh instance, `run_id`, `sample_id`, hash raw, `expected/actual`, thiết bị/IP, interface, UP/DOWN, severity theo từng trường, `event_id`, phần thời gian của locator, `raw_id` nếu có và liên kết bằng chứng. Ưu tiên chạy API N42-73 với chính instance đã lưu hai event để đọc đúng locator. Nếu N42-73 phải dùng instance khác, phát lại cùng manifest, ghi riêng mã lượt và đối chiếu từ DB đến API/UI bằng locator mới của lượt đó. Ghi rõ kết quả nào thuộc từng instance.
- QA kết luận theo từng ca `PASS`, `FAIL`, `BLOCKED` hoặc `NOT RUN`. Với sai lệch, lưu dữ liệu gốc và log kèm bước tái lập. Với bước bị chặn, ghi phụ thuộc, người phối hợp và điều kiện chạy lại. Jira nêu các phụ thuộc N42-11/13/15/30/31 và phần giao diện N42-34. [N42-35](https://nhutp2945-1793259952237.atlassian.net/browse/N42-35)
