# N42-11 · Hướng dẫn BE1 nhận syslog Cisco XRv qua UDP, REST API và File

QA chạy KB01 và KB05 trên [web điều khiển XRv](N42-11_WEB_DIEU_KHIEN_XRV.md). BE1 có thể đối soát từ máy riêng. Tài khoản PNETLab dùng khi cần thao tác console hoặc topology.

| Kênh QA chọn | Đường đi | BE1 chuẩn bị |
| --- | --- | --- |
| UDP có nhập đích | XRv → relay → web QA → bộ nhận UDP | IPv4 và cổng UDP mà container QA truy cập được |
| UDP để trống IP và cổng | XRv → đích syslog đang cấu hình. Khi đích là relay, máy nhận có thể đăng ký `HELLO` qua Tailscale | Bộ nhận hoặc tiến trình chuyển tiếp như các mục probe bên dưới |
| REST API | XRv → relay → web QA → API của BE1 | URL đầy đủ kết thúc bằng `/api/v1/events/ingest` |
| File | XRv → relay → web QA → tệp `.log` | Nhập tệp vào BE1 nếu cần đối soát đường nhận File |

## Nhận UDP từ đích nhập trên web

1. BE1 mở bộ nhận UDP và gửi **IPv4 cùng cổng đã mở** cho người chạy web QA. Với Docker Desktop, ứng dụng BE1 cần lắng nghe UDP trong container, ví dụ `N42_ENABLE_UDP_RECEIVER=true`, `N42_UDP_HOST=0.0.0.0`, `N42_UDP_PORT=5514`. Publish đúng giao thức, ví dụ `5514:5514/udp` trong cấu hình Compose của service BE1. Cung cấp IPv4 của máy Windows mà container QA truy cập được.
2. Người chạy web QA thêm `IP_BE1:PORT` vào `QA_CONTROL_UDP_ALLOWED_ENDPOINTS` trong `.env` **trên máy chạy web QA**, rồi dùng `docker compose -p n42-qa up -d --no-deps qa-generator`. Trên Ubuntu, dùng `sudo` nếu cần. Trên Docker Desktop, chạy từ PowerShell ở gốc repo. Thêm nhiều đích trên cùng dòng bằng dấu phẩy.
3. Giữ relay hoạt động. QA chọn **UDP**, nhập IP và cổng BE1 rồi chạy KB‑01 hoặc KB‑05. Cổng mặc định của form là `5514` khi đã nhập IP. Đối chiếu số **Đã gửi** trên web với bản tin thực tế tại receiver. Trường này cho biết số gói web đã gửi. Bằng chứng gói đến là log hoặc bộ đếm ở phía nhận.

Để thử cục bộ bằng PowerShell Windows, chọn IPv4 mà VM QA truy cập được. Ví dụ dùng `192.168.79.1` của VMnet8. Chạy bộ nhận sau trước khi bấm chạy kịch bản:

```powershell
$ip = [System.Net.IPAddress]::Parse('192.168.79.1')
$udp = [System.Net.Sockets.UdpClient]::new([System.Net.IPEndPoint]::new($ip, 5514))
$sender = [System.Net.IPEndPoint]::new([System.Net.IPAddress]::Any, 0)
try {
    while ($true) {
        $packet = $udp.Receive([ref]$sender)
        Write-Host "$sender $([System.Text.Encoding]::UTF8.GetString($packet))"
    }
} finally {
    $udp.Dispose()
}
```

## Nhận UDP bằng probe đăng ký relay

```text
XRv trong N42_11 → UDP 192.168.79.128:5514 → relay PNETLab
                                                 ↓ Tailscale
                                  HELLO ↔ IP Tailscale của relay:5514
                                                 ↓ datagram syslog
                                 chuyển tiếp → BE1 127.0.0.1:15514
```

`192.168.79.128` là IP nội bộ mà XRv của lab QA dùng để gửi. Máy nhận đăng ký vào IP Tailscale mà quản trị lab cung cấp. `15514` là cổng UDP loopback dành cho probe trên máy BE1. Cổng console TCP của XRv chỉ phục vụ web điều khiển.

