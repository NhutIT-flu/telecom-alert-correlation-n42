> Evidence hiện hành: [RULE_RESOURCE_HANDOVER.md](RULE_RESOURCE_HANDOVER.md) và [checklist](RULE_HANDOVER_CHECKLIST.md) đã đóng kiểm chứng tài nguyên phần rule. Số liệu/cache policy/checklist dưới đây là lịch sử trước lượt đó.

> Cập nhật cuối: xem [RULE_FINAL_REVIEW.md](RULE_FINAL_REVIEW.md) cho Python3.12, fixture UP5/DOWN3 và các fixes review. Các số liệu/chính sách eviction dưới đây ghi lại lượt trước; policy BGP không eviction đã được thay bằng eviction có durable guards.

# Rule completeness — 2026-12-11

Nguồn yêu cầu duy nhất: `C:/Projects/vnpt/specs/003-link-flap/` và `004-bgp-peer-down/`. Phạm vi được người dùng chốt: rule trên normalized input, shared worker/writer/lifecycle và PostgreSQL riêng. Không coi fixture chuẩn hóa là nghiệm thu Cisco raw hoặc coverage producer thực tế.

## Kết quả kiểm tra

**Lượt cuối: 310 passed, 0 failed/0 skipped,182.67s** (`rule-regression.xml`). Bổ sung prune active/recovered sau khi suite đã collect: **11 passed** (`rule-completeness-extra.xml`, có10 ca overlap). Workload schedule unit: **2 passed**. Flake8 F821/F401/F841 và git diff --check không có lỗi.

- Hồi quy 17 file rule/input/registry/history/worker/lifecycle/bootstrap: **303 passed**, 183.99s trên Python3.14.2, PostgreSQL16 lab (database disposable riêng).
- Sau sửa review trên alert đã recovered: **72 passed** cho BGP/history/runtime/PostgreSQL/lifecycle, 45.69s.
- Bổ sung kiểm tra snapshot/reason nguồn: **7 passed** PostgreSQL; thêm reason variants, bad restore và gap reconstruction: **11 passed** unit.
- Các số trên là các lượt chạy có overlap, không cộng thành tổng số test khác nhau. Cảnh báo pytest asyncio config và deprecation của dependencies; không có test bị bỏ qua trong các lệnh này. Python3.12 theo plan chưa được kiểm chứng trên host này.
- `rule-load.json` chứa kết quả chạy handler thật trên normalized input, mô phỏng coverage; không đo parser/DB/WAL/backlog/UI latency hoặc cam kết SLA.

## Sửa trong lượt này

1. Correction giữ các activation hợp lệ, fresh candidate/deadline; đổi role trigger/supporting_down khi DOWN sớm hơn đến trễ, lưu audit thay đổi role.
2. Prune cache BGP giữ anchor/counters, yêu cầu history khi đã cắt refs; diagnostic không kẹt vĩnh viễn ở giới hạn cache.
3. Publication/reload revision hủy waiting candidate chưa có alert owner ngay dưới lock/generation, ghi diagnostic và xóa cache tương ứng; owner unclosed vẫn thuộc revision cũ.
4. Snapshot evidence bổ sung session, revision/Major, start/deadline/activation/recovery effective, recorded_at, last observation, lý do nguồn, coverage/uncertainty. Ghi timestamp mới chỉ khi snapshot đổi.
5. Từ chối peer link-local/scoped khi revision1 thiếu identity phân biệt. Nguồn có nhiều local endpoints vẫn là gate profile bên ngoài, không tự suy thêm khóa.
6. Resolve review cho alert active hoặc recovered chưa closed khi có complete positive Established proof; vẫn kiểm version/session/locator/frontier, không cho operator tự xóa review.

## BGP B01–B30

Các test nêu tên nằm trong `tests/test_bgp_peer_down_core.py` (core), `test_bgp_history_runtime.py` (history), `test_bgp_postgres.py` (PG), `test_bgp_completeness.py` (completion), `test_rule_completeness_postgres.py` (completion PG). PASS ở đây chỉ nói phần rule với input đã chuẩn hóa.

