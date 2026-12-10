# N42-37 — handler contract and LinkFlap integration

Implements convergence T056 and completes the handler-policy integration of T054
from specs 002. This document records the handler-boundary stage. Subsequent
registry/dispatcher work is described in `N42-37_RULE_REGISTRY_DISPATCHER.md` and
batch work in [atomic batches](N42-37_ATOMIC_BATCH.md), including final verification.
Revision activation/migration and the history provider remain open.

## Code boundaries

- `app/services/handler_contract.py`: frozen metadata, context, history facts,
  history requests, result/prune/eviction types, five-operation protocol, safe
  defaults and validation before application. Metadata comes from trusted code,
  never an import path in YAML.
- `app/models/correlation_state.py`: immutable checkpoint envelope and storage-v1
  restore codec. Invalid payloads/schema versions raise; they do not initialize
  empty state. The previous `app.workers.correlation.Checkpoint` import remains
  available for compatibility.
- `app/handlers/link_flap.py`: immutable configuration and pure `initialize`,
  `on_event`, `on_time`, `prune`, `can_evict`. A handler instance has no per-interface
  mutable state. Configuration cannot change within the worker's same revision.
- `app/workers/correlation.py`: owns generation, claim, safe cache admission and
  commit. It passes an isolated deep event copy and immutable checkpoint/context
  to the handler, validates facts, then increments the engine generation only
  when preparing its transaction. Both normal evaluation and supported local
  replay use the handler.
- `app/store/postgres_correlation.py`: retains transaction/lifecycle writes. It
  gets a tentative deadline with timer conclusions disabled, checks pending input
  and durable guards, then permits `on_time` to propose recovery. The history
  record includes real observation locators supplied by the handler.
- `app/services/cleanup_manager.py`: generic over identity/versioned cache entry;
  asks the handler's algorithm policy and the durable engine guard separately.
  It has no interface-window assumptions. A changed generation or failed check
  cancels removal, and cold-load still uses the unchanged durable checkpoint.

## Safety and compatibility

Only READY results may reach application. NEEDS_HISTORY carries an immutable
request and no state/decision to commit; INCOMPLETE likewise cannot publish a
candidate. The existing deferred-rebuild path keeps a durable guard until the
history/reconciliation work in T059 is implemented. The new history context is a
typed boundary, not a claim that its database provider is complete.

Validation rejects wrong outcome/decision, missing evidence, evidence outside
the group or after a decision, altered checkpoint generation, invalid UTC/schema
and oversized serialized state. Optional operations default to NONE, retaining
state and denying eviction. Prune cannot carry a lifecycle decision.

No DDL change is required. The existing Storage v1 state payload and episode
baseline behavior are preserved. The reactivation fixture now uses five
transitions for both episodes under the same revision; the previous fixture
changed its threshold from one to five under one version.

The scheduled cleanup loop and bounded external-history reconciliation remain
separate convergence tasks. The registry/dispatcher was implemented subsequently.
Timer recovery does not ACK or CLOSE, and an active group remains protected by
durable engine guards.

## Verification

Tests cover five operations, metadata/config/state versions, serialization,
copy-on-write input isolation, independent group identity, supported outcomes,
timer/gap/repeated recovery, immutable history fields, restore errors, unpublished
local replay and generic handler-specific eviction policy. PostgreSQL regression
also covers transaction rollback, deadline ordering, episode baselines, recovery
evidence and cache admission guards.

Final validation on 2026-12-08, Python 3.12.16 / PostgreSQL 16 TimescaleDB lab:

```text
pytest -q tests/test_handler_contract.py tests/test_cleanup_manager.py
          tests/test_worker_restart.py tests/test_postgres_correlation_integration.py
          tests/test_correlation_input.py tests/test_sliding_window.py tests/test_rules_config.py
208 passed, 2 warnings in 34.61s
flake8: passed for the handler and affected Python files
```

The focused environment does not install pytest-asyncio, so two existing pytest
configuration-option warnings are emitted. PostgreSQL tests ran rather than
being skipped. This is not a claim of full application or load acceptance.
