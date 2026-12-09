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

## Đo lại sau tối ưu DB round-trip

Giữ nguyên 1.000 interface, 250 transition/giây, phát 24 giây, chờ thêm 28
giây, batch 100 và mức 1/5 rule. Registry đã nạp giữ mapping rule ID bất biến.
Chuẩn bị workset đọc event và owner theo lô. Checkpoint được dùng lại trong
cùng giao dịch sau khi khóa, timer đổi state sẽ hủy bản giữ tạm để đọc lại.

| Tải / rule | Xử lý trước tối ưu | Xử lý sau tối ưu | Hệ số | Pending sau tối ưu | Thời gian sau (s) |
|---|---:|---:|---:|---:|---:|
| Đều / 1 | 900 | 1.600 | 1,78 | 5.400 | 54,29 |
| Đều / 5 | 400 | 900 | 2,25 | 6.100 | 54,16 |
| Dồn / 1 | 1.100 | 2.400 | 2,18 | 4.600 | 52,40 |
| Dồn / 5 | 400 | 900 | 2,25 | 6.100 | 54,63 |

Cả bốn lượt sau lưu đủ 7.000 raw/event và có 0 disposition sai, 0 lỗi worker.
RSS đỉnh khoảng 40,1–42,6 MiB. Lượt steady một rule được chạy lại riêng sau
khi test kết thúc. Lượt ban đầu trùng một phần test hồi quy đạt 2.300 event,
cho thấy số đo có dao động; bảng dùng lượt độc lập 1.600 event.

Thêm `--profile` để ghi số lần gọi và thời gian cProfile của thread worker.
Ở phép profile ngắn, trước tối ưu có 8.161 lần execute cho 400 event hoàn tất
(khoảng 20,4/event), sau tối ưu có 6.975 lần cho 500 event (khoảng 14,0/event).
Các phép này gồm startup và idle, nên tỷ lệ là chỉ báo của lượt thử. Profile
vẫn cho thấy SQL trong đánh giá, kiểm lịch và ghi state là chi phí đáng kể.
File kết quả có tiền tố `T062-optimized-` và `T062-profile-` nằm trong results.

T062 tiếp tục mở. Backlog sau tối ưu vẫn tăng dưới tải phát 250 transition/giây.
Tải PostgreSQL trọn một giờ và hiển thị UI vẫn NOT RUN.

Hồi quy sau tối ưu đạt 567 passed, 5 skipped và 653 subtests passed với
PostgreSQL lab. Black, flake8 và sensitive scan đạt.

## Chuẩn bị receipt tăng dần — 2026-12-09

Sau bản sửa lỗi `2907f56`, đo lại một cặp pilot steady/1 rule với cùng
1.000 interface, 7.000 input, rate 250, phát 24 giây, drain 28 giây và batch
100. Cả hai lượt bật `--profile` và chạy tuần tự. Kết quả gốc nằm ở
`results/T062-receipt-before.json` và `results/T062-receipt-after.json`.

Prepare cũ dựng lại receipt và hash toàn bộ danh sách sau mỗi event được
thêm. Batch 100 event cần 5.150 hash chỉ trong prepare. Bản mới tạo envelope
một lần, thêm input/locator tăng dần, tính hash một lần cho mỗi input và
cộng đúng kích thước JSON của hai mảng, kể cả dấu phân cách. Claim và xử lý
vẫn đọc/khóa event từ DB rồi xác minh hash theo receipt đã đóng băng.

| Chỉ số | Trước | Sau |
|---|---:|---:|
| Thời gian thực (s) | 53,39 | 53,47 |
| Rate phát quan sát (transition/s) | 248,32 | 249,66 |
| Event đã xử lý | 2.200 | 2.500 |
| Event pending | 4.800 | 4.500 |
| Tổng số gọi fingerprint | 117.700 | 7.500 |
| CPU process (s) | 15,06 | 10,77 |
| RSS đỉnh (MiB) | 39,71 | 39,88 |

Hai lượt đều lưu đủ 7.000 raw/event, không có lỗi worker hoặc disposition
sai. Số event hoàn tất tăng khoảng 13,6% trong cặp đo này. CPU process có
cả ingest/coverage/worker và ảnh hưởng của profiler; một cặp pilot chưa
chứng minh mức tăng ổn định. Chỉ những event hoàn tất mới có mẫu commit.