| Ca | Minh chứng rule | Phạm vi |
|---|---|---|
| B01–B02 | core `test_established_at_or_before_deadline`; PG `test_boundary_no_alert` | PASS29/30 |
| B03–B04 | core `test_activate_then_recover_and_validate`, `test_repeat_keeps_deadline_and_requires_full_evidence`; PG `test_many_downs_timer_roles_and_restore` | PASS |
| B05 | history `test_backlog_records_activate_before_recover`; PG `test_backlog_preserves_activation_then_recovery` | PASS |
| B06 | completion `test_all_down_reasons_keep_hold_and_major_rule_decision`; completion PG `test_snapshot_preserves_session_deadline_effective_and_recorded_time` | PASS rule/reason; raw reason mapping ngoài scope |
| B07 | history `test_diagnostic_is_supporting_without_reset_or_count`, `test_unverified_or_unlinked_diagnostic_does_not_create_group` | PASS |
| B08–B12 | PG `test_recurrence_keeps_ack_and_closed_alert_is_immutable`, `test_reactivation_serializes_with_stale_close`; shared `test_result_committer.py` | PASS shared lifecycle; UI ngoài scope |
| B13–B14 | core `test_gap_requires_new_down`; PG `test_gap_cancels_old_candidate_and_requires_fresh_down` | PASS |
| B15–B16 | core `test_unsafe_timer_duplicate_and_wrong_group`; PG `test_partial_input_guard_blocks_activation`; history `test_inferred_time_requires_verified_proof`, `test_timer_with_missing_safe_start_does_not_activate` | PASS contract; producer clock/coverage thực ngoài scope |
| B17 | history `test_history_incomplete_and_ambiguity_preserve_original` | PASS typed ordering |
| B18 | completion `test_complete_reconstructed_gap_retains_original_deadline` | PASS complete certified history; gap reconstruction producer ngoài scope |
| B19–B20 | PG `test_late_established_resolves_review_and_preserves_ack`, `test_late_down_adds_old_episode_evidence_without_reactivation`; completion PG correction tests | PASS |
| B21 | history `test_closed_history_never_generates_effects`; PG closed recurrence test | PASS |
| B22 | PG `test_batch_failure_rolls_back_timer_alert_checkpoint_and_cache`, `test_crash_after_commit_restores_bgp_checkpoint_without_duplicate`; shared worker retry tests | PASS crash boundaries; 10 identical timer polls + cold ACK restore verified by completion PG test |
| B23 | completion identity/IPv6 tests; core wrong-group; completion PG snapshot | PASS typed identity; multi-endpoint source certification ngoài scope |
| B24 | history `test_history_budget_has_no_partial_effects`, `test_sql_history_timeout_never_returns_partial_rows`, `test_partial_loader_does_not_publish_intermediate_timer` | PASS bounded history |
| B25 | history `test_checkpoint_restore_preserves_locators_and_counters`; completion `test_restore_rejects_bad_schema_and_generation` | PASS restore; BGP chủ động giữ cache (safe default không evict); cold cache reload/ACK/recurrence/timer10x tested by completion PG; explicit BGP eviction deliberately denied by safe policy |
| B26–B27 | completion PG `test_replacement_publication_cancels_waiting_candidate_before_old_deadline`, `test_recovered_old_revision_stays_owner_after_replacement` | PASS |
| B28 | completion `test_gap_never_recovers_active_alert_from_down_or_silence` | PASS |
| B29 | PG `test_evidence_roles_allow_zero_current_trigger_after_resolution`, `test_review_blocks_close_and_incomplete_proof_cannot_resolve`; completion PG review/correction tests | PASS |
| B30 | history diagnostic/replay tests; PG `test_diagnostic_does_not_reactivate_recovered`; completion cache-limit test | PASS typed verified/unlinked link; unique-causal source matching ngoài scope |

## Link Flap LF01–LF26

