# N42-65 split status — 2026-12-11

- N42-65 checkout: `C:\Users\ayemq\.codex\worktrees\n42-65-bgp-peer-down\telecom-alert-correlation-n42`; branch `feature/N42-65-bgp-peer-down`.
- N42-38 checkout: `C:\Projects\vnpt\telecom-alert-correlation-n42`; branch `feature/N42-38-db-rule-revision-reload`.
- Both checkouts retain base HEAD `f0ddba80cb0c5363ce1a8ba3c6a2ceeb2d888b3c`. N42-65 depends on the existing N42-38 baseline; no commit, push, stash or index update was performed.
- Backup: `C:\Projects\vnpt\tmp\n42-65-split-6744e10571` (106 original changed/untracked files, binary patches and original index).

## Scope and preserved work

BGP handler, history, runtime, batch worker/writer/lifecycle adapters, bootstrap implementation, feature tests and handover docs live in N42-65. Mixed performance commands were partitioned by rule. N42-38 retains Link Flap resource work, the generic CLOSE review guard and LF eviction guard fix.

Shared SQL/default config, evidence-role migration and generic test-fixture fixes are copied to N42-65 and retained unchanged in N42-38 because other uncommitted bootstrap/event-count work depends on them. N42-65 excludes the unrelated event-count migration/database implementation. Existing N42-CICD, normalization document, deleted storage spec and staged N42-64 report are preserved in N42-38. See `split-classification.json` for every path.

All original files outside the explicit partition match their backup hashes (including absence of the deleted file); original index entries and staged binary patch match exactly. Both HEADs are unchanged.

## Fresh verification after separation

- N42-65: 189 passed, 0 skipped/failures/errors; BGP core/history/runtime/completeness, PostgreSQL, bootstrap, writer, registry/startup, retry, N42-38 regression and BGP load tests.
- N42-38: 154 passed, 0 skipped/failures/errors; reload, registry/startup, writer, handler contract, Link Flap resource/isolation/history/load, database bootstrap and PostgreSQL integration.
- Resource smoke: BGP 2 groups × 16 reports; Link Flap 2 groups × 256 transitions, both passed using disposable databases. A preliminary LF run with 16 transitions did not reach the prune horizon; rerun with 256 passed.
- `git diff --check` passes in both checkouts. Two existing dependency deprecation warnings per pytest run.
- Read-only lab check: `bgp_peer_down` version 1 remains `enabled=false`; default SQL is also false. No lab mutation was performed.

Pre-existing resource evidence in this folder describes the combined pre-split checkout and is archived unchanged. Its prior 524-test results are not a fresh verification of either split checkout. Full-scale resource workloads were not repeated during this separation; current scoped JUnit and smoke JSON files are explicitly prefixed `split-`.
