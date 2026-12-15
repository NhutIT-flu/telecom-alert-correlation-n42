> Evidence hiện hành: [RULE_RESOURCE_HANDOVER.md](RULE_RESOURCE_HANDOVER.md) và [checklist](RULE_HANDOVER_CHECKLIST.md) đã đóng kiểm chứng tài nguyên phần rule. Số liệu/cache policy/checklist dưới đây là lịch sử trước lượt đó.

# Hoàn tất kiểm thử và review phần rule — 2026-12-11

Phạm vi: mục1–4 được người dùng giao; nguồn thiết kế duy nhất là specs003/004 và contract001/002 được các specs dẫn chiếu. Kết luận **PASS trong phạm vi rule chuẩn hóa/shared runtime**, chưa nghiệm thu toàn luồng. BGP lab giữ **enabled=false**.

## 1. Tải và điều kiện biên

BGP chạy qua handler/runtime thật, merge1000 phiên theo giờ nguồn;10 chu kỳ/phiên,600 giây nguồn, DOWN lặp và retry đúng locator. Steady trải pha20 giây; burst1000 DOWN đồng thời; cả hai đạt1000 candidate WAITING. Event đúng hạn xử lý trước timer.

| Mẫu | Established sau DOWN | Observations / retry / timer | ACTIVATE / RECOVER | Pending cuối |
|---|---:|---:|---:|---:|
| steady | 29s | 30000 / 10000 / 10000 | 0 / 0 | 0 |
| steady | 30s | 30000 / 10000 / 10000 | 0 / 0 | 0 |
| steady | 31s | 30000 / 10000 / 10000 | 10000 / 10000 | 0 |
| burst | 29s | 30000 / 10000 / 10000 | 0 / 0 | 0 |
| burst | 30s | 30000 / 10000 / 10000 | 0 / 0 | 0 |
| burst | 31s | 30000 / 10000 / 10000 | 10000 / 10000 | 0 |

Không có false positive/false negative trong sáu kịch bản fixture. Mỗi checkpoint cuối round-trip được; số DOWN/đợt được đối chiếu từng phiên. Peak RSS toàn process BGP được ghi trong JSON, gồm cả work queue của harness; không dùng để suy kích thước cache production.

Link Flap dùng đúng **UP5 giây/DOWN3 giây**; steady trải pha3 giây với baseline trước0, burst đồng bộ;900000 transition trong3600 giây nguồn mỗi mẫu. Fixture4giây ở lượt trước chỉ kiểm tra tải trung bình, được thay cho nghiệm thu SC006 bằng fixture5/3 này.

| Mẫu | Nhóm / transitions | ACTIVATE groups / RECOVER groups | Max quan sát cache/nhóm | Elapsed |
|---|---:|---:|---:|---:|
| steady | 1000 / 900000 | 1000 / 1000 | 32 | 336.022s |
| burst | 1000 / 900000 | 1000 / 1000 | 32 | 374.881s |

`link-flap-load-resources-py312.json` là CPU/RAM sample khi chạy, peak working set đến thời điểm sample; không phải peak cuối/benchmark sizing. Quan sát/baseline/reorder và bộ đệm mốc ngưỡng là các đại lượng riêng. SC008 ngân sách lưu trữ/toàn hệ thống và SC007 latency hiển thị vẫn chưa chứng nhận.

Artifacts: [BGP matrix](bgp-load-py312.json), [Link Flap UP5/DOWN3](link-flap-load-py312.json), [resources](link-flap-load-resources-py312.json).

## 2. Đối chiếu specs và task

Đã lập [traceability JSON](rule-spec-traceability.json) gồm **50 FR,15 SC,56 ca LF01–LF26/B01–B30**. Tên hàm được kiểm tra bằng AST và đối chiếu JUnit thực thi; không có symbol tham chiếu bị thiếu. Trạng thái test của từng FR được lưu riêng với dependency ngoài scope; test tồn tại hoặc pass không tự chứng nhận toàn bộ yêu cầu raw/profile.

Bổ sung ca1000 interface trùng tên giữa nhiều device, một nửa chỉ có4 transition: chỉ500 nhóm đủ5 transition được phát sinh, evidence đúng riêng từng nhóm. LF03 kiểm đúng timeline10/20/30/40/50/85, giảm còn4 transition không recovery sớm; retry locator10 lần không đổi state.

