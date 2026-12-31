"""Signal adapter inside the existing atomic receipt transaction and lifecycle audit."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

from app.models.correlation_batch import BatchDeferred, BatchFailed
from app.models.signal_window_rule import SignalState
from app.models.normalized_event import NormalizedEvent
from app.services.correlation_input import classify_signal_window_input
from app.services.handler_contract import (
    EvaluationContext,
    GroupIdentity,
    HistoryContext,
    HistoryRequest,
    validate_result,
)
from app.services.signal_window_history import history_fact, replay_signal_window
from app.services.sliding_window import canonical_rule_version

GROUP_FIELDS = ("device_id", "scenario", "profile", "subject")


def restore_signal_window_checkpoint(row):
    if row is None:
        return SignalState()
    schema, payload, version = row
    if schema != 1:
        raise ValueError("unsupported signal checkpoint schema")
    state = SignalState.model_validate_json(json.dumps(payload))
    if state.version != version:
        raise ValueError("signal checkpoint generation mismatch")
    return state


def timer_safe(cursor, scope, group, rule_id, frontier, event=None):
    values = dict(group.values)
    # An identity is narrowed only if all domain fields are present. Missing or
    # malformed keys block at device/scope level rather than becoming a fake key.
    cursor.execute(
        """SELECT 1 FROM events e WHERE e.correlation_scope=%s
        AND (e.event_time<=%s OR e.event_time IS NULL)
        AND (e.event_type='signal_window_observation' OR e.event_type IS NULL)
        AND ((e.correlation_status IN ('pending','failed')
          AND (e.device_id IS NULL OR (e.device_id=%s AND (
            jsonb_typeof(e.attributes->'scenario') IS DISTINCT FROM 'string' OR
            jsonb_typeof(e.attributes->'profile') IS DISTINCT FROM 'string' OR
            jsonb_typeof(e.attributes->'subject') IS DISTINCT FROM 'string' OR
            NULLIF(BTRIM(e.attributes->>'scenario'),'') IS NULL OR
            (e.attributes->>'scenario'=%s AND e.attributes->>'profile'=%s AND e.attributes->>'subject'=%s)))))
          OR EXISTS(
            SELECT 1 FROM jsonb_array_elements(CASE WHEN jsonb_typeof(e.correlation_details->'guards')='array'
                THEN e.correlation_details->'guards' ELSE jsonb_build_array(e.correlation_details->'guard') END) g
            WHERE g->>'kind'='BLOCKED_FOR_QUIET' AND g->>'released_at' IS NULL
              AND (g->>'rule_id' IS NULL OR g->>'rule_id'=%s)
              AND (g->>'scope_kind' IN ('scope','source') OR (g->>'device_id'=%s AND
                  (g->>'scope_kind'='device' OR (g->>'scenario'=%s AND g->>'profile'=%s
                                                AND g->>'subject'=%s))))))
        AND (%s::uuid IS NULL OR (e.id,e.received_at)<>(%s::uuid,%s::timestamptz)) LIMIT 1""",
        (
            scope,
            frontier,
            values["device_id"],
            values["scenario"],
            values["profile"],
            values["subject"],
            str(rule_id),
            values["device_id"],
            values["scenario"],
            values["profile"],
            values["subject"],
            str(event.event_id) if event else None,
            str(event.event_id) if event else None,
            event.received_at if event else None,
        ),
    )
    return cursor.fetchone() is None


def persist_result(store, cursor, rule, group, original, result, context, refs, *, correction=False):
    """All evidence is validated by full locator and domain before lifecycle writes."""
    values = dict(group.values)
    encoded = store._group_values(group)
    cursor.execute(
        """SELECT id FROM alerts WHERE rule_key=%s AND correlation_scope=%s
        AND group_values=%s::jsonb AND workflow_status<>'closed' FOR UPDATE""",
        (group.rule_key, store.scope, encoded),
    )
    record = cursor.fetchone()
    alert_id = record[0] if record else None
    before = store.lifecycle.lock(cursor, alert_id) if alert_id else None
    if before and before.rule_version != str(group.config_version):
        raise BatchFailed("signal revision owner changed")
    if not result.evidence_ids:
        return
    fact_refs = {row.locator for row in result.new_state.observations}
    if result.decision == "RECOVER":
        fact_refs = {result.new_state.last_locator}
    evidence = {ref for ref in refs if ref in fact_refs and ref.event_id in result.evidence_ids}
    if {r.event_id for r in evidence} != set(result.evidence_ids):
        raise ValueError("signal result lacks evidence locators")
    cursor.execute(
        """SELECT e.id,e.received_at,e.event_time,e.source_metadata FROM events e
        JOIN jsonb_to_recordset(%s::jsonb) x(event_id uuid,received_at timestamptz)
          ON (e.id,e.received_at)=(x.event_id,x.received_at)
        WHERE e.correlation_scope=%s AND e.device_id=%s AND e.event_type='signal_window_observation'
          AND e.attributes->>'scenario'=%s AND e.attributes->>'profile'=%s AND e.attributes->>'subject'=%s
          AND e.normalization_status IN ('success','partial') AND e.event_time<=%s""",
        (
            json.dumps([r.model_dump(mode="json") for r in evidence]),
            store.scope,
            values["device_id"],
            values["scenario"],
            values["profile"],
            values["subject"],
            result.effective_at,
        ),
    )
    found = cursor.fetchall()
    if len(found) != len(evidence) or any(r[3].get("signal_profile") != values["profile"] for r in found):
        raise ValueError("signal evidence is missing or belongs to another domain")
    if alert_id is None:
        if result.decision != "ACTIVATE":
            raise BatchFailed("signal supporting evidence has no active owner")
        cursor.execute("SELECT hostname FROM devices WHERE id=%s", (values["device_id"],))
        device = cursor.fetchone()
        if device is None:
            raise ValueError("signal device is missing")
        alert_id = uuid4()
        cursor.execute(
            """INSERT INTO alerts(id,incident_name,rule_key,rule_version,correlation_scope,group_values,
            hostname,root_cause_type,severity,first_seen,last_seen,event_count)
            VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,1)""",
            (
                str(alert_id),
                (
                    f"Power input loss on module {values['subject']}"
                    if group.rule_key == "power_input_loss"
                    else f"Suspected SYN flood from {values['subject']}"
                ),
                group.rule_key,
                str(group.config_version),
                store.scope,
                encoded,
                device[0],
                group.rule_key.upper(),
                rule.alert_severity,
                min(r[2] for r in found),
                result.effective_at,
            ),
        )
    changed = []
    for ref in sorted(evidence, key=lambda r: (r.received_at, r.event_id.int)):
        cursor.execute(
            """INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope)
            VALUES (%s,%s,%s,%s) ON CONFLICT (alert_id,event_id,event_received_at) DO NOTHING""",
            (str(alert_id), str(ref.event_id), ref.received_at, store.scope),
        )
        if cursor.rowcount:
            changed.append(ref.model_dump(mode="json"))
    signal = (
        "active" if result.decision == "ACTIVATE" else "recovered" if result.decision == "RECOVER" else before.signal
    )
    if before and not changed and result.decision == "NONE" and not correction:
        return
    state = result.new_state
    # The alert is locked. Count only newly inserted evidence, including
    # during replay, without rescanning a growing flood on every hit.
    total = (before.count if before else 0) + len(changed)
    summary = {
        "schema_version": 1,
        "episode_event_count": state.episode_event_count,
        "threshold_count": rule.handler.definition.parameters.threshold_count,
        "window_seconds": rule.handler.definition.parameters.window_seconds,
        "signal_group": values,
        "outcome": result.outcome,
        "last_event_time": state.last_time.isoformat(),
        "rule_version": str(group.config_version),
    }
    cursor.execute(
        """UPDATE alerts SET event_count=%s,signal_status=%s,
        first_seen=LEAST(first_seen,%s),last_seen=GREATEST(last_seen,%s),evidence=evidence || %s::jsonb
        WHERE id=%s RETURNING state_version""",
        (total, signal, min(r[2] for r in found), result.effective_at, json.dumps(summary), str(alert_id)),
    )
    version = cursor.fetchone()[0]
    after = store.lifecycle.lock(cursor, alert_id)
    store.lifecycle.record(
        cursor,
        alert_id,
        version,
        result.effective_at,
        result.reason_code,
        before.state() if before else {},
        after.state(),
        changed,
        source="correction" if correction else "timer" if result.decision == "RECOVER" else "syslog",
    )


def _persist(store, cursor, rule, group, original, results, context, rows, anchor, *, correction=False):
    known = {r.locator for r in original.observations}
    if original.last_locator:
        known.add(original.last_locator)
    from app.models.signal_window_rule import SignalLocator

    known.update(SignalLocator(event_id=e.event_id, received_at=e.received_at) for e in rows)
    final = original
    for result in results:
        if result.evaluation_status != "READY":
            raise BatchDeferred(anchor, rule.rule_id, group, result.reason_code)
        persist_result(store, cursor, rule, group, final, result, context, known, correction=correction)
        final = result.new_state
        known.update(r.locator for r in final.observations)
    final = final.model_copy(update={"version": original.version + 1})
    store._write_checkpoint(cursor, group, original.version, anchor, final, final.deadline)
    return final


def evaluate_signal_window_event(transaction, candidate, group, event, decision, clock_verified, owner):
    store, cursor, rule = transaction.store, transaction.cursor, candidate.rule
    state = transaction.checkpoint(group)
    if owner and state.version == 0:
        raise BatchFailed("unclosed signal alert lacks checkpoint")
    previous, floor = store.revision_owner.latest_closed(cursor, group.rule_key, store._group_values(group))
    if floor is not None and event.event_time <= floor:
        return {"rule_id": str(rule.rule_id), "status": "CLOSED_CONFLICT", "reason_code": "LATE_CONFLICT_CLOSED"}
    if not owner and previous is not None and state.last_closed_alert_id != str(previous):
        state = SignalState(version=state.version, last_closed_alert_id=str(previous))
    activation_floor = rule.activated_at if store.scope == "live" else None
    if floor is not None:
        activation_floor = max(x for x in (floor, activation_floor) if x is not None)
    if activation_floor and event.event_time < activation_floor:
        return {"rule_id": str(rule.rule_id), "status": "PRE_HANDOFF", "reason_code": "PRE_HANDOFF"}
    # Storage locators include receive time. A retry may carry the same
    # logical ID with a different receive time, even after cache eviction.
    cursor.execute(
        """SELECT 1 FROM events e WHERE e.id=%s AND e.correlation_scope=%s AND e.device_id=%s
           AND e.event_type='signal_window_observation' AND e.correlation_status='processed'
           AND EXISTS (SELECT 1 FROM jsonb_array_elements(e.correlation_details->'rule_dispositions') d
                       WHERE d->>'rule_id'=%s AND d->>'kind'='APPLY') LIMIT 1""",
        (str(event.event_id), store.scope, str(event.device_id), str(rule.rule_id)),
    )
    if cursor.fetchone():
        return {"rule_id": str(rule.rule_id), "status": "DUPLICATE", "reason_code": "DUPLICATE_SIGNAL_ID"}
    rebuilding = state.last_time is not None and (
        event.event_time < state.last_time
        or (state.recovered_at is not None and event.event_time <= state.recovered_at)
    )
    needs_timer = rebuilding or (state.deadline is not None and state.deadline < event.event_time)
    safe = (
        needs_timer
        and decision.timer_allowed
        and timer_safe(
            cursor,
            store.scope,
            group,
            rule.rule_id,
            decision.source_cutoff,
            event,
        )
    )
    context = EvaluationContext(
        group,
        decision.source_cutoff,
        datetime.now(timezone.utc),
        timer_allowed=safe,
        safe_since=decision.safe_since,
        coverage_epoch=decision.gap_epoch,
        activation_floor=activation_floor,
    )
    h = rule.handler
    results, rows = [], [event]
    if rebuilding:
        if event.event_time < state.last_time - timedelta(seconds=h.metadata.history_policy.horizon_seconds):
            raise BatchDeferred(event, rule.rule_id, group, "SIGNAL_HISTORY_OUT_OF_HORIZON")
        values = dict(group.values)
        # Include pre-threshold observations when an out-of-order event
        # completes a window which has no active episode yet.
        start = min(
            event.event_time - timedelta(seconds=h.definition.parameters.window_seconds),
            state.episode_started_at or event.event_time,
        )
        if activation_floor:
            start = max(start, activation_floor)
        if floor:
            start = max(start, floor + timedelta(microseconds=1))
        cursor.execute(
            """SELECT id,received_at,event_time,device_id,attributes,source_metadata,time_status
            FROM events e WHERE correlation_scope=%s AND device_id=%s AND event_type='signal_window_observation'
            AND attributes->>'scenario'=%s AND attributes->>'profile'=%s AND attributes->>'subject'=%s
            AND event_time>=%s AND event_time<=%s AND correlation_status='processed'
            AND EXISTS(SELECT 1 FROM jsonb_array_elements(COALESCE(correlation_details->'rule_dispositions','[]')) d
                WHERE d->>'rule_id'=%s AND d->>'kind'='APPLY')
            ORDER BY event_time,received_at,id LIMIT 20001""",
            (
                store.scope,
                values["device_id"],
                values["scenario"],
                values["profile"],
                values["subject"],
                start,
                max(state.last_time, event.event_time),
                str(rule.rule_id),
            ),
        )
        history_rows = cursor.fetchall()
        if len(history_rows) >= 20000 or not safe:
            raise BatchDeferred(event, rule.rule_id, group, "SIGNAL_HISTORY_INCOMPLETE")
        for ident, received, stamp, device, fields, meta, time_status in history_rows:
            row = NormalizedEvent(
                event_id=UUID(str(ident)),
                received_at=received,
                event_time=stamp,
                time_status=time_status,
                device_id=UUID(str(device)),
                event_type="signal_window_observation",
                correlation_scope=store.scope,
                fields=fields,
                source_metadata=meta,
                normalization_schema_version=meta["normalization_schema_version"],
                parser_revision=meta["parser_revision"],
            )
            if (
                classify_signal_window_input(
                    row, scope=store.scope, source_cutoff=context.source_cutoff, time_verified=clock_verified
                ).kind
                != "APPLY"
            ):
                raise BatchDeferred(event, rule.rule_id, group, "SIGNAL_HISTORY_INCOMPLETE")
            rows.append(row)
        history = HistoryContext(
            HistoryRequest(start, max(state.last_time, event.event_time), False),
            observations=tuple(history_fact(r, group) for r in rows),
            completeness="complete",
            reason_code="COMPLETE",
        )
        results = list(replay_signal_window(history, definition=h.definition, context=context))
        if not results:
            raise BatchDeferred(event, rule.rule_id, group, "SIGNAL_HISTORY_INCOMPLETE")
        # Replay restores a complete episode without changing the checkpoint generation.
        results = [
            replace(
                r,
                new_state=r.new_state.model_copy(
                    update={"version": state.version, "last_closed_alert_id": state.last_closed_alert_id}
                ),
            )
            for r in results
        ]
        if state.phase == "RECOVERED":
            # Re-evaluate the observed quiet interval after the corrected timeline;
            # never leave a historically recovered alert active merely due to replay.
            timer = h.on_time(results[-1].new_state, context)
            if timer.decision == "RECOVER":
                results.append(timer)
    else:
        current = state
        if current.deadline and current.deadline < event.event_time:
            timer = h.on_time(current, replace(context, source_cutoff=event.event_time - timedelta(microseconds=1)))
            if timer.decision == "RECOVER":
                results.append(timer)
                current = timer.new_state
        result = h.on_event(event, current, context)
        validate_result(h.metadata, result, current, context)
        results.append(result)
    transaction.states[group] = _persist(
        store, cursor, rule, group, state, results, context, rows, event, correction=rebuilding
    )
    transaction.touched.add(group)
    return {"rule_id": str(rule.rule_id), "status": "APPLIED", "reason_code": "SIGNAL_PROCESSED"}


def run_signal_window_deadlines(store, cursor, decision, *, limit=100, touched=None):
    snapshot = store._registry_snapshot
    if snapshot is None:
        return 0
    cursor.execute(
        """SELECT s.rule_id,s.group_values,s.state_schema_version,s.state_payload,s.checkpoint_version
        FROM rule_group_states s JOIN rules r ON r.id=s.rule_id
        JOIN alerts a ON a.rule_key=r.rule_key AND a.rule_version=r.version AND a.correlation_scope=s.correlation_scope
          AND a.group_values=s.group_values AND a.workflow_status<>'closed'
        WHERE r.handler_key='signal_window' AND s.correlation_scope=%s AND s.next_check_at<=%s
          AND a.signal_status='active' AND NOT a.evidence_review_required
        ORDER BY s.next_check_at LIMIT %s FOR UPDATE OF s,a""",
        (store.scope, decision.source_cutoff, limit),
    )
    due = cursor.fetchall()
    count = 0
    for rule_id, values, schema, payload, version in due:
        rule = snapshot.by_id(UUID(str(rule_id)))
        group = GroupIdentity(
            rule.rule_key,
            canonical_rule_version(rule.version),
            rule.handler_revision,
            store.scope,
            tuple((k, values[k]) for k in GROUP_FIELDS),
        )
        state = restore_signal_window_checkpoint((schema, payload, version))
        deadline = max(
            state.deadline, decision.safe_since + timedelta(seconds=rule.handler.definition.recovery.quiet_seconds)
        )
        if not timer_safe(cursor, store.scope, group, rule_id, deadline):
            continue
        context = EvaluationContext(
            group,
            decision.source_cutoff,
            datetime.now(timezone.utc),
            timer_allowed=True,
            safe_since=decision.safe_since,
            coverage_epoch=decision.gap_epoch,
        )
        result = rule.handler.on_time(state, context)
        validate_result(rule.handler.metadata, result, state, context)
        if result.decision != "RECOVER":
            continue
        anchor = SimpleNamespace(event_id=state.last_locator.event_id, received_at=state.last_locator.received_at)
        _persist(store, cursor, rule, group, state, [result], context, [], anchor)
        if touched is not None:
            touched.add(group)
        count += 1
    return count
