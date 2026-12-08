# Báo cáo đo và điều chỉnh bộ đệm UDP (N42-32)

- **Thời điểm chạy:** 2026-12-08 08:33:52 UTC
- **Platform:** `linux`
- **Số gói mỗi lượt:** 20000 | **Kích thước payload mục tiêu:** 512

| Cấu hình | Requested `SO_RCVBUF` | Actual `SO_RCVBUF` | `rmem_max` | Gửi | App nhận | Vào queue | Rớt trước app (OS) | `RcvbufErrors` Δ | Loại do queue | Thiếu ID | Trùng ID | Queue max | p95 (ms) | CPU (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Run-1 (256 KiB) | 262144 | 524288 | 16777216 | 20000 | 20000 | 20000 | 0 | 0 | 0 | 0 | 0 | 0 | 4.626 | 1.0964 |
| Run-2 (4096 KiB) | 4194304 | 8388608 | 16777216 | 20000 | 20000 | 20000 | 0 | 0 | 0 | 0 | 0 | 0 | 176.439 | 1.0798 |
| Run-3 (8192 KiB) | 8388608 | 16777216 | 16777216 | 20000 | 20000 | 20000 | 0 | 0 | 0 | 0 | 0 | 0 | 109.146 | 1.0964 |

## Giới hạn quan sát của phép đo
- Phép đo mặc định chạy qua loopback `127.0.0.1` trong cùng tiến trình để đối soát `seq_id` và độ trễ; khi đo nghiệm thu trên lab Linux cần chạy giữa sender tách biệt (hoặc `tools/generator.py` / router ảo `N42-72`) và receiver.
- `RcvbufErrors Δ` trên `/proc/net/snmp` là bộ đếm toàn host Linux, có thể bị ảnh hưởng nếu có tiến trình UDP khác chạy song song.
- `estimated_pre_app_drops = sent_count - udp_received_total` (mất trước khi vào `DatagramProtocol`), tách biệt với `udp_queue_full_drops` (loại do đầy hàng đợi `asyncio.Queue`).
