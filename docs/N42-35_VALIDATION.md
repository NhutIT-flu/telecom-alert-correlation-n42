# N42-35 — Báo cáo kiểm thử và bằng chứng bàn giao

Ticket [N42-35](https://nhutp2945-1793259952237.atlassian.net/browse/N42-35) · [Thiết kế kiểm thử](N42-35_DESIGN.md) · [Đối soát API/UI N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73)

## 1. Bằng chứng đầu vào

Lượt replay 14/12/2026 trên `9eecaaf` đã xác nhận nhận và parse 2/2 mẫu Cisco. [Bàn giao N42-74 v2, mục 8.4](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277)

## 2. Checklist thực hiện

**Kết luận review ngày 17/12/2026.** Linux đạt 6/6 và `commit_verify` đạt trên DB Storage v2 dùng một lần. Windows mặc định đạt 5/6, còn ca datagram 0 byte trên Proactor. Có thể mở PR với trạng thái này. Để hoàn tất nghiệm thu, cần chạy lại cả sáu ca trên Windows sau bản sửa của Long.

### Chốt DB đích và chuẩn bị môi trường

- [x] Theo đề xuất của TL, chọn DB `n42` trên instance lab riêng của QA để chạy N42-35.
- [x] Xác nhận Storage v2 trên `n42` qua pgAdmin ngày 16/12/2026. Truy vấn tìm bảng thiếu trả 0 dòng trong danh sách 9 bảng kỳ vọng, gồm `events` và `raw_syslogs`. Đã xác nhận PK `events (id, received_at)`, FK raw creator, view bằng chứng, trigger activation, cột `effective_ts` và hai index tương ứng theo repo `5040ff5`.
- [x] Xác nhận writer `n42_35_writer` ghi được trên DB `n42` của instance lab QA và kết nối pgAdmin độc lập `n42_vscode_kiet` đọc lại được hai event của cùng lượt.
- [x] Ghi định danh instance, phiên bản PostgreSQL/TimescaleDB, SHA bản dựng các lượt pytest và đối chiếu migration thực tế ở mục 8. Lượt chạy tay cũ không ghi SHA tiến trình.

### Triển khai và thực thi kiểm thử

- [x] Đối chiếu kích thước và SHA-256 của `XR-001` và `XR-002` với manifest `N42-74-v1`. Hồ sơ replay đã có bằng chứng nhận và parse 2/2 mẫu.
- [x] Chạy tay `XR-001` và `XR-002` qua UDP thật. Đọc lại từ kết nối DB độc lập sau `COMMIT`, xác nhận raw/hash khớp và trạng thái lần lượt là `DOWN`, `UP`.
- [x] Lưu scope `replay:n42-35-20261217-113741-210`, `raw_id` và `(event_id, received_at)` của cả hai mẫu ở mục 3.
- [x] Tạo [`tests/test_n42_35_udp_to_db.py`](../tests/test_n42_35_udp_to_db.py) trên nhánh `feature/N42-35-e2e-pipeline-tests`. Dùng vòng đời FastAPI để chạy receiver, parser và writer thật, cổng UDP loopback cấp động, DSN từ cấu hình kiểm thử và scope `replay:<run-id>` mới.
- [x] Chạy pytest cho ca chính và thu bộ đếm cùng lượt để chứng minh `2 gửi → 2 nhận → 2 parse → 2 event đọc lại sau COMMIT`. Kiểm tra toàn bộ scope và đối chiếu raw/hash, IP nguồn, thiết bị, cổng, trạng thái, severity, giờ nguồn và giờ nhận.
- [x] Lưu lệnh chạy, kết quả pytest, bộ đếm, SHA tham chiếu, lược đồ, scope, bảng expected/actual và hai locator ở mục 4.
- [x] Chạy các ca biên và lưu expected/actual theo từng scope ở mục 5. Log lỗi xen hợp lệ, tập rỗng và bản tin sát cuối lượt đạt.
- [x] TL chốt nghiệm thu trên cả Windows và Linux, với kết quả ghi riêng theo nền tảng.
- [ ] Sau bản sửa của Long, chạy lại cả sáu ca trên Windows bằng cấu hình nghiệm thu. Ca 0 byte cần đạt 2 gửi, 2 nhận, 1 drop rỗng và đúng 1 raw cùng 1 event đã commit. Lưu SHA bản sửa, loop thực tế và stdout. Giữ kết quả Proactor 5/6 và lượt Selector chẩn đoán để truy vết.
- [x] Chạy đủ sáu ca pytest trong container Linux trên Docker Engine Ubuntu. Log tổng kết xác nhận `6 passed, 1 warning in 9.59s`. SHA bản dựng và SHA-256 file test khớp lượt Windows.
- [x] Đính kèm [stdout Linux đầy đủ](evidence/n42-35/pytest-linux-rerun.txt) và đối chiếu cả sáu scope, gồm ca tập rỗng và bộ đếm drop 0 byte.
- [x] Chạy `commit_verify` trên DB Storage v2 dùng một lần `n42_35_commit_verify_20261217054032`. Creator hợp lệ commit và đọc lại được. Ca thiếu creator bị từ chối ở `COMMIT` với `23503`, truy vấn sau đó trả 0 dòng. Mã thoát `0`.
- [x] Theo `TC-INT-003`, khởi động lại app trên cùng DB. Đọc lại đúng hai event với locator và `raw_id` cũ, mỗi mẫu vẫn có đúng một event.

### Hồ sơ PR và bàn giao cho N42-73

- [x] Đưa bài test, báo cáo và các file trong `docs/evidence/n42-35/` vào PR. Ghi rõ Linux đạt, `commit_verify` đạt và Windows còn lỗi Proactor. Lưu ảnh pgAdmin về lược đồ `n42` vào hồ sơ bàn giao.
- [x] Chốt với BE2 và N42-73 instance và scope API sẽ đọc. API tại `5040ff5` lọc `live`. Nếu bản dựng bàn giao vẫn lọc `live`, thống nhất một lượt riêng. Nếu đổi instance, phát lại cùng manifest. Ghi locator từ chính lượt mà API sẽ đọc.
- [x] Bàn giao manifest, bảng expected/actual và ánh xạ `Sample ID → (event_id, received_at), raw_id`, kèm instance, DB và scope. Gắn bài test, PR và bằng chứng vào [N42-35](https://nhutp2945-1793259952237.atlassian.net/browse/N42-35). Ghi kết quả API/UI tại [N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73).

## 3. Kết quả lượt chạy tay ngày 17/12/2026

- Scope `replay:n42-35-20261217-113741-210`. Receiver Windows nghe UDP `127.0.0.1:15514`. Writer `n42_35_writer` lưu vào DB `n42` trên instance lab QA. Kết nối pgAdmin `n42_vscode_kiet` đọc lại từ DB.
- Đầu gửi ghi nhận 123 byte cho `XR-001` và 121 byte cho `XR-002`. Truy vấn pgAdmin theo scope trả hai bản ghi raw có SHA-256 khớp phía gửi. Hai raw creator đều có `parse_status=success` và nối được với event đã commit theo locator, scope và `creator_raw_id`.

| Mẫu      | Raw ID                                 | Event ID                               | `received_at` (UTC)             | Trạng thái |
| -------- | -------------------------------------- | -------------------------------------- | ------------------------------- | ---------- |
| `XR-001` | `aedde05c-b962-4d0e-b68d-a16cb2ce72a6` | `1de29dd5-b391-4756-965a-6f161c46bf6c` | `2026-12-17 04:39:30.445749+00` | `DOWN`     |
| `XR-002` | `1497883c-f969-43aa-8dd2-aa411fca324f` | `c4a1ec04-82f0-4444-b05c-9cc8b9b48c91` | `2026-12-17 04:39:30.446744+00` | `UP`       |

Còn cần lưu SHA của tiến trình app đã chạy, delta bộ đếm, truy vấn đếm toàn bộ event trong scope và bảng expected/actual cho các trường chuẩn hóa còn lại. Lượt này xác nhận hai mẫu đã đi từ UDP đến event đọc lại được sau `COMMIT`. Checklist vẫn theo dõi bài test tự động, các ca biên và lượt bàn giao cho API.

## 4. Bài pytest ca chính ngày 17/12/2026

| Mục                   | Kết quả                                                                                                                                                                                                                                     |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Bài kiểm thử          | [`tests/test_n42_35_udp_to_db.py`](../tests/test_n42_35_udp_to_db.py)                                                                                                                                                                       |
| SHA tham chiếu        | `5040ff5bc12c50f1269b01dd6b222b2b2b0d05db`. File test mới nằm trong cây làm việc.                                                                                                                                                           |
| Lược đồ kỳ vọng       | Storage v2 theo `20261201_n42_storage_v2_fresh.sql`. Bài test kiểm tra TimescaleDB, khóa chính `(id, received_at)` và ràng buộc raw creator trước khi phát UDP.                                                                             |
| Môi trường xác nhận   | DB `n42` trên `192.168.79.130:5432`, PostgreSQL `16.15`, TimescaleDB `2.31.0`. Writer `n42_35_writer`, kết nối đọc độc lập `n42_vscode_kiet`. Catalog xác nhận khóa chính của `events` và FK raw creator.                                   |
| Kết quả ca chính      | **PASS**, `1 passed in 2.23s`. Scope `replay:n42-35-a07e5c87b82a415b8ee6d22e755f63dd`.                                                                                                                                                      |
| Bộ đếm và kết quả đọc | `sent=2`, `udp_received_total=2`, `normalized_total=2`, `persisted_total=2`, `raw_in_scope=2`, `committed_events_in_scope=2`. Có 1 batch commit, 0 retry, 0 fallback, 0 lỗi writer, 0 gói mất do đầy queue và 0 mẫu thiếu, thừa hoặc trùng. |
| Kiểm tra liên quan    | 34 test receiver UDP và ánh xạ Cisco Storage v2 chạy đạt.                                                                                                                                                                                   |

Chạy từ thư mục repo trên máy có kết nối đến lab. Đặt `N42_35_WRITER_DSN` bằng cấu hình của `n42_35_writer` và `N42_35_READER_DSN` bằng cấu hình của `n42_vscode_kiet` cho cùng DB `n42`. Giữ mật khẩu trong cấu hình lab. Dùng `-s` để lưu kết quả theo từng mẫu và locator từ đúng lượt chạy.

Lượt đầu bị bỏ qua do thiếu DSN. Lượt QA sau đó gặp lỗi thư mục tạm, rồi dừng ở xác thực writer khi đã sửa đường dẫn tạm. Lượt đạt dùng `--basetemp` và thông tin xác thực từ `pgpass.conf`.

```powershell
$n42PytestTemp = Join-Path (Split-Path -Parent (Get-Location).Path) ('.n42-35-pytest-' + [guid]::NewGuid().ToString('N'))
.\.venv\Scripts\python.exe -m pytest -q -s -p no:cacheprovider -rs --basetemp $n42PytestTemp tests/test_n42_35_udp_to_db.py
```

### Đối soát lượt tự động đạt

| Nội dung                 | Mong đợi                                                                                                             | Thực tế                                                                 |
| ------------------------ | -------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| Raw `XR-001`             | 123 byte, SHA-256 `9a465cc03693411f526940a367f9dd2aef07fc446a0980b925c751ec8afbab60`                                 | Khớp từng byte và SHA-256                                               |
| Raw `XR-002`             | 121 byte, SHA-256 `0d0b785e20e32640056f8d2aa6554f7cc4a806426c013da11b0af4818bfe8012`                                 | Khớp từng byte và SHA-256                                               |
| IP nguồn, thiết bị, cổng | Loopback `127.0.0.1`, hostname `127.0.0.1`, có liên kết thiết bị, `TenGigE0/1/0/4`                                   | Khớp cả hai mẫu. `device_id=2d336a3f-5aa0-4af6-826f-d4444d556c61`       |
| Trạng thái               | `XR-001=DOWN`, `XR-002=UP`                                                                                           | `DOWN`, `UP`                                                            |
| Severity                 | `facility` và `severity` là `NULL`, `vendor_severity=3`, `normalized_severity=MAJOR`, nguồn `VENDOR`, không xung đột | Khớp cả hai mẫu                                                         |
| Giờ nguồn UTC            | `XR-001` ngày 13/11/2026 lúc `02:06:45.781000`, `XR-002` lúc `02:06:45.832000`, `time_status=inferred`               | Khớp cả hai mẫu                                                         |
| Giờ nhận UTC             | Nằm giữa giờ gửi mẫu và giờ đọc lại, trùng giữa raw creator và event                                                 | Cả hai là `2026-12-17T05:18:53.190736Z`, đọc lại lúc `05:18:54.418494Z` |

| Mẫu      | `raw_id`                               | `event_id`                             | `received_at` UTC             |
| -------- | -------------------------------------- | -------------------------------------- | ----------------------------- |
| `XR-001` | `93682318-dce5-47c0-8a43-a6de5554a6eb` | `6e993cec-82f5-4c5b-b507-a8740e482dfb` | `2026-12-17T05:18:53.190736Z` |
| `XR-002` | `19caaf87-b2a4-4091-904e-fa27c45feb39` | `1a60221f-22cb-4f6e-80b0-7bcc6af737f5` | `2026-12-17T05:18:53.190736Z` |

## 5. Ca biên và kiểm tra bền vững ngày 17/12/2026

Môi trường Windows, Python `3.12.10`, DB lab `n42` tại `192.168.79.130:5432`, PostgreSQL `16.15`, TimescaleDB `2.31.0`. Writer `n42_35_writer`, kết nối đọc độc lập `n42_vscode_kiet`. Catalog xác nhận Storage v2 qua khóa chính `events (id, received_at)` và FK raw creator. Lược đồ tham chiếu `20261201_n42_storage_v2_fresh.sql` tại `5040ff5bc12c50f1269b01dd6b222b2b2b0d05db`. SHA-256 của file test chạy cả hai lượt là `15a94b992039c42e8d675defa8c6d01472c5c36da2d8b2e1c24a28cfb71c96e5`.

Lệnh chạy bộ pytest là lệnh ở mục 4. Lượt đầy đủ trên loop mặc định kết thúc **5 passed, 1 failed in 24.79s**. Black và Flake8 đạt. [Diff bài test](evidence/n42-35/n42-35-edge-tests.diff) · [Stdout pytest, gồm ca chính chạy lại](evidence/n42-35/pytest-first-run.txt) · [Stdout chẩn đoán Selector](evidence/n42-35/pytest-selector.txt)

| Ca                                          | Scope                                             | Expected                                                                                                  | Actual                                                                                                                                                                                          | Kết luận                        |
| ------------------------------------------- | ------------------------------------------------- | --------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------- |
| Ca chính chạy lại                           | `replay:n42-35-8203b91e141c46df8b8e567d09976481`  | 2 gửi, 2 nhận, 2 parse, 2 raw và 2 event đã commit                                                        | Tất cả bằng 2. Hai raw khớp manifest, trạng thái DOWN/UP đúng, mỗi mẫu có một locator.                                                                                                          | `PASS`                          |
| Log lỗi xen hợp lệ                          | `replay:n42-35-f15cf0f766dd409da459d3ac8b093db1`  | 3 gửi, 3 nhận, 2 parse, 3 raw và 2 event. Raw lỗi `failed`, có lý do và locator `NULL`.                   | Đạt các bộ đếm. Raw `5ae053cb-682b-4729-b028-2e31938fedfd` có `invalid_pri`, cả `event_id` và `event_received_at` đều `NULL`. `XR-002` phía sau bản tin lỗi vẫn commit.                         | `PASS`                          |
| Tập rỗng                                    | `replay:n42-35-d3ed7e215e374d898e34a5cad2ae104f`  | 0 gửi, nhận, raw và event sau một chu kỳ flush                                                            | Sau 1,25 giây quan sát, tất cả đều bằng 0.                                                                                                                                                      | `PASS`                          |
| Datagram 0 byte, Windows Proactor           | `replay:n42-35-fd2c639f044349c988dfdbceeb8ba3aa`  | 2 gửi, 2 nhận, 1 drop rỗng và chỉ 1 raw, 1 event                                                          | 2 gửi, **1 nhận, 0 drop rỗng**. Mẫu hợp lệ tạo đúng 1 raw và 1 event.                                                                                                                           | `FAIL` ở bộ đếm nhận/drop       |
| Datagram 0 byte, chẩn đoán Windows Selector | `replay:n42-35-02ccd0daa3914da18908935f92a5e749`  | 2 gửi, 2 nhận, 1 drop rỗng và chỉ 1 raw, 1 event                                                          | Đúng tất cả kỳ vọng. Pytest báo `1 passed, 5 deselected in 2.45s`.                                                                                                                              | `PASS` trong cấu hình chẩn đoán |
| Bản tin sát cuối lượt                       | `replay:n42-35-e52ffdcf4bcc4550b5f4a0faefaa1e2e`  | Mẫu cuối vào 150 ms cuối cửa sổ gửi và đọc lại được trước khi dừng app                                    | Mẫu cuối gửi trước lúc đóng 141 ms. Đọc lại đúng 2 raw và 2 event sau commit, mẫu cuối xuất hiện đúng một lần.                                                                                  | `PASS`                          |
| Restart (`TC-INT-003`)                      | `replay:n42-35-8f4dc64faf314ec49844e93ea9b15a4a`  | App mới đọc lại cùng DB, 0 UDP mới, đúng 2 locator và `raw_id` ban đầu                                    | Sau restart, receiver nhận 0 gói. Đọc lại đúng 2 raw và 2 event, không đổi locator hoặc `raw_id`.                                                                                               | `PASS`                          |
| Raw creator (`commit_verify`)               | `n42_35_commit_verify_20261217054032` trên Ubuntu | Creator hợp lệ đọc lại được. Ca thiếu creator bị từ chối tại `COMMIT` với `23503` và truy vấn trả 0 dòng. | `committed_in_chunk = 1`, `orphan_commit_rejected = 1`. PostgreSQL báo `23503` tại `COMMIT` trên FK `fk_event_creator_v2`. Mã thoát `0`. [Log Ubuntu](evidence/n42-35/commit-verify-ubuntu.txt) | `PASS`                          |

Python `3.12.10` trên Windows Proactor chỉ gọi `datagram_received` khi payload có giá trị truthy. Gói `b""` bị bỏ qua trước callback và receiver không có cơ hội tăng `udp_dropped_empty`. Lượt Selector giữ cùng bài test và backend để kiểm tra sự khác biệt ở transport. Kết quả đó không thay cho kết quả `FAIL` trên cấu hình mặc định.

### Locator xác nhận trước và sau restart

| Mẫu      | `raw_id`                               | `event_id`                             | `received_at` UTC             |
| -------- | -------------------------------------- | -------------------------------------- | ----------------------------- |
| `XR-001` | `98625a79-c73b-42a3-94b2-8e4ff1da0d0a` | `daea0d72-f31d-4425-89ee-15df8e9eed0e` | `2026-12-17T05:28:43.212856Z` |
| `XR-002` | `3b2d3f10-37cd-4da5-8889-d4f54bf78bc9` | `7cb56275-9048-4274-b9e9-700dfca786b2` | `2026-12-17T05:28:43.213354Z` |

QA chạy [script `commit_verify`](../docker/migrations/20261201_n42_storage_v2_commit_verify.sql) bằng `psql` trong container `n42-db` trên Ubuntu. DB dùng một lần được bootstrap từ `5040ff5`, theo sáu file SQL trong `docker/init-db.sql`. Log xác nhận cả sáu chỉ báo của script bằng `1`, gồm ca khác trạng thái chuẩn hóa, ca khác scope và hai ca ràng buộc evidence của alert. Các lỗi `23503` và `23514` tương ứng là kết quả mong đợi của ca âm. DB `n42` của các lượt UDP không phải đích của script.

## 6. Điều kiện còn mở sau review

- **Windows.** Giữ nguyên bài test, kỳ vọng `udp_dropped_empty = 1` và kết quả Proactor `5 PASS, 1 FAIL`. Long phụ trách xử lý phía receiver. Nếu Long có bản sửa trước khi tạo PR N42-35, chạy lại cả sáu ca trên Windows trước khi tạo PR. Nếu bản sửa đến sau khi tạo PR, chạy lại sau và bổ sung log, SHA bản dựng và kết quả mới vào hồ sơ. Trong thời gian chờ, tiếp tục lượt Linux.
- **Linux.** Bộ sáu ca đã `PASS` trên Docker Engine Ubuntu. Kết quả và stdout đầy đủ được ghi ở mục 7.
- **Bằng chứng cho PR.** Diff, stdout pytest và log `commit_verify` trên Ubuntu nằm trong `docs/evidence/n42-35/`. SHA-256 của bài test trong mục 5 khớp file hiện tại. Đưa các file bằng chứng vào PR cùng bài test để reviewer mở được liên kết tương đối. Lượt `live` và API/UI tiếp tục theo dõi ở N42-73.

## 7. Kết quả pytest Linux ngày 17/12/2026

**PASS: `6 passed, 1 warning in 9.59s`.** Cảnh báo là `DeprecationWarning` của OpenTelemetry. Lượt chạy dùng Docker Engine Ubuntu, image Python `3.12.16`, cơ sở dữ liệu lab `n42` với PostgreSQL `16.15` và TimescaleDB `2.31.0`. SHA bản dựng `5040ff5bc12c50f1269b01dd6b222b2b2b0d05db`. SHA-256 test `15a94b992039c42e8d675defa8c6d01472c5c36da2d8b2e1c24a28cfb71c96e5` khớp cả lượt Windows và file hiện tại. [Stdout Linux đầy đủ](evidence/n42-35/pytest-linux-rerun.txt)

Lượt đầu dừng trước pytest ở `git rev-parse HEAD` do `.dockerignore` loại `.git` khỏi image. Lượt đạt bind mount checkout Ubuntu vào `/work` ở chế độ chỉ đọc. File stdout gốc trên Ubuntu là `~/n42-35-linux.LcaoLE/pytest-linux-rerun-20261217-060206.log`.

| Ca                     | Scope                                            | Expected/actual xác nhận được                                                                                    | Kết luận pytest |
| ---------------------- | ------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------- | --------------- |
| Ca chính               | `replay:n42-35-bde7e1cf97b64c9090fa16e0713c9bc3` | 2 gửi, 2 nhận, 2 parse, 2 raw `success` và đúng 2 event với trạng thái `DOWN`, `UP`.                             | `PASS`          |
| Log lỗi xen hợp lệ     | `replay:n42-35-afd2eb0851fb445c934efa98934cf3c3` | 3 gửi, 3 nhận, 2 parse, 1 fallback, 3 raw và 2 event. Raw lỗi có `invalid_pri` và cả hai phần locator là `NULL`. | `PASS`          |
| Tập rỗng               | `replay:n42-35-fda40b5ca7d84bf3a1c7ccf1419cc1ad` | 0 gửi, 0 nhận, 0 parse, 0 raw và 0 event.                                                                        | `PASS`          |
| Datagram 0 byte        | `replay:n42-35-2fdbf97a9a72484aa6ed83c0fed6a2f1` | 2 gửi, 2 nhận, 1 drop rỗng, 1 parse, đúng 1 raw và 1 event.                                                      | `PASS`          |
| Bản tin sát cuối lượt  | `replay:n42-35-b882b484496441f8b98c4c78519b4d88` | `XR-002` gửi trước lúc đóng cửa sổ khoảng 149 ms. Có 2 raw và 2 event sau `COMMIT`, mỗi mẫu xuất hiện một lần.   | `PASS`          |
| Restart (`TC-INT-003`) | `replay:n42-35-68f89fae1adf4db0ad5df706efe80ef3` | Log `restart_read` xác nhận 2 raw, hai locator và `raw_id` giữ nguyên, 0 datagram mới sau restart.               | `PASS`          |

| Mẫu trong ca restart Linux | `raw_id`                               | `event_id`                             | `received_at` UTC             |
| -------------------------- | -------------------------------------- | -------------------------------------- | ----------------------------- |
| `XR-001`                   | `1b7028f2-1c17-4065-a082-cf7870e7320e` | `bc1f231a-23e2-4ad2-8957-4af05ba920dc` | `2026-12-17T06:02:14.852600Z` |
| `XR-002`                   | `25b9495b-55d6-4f00-abec-bb170837b43d` | `960cea62-4473-497c-aee1-928cbdfdea42` | `2026-12-17T06:02:14.852648Z` |

## 8. Định danh DB và đối chiếu migration

| Mục             | Bằng chứng                                                                                                                                                                                                                                                                                                                                               |
| --------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Instance lab QA | Endpoint `192.168.79.130:5432`, container `n42-db` trên Ubuntu, DB `n42`. Hai lượt pytest ghi cùng thời điểm khởi động PostgreSQL `2026-12-17T04:00:11.036189Z`, PostgreSQL `16.15` và TimescaleDB `2.31.0`.                                                                                                                                             |
| SHA đã chạy     | Pytest Windows và Linux ghi HEAD `5040ff5bc12c50f1269b01dd6b222b2b0d05db` và SHA-256 file test `15a94b992039c42e8d675defa8c6d01472c5c36da2d8b2e1c24a28cfb71c96e5`. Bằng chứng lượt chạy tay cũ không ghi SHA của tiến trình app.                                                                                                                         |
| Lược đồ `n42`   | QA đã áp dụng chuỗi SQL từ `docker/init-db.sql` ở `5040ff5`. Đối chiếu catalog tại lab xác nhận `events` là hypertable, PK `(id, received_at)`, FK creator `DEFERRABLE INITIALLY DEFERRED`, trigger `trg_rule_activation_immutable`, view `alert_evidence_counts`, nhóm giá trị `relation_type` của N42-65, cột sinh `effective_ts` và hai index N42-67. |
| DB cô lập       | `n42_35_commit_verify_20261217054032` trên cùng Docker Engine Ubuntu. Log bootstrap xác nhận sáu file SQL trong `docker/init-db.sql` ở `5040ff5` được áp dụng trước khi chạy `commit_verify`.                                                                                                                                                            |

Chuỗi SQL ở `5040ff5` gồm `20261201_n42_storage_v2_fresh.sql`, `20261210_n42_38_activation_guard.sql`, `20261210_n42_38_seed_rules.sql`, `20261210_n42_65_evidence_roles.sql`, `20261213_n42_67_events_query_index.sql` và `default-rules.sql`. [Thứ tự bootstrap](../docker/init-db.sql) · [Log bootstrap và kiểm chứng DB cô lập](evidence/n42-35/commit-verify-ubuntu.txt)
