# Kiểm thử tải correlation T062

Bộ phát tải ghi cặp raw và event giả lập vào Storage v2, công bố coverage
và chạy worker LinkFlap thật. Các thiết bị dùng chung tên interface nhưng có
ID riêng. Mỗi nhóm bắt đầu với một baseline. Tải danh định tạo 900.000
transition trong một giờ trên 1.000 interface, cộng 1.000 baseline.

Trỏ `N42_TEST_DB_DSN` tới PostgreSQL lab với quyền tạo DB tạm. Script tạo và
xóa DB riêng cho mỗi lượt. Không dùng DB ứng dụng làm nơi ghi tải. Báo cáo JSON
chứa số đếm và cấu hình thử, không ghi DSN. Tạo thư mục xuất trước khi chạy.

```powershell
New-Item -ItemType Directory -Force reports | Out-Null
python -m tests.performance.correlation_workload --groups 1000 --rate 250 --seconds 3600 --pattern steady --rules 1 --output reports/steady-1.json
python -m tests.performance.correlation_workload --groups 1000 --rate 250 --seconds 3600 --pattern burst --rules 5 --output reports/burst-5.json
python -m pytest tests/performance/test_correlation_load.py -q
```

Dùng `--rules 1`, `3` hoặc `5`. Tải đều chia lịch theo từng event. Tải dồn
gửi cả 1.000 interface trong một lượt mỗi 4 giây ở cấu hình danh định.
`--drain-seconds` giới hạn thời gian chờ backlog sau giai đoạn phát. Mã thoát 2
cho biết có lỗi hoặc đối soát chưa hoàn tất trong thời gian đã cấp.

Đối soát phân biệt input đã phát, raw đã lưu, event đã lưu, event đã xử lý
và event còn pending. Báo cáo kiểm đủ một disposition cho mỗi revision ứng
viên, đúng thiết bị/interface của event và evidence, cùng số alert kỳ vọng.
Số lượt đánh giá có thể tăng khi retry. Tồn đọng khi hết thời gian được báo
riêng để phân biệt dữ liệu chưa xử lý với dữ liệu mất khỏi storage.

`received_to_first_sampled_cutoff` đo đến lần lấy mẫu proof đủ chốt đầu tiên
sau khi normalization commit. `sampled_cutoff_to_db_commit_observed` đo từ
mốc đó đến khi worker trả về commit. Nếu sampler chưa quan sát được proof
trước commit thì ca đó không có mẫu cho đoạn hai. Báo cáo luôn ghi số mẫu.
Hiển thị API/UI là một phép đo khác và ở bộ này có trạng thái **NOT RUN**.

Để ghi metric định kỳ của worker, đặt `N42_CORRELATION_METRICS_SECONDS` lớn
hơn 0. Snapshot ghi số event theo trạng thái DB, số lượt đánh giá, ứng viên,
retry, lỗi theo revision, áp lực cache, tuổi backlog, histogram thời lượng
batch, số nhóm/quan sát và kích thước payload checkpoint. `process_cpu_seconds`
và RSS của harness gồm các thread phát tải, công bố coverage và chạy worker.
`poll_thread_cpu_seconds` chỉ đo thread poll. Kích thước DB gồm dữ liệu và
chỉ mục, cần đo WAL, CPU/RSS PostgreSQL riêng nếu đánh giá chi phí toàn hệ thống.

Các kết quả lab ở đây là phép đo từ dữ liệu giả lập đã chuẩn hóa đến DB.
Nghiệm thu UDP/API, frontend và mục tiêu đề xuất p95 2 giây/p99 5 giây cần
bộ chạy đầu cuối có timestamp hiển thị.

## Kết quả pilot ngày 2026-12-09

Báo cáo JSON từng lượt được lưu trong [results](results). Pilot được chạy
trước lần bổ sung phép kiểm danh tính alert chi tiết cuối cùng. Lượt smoke
năm rule đã chạy qua phép kiểm bổ sung đó.

