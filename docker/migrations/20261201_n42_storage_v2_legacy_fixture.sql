-- Synthetic legacy rows for rehearsing the v2 upgrade on an isolated database.
INSERT INTO rules(id,rule_key,version,name,definition)
VALUES('00000000-0000-4000-8000-000000000101','lab-rule','v1','lab','{}');
INSERT INTO events(id,event_timestamp,received_at,source_ip,hostname,vendor,message,raw_payload,
 event_time,time_status,normalization_status)
VALUES
 ('00000000-0000-4000-8000-000000000201','2050-01-01T00:00:00Z','2050-01-01T00:00:01Z',
  '192.0.2.1','r1','lab','parsed','raw parsed','2050-01-01T00:00:00Z','parsed','success'),
 ('00000000-0000-4000-8000-000000000202','2050-01-01T00:00:02Z','2050-01-01T00:00:03Z',
  '192.0.2.1','r1','lab','unknown','raw unknown',NULL,'unknown','partial'),
 -- Old fallback used the receipt timestamp as event_timestamp. Neither row
 -- has evidence of a source clock, even when a legacy status said success.
 ('00000000-0000-4000-8000-000000000203','2050-01-01T00:00:05Z','2050-01-01T00:00:05Z',
  '192.0.2.1','r1','lab','fallback null','raw fallback null',NULL,NULL,NULL),
 ('00000000-0000-4000-8000-000000000204','2050-01-01T00:00:06Z','2050-01-01T00:00:06Z',
  '192.0.2.1','r1','lab','fallback success','raw fallback success',NULL,NULL,'success');
UPDATE events SET parse_status='fallback',parse_error='malformed_header',timestamp_inferred=true
 WHERE id IN ('00000000-0000-4000-8000-000000000203',
              '00000000-0000-4000-8000-000000000204');
INSERT INTO raw_syslogs(raw_payload,received_at,ingest_source,parse_status,event_id,event_timestamp)
VALUES('raw parsed','2050-01-01T00:00:01Z','udp','success',
 '00000000-0000-4000-8000-000000000201','2050-01-01T00:00:00Z'),
 ('raw retransmit','2050-01-01T00:00:04Z','udp','reused',
 '00000000-0000-4000-8000-000000000201','2050-01-01T00:00:00Z');
INSERT INTO raw_syslogs(raw_payload,received_at,ingest_source,parse_status,event_id,event_timestamp)
VALUES('raw fallback success','2050-01-01T00:00:06Z','udp','success',
 '00000000-0000-4000-8000-000000000204','2050-01-01T00:00:06Z');
INSERT INTO alerts(id,incident_name,rule_key,rule_version,hostname,root_cause_type,
 severity,first_seen,last_seen)
VALUES('00000000-0000-4000-8000-000000000301','lab incident','lab-rule','v1','r1',
 'LINK_FLAP',3,'2050-01-01T00:00:00Z','2050-01-01T00:00:02Z');
INSERT INTO alert_events(incident_id,alert_id,event_timestamp,evidence_active,invalidated_at)
VALUES('00000000-0000-4000-8000-000000000301',
 '00000000-0000-4000-8000-000000000201','2050-01-01T00:00:00Z',false,now());
INSERT INTO rule_group_states(rule_id,correlation_scope,group_values,state_schema_version,
 state_payload,checkpoint_version,last_event_id,last_event_timestamp)
VALUES('00000000-0000-4000-8000-000000000101','live','{"device":"r1"}',1,'{}',1,
 '00000000-0000-4000-8000-000000000201','2050-01-01T00:00:00Z');
