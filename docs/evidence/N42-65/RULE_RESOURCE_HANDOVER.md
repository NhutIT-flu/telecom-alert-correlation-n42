# Kiểm chứng tài nguyên rule và bàn giao — 2026-12-11

Nguồn chuẩn: specs003/004, cùng contract001/002 được dẫn chiếu; không sửa yêu cầu spec.md. Phạm vi: rule chuẩn hóa/shared runtime và payload do rule sở hữu. **Hai việc người dùng giao đã hoàn tất trong phạm vi này. BGP lab enabled=false.**

## 1. Link Flap FR023/SC008: cache ngưỡng, baseline và tài nguyên

Bổ sung cache dẫn xuất `threshold_transitions` tối đa N reference; mặc định N=5. Reference trỏ đúng observation đang giữ, không sao chép/thay thế observation/evidence. Handler dựng lại cache trước quyết định, theo window/episode/handoff/activation/coverage floor. Codec v1 thêm optional `threshold_event_ids`; checkpoint cũ thiếu field vẫn đọc được, cache dựng lại khi dùng. Cache tham chiếu sai bị từ chối, không khởi tạo state rỗng.

| Mẫu UP5/DOWN3 | Transition/nhóm | Max mốc ngưỡng | Observation giữ nóng | State graph hot | Peak toàn probe | Writer JSON max |
|---|---:|---:|---:|---:|---:|---:|
| link-steady | 900000/1000 | 5000 | 32000 | 11.39 MiB | 101.20 MiB | 6229 bytes |
| link-burst | 900000/1000 | 5000 | 32000 | 11.39 MiB | 100.95 MiB | 6229 bytes |

Mỗi mẫu ACTIVATE/RECOVER đủ1000 nhóm. Tại450000 và900000 transition, state graph đều11938367 bytes: không giữ tích lũy900000 event trong bộ nhớ theo dõi. Cache marker tuple containers80000 bytes/1000 nhóm; các marker object đã nằm trong observation graph nên không cộng hai lần. Sau recovery/prune còn1000 baseline, marker0, state graph870362 bytes.

Peak working set lấy trực tiếp high-water counter của Windows cho toàn process cô lập đến cuối, gồm Python, lib, measurement/serialize overhead; không lấy sample giữa chừng làm peak cuối. `deep_bytes` là graph Python object deduplicate theo identity, gồm field dicts/UUID/time và phần model state do rule giữ, không gồm class/code/allocator slack. LF group keys nằm trong observation graph; BGP GroupIdentity/key map được đo riêng trong resource-bgp-group-metadata-py312.json và có trong peak toàn process. Các graph riêng là non-additive khi dùng chung reference.

## 2. BGP: nhiều DOWN/evidence, prune và rebuild

1000 phiên,512 DOWN/phiên trước hạn,512000 observation thực qua handler. Snapshot từng mức cho thấy chi phí tăng theo cache; on_time tạo đủ evidence512/phiên, prune giữ counter512, Established recovery giữ một qualified episode.

| Giai đoạn | Observation tổng/max mỗi nhóm | State graph | JSON checkpoint tổng/max |
|---|---:|---:|---:|
| waiting_1_DOWN_per_session | 1000/1 | 3.85 MiB | 861944/862 bytes |
| waiting_32_DOWN_per_session | 32000/32 | 38.00 MiB | 6256958/6257 bytes |
| waiting_128_DOWN_per_session | 128000/128 | 142.37 MiB | 22961958/22962 bytes |
| waiting_256_DOWN_per_session | 256000/256 | 281.53 MiB | 45233944/45234 bytes |
| waiting_512_DOWN_per_session | 512000/512 | 559.88 MiB | 89777916/89778 bytes |
| active_after_bounded_prune | 256000/256 | 282.01 MiB | 45231944/45232 bytes |
| recovered_preserving_historical_count | 257000/257 | 282.65 MiB | 45396944/45397 bytes |

Peak toàn probe BGP: **1590.13 MiB**; CPU1093.5s/wall1120.599s. Đây là stress lấp đầy cache512 của1000 phiên, gồm cả overhead đo; không là dự báo RAM/throughput production hoặc SLA. State graph cực đại560 MiB là số đo cần dùng thay vì ước lượng state tối giản lịch sử.

| Rebuild | History graph | Fact graph | Peak Python allocation của replay | Checkpoint sau rebuild |
|---|---:|---:|---:|---:|
| 600 observations | 394321 | 373754 | 1002060 | 45195 bytes |
| 20000 observations | 13043097 | 12401722 | 32456701 | 45197 bytes |

20.000 observations được dựng đủ facts/counters và cache vẫn bounded;20.001 trả INCOMPLETE/HISTORY_OBSERVATION_LIMIT, không áp state tạm. `tracemalloc` chỉ đo allocation Python phát sinh trong replay, còn input graph đã đo riêng; peak toàn process bao gồm toàn bộ probe.

## 3. Serialize và PostgreSQL JSONB/TOAST

