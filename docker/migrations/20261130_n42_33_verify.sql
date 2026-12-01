-- Historical N42-33 verification: run before 20261201_n42_storage_v2.sql only.
-- Run after 20261130_n42_33_incident_evidence.sql on an isolated lab DB.
-- All sample rows are rolled back. An unexpected result raises an exception.
BEGIN;
DO $verify$
DECLARE
    incident_a UUID := gen_random_uuid();
    incident_b UUID := gen_random_uuid();
    event_a UUID := gen_random_uuid();
    event_b UUID := gen_random_uuid();
    test_rule_key VARCHAR(100) := 'n42-33-' || gen_random_uuid()::text;
    test_event_time TIMESTAMPTZ := '2050-01-01 00:00:00+00';
    rejected BOOLEAN;
BEGIN
    INSERT INTO rules (rule_key, version, name, definition)
    VALUES (test_rule_key, 'v1', 'Synthetic revision 1', '{}'::jsonb),
           (test_rule_key, 'v2', 'Synthetic revision 2', '{}'::jsonb);
    INSERT INTO events (id, event_timestamp, received_at, source_ip,
        hostname, vendor, message, raw_payload)
    VALUES (event_a, test_event_time, test_event_time, '192.0.2.10',
        'lab-router', 'lab', 'event A', 'synthetic A'),
           (event_b, test_event_time, test_event_time, '192.0.2.10',
        'lab-router', 'lab', 'event B', 'synthetic B');
    INSERT INTO alerts (id, incident_name, rule_key, rule_version,
        hostname, root_cause_type, severity, first_seen, last_seen, event_count)
    VALUES (incident_a, 'synthetic A', test_rule_key, 'v1',
        'lab-router', 'LINK_FLAP', 3, test_event_time, test_event_time, 2),
           (incident_b, 'synthetic B', test_rule_key, 'v2',
        'lab-router', 'LINK_FLAP', 3, test_event_time, test_event_time, 1);
    rejected := FALSE;
    BEGIN
        INSERT INTO alerts (incident_name, rule_key, rule_version, hostname,
            root_cause_type, severity, first_seen, last_seen)
        VALUES ('invalid revision', test_rule_key, 'absent', 'lab-router',
            'LINK_FLAP', 3, test_event_time, test_event_time);
    EXCEPTION WHEN foreign_key_violation THEN rejected := TRUE;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'missing rule revision accepted'; END IF;
    INSERT INTO alert_events (incident_id, alert_id, event_timestamp)
    VALUES (incident_a, event_a, test_event_time),
           (incident_a, event_b, test_event_time),
           (incident_b, event_a, test_event_time);
    IF (SELECT count(*) FROM alert_events WHERE incident_id = incident_a) <> 2 THEN
        RAISE EXCEPTION 'one incident must retain two event links';
    END IF;
    IF (SELECT count(*) FROM alert_events WHERE alert_id = event_a) <> 2 THEN
        RAISE EXCEPTION 'one event must link to two incidents';
    END IF;
    rejected := FALSE;
    BEGIN
        INSERT INTO alert_events (incident_id, alert_id, event_timestamp)
        VALUES (incident_a, event_a, test_event_time);
    EXCEPTION WHEN unique_violation THEN rejected := TRUE;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'duplicate link accepted'; END IF;
    rejected := FALSE;
    BEGIN
        INSERT INTO alert_events (incident_id, alert_id, event_timestamp)
        VALUES (incident_a, gen_random_uuid(), test_event_time);
    EXCEPTION WHEN foreign_key_violation THEN rejected := TRUE;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'missing event accepted'; END IF;
    rejected := FALSE;
    BEGIN
        UPDATE alert_events SET evidence_active = FALSE
        WHERE incident_id = incident_a AND alert_id = event_a;
    EXCEPTION WHEN check_violation THEN rejected := TRUE;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'invalid evidence state accepted'; END IF;
    UPDATE alert_events SET evidence_active = FALSE, invalidated_at = now()
    WHERE incident_id = incident_a AND alert_id = event_a;
    IF (SELECT count(*) FROM alert_events
        WHERE incident_id = incident_a AND evidence_active) <> 1 THEN
        RAISE EXCEPTION 'current evidence count incorrect';
    END IF;
    rejected := FALSE;
    BEGIN
        DELETE FROM events WHERE id = event_a AND event_timestamp = test_event_time;
    EXCEPTION WHEN foreign_key_violation THEN rejected := TRUE;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'referenced event deleted'; END IF;
    -- Nested exception block rolls back its own partial writes.
    BEGIN
        INSERT INTO alert_events (incident_id, alert_id, event_timestamp)
        VALUES (incident_b, event_b, test_event_time);
        INSERT INTO alert_events (incident_id, alert_id, event_timestamp)
        VALUES (incident_b, event_b, test_event_time);
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    IF (SELECT count(*) FROM alert_events WHERE incident_id = incident_b) <> 1 THEN
        RAISE EXCEPTION 'partial transaction was not rolled back';
    END IF;
END
$verify$;
ROLLBACK;
