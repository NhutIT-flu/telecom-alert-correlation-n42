"""CPU adapter: atomic checkpoint, evidence, lifecycle and bounded late rebuild."""

import json
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from app.models.cpu_temperature import CpuObservation, CpuState, EVENT_TYPE
from app.models.correlation_batch import BatchDeferred, BatchFailed
from app.services.handler_contract import EvaluationContext, validate_result
from app.services.cpu_temperature_input import classify_cpu_input
from app.store.correlation_events import project_pending_event

MAX_HISTORY = 20_000


def restore_cpu_checkpoint(row):
    if row is None:
        return CpuState()
    schema, payload, generation = row
    if schema != 1:
        raise ValueError("unsupported CPU checkpoint schema")
    state = CpuState.model_validate_json(json.dumps(payload))
    if state.version != generation:
        raise ValueError("CPU checkpoint generation mismatch")
    return state


def _evidence(event, original, result, handler):
    if not result.evidence_ids:
        return None
    role = (
        "trigger"
        if event.fields["temperature_value"] > handler.definition.parameters.trigger_threshold
        else "recovery" if result.decision == "RECOVER" else "supporting_reason"
    )
    return CpuObservation.from_event(event), role


def _load_history(transaction, rule, group, event, state, context, clock_verified):
    """Exact APPLY count detects retention gaps; never infer completeness from no rows."""
    cursor = transaction.cursor
    values = dict(group.values)
    cursor.execute(
        """SELECT id,received_at,event_time,time_status,device_id,event_type,attributes,
                  source_metadata,normalization_status,correlation_scope
           FROM events e WHERE correlation_scope=%s AND device_id=%s AND event_type=%s
             AND attributes->>'component_id'=%s AND attributes->>'sensor_id'=%s
             AND correlation_status='processed'
             AND EXISTS(SELECT 1 FROM jsonb_array_elements(
                 COALESCE(correlation_details->'rule_dispositions','[]'::jsonb)) d
                 WHERE d->>'rule_id'=%s AND d->>'kind'='APPLY')
             AND (%s::timestamptz IS NULL OR event_time>=%s)
           ORDER BY event_time,received_at,id LIMIT %s""",
        (
            group.correlation_scope,
            values["device_id"],
            EVENT_TYPE,
            values["component_id"],
            values["sensor_id"],
            str(rule.rule_id),
            context.activation_floor,
            context.activation_floor,
            MAX_HISTORY + 1,
        ),
    )
    columns = [column[0] for column in cursor.description]
    rows = cursor.fetchall()
    if len(rows) != state.observation_count or len(rows) + 1 > MAX_HISTORY:
        raise BatchDeferred(event, rule.rule_id, group, "CPU_HISTORY_INCOMPLETE_OR_LIMIT")
    events = []
    for row in rows:
        mapped = dict(zip(columns, row, strict=True))
        mapped.update(
            id=UUID(str(mapped["id"])), device_id=UUID(str(mapped["device_id"])), correlation_status="pending"
        )
        prior = project_pending_event(mapped)
        if (
            classify_cpu_input(
                prior, scope=group.correlation_scope, source_cutoff=context.source_cutoff, time_verified=clock_verified
            ).kind
            != "APPLY"
        ):
            raise BatchDeferred(event, rule.rule_id, group, "CPU_HISTORY_INVALID_INPUT")
        events.append(prior)
    # Current locator must not already be an applied fact.
    if any((x.event_id, x.received_at) == (event.event_id, event.received_at) for x in events):
        raise BatchFailed("pending CPU locator already appears in applied history")
    events.append(event)
    return sorted(events, key=lambda x: (x.event_time, x.received_at, x.event_id.int))


