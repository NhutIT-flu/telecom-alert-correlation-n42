# Bàn giao phần rule Link Flap/BGP — 2026-12-11

**READY FOR RULE HANDOFF**, BGP **enabled=false**. Nguồn yêu cầu duy nhất là specs003/004 và contract001/002 được dẫn chiếu. Không xác nhận toàn feature/Jira Done hoặc nghiệm thu nguồn Cisco/toàn pipeline.

## Kết quả và hồ sơ hiện hành

- [Tài nguyên và kiểm chứng giới hạn](evidence/N42-65/RULE_RESOURCE_HANDOVER.md): 1000 nhóm/900000 transition steady/burst, cache ngưỡng tối đa5000 mốc, state graph/peak working set, serialize/JSONB/TOAST và stress BGP1000×512.
- [Checklist từng task](evidence/N42-65/RULE_HANDOVER_CHECKLIST.md): 85 task gốc/mới phân loại theo phần rule đã xong và dependency. Các tên file kế hoạch được ánh xạ sang implementation thực, không tạo stub để đóng task.
- [524-test regression Python3.12](evidence/N42-65/resource-rule-regression-py312.xml); Black/Flake8 theo config repo. [Traceability50FR/15SC/56cases](evidence/N42-65/rule-spec-traceability.json).
- [Kiểm tra lab read-only](evidence/N42-65/resource-lab-final-check.json): BGP revision1 disabled, registry activation_supported=false, Python3.12.16/PostgreSQL16.15.

## Cấu hình và ownership

| Rule | Revision/handler | Chính sách mặc định | Nguồn cấu hình |
|---|---|---|---|
| interface_link_flap | version1 / link_flap revision1 | physical, N5/window60, quiet60, Warning4 | DB rules, accepted registry snapshot |
| bgp_peer_down | version1 / bgp_peer_down revision1 | hold30, observed Established recovery, Major3, disabled | DB rules, draft binding chưa cho activation |

`docker/default-rules.sql` chỉ bootstrap khi toàn bảng rules rỗng; dữ liệu DB hiện có thắng file. Không có timer/thread/bảng BGP riêng. Owner chưa closed giữ revision cũ kể cả recovered/cold; candidate chưa có alert bị hủy có generation/audit khi thay revision. Tái phát giữ ID/ACK trước CLOSE; closed bất biến.

Không công bố/bật profile trong bàn giao này. Reload lỗi giữ snapshot hợp lệ trước đó; khi chưa đủ gate Cisco thì giữ disabled. Commit/PR, review người phụ trách và xác nhận liên nhóm chưa được thực hiện thay người dùng.

## Shape dữ liệu BGP đã commit để consumer tích hợp

Nguồn signal/workflow là hàng `alerts` hiện hành: `id`, `rule_key`, `rule_version`, `correlation_scope`, `group_values`, `severity`, `signal_status`, `workflow_status`, `evidence_review_required`, `event_count`, `state_version`. Không lấy workflow từ checkpoint hoặc kết luận signal từ phase của thuật toán.

`alerts.evidence` snapshot schema_version1 cung cấp:

| Field | Ý nghĩa |
|---|---|
| session | device_id/routing_instance/peer_ip đã chuẩn hóa; scope ở envelope |
| rule_key/rule_version/handler_revision/severity | Snapshot revision, Major numeric3; độc lập syslog PRI |
| phase | UNKNOWN/ESTABLISHED/WAITING/UNCERTAIN/ACTIVE của thuật toán; có thể WAITING trong khi alert cũ đang review |
| started_at/deadline | DOWN đầu của đợt đang xét và hạn theo revision |
| activation_effective_at/recorded_at | Hiệu lực nguồn và thời điểm snapshot được ghi riêng |
| recovery_effective_at | Recovery fact mới nhất nếu có; non-null không thay thế alerts.signal_status hiện hành |
| last_observation | state/event_time/locator của observation cuối |
| start_reason | down_reason/reason_raw từ DOWN đầu được giữ nguyên nếu có; không suy bảo trì/lỗi vật lý/mất lưu lượng |
| coverage_epoch/safe_since/uncertainty_reason | Căn cứ và lý do chưa đủ quan sát |
| down_report_count | Số DOWN của đợt đang xét; prune không làm giảm counter |
| qualified_episode_count | Số đợt đủ điều kiện trong owner hiện hành theo lịch sử còn hợp lệ; correction có thể hiệu chỉnh |
| current_evidence_count/current_trigger_count | Locator/trigger hiện hành, có thể0 sau correction |

`event_count` ở alerts là tổng locator đã liên kết trong lịch sử, giữ nguyên khi invalidate/revalidate. `alert_events` dùng locator đầy đủ `(event_id,event_received_at)` tương ứng JSON locator `(event_id,received_at)`. Vai trò BGP: trigger/supporting_down/recovery/supporting_reason; current lọc evidence_active=true, historical đọc toàn bộ cùng audit. View `alert_evidence_counts` tách hai loại count. `alert_state_history` giữ before/after, effective/recorded, decision source, reason và changed locators; revalidation có audit, không tăng historical event_count lần nữa.

Consumer chỉ đọc kết quả sau commit. API/query consumer và giao diện thuộc integration tiếp theo, chưa có endpoint alerts mới trong phạm vi này.

## State/checkpoint và giới hạn đã kiểm

Link Flap codec v1 thêm optional `threshold_event_ids` tham chiếu observations. Legacy payload thiếu cache vẫn đọc được, handler dựng lại; sai reference/schema/generation bị từ chối. Đệm N mốc được đo riêng với observation/baseline và đầy đủ evidence. Không dùng cache ngưỡng để chứng nhận completeness hoặc xóa lịch sử.

BGP cache tối đa512 observation/reason refs, preserve anchor/counters, chuyển sang bounded history khi thiếu refs. Rebuild tối đa20000 observations, query timeout2s theo loader chung;20001 trả INCOMPLETE không commit state/facts tạm. Writer checkpoint budget262144bytes; đo đại diện Link Flap6229 bytes và BGP512obs/generation512 là94430 bytes. Evidence/audit plan là lớp payload riêng, không cắt evidence để vừa cache.

Tất cả dữ liệu fixture là synthetic với normalized input/coverage giả lập. Source/test/config/artifact hash trong [manifest](evidence/N42-65/resource-handover-manifest.json); HEAD được ghi để nhận diện nền, code hiện còn thay đổi chưa commit. Không có corpus hash/OS manifest Cisco được chứng nhận.

## Điều kiện còn chờ ngoài scope rule

1. Cisco corpus/profile/adapter/normalizer, identity đủ phân biệt nhiều local endpoints và unique-causal diagnostic linking.
2. Real clock/coverage publisher, raw→event→engine→display và số đo latency/backlog/DB/WAL toàn pipeline.
3. Trusted administrative recovery API có authorization/audit. Test root/successor rebuild chỉ mô phỏng boundary cho phép RETRY_REQUESTED trong database test.
4. Endpoint consumer, reviewer người phụ trách, ack BE2/QA và cập nhật Jira theo quyền.

Không còn task implementation hoặc kiểm chứng tài nguyên thuộc rule đang mở trong checklist scoped. Các checkbox trộn các điều kiện trên giữ mở đúng phần chưa nghiệm thu. BGP tiếp tục disabled.
