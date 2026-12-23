"""BGP adapter for the existing batch transaction and shared deadline scheduler."""

import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID
from app.models.bgp_rule import BgpState, BgpDefinition
from app.models.correlation_batch import BatchDeferred, BatchFailed, group_for, input_guard
from app.handlers.bgp_peer_down import BgpPeerDownHandler
from app.services.handler_contract import EvaluationContext, GroupIdentity
from app.services.bgp_runtime import BgpRuntime, history_fact
from app.services.correlation_input import classify_bgp_input
from app.services.bgp_history import load_bgp_history


def restore_bgp_checkpoint(row):
    if row is None:
        return BgpState()
    schema, payload, version = row
    if schema != 1:
        raise ValueError("unsupported BGP checkpoint schema")
    state = BgpState.model_validate_json(json.dumps(payload))
    if state.version != version:
        raise ValueError("BGP checkpoint generation mismatch")
    return state


def timer_safe(cursor, scope, group, rule_id, frontier, event=None, *, staged=(), anchor=None):
    values = dict(group.values)
    from app.services.bgp_profile import profile_allowed

    if not profile_allowed("lab-adjchange-v1", values["device_id"]):
        return False
    # Legacy checkpoints without proven input cannot activate after deployment.
    cursor.execute(
        """SELECT 1 FROM events WHERE correlation_scope=%s AND device_id=%s
        AND attributes->>'routing_instance'=%s AND attributes->>'peer_ip'=%s
        AND source_metadata->>'bgp_profile'='lab-adjchange-v1'
        AND source_metadata->'bgp_profile_verified'='true'::jsonb
        AND event_time<=%s
        AND (%s::uuid IS NULL OR (id=%s::uuid AND received_at=%s)) LIMIT 1""",
        (
            scope,
            values["device_id"],
            values["routing_instance"],
            values["peer_ip"],
            frontier,
            str(anchor.event_id) if anchor else None,
            str(anchor.event_id) if anchor else None,
            anchor.received_at if anchor else None,
        ),
    )
    if cursor.fetchone() is None:
        return False
    staged_json = json.dumps(
        [{"event_id": str(row.event_id), "received_at": row.received_at.isoformat()} for row in staged]
    )
    cursor.execute(
        """SELECT 1 FROM events e WHERE correlation_scope=%s
        AND correlation_status IN ('pending','failed')
        AND (event_type IN ('bgp_session_observation','bgp_session_diagnostic') OR event_type IS NULL)
        AND (event_time<=%s OR event_time IS NULL)
        AND (device_id IS NULL OR (device_id=%s AND (
             NULLIF(BTRIM(attributes->>'routing_instance'),'') IS NULL OR
             NULLIF(BTRIM(attributes->>'peer_ip'),'') IS NULL OR
             jsonb_typeof(attributes->'routing_instance') IS DISTINCT FROM 'string' OR
             jsonb_typeof(attributes->'peer_ip') IS DISTINCT FROM 'string' OR
             (attributes->>'routing_instance'=%s AND attributes->>'peer_ip'=%s))))
        AND (%s::uuid IS NULL OR (id,received_at)<>(%s::uuid,%s::timestamptz))
        AND NOT EXISTS(SELECT 1 FROM jsonb_to_recordset(%s::jsonb)
          AS p(event_id uuid,received_at timestamptz)
          WHERE (e.id,e.received_at)=(p.event_id,p.received_at)) LIMIT 1""",
        (
            scope,
            frontier,
            values["device_id"],
            values["routing_instance"],
            values["peer_ip"],
            str(event.event_id) if event else None,
            str(event.event_id) if event else None,
            event.received_at if event else None,
            staged_json,
        ),
    )
    if cursor.fetchone():
        return False
    cursor.execute(
        """SELECT 1 FROM events e CROSS JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(e.correlation_details->'guards')='array' THEN e.correlation_details->'guards'
        ELSE jsonb_build_array(e.correlation_details->'guard') END) g
        WHERE e.correlation_scope=%s AND (e.event_time IS NULL OR e.event_time<=%s)
          AND g->>'kind'='BLOCKED_FOR_QUIET' AND g->>'released_at' IS NULL
          AND (g->>'rule_id' IS NULL OR g->>'rule_id'=%s)
          AND (g->>'scope_kind' IN ('scope','source') OR (g->>'device_id'=%s AND
              (g->>'scope_kind'='device' OR (g->>'routing_instance'=%s AND g->>'peer_ip'=%s))))
          AND NOT EXISTS(SELECT 1 FROM jsonb_to_recordset(%s::jsonb)
            AS p(event_id uuid,received_at timestamptz)
            WHERE (e.id,e.received_at)=(p.event_id,p.received_at)) LIMIT 1""",
        (
            scope,
            frontier,
            str(rule_id),
            values["device_id"],
            values["routing_instance"],
            values["peer_ip"],
            staged_json,
        ),
    )
    return cursor.fetchone() is None