def _write_results(transaction, rule, group, original, state, evidence, context, *, correction):
    """Shared lifecycle schema: event_count is all linked locators, not high count."""
    store, cursor = transaction.store, transaction.cursor
    lifecycle = store.lifecycle
    values = dict(group.values)
    encoded = store._group_values(group)
    cursor.execute(
        """SELECT id FROM alerts WHERE rule_key=%s AND correlation_scope=%s
           AND group_values=%s::jsonb AND workflow_status<>'closed' FOR UPDATE""",
        (group.rule_key, store.scope, encoded),
    )
    row = cursor.fetchone()
    alert_id = row[0] if row else None
    created = alert_id is None
    if alert_id is None and state.high_observation_count == 0:
        return
    if alert_id is None:
        cursor.execute("SELECT hostname FROM devices WHERE id=%s", (values["device_id"],))
        device = cursor.fetchone()
        if device is None:
            raise BatchFailed("CPU alert device is unavailable")
        alert_id = uuid4()
        high = [item for item, role in evidence if role == "trigger"]
        if not high:
            raise BatchFailed("CPU activation has no trigger evidence")
        cursor.execute(
            """INSERT INTO alerts(id,incident_name,rule_key,rule_version,correlation_scope,
                 group_values,hostname,root_cause_type,severity,first_seen,last_seen,event_count)
               VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,'CPU_HIGH_TEMPERATURE',%s,%s,%s,%s)""",
            (
                str(alert_id),
                "CPU high temperature: " + values["component_id"][:80],
                group.rule_key,
                str(group.config_version),
                store.scope,
                encoded,
                device[0],
                rule.alert_severity,
                min(x.event_time for x in high),
                state.last.event_time,
                len(evidence),
            ),
        )
    before = lifecycle.lock(cursor, alert_id)
    if before.rule_version != str(group.config_version):
        raise BatchFailed("CPU revision owner changed")
    # Rebuild may replace a former recovery proof. Preserve its audit link, mark inactive.
    if correction:
        supported = [item.locator() for item, _ in evidence]
        cursor.execute(
            """UPDATE alert_events ae SET evidence_active=false,invalidated_at=now(),
                 invalidation_reason='CPU_HISTORY_REBUILT'
               WHERE alert_id=%s AND evidence_active AND NOT EXISTS(
                 SELECT 1 FROM jsonb_to_recordset(%s::jsonb) AS x(event_id uuid,received_at timestamptz)
                 WHERE (ae.event_id,ae.event_received_at)=(x.event_id,x.received_at))""",
            (str(alert_id), json.dumps(supported)),
        )
    for item, role in evidence:
        cursor.execute(
            """INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope,relation_type)
               VALUES (%s,%s,%s,%s,%s) ON CONFLICT(alert_id,event_id,event_received_at)
               DO UPDATE SET evidence_active=true,relation_type=EXCLUDED.relation_type,
                 invalidated_at=NULL,invalidation_reason=NULL
               WHERE NOT alert_events.evidence_active OR alert_events.relation_type<>EXCLUDED.relation_type""",
            (str(alert_id), str(item.event_id), item.received_at, store.scope, role),
        )
    cursor.execute(
        """SELECT count(*),count(*) FILTER(WHERE evidence_active),
                   count(*) FILTER(WHERE evidence_active AND relation_type='trigger')
           FROM alert_events WHERE alert_id=%s""",
        (str(alert_id),),
    )
    total, current, triggers = cursor.fetchone()
    summary = {
        "schema_version": 1,
        "rule_version": rule.version,
        "handler_revision": group.handler_revision,
        "group": values,
        "temperature_unit": "C",
        "threshold_source": "rule_config",
        "trigger_operator": "gt",
        "trigger_threshold": rule.handler.definition.parameters.trigger_threshold,
        "recovery_operator": "lte",
        "recovery_threshold": rule.handler.definition.recovery.threshold,
        "last_temperature": state.last.value,
        "peak_temperature": state.peak,
        "last_observation": state.last.model_dump(mode="json"),
        "high_observation_count": state.high_observation_count,
        "episode_count": state.episode_count,
        "current_evidence_count": current,
        "current_trigger_count": triggers,
    }
    cursor.execute(
        """UPDATE alerts SET signal_status=%s,event_count=%s,last_seen=GREATEST(last_seen,%s),
             first_seen=LEAST(first_seen,%s),evidence=%s::jsonb
           WHERE id=%s RETURNING state_version""",
        (
            "active" if state.active else "recovered",
            total,
            state.last.event_time,
            min([x.event_time for x, role in evidence if role == "trigger"] or [before.last_seen]),
            json.dumps(summary),
            str(alert_id),
        ),
    )
    generation = cursor.fetchone()[0]
    after = dict(
        before.state(),
        signal_status="active" if state.active else "recovered",
        event_count=total,
        last_seen=max(before.last_seen, state.last.event_time).isoformat(),
        evidence=summary,
    )
    reason = (
        "CPU_HISTORY_REBUILT"
        if correction
        else (
            "CPU_TEMPERATURE_RECOVERED"
            if not state.active and before.signal == "active"
            else (
                "CPU_TEMPERATURE_ACTIVATED"
                if created
                else (
                    "CPU_TEMPERATURE_REACTIVATED"
                    if state.active and before.signal == "recovered"
                    else "CPU_TEMPERATURE_OBSERVED"
                )
            )
        )
    )
    lifecycle.record(
        cursor,
        alert_id,
        generation,
        state.last.event_time,
        reason,
        {} if created else before.state(),
        after,
        [x.locator() for x, _ in evidence],
        source="correction" if correction else "syslog",
    )


