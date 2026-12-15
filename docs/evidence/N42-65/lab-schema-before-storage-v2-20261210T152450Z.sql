--
-- PostgreSQL database dump
--

\restrict 3ENaGBHTX9ZbdVeOtB8IDZh1BC9MxAOvSiVCHL96XRDqomOh9dEptPhr8VN9bgx

-- Dumped from database version 16.15
-- Dumped by pg_dump version 16.15

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: timescaledb; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS timescaledb WITH SCHEMA public;


--
-- Name: EXTENSION timescaledb; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION timescaledb IS 'Enables scalable inserts and complex queries for time-series data (Community Edition)';


--
-- Name: pgcrypto; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;


--
-- Name: EXTENSION pgcrypto; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION pgcrypto IS 'cryptographic functions';


--
-- Name: n42_raw_immutable_v2(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.n42_raw_immutable_v2() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
 IF NEW.raw_id IS DISTINCT FROM OLD.raw_id OR
    NEW.raw_payload IS DISTINCT FROM OLD.raw_payload OR
    NEW.received_at IS DISTINCT FROM OLD.received_at OR
    NEW.ingest_source IS DISTINCT FROM OLD.ingest_source OR
    NEW.correlation_scope IS DISTINCT FROM OLD.correlation_scope OR
    NEW.source_metadata IS DISTINCT FROM OLD.source_metadata THEN
   RAISE EXCEPTION 'raw receipt fields are immutable';
 END IF;
 RETURN NEW;
END $$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: alert_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alert_events (
    incident_id uuid NOT NULL,
    alert_id uuid NOT NULL,
    event_received_at timestamp with time zone NOT NULL,
    relation_type character varying(50) DEFAULT 'correlated'::character varying,
    matched_at timestamp with time zone DEFAULT now() NOT NULL,
    evidence_active boolean DEFAULT true NOT NULL,
    invalidated_at timestamp with time zone,
    invalidation_reason text,
    CONSTRAINT ck_alert_events_effective_v2 CHECK (((evidence_active AND (invalidated_at IS NULL) AND (invalidation_reason IS NULL)) OR ((NOT evidence_active) AND (invalidated_at IS NOT NULL) AND (NULLIF(invalidation_reason, ''::text) IS NOT NULL))))
);


--
-- Name: alert_state_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alert_state_history (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    alert_id uuid NOT NULL,
    state_version bigint NOT NULL,
    effective_at timestamp with time zone NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    reason_code character varying(100) NOT NULL,
    before_state jsonb NOT NULL,
    after_state jsonb NOT NULL,
    changed_event_locators jsonb DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT alert_state_history_check CHECK (((jsonb_typeof(before_state) = 'object'::text) AND (jsonb_typeof(after_state) = 'object'::text) AND (jsonb_typeof(changed_event_locators) = 'array'::text))),
    CONSTRAINT alert_state_history_state_version_check CHECK ((state_version > 0))
);


--
-- Name: alerts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alerts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    incident_name character varying(255) NOT NULL,
    rule_key character varying(100) NOT NULL,
    rule_version character varying(100),
    hostname character varying(255) NOT NULL,
    root_cause_type character varying(100) NOT NULL,
    root_cause_alert_id uuid,
    severity smallint NOT NULL,
    status character varying(30) DEFAULT 'OPEN'::character varying NOT NULL,
    first_seen timestamp with time zone NOT NULL,
    last_seen timestamp with time zone NOT NULL,
    event_count integer DEFAULT 1 NOT NULL,
    summary text,
    evidence jsonb DEFAULT '{}'::jsonb NOT NULL,
    evidence_review_required boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT alerts_event_count_check CHECK ((event_count >= 1)),
    CONSTRAINT alerts_severity_check CHECK (((severity >= 0) AND (severity <= 7))),
    CONSTRAINT alerts_status_check CHECK (((status)::text = ANY ((ARRAY['OPEN'::character varying, 'INVESTIGATING'::character varying, 'RESOLVED'::character varying, 'CLOSED'::character varying])::text[])))
);


--
-- Name: devices; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.devices (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    hostname character varying(255) NOT NULL,
    source_metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT devices_source_metadata_check CHECK ((jsonb_typeof(source_metadata) = 'object'::text))
);


