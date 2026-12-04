# N42-11 · Chạy web điều khiển Cisco XRv bằng Docker

Hướng dẫn dành cho thành viên chạy KB01 và KB05 trong phiên PNETLab được cấp quyền. Máy của mỗi thành viên chạy một container `qa-generator`. Trên lab dùng chung, mở phiên được cấp của `N42Topology`. Phiên QA `N42_11` do QA quản lý và dùng để phát syslog khi phối hợp với BE1.

| Kết nối | Địa chỉ và cổng |
| --- | --- |
| Trình duyệt → web QA | `http://127.0.0.1:8091` trên Windows với Docker Desktop, hoặc `http://127.0.0.1:18091` qua SSH tunnel tới VM Ubuntu |
| Backend QA → console XRv | IP PNETLab do quản trị lab cung cấp và cổng **TCP** của node XRv trong phiên được cấp |
| XRv → relay syslog | IP quản lý nội bộ PNETLab mà router tới được, **UDP `5514`**. Lab QA hiện dùng `192.168.79.128` |

## 1. Chuẩn bị phiên lab và kiểm tra Telnet

1. Bật Docker Desktop ở chế độ Linux containers và kết nối Tailscale nếu dùng IP Tailscale của PNETLab. Mở PowerShell ở gốc repo có `docker-compose.yml`. Với Docker Engine trên Ubuntu, xem mục 3.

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

Ví dụ sau dùng **XRv `10.10.10.1/30`, AS `65001`** và **JVRR `10.10.10.2/30`, AS `65002`**. Nếu phiên đã có một peer thử nghiệm, lấy IP peer và **local AS của XRv** từ `show bgp neighbors` để khai báo trong `.env`. Backend hiện chấp nhận peer IPv4 trong `10.10.0.0/16` ở VRF mặc định.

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

## 3. Cấu hình và chạy web

Mở `.env` cạnh `docker-compose.yml` bằng `notepad .env` trong PowerShell ở gốc repo, hoặc `cd ~/n42-lab && nano .env` trên Ubuntu. Sửa các dòng hiện có nếu đã khai báo biến.

Ví dụ dùng phiên QA `N42_11`. Thay địa chỉ và cổng theo phiên được cấp. Chỉ thêm đích UDP hoặc REST khi cần thử với BE1.

```dotenv
QA_CONTROL_ALLOWED_ENDPOINTS=100.72.144.96:30014=n42-11-xrv
QA_CONTROL_BGP_PEER=10.10.10.2
QA_CONTROL_BGP_AS=65001
QA_CONTROL_RELAY_HOST=192.168.79.128
QA_CONTROL_RELAY_PORT=5514
QA_CONTROL_UDP_ALLOWED_ENDPOINTS=192.168.79.1:5514
QA_CONTROL_REST_ALLOWED_URLS=http://192.168.79.130:18080/api/v1/events/ingest
```

- **Console.** Danh sách dùng dạng `IP:PORT=tag`. Lấy cổng từ node XRv. Tag là dấu nhận diện riêng trong header syslog. Nếu cần đặt tag mới, kiểm tra hỗ trợ bằng `logging hostnameprefix ?` trên XRv và xác minh header thực tế sau khi cấu hình. Kiểm tra console chỉ cần đích `IP:PORT`.
- **BGP.** Hai biến BGP bật KB‑05 và cần IP peer cùng AS cục bộ của XRv. Có thể bỏ hai biến khi chỉ thử KB‑01.
- **Relay.** File, REST và UDP có nhập đích đều cần relay đang hoạt động. Địa chỉ relay phải truy cập được từ container QA. `127.0.0.1` trong container trỏ về chính container.
- **BE1.** Ví dụ UDP dùng máy Windows QA qua VMnet8. Ví dụ REST dùng BE1 thử nghiệm ở cổng `18080`. Có thể khai báo nhiều cặp IP:cổng hoặc URL trên cùng dòng, ngăn cách bằng dấu phẩy.

### Docker Desktop trên Windows

Tại PowerShell ở gốc repo, chạy:

```powershell
docker compose -p n42-qa up -d --build --no-deps qa-generator
docker compose -p n42-qa ps qa-generator
Invoke-RestMethod 'http://127.0.0.1:8091/health'
```

Mở `http://127.0.0.1:8091`. Lệnh `docker compose -p n42-qa start qa-generator` bật lại container đã có. Nếu chỉ đổi `.env`, dùng `docker compose -p n42-qa up -d --no-deps qa-generator` để áp dụng.

### Docker Engine trên Ubuntu

Sau khi đồng bộ mã nguồn vào `~/n42-lab`, mở SSH tunnel từ PowerShell Windows:

```powershell
ssh -L 127.0.0.1:18091:127.0.0.1:8091 kiet@192.168.79.130
```

