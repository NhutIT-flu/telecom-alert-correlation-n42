# N42-11 · Chạy web điều khiển Cisco XRv bằng Docker Desktop

Hướng dẫn dành cho thành viên chạy KB01 và KB05 trong phiên PNETLab được cấp quyền. Máy của mỗi thành viên chạy một container `qa-generator`. Trên lab dùng chung, mở phiên được cấp của `N42Topology`. Phiên QA `N42_11` do QA quản lý và dùng để phát syslog khi phối hợp với BE1.

| Kết nối | Địa chỉ và cổng |
| --- | --- |
| Trình duyệt → web QA | `http://127.0.0.1:8091` trên máy chạy Docker Desktop |
| Backend QA → console XRv | IP PNETLab do quản trị lab cung cấp và cổng **TCP** của node XRv trong phiên được cấp |
| XRv → relay syslog | IP quản lý nội bộ PNETLab mà router tới được, **UDP `5514`**. Lab QA hiện dùng `192.168.79.128` |

## 1. Chuẩn bị phiên lab và kiểm tra Telnet

1. Bật Docker Desktop ở chế độ Linux containers và kết nối Tailscale. Mở PowerShell tại thư mục gốc repo có `docker-compose.yml` và `tools/lab_control.py`. Dùng bản mã đã có màn hình điều khiển và hai kịch bản.

   ```powershell
   docker info --format '{{.OSType}}'
   docker compose version
   py -3.12 --version
   ```

   Nếu máy gọi Python 3.12 bằng `python` thì dùng `python` thay `py -3.12` ở các lệnh dưới. Container chạy Python 3.12 theo `Dockerfile.qa`.

