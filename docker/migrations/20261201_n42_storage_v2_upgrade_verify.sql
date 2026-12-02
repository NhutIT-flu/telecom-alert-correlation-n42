-- Run after the legacy fixture and v2 upgrade, on a disposable lab database.
DO $verify_upgrade$
BEGIN
 IF (SELECT count(*) FROM public.events) <> 4 THEN
   RAISE EXCEPTION 'legacy event count changed';
 END IF;
 IF (SELECT count(*) FROM public.raw_syslogs
   WHERE event_id IN ('00000000-0000-4000-8000-000000000202',
                      '00000000-0000-4000-8000-000000000203')
     AND ingest_source='unknown'
     AND source_metadata->>'migration'='n42-storage-v2') <> 2 THEN
   RAISE EXCEPTION 'reconstructed raw source was invented';
 END IF;
 IF (SELECT count(*) FROM public.raw_syslogs
   WHERE event_id IN ('00000000-0000-4000-8000-000000000201',
                      '00000000-0000-4000-8000-000000000204')
     AND ingest_source='udp') <> 3 THEN
   RAISE EXCEPTION 'known raw source changed';
 END IF;
 IF EXISTS (SELECT 1 FROM public.events
   WHERE id IN ('00000000-0000-4000-8000-000000000203',
                '00000000-0000-4000-8000-000000000204')
     AND (event_time IS NOT NULL OR time_status <> 'unknown'
          OR normalization_status <> 'partial' OR correlation_status <> 'skipped'
          OR correlation_details->>'migration_skip_reason'
             IS DISTINCT FROM 'LEGACY_FALLBACK_UNVERIFIED')) THEN
   RAISE EXCEPTION 'legacy fallback became eligible or gained a source timestamp';
 END IF;
 IF (SELECT count(*) FROM public.events
   WHERE id IN ('00000000-0000-4000-8000-000000000203',
                '00000000-0000-4000-8000-000000000204')
     AND correlation_status='pending' AND normalization_status IN ('success','partial')) <> 0 THEN
   RAISE EXCEPTION 'fallback entered the worker queue';
 END IF;
 IF (SELECT count(*) FROM public.raw_syslogs
   WHERE event_id IN ('00000000-0000-4000-8000-000000000203',
                      '00000000-0000-4000-8000-000000000204')
     AND parse_status='partial') <> 2 THEN
   RAISE EXCEPTION 'fallback creator raw was marked successful';
 END IF;
 IF (SELECT count(*) FROM public.raw_syslogs
   WHERE event_id IN ('00000000-0000-4000-8000-000000000203',
                      '00000000-0000-4000-8000-000000000204')
     AND processing_metadata->'legacy_event'->>'parse_status'='fallback'
     AND processing_metadata->'legacy_event'->>'parse_error'='malformed_header') <> 2 THEN
   RAISE EXCEPTION 'legacy parser provenance was lost';
 END IF;
 IF (SELECT count(*) FROM public.alert_events) <> 1 OR
    (SELECT count(*) FROM public.rule_group_states WHERE last_event_id IS NOT NULL) <> 1 THEN
   RAISE EXCEPTION 'evidence or checkpoint was lost';
 END IF;
END $verify_upgrade$;
