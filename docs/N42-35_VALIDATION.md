# N42-35 — Báo cáo kiểm thử và bằng chứng bàn giao

Ticket [N42-35](https://nhutp2945-1793259952237.atlassian.net/browse/N42-35) · [Thiết kế kiểm thử](N42-35_DESIGN.md) · [Đối soát API/UI N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73)

## 1. Bằng chứng đầu vào

Lượt replay 14/12/2026 trên `9eecaaf` đã xác nhận nhận và parse 2/2 mẫu Cisco. [Bàn giao N42-74 v2, mục 8.4](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277)

## 2. Checklist thực hiện

**Tiến độ ngày 18/12/2026.** TL đã chấp thuận merge PR #57 tại `a432535`. Bản test sau review (`f3157c…`) đạt 6/6 trên Linux và đạt 6/6 trên Windows Proactor khi chạy với bản sửa receiver của PR #58 (`d42ee54`) trước merge. `commit_verify` đạt trên DB Storage v2 dùng một lần. Bản ghi Windows trước sửa (`15a94b…`) giữ kết quả 5/6. Còn lượt xác nhận Windows trên bản dựng tích hợp và bàn giao cho N42-73.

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
- [x] Chạy lại ca chính theo review PR #57 sau khi cấp quyền đọc hai cột `devices` cho `n42_vscode_kiet`. Cả `events.message` và ID thiết bị đều khớp với expected của hai mẫu. Xem mục 9.
- [x] Lưu lệnh chạy, kết quả pytest, bộ đếm, SHA tham chiếu, lược đồ, scope, bảng expected/actual và hai locator ở mục 4.
- [x] Chạy các ca biên và lưu expected/actual theo từng scope ở mục 5. Log lỗi xen hợp lệ, tập rỗng và bản tin sát cuối lượt đạt.
- [x] TL chốt nghiệm thu trên cả Windows và Linux, với kết quả ghi riêng theo nền tảng.
- [x] Chạy đủ sáu ca trên Windows Proactor với bản sửa receiver của PR #58 (`d42ee54`) trước merge. Kết quả `6 passed in 10.12s`. Ca 0 byte đạt 2 gửi, 2 nhận, 1 drop rỗng và đúng 1 raw cùng 1 event đã commit. [Stdout](evidence/n42-35/pytest-windows-pr58-premerge.txt)
- [x] Chạy lại cả sáu ca trên Windows Proactor tại commit hợp nhất `a7a4601`, chứa bản sửa receiver PR #58 và bộ test N42-35. Kết quả `6 passed in 10.09s`, kiểm thử bổ sung UDP receiver `44 passed in 8.86s`. Lưu SHA, event loop và stdout tại mục 13. Giữ kết quả Proactor 5/6 và lượt Selector chẩn đoán để truy vết.
- [x] Chạy đủ sáu ca trên Linux với bản test ban đầu (`15a94b…`). Log xác nhận `6 passed, 1 warning in 9.59s`.
- [x] Chạy lại đủ sáu ca trên Linux bằng bản test sau review (`f3157c…`). Kết quả `6 passed, 1 warning in 9.32s`. [Stdout](evidence/n42-35/pytest-linux-review.txt)
- [x] Đính kèm [stdout Linux đầy đủ](evidence/n42-35/pytest-linux-rerun.txt) và đối chiếu cả sáu scope, gồm ca tập rỗng và bộ đếm drop 0 byte.
- [x] Chạy `commit_verify` trên DB Storage v2 dùng một lần `n42_35_commit_verify_20261217054032`. Creator hợp lệ commit và đọc lại được. Ca thiếu creator bị từ chối ở `COMMIT` với `23503`, truy vấn sau đó trả 0 dòng. Mã thoát `0`.
- [x] Theo `TC-INT-003`, khởi động lại app trên cùng DB. Đọc lại đúng hai event với locator và `raw_id` cũ, mỗi mẫu vẫn có đúng một event.

### Hồ sơ PR và bàn giao cho N42-73

- [x] Đưa bài test, báo cáo và bằng chứng của bản đầu (`968100b`, SHA-256 test `15a94b…`) vào PR #57. Hồ sơ bản đầu ghi Linux đạt, `commit_verify` đạt và Windows còn lỗi Proactor.
- [x] Kiệt xác nhận N42-73 dùng DB `n42` trên lab QA `192.168.79.130:5432`, scope `live`, và cho phép chạy lượt riêng. Locator từ các lượt `replay:*` chỉ dùng làm bằng chứng kiểm thử DB.
- [x] Chạy lượt bàn giao riêng bằng manifest `N42-74-v1`. Đọc lại đúng hai event sau `COMMIT` và xác nhận API Events trên bản dựng `968100b` trả HTTP 200 cho cả hai locator. Gói bằng chứng và bảng ánh xạ ở mục 10.
- [x] Push bài test sau review (`f3157c…`), bằng chứng `message` và `device_id`, kết quả sáu ca Linux và lượt bàn giao `live` lên [PR #57](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/57) tại `a432535`.
- [x] TL đánh giá 9,3/10 và chấp thuận merge PR #57 tại `a432535`, đồng thời yêu cầu tiếp tục cập nhật bàn giao N42-73 và theo dõi kết quả Windows. [Review của TL](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/57#pullrequestreview-6396658594)
- [ ] Cập nhật PR #57 với bằng chứng Windows trước merge của PR #58. Bổ sung kết quả nghiệm thu Windows sau khi bản sửa được tích hợp.
- [ ] Gửi hai locator `live` cho [N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73) và ghi kết quả đối soát trên endpoint API triển khai và giao diện tại ticket đó.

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

- **Windows.** Kết quả Proactor `5 PASS, 1 FAIL` thuộc bản test ban đầu `15a94b…`. Bản sau review `f3157c…` đạt sáu ca trên Windows với receiver từ PR #58 trước merge theo mục 12. Chạy lại trên bản dựng chứa cả bộ test N42-35 và bản sửa receiver đã hợp nhất.
- **Linux.** Bản test ban đầu `15a94b…` đạt đủ sáu ca theo mục 7. Bản sau review `f3157c…` cũng đạt đủ sáu ca trên Linux theo mục 11.
- **Bằng chứng cho PR.** Đối chiếu kết quả theo SHA-256 file test trong stdout. Bản hiện tại là `f3157c…`; bằng chứng ca chính và bộ Linux nằm ở mục 9 và 11. Diff, stdout pytest và log `commit_verify` nằm trong `docs/evidence/n42-35/`. Lượt `live` và API/UI tiếp tục theo dõi ở N42-73.

## 7. Kết quả pytest Linux ngày 17/12/2026

**PASS của bản test ban đầu: `6 passed, 1 warning in 9.59s`.** Cảnh báo là `DeprecationWarning` của OpenTelemetry. Lượt chạy dùng Docker Engine Ubuntu, image Python `3.12.16`, cơ sở dữ liệu lab `n42` với PostgreSQL `16.15` và TimescaleDB `2.31.0`. SHA bản dựng `5040ff5bc12c50f1269b01dd6b222b2b2b0d05db`. SHA-256 test `15a94b992039c42e8d675defa8c6d01472c5c36da2d8b2e1c24a28cfb71c96e5` là phiên bản dùng cho lượt Linux và Windows ban đầu. Bản sau review (`f3157c…`) được ghi riêng ở mục 9. [Stdout Linux đầy đủ](evidence/n42-35/pytest-linux-rerun.txt)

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

## 9. Bổ sung theo review PR #57

Ca chính kiểm tra nguyên văn `events.message` và đối chiếu `events.device_id` với `public.devices.id` được tra bằng hostname loopback kỳ vọng `127.0.0.1`. Bản dựng tham chiếu `968100b31652f6590f4ab1d52342faff0a63e10f`, SHA-256 file test `f3157c11b09be0b760218b9f61e4d633e61520770a31c4b5add5abf99c5d3b17`. File test sửa nằm trong cây làm việc khi chạy. Môi trường `n42` tại `192.168.79.130:5432`, PostgreSQL `16.15`, TimescaleDB `2.31.0`, Storage v2 với khóa chính `(id, received_at)` và FK raw creator.

| Lượt | Kết quả |
| --- | --- |
| Scope `replay:n42-35-428a544985004d68b6e81a2c2d9e7c06` | **PASS**, `1 passed in 2.06s` sau khi cấp `SELECT (id, hostname)` trên `public.devices`. Writer `n42_35_writer`, reader độc lập `n42_vscode_kiet`. Có 2 gửi, 2 nhận, 2 parse, 2 raw và đúng 2 event đọc lại sau `COMMIT`. Message, hostname và ID thiết bị khớp ở cả hai mẫu. [Stdout lượt QA đạt](evidence/n42-35/pytest-review-main-qa-reader-pass.txt) |
| Scope `replay:n42-35-9ff39cd40e744bcf97126a3fc4c85ba9` | `1 passed in 2.21s`. 2 gửi, 2 nhận, 2 parse, 2 raw và 2 event đã commit. Kết nối đọc độc lập ở chế độ read-only dùng `n42_35_writer`, role đã có quyền đọc hai cột của `devices`. [Stdout](evidence/n42-35/pytest-review-main-writer-readonly.txt) |
| Scope `replay:n42-35-2c2f37096dac454bb16296f47c5f793e` | Lượt trước khi cấp quyền bị `BLOCKED`. Pytest dừng ở kiểm tra quyền `SELECT (id, hostname)` cho `n42_vscode_kiet` trước khi phát UDP. [Stdout lượt ban đầu](evidence/n42-35/pytest-review-main-qa-reader.txt) |

| Mẫu | `message` expected và actual | Hostname expected và actual | `device_id` expected và actual |
| --- | --- | --- | --- |
| `XR-001` | `Interface TenGigE0/1/0/4, changed state to Down` | `127.0.0.1` | `2d336a3f-5aa0-4af6-826f-d4444d556c61` |
| `XR-002` | `Interface TenGigE0/1/0/4, changed state to Up` | `127.0.0.1` | `2d336a3f-5aa0-4af6-826f-d4444d556c61` |

Kiểm tra âm trên bản sao dữ liệu trong bộ nhớ: thay riêng `message` hoặc `device_id` của `XR-001` đều khiến assertion thất bại. Không ghi thay đổi giả lập vào DB. Kết quả Windows Proactor trước bản sửa BE1 là `5 PASS, 1 FAIL` ở mục 5. Kết quả kiểm thử PR #58 trước merge nằm ở mục 12.

## 10. Gói bằng chứng bàn giao N42-73 trên scope `live`

| Mục | Kết quả |
| --- | --- |
| Đích Kiệt xác nhận | Instance lab QA `192.168.79.130:5432`, DB `n42`, scope `live`. PostgreSQL `16.15`, TimescaleDB `2.31.0`. |
| Mã lượt và bản dựng | `n42-35-live-review-b7068c7b00aa4b239a217836e3f04498`, SHA `968100b31652f6590f4ab1d52342faff0a63e10f`, manifest `N42-74-v1`. |
| Đọc lại sau `COMMIT` | Trong cửa sổ nhận của lượt, 2 gửi, 2 nhận, 2 parse, 2 raw và 2 event. `XR-001` là `DOWN`, `XR-002` là `UP`. Hai mẫu khớp raw SHA-256, message và liên kết thiết bị. Role `n42_vscode_kiet` đọc raw và event. Tra thiết bị bằng kết nối chỉ đọc riêng của `n42_35_writer`. |
| Kiểm chứng API | Gọi route `GET /api/v1/events/{id}` của app FastAPI tại `968100b` qua ASGI, dùng chính DB lab. Gửi cả `event_timestamp` và `received_at`. Hai phản hồi HTTP 200 có đúng ID, thời gian sự kiện, thời gian nhận và hostname. [Log truy vấn và phản hồi API](evidence/n42-35/api-live-handoff.txt) |

| Sample ID | `event_id` | `received_at` UTC | `raw_id` | `event_timestamp` UTC | API |
| --- | --- | --- | --- | --- | --- |
| `XR-001` | `8a52dc80-99f1-49d4-b218-bcf055bfe49b` | `2026-12-17T16:37:20.356451Z` | `c137e0dd-f0db-4d88-96a5-2b60865fdb94` | `2026-11-13T02:06:45.781000Z` | `200`, `DOWN` |
| `XR-002` | `e34a8c01-030e-4574-a977-efe984eae166` | `2026-12-17T16:37:20.356451Z` | `854d8e1d-6b52-4567-89a0-ae13add0f4fb` | `2026-11-13T02:06:45.832000Z` | `200`, `UP` |

Hai locator trên sẵn sàng để chuyển cho N42-73. Bằng chứng API hiện tại đến từ app chạy cục bộ qua ASGI với DB lab đã chốt. N42-73 tiếp tục kiểm tra trên endpoint API triển khai và giao diện. Giữ nguyên các locator `replay:*` ở các mục trước để truy vết kết quả pytest. [N42-73](https://nhutp2945-1793259952237.atlassian.net/browse/N42-73) · [API chi tiết](../app/api/events.py) · [Bộ lọc scope](../app/store/event_read.py)

## 11. Chạy lại đủ sáu ca Linux sau review PR #57

**PASS: `6 passed, 1 warning in 9.32s`.** Docker Engine Ubuntu với Python `3.12.16`, DB lab `n42` tại `192.168.79.130:5432`, PostgreSQL `16.15`, TimescaleDB `2.31.0`, writer `n42_35_writer`, reader `n42_vscode_kiet`. HEAD đã kiểm thử `968100b31652f6590f4ab1d52342faff0a63e10f`, kèm file test sửa có SHA-256 `f3157c11b09be0b760218b9f61e4d633e61520770a31c4b5add5abf99c5d3b17`. [Stdout đầy đủ](evidence/n42-35/pytest-linux-review.txt)

| Ca | Scope | Kết quả |
| --- | --- | --- |
| Ca chính | `replay:n42-35-4538fac1cc9842c0af989a4a0a730851` | 2 gửi, 2 nhận, 2 parse, 2 raw và đúng 2 event sau `COMMIT`. Hai mẫu khớp cả `message` và `device_id`. |
| Log lỗi xen hợp lệ | `replay:n42-35-2235b1d9d96c400fb72a5d38a6e648ab` | 3 gửi, 3 nhận, 2 parse, 3 raw và 2 event. Raw lỗi `invalid_pri` có locator `NULL`. |
| Tập rỗng | `replay:n42-35-962a334448074a0984c564c6e7abf901` | 0 gửi, 0 nhận, 0 raw và 0 event. |
| Datagram 0 byte | `replay:n42-35-2edc8baaa6c44e7ab2807eae3e37029c` | 2 gửi, 2 nhận, 1 drop rỗng, 1 raw và 1 event hợp lệ. |
| Bản tin sát cuối lượt | `replay:n42-35-71b37faa8765474a985f43999a4ab376` | Mẫu cuối gửi trước lúc đóng cửa sổ khoảng 148 ms. Đọc lại đúng 2 raw và 2 event sau `COMMIT`. |
| Restart `TC-INT-003` | `replay:n42-35-d9924ec3d555496199c5f1f3605a8230` | Hai locator và `raw_id` giữ nguyên, 0 gói UDP nhận sau restart. |

Lượt này xác nhận bản test sau review trên Linux. Kết quả Windows Proactor của bản ban đầu được giữ ở mục 5. Hai locator `live` bàn giao API vẫn lấy từ mục 10.

## 12. Kiểm thử Windows Proactor với PR #58 trước merge

Lượt chạy ngày 18/12/2026 theo giờ Việt Nam đạt **`6 passed in 10.12s`**, mã thoát `0`. App và receiver chạy trên Windows với Python `3.12.10` và `ProactorEventLoop` mặc định. Mã receiver đến từ [PR #58](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/58), nhánh `feature/N42-32-udp-buffer-tuning`, SHA `d42ee54f0613a59658c57a05cb6fc8128fc0a9da`. Bài test từ N42-35 có SHA-256 `f3157c11b09be0b760218b9f61e4d633e61520770a31c4b5add5abf99c5d3b17`. Writer dùng `n42_35_writer` và kết nối đọc độc lập dùng `n42_vscode_kiet` trên DB lab `n42`, PostgreSQL `16.15`, TimescaleDB `2.31.0`. [Stdout Windows trước merge](evidence/n42-35/pytest-windows-pr58-premerge.txt)

| Ca | Kết quả |
| --- | --- |
| Luồng chính, log lỗi xen hợp lệ, tập rỗng và bản tin sát cuối lượt | Đạt các assertion về bộ đếm, số raw/event và dữ liệu đọc lại sau commit theo từng scope. |
| Datagram 0 byte | Scope `replay:n42-35-d73f2a2c9e73421583b63faee833af9d`. Expected và actual cùng là 2 gửi, 2 nhận, 1 drop rỗng, 1 raw và 1 event đã commit. |
| Restart `TC-INT-003` | Scope `replay:n42-35-811895f3d0914ee393751196fbb419cd`. Giữ đúng hai locator và `raw_id`, receiver ghi nhận 0 datagram mới sau restart. |

Lượt này xác nhận bản sửa trên checkout PR #58 trước merge. Lượt xác nhận Windows tiếp theo sẽ dùng SHA của bản dựng chứa cả bộ test N42-35 và bản sửa receiver đã hợp nhất.

## 13. Xác nhận Windows sau khi merge bản sửa receiver (18/12/2026)

QA chạy lại bộ test trên mã nguồn đã hợp nhất từ `main`, commit `a7a4601bdd37300bf09fca452c58cc91d05e2bf8` (merge [PR #58](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/58)), bao gồm cả bộ kiểm thử từ [PR #57](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/57). Môi trường Windows, Python `3.12.10`, `ProactorEventLoop`; DB lab `n42` trên PostgreSQL `16.15`, TimescaleDB `2.31.0`. Writer `n42_35_writer` và kết nối đọc độc lập `n42_vscode_kiet`. SHA-256 file test N42-35 là `f3157c11b09be0b760218b9f61e4d633e61520770a31c4b5add5abf99c5d3b17`.

- `python -X utf8 -m pytest -q -s -rs -p no:cacheprovider --basetemp <thu-muc-tam> tests/test_n42_35_udp_to_db.py`: **6 passed in 10.09s**, mã thoát `0`.
- `python -X utf8 -m pytest -q -s -rs -p no:cacheprovider --basetemp <thu-muc-tam> tests/test_udp_ingestion.py`: **44 passed in 8.86s**, mã thoát `0`.
- [Stdout đầy đủ của hai lệnh trên](evidence/n42-35/pytest-windows-postmerge.txt), gồm SHA, phiên bản Python, event loop, scope và kết quả expected/actual.

| Ca | Scope | Expected và actual đã đối chiếu | Kết luận |
| --- | --- | --- | --- |
| Luồng chính | `replay:n42-35-1f17281b5c31420f8338fb14339a52c8` | 2 gửi, 2 nhận, 2 parse, 2 raw và 2 event đã commit. | PASS |
| Log lỗi xen hợp lệ | `replay:n42-35-8c3171bc0b8d4a7b87b20363c63110bf` | 3 gửi, 3 nhận, 2 parse, 1 fallback, 3 raw và 2 event đã commit. | PASS |
| Tập rỗng | `replay:n42-35-0ea1b0f3eec24d0b9742655277bf9412` | 0 gửi, 0 nhận, 0 raw và 0 event. | PASS |
| Datagram 0 byte | `replay:n42-35-f362673f89784766aa2a2f8a4cfeafbb` | 2 gửi, 2 nhận, 1 vào queue, 1 drop rỗng, 1 raw và 1 event đã commit. | PASS |
| Bản tin sát cuối lượt | `replay:n42-35-956c45795e7542e596b66d4c94048e6e` | 2 gửi, 2 nhận, 2 parse, 2 raw và 2 event đã commit; mẫu cuối có đúng một locator. | PASS |
| Restart `TC-INT-003` | `replay:n42-35-7d23ea5dad9f4005970bff51cf30d1da` | Hai event và `raw_id` giữ nguyên trước và sau restart app, receiver ghi nhận 0 datagram mới. | PASS |

**Kết luận Windows sau merge:** bản sửa receiver giải quyết ca datagram 0 byte trên Proactor theo kỳ vọng `udp_dropped_empty=1`. Toàn bộ sáu ca tích hợp N42-35 và 44 ca receiver đều đạt trên bản dựng đã hợp nhất. Kết quả này hoàn tất phần kiểm thử Windows còn mở tại checklist.
