# Quickstart validation: BGP004

N42-65, 2026-12-03. Chưa có handler/test runtime. Phân biệt kiểm tra tài liệu và nghiệm thu ứng dụng sau triển khai.

## Kiểm tra được ngay

Từ workspace `C:/Projects/vnpt`:

```powershell
./.specify/scripts/powershell/check-prerequisites.ps1 -Json -PathsOnly
```

Kết quả phải chọn `specs/004-bgp-peer-down`. Đọc [spec](spec.md), [state/config](data-model.md), [handler contract](contracts/bgp-peer-down.md) và [schema001](../001-correlation-input/contracts/normalized-event.md). Đối chiếu18 FR/6 SC, liên kết, cấu hình disabled và các ca dưới đây. Đây không phải test handler đã chạy.

## Điều kiện trước nghiệm thu toàn luồng

- Checkout riêng N42-65 theo quy trình repo, Python3.12, dependencies chung và DB lab theo storage migration đã kiểm chứng; không chạy trên DB dùng chung chưa có cutover.
- Cisco IOS XRv fixture manifest: image/OS version, nguồn lab, timezone/year policy, device UUID, routing instance, cấu hình adjacency logging, clock margin/verification, corpus hash và expected per-event. Không chứa secret hoặc log production. Cisco profile/regex không được coi sẵn có trước kiểm chứng.
- Raw-first producer/normalizer đã commit events/schema BGP; registry/dispatcher/worker/scheduler/history/result-committer002 và Lifecycle đã sẵn sàng. UI đọc kết quả commit; CLOSE phải kiểm tra server recovered, không chỉ nút UI.
- Replay dùng scope `replay:<UUID>` riêng, revision1, evaluation_start_at và end_at rõ ràng; coverage đoạn dữ liệu/end marker được kiểm chứng, không dùng wall-clock live để giả nguồn replay an toàn.
- Đồng bộ Jira/KB-05/TC-COR-009/RTM với hold30, Cisco và mọi reason DOWN. Không bật cấu hình trước gate.

## Test commands sau khi các file được triển khai

Tại `telecom-alert-correlation-n42` sau khi tạo test/fixtures theo tasks tương lai:

```powershell
python -m pytest -q tests/test_bgp_peer_down.py tests/test_bgp_peer_down_history.py
python -m pytest -q tests/test_bgp_peer_down_integration.py
```

Hiện các file này chưa có; không chạy lệnh rồi báo PASS hoặc tạo stub để làm xanh. Integration phải chạy trên PostgreSQL/TimescaleDB lab với parser thật và worker chung, không thay bằng mock toàn luồng. Dùng test adapter/replay harness chung; không thêm API production chỉ để chạy fixture.

## Ma trận nghiệm thu

Tính t bằng giây nguồn; timeline mỗi ca/scope độc lập. Trừ khi chỉ định, source clock/coverage đã xác minh và không pending/guard. Major là label của revision, numeric3; workflow do Lifecycle.