| Ca | Test file / hành vi đối chiếu |
|---|---|
| LF01–LF04 | `test_sliding_window.py`: baseline/repeat, fifth transition, boundary `(T-W,T]`; `test_correlation_input.py`: protocol layer filter |
| LF05 | `performance/rule_handler_load.py`: 1000 nhóm,900000 transitions, steady/burst; bộ quan sát thực đo riêng trong JSON |
| LF06–LF07 | sliding-window fifth transition/repeat; PG four/five transitions, repeated state quiet deadline |
| LF08–LF10 | sliding-window late observation/affected later endpoints; `test_correlation_history.py` baseline shift and history budget |
| LF11–LF12 | `test_handler_contract.py` pure recovery; PG quiet idempotency; `test_sliding_window.py` under-threshold |
| LF13 | history `test_late_transition_disproves_committed_quiet_boundary` |
| LF14–LF15 | handler prune/eviction tests; PG `test_recovered_episode_prune_preserves_true_transition_deadline` |
| LF16–LF17 | sliding-window affected endpoints/lookback; history late baseline correction |
| LF18 | PG `test_poller_replays_older_quiet_deadline_before_later_backlog_event`, `test_poller_applies_event_at_quiet_deadline_before_timer` |
| LF19 | sliding-window timestamp conflict; PG guard/clock/ambiguity tests |
| LF20 | worker restart/retry; PG commit response/cache failure; history closed conflict |
| LF21 | correlation-input layer/missing-group contract tests; upstream legacy adapter ngoài scope |
| LF22–LF23 | PG gap/full-new-quiet, persisted coverage/restart; handler gap preservation |
| LF24–LF25 | `test_revision_owner.py` recovered cold owner and handoff; PG lifecycle eviction guards |
| LF26 | history finite requests/budget/no progress; handler invalid restore/history |

## Functional requirement mapping

- BGP FR001–002/006–010 → core, history and PG boundary/deadline/gap/lifecycle suites; FR003–005 → input/identity/reason/diagnostic tests (normalizer certification pending); FR011–012 → history + completion correction/review; FR013–014 → writer snapshot/roles/counts; FR015–016 → worker transaction/retry/restore/prune/revision; FR017 → external Cisco end-to-end NOT RUN; FR018 → prior dependency/execution/RTM documents, no Jira update authorized here.
- Link Flap FR001–032 → rule/input/window/history/scheduler/lifecycle/prune/owner suites listed above. This is a grouped trace, not an assertion that every external producer/display/performance requirement has passed. Atomic FR mapping follows below. Full target-runtime end-to-end load resources remain external acceptance work.

## Còn ngoài phạm vi / chưa nghiệm thu

Cisco corpus/profile/parser/normalizer/unique-causal diagnostic matching, real coverage publisher/clock proof, raw→display latency, CPU/RSS/DB/WAL and Python3.12 target benchmark. Specs vẫn là nguồn thiết kế duy nhất; PDF không thay thế specs. Các task toàn luồng cũ giữ unchecked. Atomic FR mapping and rule-only load results are recorded below; full producer/profile acceptance remains unchecked separately.

BGP lab/default giữ `enabled=false`; test publication enabled chỉ trong database test riêng. Không commit/push hoặc sửa Jira.

## Atomic FR trace (rule layer)

Tên hàm nằm trong các file đã liệt kê; các dòng contract PASS không chứng nhận upstream producer.

| LF FR | Hàm/nhóm test |
|---|---|
| 001 | test_rule_decisions_for_missing_or_unrelated_input |
| 002 | test_groups_and_revisions_are_isolated; test_device_and_interface_groups_do_not_combine_transitions |
| 003 | test_fifth_transition_activates_but_repeated_state_does_not_count |
| 004 | test_fifth_transition_activates_but_repeated_state_does_not_count |
| 005 | test_repeated_state_does_not_extend_quiet_deadline |
| 006 | test_five_transition_window_excludes_left_at_60_and_61_seconds |
| 007 | test_threshold_extends_one_open_alert |
| 008 | test_protocol_layer_is_filtered_before_other_missing_fields |
| 009 | test_coverage_cutoff_applies_reorder_once_and_verified_margin |
| 010 | test_late_observation_rebuilds_affected_window |
| 011 | test_late_rebuild_checks_later_endpoints_not_only_arrival_time |
| 012 | test_late_outside_all_affected_windows_is_diagnostic_only |
| 013 | test_same_timestamp_conflict_requires_source_order |
| 014 | test_quiet_timer_requires_safe_cutoff_and_is_idempotent |
| 015 | test_handler_detection_and_recovery_are_pure_and_repeat_safe |
| 016 | test_new_flap_reactivates_recovered_open_alert; shared lifecycle suite |
| 017 | test_four_transitions_do_not_create_alert; handler recovery prerequisites |
| 018 | test_poller_applies_event_at_quiet_deadline_before_timer |
| 019 | test_late_transition_disproves_committed_quiet_boundary |
| 020 | test_late_baseline_shift_invalidates_published_trigger_atomically |
| 021 | test_late_closed_conflict_does_not_change_closed_evidence |
| 022 | test_multi_rule_catalog_uses_atomic_executor_for_every_candidate |
| 023 | test_checkpoint_observation_limit_roundtrips_and_rejects_overflow_on_write |
| 024 | test_recovered_episode_prune_preserves_true_transition_deadline |
| 025 | test_eviction_uses_durable_lifecycle_work_idle_and_generation_guards |
| 026 | test_db_commit_and_restart_after_cache_swap_failure |
| 027 | test_handler_has_five_operations_and_versioned_metadata; shared writer/worker suite |
| 028 | test_registry_snapshot_is_db_sourced_pinned_and_preserves_immutable_revisions; rule registry/startup suites |
| 029 | test_rule_decisions_for_missing_or_unrelated_input; contract/schema suite |
| 030 | test_gap_requires_full_new_quiet_interval |
| 031 | test_expanding_history_requests_stop_at_budget_or_no_progress |
| 032 | test_recovered_cold_revision_remains_owner_until_close_and_then_hands_off |

