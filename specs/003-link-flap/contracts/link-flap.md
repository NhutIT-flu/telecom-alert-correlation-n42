# Contract: Handler LinkFlap revision đầu

| Phần giao tiếp | Hợp đồng |
|---|---|
| Subscription, config, khóa nhóm và trường bắt buộc | [Đăng ký và cấu hình LinkFlap](../link-flap-design.md#2-đăng-ký-và-cấu-hình) |
| Bản chiếu và thời gian nguồn | [NormalizedEvent 001](../../001-correlation-input/contracts/normalized-event.md) |
| Kết quả khi event sai lớp hoặc thiếu trường | [Disposition 001](../../001-correlation-input/contracts/input-disposition.md) |
| Baseline, số lần chuyển và kết quả handler | [Thuật toán LinkFlap](../link-flap-design.md#3-điều-kiện-state-và-thuật-toán) |
| History, deadline và nạp lại state | [Binding LinkFlap](../link-flap-design.md#8-binding-vận-hành-của-linkflap) |

LinkFlap thực hiện [hợp đồng handler chung](../../002-rule-engine/contracts/handler-worker.md). Các ca LF01–LF26 nằm ở [thiết kế LinkFlap](../link-flap-design.md#7-ca-kiểm-chứng-và-đối-chiếu-engine).
