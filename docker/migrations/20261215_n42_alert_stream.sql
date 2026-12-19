BEGIN;

CREATE TABLE IF NOT EXISTS public.alert_stream_counter (
  correlation_scope public.n42_correlation_scope PRIMARY KEY,
  last_sequence BIGINT NOT NULL DEFAULT 0,
  enabled BOOLEAN NOT NULL DEFAULT false,
  enabled_until TIMESTAMPTZ,
  owner_token TEXT
);
ALTER TABLE public.alert_stream_counter
  ADD COLUMN IF NOT EXISTS enabled BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE public.alert_stream_counter
  ADD COLUMN IF NOT EXISTS enabled_until TIMESTAMPTZ;
ALTER TABLE public.alert_stream_counter
  ADD COLUMN IF NOT EXISTS owner_token TEXT;
CREATE TABLE IF NOT EXISTS public.alert_stream_outbox (
  publish_sequence BIGINT PRIMARY KEY,
  alert_id UUID NOT NULL,
  state_version BIGINT NOT NULL,
  correlation_scope public.n42_correlation_scope NOT NULL,
  payload JSONB NOT NULL CHECK(jsonb_typeof(payload)='object'),
  recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  UNIQUE(alert_id, state_version),
  FOREIGN KEY(alert_id, state_version)
    REFERENCES public.alert_state_history(alert_id, state_version)
);
CREATE INDEX IF NOT EXISTS alert_stream_outbox_scope_recorded_idx
  ON public.alert_stream_outbox(correlation_scope, recorded_at);
CREATE INDEX IF NOT EXISTS alert_stream_outbox_host_seq_idx
  ON public.alert_stream_outbox(correlation_scope, (payload->>'hostname'), publish_sequence);
CREATE INDEX IF NOT EXISTS alert_stream_outbox_rule_seq_idx
  ON public.alert_stream_outbox(correlation_scope, (payload->>'rule_key'), publish_sequence);
INSERT INTO public.alert_stream_counter(correlation_scope, last_sequence, enabled)
SELECT 'live', COALESCE(max(publish_sequence), 0), false FROM public.alert_stream_outbox
ON CONFLICT(correlation_scope) DO UPDATE SET
  last_sequence = GREATEST(public.alert_stream_counter.last_sequence, EXCLUDED.last_sequence);

CREATE OR REPLACE FUNCTION public.n42_publish_alert_stream() RETURNS trigger
LANGUAGE plpgsql AS $fn$
DECLARE
  next_sequence BIGINT;
  alert_payload JSONB;
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM public.alert_stream_counter
    WHERE correlation_scope = 'live'
      AND enabled = true
      AND (enabled_until IS NULL OR enabled_until > clock_timestamp())
  ) THEN
    RETURN NEW;
  END IF;
  SELECT jsonb_build_object(
    'id', a.id, 'incident_name', a.incident_name, 'rule_key', a.rule_key,
    'rule_version', a.rule_version, 'group_values', a.group_values,
    'hostname', a.hostname, 'severity', a.severity,
    'signal_status', a.signal_status, 'workflow_status', a.workflow_status,
    'state_version', a.state_version, 'first_seen', a.first_seen,
    'last_seen', a.last_seen, 'event_count', a.event_count,
    'summary', a.summary, 'evidence_review_required', a.evidence_review_required,
    'created_at', a.created_at, 'updated_at', a.updated_at
  ) INTO alert_payload
  FROM public.alerts a WHERE a.id = NEW.alert_id AND a.correlation_scope = 'live';
  IF alert_payload IS NULL THEN
    RETURN NEW;
  END IF;
  UPDATE public.alert_stream_counter
  SET last_sequence = last_sequence + 1
  WHERE correlation_scope = 'live'
    AND enabled = true
    AND (enabled_until IS NULL OR enabled_until > clock_timestamp())
  RETURNING last_sequence INTO next_sequence;
  IF next_sequence IS NULL THEN
    RETURN NEW;
  END IF;
  INSERT INTO public.alert_stream_outbox
    (publish_sequence, alert_id, state_version, correlation_scope, payload)
  VALUES (next_sequence, NEW.alert_id, NEW.state_version, 'live', alert_payload);
  RETURN NEW;
END $fn$;

DROP TRIGGER IF EXISTS trg_alert_stream_publish ON public.alert_state_history;
CREATE TRIGGER trg_alert_stream_publish AFTER INSERT ON public.alert_state_history
  FOR EACH ROW EXECUTE FUNCTION public.n42_publish_alert_stream();

COMMIT;
