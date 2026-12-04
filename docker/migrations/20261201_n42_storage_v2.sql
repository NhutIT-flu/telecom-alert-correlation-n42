-- Upgrade the N42-16 + N42-33 schema to the approved UUID/received_at design.
-- Run with psql -X -v ON_ERROR_STOP=1 after both 20261130 migrations.
-- This transaction takes exclusive locks; back up and rehearse on a clone first.
BEGIN;
LOCK TABLE public.events, public.raw_syslogs, public.alert_events,
    public.rule_group_states, public.alerts IN ACCESS EXCLUSIVE MODE;

DO $preflight$
BEGIN
 IF EXISTS (SELECT 1 FROM public.events WHERE received_at IS NULL) THEN
   RAISE EXCEPTION 'events.received_at contains NULL';
 END IF;
 IF EXISTS (SELECT 1 FROM public.events GROUP BY id,received_at HAVING count(*)>1) THEN
   RAISE EXCEPTION 'duplicate new event locator (id,received_at)';
 END IF;
 -- A NULL status has no evidence of successful normalization. The one legacy
 -- case we can classify is an explicit parser fallback, quarantined below.
 IF EXISTS (SELECT 1 FROM public.events
   WHERE normalization_status IS NULL AND parse_status IS DISTINCT FROM 'fallback') THEN
   RAISE EXCEPTION 'unclassified legacy normalization: reconcile before upgrade';
 END IF;
 IF EXISTS (SELECT 1 FROM public.raw_syslogs r LEFT JOIN public.events e
   ON e.id=r.event_id AND e.event_timestamp=r.event_timestamp
   WHERE r.event_id IS NOT NULL AND e.id IS NULL) THEN
   RAISE EXCEPTION 'orphan raw locator';
 END IF;
 IF EXISTS (SELECT 1 FROM public.alert_events a LEFT JOIN public.events e
   ON e.id=a.alert_id AND e.event_timestamp=a.event_timestamp WHERE e.id IS NULL) THEN
   RAISE EXCEPTION 'orphan evidence locator';
 END IF;
 IF EXISTS (SELECT 1 FROM public.rule_group_states g LEFT JOIN public.events e
   ON e.id=g.last_event_id AND e.event_timestamp=g.last_event_timestamp
   WHERE g.last_event_id IS NOT NULL AND e.id IS NULL) THEN
   RAISE EXCEPTION 'orphan checkpoint locator';
 END IF;
 IF EXISTS (SELECT 1 FROM timescaledb_information.jobs
   WHERE hypertable_name='events' AND proc_name IN ('policy_retention','policy_compression')) THEN
   RAISE EXCEPTION 'disable retention/compression jobs before upgrade';
 END IF;
 IF EXISTS (SELECT 1 FROM public.pipeline_runtime_status
   WHERE details ? 'inflight' AND details->'inflight' NOT IN ('null'::jsonb,'[]'::jsonb)) THEN
   RAISE EXCEPTION 'uncommitted work receipt: drain correlator before upgrade';
 END IF;
 IF EXISTS (SELECT 1 FROM public.alert_state_history
   WHERE changed_event_locators <> '[]'::jsonb) THEN
   RAISE EXCEPTION 'history locators require explicit backfill before upgrade';
 END IF;
 IF EXISTS (SELECT 1 FROM public.rule_group_states
   WHERE state_payload::text ILIKE '%event_id%') OR
   EXISTS (SELECT 1 FROM public.events
   WHERE correlation_details::text ILIKE '%event_id%') THEN
   RAISE EXCEPTION 'JSONB event references require explicit locator backfill before upgrade';
 END IF;
END $preflight$;

ALTER TABLE public.raw_syslogs DROP CONSTRAINT fk_raw_event;
ALTER TABLE public.alert_events DROP CONSTRAINT fk_alert_events_event;
ALTER TABLE public.rule_group_states DROP CONSTRAINT rule_group_states_last_event_id_last_event_timestamp_fkey;
ALTER TABLE public.events RENAME TO events_legacy_n42;