Sáu ca unit kiểm batch 100/1 rule và 500/5 rule, hash/locator đúng, giới hạn
receipt đúng đến một byte, owner Unicode và không claim/cache khi vượt
budget. Phép kiểm riêng truy vấn rebuild chưa cho thấy thêm index giúp
giảm thời gian rõ rệt nên không thay index/schema trong đợt này.

T062/T053 vẫn mở vì backlog còn tăng; PostgreSQL một giờ và hiển thị UI
vẫn **NOT RUN**. Đây là tối ưu prepare receipt, chưa giải quyết hết chi phí
SQL trên đường đánh giá/ghi kết quả.

Hồi quy sau tối ưu receipt trên PostgreSQL lab đạt **579 passed, 5 skipped,
653 subtests passed** trong 143,74 giây; hai cảnh báo deprecation từ dependency.
Black kiểm đủ 93 file, flake8 và sensitive scan đạt.

## Bulk claim và gộp kiểm tra timer — 2026-12-09

Claim đọc/khóa tối đa 500 locator bằng một `jsonb_to_recordset` join chính
xác `(id, received_at, scope)`, giữ thứ tự receipt và kiểm hash/trạng thái
của mọi input trước khi lưu receipt. Đường đánh giá vẫn đọc và kiểm lại
từng event dưới khóa. Timer gộp phép đọc failed barrier và receipt trong
một câu SQL; vẫn khóa bản ghi runtime và giữ quy tắc thứ tự event/deadline.

Trên PostgreSQL, claim 100 input dùng 7 câu SQL kể cả kiểm owner và ghi
receipt, so với 106 câu trước đó. Timer không có deadline đến hạn dùng
2 câu thay vì 3. Tám ca hồi quy kiểm số round-trip, locator thiếu/trùng,
metadata/hash/trạng thái bị sửa, rollback receipt và khóa dòng qua hai
kết nối cho đến commit.

Cặp pilot steady/1 rule dùng 1.000 interface, 7.000 input, phát 24 giây,
drain 28 giây, batch 100, đều bật profile. Baseline dùng hai adapter store
từ `67d8b3a`; bản tối ưu thay hai adapter này. Hai lượt chạy tuần tự trên
DB tạm riêng sau khi khởi động lại Docker, không chạy test song song.
File gốc: `results/T062-claim-before.json` và `results/T062-claim-after.json`.

| Chỉ số | Trước | Sau |
|---|---:|---:|
| Thời gian thực (s) | 52,45 | 53,25 |
| Rate phát quan sát (transition/s) | 247,74 | 248,45 |
| Event đã xử lý | 2.900 | 3.300 |
| Event pending | 4.100 | 3.700 |
| Lượt execute của thread profile | 35.028 | 33.013 |
| Execute / event hoàn tất | 12,08 | 10,00 |
| CPU process (s) | 8,45 | 8,27 |
| RSS đỉnh (MiB) | 40,30 | 40,27 |

Cả hai lưu đủ 7.000 raw/event, không có lỗi worker hoặc disposition sai.
Số event hoàn tất tăng khoảng 13,8% trong cặp đo này; các lượt execute có
cả startup/idle nên tỷ lệ chỉ là chỉ báo. Chưa chứng minh mức tăng ổn định
qua nhiều lượt hoặc các mức 3/5 rule và burst. Backlog vẫn tăng: T062/T053,
PostgreSQL một giờ và độ trễ hiển thị UI tiếp tục mở, **NOT RUN**.

Hồi quy sau tối ưu claim/timer trên PostgreSQL lab đạt **587 passed,
5 skipped, 653 subtests passed** trong 148,15 giây, hai cảnh báo deprecation
từ dependency. Black kiểm đủ 93 file, flake8 và sensitive scan đạt.

Remote sau đó bổ sung commit đồng bộ main `fef7bbe`. Đặt bản tối ưu SQL lên
sau commit này và chạy lại toàn bộ: **644 passed, 5 skipped, 669 subtests
passed** trong 188,86 giây, ba cảnh báo deprecation. Black kiểm đủ 109 file,
flake8 và sensitive scan đạt. Các adapter correlation nền không đổi trong
lần đồng bộ; cặp pilot claim/timer ở trên được đo trước lần đồng bộ này.
