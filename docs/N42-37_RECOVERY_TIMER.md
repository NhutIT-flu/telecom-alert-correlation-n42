# N42-37 LinkFlap recovery timer

Run one correlation poller and one timer process per database. The poller uses
advisory lock `(42, 37)` and selects finalized pending events in source-time
order from the enabled PostgreSQL rule revision. The timer uses `(42, 38)` and
polls for due LinkFlap checkpoints.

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

`PostgresCoveragePublisher.publish(CoverageProof(...), now_utc=...)` writes the
coverage row. The upstream ingress/normalization worker must supply an attested
`safe_received_through`, `safe_since`, `ingress_drained`, `unresolved_gap`, clock verification,
and clock margin. The publisher checks raw ingestion and normalization backlog in the
database before marking the coverage safe. Correlation-pending events remain
eligible for polling; the recovery timer checks them per group. It cannot infer that an in-memory
receiver queue is empty; the upstream worker must prove that fact. Do not call
the publisher with `ingress_drained=True` merely because a database query is empty.

The configured component must write a row to `pipeline_runtime_status` for the
same scope. `coverage_started_at` and a heartbeat no older than 10 seconds are
required. `details` must contain `safe_received_through` (UTC ISO timestamp),
`backlog_at_or_before_cutoff: false`, `unresolved_gap: false`,
`clock_verified: true`, and nonnegative integer `clock_margin_ms`. Missing or
stale evidence blocks recovery. `safe_since` must be the start of the current
continuous safe interval; after an unresolved gap it must move to the new safe
interval, so quiet recovery waits a full 60 seconds again. The source cutoff retains the shared three
second reorder delay before applying the clock margin.

Set `N42_RECOVERY_POLL_SECONDS` to change the default one second polling interval.
The upstream proof producer is a separate dependency; the timer does not manufacture
its own safety evidence. Recovery and its history row commit together. Restarting
the timer reads the durable alert and checkpoint state and does not repeat a
completed recovery.
