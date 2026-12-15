-- Shared evidence roles for correlation handlers. Apply inside the caller transaction.
ALTER TABLE public.alert_events DROP CONSTRAINT IF EXISTS alert_events_relation_type_check;
ALTER TABLE public.alert_events ADD CONSTRAINT alert_events_relation_type_check
 CHECK(relation_type IN ('correlated','trigger','supporting_down','recovery','supporting_reason'));
CREATE OR REPLACE VIEW public.alert_evidence_counts AS
 SELECT a.id AS alert_id,
        count(ae.event_id) FILTER(WHERE ae.evidence_active) AS current_evidence_count,
        count(ae.event_id) FILTER(WHERE ae.evidence_active AND ae.relation_type IN ('correlated','trigger')) AS current_trigger_count
 FROM public.alerts a LEFT JOIN public.alert_events ae ON ae.alert_id=a.id
 GROUP BY a.id;

ALTER TABLE public.alerts DROP CONSTRAINT ck_alert_evidence_object;
ALTER TABLE public.alerts ADD CONSTRAINT ck_alert_evidence_object CHECK(
 jsonb_typeof(evidence)='object' AND (
   NOT (evidence ?| ARRAY['current_evidence_count','current_trigger_count']) OR
   ((evidence->>'schema_version'='1'
     AND jsonb_typeof(evidence->'current_evidence_count')='number'
     AND jsonb_typeof(evidence->'current_trigger_count')='number'
     AND evidence->>'current_evidence_count' ~ '^[0-9]+$'
     AND evidence->>'current_trigger_count' ~ '^[0-9]+$') IS TRUE)
 ));
