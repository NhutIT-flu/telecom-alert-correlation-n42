# N42-37 — atomic batches and per-rule dispositions

Implements specs 002 T057/T047 and specs 001 T029/T022. Final PostgreSQL and
formatting verification is recorded below; other convergence tasks remain open.

## Durable work and transaction boundary

- `app/models/correlation_batch.py` defines work identities, normalized-input
  fingerprints, per-rule guards and batch errors. Receipt contract v2 contains
  exact event ID/received-at locators, candidate IDs, registry definition hashes,
  source cutoff, clock proof, owner and durable attempt count. It stores references
  rather than raw input. Maximum receipt size is 1 MiB and maximum batch size is
  500 events; cache pressure may reduce the batch by whole events.
- `app/workers/correlation_batch.py` freezes the workset before evaluation. Every
  candidate is visited once per attempt. A missing field produces a disposition
  and guard for that candidate while other candidates continue. An event with no
  candidates receives a completed nonmatch with a diagnostic reason.
- `app/store/correlation_batch.py` commits the receipt before evaluation, then
  uses one PostgreSQL transaction for all dispositions, guards, checkpoints,
  alerts, evidence, history, event progress and receipt removal. Individual SQL
  updates remain invisible externally until the transaction commits. A candidate
  failure rolls back the whole evaluation, including earlier events and timers.
- The store checks the actual session advisory lock and checkpoint generation.
  Scope mismatches fail before claim. Cache evaluation uses a separate copy;
  committed cache state is published only after database commit.
- `app/workers/correlation_poller.py` now uses this executor. The earlier
  multi-rule runtime gate has been removed. `app/services/correlation_input.py`
  classifies candidate-specific requirements; `guards` carries rule identity so
  one rule's missing field does not suppress another rule's quiet recovery.

## Retry, recovery and shutdown

Transient failures reuse the frozen receipt and retry at most five times after
the initial attempt, with delays of 0.5/1/2/4/8 seconds. Each attempt starts from
the admitted committed cache. Owner replacement adopts the same workset and
registry definitions rather than selecting candidates from a newer catalog.

After a lost commit response, exact event statuses and durable batch IDs establish
whether the transaction committed before any retry. A dead connection stops the
owner; a restarted owner reconnects, reacquires ownership and reads durable work.
It does not blindly replay an uncertain transaction.

Nontransient errors or exhausted retries persist a failed receipt and diagnostic
context, then stop progress across restart. An identifiable offending event is
marked failed while other rolled-back events stay pending. The administrative
`requeue_failed` boundary requires a trusted authorization callback, actor, reason
and UUID request ID. Repeated requests are idempotent and retain audit evidence.
This change does not expose a public administrative endpoint.

SIGTERM/SIGINT stop new claims. The default grace period is 30 seconds; expiry
rolls back the current evaluation and preserves pending work and receipt for
restart. Runtime status records stopped, preserving a preexisting failed status.
The upstream coverage publisher cannot use the reserved correlation component
and overwrite its receipt or failed barrier.

## Timers and remaining work

Timer evaluation shares the batch cursor. Deadlines strictly before an event
run first; an event at the deadline runs before that timer. Idle polling also
drives quiet timers so an idle or full cache cannot starve recovery. A standalone
timer refuses an inflight workset. Durable timer changes refresh touched cache
entries after commit. Legacy single-rule calls retain their independent atomic
transaction for compatibility.

Current storage application supports the LinkFlap handler family. T058 adds the
shared [lifecycle writer](N42-37_QA_HANDOFF.md#vòng-đời-alert-t058) and an internal
boundary for authorized CLOSE. T059 adds bounded LinkFlap replay and reconciliation.
Incomplete history keeps its guard and pending input. T060 pins an unclosed
alert to its database revision and enforces the activation and handoff boundaries.
T061 validates scoped coverage, receipt, gap and clock proof before writing
results. Metrics, load acceptance (T062), and the Cisco parser corpus remain open.

No DDL migration is added. Checkpoint storage v1 remains readable. Older inflight
receipt versions are rejected explicitly for controlled recovery, rather than
silently converted into a different workset. Opaque rule-version strings are
preserved without aliasing zero-prefixed strings to integers.

## Verification record — 2026-12-08

The integration run used Python 3.12.16, pytest 9.2.0, Pydantic 2.14.3,
psycopg2-binary 2.9.10 and PostgreSQL 16/TimescaleDB in Docker. Tests create
disposable databases; they do not modify the shared application database.

```text
pytest -q tests/test_worker_retry.py tests/test_rule_registry.py tests/test_rule_dispatcher.py tests/test_postgres_correlation_integration.py tests/test_handler_contract.py tests/test_worker_restart.py tests/test_cleanup_manager.py tests/test_correlation_input.py tests/test_sliding_window.py tests/test_rules_config.py --tb=short
273 passed, 2 warnings in 80.58s; no database skips.
python -m black --check --workers 1 app tests tools: 80 files unchanged.
python -m flake8 app tests tools: passed.
python tools/check_sensitive.py .: passed.
python -X utf8 n42-ai-kit/scripts/validate.py: 0 errors, 5 existing documentation warnings.
git diff --check: passed.
```

The two warnings concern existing pytest-asyncio configuration options in a
focused environment without that plugin. These commands used the pinned offline
Python 3.12 environment. Set `N42_TEST_DB_DSN` privately to a local test server
before running pytest; do not log or commit its credentials. Black and flake8 are
invoked as Python modules because Windows Application Control blocks their
executable launchers. The AI-kit validator needs UTF-8 output on Windows.

The integration regression covers 100 events/five rules (500 dispositions),
candidate rollback, restart with a new owner and newer registry, lost commit
response, cache-publication crash, bounded retries, authorized/idempotent requeue,
shutdown rollback, owner-lock loss, per-rule guard isolation, timer rollback,
opaque versions and cache pressure. The final run also includes scope rejection,
stop-before-claim and the no-candidate diagnostic assertion.

An earlier attempt was blocked when automatic approval review exhausted its usage
limit. The final rerun above was authorized and completed successfully. Local
checks do not establish GitHub CI success, throughput SLA or full-spec completion.
The code is reviewed through [PR #35](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/35);
merging is outside the user's authorization.

## Bounded claim reads — 2026-12-09

Claim now locks the full workset (at most 500 exact event locators) with a
single ordered join, validates every pending status and projection hash,
then saves the durable receipt in that same transaction. A missing,
duplicate or changed input rejects the whole claim. Evaluation continues
to read, lock and validate each event against the frozen hash; no event
payload from preparation or claim is reused as evaluation authority.

The timer reads its scope failed barrier alongside the locked runtime
receipt, preserving the existing ownership checks and deadline ordering.
PostgreSQL regressions verify receipt rollback and event row locks using
a second connection, including release only after receipt commit. Pilot
results and current acceptance limits are recorded in the performance README.
