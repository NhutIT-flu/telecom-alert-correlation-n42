-- Direct bootstrap for a new PostgreSQL 16 / TimescaleDB database.
-- Existing databases must use 20261201_n42_storage_v2.sql instead.
BEGIN;
CREATE TABLE public.devices (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), hostname VARCHAR(255) NOT NULL UNIQUE,
 source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 CHECK(jsonb_typeof(source_metadata)='object')
);
CREATE TABLE public.events (
 id UUID NOT NULL DEFAULT gen_random_uuid(), received_at TIMESTAMPTZ NOT NULL,
 event_time TIMESTAMPTZ, time_status VARCHAR(10) NOT NULL,
 device_id UUID REFERENCES public.devices(id) ON DELETE RESTRICT,
 event_type VARCHAR(100), correlation_scope VARCHAR(100) NOT NULL DEFAULT 'live',
 normalization_status VARCHAR(10) NOT NULL CHECK(normalization_status IN ('success','partial')),
 correlation_status VARCHAR(20) NOT NULL DEFAULT 'pending'
   CHECK(correlation_status IN ('pending','processed','skipped','failed')),
 attributes JSONB NOT NULL DEFAULT '{}'::jsonb,
 source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
 correlation_details JSONB NOT NULL DEFAULT '{}'::jsonb,
 source_ip VARCHAR(45), hostname VARCHAR(255), facility SMALLINT CHECK(facility BETWEEN 0 AND 23),
 severity SMALLINT CHECK(severity BETWEEN 0 AND 7), vendor VARCHAR(30), program VARCHAR(100),
 mnemonic VARCHAR(100), category VARCHAR(50) DEFAULT 'unknown', message TEXT,
 CONSTRAINT pk_events_v2 PRIMARY KEY(id,received_at),
 CONSTRAINT ck_events_v2_time CHECK((time_status='unknown' AND event_time IS NULL) OR
   (time_status IN ('parsed','inferred') AND event_time IS NOT NULL)),
 CONSTRAINT ck_events_v2_json CHECK(jsonb_typeof(attributes)='object' AND
   jsonb_typeof(source_metadata)='object' AND jsonb_typeof(correlation_details)='object')
);
SELECT create_hypertable('public.events','received_at',
 chunk_time_interval=>INTERVAL '1 day',if_not_exists=>TRUE);
CREATE INDEX idx_events_pending_v2 ON public.events(correlation_scope,received_at,id)
 WHERE correlation_status='pending' AND normalization_status IN ('success','partial');
CREATE INDEX idx_events_device_time_v2 ON public.events(device_id,event_time DESC);
CREATE INDEX idx_events_hostname_time_v2 ON public.events(hostname,event_time DESC);