Windows 11, AMD Ryzen 5 6600H, Python 3.12.16. Docker Linux có 12 CPU logic
và khoảng 11,3 GiB RAM. PostgreSQL 16.15 trên image TimescaleDB pg16, Storage
v2 mới cho từng lượt. Các lượt chạy tuần tự, một worker, batch tối đa 100,
cache tối đa 1.000 hoặc 5.000 nhóm theo số rule. Mỗi lượt phát 6.000
transition trong 24 giây cộng 1.000 baseline, cấp thêm 28 giây chờ backlog.
Thời gian thực có thể dài hơn vì worker hoàn tất giao dịch đang chạy.

| Tải | Rule | Transition/s phát thực tế | Hết phát đã xử lý | Cuối lượt đã xử lý | Pending cuối lượt | Pending đỉnh quan sát | Thời gian thực (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Đều | 1 | 248,9 | 500 | 900 | 6.100 | 6.500 | 52,68 |
| Đều | 5 | 247,8 | 200 | 400 | 6.600 | 6.800 | 59,69 |
| Dồn | 1 | 246,2 | 500 | 1.100 | 5.900 | 6.500 | 54,67 |
| Dồn | 5 | 245,8 | 200 | 400 | 6.600 | 6.800 | 53,44 |

Cả bốn lượt đối soát đúng 7.000 raw và 7.000 event, không có input sai nhóm,
disposition sai hoặc event failed. Bốn lượt kết thúc mã 2 vì còn backlog.
Worker chưa xử lý đến ngưỡng phát sinh alert ở các nhóm. Kỳ vọng sau khi
xử lý hết là 1.000 alert với một rule và 2.000 với năm rule. Lượt smoke riêng
cho năm rule hoàn tất đủ 22 event, 110 disposition và 10 alert, đúng nhóm
và revision.

| Tải / rule | Received → cutoff p95 / p99 (s), 7.000 mẫu | Cutoff → DB commit p95 / p99 (s) | Mẫu commit | CPU process (s) | RSS đỉnh (MiB) | Quan sát giữ trong DB | Payload checkpoint (B) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Đều / 1 | 6,21 / 6,78 | 49,56 / 49,56 | 900 | 8,14 | 39,7 | 900 | 333.000 |
| Đều / 5 | 13,30 / 14,20 | 56,56 / 56,56 | 400 | 9,23 | 40,1 | 2.000 | 740.000 |
| Dồn / 1 | 6,47 / 6,47 | 47,21 / 47,21 | 1.100 | 9,69 | 39,9 | 1.100 | 392.200 |
| Dồn / 5 | 12,50 / 12,50 | 50,32 / 50,32 | 400 | 8,28 | 40,6 | 2.000 | 740.000 |

Độ trễ commit chỉ bao gồm những event hoàn tất trước khi dừng đo. Các event
còn pending chưa có số đo đoạn này, nên percentile không đại diện cho toàn
bộ tải. Footprint DB cuối lượt khoảng 19,0–19,9 MiB, gồm schema và dữ liệu.
Tuổi event pending lâu nhất cuối lượt nằm trong khoảng 50,6–59,7 giây.

**Trạng thái nghiệm thu.** Pilot không theo kịp 250 transition/giây trên cấu
hình đã đo. Bộ kiểm tra lịch phát xác nhận đủ 900.000 transition theo mỗi
mẫu; lượt chạy PostgreSQL một giờ, độ trễ hiển thị và tài nguyên của toàn
pipeline vẫn **NOT RUN**. SC-005 chưa đạt ở pilot. SC-006 và nghiệm thu tải
đầu cuối vẫn mở. Các số đo footprint là mức quan sát được ở pilot, chưa
chứng minh ngân sách cho toàn bộ 1.000 interface đã xử lý ổn định trong một giờ.

Toàn bộ pytest local đạt 626 passed, 5 skipped và 653 subtests passed. Hai
cảnh báo deprecation từ thư viện phụ thuộc. Lượt cuối dùng Python 3.12 với
requirements pin và PostgreSQL lab. Trên host Windows này cần đặt
`GIT_CONFIG_COUNT=0` riêng trong tiến trình test để fixture môi trường không
khôi phục một Git override rỗng gây lỗi đọc SHA. Black/flake8 và sensitive scan đạt.