## 1. Chuẩn bị lượt nhận

- Kết nối Tailscale bằng tài khoản đã được cấp quyền tới PNETLab. Mở hai PowerShell ở thư mục gốc `telecom-alert-correlation-n42` trên cùng một máy Windows. Chuẩn bị Python 3.12 và môi trường ảo theo [README](../README.md).
- Thống nhất với QA tên phiên lab, kịch bản, interface hoặc peer và giờ UTC dự kiến. Trong một lượt đối chiếu, dùng một tiến trình nhận đăng ký relay trên máy thử.
- Các lệnh dưới đây dùng cổng UDP `15514`. Nếu đã có tiến trình chiếm cổng, chọn cổng loopback khác và thay ở **cả hai cửa sổ**.
- Nếu repo chưa có môi trường ảo, tạo tại gốc repo bằng hai lệnh sau.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 2. Chạy probe dùng receiver UDP của BE1

Trong PowerShell thứ nhất, dán nguyên khối lệnh. Probe nhận `RawEvent` từ hàng đợi của `SyslogReceiverServer`, in payload và chạy parser Cisco để chẩn đoán định dạng.

```powershell
@'
import asyncio
import json
from datetime import timezone

from app.receiver.server import SyslogReceiverServer
from app.services.cisco_parser import CiscoNormalizer


async def main():
    receiver = SyslogReceiverServer(host="127.0.0.1", port=15514)
    normalizer = CiscoNormalizer(source_timezone=timezone.utc)
    await receiver.start()
    print(f"BE1 UDP ready: 127.0.0.1:{receiver.bound_port}", flush=True)
    try:
        while True:
            raw = await receiver.queue.get()
            event = normalizer.parse(raw)
            print(json.dumps({
                "received": receiver.metrics.udp_received_total,
                "received_at": raw.received_at.isoformat(),
                "source_ip": raw.source_ip,
                "payload": raw.payload.decode("utf-8", errors="replace"),
                "parse_status": event.parse_status,
                "parse_error": event.parse_error,
                "mnemonic": event.mnemonic,
                "category": event.category,
            }), flush=True)
    finally:
        await receiver.stop()
        print(json.dumps(receiver.metrics.snapshot()), flush=True)


try:
    asyncio.run(main())
except KeyboardInterrupt:
    pass
'@ | .\.venv\Scripts\python.exe -u -
```

Đợi dòng `BE1 UDP ready: 127.0.0.1:15514`. Nếu môi trường ảo nằm ở vị trí khác, thay đường dẫn Python ở dòng cuối. Có thể nối lệnh qua `Tee-Object` để lưu bản ghi vào thư mục kiểm thử trên máy.

## 3. Đăng ký relay và chuyển tiếp vào BE1

Trong PowerShell thứ hai, dán nguyên khối dưới đây. Tiến trình gửi `HELLO` mỗi 20 giây và nhận bằng chính socket đã đăng ký. Datagram từ relay được chuyển tới BE1 dưới dạng bytes. Phản hồi xác nhận được in riêng.

```powershell
$env:N42_RELAY_HOST = Read-Host 'IPv4 Tailscale cua relay do quan tri lab cung cap'
@'
import os
import socket
import time
from ipaddress import IPv4Address

relay = (str(IPv4Address(os.environ["N42_RELAY_HOST"])), 5514)
be1 = ("127.0.0.1", 15514)
ack = b"DA_KET_NOI_SYSLOG_THANH_CONG"

with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as registration, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as output:
    registration.settimeout(1)
    next_hello = 0.0
    try:
        while True:
            if time.monotonic() >= next_hello:
                registration.sendto(b"HELLO", relay)
                next_hello = time.monotonic() + 20
            try:
                payload, sender = registration.recvfrom(65535)
            except socket.timeout:
                continue
            if sender != relay:
                continue
            if payload.strip() == ack:
                print(ack.decode("ascii"), flush=True)
                continue
            output.sendto(payload, be1)
            print(f"Forwarded {len(payload)} bytes to BE1", flush=True)
    except KeyboardInterrupt:
        pass
'@ | .\.venv\Scripts\python.exe -u -
```

