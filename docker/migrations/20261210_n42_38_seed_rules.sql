-- Initial LinkFlap baseline: feature 003, 5 transitions / 60s, physical, quiet 60s.
-- This is data bootstrap, not a runtime configuration source. Do not overwrite revisions.
BEGIN;
DO $seed$
DECLARE
 config jsonb := '{"subscribed_event_types":["interface_state_change"],
   "group_by":["device_id","interface_name"],
   "parameters":{"window_seconds":60,"min_transitions":5,"interface_layer":"physical"},
   "recovery":{"mode":"quiet_period","quiet_seconds":60}}';
 existing public.rules%ROWTYPE;
BEGIN
 -- Serialize an explicit bootstrap retry with other writes to rules.
 LOCK TABLE public.rules IN SHARE ROW EXCLUSIVE MODE;
 SELECT * INTO existing FROM public.rules WHERE rule_key='interface_link_flap' AND version='1';
 IF FOUND THEN
   IF existing.definition IS DISTINCT FROM config OR existing.handler_key <> 'link_flap'
      OR existing.handler_revision <> '1' OR existing.alert_severity IS DISTINCT FROM 4
      OR existing.name <> 'Interface Link Flap' THEN
     RAISE EXCEPTION 'bootstrap rule revision conflicts with persisted configuration';
   END IF;
   -- An existing historical revision must not be enabled again by seed.
   RETURN;
 END IF;
 IF EXISTS(SELECT 1 FROM public.rules WHERE rule_key='interface_link_flap') THEN
   RAISE EXCEPTION 'existing logical rule requires a reviewed migration, not bootstrap';
 END IF;
 INSERT INTO public.rules(rule_key,version,name,handler_key,handler_revision,
                         definition,alert_severity,enabled,activated_at)
 VALUES ('interface_link_flap','1','Interface Link Flap','link_flap','1',config,4,true,now());
END
$seed$;
COMMIT;
