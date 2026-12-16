# N42-72 — Hồ sơ bàn giao nguồn Syslog Cisco IOS XR từ router ảo

Cập nhật ngày **16/12/2026**. **Kết quả kiểm thử Cisco XRv đã đạt** trên BE1 `9eecaaf`. Ca Tắt cổng nhận và chuẩn hóa **1/1**, ca Bật cổng **4/4**. Payload UDP tại đầu vào relay và raw tại BE1 khớp byte và SHA-256 cho **5/5 bản tin mục tiêu**. Cổng kiểm thử đã được khôi phục về `up/up`.

| Nội dung | Thông tin |
| --- | --- |
| Phụ trách QA | Ngô Châu Kiệt dựng lab, chạy hai ca và tổng hợp bằng chứng |
| Phối hợp BE1 | Phạm Hoàng Long phối hợp kết nối receiver và xác nhận đầu vào |
| Nhánh triển khai | `qa/N42-72-cisco-ios-xr-syslog-lab` |
| Bản dựng BE1 dùng để nghiệm thu | `9eecaaf370342e6e8023f038ce42fb5ebd8abaa3` |
| Trạng thái bàn giao | QA đã kiểm chứng và đóng gói bằng chứng. Đã bàn giao bộ dữ liệu cho N42-35 và ghi nhận giới hạn đối chiếu timestamp của lab. Còn gửi TL review lại N42-72. |