def persist_execution(store, cursor, rule, group, state, execution, context, event, *, anchor=None):
    if execution.evaluation_status != "READY":
        raise BatchDeferred(event, rule.rule_id, group, execution.reason_code)
    store.lifecycle.apply_bgp(cursor, rule, group, state, execution, context)
    checkpoint = execution.state.model_copy(update={"version": state.version + 1})
    store._write_checkpoint(cursor, group, state.version, anchor or event, checkpoint, checkpoint.deadline)
    return checkpoint


def can_evict_bgp_group(store, cursor, group, row, source_cutoff, allow_batch_id):
    """Algorithm approval plus durable guards; caller locks the exact generation."""
    state = restore_bgp_checkpoint((row[5], row[4], row[0]))
    config = BgpDefinition.model_validate(row[3])
    context = EvaluationContext(group, source_cutoff, datetime.now(timezone.utc))
    if not BgpPeerDownHandler(config.parameters.hold_down_seconds).can_evict(state, context).allowed:
        return False
    cursor.execute(
        """SELECT EXISTS(SELECT 1 FROM alerts WHERE rule_key=%s AND correlation_scope=%s
             AND group_values=%s::jsonb AND workflow_status<>'closed'
             AND (signal_status='active' OR evidence_review_required))
           OR EXISTS(SELECT 1 FROM pipeline_runtime_status WHERE component='correlation'
             AND correlation_scope=%s AND details->'inflight' IS NOT NULL
             AND (%s IS NULL OR details->'inflight'->>'batch_id' IS DISTINCT FROM %s))""",
        (
            group.rule_key,
            store.scope,
            store._group_values(group),
            store.scope,
            str(allow_batch_id) if allow_batch_id else None,
            str(allow_batch_id) if allow_batch_id else None,
        ),
    )
    if cursor.fetchone()[0]:
        return False
    # All pending/failed work blocks eviction, including source-time beyond the
    # current cutoff. Reuse the conservative session/missing-identity guard scan.
    return timer_safe(
        cursor, store.scope, group, store._rule_id(cursor, group), datetime.max.replace(tzinfo=timezone.utc)
    )


