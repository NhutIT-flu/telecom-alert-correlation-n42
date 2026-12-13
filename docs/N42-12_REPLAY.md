# N42-12 — Fixture và đối soát KB-01/KB-02

[N42-12](https://nhutp2945-1793259952237.atlassian.net/browse/N42-12) · FR-09/13 · AC-05/06 · TC-REP-001 · TC-COR-001–007, TC-COR-010.

Bộ fixture `n42-12-v6` dùng chuỗi quan sát, seed định danh và thời gian nguồn cố định. Log Cisco IOS XR được dựng theo định dạng của [corpus XR hiện có](../tests/parsers/fixtures/cisco_ios_xr.jsonl). Theo [review PR #31](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/31), phạm vi nghiệm thu hiện tại là Cisco IOS XR và Juniper. Hồ sơ này có bằng chứng Cisco local. Đối soát Juniper lab theo dõi tại [N42-70](https://nhutp2945-1793259952237.atlassian.net/browse/N42-70), còn tạo incident và liên kết bằng chứng theo dõi tại [N42-44](https://nhutp2945-1793259952237.atlassian.net/browse/N42-44). Hai ca Huawei được giữ làm tham chiếu lịch sử.

## KB-01 Link Flap

Quan sát ban đầu `UP` chỉ đặt trạng thái. Lần `UP → DOWN` đầu tiên là lần chuyển số 1. Đếm cả hai chiều và không đếm bản tin lặp cùng trạng thái. Theo review PR #31 và thiết kế KB-01, tại thời điểm sự kiện T, dùng cửa sổ `(T−60, T]`. Chỉ tạo cảnh báo khi có ít nhất 5 lần chuyển hợp lệ trên cùng thiết bị/cổng. Lần chuyển đúng mốc `T−60` đã ra khỏi cửa sổ.

60 giây là cửa sổ xét kích hoạt. Khi chuỗi flap tiếp diễn và cảnh báo còn hoạt động, nối các lần chuyển mới vào cùng cảnh báo, giữ nguyên incident ID, kể cả khi số lần chuyển trong cửa sổ tạm giảm dưới 5 rồi tăng lại. Ca này chưa đặt tiêu chí kết thúc cảnh báo.

| Ca | Dữ liệu | Số chuyển trong cửa sổ tại quan sát cuối | Kỳ vọng |
| --- | --- | --- | --- |
| KB01-N4 | 4 lần chuyển | 4 | Chưa đạt |
| KB01-N5 | 5 lần chuyển | 5 | Đạt ở lần 5 |
| KB01-N6 | 6 lần chuyển | 6 | Đạt ở lần 5, giữ cùng incident ở lần 6 |
| KB01-N20 | 20 lần chuyển trong 38 giây | 20 | Đạt ở lần 5, kiểm giữ một incident và cập nhật số event theo rule |
| KB01-W59 | Lần cuối ở giây 59 | 5 | Đạt |
| KB01-W60 | Lần cuối ở giây 60 | 4 | Không tạo incident. Lần chuyển ở giây 0 đã ra khỏi cửa sổ. |
| KB01-W60-CONTINUE | Đạt ở giây 59, chuyển tiếp ở 85, 90, 95, 100, 105 | 6 | Giữ 1 incident và nối 5 lần chuyển tiếp theo vào cùng ID khi còn hoạt động. Số lần trong cửa sổ còn 3 ở giây 85 và đạt lại 5 ở giây 100. |
| KB01-W61 | Lần cuối ở giây 61 | 4 | Chưa đạt vì trước đó chưa mở cảnh báo |
| KB01-REPEAT | 4 lần chuyển và một quan sát UP lặp | 4 | Chưa đạt |
| KB01-PORT | 3 lần trên mỗi cổng của một nguồn | 3 mỗi cổng | Chưa đạt |
| KB01-DEVICE | 3 lần trên cùng tên cổng của mỗi nguồn | 3 mỗi nguồn | Chưa đạt |

Đối với `KB01-DEVICE`, giữ `rows[].sent.source_ip` trong báo cáo khi nạp dữ liệu. File syslog phẳng chỉ chứa nội dung bản tin, nên khi lab gán một IP nguồn cho cả file thì cần tách replay theo nguồn hoặc dùng đường nhập có giữ metadata nguồn.

## KB-02 mất nguồn

Đối chiếu trực tiếp bằng parser trên Windows với múi giờ nguồn UTC+07. Nền commit và phiên bản Python được ghi trong báo cáo JSONL.

| Trường | KB02-SCENARIO, bản tin gốc trong [KB-02](scenarios/KB-02-power-failure.md) | KB02-RFC3164, cùng nội dung lỗi |
| --- | --- | --- |
| Trạng thái parse | `fallback`, `unsupported_format` | `parsed` |
| Raw | Giữ nguyên | Giữ nguyên |
| Vendor / mnemonic | `unknown` / rỗng | `huawei` / `POWER_SUPPLY_FAILED` |
| Message | Toàn bộ bản tin fallback | `Power supply module 2 was failed.` |
| UTC timestamp | `08:03:00`, lấy từ mốc nhận | `08:01:00`, suy ra năm từ mốc nhận |
| Severity syslog | `6`, mặc định của fallback | `3`, từ PRI `131` |

Giữ bản tin ISO và RFC 3164 làm hai mẫu tham chiếu riêng. Fixture và báo cáo lưu riêng `parser_expected` và kết quả thực tế. PRI 131 cho severity syslog `3`; mã hãng `/2/` là nguồn mức độ riêng. Mức nghiệp vụ để trống cho đến khi mapping được duyệt. Nếu sau này luật single-hit được duyệt và bật, đối chiếu một incident và source event ID. Hai ca Huawei được hoãn trong đợt Cisco/Juniper theo [KB-02 trên Confluence](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/3408107).

### KB-02 Cisco IOS XR: đối soát thử bằng công cụ N42-11

Phát lại một bản tin từ mẫu local `kb02-ios-xr.log` bằng N42-11. [Báo cáo thử nghiệm](evidence/N42-12/kb02-cisco-replay.json) ghi SHA-256, phiên bản bộ phát và nền commit receiver/parser. Báo cáo giữ hash thay cho nội dung bản tin đang chờ duyệt.

| Lớp kiểm thử | Kết quả |
| --- | --- |
| File | Xuất 1/1 bản tin. File đầu ra khớp từng byte với file đầu vào. |
| UDP loopback | Bộ phát gửi 1 datagram; receiver nhận và đưa 1/1 vào queue RAM. Payload khớp từng byte. |
| Parser Cisco | `fallback / missing_pri`; giữ nguyên raw. Chưa nhận diện mnemonic hoặc severity cho mẫu này. |
| Nghiệm thu KB-02 | Chờ mẫu đúng model và phiên bản IOS XR được duyệt. Chưa có bằng chứng thiết bị tự phát cảnh báo hoặc event đã lưu bền vững. Incident `NOT RUN`. |

Lượt thử này được ghi riêng với 13 ca fixture v6 và 92 datagram trong bảng tổng hợp bên dưới.

## Chạy và ghi bằng chứng

Chạy từ gốc repo. Đổi ID ca để xuất báo cáo cho ca tương ứng.

```powershell
python -m tools.n42_12_replay KB01-N5 --verify-replay --syslog-file kb01-n5.log --report kb01-n5.json
python -m tools.n42_12_replay KB02-SCENARIO --report kb02-scenario.json
python -m tools.n42_12_replay KB02-RFC3164 --report kb02-rfc3164.json
python -m pytest -q tests/test_n42_12_replay.py
```

| Bước đối soát | Nội dung ghi | Lần chạy local |
| --- | --- | --- |
| Bản tin gửi | Số dòng, nội dung raw, IP nguồn và ID ca | Báo cáo ghi đầu vào parser theo dòng |
| Receiver nhận | Kênh UDP, số nhận và raw theo từng datagram | Cisco IOS XR: 90/90 qua UDP loopback. Huawei tham chiếu: 2/2. Raw khớp byte. |
| Event đã parse | Event ID, trạng thái, lỗi nếu có, raw, timestamp và các trường chuẩn hóa | Báo cáo ghi kết quả parser local, gồm cả fallback |
| Incident và bằng chứng | Phiên bản luật, incident ID và danh sách event ID từ lab | `NOT RUN` |

Khi chạy tích hợp, ghi thêm commit backend, môi trường lab và phiên bản rule/config. So sánh theo ID ca, IP nguồn và raw đầu vào. Event ID của lần gọi parser local chỉ dùng cho lượt báo cáo đó.

## Kết quả local và truy vết từng ca

[Bằng chứng JSONL](evidence/N42-12/local-replay.jsonl) lưu một dòng mỗi ca, gồm đầu vào, kết quả parser từng trường, event ID, hash fixture và SHA-256 của hai lần xuất. Hai lần chạy dùng cùng fixture, seed, nền commit và mốc thời gian nguồn. So sánh toàn bộ byte file và thứ tự đầu vào kèm kết quả parser. Event ID vẫn lưu để truy vết từng lượt và được loại khỏi phép so sánh vì parser cấp UUID mới.

| Fixture | Ca truy vết | Parser local, số parse được / số đầu vào | Replay local | Receiver UDP / incident |
| --- | --- | --- | --- | --- |
| KB01-N4 | TC-COR-002 | 5/5 | PASS | 5/5 PASS / NOT RUN |
| KB01-N5 | TC-COR-001 | 6/6 | PASS | 6/6 PASS / NOT RUN |
| KB01-N6 | N+1 và tiếp diễn Link Flap — N42-44 | 7/7 | PASS | 7/7 PASS / NOT RUN |
| KB01-N20 | Tiếp diễn 20 lần chuyển Link Flap — N42-44 | 21/21 | PASS | 21/21 PASS / NOT RUN |
| KB01-W59 | TC-COR-004, biến thể trước biên | 6/6 | PASS | 6/6 PASS / NOT RUN |
| KB01-W60 | TC-COR-004 | 6/6 | PASS | 6/6 PASS / NOT RUN |
| KB01-W60-CONTINUE | Biến thể trước biên TC-COR-004 và tiếp diễn Link Flap — N42-44 | 11/11 | PASS | 11/11 PASS / NOT RUN |
| KB01-W61 | TC-COR-003 | 6/6 | PASS | 6/6 PASS / NOT RUN |
| KB01-REPEAT | TC-COR-002, biến thể lặp trạng thái | 6/6 | PASS | 6/6 PASS / NOT RUN |
| KB01-PORT | TC-COR-005 | 8/8 | PASS | 8/8 PASS / NOT RUN |
| KB01-DEVICE | TC-COR-006 | 8/8 | PASS | 8/8 PASS / NOT RUN |
| KB02-SCENARIO | Tham chiếu lịch sử TC-PAR-004 và TC-COR-010, log ISO gốc | 0/1, giữ raw trong fallback | PASS | 1/1 PASS / ngoài phạm vi đợt này |
| KB02-RFC3164 | Tham chiếu lịch sử TC-PAR-004 và TC-COR-010, biến thể RFC 3164 | 1/1, severity syslog 3 | PASS | 1/1 PASS / ngoài phạm vi đợt này |

Kết quả PASS ở cột replay chỉ xác nhận phần tái lập đầu vào và kết quả parser của TC-REP-001. Để kiểm đầu ra tương quan, chạy hai lượt qua cùng cấu hình lab và lưu incident, evidence IDs và kết luận theo rule version. TC-COR-008 (SYN Flood) và TC-COR-009 (BGP retry) dùng kịch bản khác. TC-COR-011 cần fixture ghép với luật CPU Temperature sau khi xác nhận phạm vi và build.

TC-COR-007 trên Confluence thuộc N42-18, dùng 100 sự kiện cùng khóa và thêm lượt gửi lại cùng `event_id` để kiểm bộ đếm và bằng chứng. Các fixture tiếp diễn Link Flap ở đây thuộc N42-44. [Đặc tả ca kiểm thử](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/3375173)

## Bằng chứng receiver UDP

[Báo cáo UDP JSONL](evidence/N42-12/udp-receiver.jsonl) phân loại 13 ca theo trường `scope`: 11 ca Cisco trong phạm vi hiện tại và 2 ca Huawei tham chiếu lịch sử. Receiver nhận đủ 90 datagram Cisco và 2 datagram Huawei. Cả 92 payload lấy từ queue RAM khớp byte. Các bộ đếm lỗi và drop đều là 0. Ca khác thiết bị dùng hai địa chỉ loopback riêng và giữ bảng ánh xạ IP nguồn fixture trong báo cáo.

Sau khi lấy khỏi queue, công cụ gọi parser với raw, IP nguồn và thời điểm do receiver ghi. Kết quả là 91 bản tin parse được và một fallback của KB02-SCENARIO. `RawEvent` chưa mang ID, nên đối soát receiver theo ca, thứ tự, IP nguồn và hash payload. Event ID trong báo cáo do parser cấp. Kết quả xác nhận đường UDP đến queue RAM. REST, File, lưu bền vững và engine tương quan chưa nằm trong lượt chạy này.

```powershell
python -m tools.n42_12_udp_check --report docs/evidence/N42-12/udp-receiver.jsonl
```