2. Mở địa chỉ PNETLab được cấp, đăng nhập rồi mở đúng **Running Lab**. Bật XRv và JVRR của phiên đó. Trong topology, vào **Setup Nodes → Config Nodes**, ghi lại cột **PORT** của XRv. Mỗi phiên có thể dùng số cổng khác nhau. Đối chiếu lại số cổng khi đổi phiên.
3. Lần đầu dùng phiên, kiểm tra TCP và đăng nhập console để xác nhận đúng node và tài khoản IOS XR.

   ```powershell
   $consoleHost = Read-Host 'IP PNETLab do quan tri lab cung cap'
   $consolePort = [int](Read-Host 'PORT console cua XRv trong phien cua ban')
   Test-NetConnection -ComputerName $consoleHost -Port $consolePort
   telnet $consoleHost $consolePort
   ```

   Nếu Windows thiếu Telnet Client, mở **HTML Console** từ topology để chuẩn bị router. Nếu dùng Telnet, chờ dấu nhắc đăng nhập và nhập tài khoản **Cisco IOS XR** của node. Ký tự mật khẩu thường được ẩn. Khi thấy `RP/...#`, chạy `show platform` và kiểm tra trạng thái `IOS XR RUN`. [Hướng dẫn console PNETLab](https://www.pnetlab.com/pages/documentation?slug=how-to-console-to-devices)

4. Gõ `exit` ở dấu nhắc IOS XR rồi đóng Telnet hoặc HTML Console của node. Khi bấm chạy, backend tự mở TCP, nhận dấu nhắc đăng nhập và dùng tài khoản đã cấu hình. Có thể dùng **Kiểm tra cổng · chỉ đọc** để xác nhận backend tự đăng nhập được.

## 2. Chuẩn bị router trước khi chạy web

Nếu phiên đã được cấu hình, chạy các lệnh kiểm tra bên dưới và giữ cấu hình đang hoạt động. Các khối cấu hình mẫu dành cho **node mới trong phiên thử riêng**. Phối hợp với người dùng phiên chung trước khi thay đổi cấu hình hoặc chạy một chu kỳ.

### XRv · Kết nối quản lý, cổng dữ liệu và syslog

- Nối `MgmtEth0/0/CPU0/0` vào `Cloud-Management`. Dùng địa chỉ quản lý đã được cấp cho node hoặc thử DHCP nếu mạng lab có hỗ trợ.
- Nối `GigabitEthernet0/0/0/0` vào cổng dữ liệu của JVRR. Cổng Cisco này là đích cố định của KB01 trên web. Dùng đường quản lý riêng để XRv vẫn gửi được syslog trong lúc cổng dữ liệu bị tắt.
- Xác nhận IP relay nội bộ với QA nếu lab chạy trên subnet khác. Đích sau đây là đích của lab QA. Có thể thêm đích thử nghiệm sau khi biết IP, đồng thời giữ cấu hình đích đã có của phiên được cấp.

```text
show platform
show ipv4 interface brief
show running-config logging
ping 192.168.79.128
```

Ví dụ cho XRv mới với DHCP trên đường quản lý và mạng dữ liệu riêng `10.10.10.0/30`. Bỏ cấu hình DHCP nếu cổng quản lý đã có IP phù hợp. Kiểm tra `show configuration` trước khi `commit` để xem các thay đổi đang chờ. [Cấu hình IPv4 trên Cisco IOS XR](https://www.cisco.com/c/dam/en/us/td/docs/ios_xr_sw/iosxr_r3-9/sprint_limited_availability/ic39xr12kbook_final.pdf#page=200)

```text
configure
interface MgmtEth0/0/CPU0/0
 ipv4 address dhcp
 no shutdown
 exit
interface GigabitEthernet0/0/0/0
 ipv4 address 10.10.10.1/30
 no shutdown
 exit
logging 192.168.79.128 vrf default port 5514
logging trap informational
show configuration
commit
end
```

### JVRR và XRv · Thiết lập peer cho KB05

Ví dụ sau dùng **XRv `10.10.10.1/30`, AS `65001`** và **JVRR `10.10.10.2/30`, AS `65002`**. Nếu phiên đã có một peer thử nghiệm, lấy IP peer và **local AS của XRv** từ `show bgp neighbors` để dùng với launcher. Backend hiện chấp nhận peer IPv4 trong `10.10.0.0/16` ở VRF mặc định.

Trên JVRR, xác nhận cổng dữ liệu thực tế bằng `show interfaces terse | match "^em"` và đối chiếu nhãn topology. Trong phiên QA đã kiểm thử, topology hiển thị `em1` nhưng PNETLab gắn đường dây vào card có MAC của `em3`. Vì vậy `em3.0` là cổng dùng trong ví dụ này. Nếu phiên của bạn xác nhận cổng dữ liệu khác, thay `em3` bằng cổng đó. Khi cổng trên topology và Junos không khớp, đối chiếu MAC Junos với tap và bridge PNETLab trước khi chọn cổng.

```text
configure
set interfaces em3 unit 0 family inet address 10.10.10.2/30
set routing-options router-id 10.10.10.2
set routing-options autonomous-system 65002
set protocols bgp group N42-XRV type external
set protocols bgp group N42-XRV family inet unicast
set protocols bgp group N42-XRV peer-as 65001
set protocols bgp group N42-XRV neighbor 10.10.10.1
show | compare
commit check
commit
exit
ping 10.10.10.1 source 10.10.10.2 count 3
show bgp neighbor 10.10.10.1 | match "State"
```

Nếu Junos mới báo thiếu `root-authentication`, tại dấu nhắc cấu hình chạy `set system root-authentication plain-text-password` và nhập mật khẩu riêng của node hai lần trong console. Chạy lại `commit check` và `commit`. [Hướng dẫn cấu hình root của Juniper](https://www.juniper.net/documentation/us/en/software/junos/junos-getting-started/junos-install-upgrade/topics/task/root-password.html)

Trên XRv, cấu hình peer sau nếu chưa có BGP trong phiên thử.

```text
configure
router bgp 65001
 bgp router-id 10.10.10.1
 address-family ipv4 unicast
 exit
 neighbor 10.10.10.2
  remote-as 65002
  address-family ipv4 unicast
  exit
 exit
exit
commit
end
ping 10.10.10.2 source 10.10.10.1
show bgp neighbors 10.10.10.2
```

Điều kiện sẵn sàng là cổng dữ liệu hai đầu `up/up`, ping giữa hai IP thành công và XRv báo `BGP state = Established`. Hai bài kiểm thử chỉ cần quan sát trạng thái kết nối cổng và phiên BGP. Cấu hình quảng bá prefix thuộc bài kiểm thử định tuyến riêng. [Cisco IOS XR BGP](https://www.cisco.com/en/US/docs/ios_xr_sw/iosxr_r3-7/routing/command/reference/rr37bgp.html) · [Juniper BGP](https://www.juniper.net/documentation/us/en/software/junos/bgp/topics/topic-map/autonomous-systems.html)

## 3. Build và mở web trên Docker Desktop

Đóng cửa sổ Telnet hoặc tab HTML Console của XRv trước khi chạy thao tác trên web. Tại PowerShell ở gốc repo, dùng đúng `$consoleHost` và `$consolePort` đã kiểm tra ở mục 1 rồi chạy:

```powershell
$xrUser = Read-Host 'Tai khoan console Cisco IOS XR'
$bgpPeer = Read-Host 'IP peer BGP cua phien nay (vi du 10.10.10.2)'
$xrAs = Read-Host 'Local AS cua XRv (vi du 65001)'
py -3.12 .\tools\lab_control.py --docker --console-host $consoleHost --console-port $consolePort --username $xrUser --bgp-peer $bgpPeer --bgp-as $xrAs
docker compose -p n42-qa ps qa-generator
Invoke-RestMethod 'http://127.0.0.1:8091/health'
```

Launcher hỏi mật khẩu console qua prompt ẩn và build lại riêng service `qa-generator`. Có thể truyền IP PNETLab bằng `--console-host` hoặc biến `QA_CONTROL_HOST`. Nếu cả hai đều trống, launcher sẽ hỏi địa chỉ trước khi hỏi mật khẩu. Nếu chỉ chạy KB01, có thể bỏ cả hai tham số `--bgp-peer` và `--bgp-as`. Chạy lại launcher khi đổi IP PNETLab, cổng console, peer, AS hoặc cập nhật code. Lệnh `docker compose ... start` chỉ bật lại container đã tạo với cấu hình trước đó.

Sau lần build đầu, có thể dùng **Start/Stop** trong Docker Desktop hoặc chạy các lệnh sau khi cần. Thành viên dùng Docker Desktop mở web trên chính máy Windows.

```powershell
docker compose -p n42-qa start qa-generator
docker compose -p n42-qa ps qa-generator
docker compose -p n42-qa stop qa-generator
```

Mở `http://127.0.0.1:8091` trên máy đang chạy Docker Desktop. Ở ô **Hãng**, chọn **Cisco**. Juniper và Huawei đang ở trạng thái **Đang phát triển**. Kiểm tra mục **Console backend**, **Cổng KB-01** và **Peer thử nghiệm KB-05** trên giao diện. Liên kết **Mở bộ sinh log** dẫn tới trang phát dữ liệu giả lập. Trang điều khiển dùng router ảo thật trong lab để tạo syslog.

## 4. Chạy và đối chiếu hai kịch bản

### Chọn kênh đầu ra

Web hiện có ba lựa chọn cho lượt chạy KB01 và KB05. Cả ba dùng syslog thật do cùng router XRv phát.

| Kênh | Đường đi và cách kiểm tra |
| --- | --- |
| **UDP** | XRv phát syslog tới relay UDP `5514` theo cấu hình trên router. Mở receiver BE1 hoặc probe trước khi chạy và đối chiếu log phía nhận. |
| **REST API** | Web đăng ký nhận với relay bằng `HELLO`, lọc syslog theo router và sự kiện, rồi gửi từng bản tin tới BE1 sau khi xác nhận router đã khôi phục. Đối chiếu số bản tin thu được và số HTTP `201` trong kết quả lượt chạy. |
| **File** | Web thu theo cùng cơ chế với REST. Sau lượt chạy, bấm **Tải file log** để lấy tệp UTF-8, mỗi bản tin một dòng. Nhập tệp vào BE1 nếu cần kiểm thử đường nhận qua file. |

Khi chọn **File**, mục **Cách lưu file** có hai lựa chọn:

- **Mỗi lượt một file** là chế độ mặc định. Chọn một lượt trong lịch sử và bấm **Tải file log**.
- **Gom các lượt vào một file** dùng cho chuỗi nhiều lượt trên cùng router và cùng kịch bản. Giữ cùng tab web khi chạy chuỗi, đợi mỗi lượt khôi phục xong rồi chạy lượt tiếp theo. Bấm **Tải file log gộp** ở kết quả hoặc lịch sử. File bao gồm các lượt trong nhóm đã có log, theo thứ tự chạy. Bấm **Bắt đầu nhóm mới** trước một đợt thu khác. Bạn vẫn có thể tải nhóm cũ từ lịch sử sau khi tải lại trang.

File gộp giữ nguyên dòng syslog. Khi thu Link Flap, đếm số lần đổi trạng thái physical theo giờ XRv để xác định có đủ ngưỡng trong 60 giây.

UDP dùng cấu hình ở mục 3. Để bật REST và File, chuẩn bị thêm trong phiên lab được phép thử. Ví dụ bên dưới dùng phiên N42_11.

1. Chọn một dấu nhận diện riêng cho XRv của phiên đó, ví dụ `n42-11-xrv`. Kiểm tra khả năng cấu hình bằng `logging hostnameprefix ?` trong chế độ cấu hình IOS XR. Nếu phiên bản hỗ trợ và tên chưa được dùng cho router khác trên cùng relay, đặt `logging hostnameprefix n42-11-xrv` và `commit`. Dùng receiver để xác nhận rằng bản tin UDP thật chứa đúng tag ở phần header trước mã sự kiện `%`. Nếu header đang có sẵn một định danh riêng, dùng định danh đó.
2. Xác định IPv4 của relay mà container QA truy cập được, ví dụ `192.168.79.128` nếu VM PNETLab đang ở địa chỉ này. Với REST, lấy URL BE1 mà container QA truy cập được. `127.0.0.1` trong container trỏ về chính container QA.
3. Tại gốc repo, chạy lại launcher với tham số mới. Có thể bỏ `--rest-url` để chỉ bật thêm File. Có thể chỉ định `--relay-port` nếu relay dùng cổng khác `5514`.

```powershell
$relayHost = Read-Host 'IPv4 cua relay'
$syslogTag = Read-Host 'Dau nhan dien da kiem tra trong header XRv'
$be1Url = Read-Host 'URL BE1 ket thuc bang /api/v1/events/ingest'
$launchArgs = @('--docker', '--console-host', $consoleHost, '--console-port', "$consolePort",
    '--username', $xrUser, '--relay-host', $relayHost, '--relay-port', '5514',
    '--syslog-tag', $syslogTag)
if ($bgpPeer -and $xrAs) { $launchArgs += @('--bgp-peer', $bgpPeer, '--bgp-as', $xrAs) }
if ($be1Url) { $launchArgs += @('--rest-url', $be1Url) }
py -3.12 .\tools\lab_control.py @launchArgs
```

Với BE1 thử nghiệm, mở `/openapi.json` trên địa chỉ do BE1 cung cấp và kiểm tra có `/api/v1/events/ingest` và `/api/v1/events/import-file`. Địa chỉ có thể mở từ Windows vẫn cần được kiểm tra từ container QA. Ví dụ dưới giả định biến `$be1Url` đã được nhập.

```powershell
$be1OpenApi = $be1Url -replace '/api/v1/events/ingest$', '/openapi.json'
docker compose -p n42-qa exec -T qa-generator python -c "import sys,urllib.request; print(urllib.request.urlopen(sys.argv[1],timeout=5).status)" $be1OpenApi
```

### Chạy trên Ubuntu bằng Docker Engine

Đồng bộ mã nguồn vào `~/n42-lab` trước khi chạy. Từ Windows, mở SSH kèm chuyển tiếp cổng `ssh -L 127.0.0.1:18091:127.0.0.1:8091 kiet@192.168.79.130` theo địa chỉ VM QA đang dùng. Trong SSH Ubuntu, dùng ví dụ sau và nhập cổng XRv của phiên đang mở.

```bash
cd ~/n42-lab
sudo systemctl start docker
read -rp 'Cong console XRv trong phien lab: ' xrv_port
sudo python3 tools/lab_control.py --docker \
  --console-host 192.168.79.128 --console-port "$xrv_port" \
  --bgp-peer 10.10.10.2 --bgp-as 65001 \
  --relay-host 192.168.79.128 --relay-port 5514 --syslog-tag n42-11-xrv \
  --rest-url http://192.168.79.130:18080/api/v1/events/ingest
sudo docker compose -p n42-qa ps qa-generator
curl -fsS --max-time 5 http://127.0.0.1:8091/health
```

Đổi IP, peer, AS và tag theo phiên. URL `18080` trong ví dụ là BE1 thử nghiệm ở mục REST của [hướng dẫn BE1](N42-11_BE1_NHAN_SYSLOG_XRV.md). Giữ SSH mở và dùng `http://127.0.0.1:18091` trên Windows.

Khi thử riêng REST hoặc File, tạm dừng receiver đang chuyển cùng syslog vào BE1 bằng UDP để tránh đếm trùng. Giữ relay chạy để web tiếp tục thu. XRv vẫn dùng các đích syslog hiện có, gồm đích `192.168.170.1` nếu đã cấu hình.

### Trình tự kiểm thử

Với UDP, người nhận mở receiver theo [hướng dẫn BE1](N42-11_BE1_NHAN_SYSLOG_XRV.md) trước khi bấm chạy. Với cả ba kênh, ghi tên phiên lab, giờ UTC bắt đầu và kết quả trước/sau trên web. Đối chiếu bản tin theo thời gian, interface hoặc peer và thứ tự thay đổi trạng thái.

| Lượt | Thao tác trên web | Điều kiện và kết quả mong đợi |
| --- | --- | --- |
| Kiểm tra cổng | **Kiểm tra cổng · chỉ đọc** | Web đọc được `GigabitEthernet0/0/0/0` và báo `up/up`. |
| KB01 | **KB-01 · Một chu kỳ tắt/bật cổng**, giữ gián đoạn `10` giây, chọn ô xác nhận và bấm **Chạy KB-01** | Web ghi nhận cổng bị tắt rồi về `up/up`. Receiver có log cổng xuống/lên. Một chu kỳ kiểm chứng thao tác và luồng syslog. Ngưỡng Link Flap `5 chuyển trạng thái / 60 giây` cần lượt kiểm thử riêng. |
| Kiểm tra peer | **KB-05 · Kiểm tra peer BGP · chỉ đọc** | Sau KB01, chờ peer trở lại `Established`. BGP có thể gián đoạn trong lượt KB01 vì dùng cùng đường nối. |
| KB05 | **KB-05 · Tạm dừng và khôi phục peer BGP**, chọn ô xác nhận và bấm **Chạy KB-05** | Web ghi nhận peer xuống rồi về `Established`. Receiver có một cặp log BGP Down/Up của đúng peer trong cửa sổ thời gian của lượt KB05. |

Giữ ảnh web, giờ UTC và các dòng syslog tương ứng. Trạng thái **Hoàn tất thao tác** xác nhận phía router. Phía nhận xác nhận riêng khi thấy datagram, kết quả parse và kết quả lưu.

Để kiểm tra đủ hai kịch bản qua ba kênh, chạy tuần tự KB01 qua **UDP → REST API → File**, rồi lặp lại cho KB05. Ô **Kênh đầu ra** xuất hiện khi chọn kịch bản chạy.

| Kênh | Dấu hiệu đạt và minh chứng |
| --- | --- |
| UDP | Probe hoặc BE1 nhận được bản tin xuống/lên cho đúng interface hoặc peer. Chụp cấu hình kênh, kết quả khôi phục trên web và hai bản tin cùng lượt. Phản hồi `HELLO` chỉ xác nhận relay trả lời. |
| REST API | Web báo hoàn tất đầu ra syslog sau khi thu đủ cặp xuống/lên. Kiểm tra **Đã thu = BE1 nhận > 0** và **Lỗi**, **Chưa rõ**, **Chưa gửi** đều bằng `0`. Có thể đối chiếu HTTP `201` cùng lượt ở BE1. |
| File | Web có nút **Tải file log**. Tệp có bản tin xuống/lên cho đúng interface hoặc peer. Sau khi nhập vào BE1, kiểm tra `success = total > 0` và `failed = 0`. |

Khi lưu minh chứng, ghi cả giờ sự kiện trên router và giờ nhận. Dùng tên nhận diện XRv, interface hoặc peer và thứ tự sự kiện để đối chiếu nếu đồng hồ lệch.

## 5. Xử lý lỗi và kết thúc lượt

| Triệu chứng | Kiểm tra |
| --- | --- |
| Mở web lỗi | Xem `docker compose -p n42-qa ps qa-generator` và `docker compose -p n42-qa logs --tail 80 qa-generator`. Kiểm tra cổng `8091` trên máy Docker. |
| Console bị từ chối hoặc timeout | Kiểm tra node đang chạy, số `PORT`, quyền Tailscale và `Test-NetConnection`. Nếu Windows kết nối được nhưng web vẫn timeout, kiểm tra đường TCP từ bên trong container theo lệnh bên dưới. |
| Web báo lỗi đăng nhập hoặc không nhận dấu nhắc | Đăng nhập thử bằng Telnet hoặc HTML Console, kiểm tra `IOS XR RUN`, rồi đóng console. Chạy lại launcher nếu cần đổi tài khoản hoặc mật khẩu. |
| KB05 bị khóa | Kiểm tra đã truyền đủ peer và local AS. Nếu peer `Active` hoặc `Idle`, kiểm tra link Juniper, IPv4 hai đầu và ping trước khi thử lại. |
| Web báo cần khôi phục | Chọn đúng **Khôi phục cổng về up/up** hoặc **Khôi phục peer BGP về Established**. Nếu web không kết nối được, dùng console của đúng node, kiểm tra running-config trước khi khôi phục cổng hoặc peer rồi xác nhận lại trạng thái. |
| Receiver chỉ hiện xác nhận `HELLO` | Kiểm tra cấu hình đích syslog trên XRv, đường quản lý tới relay và bộ lọc nhận theo [hướng dẫn BE1](N42-11_BE1_NHAN_SYSLOG_XRV.md). |
| Không thấy kênh hoặc REST/File bị khóa | Chọn KB01 hoặc KB05 để hiện ô **Kênh đầu ra**. Nếu nút chọn vẫn bị khóa, kiểm tra tham số relay/tag và URL, rồi chạy lại launcher. Nếu giao diện đã cũ, đồng bộ mã nguồn và build lại. |

```powershell
docker compose -p n42-qa exec -T qa-generator python -c "import socket,sys; socket.create_connection((sys.argv[1],int(sys.argv[2])),5).close(); print('TCP OK')" $consoleHost $consolePort
```

Khi router đã khôi phục, có thể dừng riêng web bằng `docker compose -p n42-qa stop qa-generator`. Quy trình trên dùng cho lab kiểm thử PNETLab và phiên được cấp quyền.
