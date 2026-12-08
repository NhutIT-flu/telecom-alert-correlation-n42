# N42-32 — Thiết kế đo, điều chỉnh bộ đệm UDP và giới hạn datagram

- **Ticket Jira:** [N42-32](https://nhutp2945-1793259952237.atlassian.net/browse/N42-32)
- **Branch:** `feature/N42-32-udp-buffer-tuning`
- **Owner triển khai:** Phạm Hoàng Long (BE1) | **Phối hợp kiểm chứng:** Ngô Châu Kiệt (QA)
- **Phụ thuộc & liên kết:** [N42-11](https://nhutp2945-1793259952237.atlassian.net/browse/N42-11), [N42-13](https://nhutp2945-1793259952237.atlassian.net/browse/N42-13), [N42-57](https://nhutp2945-1793259952237.atlassian.net/browse/N42-57), [N42-72](https://nhutp2945-1793259952237.atlassian.net/browse/N42-72)
- **Truy vết:** `FR-01 · AC-01 · NFR-03 · NFR-08 · UC-03 · KB-07 · KB-08 · TC-ING-004/005/014 · TC-PERF-001/002`

---

## 1. Cấu hình `SO_RCVBUF` & Hàng đợi (Tuning)

1. `SyslogReceiverServer` (`app/receiver/server.py`) giữ nguyên default tương thích với `tools/udp_buffer_preflight.py`:
   - `DEFAULT_SO_RCVBUF = 4 * 1024 * 1024` (4 MiB)
   - `DEFAULT_QUEUE_SIZE = 10_000`
2. Cho phép tinh chỉnh nhanh không cần sửa code qua biến môi trường trong `app/main.py`:
   - `N42_UDP_PORT` (`0..65535`, mặc định `5514`)
   - `N42_UDP_SO_RCVBUF` (số nguyên `>= 0` bytes; `0` = dùng mặc định OS)
   - `N42_UDP_QUEUE_SIZE` (số nguyên `>= 1`, số lượng `RawEvent`)
   - `N42_UDP_MAX_PAYLOAD_BYTES` (số nguyên `>= 1`, bytes; mặc định `8192`)
   - `N42_SOURCE_TIMEZONE` (múi giờ nguồn cho bản tin thiếu offset, ví dụ `UTC`, `+07:00`, `Asia/Ho_Chi_Minh`)
3. Sau `setsockopt(SOL_SOCKET, SO_RCVBUF, ...)`, `SyslogReceiverServer.start()` đọc lại `rcvbuf_size` và ghi cảnh báo `WARNING` nếu OS cấp thấp hơn ngưỡng kỳ vọng (`2 * requested` trên Linux theo cơ chế kernel bookkeeping `socket(7)`, `requested` trên Windows).
4. Expose `status_snapshot()` trả về cấu hình yêu cầu/thực tế, `queue_depth` và toàn bộ `ReceiverMetrics.snapshot()`.

---

## 2. Chốt biên kích thước datagram `B = 8192` bytes & Policy `Truncate` (`TC-ING-004/005`, `UC-03`, `KB-07`)

Nhằm đồng bộ đặc tả `UC-03` (`E2`) với yêu cầu gỡ `BLOCKED` cho `TC-ING-004/005` và `KB-07`:

1. **Ngưỡng chuẩn `B`:** `DEFAULT_MAX_UDP_PAYLOAD_BYTES = 8192` bytes (`app/receiver/protocol.py`).
2. **Quy tắc xử lý tại `SyslogUDPProtocol.datagram_received`:**
   - **`0` byte (`len(data) == 0`):** Drop, tăng `udp_dropped_empty`, không đẩy vào queue (`TC-ING-002`).
   - **`1 <= len(data) <= 8192` bytes (`TC-ING-003`, `TC-ING-004`):** Giữ trọn vẹn payload, `RawEvent.payload_truncated = False`, `RawEvent.original_payload_size = None`.
   - **`len(data) > 8192` bytes (`TC-ING-005`):**
     - Cắt ngắn an toàn về đúng `8192` bytes đầu (`data[:8192]`).
     - Gắn metadata trên `RawEvent`: `payload_truncated = True`, `original_payload_size = len(data)`.
     - Tăng `ReceiverMetrics.udp_truncated_total` và ghi log `WARNING` kèm `source_ip` + `original_bytes`.
     - Đẩy `RawEvent` vào `queue`: chỉ tăng `udp_enqueued_total` khi `queue.put_nowait` thành công; nếu đầy thì tăng `udp_queue_full_drops` (không tăng `udp_enqueued_total` cho phần chưa vào queue).
3. **Chống parse nhầm phần bị cắt:**
   - `CiscoNormalizer` và `JuniperNormalizer` có trần `2048` bytes nên payload `8192` bytes sẽ không bị parse thành sự kiện hợp lệ đầy đủ mà rơi về `fallback` (`payload_too_large`).
   - Ngoài ra, cả `CiscoNormalizer`, `JuniperNormalizer` (`can_parse`/`parse`) và `normalize_raw_event` đều kiểm tra trực tiếp `raw.payload_truncated`: nếu cờ này là `True` (kể cả khi `N42_UDP_MAX_PAYLOAD_BYTES` được cấu hình `< 2048`), parser luôn trả `fallback` với `parse_error="payload_truncated"`, không diễn giải phần bị cắt thành bản đầy đủ.

---

## 3. Đầu nối `receiver.queue` cho Consumer & Worker (`M1 -> M2`)

1. Giữ nguyên ranh giới phân công Jira với [N42-31](https://nhutp2945-1793259952237.atlassian.net/browse/N42-31) (BE2 phụ trách batch insert xuống TimescaleDB): `app/receiver/consumer.py` cung cấp `RawEventQueueConsumer` và `normalize_raw_event(raw)` chỉ làm nhiệm vụ rút `RawEvent` từ `queue`, chuẩn hóa (`CiscoNormalizer` -> `JuniperNormalizer` -> `parse_syslog_rfc3164`) và gọi `handler` tùy chọn.
2. Trong `app/main.py`, lifespan gán `application.state.udp_queue = receiver.queue` làm điểm nối chuẩn cho worker về sau.
3. Khi chạy thực nghiệm hoặc hứng log router ảo `N42-72`, có thể bật `N42_ENABLE_UDP_CONSUMER=true` (mặc định `false` để không ảnh hưởng bài test đọc trực tiếp `receiver.queue`) để consumer rút hàng đợi và ghi log có cấu trúc (`source_ip`, `interface`, `state`, `received_at`, `event_timestamp`, `parse_status`, `raw`).

---

## 4. Phân biệt mất gói & Công cụ đo (`tools/udp_buffer_benchmark.py`)

Công cụ `tools/udp_buffer_benchmark.py` phục vụ chạy đo Trước/Sau với các mức `SO_RCVBUF` khác nhau:
- Nhúng `run_id`, `seq_id`, `ts_ns` trong từng gói phát để đối soát **ID thiếu / ID trùng** dựa trên đúng tập `sent_ids` gửi thành công (tránh đếm sai nếu có gói gặp lỗi `OSError` khi gửi).
- Hỗ trợ `--read-pause-ms` để tạm dừng đọc socket trong lúc phát burst, làm đầy thật `SO_RCVBUF` tầng OS nhằm so sánh khả năng chống rớt gói giữa các mức buffer (ví dụ `256 KiB` vs `4 MiB`).
- Tách bạch rõ 3 nguyên nhân mất/loại:
  1. **Mất trước bộ nhận (tầng OS/socket):** `estimated_pre_app_drops = sent_count - udp_received_total` và biến thiên `RcvbufErrors` / `InErrors` từ `/proc/net/snmp` trên Linux.
  2. **Loại vì đầy hàng đợi:** `udp_queue_full_drops`.
  3. **Gói rỗng / lỗi xử lý:** `udp_dropped_empty`, `udp_errors`.
- Ghi nhận `rmem_max`, `requested_so_rcvbuf`, `actual_so_rcvbuf`, `queue_max_depth`, CPU time và độ trễ p50/p95/max.
- Kết quả đo nghiệm thu cuối và lựa chọn `SO_RCVBUF` chính thức của `N42-32` được lấy trực tiếp trên **lab Linux** (cùng lượt đối soát router ảo `N42-72`).