-- LIKE copies column nullability/defaults but deliberately not old PK/indexes.
CREATE TABLE public.events (LIKE public.events_legacy_n42 INCLUDING DEFAULTS);
ALTER TABLE public.events DROP COLUMN event_timestamp;
ALTER TABLE public.events DROP COLUMN raw_payload;
ALTER TABLE public.events DROP COLUMN timestamp_inferred;
ALTER TABLE public.events DROP COLUMN parse_status;
ALTER TABLE public.events DROP COLUMN parse_error;
ALTER TABLE public.events DROP COLUMN schema_version;
ALTER TABLE public.events ALTER COLUMN id SET DEFAULT gen_random_uuid();
ALTER TABLE public.events ALTER COLUMN source_ip DROP NOT NULL;
ALTER TABLE public.events ALTER COLUMN hostname DROP NOT NULL;
ALTER TABLE public.events ALTER COLUMN vendor DROP NOT NULL;
ALTER TABLE public.events ALTER COLUMN message DROP NOT NULL;
ALTER TABLE public.events ALTER COLUMN time_status SET NOT NULL;
ALTER TABLE public.events ALTER COLUMN normalization_status SET NOT NULL;
ALTER TABLE public.events ADD CONSTRAINT pk_events_v2 PRIMARY KEY (id,received_at);
ALTER TABLE public.events ADD CONSTRAINT ck_events_v2_time CHECK
 ((time_status='unknown' AND event_time IS NULL) OR
  (time_status IN ('parsed','inferred') AND event_time IS NOT NULL));
ALTER TABLE public.events ADD CONSTRAINT ck_events_v2_norm CHECK
 (normalization_status IN ('success','partial'));
ALTER TABLE public.events ADD CONSTRAINT ck_events_v2_correlation CHECK
 (correlation_status IN ('pending','processed','skipped','failed'));
ALTER TABLE public.events ADD CONSTRAINT ck_events_v2_json CHECK
 (jsonb_typeof(attributes)='object' AND jsonb_typeof(source_metadata)='object'
  AND jsonb_typeof(correlation_details)='object');
ALTER TABLE public.events ADD CONSTRAINT ck_events_v2_facility CHECK(facility BETWEEN 0 AND 23);
ALTER TABLE public.events ADD CONSTRAINT ck_events_v2_severity CHECK(severity BETWEEN 0 AND 7);
ALTER TABLE public.events ADD CONSTRAINT fk_events_device_v2 FOREIGN KEY(device_id)
 REFERENCES public.devices(id) ON DELETE RESTRICT;
SELECT create_hypertable('public.events','received_at',
 chunk_time_interval=>INTERVAL '1 day',if_not_exists=>TRUE);

INSERT INTO public.events
 (id,received_at,source_ip,hostname,facility,severity,vendor,
  program,mnemonic,category,message,
  event_time,time_status,device_id,event_type,correlation_scope,
  normalization_status,correlation_status,attributes,source_metadata,correlation_details)
SELECT id,received_at,source_ip,hostname,facility,severity,vendor,
 program,mnemonic,category,message,
 CASE WHEN parse_status='fallback' THEN NULL
      WHEN time_status IN ('parsed','inferred') AND event_time IS NOT NULL THEN event_time
      WHEN timestamp_inferred IS FALSE THEN event_timestamp ELSE NULL END,
 CASE WHEN parse_status='fallback' THEN 'unknown'
      WHEN time_status IN ('parsed','inferred') AND event_time IS NOT NULL THEN time_status
      WHEN timestamp_inferred IS FALSE THEN 'parsed' ELSE 'unknown' END,
 device_id,event_type,correlation_scope,
 CASE WHEN parse_status='fallback' THEN 'partial' ELSE normalization_status END,
 CASE WHEN parse_status='fallback' AND correlation_status='pending' THEN 'skipped'
      ELSE correlation_status END,
 attributes,source_metadata,
 CASE WHEN parse_status='fallback' AND correlation_status='pending'
      THEN jsonb_set(correlation_details,'{migration_skip_reason}',
        '"LEGACY_FALLBACK_UNVERIFIED"'::jsonb,true)
      ELSE correlation_details END
FROM public.events_legacy_n42;

ALTER TABLE public.raw_syslogs ADD COLUMN event_received_at TIMESTAMPTZ;
ALTER TABLE public.raw_syslogs ADD COLUMN processing_metadata JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE public.raw_syslogs DROP CONSTRAINT raw_syslogs_ingest_source_check;
ALTER TABLE public.raw_syslogs ADD CONSTRAINT ck_raw_ingest_source_v2 CHECK
 (ingest_source IN ('udp','api','file') OR
  (ingest_source='unknown' AND
   (source_metadata->>'migration'='n42-storage-v2') IS TRUE));
