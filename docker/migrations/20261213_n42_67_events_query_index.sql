-- N42-67: Partial expression index on public.events for default live-scope pagination
-- Matches ORDER BY COALESCE(event_time, received_at) DESC, received_at DESC, id DESC
-- and keyset cursor comparison without full-chunk Sort.
BEGIN;

CREATE INDEX IF NOT EXISTS idx_events_live_effective_ts_v2
    ON public.events (COALESCE(event_time, received_at) DESC, received_at DESC, id DESC)
    WHERE correlation_scope = 'live';

CREATE INDEX IF NOT EXISTS idx_events_live_hostname_effective_ts_v2
    ON public.events (hostname, COALESCE(event_time, received_at) DESC, received_at DESC, id DESC)
    WHERE correlation_scope = 'live';

COMMIT;

