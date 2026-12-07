# N42-37 LinkFlap recovery timer

Run one timer process per database. It uses advisory lock `(42, 38)` and polls for
due LinkFlap checkpoints. The correlation event worker uses `(42, 37)`.

```powershell
$env:N42_DATABASE_DSN = '<PostgreSQL DSN>'
$env:N42_COVERAGE_COMPONENT = '<component publishing verified coverage>'
$env:N42_CORRELATION_SCOPE = 'live'
python -m app.workers.recovery_timer
```

The configured component must write a row to `pipeline_runtime_status` for the
same scope. `coverage_started_at` and a heartbeat no older than 10 seconds are
required. `details` must contain `safe_received_through` (UTC ISO timestamp),
`backlog_at_or_before_cutoff: false`, `unresolved_gap: false`,
`clock_verified: true`, and nonnegative integer `clock_margin_ms`. Missing or
stale evidence blocks recovery. The source cutoff retains the shared three
second reorder delay before applying the clock margin.

Set `N42_RECOVERY_POLL_SECONDS` to change the default one second polling interval.
The coverage publisher is a separate dependency; the timer does not manufacture
its own safety evidence. Recovery and its history row commit together. Restarting
the timer reads the durable alert and checkpoint state and does not repeat a
completed recovery.
