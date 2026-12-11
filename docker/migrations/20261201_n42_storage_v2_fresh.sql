-- Direct bootstrap for a new PostgreSQL 16 / TimescaleDB database.
-- Design-stage baseline only; existing databases are recreated from this schema.
BEGIN;
CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;

CREATE DOMAIN public.n42_correlation_scope AS VARCHAR(100) COLLATE "C"
 CHECK(VALUE ~ '^(live|replay:[A-Za-z0-9._-]+)$');

CREATE TABLE public.devices (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), hostname VARCHAR(255) NOT NULL UNIQUE,
 source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 CHECK(jsonb_typeof(source_metadata)='object')
);
CREATE TABLE public.events (
 id UUID NOT NULL DEFAULT gen_random_uuid(), received_at TIMESTAMPTZ NOT NULL,
 creator_raw_id UUID NOT NULL,
 event_time TIMESTAMPTZ, time_status VARCHAR(10) NOT NULL,
 device_id UUID REFERENCES public.devices(id) ON DELETE RESTRICT,
 event_type VARCHAR(100), correlation_scope public.n42_correlation_scope NOT NULL DEFAULT 'live',
 normalization_status VARCHAR(10) NOT NULL CHECK(normalization_status IN ('success','partial')),
 correlation_status VARCHAR(20) NOT NULL DEFAULT 'pending'
   CHECK(correlation_status IN ('pending','processed','skipped','failed')),
 attributes JSONB NOT NULL DEFAULT '{}'::jsonb,
 source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
 correlation_details JSONB NOT NULL DEFAULT '{}'::jsonb,
 source_ip VARCHAR(45), hostname VARCHAR(255), facility SMALLINT CHECK(facility BETWEEN 0 AND 23),
 severity SMALLINT CHECK(severity BETWEEN 0 AND 7), vendor VARCHAR(30), program VARCHAR(100),
 mnemonic VARCHAR(100), category VARCHAR(50) NOT NULL DEFAULT 'unknown', message TEXT,
 CONSTRAINT pk_events_v2 PRIMARY KEY(id,received_at),
 CONSTRAINT uq_events_scope_v2 UNIQUE(id,received_at,correlation_scope),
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
CREATE INDEX idx_events_creator_raw_v2 ON public.events(creator_raw_id);

CREATE TABLE public.raw_syslogs (
 raw_id UUID PRIMARY KEY DEFAULT gen_random_uuid(), raw_payload TEXT NOT NULL,
 received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 ingest_source VARCHAR(10) NOT NULL CHECK(ingest_source IN ('udp','api','file')),
 correlation_scope public.n42_correlation_scope NOT NULL DEFAULT 'live',
 source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
 processing_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
 parse_status VARCHAR(10) NOT NULL DEFAULT 'pending'
   CHECK(parse_status IN ('pending','success','partial','failed','reused')),
 parse_error TEXT, event_id UUID, event_received_at TIMESTAMPTZ,
 CONSTRAINT ck_raw_failed_reason CHECK(parse_status<>'failed' OR
   (parse_error IS NOT NULL AND parse_error ~ '[^[:space:]]')),
 CHECK(jsonb_typeof(source_metadata)='object'),
 CONSTRAINT ck_raw_processing_metadata_v2 CHECK(jsonb_typeof(processing_metadata)='object'),
 CONSTRAINT ck_raw_event_locator_v2 CHECK((event_id IS NULL)=(event_received_at IS NULL)),
 CONSTRAINT ck_raw_parse_link_v2 CHECK
   ((parse_status IN ('pending','failed') AND event_id IS NULL) OR
    (parse_status IN ('success','partial','reused') AND event_id IS NOT NULL)),
 CONSTRAINT ck_raw_creator_time_v2 CHECK
   (parse_status NOT IN ('success','partial') OR received_at=event_received_at),
 CONSTRAINT uq_raw_creator_identity_v2 UNIQUE(raw_id,event_id,event_received_at,correlation_scope,parse_status),
 CONSTRAINT fk_raw_event_v2 FOREIGN KEY(event_id,event_received_at,correlation_scope)
   REFERENCES public.events(id,received_at,correlation_scope) ON DELETE RESTRICT
);
-- The raw receipt exists before normalization. Its link is filled in later
-- in the same transaction, so validate the reciprocal reference at commit.
ALTER TABLE public.events ADD CONSTRAINT fk_event_creator_v2
 FOREIGN KEY(creator_raw_id,id,received_at,correlation_scope,normalization_status)
 REFERENCES public.raw_syslogs(raw_id,event_id,event_received_at,correlation_scope,parse_status)
 DEFERRABLE INITIALLY DEFERRED;
CREATE UNIQUE INDEX uq_raw_creator_per_event ON public.raw_syslogs(event_id,event_received_at)
 WHERE parse_status IN ('success','partial');
CREATE INDEX idx_raw_event_locator ON public.raw_syslogs(event_id,event_received_at)
 WHERE event_id IS NOT NULL;
CREATE INDEX idx_raw_pending_scope_time ON public.raw_syslogs(correlation_scope,received_at)
 WHERE parse_status IN ('pending','failed');
CREATE FUNCTION public.n42_raw_immutable_v2() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
 IF TG_OP IN ('DELETE','TRUNCATE') THEN
   RAISE EXCEPTION 'raw receipts cannot be removed' USING ERRCODE='check_violation';
 END IF;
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
CREATE TRIGGER trg_raw_no_delete_v2 BEFORE DELETE ON public.raw_syslogs
 FOR EACH ROW EXECUTE FUNCTION public.n42_raw_immutable_v2();
CREATE TRIGGER trg_raw_no_truncate_v2 BEFORE TRUNCATE ON public.raw_syslogs
 FOR EACH STATEMENT EXECUTE FUNCTION public.n42_raw_immutable_v2();

CREATE TABLE public.rules (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), rule_key VARCHAR(100) NOT NULL,
 version VARCHAR(100) NOT NULL, name VARCHAR(255) NOT NULL,
 handler_key VARCHAR(100) NOT NULL DEFAULT 'unassigned',
 handler_revision VARCHAR(100) NOT NULL DEFAULT 'unassigned',
 alert_severity SMALLINT CHECK(alert_severity BETWEEN 0 AND 7),
 enabled BOOLEAN NOT NULL DEFAULT false, definition JSONB NOT NULL,
 activated_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 CONSTRAINT uq_rules_key_version UNIQUE(rule_key,version),
 CONSTRAINT ck_rules_enabled_config CHECK(NOT enabled OR
   (handler_key<>'unassigned' AND handler_key ~ '[^[:space:]]'
    AND handler_revision<>'unassigned' AND handler_revision ~ '[^[:space:]]'
    AND activated_at IS NOT NULL)),
 CHECK(jsonb_typeof(definition)='object')
);
CREATE UNIQUE INDEX uq_rules_one_enabled_revision ON public.rules(rule_key) WHERE enabled;
CREATE FUNCTION public.n42_rule_revision_immutable() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
 IF ROW(NEW.id,NEW.rule_key,NEW.version,NEW.name,NEW.handler_key,NEW.handler_revision,
        NEW.alert_severity,NEW.definition,NEW.created_at)
    IS DISTINCT FROM
    ROW(OLD.id,OLD.rule_key,OLD.version,OLD.name,OLD.handler_key,OLD.handler_revision,
        OLD.alert_severity,OLD.definition,OLD.created_at) THEN
   RAISE EXCEPTION 'create a new rule revision to change its content' USING ERRCODE='check_violation';
 END IF;
 RETURN NEW;
