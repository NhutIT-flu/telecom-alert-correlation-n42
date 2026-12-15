# Áp dụng BGP lên lab n42 — kết quả preflight và phương án

Ngày kiểm tra: 2026-12-10. Container `n42-db` (`9a6e92d4ed98`), database `n42`, PostgreSQL16.15. Đã thực hiện sau xác nhận người dùng; xem lab-reset-applied.json và lab-post-startup-checks.json.

## Kết quả preflight trước reset

- Cả9 bảng nghiệp vụ được kiểm đếm đều0 bản ghi: devices, raw_syslogs, events, rules, alerts, alert_events, alert_state_history, rule_group_states, pipeline_runtime_status.
- Không có revision BGP trong DB; cấu hình nháp trong repository giữ enabled=false.
- `alert_events` vẫn dùng tên cũ: incident_id là khóa alert, alert_id là khóa event; chưa có event_id/correlation_scope.
- `alerts` chưa có signal_status, workflow_status, state_version, group_values và correlation_scope.
- `alert_state_history` chưa có actor/decision_source. Chưa có view alert_evidence_counts và constraint ck_alert_evidence_object.
- Chỉ thấy trigger bảo vệ raw; chưa có bộ trigger Lifecycle/evidence của baseline hiện tại.

Migration BGP20261210 không phải migration nâng toàn bộ baseline này: nó cần alert_events.event_id và các thành phần Lifecycle/Storage v2 hiện hành. Chạy trực tiếp sẽ lỗi và không tạo được runtime tương thích.

## Phương án đã được người dùng xác nhận và thực hiện

1. Kiểm đếm lại toàn bộ bảng và kiểm tra worker/connection đang dùng lab ngay trước khi thay đổi; dừng nếu có dữ liệu mới hoặc chủ sở hữu correlation đang chạy.
2. Lưu schema hiện tại để có thể phục hồi.
3. Khởi tạo lại schema lab trống bằng baseline `docker/migrations/20261201_n42_storage_v2_fresh.sql`, bổ sung `20261210_n42_38_activation_guard.sql`, rồi áp `20261210_n42_65_evidence_roles.sql`. Không chạy seed bật rule.
4. Kiểm tra schema/constraint/FK/view; chạy probe evidence roles, count0, closed immutability trong transaction rollback; đối chiếu kiểm đếm và xác nhận không có BGP enabled.
5. Ghi bằng chứng sau migration, bao gồm checksum SQL và kết quả kiểm tra. Corpus Cisco/enable vẫn là gate riêng.

Bước3 là khởi tạo lại baseline Storage/Lifecycle, rộng hơn migration evidence BGP đã được yêu cầu. `AGENTS.md` mục10 yêu cầu xác nhận cho migration rủi ro/thay đổi schema dùng chung. Người dùng đã xác nhận và thao tác đã hoàn tất; các nội dung BLOCKED trong preflight JSON là lịch sử trước reset.

Chi tiết máy đọc được: `lab-migration-preflight.json`.
