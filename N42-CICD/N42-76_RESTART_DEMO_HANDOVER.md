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
| Bàn giao hướng dẫn chạy lại và bằng chứng | **ĐẠT** | Hướng dẫn tái chạy từng bước cho tổng duyệt/báo cáo giữa kỳ tại Mục 7. |

---

## 2. Môi trường và thông số cấu hình khi chạy

### 2.1. Môi trường máy nhận (BE1)
- **Hệ điều hành:** Windows (PowerShell 5.1), đã mở Windows Defender Firewall Inbound Rule `N42-Syslog-UDP-5514` (UDP `5514`, Profile `All`, `Enabled=Yes`).
- **Python & thư viện:** `D:\hkdn\.venv\Scripts\python.exe` — `Python 3.14.7`, `fastapi 0.162.4`, `uvicorn 0.54.0`.
- **Kiểm tra unit test trước khi chạy:** `pytest tests/test_udp_ingestion.py -q` → **44 passed in 10.15s**.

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
- Chênh lệch ~`178,4` giây giữa `event_timestamp` (XRv) và `received_at` (Receiver UTC) là do đồng hồ nội bộ của router ảo XRv trong PNETLab chạy chậm hơn giờ thật ~3 phút (tương đồng mức lệch 185–186 giây đã ghi nhận tại N42-72).
- Ở lần bật cổng đầu tiên (`seq 35–40`), đường truyền Tailscale/Guacamole bị chập chờn khiến gói `UP` (`seq 36–38`) rơi trên đường UDP nên đã thực hiện chạy bổ sung lượt `seq 41–48` và thu đủ **1/1 Down** + **4/4 Up**, cổng `GigabitEthernet0/0/0/0` đã được xác nhận khôi phục `Up/Up` bằng `show ipv4 interface brief`.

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

*(Các tệp log đầy đủ trên máy cục bộ nằm tại `logs/n42-76-initial-err.log`, `logs/n42-76-after-restart.log`, `logs/n42-76-relay-forward.log` — đã được `.gitignore` loại trừ khỏi Git).*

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
