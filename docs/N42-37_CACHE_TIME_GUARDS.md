# N42-37 — cache admission and inferred source time

This change completes T030 and fixes FIFO eviction/backpressure in the existing
LinkFlap path for T054. The follow-up handler integration completes T054;
see `N42-37_HANDLER_CONTRACT.md` for the current boundary and verification.
It does not complete the generic multi-rule engine or its acceptance suite.

## Cache admission

The worker reserves a cache slot before claiming a new group's event. It no longer
removes the oldest group simply because the cache is full. Cleanup first checks
that retained observations/transitions are outside the hot history horizon.
The PostgreSQL adapter additionally verifies the group's own rule window,
checkpoint generation, 60-second idle period, active alerts, future deadlines,
pending/failed group input, open guards and inflight correlation work.

An approved eviction removes only the RAM entry. Checkpoints, events, evidence,
episode boundaries and lifecycle remain in PostgreSQL. A newer cache generation
or failed database check cancels removal. If no group is safe, the poller logs a
capacity warning, leaves the incoming locator pending and pauses that batch.
Active groups remain hot; a cache entirely occupied by active groups deliberately
applies backpressure and requires sufficient configured capacity.

Cleanup now delegates algorithm eligibility to each bound handler before applying
durable guards. Generic registry publication and the scheduled cleanup loop remain
in the corresponding engine tasks.

## Source-time evidence

The projection now retains the stored `source_metadata`. Parsed source time still
requires the upstream verified-clock decision. The poller passes the actual
coverage snapshot's clock flag instead of a literal `True`.

For inferred time, the correlation adapter requires the following evidence object
from the trusted normalizer in `source_metadata.time_inference`:

```json
{
  "source_timestamp": "Dec 7 00:00:00",
  "added_components": ["year", "timezone"],
  "context_reference": "lab/device-clock-v1",
  "context_verified": true,
  "unique_utc": true,
  "clock_check_passed": true,
  "resolved_event_time": "2026-12-07T00:00:00+00:00"
}
```

`added_components` is a nonempty list of supported inferred components (`year`,
`timezone`). The source timestamp and context reference must be nonblank, the
three verification flags must be actual booleans set to true, and the resolved
UTC instant must match the committed `event_time`. Receiver time is never used
to manufacture this evidence. Missing or conflicting evidence produces
`INVALID_FOR_RULE / UNKNOWN_EVENT_TIME`; the existing durable guard blocks quiet
recovery when relevant. Stored events are not rewritten to retrofit evidence.

The producer must supply this evidence from verified source context before
inferred events are eligible; the example is a synthetic fixture, not evidence
of a Cisco profile already integrated end to end. No storage DDL is changed.

## Validation

Regression tests cover capacity backpressure before claim, hot-history retention,
eviction/cold-load, generation changes, database lookup failure, PostgreSQL active/
pending/failed/inflight/idle/deadline/guard checks, per-revision retention windows,
and inferred evidence valid/missing/conflicting through the actual poller/store.

PostgreSQL tests use disposable databases on the Docker lab and drop them after
each test. The shared application database is not migrated or modified by these
tests.

Validation on 2026-12-08: Python 3.12.16, pytest 9.2.0, Pydantic 2.14.3,
psycopg2-binary 2.9.10 and the PostgreSQL 16/TimescaleDB Docker lab:

```text
pytest -q tests/test_postgres_correlation_integration.py tests/test_cleanup_manager.py
          tests/test_worker_restart.py tests/test_correlation_input.py
          tests/test_sliding_window.py tests/test_rules_config.py --tb=short
189 passed, 2 warnings in 33.22s
black --check: 11 changed Python files unchanged
flake8: passed on all 11 changed Python files
git diff --check: passed
```

The two warnings concern pytest-asyncio options because this focused test
environment did not install that plugin; they are not PostgreSQL skips. This
result covers these six test modules, not the full application or load acceptance.
