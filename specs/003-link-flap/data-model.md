# Data model: State LinkFlap

| Dữ liệu | Nơi định nghĩa |
|---|---|
| Snapshot rule và khóa nhóm | [Cấu hình LinkFlap](link-flap-design.md#2-đăng-ký-và-cấu-hình), lưu trong [nhóm dữ liệu](../external-interfaces/storage.md) |
| Baseline, quan sát, transition, phase và ranh giới episode | [Payload LinkFlap v1](link-flap-design.md#81-projection-và-state-payload-v1) |
| Envelope checkpoint và deadline nguồn | [Thiết kế engine](../002-rule-engine/engine-design.md#14-schema-state-và-projection), lưu trong [nhóm dữ liệu](../external-interfaces/storage.md) |
| Dữ liệu giữ nóng và dữ liệu cần nạp lại | [Chính sách dọn LinkFlap](link-flap-design.md#5-tích-hợp-hợp-đồng-và-chính-sách-dọn) và [nạp lịch sử](link-flap-design.md#82-history-policy) |

Các chuyển giai đoạn và điều kiện phục hồi nằm cùng [thuật toán](link-flap-design.md#3-điều-kiện-state-và-thuật-toán). Các ca LF01–LF26 trong thiết kế ghi kết quả kỳ vọng cho triển khai.