CREATE TABLE public.raw_syslogs (
 raw_id UUID PRIMARY KEY DEFAULT gen_random_uuid(), raw_payload TEXT NOT NULL,
 received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 ingest_source VARCHAR(10) NOT NULL,
 correlation_scope VARCHAR(100) NOT NULL DEFAULT 'live',
 source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
 processing_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
 parse_status VARCHAR(10) NOT NULL DEFAULT 'pending'
   CHECK(parse_status IN ('pending','success','partial','failed','reused')),
 parse_error TEXT, event_id UUID, event_received_at TIMESTAMPTZ,
 CHECK(jsonb_typeof(source_metadata)='object'),
 CONSTRAINT ck_raw_ingest_source_v2 CHECK
   (ingest_source IN ('udp','api','file') OR
    (ingest_source='unknown' AND
     (source_metadata->>'migration'='n42-storage-v2') IS TRUE)),
 CONSTRAINT ck_raw_processing_metadata_v2 CHECK(jsonb_typeof(processing_metadata)='object'),
 CONSTRAINT ck_raw_event_locator_v2 CHECK((event_id IS NULL)=(event_received_at IS NULL)),
 CONSTRAINT ck_raw_parse_link_v2 CHECK
   ((parse_status IN ('pending','failed') AND event_id IS NULL) OR
    (parse_status IN ('success','partial','reused') AND event_id IS NOT NULL)),
 CONSTRAINT fk_raw_event_v2 FOREIGN KEY(event_id,event_received_at)
   REFERENCES public.events(id,received_at) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX uq_raw_creator_per_event ON public.raw_syslogs(event_id,event_received_at)
 WHERE parse_status IN ('success','partial');
CREATE INDEX idx_raw_event_locator ON public.raw_syslogs(event_id,event_received_at)
 WHERE event_id IS NOT NULL;
CREATE INDEX idx_raw_pending_scope_time ON public.raw_syslogs(correlation_scope,received_at)
 WHERE parse_status IN ('pending','failed');
CREATE FUNCTION public.n42_raw_immutable_v2() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
 IF NEW.raw_id IS DISTINCT FROM OLD.raw_id OR
    NEW.raw_payload IS DISTINCT FROM OLD.raw_payload OR
    NEW.received_at IS DISTINCT FROM OLD.received_at OR
    NEW.ingest_source IS DISTINCT FROM OLD.ingest_source OR
    NEW.correlation_scope IS DISTINCT FROM OLD.correlation_scope OR
    NEW.source_metadata IS DISTINCT FROM OLD.source_metadata THEN
   RAISE EXCEPTION 'raw receipt fields are immutable';
 END IF;
 RETURN NEW;
END $fn$;
CREATE TRIGGER trg_raw_immutable_v2 BEFORE UPDATE ON public.raw_syslogs
 FOR EACH ROW EXECUTE FUNCTION public.n42_raw_immutable_v2();

CREATE TABLE public.rules (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), rule_key VARCHAR(100) NOT NULL,
 version VARCHAR(100) NOT NULL, name VARCHAR(255) NOT NULL,
 handler_key VARCHAR(100) NOT NULL DEFAULT 'unassigned',
 handler_revision VARCHAR(100) NOT NULL DEFAULT 'unassigned',
 alert_severity SMALLINT CHECK(alert_severity BETWEEN 0 AND 7),
 enabled BOOLEAN NOT NULL DEFAULT false, definition JSONB NOT NULL,
 activated_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 CONSTRAINT uq_rules_key_version UNIQUE(rule_key,version),
 CHECK(jsonb_typeof(definition)='object')
);
CREATE UNIQUE INDEX uq_rules_one_enabled_revision ON public.rules(rule_key) WHERE enabled;
CREATE TABLE public.alerts (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), incident_name VARCHAR(255) NOT NULL,
 rule_key VARCHAR(100) NOT NULL, rule_version VARCHAR(100),
 hostname VARCHAR(255) NOT NULL, root_cause_type VARCHAR(100) NOT NULL,
 root_cause_alert_id UUID, severity SMALLINT NOT NULL CHECK(severity BETWEEN 0 AND 7),
 status VARCHAR(30) NOT NULL DEFAULT 'OPEN'
   CHECK(status IN ('OPEN','INVESTIGATING','RESOLVED','CLOSED')),
 first_seen TIMESTAMPTZ NOT NULL, last_seen TIMESTAMPTZ NOT NULL,
 event_count INTEGER NOT NULL DEFAULT 1 CHECK(event_count>=1),
 summary TEXT, evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
 evidence_review_required BOOLEAN NOT NULL DEFAULT false,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 CONSTRAINT fk_alerts_rule_revision FOREIGN KEY(rule_key,rule_version)
   REFERENCES public.rules(rule_key,version) ON UPDATE RESTRICT ON DELETE RESTRICT
);
CREATE INDEX idx_incidents_status_last_seen ON public.alerts(status,last_seen DESC);
CREATE INDEX idx_incidents_host_last_seen ON public.alerts(hostname,last_seen DESC);
CREATE INDEX idx_incidents_severity ON public.alerts(severity,last_seen DESC);
CREATE TABLE public.alert_events (
 incident_id UUID NOT NULL, alert_id UUID NOT NULL,
 event_received_at TIMESTAMPTZ NOT NULL, relation_type VARCHAR(50) DEFAULT 'correlated',
 matched_at TIMESTAMPTZ NOT NULL DEFAULT now(), evidence_active BOOLEAN NOT NULL DEFAULT true,
 invalidated_at TIMESTAMPTZ, invalidation_reason TEXT,
 CONSTRAINT pk_alert_events_v2 PRIMARY KEY(incident_id,alert_id,event_received_at),
 CONSTRAINT fk_alert_events_alert_v2 FOREIGN KEY(incident_id)
   REFERENCES public.alerts(id) ON DELETE RESTRICT,
 CONSTRAINT fk_alert_events_event_v2 FOREIGN KEY(alert_id,event_received_at)
   REFERENCES public.events(id,received_at) ON DELETE RESTRICT,
 CONSTRAINT ck_alert_events_effective_v2 CHECK
   ((evidence_active AND invalidated_at IS NULL AND invalidation_reason IS NULL) OR
    (NOT evidence_active AND invalidated_at IS NOT NULL AND nullif(invalidation_reason,'') IS NOT NULL))
);
CREATE INDEX idx_alert_events_current ON public.alert_events(incident_id,matched_at DESC)
 WHERE evidence_active;