Khi cửa sổ thứ hai in `DA_KET_NOI_SYSLOG_THANH_CONG`, báo QA bắt đầu. Giữ cả hai cửa sổ mở trong lúc chạy. Sau khi thu đủ, dừng tiến trình chuyển tiếp rồi dừng probe bằng `Ctrl+C`.

## 4. Đối soát nhận, parse và lưu

| Bước | Bằng chứng cần giữ |
| --- | --- |
| Relay đăng ký | `DA_KET_NOI_SYSLOG_THANH_CONG` ở cửa sổ thứ hai. |
| BE1 nhận UDP | `received` và `payload` trong cửa sổ probe. Khớp giờ, interface hoặc peer với lượt chạy. Giá trị `source_ip` ở probe là `127.0.0.1` của tiến trình chuyển tiếp. |
| Parse | `parse_status`, `parse_error`, `mnemonic` và `category` tương ứng. Kiểm tra thêm timestamp sự kiện, trạng thái cổng hoặc peer trong luồng tích hợp theo hợp đồng đang áp dụng. |
| Lưu và truy vấn | Ghi ID bản ghi hoặc kết quả truy vấn từ hệ thống tích hợp thực tế. Probe in kết quả tới console và không ghi DB. |

### Syslog cần thấy theo từng lượt

- **KB01** · `%PKT_INFRA-LINK-5-CHANGED` báo `Administratively Down`, sau đó `%PKT_INFRA-LINK-3-UPDOWN` và `%PKT_INFRA-LINEPROTO-5-UPDOWN` báo cổng `GigabitEthernet0/0/0/0` phục hồi. BGP có thể xuống/lên trong lượt này vì dùng cùng đường nối.
- **KB05** · Một cặp `%ROUTING-BGP-5-ADJCHANGE` báo Down và Up của đúng peer, ví dụ `10.10.10.2`, theo giờ chạy KB05 riêng. Phía web kiểm tra cuối lượt là `Established`.

### Kết quả đã kiểm chứng và vấn đề parser

Ngày **02/12/2026**, receiver Windows nhận syslog XRv thật qua relay. KB01 có sự kiện cổng xuống lúc `06:45:32.664 UTC` và trở lại `Up` lúc `06:45:45.283 UTC`. KB05 có BGP Down lúc `06:48:36.841 UTC` và Up lúc `06:48:56.320 UTC`. Phát lại **7 mẫu** từ hai lượt qua relay mô phỏng và UDP loopback cho kết quả **7/7** datagram vào hàng đợi BE1, payload giữ nguyên và **0** lỗi hoặc gói bị loại ở receiver.