END $fn$;
CREATE TRIGGER trg_rule_revision_immutable BEFORE UPDATE ON public.rules
 FOR EACH ROW EXECUTE FUNCTION public.n42_rule_revision_immutable();
CREATE FUNCTION public.n42_rule_activation_immutable() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
 IF OLD.activated_at IS NOT NULL AND NEW.activated_at IS DISTINCT FROM OLD.activated_at THEN
   RAISE EXCEPTION 'first rule activation timestamp is immutable' USING ERRCODE='check_violation';
 END IF;
 RETURN NEW;
END $fn$;
CREATE TRIGGER trg_rule_activation_immutable BEFORE UPDATE ON public.rules
 FOR EACH ROW EXECUTE FUNCTION public.n42_rule_activation_immutable();
CREATE TABLE public.alerts (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), incident_name VARCHAR(255) NOT NULL,
 rule_key VARCHAR(100) NOT NULL, rule_version VARCHAR(100) NOT NULL,
 correlation_scope public.n42_correlation_scope NOT NULL,
 group_values JSONB NOT NULL CHECK(jsonb_typeof(group_values)='object'),
 state_version BIGINT NOT NULL DEFAULT 1 CHECK(state_version>0),
 hostname VARCHAR(255) NOT NULL, root_cause_type VARCHAR(100) NOT NULL,
 root_cause_alert_id UUID,
 severity SMALLINT NOT NULL CHECK(severity BETWEEN 0 AND 7),
 signal_status VARCHAR(12) NOT NULL DEFAULT 'active',
 workflow_status VARCHAR(15) NOT NULL DEFAULT 'new',
 status VARCHAR(30) GENERATED ALWAYS AS (
   CASE WHEN workflow_status='closed' THEN 'CLOSED'
        WHEN signal_status='recovered' THEN 'RESOLVED'
        WHEN workflow_status='acknowledged' THEN 'INVESTIGATING'
        ELSE 'OPEN' END
 ) STORED,
 first_seen TIMESTAMPTZ NOT NULL, last_seen TIMESTAMPTZ NOT NULL,
 event_count INTEGER NOT NULL DEFAULT 1 CHECK(event_count>=1),
 summary TEXT, evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
 evidence_review_required BOOLEAN NOT NULL DEFAULT false,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 CONSTRAINT ck_alert_seen_order CHECK(first_seen<=last_seen),
 CONSTRAINT uq_alert_id_scope UNIQUE(id,correlation_scope),
 CONSTRAINT fk_alert_root_cause_scope FOREIGN KEY(root_cause_alert_id,correlation_scope)
   REFERENCES public.alerts(id,correlation_scope) ON DELETE RESTRICT,
 CONSTRAINT ck_alert_signal_status CHECK(signal_status IN ('active','recovered')),
 CONSTRAINT ck_alert_workflow_status CHECK(workflow_status IN ('new','acknowledged','closed')),
 CONSTRAINT ck_alert_close_requires_recovery CHECK(NOT (signal_status='active' AND workflow_status='closed')),
 CONSTRAINT ck_alert_evidence_object CHECK(jsonb_typeof(evidence)='object' AND
   NOT (evidence ?| ARRAY['current_evidence_count','current_trigger_count'])),
 CONSTRAINT fk_alerts_rule_revision FOREIGN KEY(rule_key,rule_version)
   REFERENCES public.rules(rule_key,version) ON UPDATE RESTRICT ON DELETE RESTRICT
);
CREATE INDEX idx_incidents_status_last_seen ON public.alerts(status,last_seen DESC);
CREATE INDEX idx_incidents_host_last_seen ON public.alerts(hostname,last_seen DESC);
CREATE INDEX idx_incidents_severity ON public.alerts(severity,last_seen DESC);
CREATE INDEX idx_alerts_lifecycle_last_seen ON public.alerts(workflow_status,signal_status,last_seen DESC);
CREATE UNIQUE INDEX uq_alerts_open_group ON public.alerts(rule_key,correlation_scope,group_values)
 WHERE workflow_status<>'closed';
