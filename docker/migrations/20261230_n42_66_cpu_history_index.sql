-- Additive online index for N42-66 history reconstruction.
-- Run outside a transaction (psql -v ON_ERROR_STOP=1 -f ...).
CREATE INDEX IF NOT EXISTS idx_events_cpu_history_v1
 ON public.events(correlation_scope,device_id,(attributes->>'component_id'),
                  (attributes->>'sensor_id'),event_time,received_at,id)
 WITH (timescaledb.transaction_per_chunk)
 WHERE event_type='cpu_temperature_observation' AND correlation_status='processed';
