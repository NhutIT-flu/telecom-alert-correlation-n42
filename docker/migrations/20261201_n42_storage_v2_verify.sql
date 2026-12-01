-- Execute on an isolated upgraded database. All sample rows roll back.
BEGIN;
DO $verify$
DECLARE
 e UUID := gen_random_uuid(); e2 UUID := gen_random_uuid();
 a UUID := gen_random_uuid(); a2 UUID := gen_random_uuid(); r UUID := gen_random_uuid();
 raw UUID := gen_random_uuid(); ts TIMESTAMPTZ := '2050-01-01 00:00:00+00';
 rejected BOOLEAN;
BEGIN
 IF (SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_name IN
 ('devices','raw_syslogs','events','rules','alerts','alert_events','alert_state_history','rule_group_states','pipeline_runtime_status'))<>9 THEN
   RAISE EXCEPTION 'nine-table storage contract missing';
 END IF;
 IF NOT EXISTS (SELECT 1 FROM timescaledb_information.dimensions
   WHERE hypertable_name='events' AND column_name='received_at') THEN
   RAISE EXCEPTION 'events is not partitioned by received_at';
 END IF;
 IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='events'
   AND column_name IN ('raw_payload','event_timestamp')) THEN
   RAISE EXCEPTION 'legacy event columns remain';
 END IF;
 INSERT INTO rules(id,rule_key,version,name,definition)
 VALUES(r,'n42-v2-'||r::text,'v1','test','{}'::jsonb);
 INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source)
 VALUES(raw,'raw first',ts,'udp');
 INSERT INTO events(id,received_at,event_time,time_status,normalization_status,
   source_ip,hostname,vendor,message)
 VALUES(e,ts,NULL,'unknown','success','192.0.2.1','lab','lab','normalized');
 INSERT INTO events(id,received_at,event_time,time_status,normalization_status,
   source_ip,hostname,vendor,message)
 VALUES(e2,ts+INTERVAL '2 seconds',ts,'parsed','success','192.0.2.1','lab','lab','second');
 UPDATE raw_syslogs SET parse_status='success',event_id=e,event_received_at=ts WHERE raw_id=raw;
 rejected:=false;
 BEGIN UPDATE raw_syslogs SET raw_payload='changed' WHERE raw_id=raw;
 EXCEPTION WHEN raise_exception THEN rejected:=true;
 END;
 IF NOT rejected THEN RAISE EXCEPTION 'raw content changed after commit'; END IF;
 rejected:=false;
 BEGIN
   INSERT INTO raw_syslogs(raw_payload,ingest_source,parse_status,event_id,event_received_at)
   VALUES('duplicate creator','udp','partial',e,ts);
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
 INSERT INTO alerts(id,incident_name,rule_key,rule_version,hostname,root_cause_type,
   severity,first_seen,last_seen)
 VALUES(a,'test','n42-v2-'||r::text,'v1','lab','LINK_FLAP',3,ts,ts);
 INSERT INTO alerts(id,incident_name,rule_key,rule_version,hostname,root_cause_type,
   severity,first_seen,last_seen)
 VALUES(a2,'second group','n42-v2-'||r::text,'v1','lab','LINK_FLAP',3,ts,ts);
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
END $verify$;
ROLLBACK;
