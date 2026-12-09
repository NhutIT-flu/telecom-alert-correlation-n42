# N42-37 — registry and dispatcher boundary (002 T055)

## Implemented

- `app/services/rule_registry.py` validates the complete database snapshot before
  exposing it to a worker. Factories and schemas are registered by trusted code;
  configuration cannot choose a Python import, SQL expression or executable path.
- Snapshot definitions are canonical JSON strings. Accessors return independent
  copies; subscriptions, grouping and revision metadata are immutable. Content
  fingerprints reject reuse of a rule/version or revision ID with changed content.
  First activation cannot disappear/change within the compiler's tracked history.
- A failed load preserves the previous snapshot and fingerprint state. Duplicate
  identical rows deduplicate; conflicting IDs or multiple enabled revisions of a
  logical rule fail. Unsupported subscriptions/grouping, invalid parameter types,
  bounds, missing recovery and missing referenced revisions also fail.
- Disabled unpublished drafts remain review-only and never become candidates.
  Disabled published revisions required by checkpoint, receipt or an unclosed alert
  remain available for continuation and restore.
- `app/services/rule_dispatcher.py` selects by normalized event type and scope.
  Each logical rule selects the current unclosed owner when supplied, otherwise
  its enabled revision. An owned disabled revision cannot create a fresh group.
  Trigger/recovery selection does not filter by vendor or trigger-only raw fields.
- `dispatch()` visits every candidate once with an isolated event copy. Visitors
  must stage facts rather than commit per rule. Execution errors propagate to the
  caller for atomic rollback; missing field dispositions belong to the input layer.

## Runtime integration and remaining boundary

The PostgreSQL adapter reads `rules` and the revisions referenced by durable
checkpoints, unclosed alerts and inflight receipts. No YAML fallback is read.
The draft YAML catalog, loader and fixtures have been removed. FastAPI startup
does not populate `application.state.rule_configuration`. Rule definitions are
validated against the database revision schema and registered handler metadata.
The owner process pins its validated snapshot; configuration changes require a
controlled restart, not automatic hot reload. Database DDL already rejects changes
to immutable rule content. This change does not add a public rule editing API or
an operator publication workflow.

The poller now uses the registry/dispatcher for its existing LinkFlap path. Owner
lookup reads the current DB alert, including recovered alerts absent from cache.
A retired owner continues under its revision, while a fresh group selects the
enabled revision. Full activation boundaries, migration and revision recovery
remain in T060.

The subsequent T057/T029 implementation replaces the earlier single-rule gate
with a durable receipt and a transaction covering every candidate in the batch.
Events with no candidates receive a completed nonmatch. Per-candidate missing
fields no longer prevent unrelated candidates from being considered. See
[atomic batches](N42-37_ATOMIC_BATCH.md) for the transaction boundary, retry and
recovery behavior, final verification evidence and remaining convergence work.

## Verification

Fixtures are synthetic. Registry tests include more than 20 invalid definition
cases and envelope/immutability checks. Dispatcher tests cover 100 events and
five rules (500 unique visits), isolated copies, missing input continuation,
recovery and retired owner selection, scope isolation, multiple subscriptions,
trusted registration of a synthetic second handler and propagated failures.

PostgreSQL tests additionally verify the immutable rule trigger, pinned DB-sourced
snapshots, missing receipt revisions, retired/fresh group selection and the
multi-rule runtime. The earlier gate test has been replaced by an atomic-executor
test that requires checkpoints for both candidate rules.
Lab tests create disposable databases and do not modify the shared application DB.

The results below record the registry/dispatcher stage before the batch follow-up.
They do not certify the latest batch changes or whole-engine load acceptance.

Final verification on 2026-12-08: Python 3.12.16, pytest 9.2.0, Pydantic 2.14.3,
psycopg2-binary 2.9.10, PostgreSQL 16/TimescaleDB Docker lab.

```text
pytest -q tests/test_rule_registry.py tests/test_rule_dispatcher.py tests/test_postgres_correlation_integration.py tests/test_handler_contract.py tests/test_worker_restart.py tests/test_cleanup_manager.py tests/test_correlation_input.py tests/test_sliding_window.py tests/test_rules_config.py --tb=short
256 passed, 2 warnings in 37.40s
black --check: 7 affected files unchanged
flake8: passed for the 7 affected Python files
git diff --check: passed
```

The two warnings are existing pytest-asyncio configuration options in this focused
environment without the plugin. PostgreSQL tests executed without database skips.
