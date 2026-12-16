# Phương án thực hiện N42-72 — Bàn giao nguồn Syslog Cisco IOS XR từ router ảo

Tài liệu này ghi phương án lập ngày 15/12/2026. Kết quả kiểm thử bổ sung ngày 16/12 và checklist bàn giao hiện tại nằm trong [hồ sơ bàn giao N42-72](N42-72-BAN-GIAO-CISCO-XRV.md).

| Nội dung | Thông tin |
| --- | --- |
| Ticket | [N42-72](https://nhutp2945-1793259952237.atlassian.net/browse/N42-72) · `In Progress` khi lập phương án |
| Phụ trách | Ngô Châu Kiệt (QA) dựng lab, kiểm chứng và tổng hợp bàn giao |
| Phối hợp | Phạm Hoàng Long (BE1) xác nhận tiếp nhận và chuẩn hóa Syslog |
| Nhánh triển khai theo Jira | `qa/N42-72-cisco-ios-xr-syslog-lab` |
| Ngày lập | 15/12/2026 |

## 1. Mục tiêu và phạm vi

Bàn giao cấu hình lab, hướng dẫn chạy lại và bằng chứng cho hai thao tác **Down** và **Up** độc lập trên Cisco XRv qua Web KB01. Với mỗi ca, theo dõi cùng một thiết bị và cổng qua bốn điểm: trạng thái cổng trước và sau thao tác, Syslog phát sinh từ router, bản tin gốc BE1 nhận qua UDP và kết quả chuẩn hóa. N42-70 sử dụng kết quả kiểm chứng này. N42-35 tiếp nhận dữ liệu để kiểm thử luồng UDP đến DB. [Biên bản 30/11](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/11174023) · [Biên bản 04/12, mục 3.2 và Action Log](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/14450689) · [N42-35](https://nhutp2945-1793259952237.atlassian.net/browse/N42-35)

## 2. Bằng chứng dùng làm mốc

Ngày 14/12/2026, QA chạy hai ca trên Cisco XRv trong PNETLab với BE1 SHA `9eecaaf370342e6e8023f038ce42fb5ebd8abaa3`. Cổng kiểm thử là `GigabitEthernet0/0/0/0`, tag router là `n42-11-xrv`, receiver Windows nghe ở `192.168.79.1:5514` và quan sát IP nguồn chuyển tiếp `192.168.79.130`. Collector dùng múi giờ nguồn UTC. Đây là thông số của lượt đã chạy, cần đối chiếu lại nếu tái lập trên môi trường khác. [Hồ sơ N42-70 v3, mục 5.8](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/18186244)

| Ca | Trạng thái trước → sau | Web gửi / BE1 nhận / Parser `parsed` | Bản tin theo thứ tự ghi nhận |
| --- | --- | --- | --- |
| `CXR-LAB-DOWN` | `up/up` → `administratively down / administratively down` | **1 / 1 / 1** | Sequence `107`, `DOWN`, raw có `Administratively Down` |
| `CXR-LAB-UP` | `administratively down / administratively down` → `up/up` | **4 / 4 / 4** | Sequence `112–115`, hai `DOWN` rồi hai `UP` từ link và line protocol |

N42-70 v3 ghi raw và SHA-256 khớp **5/5** và có ảnh Web, JSONL cùng bảng đối chiếu từng bản tin. Phiên bản Web của lượt chạy chưa được ghi. N42-72 chưa có tệp đính kèm trực tiếp ở lần đọc Jira. [N42-70 v3, mục 5.8](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/18186244) · [N42-72](https://nhutp2945-1793259952237.atlassian.net/browse/N42-72)

## 3. Trình tự thực hiện

### 3.1. Rà soát bằng chứng trước khi chạy lại

1. Đối chiếu hai JSONL trong hồ sơ N42-70 v3 với bản lưu `N42-70-QA-20261214/evidence` trong workspace. Dùng đúng cặp log có hậu tố `092758-654Z` và `093009-623Z`, cùng ảnh và SHA của lượt đó. Giữ liên kết tới bản gốc khi tổng hợp hồ sơ.
2. Kiểm tra từng tiêu chí Jira đã có bằng chứng nào. Truy lại phiên bản Web từ nguồn triển khai và thu cấu hình lab tương ứng. Nếu chưa xác định được phiên bản Web, ghi rõ giới hạn của hồ sơ. Nếu phần thiếu khiến người nhận không thể chạy lại hoặc không thể đối chiếu tiêu chí, thực hiện lượt bổ sung theo mục 3.3 và ghi riêng phiên bản, thời điểm và kết quả của lượt mới.
3. Nếu cần kiểm tra receiver trước khi dùng PNETLab, replay cặp mẫu `XR-001` và `XR-002` theo manifest N42-74 v2. Ghi kết quả replay riêng trong hồ sơ để truy vết nguồn dữ liệu. [Bộ mẫu N42-74 v2, mục 6.5 và 8.4](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277)

### 3.2. Soạn cấu hình mẫu và hướng dẫn chạy lại

Tài liệu bàn giao cần ghi image hoặc phiên bản Cisco XRv, node PNETLab, cổng kiểm thử, cấu hình gửi Syslog UDP, tuyến chuyển tiếp nếu có, listener BE1, SHA của receiver/parser, phiên bản Web KB01 và múi giờ router/collector. Ghi rõ thông số nào cần thay theo môi trường. Kèm các bước mở Web, bật thu log ở BE1, kiểm tra trạng thái cổng, thực hiện từng ca và xuất JSONL. [Hướng dẫn Web điều khiển Cisco XRv](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/blob/adb27bff03b925caa3bc65a08cf0d93ee249eccb/docs/N42-11_WEB_DIEU_KHIEN_XRV.md) · [Hướng dẫn BE1 nhận Syslog XRv](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/blob/adb27bff03b925caa3bc65a08cf0d93ee249eccb/docs/N42-11_BE1_NHAN_SYSLOG_XRV.md)

### 3.3. Quy trình kiểm chứng hai ca khi cần chạy bổ sung

1. Xác nhận receiver đang nghe và ghi được payload gốc. Chọn đúng node và cổng lab. Ghi phiên bản, trạng thái ban đầu và thời điểm thao tác.
2. **Ca Down:** bắt đầu khi cổng `up/up`, chọn **Tắt cổng** trong KB01 và xác nhận cổng chuyển sang `administratively down`. Lưu ảnh hoặc đầu ra kiểm tra cổng, log phát sinh tại nguồn và JSONL của BE1.
3. **Ca Up:** bắt đầu khi cổng đang administratively down, chọn **Bật cổng** trong KB01 và xác nhận cổng trở về `up/up`. Thu bằng chứng tương tự vào bộ log riêng cho ca Up.
4. Đối chiếu từng bản tin theo sequence hoặc nội dung raw. Ghi mnemonic, thiết bị, cổng, trạng thái chuẩn hóa, IP nguồn phía nhận, giờ nguồn, giờ nhận, `parse_status` và SHA-256 nếu có đủ byte gốc. Đối chiếu số lượng theo bản tin thực tế ở nguồn và receiver. Lượt 14/12 dùng tỷ lệ 1/1 và 4/4 làm mốc tham chiếu. Nếu lượt mới phát số lượng khác, giải thích từng bản tin thêm hoặc thiếu trong bảng kết quả.
5. Ghi riêng giờ phát và giờ nhận theo UTC. Lượt 14/12 có chênh khoảng 186 giây giữa hai mốc quan sát. Chỉ kết luận nguyên nhân khi có phép đo bổ sung. [Kết quả và bảng timestamp tại mục 5.8](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/18186244)

### 3.4. Xác nhận và bàn giao

Kiệt chuyển hồ sơ Markdown và link bộ bằng chứng nội bộ cho Long, TL và người phụ trách N42-35. Ghi rõ lượt kiểm thử, kết quả BE1 và phạm vi xác nhận. Dẫn [hồ sơ N42-70 v3](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/18186244) và [bộ mẫu N42-74 v2](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/17334277) trong tài liệu bàn giao. Đưa hồ sơ đi review sau khi đối chiếu bằng chứng.

## 4. Tiêu chí rà soát trước khi bàn giao

- [ ] Có cấu hình lab mẫu và hướng dẫn tái lập hai thao tác độc lập.
- [ ] Mỗi ca có trạng thái cổng trước và sau, log router, JSONL receiver và bảng expected/actual. Bảng truy được ít nhất một bản tin gốc cho mỗi thao tác và đối chiếu đủ IP nguồn, cổng, trạng thái, giờ phát và giờ nhận.
- [ ] Hồ sơ ghi thiết bị, phiên bản môi trường, BE1 SHA và tình trạng xác minh phiên bản Web. Các sai lệch hoặc phần thiếu có ghi chú cụ thể.
- [ ] Long xác nhận kết quả tiếp nhận và chuẩn hóa cho lượt router lab được bàn giao.
- [ ] N42-72 gắn bộ hồ sơ, liên kết N42-70 và N42-35, và trỏ tới bộ mẫu N42-74 v2.
