-- Historical N42 storage verification: run before 20261201_n42_storage_v2.sql only.
-- Run on isolated PostgreSQL/TimescaleDB after both 20261130 migrations.
-- Test data is synthetic and rolled back.
BEGIN;
DO $verify$
DECLARE
    test_event UUID := gen_random_uuid();
    test_rule UUID := gen_random_uuid();
    test_device UUID := gen_random_uuid();
    test_time TIMESTAMPTZ := '2050-02-01 00:00:00+00';
    test_key VARCHAR(100) := 'n42-storage-' || gen_random_uuid()::text;
    rejected BOOLEAN := FALSE;
BEGIN
    IF (SELECT count(*) FROM information_schema.tables
        WHERE table_schema='public' AND table_name IN
        ('raw_syslogs','devices','events','rules','alerts','alert_events',
         'alert_state_history','rule_group_states','pipeline_runtime_status')) <> 9 THEN
        RAISE EXCEPTION 'storage contract does not have nine tables';
    END IF;
    INSERT INTO devices(id,hostname) VALUES (test_device,test_key);
    INSERT INTO rules(id,rule_key,version,name,definition)
        VALUES (test_rule,test_key,'v1','synthetic','{}'::jsonb);
    INSERT INTO raw_syslogs(raw_payload,received_at,ingest_source,source_metadata)
        VALUES ('synthetic',test_time,'udp','{}'::jsonb);
    INSERT INTO events(id,event_timestamp,received_at,source_ip,hostname,vendor,
        message,raw_payload,event_time,time_status,device_id,event_type,
        normalization_status,attributes,source_metadata)
        VALUES (test_event,test_time,test_time,'192.0.2.1',test_key,'lab',
        'synthetic','synthetic',test_time,'parsed',test_device,'interface_state_change',
        'success','{}'::jsonb,'{}'::jsonb);
    INSERT INTO raw_syslogs(raw_payload,received_at,ingest_source,
        parse_status,event_id,event_timestamp)
        VALUES ('synthetic creator',test_time,'udp','success',test_event,test_time),
               ('synthetic retry',test_time,'udp','reused',test_event,test_time);
    rejected := FALSE;
    BEGIN
        INSERT INTO raw_syslogs(raw_payload,ingest_source,parse_status,event_id,event_timestamp)
            VALUES ('duplicate creator','udp','partial',test_event,test_time);
    EXCEPTION WHEN unique_violation THEN rejected := TRUE;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'second creator accepted'; END IF;
    rejected := FALSE;
    BEGIN
        INSERT INTO raw_syslogs(raw_payload,ingest_source,parse_status,event_id,event_timestamp)
            VALUES ('bad locator','udp','success',test_event,test_time + INTERVAL '1 second');
    EXCEPTION WHEN foreign_key_violation THEN rejected := TRUE;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'invalid locator accepted'; END IF;
    INSERT INTO rule_group_states(rule_id,correlation_scope,group_values,
        state_schema_version,state_payload,checkpoint_version,last_event_id,last_event_timestamp)
        VALUES (test_rule,'live','{"device":"lab"}'::jsonb,1,'{}'::jsonb,1,test_event,test_time);
    INSERT INTO pipeline_runtime_status(component,correlation_scope,status,details)
        VALUES (test_key,'live','healthy','{"inflight":[]}'::jsonb);
    IF (SELECT count(*) FROM raw_syslogs WHERE event_id=test_event) <> 2 THEN
        RAISE EXCEPTION 'raw-to-event link count incorrect';
    END IF;
END
$verify$;
ROLLBACK;
