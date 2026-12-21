"""Shared Storage v2 lifecycle writes and transaction-bound audit."""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.models.correlation_state import Checkpoint
from app.models.normalized_event import NormalizedEvent
from app.services.sliding_window import GroupKey, WindowEvaluation, _require_utc


@dataclass(frozen=True)
class AlertSnapshot:
    version: int
    signal: str
    workflow: str
    count: int
    last_seen: datetime
    review_required: bool
    rule_key: str
    rule_version: str
    group_values: dict

    def state(self):
        return {
            "signal_status": self.signal,
            "workflow_status": self.workflow,
            "event_count": self.count,
            "last_seen": self.last_seen.isoformat(),
            "evidence_review_required": self.review_required,
        }


class ResultCommitter:
    def __init__(self, connection, scope):
        self.connection = connection
        self.scope = scope

    def lock(self, cursor, alert_id):
        cursor.execute(
            """SELECT state_version,signal_status,workflow_status,event_count,last_seen,
                      evidence_review_required,rule_key,rule_version,group_values
               FROM alerts WHERE id=%s AND correlation_scope=%s FOR UPDATE""",
            (str(alert_id), self.scope),
        )
        row = cursor.fetchone()
        if row is None:
            raise ValueError("alert not found in scope")
        return AlertSnapshot(*row)

    def record(
        self, cursor, alert_id, version, effective_at, reason, before, after, locators, *, source=None, actor=None
    ):
        cursor.execute(
            """INSERT INTO alert_state_history(alert_id,state_version,effective_at,actor,decision_source,
                      reason_code,before_state,after_state,changed_event_locators)
               VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb)""",
            (
                str(alert_id),
                version,
                effective_at,
                actor,
                source,
                reason,
                json.dumps(before),
                json.dumps(after),
                json.dumps(locators),
            ),
        )
        # PostgreSQL delivers NOTIFY only if the transaction commits.
        payload = json.dumps({"alert_id": str(alert_id), "correlation_scope": self.scope})
        cursor.execute("SELECT pg_notify('n42_alert_changed', %s)", (payload,))
        return version

    def activate(
        self,
        cursor: Any,
        group_key: GroupKey,
        event: NormalizedEvent,
        checkpoint: Checkpoint,
        evaluation: WindowEvaluation,
        group_values: str,
    ) -> None:
        if group_key.correlation_scope != self.scope or event.correlation_scope != self.scope:
            raise ValueError("activation must stay in the alert scope")
        first_transition = next(
            index
            for index, item in enumerate(checkpoint.observations)
            if item.event_id == evaluation.transition_event_ids[0]
        )
        evidence = checkpoint.observations[max(0, first_transition - 1) :]
        self.activate_evidence(cursor, group_key, group_values, evidence, event.event_time, event.event_time)

    def activate_evidence(self, cursor, group_key, group_values, evidence, effective_at, last_seen, *, late=False):
        locators = [{"event_id": str(item.event_id), "received_at": item.received_at.isoformat()} for item in evidence]
        cursor.execute(
            """SELECT a.id,a.state_version,a.event_count,a.last_seen,a.signal_status,
                      a.workflow_status,a.rule_version,a.evidence_review_required FROM alerts a
               WHERE a.rule_key=%s AND a.correlation_scope=%s AND a.group_values=%s::jsonb
                 AND a.workflow_status<>'closed' FOR UPDATE""",
            (group_key.rule_key, self.scope, group_values),
        )
        existing = cursor.fetchone()
        if existing is None:
            cursor.execute("SELECT hostname FROM devices WHERE id=%s", (str(group_key.device_id),))
            device = cursor.fetchone()
            cursor.execute(
                "SELECT alert_severity FROM rules WHERE rule_key=%s AND version=%s AND handler_revision=%s",
                (group_key.rule_key, str(group_key.config_version), group_key.handler_revision),
            )
            revision = cursor.fetchone()
            if device is None or revision is None or revision[0] is None:
                raise RuntimeError("alert requires a device hostname and published severity")
            alert_id = uuid4()
            cursor.execute(
                """INSERT INTO alerts(id,incident_name,rule_key,rule_version,correlation_scope,
                      group_values,hostname,root_cause_type,severity,first_seen,last_seen,event_count)
                   VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,'LINK_FLAP',%s,%s,%s,%s)""",
                (
                    str(alert_id),
                    f"Giao diện mạng {group_key.interface_name} trên thiết bị {device[0]} đang bị dao động (Link Flap)",
                    group_key.rule_key,
                    str(group_key.config_version),
                    self.scope,
                    group_values,
                    device[0],
                    revision[0],
                    evidence[0].event_time,
                    last_seen,
                    len(evidence),
                ),
            )
            before_state = {}
            version = 1
        else:
            alert_id, old_version, old_count, old_last_seen, signal, workflow, owner_version, review = existing
            if owner_version != str(group_key.config_version):
                raise RuntimeError("activation requires the current revision owner")
            before_state = {
                "signal_status": signal,
                "workflow_status": workflow,
                "event_count": old_count,
                "last_seen": old_last_seen.isoformat(),
                "evidence_review_required": review,
            }
            version = old_version + 1
        added = []
        for item, locator in zip(evidence, locators, strict=True):
            cursor.execute(
                """INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope)
                   VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (str(alert_id), str(item.event_id), item.received_at, self.scope),
            )
            if cursor.rowcount:
                added.append(locator)
        if existing is not None:
            if not added:
                raise RuntimeError("threshold event added no alert evidence")
            cursor.execute(
                """UPDATE alerts SET event_count=event_count+%s,last_seen=GREATEST(last_seen,%s),
                      signal_status='active'
                   WHERE id=%s AND state_version=%s RETURNING state_version,event_count,last_seen""",
                (len(added), last_seen, str(alert_id), old_version),
            )
            version, count, last_seen = cursor.fetchone()
        else:
            count = len(evidence)
        after_state = {
            "signal_status": "active",
            "workflow_status": "new" if existing is None else workflow,
            "event_count": count,
            "last_seen": last_seen.isoformat(),
            "evidence_review_required": False if existing is None else review,
        }
        reason = "LINK_FLAP_ACTIVATED"
        if existing is not None:
            reason = "LINK_FLAP_REACTIVATED" if signal == "recovered" else "LINK_FLAP_EXTENDED"
        self.record(
            cursor,
            alert_id,
            version,
            effective_at,
            "LATE_LINK_FLAP_DETECTED" if late else reason,
            before_state,
            after_state,
            added,
            source="correction" if late else "syslog",
        )

    def recover(
        self, cursor, alert_id, snapshot, *, effective_at, reason, outcome, evidence, source="timer", coverage=None
    ):
        _require_utc(effective_at)
        if snapshot.workflow == "closed" or snapshot.signal != "active" or not evidence:
            raise ValueError("recovery requires an active alert and real evidence")
        cursor.execute(
            """UPDATE alerts SET signal_status='recovered'
               WHERE id=%s AND correlation_scope=%s AND state_version=%s AND signal_status='active'
                 AND workflow_status<>'closed' RETURNING state_version""",
            (str(alert_id), self.scope, snapshot.version),
        )
        changed = cursor.fetchone()
        if changed is None:
            raise RuntimeError("alert changed while applying recovery")
        before = snapshot.state()
        after = dict(before, signal_status="recovered", outcome=outcome)
        if coverage is not None:
            after["coverage"] = coverage
        return self.record(
            cursor,
            alert_id,
            changed[0],
            effective_at,
            reason,
            before,
            after,
            evidence,
            source=source,
        )

    def acknowledge(self, alert_id, *, actor, authorize, expected_version=None):
        return self._operator_change(alert_id, "ACK", actor, authorize, expected_version)

    def revoke_recovery(self, cursor, alert_id, snapshot, *, boundary, evidence):
        """Correct a proven invalid quiet boundary without losing operator state."""
        _require_utc(boundary)
        cursor.execute(
            """UPDATE alerts SET signal_status='active' WHERE id=%s AND correlation_scope=%s
               AND state_version=%s AND signal_status='recovered' AND workflow_status<>'closed'
               RETURNING state_version""",
            (str(alert_id), self.scope, snapshot.version),
        )
        changed = cursor.fetchone()
        if changed is None:
            raise RuntimeError("alert changed before recovery correction")
        before = dict(snapshot.state(), episode_boundary=boundary.isoformat())
        return self.record(
            cursor,
            alert_id,
            changed[0],
            boundary,
            "LATE_LINK_FLAP_RECOVERY_REVOKED",
            before,
            dict(before, signal_status="active", episode_boundary=None),
            [evidence],
            source="correction",
        )

    def close(self, alert_id, *, actor, authorize, expected_version):
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("a positive alert version is required")
        return self._operator_change(alert_id, "CLOSE", actor, authorize, expected_version)

    def _operator_change(self, alert_id, action, actor, authorize, expected_version=None):
        if not isinstance(actor, str) or not actor.strip() or authorize(actor, action, self.scope) is not True:
            raise PermissionError("authenticated operator with lifecycle permission required")
        if self.connection.autocommit or self.connection.get_transaction_status() != 0:
            raise RuntimeError("operator lifecycle actions require an idle transaction connection")
        with self.connection, self.connection.cursor() as cursor:
            alert = self.lock(cursor, alert_id)
            if action == "CLOSE":
                if alert.workflow == "closed":
                    return alert.version
                if alert.review_required:
                    raise ValueError("CLOSE requires resolved evidence review")
                if alert.signal != "recovered":
                    raise ValueError("CLOSE requires a committed recovered signal")
                if alert.version != expected_version:
                    raise ValueError("alert version changed since the operator read it")
                cursor.execute(
                    """SELECT decision_source,after_state->>'signal_status' FROM alert_state_history
                       WHERE alert_id=%s AND before_state->>'signal_status'
                             IS DISTINCT FROM after_state->>'signal_status'
                       ORDER BY state_version DESC LIMIT 1""",
                    (str(alert_id),),
                )
                recovery = cursor.fetchone()
                if not recovery or recovery[0] not in ("syslog", "timer", "correction") or recovery[1] != "recovered":
                    raise ValueError("CLOSE requires verified recovered history")
                workflow, reason = "closed", "OPERATOR_CLOSED"
            else:
                if alert.workflow == "closed":
                    raise ValueError("closed alerts are immutable")
                if expected_version is not None and alert.version != expected_version:
                    raise ValueError("alert version changed since the operator read it")
                if alert.workflow == "acknowledged":
                    return alert.version
                workflow, reason = "acknowledged", "OPERATOR_ACKNOWLEDGED"
            cursor.execute(
                """UPDATE alerts SET workflow_status=%s
                   WHERE id=%s AND correlation_scope=%s AND state_version=%s RETURNING state_version""",
                (workflow, str(alert_id), self.scope, alert.version),
            )
            before = alert.state()
            return self.record(
                cursor,
                alert_id,
                cursor.fetchone()[0],
                datetime.now(timezone.utc),
                reason,
                before,
                dict(before, workflow_status=workflow),
                [],
                actor=actor,
            )

    def correct(
        self,
        cursor,
        alert_id,
        *,
        rule_key,
        rule_version,
        group_values,
        expected_version,
        invalidated,
        effective_at,
        reason,
        added=(),
        confirmed=False,
        require_review=False,
    ):
        """Apply already-validated recomputation facts within the engine transaction."""
        _require_utc(effective_at)
        if not reason.strip() or len(reason) > 100 or not (invalidated or added or confirmed or require_review):
            raise ValueError("correction requires a bounded reason and evidence locators")
        alert = self.lock(cursor, alert_id)
        if alert.workflow == "closed" or (alert.rule_key, alert.rule_version, alert.group_values) != (
            rule_key,
            str(rule_version),
            group_values,
        ):
            raise ValueError("correction requires the current unclosed revision owner")
        normalized = sorted({(str(event_id), received_at) for event_id, received_at in invalidated})
        additions = sorted({(str(event_id), received_at) for event_id, received_at in added})
        invalidated_set = set(normalized)
        if invalidated_set.intersection(additions):
            raise ValueError("evidence cannot be added and invalidated together")
        for _, received_at in normalized + additions:
            _require_utc(received_at)
        legacy_locators = [{"event_id": event_id, "received_at": stamp.isoformat()} for event_id, stamp in normalized]
        locators = [dict(item, evidence_active=False) for item in legacy_locators]
        locators += [
            {"event_id": event_id, "received_at": stamp.isoformat(), "evidence_active": True}
            for event_id, stamp in additions
        ]
        if alert.version != expected_version:
            cursor.execute(
                """SELECT 1 FROM alert_state_history WHERE alert_id=%s AND state_version=%s
                   AND decision_source='correction' AND effective_at=%s AND reason_code=%s
                   AND (changed_event_locators=%s::jsonb OR changed_event_locators=%s::jsonb)""",
                (
                    str(alert_id),
                    expected_version + 1,
                    effective_at,
                    reason,
                    json.dumps(locators),
                    json.dumps(legacy_locators) if not additions else None,
                ),
            )
            if cursor.fetchone():
                return expected_version + 1
            raise ValueError("alert version changed before correction")
        cursor.execute("SELECT current_trigger_count FROM alert_evidence_counts WHERE alert_id=%s", (str(alert_id),))
        prior_current = cursor.fetchone()[0]
        for event_id, received_at in normalized + additions:
            cursor.execute(
                """SELECT evidence_active FROM alert_events WHERE alert_id=%s AND correlation_scope=%s
                   AND event_id=%s AND event_received_at=%s""",
                (str(alert_id), self.scope, event_id, received_at),
            )
            if (cursor.fetchone() == (True,)) != ((event_id, received_at) in invalidated_set):
                raise ValueError("correction evidence no longer matches the snapshot")
        for event_id, received_at in normalized:
            cursor.execute(
                """UPDATE alert_events SET evidence_active=false,invalidated_at=statement_timestamp(),
                          invalidation_reason=%s
                   WHERE alert_id=%s AND correlation_scope=%s AND event_id=%s AND event_received_at=%s""",
                (reason, str(alert_id), self.scope, event_id, received_at),
            )
        added_count = 0
        for event_id, received_at in additions:
            cursor.execute(
                """INSERT INTO alert_events(alert_id,event_id,event_received_at,correlation_scope)
                   VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (str(alert_id), event_id, received_at, self.scope),
            )
            added_count += cursor.rowcount
            if cursor.rowcount == 0:
                cursor.execute(
                    """UPDATE alert_events SET evidence_active=true,invalidated_at=NULL,invalidation_reason=NULL
                       WHERE alert_id=%s AND event_id=%s AND event_received_at=%s""",
                    (str(alert_id), event_id, received_at),
                )
        cursor.execute(
            """SELECT current_trigger_count FROM alert_evidence_counts WHERE alert_id=%s""", (str(alert_id),)
        )
        current = cursor.fetchone()[0]
        review = require_review or current == 0 or (alert.review_required and not confirmed)
        cursor.execute(
            """UPDATE alerts SET evidence_review_required=%s,event_count=event_count+%s
               WHERE id=%s AND state_version=%s
               RETURNING state_version""",
            (review, added_count, str(alert_id), alert.version),
        )
        before = dict(alert.state(), current_trigger_count=prior_current)
        return self.record(
            cursor,
            alert_id,
            cursor.fetchone()[0],
            effective_at,
            reason,
            before,
            dict(
                before,
                evidence_review_required=review,
                current_trigger_count=current,
                event_count=alert.count + added_count,
            ),
            locators,
            source="correction",
        )

    def apply_bgp(self, cursor, rule, group, original, execution, context):
        """Write handler facts in the batch transaction; never commit here."""
        from app.store.bgp_results import apply_bgp_results

        return apply_bgp_results(self, cursor, rule, group, original, execution, context)

    def resolve_evidence_review(self, cursor, alert_id, *, expected_version, frontier, evidence, proof):
        """Internal engine operation; operator ACK/CLOSE cannot resolve review.

        Proof is the complete typed BGP execution and its certified frontier.
        Validate the positive Established event again against the current DB row.
        """
        from app.services.bgp_runtime import BgpExecution

        if (
            not isinstance(proof, BgpExecution)
            or proof.evaluation_status != "READY"
            or not proof.correction
            or proof.review_required
            or proof.state is None
            or proof.state.phase != "ESTABLISHED"
            or proof.state.last_state != "ESTABLISHED"
            or proof.state.activation_effective_at is None
            or frontier < proof.state.activation_effective_at
            or not evidence
        ):
            raise ValueError("complete Established rebuild proof required")
        _require_utc(frontier)
        alert = self.lock(cursor, alert_id)
        if alert.workflow == "closed":
            raise ValueError("closed alerts are immutable")
        locator = proof.state.last_locator
        if locator not in evidence:
            raise ValueError("resolution must reference the final Established observation")
        cursor.execute(
            """SELECT e.event_time,e.attributes,e.device_id FROM events e
               JOIN alert_events ae ON ae.event_id=e.id AND ae.event_received_at=e.received_at
                 AND ae.correlation_scope=e.correlation_scope AND ae.evidence_active
                 AND ae.relation_type='recovery' AND ae.alert_id=%s
               WHERE e.id=%s AND e.received_at=%s AND e.correlation_scope=%s
                 AND e.event_type='bgp_session_observation'""",
            (str(alert_id), str(locator.event_id), locator.received_at, self.scope),
        )
        row = cursor.fetchone()
        if (
            row is None
            or row[0] != proof.state.last_time
            or row[0] > frontier
            or row[1].get("session_state") != "ESTABLISHED"
            or str(row[2]) != alert.group_values.get("device_id")
            or any(row[1].get(k) != alert.group_values.get(k) for k in ("peer_ip", "routing_instance"))
        ):
            raise ValueError("resolution evidence does not match the alert session")
        if not alert.review_required and alert.signal == "recovered":
            cursor.execute(
                """SELECT 1 FROM alert_state_history WHERE alert_id=%s
                AND reason_code='EVIDENCE_REVIEW_RESOLVED_ESTABLISHED' AND effective_at=%s
                AND changed_event_locators @> %s::jsonb""",
                (str(alert_id), frontier, json.dumps([locator.model_dump(mode="json")])),
            )
            if cursor.fetchone():
                return alert.version
        if alert.version != expected_version:
            raise ValueError("alert version changed before review resolution")
        if not alert.review_required or alert.signal not in ("active", "recovered"):
            raise ValueError("unclosed evidence review required")
        cursor.execute(
            """UPDATE alerts SET signal_status='recovered',evidence_review_required=false
               WHERE id=%s AND state_version=%s RETURNING state_version""",
            (str(alert_id), alert.version),
        )
        version = cursor.fetchone()[0]
        return self.record(
            cursor,
            alert_id,
            version,
            frontier,
            "EVIDENCE_REVIEW_RESOLVED_ESTABLISHED",
            alert.state(),
            dict(alert.state(), signal_status="recovered", evidence_review_required=False),
            [item.model_dump(mode="json") for item in evidence],
            source="correction",
        )
