-- Storage contract for specs/external-interfaces/storage.md, on N42-16 UUID locator.
-- Apply after 20261130_n42_33_incident_evidence.sql.
BEGIN;

CREATE TABLE IF NOT EXISTS public.devices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    hostname VARCHAR(255) NOT NULL UNIQUE,
    source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_devices_metadata CHECK (jsonb_typeof(source_metadata) = 'object')
);

-- event_timestamp remains the non-null hypertable partition locator. event_time
-- records source time only and may be NULL when the source time is unknown.
ALTER TABLE public.events
    ADD COLUMN IF NOT EXISTS event_time TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS time_status VARCHAR(10),
    ADD COLUMN IF NOT EXISTS device_id UUID,
    ADD COLUMN IF NOT EXISTS event_type VARCHAR(100),
    ADD COLUMN IF NOT EXISTS correlation_scope VARCHAR(100) NOT NULL DEFAULT 'live',
    ADD COLUMN IF NOT EXISTS normalization_status VARCHAR(10),
    ADD COLUMN IF NOT EXISTS correlation_status VARCHAR(20) NOT NULL DEFAULT 'pending',
    ADD COLUMN IF NOT EXISTS attributes JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS correlation_details JSONB NOT NULL DEFAULT '{}'::jsonb;

DO $constraints$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.events'::regclass AND conname='fk_events_device') THEN
        ALTER TABLE public.events ADD CONSTRAINT fk_events_device
            FOREIGN KEY (device_id) REFERENCES public.devices(id) ON DELETE RESTRICT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.events'::regclass AND conname='ck_events_time_status') THEN
        ALTER TABLE public.events ADD CONSTRAINT ck_events_time_status
            CHECK (time_status IS NULL OR
                (time_status IN ('parsed','inferred') AND event_time IS NOT NULL) OR
                (time_status = 'unknown' AND event_time IS NULL));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.events'::regclass AND conname='ck_events_normalization_status') THEN
        ALTER TABLE public.events ADD CONSTRAINT ck_events_normalization_status
            CHECK (normalization_status IS NULL OR normalization_status IN ('success','partial'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.events'::regclass AND conname='ck_events_correlation_status') THEN
        ALTER TABLE public.events ADD CONSTRAINT ck_events_correlation_status
            CHECK (correlation_status IN ('pending','processed','failed'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.events'::regclass AND conname='ck_events_json_objects') THEN
        ALTER TABLE public.events ADD CONSTRAINT ck_events_json_objects
            CHECK (jsonb_typeof(attributes)='object' AND jsonb_typeof(source_metadata)='object'
                AND jsonb_typeof(correlation_details)='object');
    END IF;
END
$constraints$;
CREATE INDEX IF NOT EXISTS idx_events_correlation_pending
    ON public.events (correlation_scope, received_at, id)
    WHERE correlation_status = 'pending' AND normalization_status IN ('success','partial');
CREATE INDEX IF NOT EXISTS idx_events_device_time
    ON public.events (device_id, event_timestamp DESC);

-- An event locator is composite because events is a hypertable. Both columns
-- stay NULL until normalization; partial locators are prohibited.
CREATE TABLE IF NOT EXISTS public.raw_syslogs (
    raw_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    raw_payload TEXT NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ingest_source VARCHAR(10) NOT NULL CHECK (ingest_source IN ('udp','api','file')),
    correlation_scope VARCHAR(100) NOT NULL DEFAULT 'live',
    source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    parse_status VARCHAR(10) NOT NULL DEFAULT 'pending'
        CHECK (parse_status IN ('pending','success','partial','failed','reused')),
    parse_error TEXT,
    event_id UUID,
    event_timestamp TIMESTAMPTZ,
    CONSTRAINT ck_raw_event_locator CHECK ((event_id IS NULL) = (event_timestamp IS NULL)),
    CONSTRAINT ck_raw_parse_link CHECK (
        (parse_status IN ('pending','failed') AND event_id IS NULL) OR
        (parse_status IN ('success','partial','reused') AND event_id IS NOT NULL)),
    CONSTRAINT ck_raw_source_metadata CHECK (jsonb_typeof(source_metadata)='object'),
    CONSTRAINT fk_raw_event FOREIGN KEY (event_id,event_timestamp)
        REFERENCES public.events(id,event_timestamp) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_raw_creator_per_event
    ON public.raw_syslogs (event_id,event_timestamp)
    WHERE parse_status IN ('success','partial');
CREATE INDEX IF NOT EXISTS idx_raw_event_locator
    ON public.raw_syslogs (event_id,event_timestamp)
    WHERE event_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_raw_pending_scope_time
    ON public.raw_syslogs (correlation_scope,received_at)
    WHERE parse_status IN ('pending','failed');

CREATE TABLE IF NOT EXISTS public.alert_state_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    alert_id UUID NOT NULL REFERENCES public.alerts(id) ON DELETE RESTRICT,
    state_version BIGINT NOT NULL CHECK (state_version > 0),
    effective_at TIMESTAMPTZ NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reason_code VARCHAR(100) NOT NULL,
    before_state JSONB NOT NULL,
    after_state JSONB NOT NULL,
    changed_event_locators JSONB NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (alert_id,state_version),
    CHECK (jsonb_typeof(before_state)='object' AND jsonb_typeof(after_state)='object'
        AND jsonb_typeof(changed_event_locators)='array')
);
CREATE INDEX IF NOT EXISTS idx_alert_history_recorded
    ON public.alert_state_history (alert_id,recorded_at DESC);

CREATE TABLE IF NOT EXISTS public.rule_group_states (
    rule_id UUID NOT NULL REFERENCES public.rules(id) ON DELETE RESTRICT,
    correlation_scope VARCHAR(100) NOT NULL,
    group_values JSONB NOT NULL,
    state_schema_version INTEGER NOT NULL CHECK (state_schema_version > 0),
    state_payload JSONB NOT NULL,
    checkpoint_version BIGINT NOT NULL CHECK (checkpoint_version >= 0),
    last_event_id UUID,
    last_event_timestamp TIMESTAMPTZ,
    next_check_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (rule_id,correlation_scope,group_values),
    CHECK (jsonb_typeof(group_values)='object' AND jsonb_typeof(state_payload)='object'),
    CHECK ((last_event_id IS NULL) = (last_event_timestamp IS NULL)),
    FOREIGN KEY (last_event_id,last_event_timestamp)
        REFERENCES public.events(id,event_timestamp) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_rule_group_due
    ON public.rule_group_states (next_check_at) WHERE next_check_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS public.pipeline_runtime_status (
    component VARCHAR(100) NOT NULL,
    correlation_scope VARCHAR(100) NOT NULL,
    owner_instance_id VARCHAR(100),
    status VARCHAR(30) NOT NULL,
    heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    coverage_started_at TIMESTAMPTZ,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (component,correlation_scope),
    CHECK (jsonb_typeof(details)='object')
);

-- No automatic compression or retention policy is installed. Referenced
-- events/raw/checkpoints must remain addressable until lifecycle policy is set.
COMMIT;