def staged_late_prefix(transaction, candidate, group, event, state, decision, clock_verified):
    """Certify only exact locked receipt rows for one atomic late-history rebuild.

    These are staged inputs, never treated as already applied DB history. Every
    candidate still passes ordinary finalization, and any later failure rolls back
    facts, checkpoints, guard releases and progress for the entire frozen receipt.
    """
    frontiers = [stamp for stamp in (state.last_time, state.activation_effective_at) if stamp is not None]
    if not frontiers or event.event_time > max(frontiers) or event.event_type != "bgp_session_observation":
        return ()
    replay_frontier = max(frontiers)
    staged = []
    reached_current = False
    for entry in transaction.receipt["inputs"]:
        reached_current = reached_current or (
            entry["event_id"] == str(event.event_id)
            and datetime.fromisoformat(entry["received_at"]) == event.received_at
        )
        if not reached_current:
            continue
        if not any(item["rule_id"] == str(candidate.rule_id) for item in entry["candidates"]):
            continue
        row, details = transaction.repository.load_event(transaction.cursor, entry)
        disposition = classify_bgp_input(
            row,
            scope=group.correlation_scope,
            source_cutoff=decision.source_cutoff,
            time_verified=clock_verified,
        )
        if disposition.kind != "APPLY" or group_for(candidate, row) != group:
            continue
        if row.event_time > replay_frontier or (
            decision.safe_since is not None and row.event_time < decision.safe_since
        ):
            continue
        guards = details.get("guards", [details["guard"]] if details.get("guard") else [])
        relevant = [
            g for g in guards if not g.get("released_at") and g.get("rule_id") in (None, str(candidate.rule_id))
        ]
        retry = details.get("rebuild", {})
        allowed = True
        for guard in relevant:
            reason = guard.get("reason_code")
            expected = input_guard(row, candidate.rule_id, reason)
            if (
                retry.get("status") not in ("BLOCKED_REBUILD", "RETRY_REQUESTED")
                or retry.get("reason_code") != reason
                or (
                    retry.get("status") != "RETRY_REQUESTED"
                    and reason not in ("HISTORY_COVERAGE_UNPROVEN", "GROUP_REBUILD_BARRIER")
                )
                or any(guard.get(key) != value for key, value in expected.items() if key != "raised_at")
            ):
                if (row.event_id, row.received_at) == (event.event_id, event.received_at):
                    # Retain the original genuine barrier; converting it to a
                    # retryable coverage guard would silently weaken its meaning.
                    raise BatchDeferred(row, candidate.rule_id, group, reason or "HISTORY_UNRESOLVED_INPUT_GUARD")
                allowed = False
                break
        if allowed:
            staged.append(row)
    return (
        tuple(staged)
        if any(row.event_id == event.event_id and row.received_at == event.received_at for row in staged)
        else ()
    )