--
-- Name: events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.events (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    received_at timestamp with time zone NOT NULL,
    event_time timestamp with time zone,
    time_status character varying(10) NOT NULL,
    device_id uuid,
    event_type character varying(100),
    correlation_scope character varying(100) DEFAULT 'live'::character varying NOT NULL,
    normalization_status character varying(10) NOT NULL,
    correlation_status character varying(20) DEFAULT 'pending'::character varying NOT NULL,
    attributes jsonb DEFAULT '{}'::jsonb NOT NULL,
    source_metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    correlation_details jsonb DEFAULT '{}'::jsonb NOT NULL,
    source_ip character varying(45),
    hostname character varying(255),
    facility smallint,
    severity smallint,
    vendor character varying(30),
    program character varying(100),
    mnemonic character varying(100),
    category character varying(50) DEFAULT 'unknown'::character varying,
    message text,
    CONSTRAINT ck_events_v2_json CHECK (((jsonb_typeof(attributes) = 'object'::text) AND (jsonb_typeof(source_metadata) = 'object'::text) AND (jsonb_typeof(correlation_details) = 'object'::text))),
    CONSTRAINT ck_events_v2_time CHECK (((((time_status)::text = 'unknown'::text) AND (event_time IS NULL)) OR (((time_status)::text = ANY ((ARRAY['parsed'::character varying, 'inferred'::character varying])::text[])) AND (event_time IS NOT NULL)))),
    CONSTRAINT events_correlation_status_check CHECK (((correlation_status)::text = ANY ((ARRAY['pending'::character varying, 'processed'::character varying, 'skipped'::character varying, 'failed'::character varying])::text[]))),
    CONSTRAINT events_facility_check CHECK (((facility >= 0) AND (facility <= 23))),
    CONSTRAINT events_normalization_status_check CHECK (((normalization_status)::text = ANY ((ARRAY['success'::character varying, 'partial'::character varying])::text[]))),
    CONSTRAINT events_severity_check CHECK (((severity >= 0) AND (severity <= 7)))
);


--
-- Name: pipeline_runtime_status; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.pipeline_runtime_status (
    component character varying(100) NOT NULL,
    correlation_scope character varying(100) NOT NULL,
    owner_instance_id character varying(100),
    status character varying(30) NOT NULL,
    heartbeat_at timestamp with time zone DEFAULT now() NOT NULL,
    coverage_started_at timestamp with time zone,
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    row_version bigint DEFAULT 0 NOT NULL,
    CONSTRAINT pipeline_runtime_status_details_check CHECK ((jsonb_typeof(details) = 'object'::text)),
    CONSTRAINT pipeline_runtime_status_row_version_check CHECK ((row_version >= 0))
);


--
-- Name: raw_syslogs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.raw_syslogs (
    raw_id uuid DEFAULT gen_random_uuid() NOT NULL,
    raw_payload text NOT NULL,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    ingest_source character varying(10) NOT NULL,
    correlation_scope character varying(100) DEFAULT 'live'::character varying NOT NULL,
    source_metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    processing_metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    parse_status character varying(10) DEFAULT 'pending'::character varying NOT NULL,
    parse_error text,
    event_id uuid,
    event_received_at timestamp with time zone,
    CONSTRAINT ck_raw_event_locator_v2 CHECK (((event_id IS NULL) = (event_received_at IS NULL))),
    CONSTRAINT ck_raw_parse_link_v2 CHECK (((((parse_status)::text = ANY ((ARRAY['pending'::character varying, 'failed'::character varying])::text[])) AND (event_id IS NULL)) OR (((parse_status)::text = ANY ((ARRAY['success'::character varying, 'partial'::character varying, 'reused'::character varying])::text[])) AND (event_id IS NOT NULL)))),
    CONSTRAINT ck_raw_processing_metadata_v2 CHECK ((jsonb_typeof(processing_metadata) = 'object'::text)),
    CONSTRAINT raw_syslogs_ingest_source_check CHECK (((ingest_source)::text = ANY ((ARRAY['udp'::character varying, 'api'::character varying, 'file'::character varying])::text[]))),
    CONSTRAINT raw_syslogs_parse_status_check CHECK (((parse_status)::text = ANY ((ARRAY['pending'::character varying, 'success'::character varying, 'partial'::character varying, 'failed'::character varying, 'reused'::character varying])::text[]))),
    CONSTRAINT raw_syslogs_source_metadata_check CHECK ((jsonb_typeof(source_metadata) = 'object'::text))
);


