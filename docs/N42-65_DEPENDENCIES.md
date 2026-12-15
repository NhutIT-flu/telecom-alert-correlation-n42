# N42-65 — kiểm kê phụ thuộc

Đối chiếu ngày 2026-12-10 với `C:/Projects/vnpt/specs/004-bgp-peer-down/`. Specs sở hữu thiết kế; file này ghi bằng chứng triển khai và các gate còn mở.

| Phụ thuộc | Bằng chứng hiện có | Phạm vi còn mở |
|---|---|---|
| Registry/dispatcher/batch/scheduler/history chung002 | BGP binding dạng draft, typed input/group/checkpoint; BGP chạy qua BatchExecutor và scheduler chung trong test PostgreSQL | Registry mặc định chặn bật trước gate Cisco |
| Writer/Lifecycle/DB transaction | ResultCommitter.apply_bgp, resolve review nội bộ, giữ ACK/owner; test CLOSE race, rollback/retry và crash sau commit đạt | Không khẳng định vận hành production |
| Coverage cho hold-down ACTIVATE | Test pending/partial guard, gap hủy candidate và DOWN mới, frontier history/cutoff đạt | Nguồn Cisco thực cần chứng minh coverage/clock |
| Cisco IOS XRv corpus và parser/publisher | Chưa có corpus/manifest và adapter Cisco BGP được nghiệm thu | T006–T009 và raw end-to-end còn mở |
| PostgreSQL/schema dùng chung | Migration evidence roles/snapshot counts được thử trên database riêng; normalized events/locator FK/lifecycle đạt | Đã reset lab trống, áp migration và probe startup đạt; raw publisher còn mở |
| Môi trường hiện hành | Python3.12.16/PostgreSQL16.15, dependencies theo pin | 524-test regression và full resource probes đạt; xem N42-65_HANDOVER.md |

Lượt kiểm chứng lịch sử trước handover:267 passed,0 skipped,2 cảnh báo pytest; xem `N42-65_EXECUTION.md`. Rule giữ disabled; nghiệm thu Cisco toàn luồng và benchmark1000 phiên chưa hoàn tất.


Cập nhật lab hiện hành: đã áp Storage v2/activation guard/BGP/defaults trong transaction sau xác nhận; API startup2 lần và worker startup một lượt đạt. BGP vẫn disabled; normalizer coverage chưa có. Xem `docs/evidence/N42-65/lab-post-startup-checks.json`.

## Bàn giao phần rule hiện hành — 2026-12-11

Xem `N42-65_HANDOVER.md`, `evidence/N42-65/RULE_RESOURCE_HANDOVER.md` và checklist85 task. Logic/state/cache/serialize/checkpoint/evidence/rebuild thuộc rule đã có regression/resource evidence; BGP giữ disabled. Các dependency còn chờ: Cisco corpus/profile/producer/normalizer; real clock/coverage; endpoint consumer/UI/latency/backlog/WAL toàn pipeline; trusted administrative recovery API và xác nhận BE2/QA. Phần rule không còn implementation/resource task đang mở trong scope đã giao. Không cập nhật Jira hoặc coi toàn feature Done.
