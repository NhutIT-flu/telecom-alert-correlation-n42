# Data model: BGP Down

N42-65, 2026-12-03. Dùng bảng chung theo [storage](../external-interfaces/storage.md); schema event nằm tại [001](../001-correlation-input/contracts/normalized-event.md). Đây là thiết kế, chưa có handler/runtime.

## Identity và revision

`rule_key=bgp_peer_down`, `handler_key=bgp_peer_down`, handler_revision=`1`, rules.version=`1`, state_schema_version=1. Group values là object `{device_id, routing_instance, peer_ip}`; scope và rule revision do envelope engine quản lý, không lặp scope trong group_values.

Chỉ chuẩn hóa IP về biểu diễn canonical; không đổi alias/case instance khi chưa có mapping. Phiên link-local hoặc nhiều local endpoints không phân biệt được bằng khóa này bị chặn cho đến khi nâng identity và revision. Không coi mỗi address-family topology là một session mới.

## Cấu hình

```json
{
  "rule_key": "bgp_peer_down",
  "version": "1",
  "name": "BGP Peer Down kéo dài",
  "handler_key": "bgp_peer_down",
  "handler_revision": "1",
  "enabled": false,
  "alert_severity": 3,
  "definition": {
    "subscribed_event_types": ["bgp_session_observation", "bgp_session_diagnostic"],
    "group_by": ["device_id", "routing_instance", "peer_ip"],
    "parameters": {"hold_down_seconds": 30},
    "recovery": {"mode": "observed_state", "state": "ESTABLISHED"}
  }
}
```

Schema từ chối field lạ, boolean giả số, subscription/group/recovery không tương thích. hold_down_seconds là integer1–86400; revision đầu chọn30. Numeric3 là mapping Major được chọn cho alert revision này, không sao chép PRI nguồn hoặc sửa mapping toàn hệ thống. Snapshot lưu mapping/label để hiển thị nhất quán. Chỉ bật sau gate Cisco end-to-end. Ví dụ trên không phải cấu hình đã được loader hiện tại hỗ trợ.

## Payload checkpoint

| Field | Kiểu/nghĩa |
|---|---|
| phase | UNKNOWN / ESTABLISHED / WAITING / UNCERTAIN / ACTIVE |
| last_observation | state, event_time UTC, locator `(event_id,received_at)`, optional verified sequence |
| candidate | NULL hoặc started_at, start_locator, deadline, coverage_epoch, down_report_count |
| episode_anchor | anchor trước điểm bắt đầu đợt, activation_effective_at nếu có, recovery_boundary hợp lệ |
| coverage_marker | safe_since/epoch và refs gap đã áp dụng, không thay thế coverage hiện hành do engine cung cấp |
| uncertain_context | reason, gap/ordering refs khi phải quan sát lại; không là workflow alert |
| evidence_summary | count/first/last và anchors bounded; không chứa toàn bộ log/evidence |

`next_check_at` cột checkpoint phải bằng candidate.deadline khi WAITING, NULL ở các phase khác. Engine giữ generation/checkpoint version, pending/receipt và diagnostic/guard; không tự thêm ACK/CLOSE vào payload. Trạng thái phiên quan sát được có thể ESTABLISHED trong khi signal alert giữ active/evidence_review_required sau correction; phase thuật toán không được ghi đè signal DB. Nếu rebuild đầy đủ chứng minh Established là trạng thái cuối đến F≥activation cũ, gửi facts cho RESOLVE_EVIDENCE_REVIEW của Lifecycle để hệ thống recovered tại F, giữ audit/ACK; không giữ review vô thời hạn khi đủ điều kiện.

## Chuyển trạng thái

| Từ | Tác nhân | Sang / kết quả |
|---|---|---|
| UNKNOWN/ESTABLISHED | DOWN đủ điều kiện | WAITING, hạn=t+hold, NONE |
| WAITING | DOWN cùng đợt | WAITING, giữ hạn, thêm bằng chứng/counter |
| WAITING | Established tại/before hạn | ESTABLISHED, bỏ candidate, NONE |
| WAITING | timer an toàn đến hạn | ACTIVE, ACTIVATE hiệu lực deadline |
| ACTIVE | DOWN | ACTIVE, ACTIVATE để append evidence, không thêm đợt |
| ACTIVE | Established | ESTABLISHED, RECOVER có evidence, không ACK/CLOSE |
| WAITING | gap không thể dựng lại | UNCERTAIN, hủy hạn cũ, NONE, giữ diagnostic |
| UNCERTAIN | DOWN thuộc đoạn an toàn sau gap | WAITING với start/hạn mới |
| UNCERTAIN | Established sau gap có căn cứ | ESTABLISHED; NONE nếu chưa active |
| ACTIVE | gap | giữ ACTIVE; uncertainty hiển thị riêng, không tạo đợt mới |
| Mọi phase | diagnostic đã liên kết đúng đợt | Không đổi phase/hạn/down count; append supporting_reason khi target chưa closed, không tái kích hoạt recovered |
| ESTABLISHED quan sát nhưng alert active/review | Rebuild complete và Established cuối đến F đủ điều kiện | Lifecycle nội bộ resolve review/recovered tại F với audit, không lấy phase làm nguồn workflow |

Scheduler phải xử lý hạn trước event có thời gian lớn hơn hạn: DOWN0/Established31 cho ACTIVATE30 rồi RECOVER31. Tại cùng mốc mọi event trước timer; trạng thái trái ngược thiếu sequence chặn kết luận, không ưu tiên enum.

## Evidence và counters

Before activation, candidate refs và dữ liệu đã lưu đủ để nạp lại bằng chứng DOWN. Khi ACTIVATE, engine nạp các event đúng đợt để ghi evidence có giới hạn batch, không cắt mất bằng chứng nếu candidate có nhiều log; nếu cần quá budget thì dùng luồng history có giới hạn và không công bố kết quả chưa đủ. Sau active, mỗi event nối evidence theo locator, không lưu danh sách vô hạn trong payload. Evidence có vai `trigger`, `supporting_down`, `recovery`, `supporting_reason`; timer ghi trigger DOWN thật cộng coverage/deadline audit, không tạo event giả.

`down_report_count`: số event DOWN khác nhau trong đợt, không tính raw nhận lại hoặc Established. `qualified_episode_count`: số đợt đủ hạn còn hiệu lực; không tăng khi append. `alerts.event_count` là tổng locator event từng liên kết trong lịch sử (kể cả mất hiệu lực), luôn≥1 và không giảm khi invalidation; không dùng thay down_report_count. Snapshot evidence có `schema_version=1`, `current_evidence_count` đếm locator khác nhau còn evidence_active và `current_trigger_count` chỉ đếm locator trigger còn hiệu lực; cả hai nguyên≥0, có thể0 sau correction và hiển thị riêng. Counter của facts hiệu chỉnh đi cùng lịch sử trước/sau, không chỉ tăng vĩnh viễn.

## Persistence và concurrency

rules/rule_group_states/events/alerts/alert_events/history theo schema chung. Counter bổ sung trong snapshot evidence JSON có schema; locator trong JSON cần received_at khi nạp lại. Không migration bảng BGP riêng. Snapshot mới/evidence/history/guard/progress cùng batch commit002; rollback không làm cache đi trước. Lifecycle đọc DB, owner revision, workflow và kiểm tra CLOSE chỉ khi recovered đã commit. DDL hai trạng thái không thay thế kiểm tra quyền và audit.