--
-- Name: rule_group_states; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rule_group_states (
    rule_id uuid NOT NULL,
    correlation_scope character varying(100) NOT NULL,
    group_values jsonb NOT NULL,
    state_schema_version integer NOT NULL,
    state_payload jsonb NOT NULL,
    checkpoint_version bigint NOT NULL,
    last_event_id uuid,
    last_event_received_at timestamp with time zone,
    next_check_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_rule_group_locator_v2 CHECK (((last_event_id IS NULL) = (last_event_received_at IS NULL))),
    CONSTRAINT rule_group_states_check CHECK (((jsonb_typeof(group_values) = 'object'::text) AND (jsonb_typeof(state_payload) = 'object'::text))),
    CONSTRAINT rule_group_states_checkpoint_version_check CHECK ((checkpoint_version >= 0)),
    CONSTRAINT rule_group_states_state_schema_version_check CHECK ((state_schema_version > 0))
);


--
-- Name: rules; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rules (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    rule_key character varying(100) NOT NULL,
    version character varying(100) NOT NULL,
    name character varying(255) NOT NULL,
    handler_key character varying(100) DEFAULT 'unassigned'::character varying NOT NULL,
    handler_revision character varying(100) DEFAULT 'unassigned'::character varying NOT NULL,
    alert_severity smallint,
    enabled boolean DEFAULT false NOT NULL,
    definition jsonb NOT NULL,
    activated_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT rules_alert_severity_check CHECK (((alert_severity >= 0) AND (alert_severity <= 7))),
    CONSTRAINT rules_definition_check CHECK ((jsonb_typeof(definition) = 'object'::text))
);


--
-- Name: alert_state_history alert_state_history_alert_id_state_version_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alert_state_history
    ADD CONSTRAINT alert_state_history_alert_id_state_version_key UNIQUE (alert_id, state_version);


--
-- Name: alert_state_history alert_state_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alert_state_history
    ADD CONSTRAINT alert_state_history_pkey PRIMARY KEY (id);


--
-- Name: alerts alerts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alerts
    ADD CONSTRAINT alerts_pkey PRIMARY KEY (id);


--
-- Name: devices devices_hostname_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.devices
    ADD CONSTRAINT devices_hostname_key UNIQUE (hostname);


--
-- Name: devices devices_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.devices
    ADD CONSTRAINT devices_pkey PRIMARY KEY (id);


--
-- Name: pipeline_runtime_status pipeline_runtime_status_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pipeline_runtime_status
    ADD CONSTRAINT pipeline_runtime_status_pkey PRIMARY KEY (component, correlation_scope);


--
-- Name: alert_events pk_alert_events_v2; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alert_events
    ADD CONSTRAINT pk_alert_events_v2 PRIMARY KEY (incident_id, alert_id, event_received_at);


--
-- Name: events pk_events_v2; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.events
    ADD CONSTRAINT pk_events_v2 PRIMARY KEY (id, received_at);


--
-- Name: raw_syslogs raw_syslogs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.raw_syslogs
    ADD CONSTRAINT raw_syslogs_pkey PRIMARY KEY (raw_id);


--
-- Name: rule_group_states rule_group_states_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_group_states
    ADD CONSTRAINT rule_group_states_pkey PRIMARY KEY (rule_id, correlation_scope, group_values);


--
-- Name: rules rules_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rules
    ADD CONSTRAINT rules_pkey PRIMARY KEY (id);


--
-- Name: rules uq_rules_key_version; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rules
    ADD CONSTRAINT uq_rules_key_version UNIQUE (rule_key, version);


--
-- Name: events_received_at_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX events_received_at_idx ON public.events USING btree (received_at DESC);


--
-- Name: idx_alert_events_current; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_alert_events_current ON public.alert_events USING btree (incident_id, matched_at DESC) WHERE evidence_active;


--
-- Name: idx_alert_events_event_v2; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_alert_events_event_v2 ON public.alert_events USING btree (alert_id, event_received_at);


--
-- Name: idx_alert_history_recorded; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_alert_history_recorded ON public.alert_state_history USING btree (alert_id, recorded_at DESC);


--
-- Name: idx_events_device_time_v2; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_events_device_time_v2 ON public.events USING btree (device_id, event_time DESC);