CREATE INDEX idx_alert_events_event_v2 ON public.alert_events(alert_id,event_received_at);
CREATE TABLE public.alert_state_history (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
 alert_id UUID NOT NULL REFERENCES public.alerts(id) ON DELETE RESTRICT,
 state_version BIGINT NOT NULL CHECK(state_version>0),
 effective_at TIMESTAMPTZ NOT NULL, recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 reason_code VARCHAR(100) NOT NULL, before_state JSONB NOT NULL,
 after_state JSONB NOT NULL, changed_event_locators JSONB NOT NULL DEFAULT '[]'::jsonb,
 UNIQUE(alert_id,state_version),
 CHECK(jsonb_typeof(before_state)='object' AND jsonb_typeof(after_state)='object'
   AND jsonb_typeof(changed_event_locators)='array')
);
CREATE INDEX idx_alert_history_recorded ON public.alert_state_history(alert_id,recorded_at DESC);
CREATE TABLE public.rule_group_states (
 rule_id UUID NOT NULL REFERENCES public.rules(id) ON DELETE RESTRICT,
 correlation_scope VARCHAR(100) NOT NULL, group_values JSONB NOT NULL,
 state_schema_version INTEGER NOT NULL CHECK(state_schema_version>0),
 state_payload JSONB NOT NULL, checkpoint_version BIGINT NOT NULL CHECK(checkpoint_version>=0),
 last_event_id UUID, last_event_received_at TIMESTAMPTZ,
 next_check_at TIMESTAMPTZ, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(rule_id,correlation_scope,group_values),
 CHECK(jsonb_typeof(group_values)='object' AND jsonb_typeof(state_payload)='object'),
 CONSTRAINT ck_rule_group_locator_v2 CHECK((last_event_id IS NULL)=(last_event_received_at IS NULL)),
 CONSTRAINT fk_rule_group_event_v2 FOREIGN KEY(last_event_id,last_event_received_at)
   REFERENCES public.events(id,received_at) ON DELETE RESTRICT
);
CREATE INDEX idx_rule_group_due ON public.rule_group_states(next_check_at)
 WHERE next_check_at IS NOT NULL;
CREATE TABLE public.pipeline_runtime_status (
 component VARCHAR(100) NOT NULL, correlation_scope VARCHAR(100) NOT NULL,
 owner_instance_id VARCHAR(100), status VARCHAR(30) NOT NULL,
 heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT now(), coverage_started_at TIMESTAMPTZ,
 details JSONB NOT NULL DEFAULT '{}'::jsonb,
 row_version BIGINT NOT NULL DEFAULT 0 CHECK(row_version>=0),
 PRIMARY KEY(component,correlation_scope), CHECK(jsonb_typeof(details)='object')
);
COMMIT;