| Case | Input/diễn biến | Expected |
|---|---|---|
| B01 | DOWN0, Established29 | Không alert |
| B02 | DOWN0, Established30 | Event đúng hạn trước timer, không alert |
| B03 | DOWN0, frontier≥30 không hồi phục | Một ACTIVATE effective30, thời điểm ghi riêng |
| B04 | DOWN0/10/20 | Hạn30, một episode,3 báo cáo DOWN |
| B05 | DOWN0, Established31 xử lý cùng backlog | Lưu ACTIVATE30 rồi RECOVER31 dù snapshot cuối recovered |
| B06 | Admin shutdown/user reset/hold-expired/unknown | Cùng kết quả hold30/Major, reason nguyên gốc còn, không loại/hạ mức |
| B07 | Notification/reason-only liên quan | Giữ sự kiện riêng, không khởi tạo/dời hạn hoặc tăng số đợt; link chỉ khi có căn cứ |
| B08 | Active đã ACK, Established40 | recovered/acknowledged; không tự CLOSE |
| B09 | Recovered chưa closed, DOWN50, Established79 | Không tái kích hoạt |
| B10 | Recovered chưa closed, DOWN50 đủ hạn80 | Cùng ID/ACK, episode mới |
| B11 | CLOSE sau recovery rồi DOWN mới đủ hạn | ID mới, bản closed/evidence/history cũ không đổi |
| B12 | Active CLOSE; UI recovered cũ nhưng DB active; client giả recovered | Từ chối; recovered DB hiện hành và actor hợp lệ mới đóng; retry không history trùng |
| B13 | DOWN0, gap10–40 không dựng được | UNCERTAIN, không alert30/70; DOWN mới50→hạn80, Established≤80 hủy |
| B14 | Event đến sau gap nhưng giờ nguồn trong/trước gap | Không là DOWN mới để lập hạn |
| B15 | Backlog chứa Established20 chưa xử lý, hạn30 | Chặn timer; xử lý xong không alert |
| B16 | Stale clock/heartbeat/guard mở | Không kết luận thời gian từ dữ liệu chưa an toàn |
| B17 | DOWN/Established cùng timestamp không sequence | ordering_ambiguous, không đoán theo UUID/receive order; guard |
| B18 | Gap được dựng lại đầy đủ | Có thể dùng hạn gốc với audit, không áp fresh-DOWN giả cho gap đã đủ lịch sử |
| B19 | Alert30 chưa đóng, Established20 trễ | Invalidate trigger/history giữ nguyên; thiếu căn cứ giữ active/review. Rebuild complete đến F≥30 xác nhận Established là trạng thái cuối thì hệ thống resolve review/recovered tại F, không ghi recovery20; sau commit mới CLOSE |
| B20 | DOWN0, Established40 đã xét, DOWN20 trễ | Bổ sung đợt cũ, không active lại hiện tại |
| B21 | Correction ảnh hưởng bản closed | late_conflict_closed, bản cũ bất biến |
| B22 | Crash trước commit/sau commit trước cache swap; cùng event/hạn retry10 lần | Đúng checkpoint/progress, không nhân đôi alert/evidence/history |
| B23 | Peer trùng khác device/instance/scope; thiếu identity/time | Không trộn; thiếu thì diagnostic/guard đúng phạm vi |
| B24 | Rebuild thiếu baseline/vượt3 rounds/20k observations/query timeout | INCOMPLETE, state cũ giữ, diagnostic/guard bền vững, không apply facts tạm |
| B25 | Evict recovered rồi ACK/CLOSE/tái phát; checkpoint restore lỗi | Nạp DB lifecycle hiện hành; lỗi restore không khởi tạo rỗng |
| B26 | Đổi revision khi WAITING chưa alert, timer cũ còn | Hủy candidate cũ dưới lock/generation có audit; yêu cầu DOWN mới, không hai timer |
| B27 | Alert owner cũ active/recovered/cold khi revision mới bật | Owner cũ giữ theo002; không alert revision mới song song |
| B28 | Active trước gap, sau gap chỉ DOWN hoặc im lặng | Giữ active/ACK/ID; Established mới có căn cứ mới recover |
| B29 | Correction vô hiệu toàn bộ evidence hiện hành; rồi resolution complete/incomplete, retry và CLOSE | event_count lịch sử≥1, current evidence/trigger có thể0, CHECK DB không lỗi; complete với Established tích cực resolve/recovered ở F, incomplete/DOWN mới hơn không resolve; audit riêng/idempotent, ACK giữ |
| B30 | Reason-only linked/unlinked, nhiều ứng viên, khác scope, target recovered hoặc closed | Chỉ link nhân quả duy nhất cùng phiên/scope; unknown link giữ diagnostic. Linked append supporting_reason không tăng DOWN/episode, recovered không reactivation, closed không append; không sửa observation |

Mỗi ca đối chiếu cả raw/event locator, disposition, guard, checkpoint/generation, deadline, alert signal/workflow, evidence roles và history effective/recorded. B01–B07 phải có raw Cisco corpus chứ không chỉ canonical observations. Kiểm tra IPv4/IPv6 và instance default có căn cứ; nguồn không đủ identity không được bật.

## Tải và evidence bàn giao

Sau correctness, dùng1000 phiên,1000 DOWN đồng thời rồi hồi phục trước/đúng/sau hạn; chạy tải đều và burst trong10 phút, đối chiếu toàn bộ event/episode và pending cuối. Đo received→đủ chốt, đủ chốt→hiển thị, độ trễ timer, backlog age, candidate/rebuild count, RSS/CPU/payload/DB/WAL. Thử budget với guard, không evict active hoặc bỏ dữ liệu để đạt tốc độ. Mục tiêu p95/p99 theo002 là đề xuất lab, không SLA.

Lưu fixture/config/revision hash, commit và môi trường, expected/actual, incident/event locators, history/guard, counter báo cáo/đợt và TP/FP/FN. Ghi rõ NOT RUN/BLOCKED nếu dependency chưa có. Design review, kiểm tra link hoặc pytest schema hiện có không thay thế kết quả này.