def evaluate_bgp_event(transaction, candidate, group, event, decision, clock_verified, owner):
    store, cursor = transaction.store, transaction.cursor
    rule = candidate.rule
    completed = getattr(transaction, "bgp_staged_results", {})
    key = (group, event.event_id, event.received_at)
    if key in completed:
        return completed[key]
    state = transaction.checkpoint(group)
    staged = staged_late_prefix(transaction, candidate, group, event, state, decision, clock_verified)
    staged_json = json.dumps(
        [{"event_id": str(row.event_id), "received_at": row.received_at.isoformat()} for row in staged]
    )
    values = dict(group.values)
    cursor.execute(
        """SELECT 1 FROM events e CROSS JOIN LATERAL jsonb_array_elements(
             CASE WHEN jsonb_typeof(e.correlation_details->'guards')='array'
                  THEN e.correlation_details->'guards' ELSE jsonb_build_array(e.correlation_details->'guard') END) g
           WHERE e.correlation_scope=%s AND e.correlation_status='pending'
             AND e.correlation_details->'rebuild'->>'status'='BLOCKED_REBUILD'
             AND (e.event_time IS NULL OR e.event_time<=%s)
             AND (e.id,e.received_at)<>(%s,%s)
             AND g->>'kind'='BLOCKED_FOR_QUIET' AND g->>'released_at' IS NULL
             AND (g->>'rule_id' IS NULL OR g->>'rule_id'=%s)
             AND (g->>'scope_kind' IN ('scope','source') OR (g->>'device_id'=%s
                  AND (g->>'scope_kind'='device' OR
                       (g->>'routing_instance'=%s AND g->>'peer_ip'=%s))))
             AND NOT EXISTS(SELECT 1 FROM jsonb_to_recordset(%s::jsonb)
               AS p(event_id uuid,received_at timestamptz)
               WHERE (e.id,e.received_at)=(p.event_id,p.received_at)) LIMIT 1""",
        (
            store.scope,
            event.event_time,
            str(event.event_id),
            event.received_at,
            str(rule.rule_id),
            values["device_id"],
            values["routing_instance"],
            values["peer_ip"],
            staged_json,
        ),
    )
    if cursor.fetchone():
        raise BatchDeferred(event, rule.rule_id, group, "GROUP_REBUILD_BARRIER")
    if owner and state.version == 0:
        raise BatchFailed("unclosed BGP alert has no checkpoint")
    previous_id, floor = store.revision_owner.latest_closed(cursor, group.rule_key, store._group_values(group))
    if floor is not None and event.event_time <= floor:
        return {"rule_id": str(rule.rule_id), "status": "CLOSED_CONFLICT", "reason_code": "LATE_CONFLICT_CLOSED"}
    if owner is None and previous_id is not None and str(previous_id) != state.last_closed_alert_id:
        state = BgpState(version=state.version, last_closed_alert_id=str(previous_id))
    activation_floor = rule.activated_at if group.correlation_scope == "live" else None
    if floor is not None:
        activation_floor = max(x for x in (floor, activation_floor) if x is not None)
    frontier = max(x for x in (event.event_time, state.last_time, state.activation_effective_at) if x is not None)
    frontier = min(frontier, decision.source_cutoff)
    safe = decision.timer_allowed and timer_safe(
        cursor,
        store.scope,
        group,
        rule.rule_id,
        frontier if staged else min(state.deadline, frontier) if state.deadline else frontier,
        event,
        staged=staged,
        anchor=state.start_locator or SimpleNamespace(event_id=event.event_id, received_at=event.received_at),
    )
    context = EvaluationContext(
        group,
        frontier,
        datetime.now(timezone.utc),
        timer_allowed=safe,
        safe_since=decision.safe_since,
        coverage_epoch=decision.gap_epoch,
        activation_floor=activation_floor,
        signal_active=state.phase == "ACTIVE",
    )
    history_decision = replace(decision, source_cutoff=frontier, timer_allowed=safe)

    def history_loader(request):
        history = load_bgp_history(cursor, rule, group, request, history_decision, clock_verified)
        if history.completeness != "complete":
            return history
        if any(not request.start <= row.event_time <= request.end for row in staged):
            return replace(history, completeness="incomplete", reason_code="HISTORY_RANGE_MISMATCH")
        additions = tuple(
            history_fact(row, group)
            for row in staged
            if (row.event_id, row.received_at) != (event.event_id, event.received_at)
            and request.start <= row.event_time <= request.end
        )
        if len(history.observations) + len(additions) + bool(history.baseline) + 1 > 20_000:
            return replace(history, completeness="incomplete", reason_code="HISTORY_OBSERVATION_LIMIT")
        return replace(history, observations=history.observations + additions)

    execution = BgpRuntime(rule.handler).evaluate(
        state,
        context,
        event=event,
        clock_verified=clock_verified,
        load_history=history_loader,
    )
    if execution.state is not None and state.last_closed_alert_id:
        execution = replace(
            execution, state=execution.state.model_copy(update={"last_closed_alert_id": state.last_closed_alert_id})
        )
    anchor = staged[-1] if staged and execution.correction else event
    checkpoint = persist_execution(store, cursor, rule, group, state, execution, context, event, anchor=anchor)
    transaction.states[group] = checkpoint
    transaction.touched.add(group)
    result = {
        "rule_id": str(rule.rule_id),
        "status": "REBUILT" if execution.correction else "APPLIED",
        "reason_code": execution.reason_code,
    }
    if staged and execution.correction:
        completed.update(((group, row.event_id, row.received_at), result) for row in staged)
        transaction.bgp_staged_results = completed
    return result


