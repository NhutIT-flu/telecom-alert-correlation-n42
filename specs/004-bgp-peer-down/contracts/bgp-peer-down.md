# Contract: BGP handler revision1

Trạng thái: thiết kế, chưa chạy. Nguồn shape đầu vào: [NormalizedEvent001](../../001-correlation-input/contracts/normalized-event.md). Nguồn thực thi: [engine002](../../002-rule-engine/engine-design.md). Cấu hình/state: [data-model](../data-model.md).

## Đầu vào Cisco

Adapter profile đầu: IOS XRv lab. Manifest nguồn phải xác định OS/image/version thực dùng, timezone/year inference, nguồn sequence nếu có, device inventory, instance mapping, logging adjacency và hash corpus/expected. Không suy profile từ hostname. Chỉ session-level adjacency DOWN/Up đã kiểm chứng được ánh xạ; topology removed, reset-reason, notification-only không mặc nhiên là một observation session mới.

Thông điệp nguồn `Up` được ánh xạ ESTABLISHED chỉ khi fixture chứng minh đó là session đã Established. Session state Idle/Connect/Active/OpenSent/OpenConfirm không tự đổi thành DOWN. Một DOWN nguồn đã xác nhận không cần local baseline Established để theo dõi.

Reason-only dùng event_type `bgp_session_diagnostic` theo schema001. BE2/normalizer sở hữu xác nhận loại và liên kết: phải cùng scope/device/instance/peer, có token/sequence/định danh lần phát được profile xác minh và duy nhất một observation khớp; gần timestamp hoặc cùng peer riêng lẻ không đủ. Normalizer gắn locator observation đã commit hoặc trong cùng transaction; nếu chưa có/không rõ giữ unlinked, không sửa muộn event. Liên kết bổ sung về sau chỉ qua rebuild có audit, không edit attributes.

Handler nhận diagnostic đã xác nhận loại: nếu link trỏ evidence của đợt alert chưa closed thì append vai supporting_reason, không đổi phase/deadline/down_report_count/qualified_episode_count; event_count lịch sử và current_evidence_count tăng theo locator mới. Candidate chưa active giữ/nạp supporting diagnostic theo locator observation lúc activation. Unlinked/khác scope hoặc link tới episode closed chỉ diagnostic/search, không tạo state nhóm mới, không sửa alert cũ. ACTIVATE append chỉ cho alert đang active, NONE kèm evidence facts cho recovered chưa closed qua committer; không dùng append để tái kích hoạt. Reason này không ghi đè reason nguyên bản của observation.

Reason nguyên bản nằm trong event/nguồn bất biến; phân loại reason trong fields. Mọi reason dùng cùng hold30/Major. Nếu reason bổ sung nằm trong log riêng, giữ event riêng và liên kết có căn cứ trong audit/evidence của nhóm, không sửa event đã commit, không dùng nó bắt đầu/dời deadline hoặc tăng số đợt. Không đủ căn cứ liên kết thì giữ unknown/diagnostic, không đoán theo peer IP đơn lẻ.

## Metadata và5 thao tác

- supported_event_types: `bgp_session_observation`, `bgp_session_diagnostic`. Diagnostic không yêu cầu session_state; điều kiện field/group/time/link theo schema001 riêng từng loại.
- required_group_fields: device_id/routing_instance/peer_ip. Required payload: session_state và event_time verified theo001. Reason/peer_as/old_state không bắt buộc.
- supported_outcomes: `bgp_down_persistent`, `bgp_session_established`.
- initial_state: UNKNOWN, candidate NULL, next_check_at NULL; chỉ dùng khi thực sự chưa có checkpoint, không nuốt lỗi restore.
- evaluate: kiểm tra coverage epoch trước mỗi event để DOWN mới sau gap không bị coi như duplicate đợt cũ. Áp bảng chuyển trong data-model; append ACTIVE bằng ACTIVATE không tạo episode mới. Event không đổi kết luận vẫn cập nhật evidence/counters phù hợp.
- on_time: kiểm tra candidate generation, epoch và coverage từ start đến deadline. Khi gap cũ không dựng được, đổi UNCERTAIN/hủy deadline thay vì ACTIVATE. Khi nguồn còn unsafe, không suy kết quả. Khi chốt đủ mới ACTIVATE effective_at=deadline, evidence là DOWN thật. Không timer/thread riêng.
- prune_state: không phát ACTIVATE/RECOVER, giữ anchors/baseline/ranh giới và đường nạp lại. Không xóa evidence DB.
- can_evict_state: false với WAITING/deadline hoặc ACTIVE; UNKNOWN/ESTABLISHED/UNCERTAIN chỉ đề nghị khi checkpoint/cold-load đủ, không guard/pending/inflight ảnh hưởng. Engine áp guard cuối, recovered chưa closed theo002.

