# Báo cáo đo và điều chỉnh bộ đệm UDP (N42-32)

- **Thời điểm chạy:** 2026-12-08 16:45:11 UTC
- **Platform:** `linux`
- **Số gói mỗi lượt:** 2500 | **Kích thước payload mục tiêu:** 1024 | **Tạm dừng đọc socket (`--read-pause-ms`):** 300.0 ms

| Cấu hình | Requested `SO_RCVBUF` | Actual `SO_RCVBUF` | `rmem_max` | Gửi | Lỗi gửi | App nhận | Vào queue | Rớt trước app (OS) | `RcvbufErrors` Δ | Loại do queue | Thiếu ID | Trùng ID | Queue max | p95 (ms) | CPU (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Run-1 (256 KiB) | 262144 | 524288 | 16777216 | 2500 | 0 | 228 | 228 | 2272 | 2272 | 0 | 2272 | 0 | 0 | 304.392 | 0.0107 |
| Run-2 (1024 KiB) | 1048576 | 2097152 | 16777216 | 2500 | 0 | 911 | 911 | 1589 | 1589 | 0 | 1589 | 0 | 0 | 310.708 | 0.0187 |
| Run-3 (4096 KiB) | 4194304 | 8388608 | 16777216 | 2500 | 0 | 2500 | 2500 | 0 | 0 | 0 | 0 | 0 | 0 | 330.190 | 0.0410 |
| Run-4 (8192 KiB) | 8388608 | 16777216 | 16777216 | 2500 | 0 | 2500 | 2500 | 0 | 0 | 0 | 0 | 0 | 0 | 325.836 | 0.0369 |

## Giới hạn quan sát của phép đo
- Phép đo mặc định chạy qua loopback `127.0.0.1` trong cùng tiến trình để đối soát `seq_id` và độ trễ; khi đo nghiệm thu trên lab Linux cần chạy giữa sender tách biệt (hoặc `tools/generator.py` / router ảo `N42-72`) và receiver.
- `RcvbufErrors Δ` trên `/proc/net/snmp` là bộ đếm toàn host Linux, có thể bị ảnh hưởng nếu có tiến trình UDP khác chạy song song.
- `estimated_pre_app_drops = sent_count - udp_received_total` (mất trước khi vào `DatagramProtocol`), tách biệt với `udp_queue_full_drops` (loại do đầy hàng đợi `asyncio.Queue`).
