# N42-11 · Chạy CLI sinh syslog mô phỏng

CLI `tools/generator.py` sinh bản tin giả lập để kiểm tra BE1 hoặc thử luật cảnh báo. Bạn có thể chạy chế độ File khi PNETLab, router ảo và web điều khiển đang tắt. Mẫu Cisco IOS XR dựa trên cấu trúc syslog quan sát được từ lab và dùng giá trị giả lập cho dữ liệu đầu ra.

## 1. Chuẩn bị và kiểm tra nhanh

Mở PowerShell tại thư mục gốc của repo. Trên Ubuntu, dùng `python3` nếu máy không có lệnh `python`.

```powershell
python tools/generator.py --help
python tools/generator.py --catalog
```

Khi không chọn nền tảng hay kịch bản, CLI mặc định dùng **UDP**, đích `127.0.0.1:5514`, hãng `mixed` và tốc độ mục tiêu `500 msg/s`. Dùng lệnh này khi đã mở bộ nhận UDP cục bộ để thử một bản tin:

```powershell
python tools/generator.py --count 1
```

## 2. Chọn hãng và tạo file

| Tham số | Định dạng |
| --- | --- |
| `--vendor cisco` | Cisco IOS giả lập |
| `--vendor huawei` | Huawei VRP giả lập |
| `--vendor mixed` | Trộn Cisco IOS và Huawei VRP |
| `--vendor cisco --platform ios-xr` | Syslog Cisco IOS XR mô phỏng theo định dạng lab |

```powershell
python tools/generator.py --mode file --vendor cisco --count 10 --seed 42 --file-path logs/cisco.log
python tools/generator.py --mode file --vendor huawei --count 10 --seed 42 --file-path logs/huawei.log
python tools/generator.py --mode file --vendor mixed --count 24 --seed 42 --file-path logs/mixed-cisco-huawei.log
```

Cùng seed và cùng tham số tạo lại cùng chuỗi bản tin trên cùng phiên bản CLI. `--file-path` ghi nối tiếp. Để so sánh hai lượt, dùng hai file mới hoặc chọn `--output-dir logs/cli` để mỗi lượt có `generated.log` trong thư mục riêng. Giữ log thử trong thư mục `logs` trên máy.

## 3. Tạo mẫu Cisco IOS XR cho KB-01 và KB-05

```powershell
python tools/generator.py --mode file --platform ios-xr --scenario kb01 --file-path logs/xr-kb01.log
python tools/generator.py --mode file --platform ios-xr --scenario kb05 --file-path logs/xr-kb05.log
python tools/generator.py --mode file --platform ios-xr --scenario kb05 --variant below --file-path logs/xr-kb05-below.log
```

- **KB-01 · Link Flap.** Mẫu mặc định có 7 bản tin trạng thái vật lý `LINK-3-UPDOWN`, bắt đầu `Up` rồi đổi trạng thái 6 lần trong 55 giây theo timestamp trong log. Biến thể `below` có 4 lần đổi trạng thái. Dùng `boundary` hoặc `outside` để kiểm tra sự kiện ở ranh giới cửa sổ 60 giây.
- **KB-05 · BGP Down.** Mẫu mặc định chứa cặp `ADJCHANGE` Down/Up của cùng peer, cách nhau 31 giây. Dùng `below` cho 29 giây hoặc `boundary` cho 30 giây. Khi gửi kịch bản qua UDP hoặc REST, CLI chờ theo mốc thời gian của kịch bản.
- Dùng `--repeat` để lặp trọn KB‑01 hoặc KB‑05. Với `--platform ios-xr` mà không chọn KB, `--count` điều khiển số bản tin sinh ra.

Các mốc trên là dữ liệu đầu vào để thử rule. Xác nhận cảnh báo đạt hay không bằng kết quả xử lý thực tế của BE1 và bộ tương quan.

## 4. Gửi thử vào BE1

### UDP

Bật bộ nhận trước. Ví dụ sau chạy khi BE1 nghe ở UDP `5514` trên cùng máy. Thay `--host` và `--port` bằng đích lab đã được cấp quyền nếu chạy trên máy khác.

```powershell
python tools/generator.py --mode udp --vendor mixed --host 127.0.0.1 --port 5514 --count 10 --rate 5
```

CLI đếm số gói đã gửi. Kiểm tra log hoặc bộ đếm bên nhận để xác nhận gói đến BE1.

### REST API

Đổi URL theo địa chỉ BE1 đang dùng. CLI gửi từng bản tin trong trường JSON `raw_message` kiểu chuỗi.

```powershell
python tools/generator.py --mode rest --platform ios-xr --count 2 --api-url http://127.0.0.1:8080/api/v1/events/ingest
```

Kiểm tra số lượt gửi thành công và phản hồi HTTP `201` ở BE1. Khi CLI báo chưa rõ kết quả do mất phản hồi, đối chiếu access log trước khi chạy lại. Xác nhận parse và lưu bằng bằng chứng riêng ở BE1.

### Nhập file

Mở Swagger của BE1, chọn `POST /api/v1/events/import-file` và tải file `.log` ở trường `file`. Đối chiếu `total`, `success`, `failed` và `error_lines`. Xem thêm [hướng dẫn BE1 nhận syslog](N42-11_BE1_NHAN_SYSLOG_XRV.md).