RuleResult tuân READY/NEEDS_HISTORY/INCOMPLETE, new_state, decision NONE/ACTIVATE/RECOVER, evidence_ids/locators, reason, outcome, effective_at và next_check_at. Handler không có IO. Actor và decision_source do engine/Lifecycle xác thực, không nhận từ client.

## Coverage context và thay revision

Engine cung cấp coverage interval, safe_since/epoch, gap refs, clock verification, event guard và frontier. Guard trước deadline áp cho ACTIVATE lẫn RECOVER phụ thuộc im lặng. Health stale/backlog còn khả năng xử lý lại chỉ trì hoãn, không tự coi là gap mất dữ liệu. Gap chỉ xác lập khi upstream không chứng minh được đoạn; nếu dựng lại đầy đủ có thể xét hạn cũ.

Không phát syslog giả cho health. Engine phải xét lại context gap khi xử lý candidate đang chờ trước lần evaluate/on_time an toàn tiếp theo. Nếu đã chuyển UNCERTAIN và next_check_at NULL, context/diagnostic phải được lưu cùng checkpoint, không chỉ cache.

Owner alert chưa closed tuân002 kể cả recovered/cold, revision mới không có counter/alert song song. Với candidate chưa có alert: tại công bố/khởi động revision thay thế, dưới khóa group và generation, hủy candidate BGP cũ có audit/diagnostic, vô hiệu timer cũ; yêu cầu DOWN mới sau activated_at của revision mới. Không copy thời gian chờ sang config mới. Nếu không bảo đảm giao dịch này thì từ chối bật revision mới; không âm thầm chạy hai timer. Khi owner cũ closed, chỉ event sau cutoff activation/recovery của owner mới được tạo đợt mới; baseline cũ chỉ để tham khảo. Replay dùng evaluation_start_at thay activated_at live.

## History và hòa giải

Không dùng hold30 làm horizon. Event trễ có thể ảnh hưởng các đợt từ anchor trước nó đến frontier đã xử lý, hoặc baseline của candidate/alert còn sống dù event rất cũ. Tìm anchor đủ: observation cùng phiên trước điểm bị ảnh hưởng, ranh giới recovery/revision hợp lệ và coverage cần thiết. Dựng lại từ mốc trước cả late event và candidate/activation có thể bị đổi. Nếu event không thể ảnh hưởng bất cứ facts còn sống nào và đã bị observation sau che hoàn toàn thì diagnostic late_out_of_horizon; chỉ timestamp cũ không đủ để bỏ.

Engine lấy context đúng revision/group/scope, đã áp dụng hoặc workset hiện tại, không nhận pending khác như đã xử lý. Trộn event/deadline; so tập facts có hiệu lực (activation/recovery/evidence/episode counters) với facts đã commit. Không phát từng side effect tạm. Nếu cần nhiều facts trong backlog thì engine/Lifecycle lưu mọi chuyển hợp lệ, không chỉ state cuối.

Giới hạn kế thừa002:3 vòng history,20.000 observations, query2s và budget chung. Request không tiến triển/thiếu anchor/vượt budget trả INCOMPLETE với lý do; giữ state đã commit, lưu diagnostic/guard theo đường engine, không áp kết quả tạm. Giải quyết guard thiếu context cần rebuild có audit và chứng cứ mới; không tự release vì event đã processed. BGP không tái sử dụng chính sách release quiet của LinkFlap để bỏ guard.

Late Established20 vô hiệu ACTIVATE30: giữ alert ID, đánh dấu trigger không còn hiệu lực/cờ review theo002; không tạo RECOVER hiệu lực20 trước một activation hợp lệ. Quan sát nguồn mới nhất có thể Established trong khi alert còn active/review. Khi rebuild READY/complete chứng minh Established là observation cuối đến frontier F≥activation đã công bố, không DOWN mới hơn/guard/backlog/ambiguity, engine gọi RESOLVE_EVIDENCE_REVIEW theo Lifecycle: recovered effective_at=F, source=correction, reason=EVIDENCE_REVIEW_RESOLVED_ESTABLISHED, giữ ID/ACK, audit resolution riêng và bỏ cờ review. Không lùi recovery về20; incomplete giữ review, CLOSE bị chặn. ACK/CLOSE thông thường không tự gỡ cờ. Closed immutable, late_conflict_closed ngoài alert/evidence/history cũ.
