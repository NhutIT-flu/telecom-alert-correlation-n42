-- Initial configuration only. After bootstrap the DB is the sole runtime source.
-- Run in a transaction. Existing configurations, including disabled drafts, win.
DO $defaults$
BEGIN
 LOCK TABLE public.rules IN SHARE ROW EXCLUSIVE MODE;
 IF EXISTS(SELECT 1 FROM public.rules) THEN
   RETURN;
 END IF;
 -- Configuration bootstrap never upgrades or recreates an existing schema.
 IF to_regclass('public.alert_evidence_counts') IS NULL OR
    NOT EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public'
               AND table_name='alerts' AND column_name='signal_status') OR
    NOT EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public'
               AND table_name='alert_events' AND column_name='event_id') THEN
   RAISE EXCEPTION 'Storage/Lifecycle migrations are required before default rule configuration';
 END IF;
 INSERT INTO public.rules(rule_key,version,name,handler_key,handler_revision,
                          definition,alert_severity,enabled,activated_at)
 VALUES
 ('interface_link_flap','1','Interface Link Flap','link_flap','1',
  '{"subscribed_event_types":["interface_state_change"],
    "group_by":["device_id","interface_name"],
    "parameters":{"window_seconds":60,"min_transitions":5,"interface_layer":"physical"},
    "recovery":{"mode":"quiet_period","quiet_seconds":60}}'::jsonb,4,true,now()),
 ('bgp_peer_down','1','BGP Peer Down','bgp_peer_down','1',
  '{"subscribed_event_types":["bgp_session_observation","bgp_session_diagnostic"],
    "group_by":["device_id","routing_instance","peer_ip"],
    "parameters":{"hold_down_seconds":30},
    "recovery":{"mode":"observed_state","state":"ESTABLISHED"}}'::jsonb,3,false,NULL);
END
$defaults$;