def run_bgp_deadlines(store, cursor, decision, *, limit=100, touched=None):
    snapshot = store._registry_snapshot
    if snapshot is None:
        return 0
    cursor.execute(
        """SELECT r.id,r.rule_key,r.version,r.handler_revision,r.definition,r.activated_at,
            r.alert_severity,s.group_values,s.state_schema_version,s.state_payload,s.checkpoint_version,
            EXISTS(SELECT 1 FROM alerts a WHERE a.rule_key=r.rule_key AND a.rule_version=r.version
              AND a.group_values=s.group_values AND a.correlation_scope=s.correlation_scope
              AND a.workflow_status<>'closed')
        FROM rule_group_states s JOIN rules r ON r.id=s.rule_id
        WHERE r.handler_key='bgp_peer_down' AND s.correlation_scope=%s AND s.next_check_at<=%s
        AND NOT EXISTS (
          SELECT 1 FROM events e WHERE e.correlation_scope=s.correlation_scope
          AND e.correlation_status IN ('pending','failed')
          AND (e.event_type IN ('bgp_session_observation','bgp_session_diagnostic') OR e.event_type IS NULL)
          AND (e.event_time<=s.next_check_at OR e.event_time IS NULL)
          AND (e.device_id IS NULL OR (e.device_id::text=s.group_values->>'device_id' AND (
            NULLIF(BTRIM(e.attributes->>'routing_instance'),'') IS NULL OR
            NULLIF(BTRIM(e.attributes->>'peer_ip'),'') IS NULL OR
            jsonb_typeof(e.attributes->'routing_instance') IS DISTINCT FROM 'string' OR
            jsonb_typeof(e.attributes->'peer_ip') IS DISTINCT FROM 'string' OR
            (e.attributes->>'routing_instance'=s.group_values->>'routing_instance'
             AND e.attributes->>'peer_ip'=s.group_values->>'peer_ip')))))
        AND NOT EXISTS (
          SELECT 1 FROM events e CROSS JOIN LATERAL jsonb_array_elements(
            CASE WHEN jsonb_typeof(e.correlation_details->'guards')='array'
              THEN e.correlation_details->'guards'
              ELSE jsonb_build_array(e.correlation_details->'guard') END) g
          WHERE e.correlation_scope=s.correlation_scope
          AND (e.event_time IS NULL OR e.event_time<=s.next_check_at)
          AND g->>'kind'='BLOCKED_FOR_QUIET' AND g->>'released_at' IS NULL
          AND (g->>'rule_id' IS NULL OR g->>'rule_id'=r.id::text)
          AND (g->>'scope_kind' IN ('scope','source') OR
            (g->>'device_id'=s.group_values->>'device_id' AND
              (g->>'scope_kind'='device' OR
                (g->>'routing_instance'=s.group_values->>'routing_instance'
                 AND g->>'peer_ip'=s.group_values->>'peer_ip')))))
        ORDER BY s.next_check_at,s.rule_id,s.group_values LIMIT %s FOR UPDATE OF s""",
        (store.scope, decision.source_cutoff, limit),
    )
    due = cursor.fetchall()
    count = 0
    for (
        rule_id,
        key,
        version,
        revision,
        definition,
        activated,
        severity,
        values,
        schema,
        payload,
        generation,
        owned,
    ) in due:
        from app.services.sliding_window import canonical_rule_version

        group = GroupIdentity(
            key,
            canonical_rule_version(version),
            revision,
            store.scope,
            tuple((name, values[name]) for name in ("device_id", "routing_instance", "peer_ip")),
        )
        state = restore_bgp_checkpoint((schema, payload, generation))
        accepted = snapshot.by_id(UUID(str(rule_id)))
        if not accepted.enabled and not owned:
            cancelled = state.model_copy(
                update={
                    "phase": "UNCERTAIN",
                    "deadline": None,
                    "version": generation + 1,
                    "reason": "BGP_REVISION_DISABLED",
                }
            )
            anchor = SimpleNamespace(event_id=state.last_locator.event_id, received_at=state.last_locator.received_at)
            store._write_checkpoint(cursor, group, generation, anchor, cancelled, None)
            cursor.execute(
                """UPDATE events SET correlation_details=correlation_details || %s::jsonb
                WHERE id=%s AND received_at=%s AND correlation_scope=%s""",
                (
                    json.dumps(
                        {
                            "bgp_candidate_cancelled": {
                                "reason": "BGP_REVISION_DISABLED",
                                "rule_id": str(rule_id),
                                "generation": generation + 1,
                            }
                        }
                    ),
                    str(anchor.event_id),
                    anchor.received_at,
                    store.scope,
                ),
            )
            if touched is not None:
                touched.add(group)
            continue
        if not timer_safe(cursor, store.scope, group, rule_id, state.deadline, anchor=state.start_locator):
            continue
        config = BgpDefinition.model_validate(definition)
        rule = SimpleNamespace(
            rule_id=UUID(str(rule_id)),
            rule_key=key,
            version=version,
            handler_key="bgp_peer_down",
            handler_revision=revision,
            alert_severity=severity,
            handler=BgpPeerDownHandler(config.parameters.hold_down_seconds),
        )
        context = EvaluationContext(
            group,
            decision.source_cutoff,
            datetime.now(timezone.utc),
            timer_allowed=True,
            safe_since=decision.safe_since,
            coverage_epoch=decision.gap_epoch,
            activation_floor=activated if store.scope == "live" else None,
        )
        execution = BgpRuntime(rule.handler).evaluate(
            state, context, load_history=lambda request: load_bgp_history(cursor, rule, group, request, decision, True)
        )
        if execution.evaluation_status != "READY":
            # Keep deadline and checkpoint intact; durable diagnostic is stored on its anchor.
            cursor.execute(
                """UPDATE events SET correlation_details=correlation_details || %s::jsonb
                WHERE id=%s AND received_at=%s AND correlation_scope=%s""",
                (
                    json.dumps({"bgp_timer_blocked": execution.reason_code}),
                    str(state.last_locator.event_id),
                    state.last_locator.received_at,
                    store.scope,
                ),
            )
            continue
        event = SimpleNamespace(event_id=state.last_locator.event_id, received_at=state.last_locator.received_at)
        persist_execution(store, cursor, rule, group, state, execution, context, event)
        if touched is not None:
            touched.add(group)
        count += 1
    return count


