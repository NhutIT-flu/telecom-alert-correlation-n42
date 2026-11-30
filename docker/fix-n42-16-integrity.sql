-- N42-16: upgrade an existing schema AFTER rename-n42-16-tables.sql.
-- Stop writers and take a backup; run with psql -X -v ON_ERROR_STOP=1 -f this-file.sql.
-- Existing orphan links cause failure and rollback; never delete evidence automatically.
BEGIN;
ALTER TABLE public.events ALTER COLUMN facility DROP NOT NULL;
ALTER TABLE public.events ALTER COLUMN severity DROP NOT NULL;
DO $integrity$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.alert_events'::regclass
          AND conname = 'fk_alert_events_event'
    ) THEN
        ALTER TABLE public.alert_events
            ADD CONSTRAINT fk_alert_events_event FOREIGN KEY (alert_id, event_timestamp)
            REFERENCES public.events (id, event_timestamp) ON DELETE RESTRICT;
    END IF;
END
$integrity$;
COMMIT;