Trong phiên SSH Ubuntu:

```bash
cd ~/n42-lab
sudo systemctl start docker
sudo docker compose -p n42-qa up -d --build --no-deps qa-generator
sudo docker compose -p n42-qa ps qa-generator
curl -fsS --max-time 5 http://127.0.0.1:8091/health
```

Giữ SSH mở và vào `http://127.0.0.1:18091`. Khi chỉ đổi `.env`, bỏ `--build`. Tải lại trang sau khi cập nhật container.

### Kết nối XRv trên web

Đóng Telnet hoặc HTML Console. Chọn **Cisco**, nhập IPv4 PNETLab, cổng console, username và mật khẩu XRv rồi bấm **Kết nối router**. Backend chạy lệnh chỉ đọc để kiểm tra console. Sau đó chọn **Kiểm tra cổng · chỉ đọc**. Có thể đổi sang IP/cổng đã được phép ngay trên web. Juniper và Huawei hiển thị **Đang phát triển**.

Truy cập web qua loopback hoặc SSH tunnel. Web dùng mật khẩu XRv để kết nối router và giữ cấu hình phiên trong bộ nhớ tối đa 30 phút. Kết nối lại sau khi tải lại tab hoặc khởi động lại container.

## 4. Chạy và đối chiếu hai kịch bản

### Chọn kênh đầu ra

| Kênh | Đường đi và cách dùng |
| --- | --- |
| **UDP** | Nhập **IP BE1** để web thu qua relay và chuyển tiếp UDP. Nhập cổng nếu khác mặc định `5514`. Để trống cả hai ô để XRv gửi theo cấu hình syslog trên router. Giữ bộ nhận mở để xác nhận gói đến. |
| **REST API** | Nhập **URL ingest của BE1** đã cấp phép hoặc để trống để dùng URL gợi ý. Web thu qua relay, lọc syslog rồi gửi từng bản tin sau khi xác nhận XRv đã khôi phục. |
| **File** | Web thu qua relay và cho tải file UTF-8, mỗi bản tin một dòng. Có thể thử kênh này khi BE1 chưa chạy. |

Trong **Cách lưu file**, chọn **Mỗi lượt một file** hoặc **Gom nhiều kịch bản vào một file**. Để gom KB‑01 và KB‑05, giữ cùng tab, đợi từng lượt khôi phục xong rồi chạy lượt tiếp. Bấm **Tải file log gộp** để lấy log theo thứ tự lượt chạy. Bấm **Bắt đầu nhóm mới** để tách đợt thu. Vẫn có thể tải nhóm cũ từ lịch sử.

Khi thu Link Flap, đếm chuyển trạng thái vật lý theo giờ XRv trong cửa sổ 60 giây. Khi kiểm tra riêng một kênh, tạm dừng tiến trình khác đang đưa cùng syslog vào BE1 và giữ relay chạy.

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
| Web báo lỗi đăng nhập hoặc không nhận dấu nhắc | Đăng nhập thử bằng Telnet hoặc HTML Console, kiểm tra `IOS XR RUN`, rồi đóng console. Nhập lại tài khoản hoặc mật khẩu trong form kết nối trên web. |
| KB05 bị khóa | Kiểm tra `QA_CONTROL_BGP_PEER` và `QA_CONTROL_BGP_AS` trong `.env`, rồi tạo lại container. Nếu peer `Active` hoặc `Idle`, kiểm tra link Juniper, IPv4 hai đầu và ping trước khi thử lại. |
| Web báo cần khôi phục | Chọn đúng **Khôi phục cổng về up/up** hoặc **Khôi phục peer BGP về Established**. Nếu web không kết nối được, dùng console của đúng node, kiểm tra running-config trước khi khôi phục cổng hoặc peer rồi xác nhận lại trạng thái. |
| Receiver chỉ hiện xác nhận `HELLO` | Kiểm tra cấu hình đích syslog trên XRv, đường quản lý tới relay và bộ lọc nhận theo [hướng dẫn BE1](N42-11_BE1_NHAN_SYSLOG_XRV.md). |
| File báo **Chưa cấu hình** | Kiểm tra IP/cổng relay và tag của đích XRv. Tạo lại container sau khi bổ sung `.env`. |
| Web báo đích UDP hoặc URL REST chưa được phép | Thêm đích vào danh sách tương ứng trong `.env` của máy chạy web QA rồi tạo lại container. |

```powershell
docker compose -p n42-qa exec -T qa-generator python -c "import socket,sys; socket.create_connection((sys.argv[1],int(sys.argv[2])),5).close(); print('TCP OK')" $consoleHost $consolePort
```

Khi router đã khôi phục, có thể dừng riêng web bằng `docker compose -p n42-qa stop qa-generator`. Quy trình trên dùng cho lab kiểm thử PNETLab và phiên được cấp quyền.