Writer dùng codec production + json.dumps mặc định; đo được Link Flap6229 bytes, BGP generation512/512obs94430 bytes, đều dưới262144. Compact JSON và PostgreSQL JSONB là số đo riêng. Probe round-trip codec và kiểm compact JSON. Sau khi các probe hoàn tất, `python -m tests.performance.verify_rule_resources` đã đối chiếu tất cả snapshot ghi lại với giới hạn bảo thủ `2*compact_json_max<=262144` (default JSON chỉ thêm separator whitespace), xác minh524 tests/checklist85 task/BGP disabled và ghi graph metadata riêng.

| Payload checkpoint | Rows | JSONB column bytes tổng/max | Heap + TOAST tạm |
|---|---:|---:|---:|
| link-steady/hot | 1000 | 1057619/1094 | 1204224 |
| link-steady/cold | 1000 | 515972/516 | 622592 |
| link-burst/hot | 1000 | 1048220/1074 | 1204224 |
| link-burst/cold | 1000 | 488000/488 | 581632 |
| bgp/full | 1000 | 10577162/10739 | 12550144 |
| bgp/recovered | 1000 | 5963090/6064 | 6414336 |

| Evidence plan thực | Locators | Serialize JSON | JSONB tổng | Heap + TOAST tạm |
|---|---:|---:|---:|---:|
| rebuild600 | 600 | 57912 | 8977 | 65536 |
| rebuild20000 | 20000 | 1920312 | 211918 | 270336 |

Fact/evidence plan ở biên20k lớn1.92MB JSON; đây là payload audit/evidence có giới hạn20k observation, khác checkpoint/receipt262144bytes. Không cắt evidence để ép vào cache. Các phép PostgreSQL lưu payload thật vào bảng tạm trong database disposable, đọc pg_column_size/pg_total_relation_size rồi đóng/drop toàn bộ DB. Số heap này chỉ gồm checkpoint/plan payload, không gồm production metadata/index/raw/event retention/WAL. UUID synthetic tuần tự có độ nén thuận lợi; không ngoại suy các số TOAST thành ngân sách deployment.

## 4. Kiểm thử, review và checklist bàn giao

**524 tests passed,0 failed/error/skipped** trên Python3.12.16/PostgreSQL16.15.12 test resource gồm giới hạn N, giữ đầy đủ20 evidence, legacy codec, alias identity sau restore, expire/baseline, biên cửa sổ mở trái,4 loại floor và late local replay. Shared history/owner/gap/transaction/lifecycle đều hồi quy. Black/Flake8 theo config repo, không nới rule.

Independent code review không tìm P1/P2 ở cache/codec/probe; yêu cầu proof full workload, alias identity, boundary/floor và storage exclusions đã bổ sung. Đây là review AI, không thay reviewer/approval chính thức của PR.

[Checklist85 task](RULE_HANDOVER_CHECKLIST.md) phân loại task gốc theo phần đã làm và dependency; đóng các task logic/resource cũ từng ghi missing/partial/contradicts bằng implementation tương đương. Task trộn raw/UI/coverage/ack vẫn unchecked ở toàn scope, nhưng phần rule được ghi completed rõ. Không đổi Jira hoặc tuyên bố toàn feature Done.

## 5. Phần ngoài scope và trạng thái bật rule

Chờ Cisco corpus/profile/adapter/normalizer và chứng nhận identity/unique diagnostic linking; real clock/coverage; endpoint consumer/hiển thị và latency/DB/WAL toàn pipeline; trusted administrative recovery API/ack liên nhóm. Các mục này không phải implementation/resource còn thiếu của rule đã bàn giao. Commit/PR/human signoff chưa được yêu cầu.

Kiểm tra read-only cuối trên lab: BGP revision1 enabled=false, registry activation_supported=false. Không thay đổi database lab/schema hoặc bật rule; mọi dữ liệu đo ghi trong disposable DB riêng.

## Tái chạy

Python3.12, dependencies theo requirements.txt, N42_TEST_DB_DSN có quyền CREATE DATABASE chỉ phục vụ test; không ghi credential vào hồ sơ. Chạy ba probe bằng process riêng để peak không lẫn nhau.

```powershell
python -m tests.performance.rule_resource_probe --scenario link-steady --output docs/evidence/N42-65/resource-link-steady-py312.json
python -m tests.performance.rule_resource_probe --scenario link-burst --output docs/evidence/N42-65/resource-link-burst-py312.json
python -m tests.performance.rule_resource_probe --scenario bgp --output docs/evidence/N42-65/resource-bgp-py312.json
python -m tests.performance.rule_evidence_resource_probe
python -m tests.performance.rule_writer_budget_probe
$ruleTests = Get-Content docs/evidence/N42-65/rule-py312-test-selection.txt
python -m pytest @ruleTests tests/test_rule_resources.py -q --junitxml=docs/evidence/N42-65/resource-rule-regression-py312.xml
python -m tests.performance.verify_rule_resources
```

Artifacts: resource-link-steady-py312.json, resource-link-burst-py312.json, resource-bgp-py312.json, resource-bgp-evidence-py312.json, resource-writer-budget-py312.json, resource-bgp-group-metadata-py312.json, resource-rule-regression-py312.xml, resource-lab-final-check.json.
