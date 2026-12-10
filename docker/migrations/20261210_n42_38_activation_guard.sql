-- Forward migration; transactionally preserve the first publication timestamp.
-- Review on an isolated DB before applying to an existing lab DB.
BEGIN;
CREATE OR REPLACE FUNCTION public.n42_rule_activation_immutable() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
 IF OLD.activated_at IS NOT NULL AND NEW.activated_at IS DISTINCT FROM OLD.activated_at THEN
   RAISE EXCEPTION 'first rule activation timestamp is immutable' USING ERRCODE='check_violation';
 END IF;
 RETURN NEW;
END $fn$;
DROP TRIGGER IF EXISTS trg_rule_activation_immutable ON public.rules;
CREATE TRIGGER trg_rule_activation_immutable BEFORE UPDATE ON public.rules
 FOR EACH ROW EXECUTE FUNCTION public.n42_rule_activation_immutable();
COMMIT;
