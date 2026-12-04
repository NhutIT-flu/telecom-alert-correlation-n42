-- Run on either a fresh v2 schema or an upgraded v2 schema; no rows persist.
BEGIN;
DO $verify_source$
DECLARE
 metadata JSONB;
 rejected BOOLEAN;
BEGIN
 FOREACH metadata IN ARRAY ARRAY[
   '{}'::jsonb, '{"migration":null}'::jsonb,
   '{"migration":"other"}'::jsonb
 ] LOOP
   rejected:=false;
   BEGIN
     INSERT INTO public.raw_syslogs(raw_payload,ingest_source,source_metadata)
     VALUES('synthetic unknown source','unknown',metadata);
   EXCEPTION WHEN check_violation THEN rejected:=true;
   END;
   IF NOT rejected THEN
     RAISE EXCEPTION 'unknown source accepted without exact migration marker: %',metadata;
   END IF;
 END LOOP;
 INSERT INTO public.raw_syslogs(raw_payload,ingest_source,source_metadata)
 VALUES('synthetic migrated raw','unknown','{"migration":"n42-storage-v2"}'::jsonb);
 INSERT INTO public.raw_syslogs(raw_payload,ingest_source)
 VALUES('synthetic udp raw','udp');
END $verify_source$;
ROLLBACK;
