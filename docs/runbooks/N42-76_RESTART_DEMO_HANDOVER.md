# N42-76 — Hồ sơ kiểm chứng khởi động lại môi trường demo Receiver & Hướng dẫn tái chạy

| Nội dung | Thông tin |
| --- | --- |
| Ticket | [N42-76](https://nhutp2945-1793259952237.atlassian.net/browse/N42-76) — Kiểm tra khởi động lại môi trường demo receiver chuẩn bị báo cáo giữa kỳ |
| Người thực hiện | Phạm Hoàng Long (BE1) |
| Ngày thực hiện | 22/12/2026 |
| Nhánh làm việc | `restart_demo_environment` (đã fast-forward từ `origin/main`) |
| Git Commit SHA | `910f15e` (`Merge pull request #66 from NhutIT-flu/feature/admin-without-device-management`) |
| Phụ thuộc & tham chiếu | [N42-13](https://nhutp2945-1793259952237.atlassian.net/browse/N42-13) · [N42-32](https://nhutp2945-1793259952237.atlassian.net/browse/N42-32) · [N42-72](https://nhutp2945-1793259952237.atlassian.net/browse/N42-72) · `docs/N42-72-BAN-GIAO-CISCO-XRV.md` · `docs/N42-11_BE1_NHAN_SYSLOG_XRV.md` |

---

## 1. Đối chiếu tiêu chí nghiệm thu Jira

| Tiêu chí nghiệm thu | Trạng thái | Tóm tắt bằng chứng |
| --- | --- | --- |
| Khởi động lại receiver từ cấu hình lab đã bàn giao; ghi SHA, môi trường và thông số cấu hình | **ĐẠT** | Ghi đủ SHA `910f15e`, môi trường Windows + Python, 9 biến môi trường receiver tại Mục 2 và bằng chứng chu trình Start (PID `10308`) → Stop (`UDP 5514 is FREE`) → Restart (PID `12888`) tại Mục 3. |
| Kiểm tra cổng UDP đã cấu hình và đối chiếu `source_ip` với log gốc thu từ lab | **ĐẠT** | Xác nhận `UDP 0.0.0.0:5514` mở đúng bởi PID `12888` (`actual_SO_RCVBUF=4194304`). Đối chiếu đủ 3 chặng IP nguồn với log gốc N42-70/N42-72 tại Mục 5. |
| Sau restart, nhận được bản tin thử và truy xuất được log receiver; thu riêng Down và Up từ router ảo theo N42-72 | **ĐẠT** | Sau restart nhận và parse `parsed` (0 lỗi) bản tin thử (`seq 31–32`), Ca Down riêng (`seq 33`, `seq 41`) và Ca Up (`seq 43–46`, đủ 4/4 bản tin gồm 2 `DOWN` chuyển tiếp và 2 `UP`). Log trích xuất tại Mục 6. |
| Bàn giao hướng dẫn chạy lại và bằng chứng | **ĐẠT** | Hướng dẫn tái chạy từng bước tại Mục 7; 3 tệp log gốc đã khử thông tin nhạy cảm và kết quả 44 unit test đính kèm tại `N42-CICD/evidence/n42-76/`. |

---

## 2. Môi trường và thông số cấu hình khi chạy

### 2.1. Môi trường máy nhận (BE1)
- **Hệ điều hành:** Windows (PowerShell 5.1), đã mở Windows Defender Firewall Inbound Rule `N42-Syslog-UDP-5514` (UDP `5514`, Profile `All`, `Enabled=Yes`).
- **Python & thư viện:** `D:\hkdn\.venv\Scripts\python.exe` — `Python 3.14.7`, `fastapi 0.162.4`, `uvicorn 0.54.0`.
- **Kiểm tra unit test trước khi chạy:** `pytest tests/test_udp_ingestion.py -v` → **44 passed** (bằng chứng đầy đủ tại [n42-76-pytest-udp.txt](../../N42-CICD/evidence/n42-76/n42-76-pytest-udp.txt)).

### 2.2. Thông số cấu hình Receiver (`app/main.py` / `app/receiver/server.py`)

| Biến môi trường | Giá trị chạy kiểm chứng | Ghi chú |
| --- | --- | --- |
| `N42_ENABLE_UDP_RECEIVER` | `true` | Bật UDP Syslog Receiver (M1) |
| `N42_ENABLE_UDP_CONSUMER` | `true` | Rút queue, chuẩn hóa Cisco/Juniper/RFC3164 và ghi log cấu trúc |
| `N42_ENABLE_NORMALIZATION` | `false` | Chạy chế độ receiver độc lập theo phạm vi N42-76 |
| `N42_UDP_HOST` | `0.0.0.0` | Lắng nghe mọi giao diện mạng |
| `N42_UDP_PORT` | `5514` | Cổng UDP chuẩn lab (N42-13 / N42-32) |
| `N42_UDP_SO_RCVBUF` | `4194304` | 4 MiB; đọc lại thực tế `actual_SO_RCVBUF=4194304` |
| `N42_UDP_QUEUE_SIZE` | `10000` | Độ sâu hàng đợi `RawEvent` |
| `N42_UDP_MAX_PAYLOAD_BYTES` | `8192` | Trần datagram theo N42-32 |
| `N42_SOURCE_TIMEZONE` | `UTC` | Khớp múi giờ UTC trên router ảo Cisco XRv |

### 2.3. Cấu hình nguồn Lab Cisco XRv (PNETLab `N42-Syslog-Lab`)
- **Router:** Cisco IOS XRv (`hostnameprefix n42-11-xrv`), kết nối qua PNETLab dùng chung (`<PNETLAB_RELAY_TAILSCALE>`).
- **Cổng quản lý:** `MgmtEth0/0/CPU0/0` = `192.168.79.167` (`Up/Up`, VRF `default`).
- **Cổng kiểm thử KB-01:** `GigabitEthernet0/0/0/0` = `10.10.10.1` (`Up/Up`, VRF `default`), nối sang `JVRR em1`.
- **Cấu hình logging trên XRv:**
  ```text
  logging trap informational
  logging 192.168.79.128 vrf default port 5514
  logging hostnameprefix n42-11-xrv
  ```
- **Tuyến chuyển tiếp về máy BE1:** `XRv (192.168.79.167)` → `Relay nội bộ PNETLab (192.168.79.128:5514)` → `Relay Tailscale (<PNETLAB_RELAY_TAILSCALE>:5514)` (đăng ký `HELLO` nhận `DA_KET_NOI_SYSLOG_THANH_CONG`) → `Forwarder cục bộ (127.0.0.1:5514)` → `Receiver BE1 (0.0.0.0:5514)`.

---

## 3. Bằng chứng khởi động lại (Restart) và kiểm tra cổng UDP

### 3.1. Lần khởi động 1 (trước restart) — `2026-12-22 14:21:14 +07:00`
- Process server: PID `10308`.
- Log startup:
  `2026-12-22 14:21:15,333 INFO app.receiver.server: Syslog UDP Receiver listening on 0.0.0.0:5514 (queue_size=10000, requested_SO_RCVBUF=4194304, actual_SO_RCVBUF=4194304)`
- `GET http://127.0.0.1:8000/api/health` → `{"status":"UP","service":"n42-api","version":"0.1.0"}` (`200 OK`).
- `netstat -ano -p UDP` → `UDP 0.0.0.0:5514 *:* 10308`.
- Dừng tiến trình PID `10308` → kiểm tra lại `netstat -ano -p UDP` xác nhận **`UDP 5514 is FREE`**.

### 3.2. Lần khởi động 2 (sau restart) — `2026-12-22 14:21:48 +07:00`
- Process server mới: PID **`12888`** (khác PID `10308`, xác nhận tiến trình đã khởi động mới hoàn toàn).
- Log startup:
  `2026-12-22 14:21:48,635 INFO app.receiver.server: Syslog UDP Receiver listening on 0.0.0.0:5514 (queue_size=10000, requested_SO_RCVBUF=4194304, actual_SO_RCVBUF=4194304)`
- `GET http://127.0.0.1:8000/api/health` → `{"status":"UP","service":"n42-api","version":"0.1.0"}` (`200 OK`).
- `netstat -ano -p UDP` → `UDP 0.0.0.0:5514 *:* 12888`.

---

## 4. Kết quả nhận bản tin thử, Ca Down và Ca Up sau restart

Tất cả bản tin bên dưới đều được thu trên **PID `12888` sau khi restart**, cùng `hostname=n42-11-xrv`, `vendor=cisco`, `parse_status=parsed`, `parse_error=None`, `payload_truncated=False`:

| Nhóm kiểm thử | Seq | Bytes | Mnemonic | Interface | State (Parsed) | Giờ sự kiện XRv (UTC) | Giờ Receiver nhận (UTC) |
| --- | ---: | ---: | --- | --- | --- | --- | --- |
| Bản tin thử sau restart | 31 | 210 | `%MGBL-CONFIG-6-DB_COMMIT` | `None` | `None` | `2026-12-22T07:30:46.259Z` | `2026-12-22T07:33:44.651Z` |
| Bản tin thử sau restart | 32 | 126 | `%MGBL-SYS-5-CONFIG_I` | `None` | `None` | `2026-12-22T07:31:00.678Z` | `2026-12-22T07:33:59.093Z` |
| **Ca Down (lượt 1 riêng)** | **33** | **168** | **`%PKT_INFRA-LINK-5-CHANGED`** | **`GigabitEthernet0/0/0/0`** | **`DOWN`** | **`2026-12-22T07:35:14.390Z`** | **`2026-12-22T07:38:12.788Z`** |
| **Ca Down (lượt 2)** | **41** | **168** | **`%PKT_INFRA-LINK-5-CHANGED`** | **`GigabitEthernet0/0/0/0`** | **`DOWN`** | **`2026-12-22T07:40:49.477Z`** | **`2026-12-22T07:43:47.871Z`** |
| **Ca Up (1/4)** | **43** | **150** | **`%PKT_INFRA-LINK-3-UPDOWN`** | **`GigabitEthernet0/0/0/0`** | **`DOWN`** | **`2026-12-22T07:41:08.396Z`** | **`2026-12-22T07:44:06.782Z`** |
| **Ca Up (2/4)** | **44** | **172** | **`%PKT_INFRA-LINEPROTO-5-UPDOWN`** | **`GigabitEthernet0/0/0/0`** | **`DOWN`** | **`2026-12-22T07:41:08.396Z`** | **`2026-12-22T07:44:06.882Z`** |
| **Ca Up (3/4)** | **45** | **148** | **`%PKT_INFRA-LINK-3-UPDOWN`** | **`GigabitEthernet0/0/0/0`** | **`UP`** | **`2026-12-22T07:41:08.426Z`** | **`2026-12-22T07:44:06.988Z`** |
| **Ca Up (4/4)** | **46** | **170** | **`%PKT_INFRA-LINEPROTO-5-UPDOWN`** | **`GigabitEthernet0/0/0/0`** | **`UP`** | **`2026-12-22T07:41:08.426Z`** | **`2026-12-22T07:44:07.081Z`** |

**Ghi chú kỹ thuật trung thực:**
- Kích thước payload 5 bản tin mục tiêu (`168`, `150`, `172`, `148`, `170` bytes) khớp hoàn toàn với bộ chuẩn trong hồ sơ `docs/N42-72-BAN-GIAO-CISCO-XRV.md` (lượt 16/12).

### 4.1. Làm rõ sai lệch thời gian khoảng `178,39–178,41` giây và giới hạn kiểm thử
- **Dữ liệu quan sát:** Trên toàn bộ 8 bản tin ở bảng trên, chênh lệch `received_at (Receiver UTC) - event_timestamp (XRv UTC)` giữ mức ổn định từ **`178,392` giây đến `178,415` giây** (cụ thể: `seq 31`: `178,392s`; `seq 32`: `178,415s`; `seq 33`: `178,398s`; `seq 41`: `178,394s`; `seq 43`: `178,386s`; `seq 44`: `178,486s`; `seq 45`: `178,562s`; `seq 46`: `178,655s` — phần tăng nhỏ vài trăm mili giây ở `seq 43–46` tương ứng nhịp gửi tuần tự của relay).
- **Đối chiếu ảnh console:** Tại thời điểm chụp console `show ipv4 interface brief` (~`07:11:29 UTC` theo máy Windows), đồng hồ router XRv hiển thị `Tue Dec 22 07:07:25.635 UTC` (chậm hơn giờ máy Windows khoảng ~3 phút).
- **Giới hạn kiểm thử (nguyên nhân chưa xác minh hoàn toàn):** Lượt kiểm chứng N42-76 **chưa thực hiện phép đo đồng thời `show clock detail` trên XRv, đồng hồ máy chủ relay PNETLab và trạng thái đồng bộ NTP trên máy Windows** tại cùng một mốc thời gian, cũng chưa tách riêng độ trễ chuyển tiếp của relay. Do đó, tương đồng với giới hạn đã chốt tại `docs/N42-72-BAN-GIAO-CISCO-XRV.md` (lượt 16/12 lệch `185–186` giây), **không kết luận nguyên nhân chính thức** mà ghi nhận đây là giới hạn kiểm thử của môi trường lab; tiêu chí nghiệm thu timestamp được đối chiếu bằng cách lưu tách biệt `event_timestamp` (XRv) và `received_at` (Receiver UTC) và ghép bản tin theo `sequence` + `raw_payload`.

### 4.2. Làm rõ mất gói UP ở lượt đầu (`seq 35–40`) và xác nhận lượt retest cuối (`seq 41–48`)
- **Bằng chứng quan sát ở lượt 1 Ca Up (sau thao tác `no shutdown` lúc `07:36:37 UTC` theo XRv):**
  - Trên console XRv đã hiển thị rõ hai dòng `%PKT_INFRA-LINK-3-UPDOWN` (`07:36:37.085` → `Down` và `07:36:37.115` → `Up`) và `show ipv4 interface brief` xác nhận `GigabitEthernet0/0/0/0` ở trạng thái `Up/Up`.
  - Tuy nhiên, đối chiếu cả hai tệp [n42-76-relay-forward.log](../../N42-CICD/evidence/n42-76/n42-76-relay-forward.log) và [n42-76-after-restart.log](../../N42-CICD/evidence/n42-76/n42-76-after-restart.log) cho thấy máy nhận **chỉ nhận được** `seq 35` (`07:39:35.470 UTC`, `LINK-3-UPDOWN Down`) và `seq 40` (`07:39:47.812 UTC`, `CONFIG_I`).
  - **Số thứ tự bản tin bị thiếu ở cả relay forwarder lẫn receiver:** **`seq 36`, `seq 37`, `seq 38`, `seq 39`** (bao gồm các bản tin `LINEPROTO-5-UPDOWN Down`, `LINK-3-UPDOWN Up`, `LINEPROTO-5-UPDOWN Up` và `DB_COMMIT`).
  - **Đánh giá nguyên nhân:** Cùng thời điểm, phiên web PNETLab/Guacamole hiện cảnh báo `The network connection to the Guacamole server appears unstable`. Tuy nhiên, do **không bắt PCAP trực tiếp tại máy chủ relay PNETLab**, chưa xác minh được gói `seq 36–39` bị rơi trên chặng `XRv → relay` hay chặng UDP Tailscale `relay → máy BE1` (ghi nhận nguyên nhân chưa xác minh hoàn toàn; không có drop/lỗi nào xảy ra bên trong ứng dụng Receiver vì relay forwarder không nhận được các gói này).
- **Xác nhận lượt retest cuối (`seq 41–48`, từ `07:43:47 UTC` đến `07:44:26 UTC`):**
  - Thực hiện retest 1 chu kỳ đầy đủ `shutdown`/`commit` → `no shutdown`/`commit` trên cùng phiên Receiver PID `12888` (sau restart).
  - Cả [n42-76-relay-forward.log](../../N42-CICD/evidence/n42-76/n42-76-relay-forward.log) và [n42-76-after-restart.log](../../N42-CICD/evidence/n42-76/n42-76-after-restart.log) xác nhận **nhận liên tục 8/8 sequence (`seq 41, 42, 43, 44, 45, 46, 47, 48`), 0 sequence thiếu**, gồm:
    - **Ca Down (1/1):** `seq 41` (`168 bytes`, `Administratively Down`, `state=DOWN`, `parse_status=parsed`) + `seq 42` (`DB_COMMIT`).
    - **Ca Up (4/4):** `seq 43` (`150 bytes`, `LINK-3-UPDOWN Down`), `seq 44` (`172 bytes`, `LINEPROTO-5-UPDOWN Down`), `seq 45` (`148 bytes`, `LINK-3-UPDOWN Up`, `state=UP`), `seq 46` (`170 bytes`, `LINEPROTO-5-UPDOWN Up`, `state=UP`) + `seq 47` (`DB_COMMIT`), `seq 48` (`CONFIG_I`).
  - Tất cả đều `parse_status=parsed`, `parse_error=None`, `payload_truncated=False`; cổng `GigabitEthernet0/0/0/0` được khôi phục về `Up/Up`.

---

## 5. Đối chiếu `source_ip` với nguồn gửi thực tế và log gốc từ lab

| Điểm quan sát | Lượt N42-76 sau restart (22/12/2026) | Log gốc từ lab (N42-70 / N42-72 ngày 14–16/12) | Giải thích đối chiếu |
| --- | --- | --- | --- |
| IP quản lý router ảo XRv (`MgmtEth0/0/CPU0/0`) | `192.168.79.167` | `192.168.79.163` (15/12) / `192.168.79.164` (16/12) | Cùng subnet quản lý DHCP nội bộ của PNETLab (`192.168.79.0/24`). |
| Đích relay nội bộ PNETLab | `192.168.79.128:5514` | `192.168.79.128:5514` | Khớp 100%. |
| Nguồn thực tế gửi gói UDP tới máy BE1 | `<PNETLAB_RELAY_TAILSCALE>:5514` (xác nhận trong `logs/n42-76-relay-forward.log`) | `192.168.79.130` (VM Web QA chuyển tiếp trực tiếp tới Windows `192.168.79.1:5514`) | Khác tuyến chuyển tiếp: N42-72 đi qua Web QA VMnet8; N42-76 đi qua Relay PNETLab Tailscale + script forward cục bộ theo `docs/N42-11_BE1_NHAN_SYSLOG_XRV.md`. |
| `source_ip` ghi trong log Receiver | `127.0.0.1` | `192.168.79.130` | Đúng hành vi thiết kế: khi chạy qua tiến trình `HELLO` forward cục bộ tới `127.0.0.1:5514`, socket UDP của Receiver nhìn thấy `source_ip=127.0.0.1` (cần giữ `hostname=n42-11-xrv` từ payload để định danh router nguồn). |

---

## 6. Trích xuất log Receiver sau restart (đã khử thông tin nhạy cảm)

```text
INFO:     Started server process [12888]
INFO:     Waiting for application startup.
2026-12-22 14:21:48,635 INFO app.receiver.server: Syslog UDP Receiver listening on 0.0.0.0:5514 (queue_size=10000, requested_SO_RCVBUF=4194304, actual_SO_RCVBUF=4194304)
INFO:     Application startup complete.
INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
INFO:     127.0.0.1:10471 - "GET /api/health HTTP/1.1" 200 OK
2026-12-22 14:33:44,655 INFO app.receiver.consumer: UDP event consumed: channel=udp source_ip=127.0.0.1 hostname=n42-11-xrv vendor=cisco interface=None state=None parse_status=parsed parse_error=None received_at=2026-12-22T07:33:44.651969+00:00 event_timestamp=2026-12-22T07:30:46.259000+00:00 payload_truncated=False original_size=None raw=<190>31: n42-11-xrv RP/0/0/CPU0:Dec 22 07:30:46.259 : config[65741]: %MGBL-CONFIG-6-DB_COMMIT : Configuration committed by user 'cisco'. Use 'show configuration commit changes 1000000004' to view the changes. \n
2026-12-22 14:38:12,789 INFO app.receiver.consumer: UDP event consumed: channel=udp source_ip=127.0.0.1 hostname=n42-11-xrv vendor=cisco interface=GigabitEthernet0/0/0/0 state=DOWN parse_status=parsed parse_error=None received_at=2026-12-22T07:38:12.788432+00:00 event_timestamp=2026-12-22T07:35:14.390000+00:00 payload_truncated=False original_size=None raw=<189>33: n42-11-xrv RP/0/0/CPU0:Dec 22 07:35:14.390 : ifmgr[228]: %PKT_INFRA-LINK-5-CHANGED : Interface GigabitEthernet0/0/0/0, changed state to Administratively Down \n
2026-12-22 14:43:47,872 INFO app.receiver.consumer: UDP event consumed: channel=udp source_ip=127.0.0.1 hostname=n42-11-xrv vendor=cisco interface=GigabitEthernet0/0/0/0 state=DOWN parse_status=parsed parse_error=None received_at=2026-12-22T07:43:47.871622+00:00 event_timestamp=2026-12-22T07:40:49.477000+00:00 payload_truncated=False original_size=None raw=<189>41: n42-11-xrv RP/0/0/CPU0:Dec 22 07:40:49.477 : ifmgr[228]: %PKT_INFRA-LINK-5-CHANGED : Interface GigabitEthernet0/0/0/0, changed state to Administratively Down \n
2026-12-22 14:44:06,782 INFO app.receiver.consumer: UDP event consumed: channel=udp source_ip=127.0.0.1 hostname=n42-11-xrv vendor=cisco interface=GigabitEthernet0/0/0/0 state=DOWN parse_status=parsed parse_error=None received_at=2026-12-22T07:44:06.782099+00:00 event_timestamp=2026-12-22T07:41:08.396000+00:00 payload_truncated=False original_size=None raw=<187>43: n42-11-xrv RP/0/0/CPU0:Dec 22 07:41:08.396 : ifmgr[228]: %PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Down \n
2026-12-22 14:44:06,883 INFO app.receiver.consumer: UDP event consumed: channel=udp source_ip=127.0.0.1 hostname=n42-11-xrv vendor=cisco interface=GigabitEthernet0/0/0/0 state=DOWN parse_status=parsed parse_error=None received_at=2026-12-22T07:44:06.882656+00:00 event_timestamp=2026-12-22T07:41:08.396000+00:00 payload_truncated=False original_size=None raw=<189>44: n42-11-xrv RP/0/0/CPU0:Dec 22 07:41:08.396 : ifmgr[228]: %PKT_INFRA-LINEPROTO-5-UPDOWN : Line protocol on Interface GigabitEthernet0/0/0/0, changed state to Down \n
2026-12-22 14:44:06,989 INFO app.receiver.consumer: UDP event consumed: channel=udp source_ip=127.0.0.1 hostname=n42-11-xrv vendor=cisco interface=GigabitEthernet0/0/0/0 state=UP parse_status=parsed parse_error=None received_at=2026-12-22T07:44:06.988604+00:00 event_timestamp=2026-12-22T07:41:08.426000+00:00 payload_truncated=False original_size=None raw=<187>45: n42-11-xrv RP/0/0/CPU0:Dec 22 07:41:08.426 : ifmgr[228]: %PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Up \n
2026-12-22 14:44:07,081 INFO app.receiver.consumer: UDP event consumed: channel=udp source_ip=127.0.0.1 hostname=n42-11-xrv vendor=cisco interface=GigabitEthernet0/0/0/0 state=UP parse_status=parsed parse_error=None received_at=2026-12-22T07:44:07.081248+00:00 event_timestamp=2026-12-22T07:41:08.426000+00:00 payload_truncated=False original_size=None raw=<189>46: n42-11-xrv RP/0/0/CPU0:Dec 22 07:41:08.426 : ifmgr[228]: %PKT_INFRA-LINEPROTO-5-UPDOWN : Line protocol on Interface GigabitEthernet0/0/0/0, changed state to Up \n
```

### 6.1. Danh mục tệp bằng chứng gốc đính kèm (đã khử thông tin nhạy cảm)

| Tệp bằng chứng | Nội dung |
| --- | --- |
| [n42-76-initial-err.log](../../N42-CICD/evidence/n42-76/n42-76-initial-err.log) | Log khởi động lần 1 (PID `10308`), bind `0.0.0.0:5514`, `SO_RCVBUF=4194304`, `/api/health` 200 OK trước khi dừng. |
| [n42-76-after-restart.log](../../N42-CICD/evidence/n42-76/n42-76-after-restart.log) | Log đầy đủ sau restart (PID `12888`): bản tin thử (`seq 31–32`), Ca Down lượt 1 (`seq 33`), lượt Up đầu thiếu gói (`seq 35, 40`) và **lượt retest cuối đủ 1/1 Down (`seq 41`) + 4/4 Up (`seq 43–46`)**. |
| [n42-76-relay-forward.log](../../N42-CICD/evidence/n42-76/n42-76-relay-forward.log) | Log đăng ký `HELLO` (`DA_KET_NOI_SYSLOG_THANH_CONG`) và từng gói UDP chuyển tiếp từ `<PNETLAB_RELAY_TAILSCALE>:5514` sang `127.0.0.1:5514` (đã thay IP Tailscale thật bằng placeholder). |
| [n42-76-pytest-udp.txt](../../N42-CICD/evidence/n42-76/n42-76-pytest-udp.txt) | Kết quả chạy `pytest tests/test_udp_ingestion.py -v` (**44 passed**, 0 failed). |

---

## 7. Hướng dẫn chạy lại (Runbook tái chạy cho tổng duyệt & báo cáo giữa kỳ)

### Bước 1: Kiểm tra điều kiện tiên quyết
1. Kết nối **Tailscale** (`Connected`), đảm bảo Windows Firewall đã cho phép Inbound UDP `5514`.
2. Đảm bảo không còn tiến trình cũ chiếm cổng UDP `5514`:
   ```powershell
   netstat -ano -p UDP | Select-String -Pattern ":5514\s"
   ```

### Bước 2: Khởi động (hoặc restart) Receiver UDP `5514` — PowerShell #1
```powershell
$env:PYTHONUNBUFFERED = "1"
$env:N42_ENABLE_UDP_RECEIVER = "true"
$env:N42_ENABLE_UDP_CONSUMER = "true"
$env:N42_ENABLE_NORMALIZATION = "false"
$env:N42_UDP_HOST = "0.0.0.0"
$env:N42_UDP_PORT = "5514"
$env:N42_UDP_SO_RCVBUF = "4194304"
$env:N42_UDP_QUEUE_SIZE = "10000"
$env:N42_UDP_MAX_PAYLOAD_BYTES = "8192"
$env:N42_SOURCE_TIMEZONE = "UTC"

.\.venv\Scripts\python.exe -u -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers 2>&1 | Tee-Object -FilePath ".\logs\receiver-demo.log"
```
- Xác nhận dòng `Syslog UDP Receiver listening on 0.0.0.0:5514` và kiểm tra `Invoke-RestMethod http://127.0.0.1:8000/api/health` trả `status=UP`.
- Khi cần **restart**: bấm `Ctrl+C` (xác nhận cổng `5514` trống bằng `netstat`), sau đó chạy lại đúng khối lệnh trên.

### Bước 3: Kết nối Relay PNETLab — PowerShell #2
```powershell
$env:N42_RELAY_HOST = Read-Host 'IPv4 Tailscale cua relay PNETLab'
@'
import os, socket, time
from ipaddress import IPv4Address

relay = (str(IPv4Address(os.environ["N42_RELAY_HOST"])), 5514)
be1 = ("127.0.0.1", 5514)
ack = b"DA_KET_NOI_SYSLOG_THANH_CONG"

with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reg, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
    reg.settimeout(1)
    next_hello = 0.0
    try:
        while True:
            if time.monotonic() >= next_hello:
                reg.sendto(b"HELLO", relay)
                next_hello = time.monotonic() + 20
            try:
                payload, sender = reg.recvfrom(65535)
            except socket.timeout:
                continue
            if sender != relay:
                continue
            if payload.strip() == ack:
                print(ack.decode("ascii"), flush=True)
                continue
            out.sendto(payload, be1)
            print(f"Forwarded {len(payload)} bytes from {sender[0]}:{sender[1]} to BE1", flush=True)
    except KeyboardInterrupt:
        pass
'@ | .\.venv\Scripts\python.exe -u -
```
- Đợi in `DA_KET_NOI_SYSLOG_THANH_CONG`.

### Bước 4: Kích hoạt riêng Ca Down và Ca Up trên Cisco XRv (PNETLab `N42-Syslog-Lab`)
- Xác nhận trên `xrv` đã có `logging 192.168.79.128 vrf default port 5514` và `logging hostnameprefix n42-11-xrv`.
- **Ca Down:**
  ```text
  configure terminal
  interface GigabitEthernet0/0/0/0
  shutdown
  commit
  ```
- **Ca Up:**
  ```text
  no shutdown
  commit
  end
  show ipv4 interface brief
  ```
- Quan sát và trích xuất log tại PowerShell #1 hoặc tệp `logs/receiver-demo.log`.