| BGP FR | Hàm/nhóm test |
|---|---|
| 001 | test_activate_then_recover_and_validate; test_snapshot_preserves_session_deadline_effective_and_recorded_time |
| 002 | test_config_rejects_invalid_hold; test_replacement_publication_cancels_waiting_candidate_before_old_deadline |
| 003 | test_ipv6_identity_is_valid_but_never_mixed_across_groups; test_revision1_rejects_link_local_and_scoped_peers_without_extra_identity |
| 004 | test_diagnostic_is_supporting_without_reset_or_count; test_snapshot_preserves_session_deadline_effective_and_recorded_time; upstream profile NOT RUN |
| 005 | test_inferred_time_requires_verified_proof; test_partial_input_guard_blocks_activation |
| 006 | test_established_at_or_before_deadline; test_all_down_reasons_keep_hold_and_major_rule_decision |
| 007 | test_runtime_event_precedes_equal_timer; test_timer_with_missing_safe_start_does_not_activate |
| 008 | test_gap_cancels_old_candidate_and_requires_fresh_down; test_gap_never_recovers_active_alert_from_down_or_silence |
| 009 | test_backlog_preserves_activation_then_recovery; test_late_established_resolves_review_and_preserves_ack |
| 010 | test_recurrence_keeps_ack_and_closed_alert_is_immutable |
| 011 | test_shifted_activation_keeps_positive_facts_and_valid_evidence; history incomplete/budget tests |
| 012 | test_review_does_not_erase_fresh_candidate_or_stop_its_timer; test_late_established_can_resolve_review_of_already_recovered_alert |
| 013 | test_snapshot_preserves_session_deadline_effective_and_recorded_time |
| 014 | test_many_downs_timer_roles_and_restore; test_evidence_roles_allow_zero_current_trigger_after_resolution |
| 015 | test_batch_failure_rolls_back_timer_alert_checkpoint_and_cache; test_crash_after_commit_restores_bgp_checkpoint_without_duplicate |
| 016 | test_prune_releases_refs_but_preserves_candidate_and_requests_history; shared scheduling suite; safe default denies BGP eviction |
| 017 | NOT RUN: Cisco raw→parser→event→alert→recovery; source modules external |
| 018 | Documents synchronized in prior implementation; Jira unchanged; external handoff remains |


## Rule load actual results

| Scenario | Input | Actual | Elapsed |
|---|---|---|---|
| Link Flap steady | 1000 groups/900000 transitions, 3600 source seconds | 1000 activated + 1000 recovered; max32 cached observations/group | 301.172s |
| Link Flap burst | 1000 groups/900000 transitions, 3600 source seconds | 1000 activated + 1000 recovered; max32 cached observations/group | 285.030s |
| BGP | 1000 sessions,10 cycles/session,600 source seconds | 10000 qualified episodes +10000 recoveries | 5.163s |

This runs one Link Flap revision/handler and one BGP handler; no assertion of five-revision fan-out throughput. Source time advances offline, without real-time pacing. `rule-load-resources.json`: during-run Windows process sample RSS57,872,384 bytes; peak working set58,601,472 bytes up to that sample, CPU560.47s accumulated at sample. These are one process's observed resources, not a final peak or production sizing recommendation. The bounded observation buffer includes baseline/reorder support and is distinct from an optimized N=5 threshold marker buffer.

Read-only final lab check: `rule-final-lab-check.json`, BGP revision1 enabled=false. Reproduce normalized load with `python tests/performance/rule_handler_load.py`. Test source is synthetic; no raw corpus claim.
