-- Execute on an isolated freshly bootstrapped database. All sample rows roll back.
BEGIN;
DO $verify$
DECLARE
 e UUID := gen_random_uuid(); e2 UUID := gen_random_uuid();
 a UUID := gen_random_uuid(); a2 UUID := gen_random_uuid(); r UUID := gen_random_uuid();
 raw UUID := gen_random_uuid(); raw2 UUID := gen_random_uuid();
 ts TIMESTAMPTZ := '2050-01-01 00:00:00+00';
 rejected BOOLEAN;
BEGIN
 IF (SELECT array_agg(table_name::text ORDER BY table_name) FROM information_schema.tables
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
 INSERT INTO rules(id,rule_key,version,name,definition)
 VALUES(r,'n42-v2-'||r::text,'v1','test','{}'::jsonb);
 INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source)
 VALUES(raw,'raw first',ts,'udp'),(raw2,'second receipt',ts+INTERVAL '2 seconds','udp');
 rejected:=false;
 BEGIN
   INSERT INTO raw_syslogs(raw_payload,ingest_source)
   VALUES('unknown source is not valid for new receipts','unknown');
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'unknown ingest source accepted'; END IF;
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
   VALUES('wrong scope','udp','replay','reused',e,ts);
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'raw linked across scopes'; END IF;
 INSERT INTO rule_group_states(rule_id,correlation_scope,group_values,state_schema_version,
   state_payload,checkpoint_version,last_event_id,last_event_received_at)
 VALUES(r,'live','{}',1,'{}',0,e,ts);
 rejected:=false;
 BEGIN UPDATE rule_group_states SET correlation_scope='replay' WHERE rule_id=r;
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'checkpoint linked across scopes'; END IF;
 UPDATE rules SET enabled=true,activated_at=now() WHERE id=r;
 rejected:=false;
 BEGIN UPDATE rules SET definition='{"changed":true}' WHERE id=r;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'rule revision content changed'; END IF;
 INSERT INTO alerts(id,incident_name,rule_key,rule_version,hostname,root_cause_type,
   severity,first_seen,last_seen)
 VALUES(a,'test','n42-v2-'||r::text,'v1','lab','LINK_FLAP',3,ts,ts);
 INSERT INTO alerts(id,incident_name,rule_key,rule_version,hostname,root_cause_type,
   severity,first_seen,last_seen)
 VALUES(a2,'second group','n42-v2-'||r::text,'v1','lab','LINK_FLAP',3,ts,ts);
 IF (SELECT count(*) FROM alerts WHERE id IN (a,a2)
     AND signal_status='active' AND workflow_status='new')<>2 THEN
   RAISE EXCEPTION 'alert lifecycle defaults not applied';
 END IF;
 rejected:=false;
 BEGIN UPDATE alerts SET status='CLOSED',workflow_status='closed' WHERE id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'active alert closed without recovery'; END IF;
 rejected:=false;
 BEGIN UPDATE alerts SET status='CLOSED' WHERE id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'legacy and current closed status disagree'; END IF;
 UPDATE alerts SET status='CLOSED',signal_status='recovered',workflow_status='closed' WHERE id=a2;
 IF NOT EXISTS (SELECT 1 FROM alerts WHERE id=a2
   AND signal_status='recovered' AND workflow_status='closed') THEN
   RAISE EXCEPTION 'recovered alert could not be closed';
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
 BEGIN UPDATE alerts SET rule_version=NULL WHERE id=a;
 EXCEPTION WHEN not_null_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'alert without rule revision accepted'; END IF;
 rejected:=false;
 BEGIN UPDATE alerts SET last_seen=first_seen-INTERVAL '1 second' WHERE id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'alert accepted with inverted first_seen and last_seen'; END IF;
 INSERT INTO alert_events(incident_id,alert_id,event_received_at)
 VALUES(a,e,ts),(a,e2,ts+INTERVAL '2 seconds'),(a2,e,ts);
 IF (SELECT count(*) FROM alert_events WHERE incident_id=a)<>2 OR
    (SELECT count(*) FROM alert_events WHERE alert_id=e)<>2 THEN
   RAISE EXCEPTION 'multi-event/multi-group evidence broken';
 END IF;
 rejected:=false;
 BEGIN INSERT INTO alert_events(incident_id,alert_id,event_received_at) VALUES(a,e,ts);
 EXCEPTION WHEN unique_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'duplicate evidence accepted'; END IF;
 rejected:=false;
 BEGIN INSERT INTO alert_events(incident_id,alert_id,event_received_at)
   VALUES(a,gen_random_uuid(),ts);
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'missing event locator accepted'; END IF;
 -- A failed second write must roll back the first write in the same subtransaction.
 BEGIN
   INSERT INTO alert_events(incident_id,alert_id,event_received_at)
   VALUES(a2,e2,ts+INTERVAL '2 seconds');
   INSERT INTO alert_events(incident_id,alert_id,event_received_at)
   VALUES(a2,e2,ts+INTERVAL '2 seconds');
 EXCEPTION WHEN unique_violation THEN NULL;
 END;
 IF (SELECT count(*) FROM alert_events WHERE incident_id=a2)<>1 THEN
   RAISE EXCEPTION 'partial evidence write survived rollback';
 END IF;
 rejected:=false;
 BEGIN
   UPDATE alert_events SET evidence_active=false,invalidated_at=now() WHERE incident_id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'missing correction reason accepted'; END IF;
 rejected:=false;
 BEGIN
   UPDATE alert_events SET evidence_active=false,invalidated_at=now(),invalidation_reason=E' \t '
   WHERE incident_id=a;
 EXCEPTION WHEN check_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'blank correction reason accepted'; END IF;
 UPDATE alert_events SET evidence_active=false,invalidated_at=now(),
   invalidation_reason='CORRECTION' WHERE incident_id=a;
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
 BEGIN DELETE FROM raw_syslogs WHERE raw_id=raw;
 EXCEPTION WHEN foreign_key_violation THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'creator deleted while event still exists'; END IF;
END $verify$;
ROLLBACK;
