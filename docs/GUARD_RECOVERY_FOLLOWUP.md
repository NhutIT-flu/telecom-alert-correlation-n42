# Việc còn mở: guard chặn khôi phục alert

Trạng thái: **cần xử lý**, ghi nhận ngày 15/12/2026. Đây là ghi chú công việc, không phải bằng chứng đã gỡ guard.

## Hiện trạng đã kiểm tra

- Alert `ada72b8f-5f57-4693-9d3c-6464ab7b146e` trên `GigabitEthernet0/3` vẫn `active / acknowledged` khi kiểm tra DB lab lúc 15:29 UTC. Sự kiện cuối `UP` có `event_time=14:46:37 UTC`; `next_check_at=14:47:37 UTC`.
- Normalizer và correlation đang chạy, coverage đã qua deadline, không có event pending. Sáu guard `BLOCKED_FOR_QUIET / MISSING_DEVICE` cùng tên interface còn mở; chúng đến từ các bản tin thử tải nhận lúc 06:48–06:49 UTC và có `time_status=unknown`.
- Toàn scope `live` còn 3.110 guard `scope / MISSING_DEVICE` và 6 guard `group / AMBIGUOUS_INTERFACE_LAYER`. Bản sửa trong `app/store/postgres_correlation.py` đã thu hẹp guard thiếu device theo interface, nhưng sáu guard trùng interface vẫn chặn alert này.
- `finish_event` chỉ tự release guard trong nhánh rebuild phù hợp; chưa có API gỡ guard có audit hoặc lý do chặn trên chi tiết alert. Quy tắc trong `specs/001-correlation-input/contracts/input-disposition.md` yêu cầu chứng cứ khi release.

## Công việc cần làm

1. Đối chiếu `raw_syslogs`, metadata nguồn và kịch bản thử tải của sáu event; ghi bằng chứng xác nhận chúng là test data, không phải transition của thiết bị đang cảnh báo.
2. Thiết kế thao tác release theo **locator guard cụ thể** `(event_id, received_at, rule_id)` với quyền riêng, `released_at`, `released_by`, `release_reason`, tham chiếu bằng chứng và audit bất biến. Không sửa trực tiếp `alerts.signal_status`.
3. Sau release, để worker đánh giá timer; kiểm tra `alert_state_history` có `LINK_FLAP_QUIET_PERIOD`, `signal_status=recovered` và bản tin alert stream tương ứng. Thử lại trường hợp guard còn hiệu lực phải tiếp tục chặn.
4. Bổ sung API đọc blocker của từng alert và chỉ báo trên UI. Tách smoke/burst test khỏi scope `live` hoặc dùng thiết bị thử đã đăng ký.
5. Thiết kế cách xử lý guard không thể dựng lại: cần chứng cứ quan sát mới, `safe_since` đáng tin và đủ trọn quiet period; không tự hết hạn chỉ theo `received_at` vì `event_time` của log lỗi là `unknown`.

Tiêu chí hoàn thành: một guard trùng interface chưa release vẫn chặn timer; guard đã release có audit thì không còn chặn; alert chỉ chuyển `recovered` qua lifecycle của rule worker sau khi coverage và quiet period hợp lệ. Chưa thực hiện thay đổi DB cho alert này.