--
-- Name: idx_events_hostname_time_v2; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_events_hostname_time_v2 ON public.events USING btree (hostname, event_time DESC);


--
-- Name: idx_events_pending_v2; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_events_pending_v2 ON public.events USING btree (correlation_scope, received_at, id) WHERE (((correlation_status)::text = 'pending'::text) AND ((normalization_status)::text = ANY ((ARRAY['success'::character varying, 'partial'::character varying])::text[])));


--
-- Name: idx_incidents_host_last_seen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_incidents_host_last_seen ON public.alerts USING btree (hostname, last_seen DESC);


--
-- Name: idx_incidents_severity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_incidents_severity ON public.alerts USING btree (severity, last_seen DESC);


--
-- Name: idx_incidents_status_last_seen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_incidents_status_last_seen ON public.alerts USING btree (status, last_seen DESC);


--
-- Name: idx_raw_event_locator; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_raw_event_locator ON public.raw_syslogs USING btree (event_id, event_received_at) WHERE (event_id IS NOT NULL);


--
-- Name: idx_raw_pending_scope_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_raw_pending_scope_time ON public.raw_syslogs USING btree (correlation_scope, received_at) WHERE ((parse_status)::text = ANY ((ARRAY['pending'::character varying, 'failed'::character varying])::text[]));


--
-- Name: idx_rule_group_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rule_group_due ON public.rule_group_states USING btree (next_check_at) WHERE (next_check_at IS NOT NULL);


--
-- Name: uq_raw_creator_per_event; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_raw_creator_per_event ON public.raw_syslogs USING btree (event_id, event_received_at) WHERE ((parse_status)::text = ANY ((ARRAY['success'::character varying, 'partial'::character varying])::text[]));


--
-- Name: uq_rules_one_enabled_revision; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_rules_one_enabled_revision ON public.rules USING btree (rule_key) WHERE enabled;


--
-- Name: raw_syslogs trg_raw_immutable_v2; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_raw_immutable_v2 BEFORE UPDATE ON public.raw_syslogs FOR EACH ROW EXECUTE FUNCTION public.n42_raw_immutable_v2();


--
-- Name: alert_state_history alert_state_history_alert_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alert_state_history
    ADD CONSTRAINT alert_state_history_alert_id_fkey FOREIGN KEY (alert_id) REFERENCES public.alerts(id) ON DELETE RESTRICT;


--
-- Name: events events_device_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.events
    ADD CONSTRAINT events_device_id_fkey FOREIGN KEY (device_id) REFERENCES public.devices(id) ON DELETE RESTRICT;


--
-- Name: alert_events fk_alert_events_alert_v2; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alert_events
    ADD CONSTRAINT fk_alert_events_alert_v2 FOREIGN KEY (incident_id) REFERENCES public.alerts(id) ON DELETE RESTRICT;


--
-- Name: alert_events fk_alert_events_event_v2; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alert_events
    ADD CONSTRAINT fk_alert_events_event_v2 FOREIGN KEY (alert_id, event_received_at) REFERENCES public.events(id, received_at) ON DELETE RESTRICT;


--
-- Name: alerts fk_alerts_rule_revision; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alerts
    ADD CONSTRAINT fk_alerts_rule_revision FOREIGN KEY (rule_key, rule_version) REFERENCES public.rules(rule_key, version) ON UPDATE RESTRICT ON DELETE RESTRICT;


--
-- Name: raw_syslogs fk_raw_event_v2; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.raw_syslogs
    ADD CONSTRAINT fk_raw_event_v2 FOREIGN KEY (event_id, event_received_at) REFERENCES public.events(id, received_at) ON DELETE RESTRICT;


--
-- Name: rule_group_states fk_rule_group_event_v2; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_group_states
    ADD CONSTRAINT fk_rule_group_event_v2 FOREIGN KEY (last_event_id, last_event_received_at) REFERENCES public.events(id, received_at) ON DELETE RESTRICT;


--
-- Name: rule_group_states rule_group_states_rule_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_group_states
    ADD CONSTRAINT rule_group_states_rule_id_fkey FOREIGN KEY (rule_id) REFERENCES public.rules(id) ON DELETE RESTRICT;


--
-- PostgreSQL database dump complete
--

\unrestrict 3ENaGBHTX9ZbdVeOtB8IDZh1BC9MxAOvSiVCHL96XRDqomOh9dEptPhr8VN9bgx