Task rule scoped T027(003),T051–T056(004) có evidence cập nhật. Các task nghiệm thu Cisco/producer/coverage/display toàn luồng giữ trạng thái chờ riêng; không đổi Jira hoặc tuyên bố toàn feature Done.

## 3. Python3.12 và hồi quy PostgreSQL

Python **3.12.16**, PostgreSQL **16.15**;13 dependency trong requirements đều khớp bản pin. Test PostgreSQL tạo/drop database disposable riêng; cấu hình lab chỉ đọc để xác minh BGP disabled.

| Artifact | Pass | Fail/error/skip | Thời gian |
|---|---:|---:|---:|
| rule-regression-py312.xml | 510 | 0/0/0 | 321.508s |
| bgp-review-regression-py312.xml | 45 | 0/0/0 | 124.908s |
| rule-acceptance-extra-py312.xml | 2 | 0/0/0 | 1.567s |
| rule-input-load-extra-py312.xml | 52 | 0/0/0 | 3.574s |
| rule-bootstrap-py312.xml | 8 | 0/0/0 | 3.716s |

Các lượt có overlap, không cộng thành tổng test. Lượt chính510 test; các lượt bổ sung chứa assertion/test được thêm sau lúc suite chính collect và kiểm chứng sau chuẩn hóa định dạng. Hai warning còn lại là deprecation từ dependency FastAPI/Starlette. Black/Flake8 chạy theo cấu hình repo, không nới/tắt rule lint.

Test read-repository từng lỗi do dùng connection.dsn đã mask password; fixture được sửa dùng credential test gốc để reconnect đúng database disposable. Không đổi RuleReadStore hoặc contract production.

Reproduce với Python3.12 và N42_TEST_DB_DSN trỏ DB được phép tạo database test (không ghi credential vào hồ sơ):

```powershell
$ruleTests = Get-Content docs/evidence/N42-65/rule-py312-test-selection.txt
python -m pytest @ruleTests -q
python -m tests.performance.bgp_rule_load
python -m tests.performance.rule_handler_load --output docs/evidence/N42-65/link-flap-load-py312.json
```

## 4. Review và lỗi đã xử lý

Review độc lập bằng subagent, đọc code working tree và specs; các findings được tái hiện bằng test trước sửa. Kết quả vòng review cuối: **không còn finding P1/P2 được ghi nhận**. Đây là review AI, không thay reviewer/approval của PR.

| Finding | Sửa và minh chứng |
|---|---|
| P1 correction kết thúc WAITING giữ nhầm active cũ | Writer áp RECOVER đã chứng minh, giữ candidate mới/deadline130; test late_recovery_with_fresh_waiting_candidate… |
| P1 evidence từng invalidated không revalidate khi đủ hạn mới | Upsert bật lại locator và xóa invalidation fields, event_count lịch sử giữ3; cùng test correction/timer |
| P1 cache BGP không bao giờ eviction | Handler policy + store dispatch đúng schema; guard generation/idle/pending/inflight/active/review;15 ca blocker, cold owner reload và cache capacity1 nhận được phiên mới |
| P1 event mới vượt blocked rebuild | Barrier theo rule/session trước mọi effect; phiên khác vẫn tiến triển; guard tương lai không khóa retry frontier cũ; root và successor cùng retry xong, pending0 |
| P2 guard blank/nonstring identity | Mở rộng guard bảo thủ, giữ guard unknown-time; pending_future vẫn chặn eviction |
| P2 shared Link Flap eviction bỏ guards array | Scan array/fallback scalar và scope/rule/group; test guard_array fail trước/pass sau |
| P3 metric handler_calls bỏ BGP | Bổ sung increment, regression xác nhận3 event calls |

Artifact JUnit chi tiết: [BGP review regression](bgp-review-regression-py312.xml). Manifest hash: [source/specs/tests](rule-review-source-manifest.json).

## Phần ngoài scope còn chờ

- Cisco corpus/profile/raw→normalizer, identity nhiều local endpoints, liên kết diagnostic nhân quả duy nhất và coverage/clock thực tế.
- Trusted administrative recovery API có authorization/audit: test mô phỏng boundary cho phép RETRY_REQUESTED bằng SQL trong DB test; chưa chứng minh API vận hành này.
- Raw→display latency, DB/WAL/backlog và ngân sách lưu trữ/tài nguyên đầy đủ. Tải source-time offline không là SLA production.

Giữ BGP enabled=false cho đến khi các gate liên quan được nghiệm thu. Không commit/push/PR/Jira hoặc bật rule trong lượt này.