CREATE INDEX idx_alerts_evidence_review ON public.alerts(correlation_scope,last_seen DESC)
 WHERE evidence_review_required AND workflow_status<>'closed';
CREATE INDEX idx_alerts_rule_revision ON public.alerts(rule_key,rule_version);
CREATE INDEX idx_alerts_root_cause ON public.alerts(root_cause_alert_id) WHERE root_cause_alert_id IS NOT NULL;
CREATE FUNCTION public.n42_touch_alert() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
 IF TG_OP='INSERT' THEN
   NEW.state_version := 1;
   RETURN NEW;
 END IF;
 IF OLD.workflow_status='closed' THEN
   RAISE EXCEPTION 'closed alerts are immutable' USING ERRCODE='check_violation';
 END IF;
 IF TG_OP='DELETE' THEN
   RETURN OLD;
 END IF;
 IF ROW(NEW.id,NEW.rule_key,NEW.rule_version,NEW.correlation_scope,NEW.group_values)
    IS DISTINCT FROM ROW(OLD.id,OLD.rule_key,OLD.rule_version,OLD.correlation_scope,OLD.group_values) THEN
   RAISE EXCEPTION 'alert identity is immutable' USING ERRCODE='check_violation';
 END IF;
 IF NEW.event_count < OLD.event_count THEN
   RAISE EXCEPTION 'alert event_count cannot decrease' USING ERRCODE='check_violation';
 END IF;
 NEW.state_version := OLD.state_version + 1;
 NEW.updated_at := statement_timestamp();
 RETURN NEW;
END $fn$;
CREATE TRIGGER trg_alert_updated_at BEFORE INSERT OR UPDATE OR DELETE ON public.alerts
 FOR EACH ROW EXECUTE FUNCTION public.n42_touch_alert();
