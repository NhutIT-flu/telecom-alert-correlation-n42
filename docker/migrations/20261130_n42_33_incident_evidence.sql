-- N42-33: versioned incident/evidence schema on the approved N42-16 UUID locator.
-- Apply after init-db.sql (and N42-16 rename/integrity scripts on upgraded DBs).
-- psql -X -v ON_ERROR_STOP=1 -d n42 -f docker/migrations/20261130_n42_33_incident_evidence.sql
BEGIN;

-- M5 owns rule publication. This table stores the revision identity needed by
-- incident evidence; publishing/validation of rule parameters is outside N42-33.
CREATE TABLE IF NOT EXISTS public.rules (
    id UUID NOT NULL DEFAULT gen_random_uuid(),
    rule_key VARCHAR(100) NOT NULL,
    version VARCHAR(100) NOT NULL,
    name VARCHAR(255) NOT NULL,
    handler_key VARCHAR(100) NOT NULL DEFAULT 'unassigned',
    handler_revision VARCHAR(100) NOT NULL DEFAULT 'unassigned',
    alert_severity SMALLINT CHECK (alert_severity BETWEEN 0 AND 7),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    definition JSONB NOT NULL,
    activated_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT pk_rules PRIMARY KEY (id),
    CONSTRAINT uq_rules_key_version UNIQUE (rule_key, version),
    CONSTRAINT ck_rules_definition_object
        CHECK (jsonb_typeof(definition) = 'object')
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_rules_one_enabled_revision
    ON public.rules (rule_key) WHERE enabled;

-- A rule revision is part of an incident's immutable provenance. Existing rows
-- predate revision tracking and remain explicitly unknown until reconciled.
ALTER TABLE public.alerts
    ADD COLUMN IF NOT EXISTS rule_version VARCHAR(100),
    ADD COLUMN IF NOT EXISTS evidence_review_required BOOLEAN NOT NULL DEFAULT FALSE;

DO $constraint$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.alerts'::regclass
          AND conname = 'fk_alerts_rule_revision'
    ) THEN
        ALTER TABLE public.alerts
            ADD CONSTRAINT fk_alerts_rule_revision
            FOREIGN KEY (rule_key, rule_version)
            REFERENCES public.rules (rule_key, version)
            ON UPDATE RESTRICT ON DELETE RESTRICT;
    END IF;
END
$constraint$;

-- The composite FK is mandatory: events.id alone is not unique on the hypertable.
-- A link belongs to exactly one event locator and cannot be duplicated per incident.
-- N42-16 currently defines ON DELETE CASCADE for incident deletion. This
-- migration retains that approved behavior; lifecycle must not delete an
-- incident whose evidence must remain available.

ALTER TABLE public.alert_events
    ADD COLUMN IF NOT EXISTS evidence_active BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS invalidated_at TIMESTAMPTZ;
DO $constraint$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.alert_events'::regclass
          AND conname = 'ck_alert_events_effective_time'
    ) THEN
        ALTER TABLE public.alert_events
            ADD CONSTRAINT ck_alert_events_effective_time
            CHECK ((evidence_active AND invalidated_at IS NULL)
                OR (NOT evidence_active AND invalidated_at IS NOT NULL));
    END IF;
END
$constraint$;

CREATE INDEX IF NOT EXISTS idx_alert_events_current
    ON public.alert_events (incident_id, matched_at DESC)
    WHERE evidence_active;

-- Event retention must be coordinated with this FK. No automatic retention
-- policy is installed: a referenced event cannot be removed by ordinary DELETE.
COMMIT;