def cancel_replaced_candidates(store, cursor, snapshot):
    """Cancel unpublished candidates at the accepted registry boundary, under DB locks."""
    from app.services.sliding_window import canonical_rule_version

    replacements = {r.rule_key: r for r in snapshot.rules if r.handler_key == "bgp_peer_down" and r.enabled}
    old = [
        r for r in snapshot.rules if r.handler_key == "bgp_peer_down" and not r.enabled and r.rule_key in replacements
    ]
    if not old:
        return set()
    cursor.execute("LOCK TABLE public.rules IN SHARE MODE")
    expected = {r.rule_id: r.enabled for r in snapshot.rules if r.handler_key == "bgp_peer_down"}
    cursor.execute("SELECT id,enabled FROM rules WHERE id=ANY(%s::uuid[])", ([str(x) for x in expected],))
    actual = {UUID(str(rule_id)): enabled for rule_id, enabled in cursor.fetchall()}
    if actual != expected:
        raise RuntimeError("BGP registry changed during candidate handoff")
    cursor.execute(
        """SELECT s.rule_id,s.group_values,s.state_schema_version,s.state_payload,s.checkpoint_version
        FROM rule_group_states s JOIN rules r ON r.id=s.rule_id
        WHERE s.correlation_scope=%s AND s.rule_id=ANY(%s::uuid[]) AND s.state_payload->>'phase'='WAITING'
          AND NOT EXISTS(SELECT 1 FROM alerts a WHERE a.rule_key=r.rule_key AND a.rule_version=r.version
              AND a.correlation_scope=s.correlation_scope AND a.group_values=s.group_values
              AND a.workflow_status<>'closed') FOR UPDATE OF s""",
        (store.scope, [str(r.rule_id) for r in old]),
    )
    records = cursor.fetchall()
    old_by_id = {r.rule_id: r for r in old}
    cancelled = set()
    for rule_id, values, schema, payload, generation in records:
        rule = old_by_id[UUID(str(rule_id))]
        group = GroupIdentity(
            rule.rule_key,
            canonical_rule_version(rule.version),
            rule.handler_revision,
            store.scope,
            tuple((name, values[name]) for name in ("device_id", "routing_instance", "peer_ip")),
        )
        state = restore_bgp_checkpoint((schema, payload, generation))
        new = state.model_copy(
            update={
                "phase": "UNCERTAIN",
                "deadline": None,
                "version": generation + 1,
                "reason": "BGP_REVISION_REPLACED",
            }
        )
        event = SimpleNamespace(event_id=state.last_locator.event_id, received_at=state.last_locator.received_at)
        store._write_checkpoint(cursor, group, generation, event, new, None)
        diagnostic = {
            "reason": "BGP_REVISION_REPLACED",
            "old_rule_id": str(rule_id),
            "replacement_rule_id": str(replacements[rule.rule_key].rule_id),
            "generation": generation + 1,
            "old_deadline": state.deadline.isoformat(),
        }
        cursor.execute(
            """UPDATE events SET correlation_details=correlation_details || %s::jsonb
            WHERE id=%s AND received_at=%s AND correlation_scope=%s""",
            (json.dumps({"bgp_candidate_cancelled": diagnostic}), str(event.event_id), event.received_at, store.scope),
        )
        cancelled.add(group)
    return cancelled