ALTER TABLE public.raw_syslogs ADD CONSTRAINT ck_raw_processing_metadata_v2
 CHECK(jsonb_typeof(processing_metadata)='object');
UPDATE public.raw_syslogs r SET event_received_at=e.received_at
 FROM public.events_legacy_n42 e
 WHERE r.event_id=e.id AND r.event_timestamp=e.event_timestamp;
-- Legacy events may have no raw row: retain the old raw as a creator record.
INSERT INTO public.raw_syslogs
 (raw_payload,received_at,ingest_source,correlation_scope,source_metadata,
  parse_status,parse_error,event_id,event_timestamp)
SELECT e.raw_payload,e.received_at,'unknown',e.correlation_scope,
 jsonb_build_object('migration','n42-storage-v2','original_event_timestamp',e.event_timestamp),
 CASE WHEN e.parse_status='fallback' OR e.normalization_status='partial'
      THEN 'partial' ELSE 'success' END,
 e.parse_error,e.id,e.event_timestamp
FROM public.events_legacy_n42 e
WHERE NOT EXISTS (SELECT 1 FROM public.raw_syslogs r
  WHERE r.event_id=e.id AND r.event_timestamp=e.event_timestamp
    AND r.parse_status IN ('success','partial'));
-- A legacy fallback may already have a creator raw incorrectly labelled success.
UPDATE public.raw_syslogs r SET parse_status='partial'
 FROM public.events_legacy_n42 e
 WHERE r.event_id=e.id AND r.event_timestamp=e.event_timestamp
   AND e.parse_status='fallback' AND r.parse_status='success';
UPDATE public.raw_syslogs r SET event_received_at=e.received_at
 FROM public.events_legacy_n42 e
 WHERE r.event_id=e.id AND r.event_timestamp=e.event_timestamp
   AND r.event_received_at IS NULL;
-- Keep the old parser contract for a future API adapter without putting raw
-- content or compatibility columns back into the normalized events hypertable.
UPDATE public.raw_syslogs r SET processing_metadata = jsonb_set(
 r.processing_metadata,'{legacy_event}',jsonb_build_object(
   'parse_status',e.parse_status,'parse_error',e.parse_error,
   'timestamp_inferred',e.timestamp_inferred,
   'schema_version',e.schema_version,'event_timestamp',e.event_timestamp),true)
 FROM public.events_legacy_n42 e
 WHERE r.event_id=e.id AND r.event_timestamp=e.event_timestamp;
ALTER TABLE public.raw_syslogs DROP CONSTRAINT ck_raw_event_locator;
ALTER TABLE public.raw_syslogs DROP CONSTRAINT ck_raw_parse_link;
DROP INDEX public.uq_raw_creator_per_event;
DROP INDEX public.idx_raw_event_locator;
ALTER TABLE public.raw_syslogs DROP COLUMN event_timestamp;
ALTER TABLE public.raw_syslogs ADD CONSTRAINT ck_raw_event_locator_v2 CHECK
 ((event_id IS NULL)=(event_received_at IS NULL));
ALTER TABLE public.raw_syslogs ADD CONSTRAINT ck_raw_parse_link_v2 CHECK
 ((parse_status IN ('pending','failed') AND event_id IS NULL) OR
  (parse_status IN ('success','partial','reused') AND event_id IS NOT NULL));
ALTER TABLE public.raw_syslogs ADD CONSTRAINT fk_raw_event_v2 FOREIGN KEY
 (event_id,event_received_at) REFERENCES public.events(id,received_at) ON DELETE RESTRICT;
CREATE UNIQUE INDEX uq_raw_creator_per_event ON public.raw_syslogs(event_id,event_received_at)
 WHERE parse_status IN ('success','partial');
CREATE INDEX idx_raw_event_locator ON public.raw_syslogs(event_id,event_received_at)
 WHERE event_id IS NOT NULL;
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

ALTER TABLE public.alert_events ADD COLUMN event_received_at TIMESTAMPTZ;
UPDATE public.alert_events a SET event_received_at=e.received_at
 FROM public.events_legacy_n42 e
 WHERE a.alert_id=e.id AND a.event_timestamp=e.event_timestamp;