CREATE TABLE public.alert_events (
 alert_id UUID NOT NULL, event_id UUID NOT NULL,
 event_received_at TIMESTAMPTZ NOT NULL,
 correlation_scope public.n42_correlation_scope NOT NULL,
 relation_type VARCHAR(50) NOT NULL DEFAULT 'correlated' CHECK(relation_type='correlated'),
 matched_at TIMESTAMPTZ NOT NULL DEFAULT now(), evidence_active BOOLEAN NOT NULL DEFAULT true,
 invalidated_at TIMESTAMPTZ, invalidation_reason TEXT,
 CONSTRAINT pk_alert_events_v2 PRIMARY KEY(alert_id,event_id,event_received_at),
 CONSTRAINT fk_alert_events_alert_v2 FOREIGN KEY(alert_id,correlation_scope)
   REFERENCES public.alerts(id,correlation_scope) ON DELETE RESTRICT,
 CONSTRAINT fk_alert_events_event_v2 FOREIGN KEY(event_id,event_received_at,correlation_scope)
   REFERENCES public.events(id,received_at,correlation_scope) ON DELETE RESTRICT,
 CONSTRAINT ck_alert_events_effective_v2 CHECK
   ((evidence_active AND invalidated_at IS NULL AND invalidation_reason IS NULL) OR
    (NOT evidence_active AND invalidated_at IS NOT NULL AND invalidation_reason ~ '[^[:space:]]'
     AND invalidation_reason IS NOT NULL))
);
CREATE INDEX idx_alert_events_current ON public.alert_events(alert_id,matched_at DESC)
 WHERE evidence_active;
CREATE INDEX idx_alert_events_event_v2 ON public.alert_events(event_id,event_received_at);
CREATE FUNCTION public.n42_guard_alert_event() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
 parent_workflow VARCHAR(15);
BEGIN
 IF TG_OP IN ('DELETE','TRUNCATE') THEN
   RAISE EXCEPTION 'invalidate evidence instead of removing it' USING ERRCODE='check_violation';
 END IF;
 IF TG_OP='UPDATE' AND ROW(NEW.alert_id,NEW.event_id,NEW.event_received_at,NEW.correlation_scope)
    IS DISTINCT FROM ROW(OLD.alert_id,OLD.event_id,OLD.event_received_at,OLD.correlation_scope) THEN
   RAISE EXCEPTION 'evidence identity is immutable' USING ERRCODE='check_violation';
 END IF;
 -- Serialize evidence changes with CLOSE and event_count updates.
 SELECT workflow_status INTO parent_workflow FROM public.alerts
 WHERE id=NEW.alert_id FOR NO KEY UPDATE;
 IF parent_workflow='closed' THEN
   RAISE EXCEPTION 'evidence for a closed alert is immutable' USING ERRCODE='check_violation';
 END IF;
 RETURN NEW;
END $fn$;
CREATE TRIGGER trg_alert_events_guard BEFORE INSERT OR UPDATE OR DELETE ON public.alert_events
 FOR EACH ROW EXECUTE FUNCTION public.n42_guard_alert_event();
CREATE TRIGGER trg_alert_events_no_truncate BEFORE TRUNCATE ON public.alert_events
 FOR EACH STATEMENT EXECUTE FUNCTION public.n42_guard_alert_event();

CREATE FUNCTION public.n42_check_alert_event_count() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
 parent_id UUID;
BEGIN
 IF TG_TABLE_NAME='alerts' THEN
   parent_id := NEW.id;
 ELSE
   parent_id := NEW.alert_id;
 END IF;
 IF EXISTS (
   SELECT FROM public.alerts a WHERE a.id=parent_id AND a.event_count<>(
     SELECT count(*) FROM public.alert_events ae WHERE ae.alert_id=parent_id
   )
 ) THEN
   RAISE EXCEPTION 'alert % event_count must match its linked event locators',parent_id
     USING ERRCODE='check_violation';
 END IF;
 RETURN NULL;
END $fn$;
CREATE CONSTRAINT TRIGGER ck_alert_event_count_from_alert
 AFTER INSERT OR UPDATE OF event_count ON public.alerts DEFERRABLE INITIALLY DEFERRED
 FOR EACH ROW EXECUTE FUNCTION public.n42_check_alert_event_count();
CREATE CONSTRAINT TRIGGER ck_alert_event_count_from_link
 AFTER INSERT ON public.alert_events DEFERRABLE INITIALLY DEFERRED
 FOR EACH ROW EXECUTE FUNCTION public.n42_check_alert_event_count();
CREATE VIEW public.alert_evidence_counts AS
 SELECT a.id AS alert_id,
        count(ae.event_id) FILTER(WHERE ae.evidence_active) AS current_evidence_count,
        count(ae.event_id) FILTER(WHERE ae.evidence_active AND ae.relation_type='correlated') AS current_trigger_count
 FROM public.alerts a LEFT JOIN public.alert_events ae ON ae.alert_id=a.id
 GROUP BY a.id;

