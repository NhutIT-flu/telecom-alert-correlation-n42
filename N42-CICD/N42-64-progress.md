# SDD ledger — plan: N42-CICD/N42-64-implementation-plan.md

Approval: user approved the proposed design and implementation on this branch.
Baseline: c91da0feb5b513a3ef604cb6fadb6aaa060aa865. No commit/push authorization at implementation start.
Execution: executing-plans and test-driven-development; PowerShell ledger instead of bash bookkeeping scripts on this Windows host. Preserve this record because changes remain uncommitted.
Pre-flight: Task 1 projection feeds Task 3 handler and Task 4 classifier; VLAN is an integer in fields, string only inside GroupIdentity. Task 2 preserves parser fields for Task 1 partial MAC mapping. Task 4 must dispatch GroupIdentity by handler key, not assume BGP. Task 5 uses the same versioned definition as Tasks 1/3/4.
Ruling: use the approved review plan as implementation authority, without claiming independent BE1/BE2/QA sign-off. Keep rule disabled; external acceptance remains separate.

Task 1: complete — definition, immutable network-domain snapshot and pipeline projection; initial new-module collection failures observed, then 22 tests passed with existing normalization mapping.
Task 2: complete — MAC omission/invalid token preserves IP/VLAN; ambiguous duplicate-address clauses do not expose a key. Five original failing cases and one review reproducer were corrected; parser/corpus focused suite passed 78 tests.
Task 3: complete — pure handler, source-time window and quiet recovery, deterministic history; 31 tests passed with handler contract at initial gate. Cache is bounded and overflow becomes an explicit incomplete result.
Task 4: complete — handler-key checkpoint dispatch, group/revision ownership, atomic lifecycle/evidence/checkpoint, timers, guards and history. Database tests cover retry/restart, rollback, commit reply loss, late correction, gap, ACK/CLOSE and VLAN isolation. Initial 3 DB adapter failures were corrected. Expanded focused DB suite passed 15 tests.
Task 5: complete — disabled seed (idempotent/conflict checked), raw-first parser-to-alert integration, two labeled replay scopes. Final regression: 385 passed, 2 dependency deprecation warnings, no skips, 228.99 seconds. Supplemental ingest/replay run: 2 passed, 2.24 seconds. Black --check 25 files, Flake8 and git diff --check passed. Logs are N42-64-final-tests.log and N42-64-replay-tests.log. QA acceptance and activation remain separate.

Final review: independent read-only reviewer /root/review_n42_64 found five important correctness issues. Each now has a failing reproducer observed before its fix: effective quiet frontier after gap; valid report after gap deadlock; UUID-only evidence selection during replay; stale summary after replay; ambiguous concatenated DUPADDR clauses. The focused tests passed after fixes. No deferred minor findings were reported.
Ruling: after a coverage gap, quiet starts at max(last report, safe_since); accept a new positive report into the conservative active episode when an intervening quiet interval is unproven. This avoids false recovery and a permanently deferred valid report; a missing/invalid-data guard still requires explicit resolution.
Ruling: late-report admission is limited to 300 seconds behind the latest report for the approved profile, but reconstruct the current episode from its persisted start (bounded to fewer than 20,000 DB observations). A short lookback alone cannot prove the beginning of a long active episode. If history/budget/proof is unavailable, persist a blocked diagnostic rather than invent a result. Operational cost: affected groups can require controlled replay/review.

Final status: ready for user review, uncommitted and unpushed. No Jira/Confluence updates and no shared-DB migration/activation. Existing admin branch changes remain untouched. Retain this ledger and artifacts because there is no commit authorizing their removal.

Publication authorization: user explicitly requested pushing feature/N42-64-ip-conflict-rule, without creating a PR. Package implementation, disabled seed and validation artifacts in one commit; preserve the implementation record above as historical evidence. No rule activation or Jira/Confluence changes are authorized by this request.