ALTER TABLE public.alert_events ALTER COLUMN event_received_at SET NOT NULL;
ALTER TABLE public.alert_events DROP CONSTRAINT pk_incident_events;
ALTER TABLE public.alert_events DROP CONSTRAINT alert_events_incident_id_fkey;
ALTER TABLE public.alert_events DROP CONSTRAINT ck_alert_events_effective_time;
ALTER TABLE public.alert_events ADD COLUMN invalidation_reason TEXT;
UPDATE public.alert_events SET invalidation_reason='LEGACY_CORRECTION_REASON_UNKNOWN'
 WHERE evidence_active=false AND invalidation_reason IS NULL;
ALTER TABLE public.alert_events DROP COLUMN event_timestamp;
ALTER TABLE public.alert_events ADD CONSTRAINT pk_alert_events_v2
 PRIMARY KEY(incident_id,alert_id,event_received_at);
ALTER TABLE public.alert_events ADD CONSTRAINT fk_alert_events_alert_v2 FOREIGN KEY(incident_id)
 REFERENCES public.alerts(id) ON DELETE RESTRICT;
ALTER TABLE public.alert_events ADD CONSTRAINT fk_alert_events_event_v2 FOREIGN KEY
 (alert_id,event_received_at) REFERENCES public.events(id,received_at) ON DELETE RESTRICT;
ALTER TABLE public.alert_events ADD CONSTRAINT ck_alert_events_effective_v2 CHECK
 ((evidence_active AND invalidated_at IS NULL AND invalidation_reason IS NULL) OR
  (NOT evidence_active AND invalidated_at IS NOT NULL AND nullif(invalidation_reason,'') IS NOT NULL));
CREATE INDEX idx_alert_events_event_v2 ON public.alert_events(alert_id,event_received_at);

ALTER TABLE public.rule_group_states ADD COLUMN last_event_received_at TIMESTAMPTZ;
UPDATE public.rule_group_states g SET last_event_received_at=e.received_at
 FROM public.events_legacy_n42 e
 WHERE g.last_event_id=e.id AND g.last_event_timestamp=e.event_timestamp;
ALTER TABLE public.rule_group_states DROP CONSTRAINT rule_group_states_check;
ALTER TABLE public.rule_group_states DROP COLUMN last_event_timestamp;
ALTER TABLE public.rule_group_states ADD CONSTRAINT ck_rule_group_locator_v2 CHECK
 ((last_event_id IS NULL)=(last_event_received_at IS NULL));
ALTER TABLE public.rule_group_states ADD CONSTRAINT fk_rule_group_event_v2 FOREIGN KEY
 (last_event_id,last_event_received_at) REFERENCES public.events(id,received_at) ON DELETE RESTRICT;

ALTER TABLE public.pipeline_runtime_status ADD COLUMN row_version BIGINT NOT NULL DEFAULT 0;
ALTER TABLE public.pipeline_runtime_status ADD CONSTRAINT ck_runtime_version_v2 CHECK(row_version>=0);
UPDATE public.alerts SET evidence='{}'::jsonb WHERE evidence IS NULL;
ALTER TABLE public.alerts ALTER COLUMN evidence SET NOT NULL;

CREATE INDEX idx_events_pending_v2 ON public.events(correlation_scope,received_at,id)
 WHERE correlation_status='pending' AND normalization_status IN ('success','partial');
CREATE INDEX idx_events_device_time_v2 ON public.events(device_id,event_time DESC);
CREATE INDEX idx_events_hostname_time_v2 ON public.events(hostname,event_time DESC);

DO $validate$
BEGIN
 IF (SELECT count(*) FROM public.events)<>(SELECT count(*) FROM public.events_legacy_n42) THEN
  RAISE EXCEPTION 'event count changed during migration';
 END IF;
 IF EXISTS (SELECT 1 FROM public.events_legacy_n42 old LEFT JOIN public.events new
  ON new.id=old.id AND new.received_at=old.received_at WHERE new.id IS NULL) THEN
  RAISE EXCEPTION 'event locator lost during migration';
 END IF;
END $validate$;
DROP TABLE public.events_legacy_n42;
COMMIT;
