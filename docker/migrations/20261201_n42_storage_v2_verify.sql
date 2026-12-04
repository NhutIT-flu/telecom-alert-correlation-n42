-- Execute on an isolated freshly bootstrapped database. All sample rows roll back.
BEGIN;
DO $verify$
DECLARE
 e UUID := gen_random_uuid(); e2 UUID := gen_random_uuid();
 a UUID := gen_random_uuid(); a2 UUID := gen_random_uuid(); r UUID := gen_random_uuid();
 replay_alert UUID := gen_random_uuid();
 raw UUID := gen_random_uuid(); raw2 UUID := gen_random_uuid();
 ts TIMESTAMPTZ := '2050-01-01 00:00:00+00';
 rejected BOOLEAN;
BEGIN
 IF (SELECT array_agg(table_name::text ORDER BY table_name COLLATE "C") FROM information_schema.tables
     WHERE table_schema='public' AND table_type='BASE TABLE') IS DISTINCT FROM ARRAY[
   'alert_events','alert_state_history','alerts','devices','events','pipeline_runtime_status',
   'raw_syslogs','rule_group_states','rules'] THEN
   RAISE EXCEPTION 'unexpected public tables after clean bootstrap';
 END IF;
 IF NOT EXISTS (SELECT 1 FROM timescaledb_information.dimensions
   WHERE hypertable_name='events' AND column_name='received_at') THEN
   RAISE EXCEPTION 'events is not partitioned by received_at';
 END IF;
 IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='events'
   AND column_name IN ('raw_payload','event_timestamp')) THEN
   RAISE EXCEPTION 'legacy event columns remain';
 END IF;
 IF (SELECT count(*) FROM information_schema.columns
     WHERE table_schema='public' AND table_name='alerts'
       AND column_name IN ('signal_status','workflow_status')
       AND is_nullable='NO')<>2 THEN
   RAISE EXCEPTION 'alert lifecycle columns are missing or nullable';
 END IF;
 IF NOT EXISTS (SELECT 1 FROM pg_constraint
   WHERE conrelid='public.alerts'::regclass
     AND conname='ck_alert_close_requires_recovery' AND contype='c') THEN
   RAISE EXCEPTION 'alert close requires recovery constraint missing';
 END IF;
 INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,definition)
 VALUES(r,'n42-v2-'||r::text,'v1','test','lab-handler','v1','{}'::jsonb);
 INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source)
 VALUES(raw,'raw first',ts,'udp'),(raw2,'second receipt',ts+INTERVAL '2 seconds','udp');
 rejected:=false;
 BEGIN
   INSERT INTO raw_syslogs(raw_payload,ingest_source)
   VALUES('unknown source is not valid for new receipts','unknown');
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'unknown ingest source accepted'; END IF;
 rejected:=false;
 BEGIN
   INSERT INTO raw_syslogs(raw_payload,ingest_source,parse_status,parse_error)
   VALUES('failed receipt','udp','failed',' ');
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'failed raw accepted without reason'; END IF;
 INSERT INTO raw_syslogs(raw_payload,ingest_source,parse_status,parse_error)
 VALUES('failed receipt','udp','failed','missing facility');
 INSERT INTO events(id,received_at,creator_raw_id,event_time,time_status,normalization_status,
   source_ip,hostname,vendor,message)
 VALUES(e,ts,raw,NULL,'unknown','success','192.0.2.1','lab','lab','normalized');
 INSERT INTO events(id,received_at,creator_raw_id,event_time,time_status,normalization_status,
   source_ip,hostname,vendor,message)
 VALUES(e2,ts+INTERVAL '2 seconds',raw2,ts,'parsed','success','192.0.2.1','lab','lab','second');
 UPDATE raw_syslogs SET parse_status='success',event_id=e,event_received_at=ts WHERE raw_id=raw;
 UPDATE raw_syslogs SET parse_status='success',event_id=e2,event_received_at=ts+INTERVAL '2 seconds'
 WHERE raw_id=raw2;
 SET CONSTRAINTS ALL IMMEDIATE;
 rejected:=false;
 BEGIN UPDATE events SET time_status='parsed' WHERE id=e AND received_at=ts;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'parsed event accepted without event_time'; END IF;
 rejected:=false;
 BEGIN UPDATE events SET attributes='[]' WHERE id=e AND received_at=ts;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'event attributes array accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE raw_syslogs SET event_received_at=NULL WHERE raw_id=raw;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'partial raw locator accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE raw_syslogs SET parse_status='pending' WHERE raw_id=raw;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'pending raw with event locator accepted'; END IF;
 rejected:=false;
 BEGIN
   INSERT INTO events(received_at,creator_raw_id,time_status,normalization_status)
   VALUES(ts,gen_random_uuid(),'unknown','success');
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'event without creator accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE raw_syslogs SET parse_status='partial' WHERE raw_id=raw;
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'creator status mismatch accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE raw_syslogs SET raw_payload='changed' WHERE raw_id=raw;
 EXCEPTION WHEN raise_exception THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'raw content changed after commit'; END IF;
 rejected:=false;
 BEGIN
   INSERT INTO raw_syslogs(raw_payload,received_at,ingest_source,parse_status,event_id,event_received_at)
   VALUES('duplicate creator',ts,'udp','success',e,ts);
 EXCEPTION WHEN unique_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'duplicate creator accepted'; END IF;
 INSERT INTO raw_syslogs(raw_payload,ingest_source,parse_status,event_id,event_received_at)
 VALUES('retransmission','udp','reused',e,ts);
 rejected:=false;
 BEGIN
   INSERT INTO raw_syslogs(raw_payload,ingest_source,parse_status,event_id,event_received_at)
   VALUES('wrong locator','udp','reused',e,ts+INTERVAL '1 second');
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'invalid locator accepted'; END IF;
 rejected:=false;
 BEGIN
   INSERT INTO raw_syslogs(raw_payload,received_at,ingest_source,parse_status,event_id,event_received_at)
   VALUES('wrong creator time',ts+INTERVAL '1 second','udp','success',e,ts);
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'creator with wrong received_at accepted'; END IF;
 rejected:=false;
 BEGIN
   INSERT INTO raw_syslogs(raw_payload,ingest_source,correlation_scope,parse_status,event_id,event_received_at)
   VALUES('wrong scope','udp','replay:verify','reused',e,ts);
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'raw linked across scopes'; END IF;
 INSERT INTO rule_group_states(rule_id,correlation_scope,group_values,state_schema_version,
   state_payload,checkpoint_version,last_event_id,last_event_received_at)
 VALUES(r,'live','{}',1,'{}',0,e,ts);
 rejected:=false;
 BEGIN UPDATE rule_group_states SET last_event_id=NULL WHERE rule_id=r;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'partial checkpoint locator accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE rule_group_states SET correlation_scope='replay:verify' WHERE rule_id=r;
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'checkpoint linked across scopes'; END IF;
 rejected:=false;
 BEGIN UPDATE rule_group_states SET correlation_scope='liv' WHERE rule_id=r;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'mistyped scope accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE rules SET enabled=true WHERE id=r;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'enabled rule accepted without activation timestamp'; END IF;
 rejected:=false;
 BEGIN
   INSERT INTO rules(rule_key,version,name,definition,enabled,activated_at)
   VALUES('n42-v2-'||r::text,'unassigned','test','{}',true,now());
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'enabled rule accepted without handler'; END IF;
 rejected:=false;
 BEGIN
   INSERT INTO rules(rule_key,version,name,handler_key,definition,enabled,activated_at)
   VALUES('n42-v2-'||r::text,'no-handler-version','test','lab-handler','{}',true,now());
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'enabled rule accepted without handler revision'; END IF;
 UPDATE rules SET enabled=true,activated_at=now() WHERE id=r;
 rejected:=false;
 BEGIN
   INSERT INTO rules(rule_key,version,name,handler_key,handler_revision,definition,enabled,activated_at)
   VALUES('n42-v2-'||r::text,'v2','test','lab-handler','v2','{}',true,now());
 EXCEPTION WHEN unique_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'two enabled revisions accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE rules SET definition='{"changed":true}' WHERE id=r;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'rule revision content changed'; END IF;
 SET CONSTRAINTS ck_alert_event_count_from_alert,ck_alert_event_count_from_link DEFERRED;
 rejected:=false;
 BEGIN
   INSERT INTO alerts(incident_name,rule_key,rule_version,hostname,root_cause_type,
     severity,first_seen,last_seen,group_values)
   VALUES('missing scope','n42-v2-'||r::text,'v1','lab','LINK_FLAP',3,ts,ts,'{"group":"missing"}');
 EXCEPTION WHEN not_null_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'alert accepted without explicit scope'; END IF;
 INSERT INTO alerts(id,incident_name,rule_key,rule_version,hostname,root_cause_type,
   severity,first_seen,last_seen,event_count,updated_at,group_values,correlation_scope,state_version)
 VALUES(a,'test','n42-v2-'||r::text,'v1','lab','LINK_FLAP',3,ts,ts,2,'2000-01-01T00:00:00Z','{"group":1}','live',42);
 IF (SELECT state_version FROM alerts WHERE id=a) IS DISTINCT FROM 1::bigint THEN
   RAISE EXCEPTION 'initial alert version can be overridden';
 END IF;
 INSERT INTO alerts(id,incident_name,rule_key,rule_version,hostname,root_cause_type,
   severity,first_seen,last_seen,group_values,correlation_scope)
 VALUES(a2,'second group','n42-v2-'||r::text,'v1','lab','LINK_FLAP',3,ts,ts,'{"group":2}','live');
 rejected:=false;
 BEGIN
   INSERT INTO alerts(incident_name,rule_key,rule_version,hostname,root_cause_type,
     severity,first_seen,last_seen,group_values,correlation_scope)
   VALUES('duplicate','n42-v2-'||r::text,'v1','lab','LINK_FLAP',3,ts,ts,'{"group":1}','live');
 EXCEPTION WHEN unique_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'duplicate unclosed alert in same group accepted'; END IF;
 INSERT INTO alerts(id,incident_name,rule_key,rule_version,hostname,root_cause_type,
   severity,first_seen,last_seen,group_values,correlation_scope)
 VALUES(replay_alert,'replay','n42-v2-'||r::text,'v1','lab','LINK_FLAP',3,ts,ts,'{"group":1}','replay:verify');
 rejected:=false;
 BEGIN
   INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope)
   VALUES(replay_alert,e,ts,'replay:verify');
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'cross-scope evidence accepted'; END IF;
 DELETE FROM alerts WHERE id=replay_alert;
 IF (SELECT count(*) FROM alerts WHERE id IN (a,a2)
     AND signal_status='active' AND workflow_status='new' AND status='OPEN')<>2 THEN
   RAISE EXCEPTION 'alert lifecycle defaults not applied';
 END IF;
 rejected:=false;
 BEGIN UPDATE alerts SET workflow_status='closed' WHERE id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'active alert closed without recovery'; END IF;
 UPDATE alerts SET last_seen=ts+INTERVAL '1 second' WHERE id=a AND state_version=1;
 -- ACK uses the current locked row even though its UI snapshot predated last_seen.
 PERFORM 1 FROM alerts WHERE id=a FOR UPDATE;
 UPDATE alerts SET workflow_status='acknowledged' WHERE id=a AND workflow_status='new';
 IF (SELECT updated_at FROM alerts WHERE id=a) IS DISTINCT FROM statement_timestamp() THEN
   RAISE EXCEPTION 'alert updated_at not refreshed';
 END IF;
 IF (SELECT state_version FROM alerts WHERE id=a) IS DISTINCT FROM 3::bigint THEN
   RAISE EXCEPTION 'alert snapshot version not advanced';
 END IF;
 UPDATE alerts SET workflow_status='new' WHERE id=a AND state_version=1;
 IF FOUND THEN RAISE EXCEPTION 'stale version updated alert'; END IF;
 rejected:=false;
 BEGIN UPDATE alerts SET root_cause_alert_id=gen_random_uuid() WHERE id=a;
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'missing root-cause alert accepted'; END IF;
 IF (SELECT status FROM alerts WHERE id=a) IS DISTINCT FROM 'INVESTIGATING' THEN
   RAISE EXCEPTION 'acknowledged active alert did not project to INVESTIGATING';
 END IF;
 UPDATE alerts SET signal_status='recovered' WHERE id=a;
 IF (SELECT status FROM alerts WHERE id=a) IS DISTINCT FROM 'RESOLVED' THEN
   RAISE EXCEPTION 'recovered alert did not project to RESOLVED';
 END IF;
 rejected:=false;
 BEGIN UPDATE alerts SET signal_status=NULL WHERE id=a2;
 EXCEPTION WHEN not_null_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'null signal status accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE alerts SET workflow_status='invalid' WHERE id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'invalid workflow status accepted'; END IF;
 rejected:=false;
 BEGIN
   INSERT INTO alerts(incident_name,rule_key,rule_version,hostname,root_cause_type,
     severity,first_seen,last_seen,group_values,correlation_scope)
   VALUES('missing revision','n42-v2-'||r::text,NULL,'lab','LINK_FLAP',3,ts,ts,'{"group":3}','live');
 EXCEPTION WHEN not_null_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'alert without rule revision accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE alerts SET last_seen=first_seen-INTERVAL '1 second' WHERE id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'alert accepted with inverted first_seen and last_seen'; END IF;
 rejected:=false;
 BEGIN
   INSERT INTO alert_state_history(alert_id,state_version,effective_at,decision_source,reason_code,before_state,after_state)
   SELECT id,state_version,ts,'client','VERIFY','{}','{}' FROM alerts WHERE id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'unknown decision source accepted'; END IF;
 INSERT INTO alert_state_history(alert_id,state_version,effective_at,decision_source,reason_code,before_state,after_state)
 SELECT id,state_version,ts,'syslog','VERIFY','{}','{"signal_status":"recovered"}' FROM alerts WHERE id=a;
 rejected:=false;
 BEGIN
   INSERT INTO alert_state_history(alert_id,state_version,effective_at,decision_source,reason_code,before_state,after_state)
   SELECT id,state_version,ts,'syslog','DUPLICATE','{}','{}' FROM alerts WHERE id=a;
 EXCEPTION WHEN unique_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'duplicate history version accepted'; END IF;
 rejected:=false;
 BEGIN DELETE FROM alert_state_history WHERE alert_id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'alert history deletion accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE alert_state_history SET reason_code='CHANGED' WHERE alert_id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'alert history update accepted'; END IF;
 INSERT INTO pipeline_runtime_status(component,correlation_scope,status)
 VALUES('verify-'||r::text,'live','healthy');
 rejected:=false;
 BEGIN UPDATE pipeline_runtime_status SET row_version=-1 WHERE component='verify-'||r::text;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'negative runtime row version accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE pipeline_runtime_status SET details='[]' WHERE component='verify-'||r::text;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'runtime details array accepted'; END IF;
 rejected:=false;
 BEGIN INSERT INTO alert_events(alert_id,event_id,event_received_at) VALUES(a,e,ts);
 EXCEPTION WHEN not_null_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'evidence accepted without explicit scope'; END IF;
 INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope)
 VALUES(a,e,ts,'live'),(a,e2,ts+INTERVAL '2 seconds','live'),(a2,e,ts,'live');
 SET CONSTRAINTS ck_alert_event_count_from_alert,ck_alert_event_count_from_link IMMEDIATE;
 rejected:=false;
 BEGIN UPDATE alerts SET event_count=3 WHERE id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'event_count accepted without matching evidence'; END IF;
 rejected:=false;
 BEGIN UPDATE alerts SET event_count=1 WHERE id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'event_count decreased'; END IF;
 rejected:=false;
 BEGIN UPDATE alert_events SET relation_type='' WHERE alert_id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'empty relation_type accepted'; END IF;
 IF (SELECT count(*) FROM alert_events WHERE alert_id=a)<>2 OR
    (SELECT count(*) FROM alert_events WHERE event_id=e)<>2 THEN
   RAISE EXCEPTION 'multi-event/multi-group evidence broken';
 END IF;
 rejected:=false;
 BEGIN INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope) VALUES(a,e,ts,'live');
 EXCEPTION WHEN unique_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'duplicate evidence accepted'; END IF;
 rejected:=false;
 BEGIN INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope)
   VALUES(a,gen_random_uuid(),ts,'live');
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'missing event locator accepted'; END IF;
 -- A failed second write must roll back the first write in the same subtransaction.
 BEGIN
   SET CONSTRAINTS ck_alert_event_count_from_alert,ck_alert_event_count_from_link DEFERRED;
   INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope)
   VALUES(a2,e2,ts+INTERVAL '2 seconds','live');
   INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope)
   VALUES(a2,e2,ts+INTERVAL '2 seconds','live');
 EXCEPTION WHEN unique_violation THEN NULL;
 END;
 IF (SELECT count(*) FROM alert_events WHERE alert_id=a2)<>1 THEN
   RAISE EXCEPTION 'partial evidence write survived rollback';
 END IF;
 UPDATE alerts SET signal_status='recovered',workflow_status='closed' WHERE id=a2;
 IF NOT EXISTS (SELECT FROM alerts WHERE id=a2 AND status='CLOSED') THEN
   RAISE EXCEPTION 'recovered alert could not be closed';
 END IF;
 INSERT INTO alert_state_history(alert_id,state_version,effective_at,actor,reason_code,before_state,after_state)
 SELECT id,state_version,ts,'lab-user','CLOSE','{"workflow_status":"new"}','{"workflow_status":"closed"}'
 FROM alerts WHERE id=a2;
 rejected:=false;
 BEGIN UPDATE alerts SET summary='changed after close' WHERE id=a2;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'closed alert updated'; END IF;
 rejected:=false;
 BEGIN DELETE FROM alerts WHERE id=a2;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'closed alert deleted'; END IF;
 rejected:=false;
 BEGIN UPDATE alert_events SET matched_at=now() WHERE alert_id=a2;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'closed alert evidence updated'; END IF;
 rejected:=false;
 BEGIN INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope) VALUES(a2,e2,ts+INTERVAL '2 seconds','live');
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'evidence added to closed alert'; END IF;
 SET CONSTRAINTS ck_alert_event_count_from_alert,ck_alert_event_count_from_link DEFERRED;
 WITH next_alert AS (
   INSERT INTO alerts(incident_name,rule_key,rule_version,hostname,root_cause_type,
     severity,first_seen,last_seen,group_values,correlation_scope)
   VALUES('new episode','n42-v2-'||r::text,'v1','lab','LINK_FLAP',3,ts,ts,'{"group":2}','live')
   RETURNING id
 )
 INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope)
 SELECT id,e2,ts+INTERVAL '2 seconds','live' FROM next_alert;
 SET CONSTRAINTS ck_alert_event_count_from_alert,ck_alert_event_count_from_link IMMEDIATE;
 rejected:=false;
 BEGIN
   UPDATE alert_events SET evidence_active=false,invalidated_at=now() WHERE alert_id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'missing correction reason accepted'; END IF;
 rejected:=false;
 BEGIN
   UPDATE alert_events SET evidence_active=false,invalidated_at=now(),invalidation_reason=E' \t '
   WHERE alert_id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'blank correction reason accepted'; END IF;
 UPDATE alert_events SET evidence_active=false,invalidated_at=now(),
   invalidation_reason='CORRECTION' WHERE alert_id=a;
 IF NOT EXISTS (SELECT FROM alert_evidence_counts
   WHERE alert_id=a AND current_evidence_count=0 AND current_trigger_count=0)
   OR (SELECT event_count FROM alerts WHERE id=a)<>2 THEN
   RAISE EXCEPTION 'correction did not preserve historical count and clear current counts';
 END IF;
 rejected:=false;
 BEGIN DELETE FROM alerts WHERE id=a;
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'evidence cascaded on alert delete'; END IF;
 rejected:=false;
 BEGIN DELETE FROM events WHERE id=e AND received_at=ts;
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'referenced event deleted'; END IF;
 rejected:=false;
 BEGIN DELETE FROM raw_syslogs WHERE event_id=e AND parse_status='reused';
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'reused raw deleted'; END IF;
 rejected:=false;
 BEGIN TRUNCATE public.raw_syslogs CASCADE;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'TRUNCATE removed raw receipts'; END IF;
 rejected:=false;
 BEGIN TRUNCATE public.alert_state_history;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'TRUNCATE removed alert history'; END IF;
END $verify$;
ROLLBACK;
