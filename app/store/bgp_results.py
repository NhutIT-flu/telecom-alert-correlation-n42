"""Transaction-bound BGP facts through the shared lifecycle writer."""

import json
from uuid import uuid4
from datetime import timedelta


def apply_bgp_results(lifecycle, cursor, rule, group, original, execution, context):
    if execution.evaluation_status != "READY" or execution.state is None:
        raise ValueError("incomplete BGP execution cannot be committed")
    if group.correlation_scope != lifecycle.scope or rule.handler_key != "bgp_peer_down":
        raise ValueError("BGP writer scope/handler mismatch")
    values = dict(group.values)
    encoded = json.dumps(values)
    cursor.execute(
        """SELECT id FROM alerts WHERE rule_key=%s AND correlation_scope=%s
        AND group_values=%s::jsonb AND workflow_status<>'closed' FOR UPDATE""",
        (group.rule_key, lifecycle.scope, encoded),
    )
    row = cursor.fetchone()
    alert_id = row[0] if row else None
    alert = lifecycle.lock(cursor, alert_id) if alert_id else None
    if alert and alert.rule_version != str(group.config_version):
        raise ValueError("BGP revision owner changed")

    # Validate full locators against committed immutable events in one bounded query.
    all_refs = {ref for fact in execution.facts for ref in fact.evidence}
    event_rows = {}
    if all_refs:
        cursor.execute(
            """SELECT e.id,e.received_at,e.event_time,e.event_type,e.attributes,e.source_metadata
            FROM events e JOIN jsonb_to_recordset(%s::jsonb) AS x(event_id uuid,received_at timestamptz)
            ON e.id=x.event_id AND e.received_at=x.received_at
            WHERE e.correlation_scope=%s AND e.device_id=%s
              AND e.attributes->>'routing_instance'=%s AND e.attributes->>'peer_ip'=%s""",
            (
                json.dumps([x.model_dump(mode="json") for x in all_refs]),
                lifecycle.scope,
                values["device_id"],
                values["routing_instance"],
                values["peer_ip"],
            ),
        )
        event_rows = {(str(r[0]), r[1]): r[2:] for r in cursor.fetchall()}
        if len(event_rows) != len(all_refs):
            raise ValueError("BGP evidence locator belongs to another session or is missing")

    def attach(refs, fact):
        added = []
        for index, ref in enumerate(refs):
            stamp, kind, fields, metadata = event_rows[(str(ref.event_id), ref.received_at)]
            if stamp is None or stamp > fact.effective_at:
                raise ValueError("BGP evidence is later than its effective fact")
            if kind == "bgp_session_diagnostic":
                if metadata.get("bgp_diagnostic_link_verified") is not True:
                    raise ValueError("unverified diagnostic evidence")
                cursor.execute(
                    """SELECT 1 FROM alert_events WHERE alert_id=%s AND event_id=%s
                    AND event_received_at=%s AND evidence_active""",
                    (str(alert_id), fields.get("related_event_id"), fields.get("related_event_received_at")),
                )
                if cursor.fetchone() is None:
                    raise ValueError("diagnostic target is not current alert evidence")
                role = "supporting_reason"
            elif fields.get("session_state") == "ESTABLISHED":
                role = "recovery"
            elif fields.get("session_state") == "DOWN":
                role = "trigger" if fact.role == "trigger" and index == 0 else "supporting_down"
            else:
                raise ValueError("invalid BGP evidence type")
            cursor.execute(
                """INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope,relation_type)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT (alert_id,event_id,event_received_at)
                DO UPDATE SET evidence_active=true,relation_type=EXCLUDED.relation_type,
                invalidated_at=NULL,invalidation_reason=NULL
                WHERE NOT alert_events.evidence_active""",
                (str(alert_id), str(ref.event_id), ref.received_at, lifecycle.scope, role),
            )
            if cursor.rowcount:
                added.append(ref.model_dump(mode="json"))
        return added

    def finish():
        if alert_id is None:
            return None
        snapshot = lifecycle.lock(cursor, alert_id)
        cursor.execute(
            "SELECT current_evidence_count,current_trigger_count FROM alert_evidence_counts WHERE alert_id=%s",
            (str(alert_id),),
        )
        current_evidence, current_trigger = cursor.fetchone()
        summary = {
            "schema_version": 1,
            "down_report_count": execution.state.down_report_count,
            "qualified_episode_count": execution.state.qualified_episode_count,
            "current_evidence_count": current_evidence,
            "current_trigger_count": current_trigger,
        }
        state = execution.state

        def stamp(value):
            return value.isoformat() if value is not None else None

        start_fields = {}
        if state.start_locator is not None:
            cursor.execute(
                "SELECT attributes FROM events WHERE id=%s AND received_at=%s AND correlation_scope=%s",
                (str(state.start_locator.event_id), state.start_locator.received_at, lifecycle.scope),
            )
            start_row = cursor.fetchone()
            start_fields = start_row[0] if start_row else {}
        recoveries = [fact.effective_at for fact in execution.facts if fact.decision == "RECOVER"]
        summary.update(
            {
                "session": values,
                "rule_key": group.rule_key,
                "rule_version": str(group.config_version),
                "handler_revision": group.handler_revision,
                "severity": 3,
                "phase": state.phase,
                "evidence_review_required": snapshot.review_required,
                "started_at": stamp(state.started_at),
                "deadline": (
                    stamp(state.started_at + timedelta(seconds=rule.handler.hold_down_seconds))
                    if state.started_at
                    else None
                ),
                "activation_effective_at": stamp(state.activation_effective_at),
                "last_observation": {
                    "state": state.last_state,
                    "event_time": stamp(state.last_time),
                    "locator": state.last_locator.model_dump(mode="json") if state.last_locator else None,
                },
                "start_reason": {
                    key: start_fields[key] for key in ("down_reason", "reason_raw") if key in start_fields
                },
                "coverage_epoch": state.coverage_epoch,
                "safe_since": stamp(context.safe_since),
                "uncertainty_reason": state.reason,
            }
        )
        if recoveries:
            summary["recovery_effective_at"] = stamp(max(recoveries))
        cursor.execute("SELECT evidence FROM alerts WHERE id=%s", (str(alert_id),))
        before_summary = cursor.fetchone()[0]
        if all(before_summary.get(key) == value for key, value in summary.items()):
            return alert_id
        cursor.execute("SELECT clock_timestamp()")
        summary["recorded_at"] = stamp(cursor.fetchone()[0])
        cursor.execute(
            "UPDATE alerts SET evidence=evidence || %s::jsonb WHERE id=%s RETURNING state_version",
            (json.dumps(summary), str(alert_id)),
        )
        version = cursor.fetchone()[0]
        lifecycle.record(
            cursor,
            alert_id,
            version,
            context.source_cutoff,
            "BGP_SNAPSHOT_UPDATED",
            dict(snapshot.state(), evidence=before_summary),
            dict(snapshot.state(), evidence=summary),
            [],
            source="correction" if execution.correction else "syslog",
        )
        return alert_id

    # A complete rebuild corrects current evidence before applying its final signal.
    if execution.correction and alert:
        cursor.execute(
            """SELECT event_id,event_received_at FROM alert_events
            WHERE alert_id=%s AND evidence_active""",
            (str(alert_id),),
        )
        old = {(str(x), t) for x, t in cursor.fetchall()}
        supported = {(str(x.event_id), x.received_at) for x in all_refs}
        invalidation = any(f.reason == "ACTIVATION_EVIDENCE_INVALIDATED" for f in execution.facts)
        positive = any(
            f.decision == "ACTIVATE"
            and f.role == "trigger"
            and (
                original.activation_effective_at is None
                or f.effective_at >= original.activation_effective_at
                or (execution.state.phase == "ACTIVE" and f.effective_at == execution.state.activation_effective_at)
            )
            for f in execution.facts
        )
        invalidated = old - supported
        additions = supported - old
        if invalidated or additions or execution.review_required or (positive and alert.review_required):
            lifecycle.correct(
                cursor,
                alert_id,
                rule_key=group.rule_key,
                rule_version=group.config_version,
                group_values=values,
                expected_version=alert.version,
                invalidated=invalidated,
                added=additions,
                confirmed=positive,
                require_review=(invalidation and not positive) or execution.review_required,
                effective_at=context.source_cutoff,
                reason="BGP_HISTORY_CORRECTION",
            )
            alert = lifecycle.lock(cursor, alert_id)
        # Rebuild may change the first DOWN anchor: update old as well as added roles.
        cursor.execute(
            "SELECT event_id,event_received_at,relation_type FROM alert_events WHERE alert_id=%s AND evidence_active",
            (str(alert_id),),
        )
        roles = {(str(event_id), stamp): role for event_id, stamp, role in cursor.fetchall()}
        changed_roles = []
        for fact in execution.facts:
            for index, ref in enumerate(fact.evidence):
                _, kind, fields, _ = event_rows[(str(ref.event_id), ref.received_at)]
                role = (
                    "supporting_reason"
                    if kind == "bgp_session_diagnostic"
                    else (
                        "recovery"
                        if fields.get("session_state") == "ESTABLISHED"
                        else "trigger" if fact.role == "trigger" and index == 0 else "supporting_down"
                    )
                )
                cursor.execute(
                    """UPDATE alert_events SET relation_type=%s WHERE alert_id=%s
                    AND event_id=%s AND event_received_at=%s AND relation_type IS DISTINCT FROM %s""",
                    (role, str(alert_id), str(ref.event_id), ref.received_at, role),
                )
                if cursor.rowcount:
                    changed_roles.append(
                        dict(
                            ref.model_dump(mode="json"),
                            before_role=roles.get((str(ref.event_id), ref.received_at)),
                            relation_type=role,
                        )
                    )
        if changed_roles:
            before_roles = alert.state()
            cursor.execute(
                "UPDATE alerts SET evidence_review_required=evidence_review_required "
                "WHERE id=%s RETURNING state_version",
                (str(alert_id),),
            )
            version = cursor.fetchone()[0]
            lifecycle.record(
                cursor,
                alert_id,
                version,
                context.source_cutoff,
                "BGP_EVIDENCE_ROLES_CORRECTED",
                before_roles,
                before_roles,
                changed_roles,
                source="correction",
            )
            alert = lifecycle.lock(cursor, alert_id)
        # Record missing effective transitions from the complete timeline without
        # replaying them through the live signal column. They become visible with
        # the final correction only when the encompassing transaction commits.
        prior_signal = "recovered"
        for fact in execution.facts:
            if fact.decision not in ("ACTIVATE", "RECOVER") or fact.role == "supporting_down":
                continue
            signal = "active" if fact.decision == "ACTIVATE" else "recovered"
            if signal == prior_signal:
                continue
            cursor.execute(
                """SELECT 1 FROM alert_state_history WHERE alert_id=%s AND effective_at=%s
                AND after_state->>'signal_status'=%s AND reason_code=ANY(%s)
                AND changed_event_locators=%s::jsonb
                AND before_state->>'signal_status' IS DISTINCT FROM after_state->>'signal_status'""",
                (
                    str(alert_id),
                    fact.effective_at,
                    signal,
                    [fact.reason, "NO_CHANGE"] if fact.decision == "RECOVER" else [fact.reason],
                    json.dumps([ref.model_dump(mode="json") for ref in fact.evidence]),
                ),
            )
            if cursor.fetchone() is None:
                before = dict(alert.state(), signal_status=prior_signal, effective_timeline=True)
                cursor.execute(
                    "UPDATE alerts SET evidence_review_required=evidence_review_required "
                    "WHERE id=%s RETURNING state_version",
                    (str(alert_id),),
                )
                version = cursor.fetchone()[0]
                lifecycle.record(
                    cursor,
                    alert_id,
                    version,
                    fact.effective_at,
                    fact.reason,
                    before,
                    dict(before, signal_status=signal),
                    [ref.model_dump(mode="json") for ref in fact.evidence],
                    source="correction",
                )
                alert = lifecycle.lock(cursor, alert_id)
            prior_signal = signal
        # An older qualified episode cannot resolve a newer invalidated activation.
        # The final observed WAITING phase is independent from active/review in DB.
        if invalidation and not positive:
            resolutions = [f for f in execution.facts if f.reason == "EVIDENCE_REVIEW_RESOLVED_ESTABLISHED"]
            if resolutions:
                fact = resolutions[-1]
                lifecycle.resolve_evidence_review(
                    cursor,
                    alert_id,
                    expected_version=alert.version,
                    frontier=context.source_cutoff,
                    evidence=fact.evidence,
                    proof=execution,
                )
            return finish()
        if execution.state.phase == "ACTIVE" and alert.signal == "recovered":
            cursor.execute(
                "UPDATE alerts SET signal_status='active' WHERE id=%s RETURNING state_version", (str(alert_id),)
            )
            version = cursor.fetchone()[0]
            lifecycle.record(
                cursor,
                alert_id,
                version,
                context.source_cutoff,
                "BGP_RECOVERY_CORRECTED",
                alert.state(),
                dict(alert.state(), signal_status="active"),
                [],
                source="correction",
            )
        elif execution.state.phase in ("ESTABLISHED", "WAITING") and alert.signal == "active":
            recovery = next((f for f in reversed(execution.facts) if f.decision == "RECOVER"), None)
            if recovery:
                lifecycle.recover(
                    cursor,
                    alert_id,
                    alert,
                    effective_at=recovery.effective_at,
                    reason="BGP_SESSION_ESTABLISHED",
                    outcome="bgp_session_established",
                    evidence=[x.model_dump(mode="json") for x in recovery.evidence],
                    source="correction",
                )
        return finish()

    for fact in execution.facts:
        if not fact.evidence:
            continue
        if alert_id is None:
            if fact.decision != "ACTIVATE":
                continue
            cursor.execute("SELECT hostname FROM devices WHERE id=%s", (values["device_id"],))
            device = cursor.fetchone()
            if device is None or rule.alert_severity != 3:
                raise ValueError("BGP requires device identity and Major revision")
            alert_id = uuid4()
            cursor.execute(
                """INSERT INTO alerts(id,incident_name,rule_key,rule_version,correlation_scope,
                group_values,hostname,root_cause_type,severity,first_seen,last_seen,event_count)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,'BGP_PEER_DOWN',3,%s,%s,1)""",
                (
                    str(alert_id),
                    f"BGP peer {values['peer_ip']} Down",
                    group.rule_key,
                    str(group.config_version),
                    lifecycle.scope,
                    encoded,
                    device[0],
                    fact.effective_at,
                    fact.effective_at,
                ),
            )
            alert = None
        else:
            alert = lifecycle.lock(cursor, alert_id)
        before = alert.state() if alert else {}
        added = attach(fact.evidence, fact)
        if not added:
            continue
        signal = (
            "active" if fact.decision == "ACTIVATE" else ("recovered" if fact.decision == "RECOVER" else alert.signal)
        )
        cursor.execute(
            """UPDATE alerts SET event_count=(SELECT count(*) FROM alert_events WHERE alert_id=%s),
            signal_status=%s,last_seen=GREATEST(last_seen,%s),
            evidence_review_required=CASE WHEN %s THEN false ELSE evidence_review_required END
            WHERE id=%s RETURNING state_version""",
            (
                str(alert_id),
                signal,
                fact.effective_at,
                fact.decision == "ACTIVATE" and fact.role == "trigger",
                str(alert_id),
            ),
        )
        version = cursor.fetchone()[0]
        after = lifecycle.lock(cursor, alert_id).state()
        lifecycle.record(
            cursor,
            alert_id,
            version,
            fact.effective_at,
            fact.reason,
            before,
            after,
            added,
            source="timer" if fact.reason == "BGP_DOWN_PERSISTENT" else "syslog",
        )
    return finish()