CREATE TABLE public.alert_state_history (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
 alert_id UUID NOT NULL REFERENCES public.alerts(id) ON DELETE RESTRICT,
 state_version BIGINT NOT NULL CHECK(state_version>0),
 effective_at TIMESTAMPTZ NOT NULL, recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 actor TEXT, decision_source TEXT,
 reason_code VARCHAR(100) NOT NULL, before_state JSONB NOT NULL,
 after_state JSONB NOT NULL, changed_event_locators JSONB NOT NULL DEFAULT '[]'::jsonb,
 UNIQUE(alert_id,state_version),
 CHECK(actor IS NULL OR actor ~ '[^[:space:]]'),
 CHECK(decision_source IN ('syslog','timer','correction')),
 CHECK(actor IS NOT NULL OR decision_source IS NOT NULL),
 CHECK(jsonb_typeof(before_state)='object' AND jsonb_typeof(after_state)='object'
   AND jsonb_typeof(changed_event_locators)='array')
);
CREATE INDEX idx_alert_history_recorded ON public.alert_state_history(alert_id,recorded_at DESC);
CREATE FUNCTION public.n42_check_history_version() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
 parent_version BIGINT;
 parent_workflow VARCHAR(15);
BEGIN
 SELECT state_version,workflow_status INTO parent_version,parent_workflow
 FROM public.alerts WHERE id=NEW.alert_id FOR NO KEY UPDATE;
 IF FOUND AND (NEW.state_version<>parent_version OR (parent_workflow='closed' AND NEW.actor IS NULL)) THEN
   RAISE EXCEPTION 'history needs current alert version and an actor when closing' USING ERRCODE='check_violation';
 END IF;
 RETURN NEW;
END $fn$;
CREATE TRIGGER trg_alert_history_version BEFORE INSERT ON public.alert_state_history
 FOR EACH ROW EXECUTE FUNCTION public.n42_check_history_version();
CREATE FUNCTION public.n42_alert_history_append_only() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
 RAISE EXCEPTION 'alert history is append-only' USING ERRCODE='check_violation';
END $fn$;
CREATE TRIGGER trg_alert_history_append_only BEFORE UPDATE OR DELETE ON public.alert_state_history
 FOR EACH ROW EXECUTE FUNCTION public.n42_alert_history_append_only();
CREATE TRIGGER trg_alert_history_no_truncate BEFORE TRUNCATE ON public.alert_state_history
 FOR EACH STATEMENT EXECUTE FUNCTION public.n42_alert_history_append_only();
CREATE TABLE public.rule_group_states (
 rule_id UUID NOT NULL REFERENCES public.rules(id) ON DELETE RESTRICT,
 correlation_scope public.n42_correlation_scope NOT NULL, group_values JSONB NOT NULL,
 state_schema_version INTEGER NOT NULL CHECK(state_schema_version>0),
 state_payload JSONB NOT NULL, checkpoint_version BIGINT NOT NULL CHECK(checkpoint_version>=0),
 last_event_id UUID, last_event_received_at TIMESTAMPTZ,
 next_check_at TIMESTAMPTZ, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(rule_id,correlation_scope,group_values),
 CHECK(jsonb_typeof(group_values)='object' AND jsonb_typeof(state_payload)='object'),
 CONSTRAINT ck_rule_group_locator_v2 CHECK((last_event_id IS NULL)=(last_event_received_at IS NULL)),
 CONSTRAINT fk_rule_group_event_v2 FOREIGN KEY(last_event_id,last_event_received_at,correlation_scope)
   REFERENCES public.events(id,received_at,correlation_scope) ON DELETE RESTRICT
);
CREATE INDEX idx_rule_group_due ON public.rule_group_states(correlation_scope,next_check_at)
 WHERE next_check_at IS NOT NULL;
CREATE INDEX idx_rule_group_event ON public.rule_group_states(last_event_id,last_event_received_at,correlation_scope)
 WHERE last_event_id IS NOT NULL;
CREATE TABLE public.pipeline_runtime_status (
 component VARCHAR(100) NOT NULL, correlation_scope public.n42_correlation_scope NOT NULL,
 owner_instance_id VARCHAR(100), status VARCHAR(30) NOT NULL CHECK(status ~ '[^[:space:]]'),
 heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT now(), coverage_started_at TIMESTAMPTZ,
 details JSONB NOT NULL DEFAULT '{}'::jsonb,
 row_version BIGINT NOT NULL DEFAULT 0 CHECK(row_version>=0),
 PRIMARY KEY(component,correlation_scope), CHECK(jsonb_typeof(details)='object')
);
COMMIT;