Parser hiện trả `malformed_header` cho cả 7 mẫu gốc có số thứ tự ngay sau PRI, ví dụ `<189>49: RP/...`. Khi bỏ riêng trường số thứ tự trong phép thử chẩn đoán, cả 7 mẫu parse được. Bản tin `LINK-5-CHANGED` vẫn có `category=unknown`. Khi tích hợp, gửi mẫu được phép chia sẻ cùng `parse_error` cho người phụ trách parser. Giữ payload gốc để tái lập. Lượt live đến probe và ghi DB vẫn cần đối soát tại môi trường BE1. [Receiver UDP](../app/receiver/server.py) · [Parser Cisco](../app/services/cisco_parser.py) · [N42-11 trên Jira](https://nhutp2945-1793259952237.atlassian.net/browse/N42-11)

## 5. Kiểm thử REST API và File

### Chuẩn bị BE1 thử nghiệm

Dùng BE1 đã triển khai nếu có. Với môi trường QA local, chạy một container API riêng trên Ubuntu. Mở PowerShell Windows tại gốc repo để chép mã nguồn lần đầu. Ví dụ dưới dùng VM QA có IP `192.168.79.130`.

```powershell
ssh kiet@192.168.79.130 'mkdir -p ~/n42-be1-local'
scp -r .\app .\Dockerfile .\requirements.txt kiet@192.168.79.130:n42-be1-local/
ssh kiet@192.168.79.130
```

Trong SSH Ubuntu, chạy hai lệnh Docker lần đầu. Container này dùng HTTP để kiểm tra tiếp nhận. Probe Windows vẫn dùng cho lượt UDP.

```bash
cd ~/n42-be1-local
sudo systemctl start docker
sudo docker build -t n42-be1-local -f Dockerfile . &&
sudo docker run -d --name n42-be1-local -e N42_ENABLE_UDP_RECEIVER=false -p 192.168.79.130:18080:8080 n42-be1-local
```

Nếu đã tạo ở lần trước, dùng `sudo docker start n42-be1-local`. Sau khi khởi động, kiểm tra API.

```bash
curl -fsS --max-time 5 -o /dev/null -w 'BE1 HTTP %{http_code}\n' http://192.168.79.130:18080/openapi.json
```

Với địa chỉ ví dụ trên, cung cấp cho QA URL `http://192.168.79.130:18080/api/v1/events/ingest`. Nếu chạy BE1 ở môi trường khác, cung cấp URL tương ứng và dùng bài kiểm tra từ trong container QA ở [hướng dẫn web](N42-11_WEB_DIEU_KHIEN_XRV.md). Địa chỉ `127.0.0.1` bên trong container QA là chính container đó.

### REST API

- **REST API** gửi từng syslog XRv trong trường JSON `raw_message` kiểu chuỗi lên `POST /api/v1/events/ingest`. Mã `201` xác nhận BE1 đã đưa bản tin vào hàng đợi. Đối chiếu số bản tin được chấp nhận trên web và kiểm tra riêng kết quả parse/lưu ở pipeline.
- Người chạy web QA thêm URL đã thống nhất vào `QA_CONTROL_REST_ALLOWED_URLS` trong `.env`, tạo lại container rồi nhập URL vào ô **URL ingest của BE1**. Có thể để trống nếu muốn dùng URL gợi ý từ cấu hình.
- Trước lượt REST, dừng cửa sổ chuyển tiếp UDP đang gửi cùng log vào BE1 và giữ relay PNETLab chạy. QA chọn **REST API** rồi chạy từng kịch bản. Ghi số web đã thu, BE1 nhận, lỗi, chưa rõ và chưa gửi. Lượt tiếp nhận đạt khi hai số đầu bằng nhau và lớn hơn `0`, ba số sau bằng `0`, có đủ sự kiện xuống/lên và thiết bị đã khôi phục.

Đối chiếu access log của BE1 thử nghiệm tại thời điểm QA chạy.

```bash
sudo docker logs --since 15m n42-be1-local 2>&1 | grep -F 'POST /api/v1/events/ingest'
```

### File

- **File** tải tệp `.log` từ kết quả lượt chạy trên web. Mở trang Swagger của BE1, chọn `POST /api/v1/events/import-file`, bấm **Try it out**, chọn tệp ở trường `file` rồi bấm **Execute**. Dùng `total`, `success`, `failed` và `error_lines` để đối chiếu lượt nhập. Endpoint nhận tệp qua `multipart/form-data`, mỗi dòng UTF-8 là một bản tin.
- Nếu QA chọn **Gom nhiều kịch bản vào một file**, dùng nút **Tải file log gộp** sau lượt cuối. Dùng giờ XRv, interface hoặc peer để đối chiếu từng lượt trong file gộp.
- Khi kiểm tra riêng một kênh, tránh chuyển tiếp cùng lượt chạy vào BE1 qua UDP. Nếu đầu ra thiếu Down hoặc Up, kiểm tra tag trong header, thời điểm và trạng thái của interface hoặc BGP peer; giữ file thu được để đối soát nếu web có nút tải.

Có thể dùng PowerShell để nhập file. Thay địa chỉ gốc bằng BE1 đang thử và nhập đường dẫn tệp QA đã tải.

```powershell
$be1Base = 'http://192.168.79.130:18080'
$logPath = Read-Host 'Duong dan file .log da tai tu web QA'
curl.exe -fsS -F "file=@$logPath" "$be1Base/api/v1/events/import-file"
```

Lượt tiếp nhận đạt khi `success = total > 0` và `failed = 0`. Ghi tên tệp, số dòng, mã HTTP và kết quả trả về.

## 6. Minh chứng lab và xử lý lỗi

| Lượt XRv ngày 02/12/2026 | Kết quả đã đối soát |
| --- | --- |
| KB01 qua UDP | Probe nhận bản tin cổng và line protocol xuống/lên. Parser trả `fallback / malformed_header`. |
| KB05 qua UDP | Probe nhận cặp `ADJCHANGE Down/Up` của peer `10.10.10.2`. Web ghi nhận `Established → Idle → Established`. Parser trả `fallback / malformed_header`. |
| KB05 qua REST | Web thu 2 bản tin và BE1 thử nghiệm tiếp nhận 2/2. Các bộ đếm lỗi, chưa rõ và chưa gửi đều bằng 0. Peer trở lại `Established`. |
| KB01 qua REST | Chưa có đủ minh chứng từ lượt chạy ngày 02/12 để xác nhận tiếp nhận. |

Trên bản web hiện tại, QA đã báo thử thành công UDP tới bộ nhận Windows và tải log qua File. Kết quả REST trên bản web hiện tại, nhập file vào BE1 và kết quả parse/lưu cần đối soát riêng. Kết quả REST của ngày 02/12 thuộc bản thử trước.

Khi bàn giao một lượt, lưu mã phiên lab, kịch bản, kênh, phiên bản mã nguồn của QA và BE1, thời gian UTC, cổng hoặc peer, trạng thái trước/trong/sau, bộ đếm và log hoặc phản hồi API liên quan. Nếu cần xác nhận parse và lưu, bổ sung kết quả chuẩn hóa và ID bản ghi từ pipeline tích hợp.

- **Nếu chỉ thấy `HELLO`** · kiểm tra XRv đã gửi tới đúng IP nội bộ relay và UDP `5514`, logging đã commit, QA đang chạy đúng node và đúng lượt. Khi có quyền trên PNETLab, có thể dùng `tcpdump` với bộ lọc IP quản lý của XRv và UDP đích `5514` để xác định gói đã tới relay hay chưa.
- **Nếu báo `Forwarded` nhưng BE1 không có bản ghi** · xác nhận probe báo `BE1 UDP ready`, cả hai cùng dùng `15514` và chạy trên cùng máy. Nếu BE1 chạy trong container, kiểm tra cổng UDP được publish và tiến trình thực tế đang bind bên trong container.
- **Nếu đã nhận nhưng `fallback`** · giữ mẫu nguyên dạng và ghi nhận lỗi theo tầng parser. Đối chiếu fix bằng cách phát lại cùng mẫu rồi chạy lại luồng live.
- **Nếu REST không có HTTP 201** · kiểm tra URL từ container QA, access log của BE1 và bộ đếm **Lỗi**, **Chưa rõ**, **Chưa gửi** trên web. Đối chiếu log BE1 trước khi gửi lại một lượt có kết quả chưa rõ.
- **Nếu file có dòng lỗi** · đối chiếu `error_lines`, kiểm tra UTF-8 và định dạng mỗi dòng một bản tin. Giữ file gốc để đối soát.
- **Khi nối vào BE1 triển khai thật** · chuyển tiếp tới địa chỉ/cổng UDP mà BE1 đang bind. `app/main.py` hỗ trợ `N42_UDP_HOST` và `N42_UDP_PORT`. Xác nhận cách giữ danh tính thiết bị với người phụ trách ingest/parser vì IP nguồn của datagram chuyển tiếp là IP của tiến trình chuyển tiếp. Đối chiếu nhận, parse và lưu bằng cùng một lượt thử.
