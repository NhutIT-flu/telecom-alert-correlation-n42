# Database contract implementation (2026-11-30)

Source: `../specs/external-interfaces/storage.md` and feature 001/002 contracts in the workspace. The repo's approved N42-16 baseline retains `events.id UUID` and composite locator `(id,event_timestamp)`. This implementation preserves that decision; the draft BIGINT-only event ID in feature 001 is not applied.

## Migrations

Run on a lab database initialized with N42-16, in order:

```sh
psql -X -v ON_ERROR_STOP=1 -d n42 -f docker/migrations/20261130_n42_33_incident_evidence.sql
psql -X -v ON_ERROR_STOP=1 -d n42 -f docker/migrations/20261130_n42_storage_contract.sql
psql -X -v ON_ERROR_STOP=1 -d n42 -f docker/migrations/20261130_n42_33_verify.sql
psql -X -v ON_ERROR_STOP=1 -d n42 -f docker/migrations/20261130_n42_storage_verify.sql
```

Fresh Docker Compose volumes run both schema migrations from `init-db.sql`. Existing volumes do not rerun Docker entrypoint initialization and must use the commands above after backup. Each schema migration is transactional and repeatable on the expected baseline; failed constraints stop the migration instead of silently deleting data.

## Coverage and remaining integration

The nine logical tables are defined: `raw_syslogs`, `devices`, `events`, `rules`, `alerts`, `alert_events`, `alert_state_history`, `rule_group_states`, and `pipeline_runtime_status`. The raw table uses the composite nullable locator `(event_id,event_timestamp)` because TimescaleDB cannot provide a unique FK target on `events.id` alone. One creator raw per event is enforced with a partial unique index; retries may link as `reused`. The event projection, rule revision, evidence effectiveness, checkpoint and runtime receipt storage have columns and basic constraints.

The existing `events` table still has `raw_payload` and a non-null `event_timestamp` partition locator for N42-16 compatibility. New `event_time` is nullable source time; `event_timestamp` must not be treated as trusted source time when `time_status='unknown'`. Legacy rows have NULL `normalization_status`/`time_status` until explicitly reconciled; worker selection requires a non-null eligible status. No automatic retention/compression is enabled. The rule publisher, parser, repository transaction API, worker, lifecycle API, immutable rule enforcement, history mutation rules and integration tests remain implementation work for their respective modules. The migration alone does not prove atomic producer/worker behavior.

Before applying to a shared database, BE2 and BE3 need to confirm the UUID locator adaptation, legacy backfill, raw duplication removal plan, delete/retention policy, and rule revision publication contract. The isolated lab run on 01/12/2026 is recorded in [N42-33 evidence](evidence/N42-33/lab-20261201/README.md).
