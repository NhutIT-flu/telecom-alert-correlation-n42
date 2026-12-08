-- Run with psql on a disposable DB created from init-db.sql. This test commits fixture data.
\set ON_ERROR_STOP on

INSERT INTO public.raw_syslogs(raw_payload,received_at,ingest_source)
VALUES ('commit verification','2051-01-01 00:00:00+00','udp') RETURNING raw_id \gset

BEGIN;
INSERT INTO public.events(received_at,creator_raw_id,time_status,normalization_status)
VALUES ('2051-01-01 00:00:00+00',:'raw_id','unknown','success')
RETURNING id AS event_id \gset
UPDATE public.raw_syslogs SET parse_status='success',event_id=:'event_id',event_received_at=received_at
WHERE raw_id=:'raw_id';
COMMIT;

-- Dividing by zero fails the test if the persisted row is missing or has no registered chunk.
SELECT 1 / count(*) AS committed_in_chunk
FROM public.events e
JOIN timescaledb_information.chunks c
  ON e.tableoid=to_regclass(format('%I.%I',c.chunk_schema,c.chunk_name))
WHERE e.id=:'event_id' AND c.hypertable_schema='public' AND c.hypertable_name='events';

SELECT gen_random_uuid() AS orphan_id \gset
BEGIN;
INSERT INTO public.events(id,received_at,creator_raw_id,time_status,normalization_status)
VALUES (:'orphan_id','2051-01-03 00:00:00+00',gen_random_uuid(),'unknown','success');
\set ON_ERROR_STOP off
COMMIT;
\set failed_commit_state :SQLSTATE
\set ON_ERROR_STOP on
SELECT 1 / CASE WHEN :'failed_commit_state'='23503' AND NOT EXISTS (
  SELECT FROM public.events WHERE id=:'orphan_id'
) THEN 1 ELSE 0 END AS orphan_commit_rejected;

INSERT INTO public.raw_syslogs(raw_payload,received_at,ingest_source)
VALUES ('parse mismatch verification','2051-01-05 00:00:00+00','udp') RETURNING raw_id AS mismatch_raw \gset
BEGIN;
INSERT INTO public.events(received_at,creator_raw_id,time_status,normalization_status)
VALUES ('2051-01-05 00:00:00+00',:'mismatch_raw','unknown','success') RETURNING id AS mismatch_event \gset
UPDATE public.raw_syslogs SET parse_status='partial',event_id=:'mismatch_event',event_received_at=received_at
WHERE raw_id=:'mismatch_raw';
\set ON_ERROR_STOP off
COMMIT;
\set failed_commit_state :SQLSTATE
\set ON_ERROR_STOP on
SELECT 1 / CASE WHEN :'failed_commit_state'='23503' AND NOT EXISTS (
  SELECT FROM public.events WHERE id=:'mismatch_event'
) AND EXISTS (
  SELECT FROM public.raw_syslogs WHERE raw_id=:'mismatch_raw' AND parse_status='pending'
) THEN 1 ELSE 0 END AS mismatched_parse_status_commit_rejected;

INSERT INTO public.raw_syslogs(raw_payload,received_at,ingest_source,correlation_scope)
VALUES ('scope mismatch verification','2051-01-07 00:00:00+00','udp','replay:verify')
RETURNING raw_id AS replay_raw \gset
BEGIN;
INSERT INTO public.events(received_at,creator_raw_id,time_status,normalization_status)
VALUES ('2051-01-07 00:00:00+00',:'replay_raw','unknown','success') RETURNING id AS cross_scope_event \gset
\set ON_ERROR_STOP off
COMMIT;
\set failed_commit_state :SQLSTATE
\set ON_ERROR_STOP on
SELECT 1 / CASE WHEN :'failed_commit_state'='23503' AND NOT EXISTS (
  SELECT FROM public.events WHERE id=:'cross_scope_event'
) THEN 1 ELSE 0 END AS cross_scope_creator_commit_rejected;

INSERT INTO public.rules(rule_key,version,name,definition)
VALUES ('commit-verify','v1','lab','{}');
BEGIN;
INSERT INTO public.alerts(incident_name,rule_key,rule_version,hostname,root_cause_type,severity,first_seen,last_seen,group_values,correlation_scope)
VALUES ('missing evidence','commit-verify','v1','lab','lab',1,'2051-01-01','2051-01-01','{"group":1}','live')
RETURNING id AS incomplete_alert \gset
\set ON_ERROR_STOP off
COMMIT;
\set failed_commit_state :SQLSTATE
\set ON_ERROR_STOP on
SELECT 1 / CASE WHEN :'failed_commit_state'='23514' AND NOT EXISTS (
  SELECT FROM public.alerts WHERE id=:'incomplete_alert'
) THEN 1 ELSE 0 END AS incomplete_alert_commit_rejected;

BEGIN;
INSERT INTO public.alerts(incident_name,rule_key,rule_version,hostname,root_cause_type,severity,first_seen,last_seen,group_values,correlation_scope)
VALUES ('with evidence','commit-verify','v1','lab','lab',1,'2051-01-01','2051-01-01','{"group":1}','live') RETURNING id AS valid_alert \gset
INSERT INTO public.alert_events(alert_id,event_id,event_received_at,correlation_scope)
VALUES (:'valid_alert',:'event_id','2051-01-01 00:00:00+00','live');
COMMIT;
SELECT 1 / count(*) AS complete_alert_committed FROM public.alert_evidence_counts
WHERE alert_id=:'valid_alert' AND current_evidence_count=1 AND current_trigger_count=1;