[N42-72 trên Jira](https://nhutp2945-1793259952237.atlassian.net/browse/N42-72) · [Biên bản kỹ thuật 30/11](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/11174023) · [Biên bản 04/12, mục 3.2 và Action Log](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/14450689)

## 1. Đối chiếu tiêu chí Jira

| Tiêu chí | Kết quả và bằng chứng |
| --- | --- |
| Có cấu hình lab và hướng dẫn tái lập UP/DOWN | Mục 2 ghi cấu hình XRv, tuyến UDP, phiên bản và múi giờ. Mục 3 mô tả điều kiện ban đầu, trình tự chạy và tiêu chí kiểm tra từng ca. |
| Chạy Down và Up độc lập qua Web QA | Ảnh Web ngày 16/12 ghi ca Down từ `up/up` sang `administratively down`, tiếp theo là ca Up từ `administratively down` về `up/up`. Mỗi ca có ảnh Web, PCAP và JSONL riêng ở mục 4. |
| Receiver nhận được bản tin gốc của mỗi thao tác | Một bản tin từ ca Down và bốn bản tin từ ca Up đến BE1. Cả năm bản tin có bản thu tương ứng ở đầu vào relay. |
| Đối chiếu thiết bị, IP nguồn, cổng, trạng thái và thời gian | Mục 4 ghi tag XRv, IP nguồn ở từng điểm thu, cổng, sequence, mnemonic, trạng thái, giờ sự kiện và giờ nhận. Bảng SHA-256 xác nhận raw khớp cả hai đầu. |
| Có log, cấu hình mẫu và hướng dẫn chạy lại cho N42-70 và N42-35 | Mục 5 chỉ rõ các tệp gốc cần bàn giao và thông tin đối soát cho từng ticket. |

Hồ sơ này kiểm chứng **nguồn Cisco XRv → UDP → BE1 Parser**. N42-35 phụ trách phần đối soát ghi DB. Với các ca Juniper thuộc N42-70, trạng thái vận hành được đối chiếu theo `ifOperStatus`. [N42-70 v3](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/18186244) · [N42-35](https://nhutp2945-1793259952237.atlassian.net/browse/N42-35)

## 2. Môi trường và cấu hình lab

| Thành phần | Cấu hình hoặc bằng chứng |
| --- | --- |
| Router | Cisco IOS XRv **6.1.3**. PNETLab List of Nodes ngày 16/12 ghi image `xrv-k9-6.1.3`. Lệnh `show version` trên console XRv lúc `03:59:54.331 UTC` ngày 16/12 xác nhận IOS XR `6.1.3[Default]` và image đang chạy `bootflash:disk0/xrvr-os-mbi-6.1.3/mbixrvr-rp.vm`. |
| Phiên và node PNETLab | Ảnh Running Lab Sessions ngày 16/12 ghi phiên `/N42-Syslog-Lab/N42_11.unl`, Session Host `admin`, với hai node đang chạy. List of Nodes xác nhận `xrv` là node ID `2`, console chính Telnet port `30014`. Port này khớp đích `<PNETLAB_HOST>:30014` trong nhật ký Web QA của hai ca. Địa chỉ máy chủ cụ thể có trong ảnh Web của gói bằng chứng nội bộ. Topology hiển thị `xrv`, `JVRR` và `Cloud-Management`. |
| Cổng kiểm thử | `GigabitEthernet0/0/0/0`. Topology ghi đường dữ liệu `xrv Gi0/0/0/0 → JVRR em1` theo nhãn giao diện trên sơ đồ. Console ngày 15/12 ghi IP dữ liệu `10.10.10.1/30`. Đường quản lý `MgmtEth0/0/CPU0/0` của XRv nối riêng vào `Cloud-Management` để router vẫn gửi được log khi tắt cổng dữ liệu. Topology cũng hiển thị `JVRR em0` nối vào `Cloud-Management`. |
| Định danh router | Tag trong raw là `n42-11-xrv`. |
| XRv → relay | PCAP ngày 16/12 quan sát nguồn `192.168.79.164:514/UDP` đến `192.168.79.128:5514/UDP`. Console ngày 15/12 từng ghi IP quản lý `192.168.79.163`. Khi tái lập, xác nhận IP của phiên hiện tại trước khi đặt bộ lọc. |
| Web QA → BE1 | Web QA thu qua relay và chuyển tiếp bằng kênh UDP. Receiver Windows nghe `192.168.79.1:5514/UDP` và ghi IP đầu gửi `192.168.79.130`. IP này là địa chỉ chuyển tiếp mà BE1 quan sát. |
| Bản Web QA | Container `n42-qa-qa-generator-1`, image `n42-qa-qa-generator`, image ID `sha256:71a68b74b3c783ddb6c957142725370a31fa84b87eec67721ab5eac8f1241bce`. Docker ghi container được tạo `2026-12-09T11:48:44.392960344Z` và khởi động `2026-12-16T03:06:05.710720921Z`, trước hai ca lúc 03:32 và 03:37 UTC. `docker image inspect` trả `revision=<no value>` cho label `org.opencontainers.image.revision`. Hồ sơ định danh bản Web bằng image ID, Git SHA chưa xác minh. |
| Múi giờ | Console XRv ngày 15/12 ghi `UTC0`, nguồn `Hardware calendar`. Hai JSONL ngày 16/12 ghi collector `UTC`. Giờ trong header XRv thiếu năm và offset nên parser đánh dấu `timestamp_origin=INFERRED`. |

**Đối chiếu Git SHA của Web QA.** `docker image inspect` ghi image được tạo lúc `2026-12-09T11:48:44.130770221Z` (18:48:44 giờ Việt Nam). Lịch sử image ghi hai lớp BuildKit `COPY tools/generator.py` và `COPY tools/qa_generator` tại `11:48:44 UTC` cùng ngày. Hai dòng này xác nhận các đường dẫn mã được chép vào image tại mốc build. Git SHA của nguồn vẫn chưa xuất hiện trong metadata đã kiểm tra.

Đã lấy SHA-256 của 14 file nguồn trực tiếp từ container đã chạy. So với 67 phiên bản nguồn liên quan trong nhánh, ref và reflog Git cục bộ, có kiểm tra cả hai kiểu xuống dòng LF và CRLF. Chưa có commit nào khớp toàn bộ. Hai bản gần nhất là `8432ecc` và `ec5d01b`, mỗi bản khớp 10/14 file khi xét kiểu xuống dòng và đều được ghi sau lúc image được tạo. Trong các commit có mốc giờ trước lúc tạo image, `8125e3b` khớp nhiều nhất với 8/14 file. Hồ sơ định danh bản Web bằng image ID. Để xác minh Git SHA cần thêm log build hoặc bản ghi triển khai gắn commit nguồn với chính image ID đó. Bảng checksum nguồn nằm trong tệp `N42-72-web-qa-source-sha256.txt` của bộ bằng chứng nội bộ.

QA đã rà các tệp có tên khớp mẫu log build, log triển khai hoặc provenance trong `~/n42-lab` trên Ubuntu, tối đa ba cấp thư mục, theo mốc sửa đổi từ ngày 09/12 đến trước ngày 11/12. Lệnh tìm không trả về tệp nào trong phạm vi này. Bằng chứng cần tiếp tục truy là bản ghi của người build hoặc của job CI đã tạo đúng image ID đã nêu.

Cấu hình logging dưới đây lấy từ console XRv ngày 15/12 và dùng làm mẫu cho phiên được cấp. Trên phiên đã có cấu hình, dùng `show running-config logging` để kiểm tra trước khi chạy.

```text
logging trap informational
logging 192.168.79.128 vrf default port 5514
logging hostnameprefix n42-11-xrv
```

[Runbook Web điều khiển XRv và Docker](N42-11_WEB_DIEU_KHIEN_XRV.md) · [Runbook nhận Syslog tại BE1](N42-11_BE1_NHAN_SYSLOG_XRV.md)

## 3. Hướng dẫn tái lập hai ca trên PNETLab

### Chuẩn bị

1. Mở Web QA theo runbook Docker, chọn node Cisco XRv của phiên lab và kết nối console. Ghi tên phiên/node, đích console, phiên bản XRv và SHA hoặc image digest của Web.
2. Trên console XRv, chạy `show version`, `show ipv4 interface brief`, `show running-config logging`, `show clock detail` và `show interfaces GigabitEthernet0/0/0/0`. Xác nhận IP quản lý, đích relay và trạng thái cổng.
3. Trên Web QA chọn **UDP** và nhập IP/cổng BE1 đã cấu hình. Với tuyến của lượt 16/12, đích là `192.168.79.1:5514`.
4. Mở bộ thu BE1 từ thư mục checkout có `app/receiver/consumer.py` và môi trường `.venv`. Dùng `git rev-parse HEAD` để kiểm tra SHA BE1 đã chọn trước khi mở capture.

### Ca CXR-LAB-DOWN

1. Trên **shell Linux của máy nhận Syslog trực tiếp từ router**, mở capture relay. Lệnh dưới dùng IP XRv quan sát ngày 16/12. Thay IP nguồn, IP relay hoặc cổng nếu phiên lab đã đổi.

   ```bash
   sudo tcpdump -i any -nn -s 0 -U -w "/tmp/N42-72-DOWN-$(date -u +%Y%m%dT%H%M%SZ).pcap" 'udp and src host 192.168.79.164 and dst host 192.168.79.128 and dst port 5514'
   ```

2. Trong **PowerShell Windows tại gốc checkout BE1**, nhập đường dẫn đến `capture-xrv-9eecaaf.ps1` khi được hỏi, mở capture và đợi `UDP READY`. Script của lượt kiểm thử được lưu ở `N42-70-QA-20261214/capture-xrv-9eecaaf.ps1` trong workspace QA.

   ```powershell
   git rev-parse HEAD
   $qaCaptureScript = Read-Host 'Duong dan day du den capture-xrv-9eecaaf.ps1'
   & $qaCaptureScript -Case CXR-LAB-DOWN -BindIp '192.168.79.1' -Port 5514 -CaptureSeconds 180 -SourceTimezone UTC
   ```

3. Khi relay báo `listening`, BE1 báo `UDP READY` và cổng đang `up/up`, bấm **KB-01 · Tắt cổng**. Ghi giờ thao tác UTC từ Web, lưu ảnh trước/sau và đường dẫn `Evidence:` của JSONL.
4. Xác nhận cổng ở trạng thái `administratively down`. Đợi JSONL ghi dòng `summary` và dừng capture relay bằng **Ctrl+C**. Giữ PCAP Down và JSONL Down để đối chiếu. Giữ cổng ở trạng thái Down để chuẩn bị ca Up.

### Ca CXR-LAB-UP

1. Mở lại capture relay với tên tệp `N42-72-UP-…pcap`. Mở lại capture BE1 với `-Case CXR-LAB-UP`, cùng SHA, listener và múi giờ. Chờ cả hai bộ thu sẵn sàng.
2. Khi cổng đang `administratively down`, bấm **KB-01 · Bật cổng**. Ghi giờ thao tác UTC, lưu ảnh xác nhận cổng trở lại `up/up` và lưu PCAP, JSONL riêng.
3. Đọc `summary` của BE1 và đối chiếu mỗi bản tin mục tiêu với PCAP. Tiêu chí đạt là cổng chuyển đúng trạng thái, có Syslog tương ứng cho mỗi thao tác, BE1 nhận và chuẩn hóa đủ bản tin Web QA đã chọn gửi, và payload mục tiêu khớp ở hai điểm thu. Số lượng **1/1** và **4/4** bên dưới là kết quả thực tế của lượt 16/12.

Nếu Web ghi đã gửi UDP nhưng JSONL trống, kiểm tra khoảng thời gian capture, listener Windows và IP/cổng đích trên Web. Nếu relay không bắt được gói với bộ lọc IP, kiểm tra IP quản lý trong phiên hiện tại. Trên lab có thể thu ngắn theo `udp dst port 5514` để xác định IP thực tế. Nếu BE1 nhận raw nhưng parser trả `fallback`, giữ nguyên raw và kiểm tra SHA trong bản ghi `start` cùng trường `parse_error`.

## 4. Expected/Actual và đối chiếu raw ngày 16/12/2026

| Ca | Expected | Actual | Web thu / gửi | BE1 nhận / parsed |
| --- | --- | --- | --- | --- |
| Down | Cổng từ `up/up` sang `administratively down`. Bản tin xuống cổng được BE1 nhận và chuẩn hóa. | Ảnh Web ghi `up/up → administratively down / administratively down`. Relay và BE1 có sequence `48`, trạng thái `DOWN`. | 1 / 1 | 1 / 1 |
| Up | Cổng đang `administratively down` trở lại `up/up`. BE1 nhận và chuẩn hóa bản tin lên cổng cùng các bản tin kèm theo mà Web gửi. | Ảnh Web ghi cổng trở lại `up/up`. Relay và BE1 có sequence `53–56`, gồm hai `DOWN` rồi hai `UP` từ link và line protocol. | 4 / 4 | 4 / 4 |

Hai dòng `summary` ghi **0 datagram bị cắt, 0 datagram rỗng, 0 gói bị bỏ do queue đầy, 0 lỗi UDP, 0 fallback và 0 lỗi consumer**. Cả năm bản tin có tag `n42-11-xrv`, cổng `GigabitEthernet0/0/0/0`, `parse_status=parsed` và `parse_error=null`.

| Ca | Sequence | Mnemonic | State | Sự kiện XRv (UTC) | PCAP relay (UTC) | BE1 nhận (UTC) | PCAP − XRv (giây) | BE1 − PCAP (giây) |
| --- | ---: | --- | --- | --- | --- | --- | ---: | ---: |
| Down | 48 | `PKT_INFRA-LINK-5-CHANGED` | `DOWN` | 03:29:53.154000 | 03:32:58.223397 | 03:33:00.212759 | 185,069 | 1,989 |
| Up | 53 | `PKT_INFRA-LINK-3-UPDOWN` | `DOWN` | 03:34:05.287000 | 03:37:11.138681 | 03:37:12.775693 | 185,852 | 1,637 |
| Up | 54 | `PKT_INFRA-LINEPROTO-5-UPDOWN` | `DOWN` | 03:34:05.287000 | 03:37:11.239971 | 03:37:12.775693 | 185,953 | 1,536 |
| Up | 55 | `PKT_INFRA-LINK-3-UPDOWN` | `UP` | 03:34:05.327000 | 03:37:11.391618 | 03:37:12.783639 | 186,065 | 1,392 |
| Up | 56 | `PKT_INFRA-LINEPROTO-5-UPDOWN` | `UP` | 03:34:05.327000 | 03:37:11.475558 | 03:37:12.783639 | 186,149 | 1,308 |

Sequence `48` giữ nguyên cụm `Administratively Down` trong nội dung nguồn. Cột sự kiện lấy từ `actual.event_timestamp` do parser suy luận theo header XRv. Cột PCAP dùng timestamp của frame sớm nhất tại đầu vào relay có cùng payload. Cột BE1 lấy `received_at` trong JSONL. Các khoảng chênh được tính trước khi làm tròn đến mili giây.

PCAP relay muộn hơn giờ sự kiện XRv **185,069–186,149 giây**. BE1 nhận muộn hơn mốc PCAP **1,308–1,989 giây**. **Nguyên nhân chưa xác minh.** Lượt này chưa đo độ lệch đồng hồ giữa XRv, relay và BE1, cũng chưa tách thời gian Web thu và chuyển tiếp khỏi chênh lệch quan sát giữa hai mốc.

**Tiêu chí nghiệm thu timestamp trong phạm vi lab.** Đối chiếu `event_timestamp` với giờ trong header XRv theo múi giờ nguồn UTC và kiểm tra cờ `INFERRED` khi parser suy luận năm hoặc offset. Lưu riêng giờ sự kiện XRv, mốc PCAP relay và giờ BE1 nhận. Ghép bản tin theo sequence và payload để kiểm tra ba mốc thuộc cùng datagram.

**Giới hạn của lượt 16/12.** Chênh lệch khoảng 185–186 giây giữa giờ sự kiện XRv và mốc PCAP relay là số liệu quan sát trong lab, với nguyên nhân chưa xác minh. Không dùng lượt này để kết luận độ trễ truyền hoặc độ chính xác đồng hồ giữa XRv, relay và BE1. [Review PR #52](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/52)

### Nhật ký thao tác Web QA ngày 16/12

Hai ảnh chụp nhật ký Web QA ghi các mốc sau theo UTC. Giờ bắt đầu thao tác trong bảng là thời điểm Web ghi sự kiện xử lý, theo dòng hiển thị trên ảnh.

| Ca | Web bắt đầu kết nối XRv | Web đăng ký nhận Syslog từ relay | Web bắt đầu thao tác cổng | Web xác nhận trạng thái cổng |
| --- | --- | --- | --- | --- |
| Down | `03:32:53.726632` | `03:32:56.971872` | `03:32:56.974883` · Đang shutdown cổng nội bộ | `03:32:58.229525` · Cổng đang admin-down, đang hoàn tất thu syslog |
| Up | `03:36:57.970740` | `03:37:09.972499` | `03:37:09.975625` · Đang bật lại cổng nội bộ | `03:37:10.760957` · Cổng đã up/up, đang hoàn tất thu syslog |

Ảnh Web ghi Down thu/gửi **1/1**, Up thu/gửi **4/4**. Trạng thái nhận và parse được kiểm tra bằng JSONL BE1 tại mục bằng chứng bên dưới.

### Kiểm tra byte và SHA-256

Đối chiếu ba biểu diễn của từng bản tin: payload UDP trong PCAP tại đầu vào relay, byte giải mã từ `payload_base64` trong JSONL và chuỗi `actual.raw_payload` mã hóa UTF-8. Giữ nguyên cả khoảng trắng và ký tự xuống dòng cuối bản tin. SHA-256 tính lại từ payload hai đầu đều khớp với `payload_sha256` trong JSONL.

| Sequence | Payload (byte) | SHA-256 khớp giữa relay và BE1 |
| ---: | ---: | --- |
| 48 | 168 | `068cde00fe639e75aaaae3e9643fc017b621ca77c1ab5ee70c3c27ba47679dbc` |
| 53 | 150 | `f301e058144700215fbc309e45b92298a8b0bc2abee44b3837b08ae76cb713b1` |
| 54 | 172 | `8ba78a62d94047e5db2983cf062268dc54895488ddc16510e52cd09ea7e3f3ff` |
| 55 | 148 | `7772906604cd3c2c6ff8f334262822e84e71ce00f203f170dd6e1d8282a1f3ad` |
| 56 | 170 | `36bcf38746ac9f6e3f59f0720b76c1989e7fecfc5871bc4eef9d0fce7299d9f8` |

PCAP Down có **10 frame với 5 sequence**, PCAP Up có **20 frame với 10 sequence**. Mỗi sequence mục tiêu quan sát được hai lần trên capture `-i any`, payload của hai bản sao giống nhau. JSONL BE1 ghi một datagram cho mỗi sequence mục tiêu. Các sequence `49–52` và `57–62` là log BGP hoặc cấu hình đi kèm tại nguồn. Tiêu chí ca kiểm thử áp dụng cho các bản tin trạng thái cổng được Web chọn gửi.

| Ca | Bản thu tại relay | Bản thu tại BE1 | Bằng chứng Web |
| --- | --- | --- | --- |
| Down | `N42-72-DOWN-20261216T033221Z.pcap` | `N42-70-CXR-LAB-DOWN-20261216-033229-959Z.jsonl` | `N42-72-WEB-DOWN-20261216.png` ghi `up/up → administratively down` và Web thu/gửi 1. |
| Up | `N42-72-UP-20261216T033634Z.pcap` | `N42-70-CXR-LAB-UP-20261216-033648-897Z.jsonl` | `N42-72-WEB-UP-20261216.png` ghi `administratively down → up/up` và Web thu/gửi 4. |

Các tệp gốc trong bảng được đóng gói cùng tài liệu và runbook trong `N42-72-HO-SO-BAN-GIAO-20261216.zip` tại workspace QA. Giải nén rồi mở Markdown trong gói để mở các liên kết bằng chứng. Ảnh ghi trạng thái cổng và nhật ký thao tác UTC. PCAP và JSONL ghi bằng chứng Syslog tương ứng tại relay và BE1. Khi tạo PR, cung cấp liên kết nội bộ đến gói ZIP mà người review có quyền mở.

## 5. Xác nhận BE1 và bàn giao

Theo thông tin bàn giao, BE1 đã xác nhận kết quả lượt **14/12** trên `9eecaaf`. Ca Down nhận và chuẩn hóa sequence `107`. Ca Up nhận và chuẩn hóa sequence `112–115`, gồm hai sự kiện xuống và hai sự kiện lên. Cả năm raw khớp với dữ liệu thu trong JSONL phía nhận. TL đã duyệt kết quả Cisco tại bình luận #10214 trên N42-70. [N42-70 v3, mục 5.8](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/18186244) · [Bình luận TL #10214](https://nhutp2945-1793259952237.atlassian.net/browse/N42-70?focusedCommentId=10214)

**Lượt 16/12 — kết quả kiểm chứng của QA.** QA chạy trực tiếp trên `9eecaaf` và đối chiếu hai JSONL với hai PCAP ở mục 4. Cả năm datagram mục tiêu được BE1 tiếp nhận, chuẩn hóa và giữ nguyên byte đến `raw_payload`.

**Xác nhận BE1 riêng cho lượt 16/12 — đang chờ ghi nhận nếu TL yêu cầu.** Khi có xác nhận của Phạm Hoàng Long, bổ sung ngày, người xác nhận và nguồn xác nhận cho đúng bộ PCAP/JSONL ngày 16/12. Xác nhận và duyệt nêu ở đoạn trên thuộc lượt 14/12.

- **N42-70** dùng kết quả và bằng chứng Cisco XRv ngày 16/12 để bổ sung phần kiểm chứng UDP và chuẩn hóa. Các bản tin Mentor `XR-001` và `XR-002` trong N42-74 v2 là bộ replay tham chiếu. [N42-70 v3](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/18186244) · [N42-74 v2](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277)
- **Bàn giao N42-35 — đã bàn giao.** Ngô Châu Kiệt, người thực hiện cả N42-72 và N42-35, xác nhận đã tiếp nhận bộ dữ liệu để đối soát UDP → DB. Bộ chuyển giao gồm Markdown, hai ảnh Web, hai PCAP, hai JSONL, SHA BE1, listener và múi giờ. Dùng sequence kết hợp SHA-256 để nhận diện payload nguồn. Khi chạy UDP → DB, ghi mã lượt chạy, phiên bản BE1/DB và đối soát các mốc gửi, nhận, parse và lưu theo bằng chứng của lượt DB. [Comment #10231](https://nhutp2945-1793259952237.atlassian.net/browse/N42-35?focusedCommentId=10231)
- **Gửi TL review lại N42-72 — đang chờ.** Trong phản hồi PR #52, ghi quyền Drive `Viewer` sau khi xác minh, dẫn link gói ZIP cập nhật, comment bàn giao N42-35 và mục giới hạn timestamp. Đề nghị review lại trên HEAD chứa bản cập nhật. [PR #52](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/52)

## Checklist hoàn thiện N42-72

- [x] Rà kết quả ngày 14/12, gồm Down 1/1 và Up 4/4 trên BE1 `9eecaaf`.
- [x] Ghi cấu hình lab, phiên bản đã xác minh, thông số chưa xác minh và hướng dẫn chạy riêng Down/Up.
- [x] Lập bảng expected/actual, đối chiếu thiết bị, cổng, IP đầu gửi, trạng thái và các timestamp.
- [x] Ghi nhận xác nhận BE1 theo thông tin bàn giao của lượt 14/12.
- [x] Chạy bổ sung ngày 16/12, lưu bằng chứng hai đầu và xác minh byte/SHA-256 cho 5/5 bản tin mục tiêu.
- [x] Bàn giao bộ hồ sơ cho N42-35. Ngô Châu Kiệt xác nhận đã tiếp nhận bộ dữ liệu với vai trò người thực hiện N42-35. [Comment #10231](https://nhutp2945-1793259952237.atlassian.net/browse/N42-35?focusedCommentId=10231)
- [ ] Sửa mã ticket `[N42-722]` thành `[N42-72]` trong mô tả PR #52.
- [ ] Gửi TL review lại trên HEAD mới với gói ZIP cập nhật, quyền Drive `Viewer` đã xác minh và giới hạn timestamp của lab.
