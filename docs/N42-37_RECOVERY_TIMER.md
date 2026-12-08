# N42-37 LinkFlap recovery timer

Run one correlation poller and one timer process per database. The poller uses
advisory lock `(42, 37)` and selects finalized pending events in source-time
order from the enabled PostgreSQL rule revision. The timer uses `(42, 38)` and
polls for due LinkFlap checkpoints.
Before an event at source time `t`, the poller applies eligible quiet deadlines
strictly earlier than `t`. Pending events at a deadline block the timer until
those events are handled, including when `received_at` is later than the source
cutoff. A recovered episode keeps the final prior state as its baseline, so the
first opposite state after the boundary counts as a new transition.

```powershell
$env:N42_DATABASE_DSN = '<PostgreSQL DSN>'
$env:N42_COVERAGE_COMPONENT = '<component publishing verified coverage>'
$env:N42_CORRELATION_SCOPE = 'live'
python -m app.workers.recovery_timer
```

Start the event poller with the same database, scope and coverage component:

```powershell
python -m app.workers.correlation_poller
```

The LinkFlap revision must be enabled and activated in `rules` with a valid
definition. The checked-in `rules.yaml` remains disabled until that publication
step is approved. This worker revision accepts `quiet_seconds=60`; other values
fail at startup of a polling cycle instead of silently using the wrong deadline.
The default event batch is 500 and idle polling interval is 200 ms.

If a late event needs history or alert reconciliation, the poller records
`correlation_details.rebuild.status=BLOCKED_REBUILD` and a group-scoped
`BLOCKED_FOR_QUIET` guard, leaves that event pending, and continues other groups.
An event still marked incomplete after bounded T059 replay stays outside
ordinary polling. A later rebuild needs the missing proof and an audit trail.

`PostgresCoveragePublisher.publish(CoverageProof(...), now_utc=...)` writes the
coverage row. The upstream ingress/normalization worker must supply an attested
`safe_received_through`, `safe_since`, `ingress_drained`, `unresolved_gap`, clock verification,
and clock margin. The publisher checks raw ingestion and normalization backlog in the
database before marking the coverage safe. Correlation-pending events remain
eligible for polling; the recovery timer checks them per group. It cannot infer that an in-memory
receiver queue is empty; the upstream worker must prove that fact. Do not call
the publisher with `ingress_drained=True` merely because a database query is empty.
The timer also waits while a correlation receipt is in flight, so it cannot
resolve a quiet group between an event claim and its result or guard commit.

The configured component must write a row to `pipeline_runtime_status` for the
same scope. `coverage_started_at` and a heartbeat no older than 3 seconds are
required by default. `details` must contain `safe_received_through` (UTC ISO timestamp),
`backlog_at_or_before_cutoff: false`, `unresolved_gap: false`,
`clock_verified: true`, a nonnegative integer `clock_margin_ms`, and a start
`safe_since` for the continuous interval. Missing or stale evidence blocks the
worker. For an upstream `details.inflight` receipt, all locators in
`event_locators` must identify an event and give a UTC `received_at` strictly
after the receive cutoff to permit progress. An unknown receipt shape holds
coverage. The publisher preserves receipts and retains the last certified
`safe_received_through` while blocked.

The publisher persists `gap_epoch` and the last explicit observation loss. It
will not resume from an old `safe_since` after a reported gap or loss of clock
verification. Quiet recovery uses the new safe start. LinkFlap starts counting
from the first observation in the new epoch. A batch or standalone timer locks
the upstream row and checks the same proof before changing state. If the row
changed, work remains pending and that pause consumes no handler retry.

With a gap from second 30 to second 100 and a 60-second quiet period, the earliest
recovery effective time is 160. With zero verified clock margin, the source
cutoff reaches that point at wall time 163 because of the shared reorder delay.

Set `N42_RECOVERY_POLL_SECONDS` to change the default one second polling interval.
The deployed upstream proof producer remains a separate dependency. Recovery and its
history row commit together with the epoch, safe start and source cutoff. Restarting
the timer reads the durable alert and checkpoint state and does not repeat a
completed recovery.
