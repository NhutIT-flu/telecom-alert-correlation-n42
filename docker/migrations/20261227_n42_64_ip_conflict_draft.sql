-- N42-64 approved lab profile. This seed never activates or overwrites a revision.
BEGIN;
DO $seed$
DECLARE
 config jsonb := '{"subscribed_event_types":["ip_conflict_observation"],
   "group_by":["device_id","vrf","vlan_id","duplicate_ip"],
   "parameters":{"window_seconds":60,"threshold_count":1},
   "recovery":{"mode":"quiet_period","quiet_seconds":300}}';
 existing public.rules%ROWTYPE;
BEGIN
 LOCK TABLE public.rules IN SHARE ROW EXCLUSIVE MODE;
 SELECT * INTO existing FROM public.rules WHERE rule_key='ip_conflict' AND version='1';
 IF FOUND THEN
   IF existing.definition IS DISTINCT FROM config OR existing.handler_key <> 'ip_conflict'
      OR existing.handler_revision <> '1' OR existing.alert_severity IS DISTINCT FROM 4
      OR existing.name <> 'IP Conflict' THEN
     RAISE EXCEPTION 'IP conflict seed conflicts with persisted revision';
   END IF;
   RETURN;
 END IF;
 IF EXISTS(SELECT 1 FROM public.rules WHERE rule_key='ip_conflict') THEN
   RAISE EXCEPTION 'IP conflict seed conflicts with existing logical rule';
 END IF;
 INSERT INTO public.rules(rule_key,version,name,handler_key,handler_revision,
                         definition,alert_severity,enabled,activated_at)
 VALUES ('ip_conflict','1','IP Conflict','ip_conflict','1',config,4,false,NULL);
END
$seed$;
COMMIT;
