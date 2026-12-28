"""Resolve open alert ownership and seed a new revision from one observation."""

import json
from uuid import UUID

from app.services.correlation_input import classify_rule_input
from app.services.rule_registry import RegistryError
from app.services.sliding_window import Observation
from app.store.correlation_events import project_pending_event


class RevisionOwner:
    def __init__(self, scope):
        self.scope = scope

    def current(self, cursor, rule_key, group_values, *, lock=False):
        cursor.execute(
            """SELECT r.id FROM alerts a
               JOIN rules r ON r.rule_key=a.rule_key AND r.version=a.rule_version
               WHERE a.rule_key=%s AND a.correlation_scope=%s AND a.group_values=%s::jsonb
                 AND a.workflow_status<>'closed'""" + (" FOR UPDATE OF a" if lock else ""),
            (rule_key, self.scope, group_values),
        )
        row = cursor.fetchone()
        return UUID(str(row[0])) if row else None

    @staticmethod
    def group_values(rule, event):
        values = {
            name: (str(event.device_id) if event.device_id else None) if name == "device_id" else event.fields.get(name)
            for name in rule.group_by
        }
        if rule.handler_key == "ip_conflict" and type(values.get("vlan_id")) is int:
            values["vlan_id"] = str(values["vlan_id"])
        if all(isinstance(value, str) and value.strip() for value in values.values()):
            return json.dumps(values)
        return None

    def lookup(self, cursor, event, snapshot):
        if event.correlation_scope != self.scope or snapshot.scope != self.scope:
            raise RegistryError("owner lookup scope mismatch")
        keys = {rule.rule_key for rule in snapshot.subscribed(event.event_type)}
        seen, owners = set(), {}
        # A pinned revision may not subscribe to this event. It still owns
        # the group and must prevent an enabled revision from starting one.
        for rule in snapshot.rules:
            if rule.rule_key not in keys or (rule.rule_key, rule.group_by) in seen:
                continue
            seen.add((rule.rule_key, rule.group_by))
            values = self.group_values(rule, event)
            if values is None:
                continue
            owner = self.current(cursor, rule.rule_key, values)
            if owner:
                if rule.rule_key in owners:
                    raise RegistryError("ambiguous unclosed revision owner")
                snapshot.by_id(owner)
                owners[rule.rule_key] = owner
        return owners

    @staticmethod
    def validate_grouping(snapshot, owner_rule_ids):
        enabled = {rule.rule_key: rule for rule in snapshot.rules if rule.enabled}
        for rule_id in owner_rule_ids:
            owner = snapshot.by_id(rule_id)
            replacement = enabled.get(owner.rule_key)
            if replacement and (
                replacement.group_by != owner.group_by
                or getattr(replacement.handler, "interface_layer", None)
                != getattr(owner.handler, "interface_layer", None)
            ):
                raise RegistryError("grouping or layer changes require controlled owner migration")

    def latest_closed(self, cursor, rule_key, group_values):
        cursor.execute(
            """SELECT a.id, GREATEST(a.last_seen,h.effective_at) FROM alerts a
               LEFT JOIN LATERAL (
                   SELECT effective_at FROM alert_state_history
                   WHERE alert_id=a.id AND after_state->>'signal_status'='recovered'
                     AND before_state->>'signal_status' IS DISTINCT FROM 'recovered'
                     AND decision_source IS NOT NULL ORDER BY state_version DESC LIMIT 1
               ) h ON true
               WHERE a.rule_key=%s AND a.correlation_scope=%s AND a.group_values=%s::jsonb
                 AND a.workflow_status='closed' ORDER BY a.updated_at DESC,a.id LIMIT 1""",
            (rule_key, self.scope, group_values),
        )
        row = cursor.fetchone()
        return (UUID(str(row[0])), row[1]) if row else (None, None)

    def baseline(self, cursor, rule, group, event, context, clock_verified):
        if context.safe_since is None:
            return None
        cursor.execute(
            """SELECT id,event_type,event_time,time_status,received_at,attributes,source_metadata,normalization_status
               FROM events e WHERE e.correlation_scope=%s AND e.device_id=%s AND e.event_type=%s
                 AND e.attributes->>'interface_name'=%s AND e.attributes->>'interface_layer'=%s
                 AND e.correlation_status='processed' AND e.normalization_status IN ('success','partial')
                 AND e.time_status IN ('parsed','inferred') AND e.event_time>=%s AND e.event_time<%s
                 AND EXISTS (
                   SELECT 1 FROM rules r JOIN LATERAL
                     jsonb_array_elements(COALESCE(e.correlation_details->'rule_dispositions','[]'::jsonb)) d
                     ON d->>'rule_id'=r.id::text AND d->>'kind'='APPLY'
                   WHERE r.rule_key=%s
                 )
               ORDER BY e.event_time DESC,e.received_at DESC,e.id DESC LIMIT 2""",
            (
                self.scope,
                str(group.device_id),
                event.event_type,
                group.interface_name,
                rule.handler.interface_layer,
                context.safe_since,
                event.event_time,
                rule.rule_key,
            ),
        )
        rows = cursor.fetchall()
        if not rows:
            return None
        if (
            len(rows) == 2
            and rows[0][2] == rows[1][2]
            and (rows[0][5].get("interface_state") != rows[1][5].get("interface_state"))
        ):
            return None
        event_id, event_type, event_time, time_status, received_at, fields, metadata, normalization = rows[0]
        projected = project_pending_event(
            dict(
                id=UUID(str(event_id)),
                event_type=event_type,
                event_time=event_time,
                time_status=time_status,
                received_at=received_at,
                device_id=group.device_id,
                correlation_scope=self.scope,
                attributes=fields,
                source_metadata=metadata,
                normalization_status=normalization,
                correlation_status="pending",
            )
        )
        if (
            classify_rule_input(
                projected,
                rule,
                scope=self.scope,
                source_cutoff=context.source_cutoff,
                time_verified=clock_verified,
            ).kind
            != "APPLY"
        ):
            return None
        return Observation(group, projected.event_id, event_time, fields["interface_state"], received_at)
