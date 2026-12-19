BEGIN;
CREATE TABLE IF NOT EXISTS public.event_stream_counter (
  correlation_scope public.n42_correlation_scope PRIMARY KEY,
  last_sequence BIGINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS public.event_stream_outbox (
  publish_sequence BIGINT PRIMARY KEY,
  event_id UUID NOT NULL,
  event_received_at TIMESTAMPTZ NOT NULL,
  correlation_scope public.n42_correlation_scope NOT NULL,
  recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  UNIQUE(event_id, event_received_at, correlation_scope),
  FOREIGN KEY(event_id, event_received_at, correlation_scope)
    REFERENCES public.events(id, received_at, correlation_scope)
);
CREATE INDEX IF NOT EXISTS event_stream_outbox_scope_recorded_idx
  ON public.event_stream_outbox(correlation_scope, recorded_at);
INSERT INTO public.event_stream_counter(correlation_scope, last_sequence)
SELECT 'live', COALESCE(max(publish_sequence), 0) FROM public.event_stream_outbox
ON CONFLICT(correlation_scope) DO UPDATE SET
  last_sequence = GREATEST(public.event_stream_counter.last_sequence, EXCLUDED.last_sequence);
COMMIT;
