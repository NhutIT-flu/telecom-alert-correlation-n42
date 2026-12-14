-- N42-67: Stored generated effective_ts column + partial indexes on public.events
-- Gives PostgreSQL/TimescaleDB native column statistics so default pagination
-- uses MergeAppend -> Limit (reading ~51 rows) instead of Append -> Sort (all rows).
BEGIN;

ALTER TABLE public.events
    ADD COLUMN IF NOT EXISTS effective_ts TIMESTAMPTZ
    GENERATED ALWAYS AS (COALESCE(event_time, received_at)) STORED;

CREATE INDEX IF NOT EXISTS idx_events_live_effective_ts_v2
    ON public.events (effective_ts DESC, received_at DESC, id DESC)
    WHERE correlation_scope = 'live';

CREATE INDEX IF NOT EXISTS idx_events_live_hostname_effective_ts_v2
    ON public.events (hostname, effective_ts DESC, received_at DESC, id DESC)
    WHERE correlation_scope = 'live';

COMMIT;
