-- Candidate settings for synthetic tests only. Run after default bootstrap.
INSERT INTO public.rules(rule_key,version,name,handler_key,handler_revision,
                         definition,alert_severity,enabled,activated_at)
SELECT scenario,'1',title,'signal_window','1',
       jsonb_build_object(
           'subscribed_event_types',jsonb_build_array('signal_window_observation'),
           'group_by',jsonb_build_array('device_id','scenario','profile','subject'),
           'parameters',jsonb_build_object('scenario',scenario,'window_seconds',30,'threshold_count',hits),
           'recovery',jsonb_build_object('mode','quiet_period','quiet_seconds',120)
       ),severity,false,NULL
FROM (VALUES ('power_input_loss','Module input power loss',1,3),
             ('syn_flood','Suspected SYN flood',50,2)) AS draft(scenario,title,hits,severity)
ON CONFLICT (rule_key,version) DO NOTHING;
