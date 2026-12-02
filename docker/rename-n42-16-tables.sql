-- N42-16: rename only; preserve columns, UUIDs, hypertable, indexes and data.
-- Run explicitly with psql -X -v ON_ERROR_STOP=1 -f this-file.sql.
-- init-db.sql is for a fresh database, not an upgrade of an existing volume.
BEGIN;
DO $rename$
BEGIN
    IF to_regclass('public.events') IS NULL
       AND to_regclass('public.alerts') IS NULL
       AND to_regclass('public.alert_events') IS NOT NULL
       AND to_regclass('public.incidents') IS NOT NULL
       AND to_regclass('public.incident_events') IS NOT NULL THEN
        -- Free the old event table name before reusing it for the join table.
        ALTER TABLE public.alert_events RENAME TO events;
        ALTER TABLE public.incidents RENAME TO alerts;
        ALTER TABLE public.incident_events RENAME TO alert_events;
    ELSIF to_regclass('public.events') IS NOT NULL
       AND to_regclass('public.alerts') IS NOT NULL
       AND to_regclass('public.alert_events') IS NOT NULL
       AND to_regclass('public.incidents') IS NULL
       AND to_regclass('public.incident_events') IS NULL THEN
        RAISE NOTICE 'N42-16 tables already renamed; no changes';
    ELSE
        RAISE EXCEPTION 'Unexpected or mixed N42-16 table names; inspect schema before renaming';
    END IF;
END
$rename$;
COMMIT;