def evaluate_cpu_event(transaction, candidate, group, event, decision, clock_verified, owner):
    store, cursor, rule = transaction.store, transaction.cursor, candidate.rule
    state = transaction.checkpoint(group)
    if owner and state.version == 0:
        raise BatchFailed("unclosed CPU alert has no checkpoint")
    previous_id, closed_floor = store.revision_owner.latest_closed(cursor, group.rule_key, store._group_values(group))
    floor = rule.activated_at if store.scope == "live" else None
    if closed_floor is not None and event.event_time <= closed_floor:
        return {"rule_id": str(rule.rule_id), "status": "CLOSED_CONFLICT", "reason_code": "LATE_CONFLICT_CLOSED"}
    if owner is None and previous_id is not None and str(previous_id) != state.last_closed_alert_id:
        state = CpuState(version=state.version, last_closed_alert_id=str(previous_id))
    if closed_floor is not None:
        # Closed boundary itself is excluded by the branch above.
        floor = max(x for x in (floor, closed_floor + timedelta(microseconds=1)) if x is not None)
    values = dict(group.values)
    cursor.execute(
        """SELECT 1 FROM events e WHERE e.correlation_scope=%s
           AND e.correlation_status='pending'
           AND e.correlation_details->'rebuild'->>'status'='BLOCKED_REBUILD'
           AND (e.id,e.received_at)<>(%s,%s)
           AND e.device_id=%s AND e.attributes->>'component_id'=%s
           AND e.attributes->>'sensor_id'=%s
           AND EXISTS(SELECT 1 FROM jsonb_array_elements(
               COALESCE(e.correlation_details->'guards',
                   jsonb_build_array(e.correlation_details->'guard'))) g
               WHERE g->>'rule_id'=%s AND g->>'released_at' IS NULL) LIMIT 1""",
        (
            store.scope,
            str(event.event_id),
            event.received_at,
            values["device_id"],
            values["component_id"],
            values["sensor_id"],
            str(rule.rule_id),
        ),
    )
    if cursor.fetchone():
        raise BatchDeferred(event, rule.rule_id, group, "CPU_GROUP_REBUILD_BARRIER")
    context = EvaluationContext(group, decision.source_cutoff, datetime.now(timezone.utc), activation_floor=floor)
    result = rule.handler.on_event(event, state, context)
    if result.reason_code == "BEFORE_RULE_ACTIVATION":
        return {"rule_id": str(rule.rule_id), "status": "PRE_HANDOFF", "reason_code": result.reason_code}
    correction = result.evaluation_status == "NEEDS_HISTORY"
    evidence = []
    if correction:
        events = _load_history(transaction, rule, group, event, state, context, clock_verified)
        rebuilt = CpuState(version=state.version, last_closed_alert_id=state.last_closed_alert_id)
        for prior in events:
            facts = rule.handler.on_event(prior, rebuilt, context)
            if facts.evaluation_status != "READY":
                raise BatchDeferred(event, rule.rule_id, group, facts.reason_code)
            validate_result(rule.handler.metadata, facts, rebuilt, context)
            item = _evidence(prior, rebuilt, facts, rule.handler)
            if item:
                evidence.append(item)
            rebuilt = facts.new_state
        new_state = rebuilt
    else:
        if result.evaluation_status != "READY":
            raise BatchDeferred(event, rule.rule_id, group, result.reason_code)
        validate_result(rule.handler.metadata, result, state, context)
        item = _evidence(event, state, result, rule.handler)
        if item:
            evidence.append(item)
        new_state = result.new_state
    _write_results(transaction, rule, group, state, new_state, evidence, context, correction=correction)
    checkpoint = new_state.model_copy(update={"version": state.version + 1})
    store._write_checkpoint(cursor, group, state.version, event, checkpoint, None)
    transaction.states[group] = checkpoint
    transaction.touched.add(group)
    return {
        "rule_id": str(rule.rule_id),
        "status": "REBUILT" if correction else "APPLIED",
        "reason_code": result.reason_code,
    }
