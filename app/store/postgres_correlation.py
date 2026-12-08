"""Storage v2 adapter for one finalized LinkFlap event per transaction."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from app.models.normalized_event import NormalizedEvent
from app.models.correlation_state import Checkpoint, restore_checkpoint, checkpoint_payload
from app.handlers.link_flap import LinkFlapHandler
from app.models.rule_config import LinkFlapDefinition
from app.services.correlation_input import InputDecision
from app.services.sliding_window import GroupKey, WindowEvaluation, canonical_rule_version
from app.services.handler_contract import EvaluationContext, validate_result
from app.services.source_coverage import CutoffDecision
from app.services.rule_registry import RegistryError, RegistrySnapshot, RuleRegistry, default_registrations
from app.store.correlation_events import project_pending_event

MAX_CHECKPOINT_OBSERVATIONS = 10_000
LINK_FLAP_QUIET_SECONDS = 60


class PostgresCorrelationStore:
    def __init__(self, connection: Any, *, scope: str, owner_instance_id: str, owner_lock_key: int = 37) -> None:
        self.connection = connection
        self.scope = scope
        self.owner_instance_id = owner_instance_id
        self.owner_lock_key = owner_lock_key
        self._owns_lock = False
        self._rule_registry = RuleRegistry(default_registrations())
        self._registry_snapshot: RegistrySnapshot | None = None

    def acquire_owner(self) -> None:
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(42, %s)", (self.owner_lock_key,))
            acquired = cursor.fetchone()[0]
        self.connection.commit()
        if not acquired:
            raise RuntimeError("correlation worker is not the owner")
        self._owns_lock = True

    def _require_owner(self) -> None:
        if not self._owns_lock or self.connection.closed:
            raise RuntimeError("correlation worker has no live owner connection")

    def can_evict_group(
        self, group: GroupKey, expected_version: int, *, source_cutoff: datetime, allow_batch_id=None
    ) -> bool:
        """Fail closed on active alerts, uncommitted work, stale generation or idle time.

        The single advisory-lock owner serializes checkpoint mutation with this
        check and cache removal. The checkpoint stays in PostgreSQL for cold-load.
        Scope-wide inflight work blocks eviction; pending events are narrowed to
        the group only when their identity is known.
        """
        self._require_owner()
        if group.correlation_scope != self.scope:
            return False
        with self.connection:
            with self.connection.cursor() as cursor:
                rule_id = self._rule_id(cursor, group)
                cursor.execute(
                    """SELECT s.checkpoint_version,s.updated_at<=now()-interval '60 seconds',
                              s.next_check_at IS NULL OR s.next_check_at<=%s,
                              r.definition,s.state_payload
                       FROM rule_group_states s JOIN rules r ON r.id=s.rule_id
                       WHERE s.rule_id=%s AND s.correlation_scope=%s AND s.group_values=%s::jsonb
                       FOR UPDATE OF s""",
                    (source_cutoff, str(rule_id), self.scope, self._group_values(group)),
                )
                row = cursor.fetchone()
                if row is None or row[0] != expected_version or not row[1] or not row[2]:
                    return False
                # Use this group's own revision, not the incoming group's window.
                definition = LinkFlapDefinition.model_validate(row[3])
                state = restore_checkpoint(group, row[4], expected_version)
                handler = LinkFlapHandler(
                    definition.parameters.window_seconds,
                    definition.parameters.min_transitions,
                    definition.recovery.quiet_seconds,
                    definition.parameters.interface_layer,
                )
                context = EvaluationContext(group, source_cutoff, datetime.now(timezone.utc))
                if not handler.can_evict(state, context).allowed:
                    return False
                cursor.execute(
                    """SELECT
                       EXISTS(SELECT 1 FROM alerts WHERE rule_key=%s AND correlation_scope=%s
                         AND group_values=%s::jsonb AND signal_status='active' AND workflow_status<>'closed')
                       OR EXISTS(SELECT 1 FROM pipeline_runtime_status WHERE component='correlation'
                         AND correlation_scope=%s AND details->'inflight' IS NOT NULL
                         AND (%s IS NULL OR details->'inflight'->>'batch_id' IS DISTINCT FROM %s))
                       OR EXISTS(SELECT 1 FROM events e WHERE e.correlation_scope=%s
                         AND e.correlation_status IN ('pending','failed')
                         AND (e.event_type='interface_state_change' OR e.event_type IS NULL)
                         AND (e.device_id IS NULL OR (e.device_id=%s AND (
                           e.attributes->>'interface_name'=%s
                           OR NULLIF(BTRIM(e.attributes->>'interface_name'),'') IS NULL
                           OR jsonb_typeof(e.attributes->'interface_name') IS DISTINCT FROM 'string'))))
                       OR EXISTS(SELECT 1 FROM events e WHERE e.correlation_scope=%s
                         AND e.correlation_details->'guard'->>'kind'='BLOCKED_FOR_QUIET'
                         AND e.correlation_details->'guard'->>'released_at' IS NULL
                         AND (e.correlation_details->'guard'->>'scope_kind'='scope'
                           OR (e.correlation_details->'guard'->>'device_id'=%s AND (
                             e.correlation_details->'guard'->>'scope_kind'='device'
                             OR e.correlation_details->'guard'->>'interface_name'=%s))))""",
                    (
                        group.rule_key,
                        self.scope,
                        self._group_values(group),
                        self.scope,
                        str(allow_batch_id) if allow_batch_id is not None else None,
                        str(allow_batch_id) if allow_batch_id is not None else None,
                        self.scope,
                        str(group.device_id),
                        group.interface_name,
                        self.scope,
                        str(group.device_id),
                        group.interface_name,
                    ),
                )
                return not cursor.fetchone()[0]

    def _rule_id(self, cursor: Any, group: GroupKey) -> UUID:
        cursor.execute(
            "SELECT id FROM rules WHERE rule_key=%s AND version=%s AND handler_revision=%s",
            (group.rule_key, str(group.config_version), group.handler_revision),
        )
        row = cursor.fetchone()
        if row is None:
            raise RuntimeError("published rule revision is unavailable")
        return UUID(str(row[0]))

    @staticmethod
    def _group_values(group: GroupKey) -> str:
        return json.dumps({"device_id": str(group.device_id), "interface_name": group.interface_name})

    def load_pending_event(self, event_id: UUID, received_at: datetime) -> NormalizedEvent | None:
        self._require_owner()
        with self.connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,event_type,event_time,time_status,received_at,device_id,
                          correlation_scope,attributes,source_metadata,
                          normalization_status,correlation_status
                   FROM events WHERE id=%s AND received_at=%s AND correlation_scope=%s
                     AND normalization_status IN ('success','partial')
                     AND correlation_status='pending'""",
                (str(event_id), received_at, self.scope),
            )
            values = cursor.fetchone()
            columns = [column[0] for column in cursor.description]
        self.connection.commit()
        if values is None:
            return None
        row = dict(zip(columns, values, strict=True))
        row["id"] = UUID(str(row["id"]))
        if row["device_id"] is not None:
            row["device_id"] = UUID(str(row["device_id"]))
        return project_pending_event(row)

    def finalize_input(
        self,
        event: NormalizedEvent,
        decision: InputDecision,
        *,
        rule_key: str,
        config_version: int,
        handler_revision: str,
    ) -> None:
        self._require_owner()
        if decision.kind not in ("NOT_APPLICABLE", "INVALID_FOR_RULE"):
            raise ValueError("only terminal non-APPLY decisions can be finalized")
        guard = None
        if decision.kind == "INVALID_FOR_RULE" and event.event_type == "interface_state_change":
            name = event.fields.get("interface_name")
            guard = {
                "kind": "BLOCKED_FOR_QUIET",
                "reason_code": decision.reason_code,
                "scope_kind": (
                    "group"
                    if event.device_id and isinstance(name, str) and name.strip()
                    else ("device" if event.device_id else "scope")
                ),
                "device_id": str(event.device_id) if event.device_id else None,
                "interface_name": name if isinstance(name, str) and name.strip() else None,
                "raised_at": event.received_at.isoformat(),
                "released_at": None,
            }
        with self.connection:
            with self.connection.cursor() as cursor:
                cursor.execute(
                    "SELECT id FROM rules WHERE rule_key=%s AND version=%s AND handler_revision=%s",
                    (rule_key, str(config_version), handler_revision),
                )
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError("published rule revision is unavailable")
                rule_id = str(row[0])
                details = {
                    "contract_version": 1,
                    "registry_rule_ids": [rule_id],
                    "rule_dispositions": [
                        {"rule_id": rule_id, "kind": decision.kind, "reason_code": decision.reason_code}
                    ],
                }
                if guard is not None:
                    guard["rule_id"] = rule_id
                    guard["causal_event_id"] = str(event.event_id)
                    details["guard"] = guard
                cursor.execute(
                    """UPDATE events SET correlation_status='processed',
                           correlation_details=correlation_details || %s::jsonb
                       WHERE id=%s AND received_at=%s AND correlation_scope=%s
                         AND correlation_status='pending'""",
                    (json.dumps(details), str(event.event_id), event.received_at, self.scope),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("input locator is no longer pending")

    def claim_event(self, group_key: GroupKey, event: NormalizedEvent) -> UUID:
        self._require_owner()
        if group_key.correlation_scope != self.scope:
            raise ValueError("claim scope differs from owner scope")
        with self.connection:
            with self.connection.cursor() as cursor:
                rule_id = self._rule_id(cursor, group_key)
                cursor.execute(
                    """INSERT INTO pipeline_runtime_status
                       (component,correlation_scope,owner_instance_id,status)
                       VALUES ('correlation',%s,%s,'running')
                       ON CONFLICT (component,correlation_scope) DO NOTHING""",
                    (self.scope, self.owner_instance_id),
                )
                cursor.execute(
                    """SELECT details->'inflight' FROM pipeline_runtime_status
                       WHERE component='correlation' AND correlation_scope=%s FOR UPDATE""",
                    (self.scope,),
                )
                inflight = cursor.fetchone()[0]
                locator = {"event_id": str(event.event_id), "received_at": event.received_at.isoformat()}
                if inflight is not None:
                    if (
                        inflight.get("event_locators") != [locator]
                        or inflight.get("registry_rule_ids") != [str(rule_id)]
                        or inflight.get("owner_instance_id") != self.owner_instance_id
                    ):
                        raise RuntimeError("another work receipt is already in progress")
                    return UUID(inflight["batch_id"])
                batch_id = uuid4()
                receipt = {
                    "batch_id": str(batch_id),
                    "event_locators": [locator],
                    "registry_rule_ids": [str(rule_id)],
                    "owner_instance_id": self.owner_instance_id,
                }
                cursor.execute(
                    """UPDATE pipeline_runtime_status
                       SET details=jsonb_set(details,'{inflight}',%s::jsonb,true),
                           owner_instance_id=%s,row_version=row_version+1
                       WHERE component='correlation' AND correlation_scope=%s""",
                    (json.dumps(receipt), self.owner_instance_id, self.scope),
                )
        return batch_id

    def load_checkpoint(self, group_key: GroupKey) -> Checkpoint:
        self._require_owner()
        with self.connection.cursor() as cursor:
            rule_id = self._rule_id(cursor, group_key)
            cursor.execute(
                """SELECT state_schema_version,state_payload,checkpoint_version
                   FROM rule_group_states WHERE rule_id=%s AND correlation_scope=%s
                     AND group_values=%s::jsonb""",
                (str(rule_id), self.scope, self._group_values(group_key)),
            )
            row = cursor.fetchone()
        self.connection.commit()
        if row is None:
            return Checkpoint(0, (), True)
        schema_version, payload, checkpoint_version = row
        return restore_checkpoint(group_key, payload, checkpoint_version, schema_version)

    def has_alert_history(self, group_key: GroupKey) -> bool:
        self._require_owner()
        with self.connection.cursor() as cursor:
            cursor.execute(
                """SELECT 1 FROM alerts WHERE rule_key=%s AND correlation_scope=%s
                   AND group_values=%s::jsonb LIMIT 1""",
                (group_key.rule_key, self.scope, self._group_values(group_key)),
            )
            found = cursor.fetchone() is not None
        self.connection.commit()
        return found

    def defer_rebuild(self, group_key: GroupKey, event: NormalizedEvent, batch_id: UUID, reason_code: str) -> None:
        """Keep a blocked late locator pending while allowing other groups to progress."""
        self._require_owner()
        if group_key.correlation_scope != self.scope:
            raise ValueError("rebuild scope differs from owner scope")
        with self.connection:
            with self.connection.cursor() as cursor:
                rule_id = self._rule_id(cursor, group_key)
                cursor.execute(
                    """SELECT details->'inflight' FROM pipeline_runtime_status
                       WHERE component='correlation' AND correlation_scope=%s FOR UPDATE""",
                    (self.scope,),
                )
                row = cursor.fetchone()
                receipt = row[0] if row is not None else None
                locator = {"event_id": str(event.event_id), "received_at": event.received_at.isoformat()}
                if (
                    receipt is None
                    or receipt.get("batch_id") != str(batch_id)
                    or receipt.get("event_locators") != [locator]
                    or receipt.get("registry_rule_ids") != [str(rule_id)]
                    or receipt.get("owner_instance_id") != self.owner_instance_id
                ):
                    raise RuntimeError("work receipt does not match the deferred rebuild")
                detected_at = datetime.now(timezone.utc).isoformat()
                details = {
                    "rebuild": {"status": "BLOCKED_REBUILD", "reason_code": reason_code, "detected_at": detected_at},
                    "guard": {
                        "kind": "BLOCKED_FOR_QUIET",
                        "reason_code": reason_code,
                        "scope_kind": "group",
                        "device_id": str(group_key.device_id),
                        "interface_name": group_key.interface_name,
                        "rule_id": str(rule_id),
                        "causal_event_id": str(event.event_id),
                        "raised_at": detected_at,
                        "released_at": None,
                    },
                }
                cursor.execute(
                    """UPDATE events SET correlation_details=correlation_details || %s::jsonb
                       WHERE id=%s AND received_at=%s AND correlation_scope=%s
                         AND correlation_status='pending'""",
                    (json.dumps(details), str(event.event_id), event.received_at, self.scope),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("deferred event locator is no longer pending")
                cursor.execute(
                    """UPDATE pipeline_runtime_status SET details=details-'inflight',row_version=row_version+1
                       WHERE component='correlation' AND correlation_scope=%s""",
                    (self.scope,),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("work receipt disappeared during defer")

    def load_enabled_link_flap(self) -> tuple[int | str, str, LinkFlapDefinition] | None:
        """Compatibility adapter; runtime configuration is validated by the registry."""
        rules = [
            rule
            for rule in self.load_rule_registry().rules
            if rule.enabled and rule.rule_key == "interface_link_flap" and rule.handler_key == "link_flap"
        ]
        if not rules:
            return None
        if len(rules) != 1:
            raise RuntimeError("multiple enabled LinkFlap revisions")
        rule = rules[0]
        return (
            canonical_rule_version(rule.version),
            rule.handler_revision,
            LinkFlapDefinition.model_validate(rule.definition),
        )

    def load_rule_registry(self) -> RegistrySnapshot:
        """Pin a validated DB snapshot at startup, including checkpoint/receipt owners.

        No live reload or YAML fallback. A controlled configuration switch requires
        a fresh owner process; existing work receipts must be reconciled separately.
        """
        self._require_owner()
        if self._registry_snapshot is not None:
            return self._registry_snapshot
        with self.connection:
            with self.connection.cursor() as cursor:
                cursor.execute(
                    """SELECT rule_id FROM rule_group_states WHERE correlation_scope=%s
                    UNION SELECT r.id FROM alerts a JOIN rules r ON r.rule_key=a.rule_key AND r.version=a.rule_version
                    WHERE a.correlation_scope=%s AND a.workflow_status<>'closed'""",
                    (self.scope, self.scope),
                )
                required = {UUID(str(row[0])) for row in cursor.fetchall()}
                cursor.execute(
                    """SELECT details->'inflight' FROM pipeline_runtime_status
                                WHERE component='correlation' AND correlation_scope=%s""",
                    (self.scope,),
                )
                receipt_row = cursor.fetchone()
                receipt = receipt_row[0] if receipt_row else None
                if receipt is not None:
                    if not isinstance(receipt, dict) or not isinstance(receipt.get("registry_rule_ids"), list):
                        raise RegistryError("invalid durable registry receipt")
                    try:
                        required.update(UUID(value) for value in receipt["registry_rule_ids"])
                    except (TypeError, ValueError, AttributeError) as exc:
                        raise RegistryError("invalid durable registry revision references") from exc
                cursor.execute("""SELECT id,rule_key,version,name,handler_key,handler_revision,
                              enabled,activated_at,alert_severity,definition
                       FROM rules ORDER BY rule_key,version""")
                columns = [column[0] for column in cursor.description]
                rows = []
                for values in cursor.fetchall():
                    row = dict(zip(columns, values, strict=True))
                    row["id"] = UUID(str(row["id"]))
                    if row["enabled"] or row["activated_at"] is None or row["id"] in required:
                        rows.append(row)
        snapshot = self._rule_registry.load(rows, scope=self.scope, required_rule_ids=required)
        self._registry_snapshot = snapshot
        return snapshot

    def lookup_rule_owners(self, event: NormalizedEvent, snapshot: RegistrySnapshot) -> dict[str, UUID]:
        """Read current unclosed owners, including recovered alerts absent from RAM."""
        self._require_owner()
        if event.correlation_scope != self.scope or snapshot.scope != self.scope:
            raise RegistryError("owner lookup scope mismatch")
        groups: dict[str, set[tuple[str, ...]]] = {}
        for rule in snapshot.subscribed(event.event_type):
            groups.setdefault(rule.rule_key, set()).add(rule.group_by)
        owners = {}
        with self.connection:
            with self.connection.cursor() as cursor:
                for key, shapes in groups.items():
                    if len(shapes) != 1:
                        raise RegistryError("grouping changes require controlled owner migration")
                    values = {}
                    for name in next(iter(shapes)):
                        value = (
                            str(event.device_id) if name == "device_id" and event.device_id else event.fields.get(name)
                        )
                        if (
                            value is None
                            or isinstance(value, (dict, list))
                            or (isinstance(value, str) and not value.strip())
                        ):
                            break
                        values[name] = value
                    else:
                        cursor.execute(
                            """SELECT r.id FROM alerts a
                            JOIN rules r ON r.rule_key=a.rule_key AND r.version=a.rule_version
                            WHERE a.rule_key=%s AND a.correlation_scope=%s AND a.group_values=%s::jsonb
                              AND a.workflow_status<>'closed'""",
                            (key, self.scope, json.dumps(values)),
                        )
                        rows = cursor.fetchall()
                        if len(rows) > 1:
                            raise RegistryError("ambiguous unclosed revision owner")
                        if rows:
                            owner_id = UUID(str(rows[0][0]))
                            snapshot.by_id(owner_id)
                            owners[key] = owner_id
        return owners

    def list_pending_finalized(
        self, *, source_cutoff: datetime, limit: int
    ) -> list[tuple[UUID, datetime, datetime | None]]:
        self._require_owner()
        if type(limit) is not int or limit <= 0:
            raise ValueError("limit must be positive")
        with self.connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,received_at,event_time FROM events
                   WHERE correlation_scope=%s AND normalization_status IN ('success','partial')
                     AND correlation_status='pending'
                     AND correlation_details->'rebuild'->>'status' IS DISTINCT FROM 'BLOCKED_REBUILD'
                     AND (event_time<=%s OR event_time IS NULL)
                   ORDER BY event_time NULLS FIRST,received_at,id LIMIT %s""",
                (self.scope, source_cutoff, limit),
            )
            rows = cursor.fetchall()
        self.connection.commit()
        return [(UUID(str(event_id)), received_at, event_time) for event_id, received_at, event_time in rows]

    def _commit_alert(
        self,
        cursor: Any,
        group_key: GroupKey,
        event: NormalizedEvent,
        checkpoint: Checkpoint,
        evaluation: WindowEvaluation,
    ) -> None:
        first_transition = next(
            index
            for index, item in enumerate(checkpoint.observations)
            if item.event_id == evaluation.transition_event_ids[0]
        )
        evidence = checkpoint.observations[max(0, first_transition - 1) :]
        locators = [{"event_id": str(item.event_id), "received_at": item.received_at.isoformat()} for item in evidence]
        cursor.execute(
            """SELECT a.id,a.state_version,a.event_count,a.last_seen,a.signal_status,
                      a.workflow_status FROM alerts a
               WHERE a.rule_key=%s AND a.correlation_scope=%s AND a.group_values=%s::jsonb
                 AND a.workflow_status<>'closed' FOR UPDATE""",
            (group_key.rule_key, self.scope, self._group_values(group_key)),
        )
        existing = cursor.fetchone()
        if existing is None:
            cursor.execute("SELECT hostname FROM devices WHERE id=%s", (str(group_key.device_id),))
            device = cursor.fetchone()
            cursor.execute(
                "SELECT alert_severity FROM rules WHERE rule_key=%s AND version=%s AND handler_revision=%s",
                (group_key.rule_key, str(group_key.config_version), group_key.handler_revision),
            )
            severity = cursor.fetchone()[0]
            if device is None or severity is None:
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
                    self._group_values(group_key),
                    device[0],
                    severity,
                    evidence[0].event_time,
                    event.event_time,
                    len(evidence),
                ),
            )
            before_state = {}
            version = 1
        else:
            alert_id, old_version, old_count, old_last_seen, signal, workflow = existing
            if workflow == "closed":
                raise RuntimeError("existing alert is closed")
            before_state = {
                "signal_status": signal,
                "workflow_status": workflow,
                "event_count": old_count,
                "last_seen": old_last_seen.isoformat(),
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
                   WHERE id=%s RETURNING state_version,event_count,last_seen""",
                (len(added), event.event_time, str(alert_id)),
            )
            version, count, last_seen = cursor.fetchone()
        else:
            count, last_seen = len(evidence), event.event_time
        after_state = {
            "signal_status": "active",
            "workflow_status": "new" if existing is None else workflow,
            "event_count": count,
            "last_seen": last_seen.isoformat(),
        }
        cursor.execute(
            """INSERT INTO alert_state_history(alert_id,state_version,effective_at,
                  decision_source,reason_code,before_state,after_state,changed_event_locators)
               VALUES (%s,%s,%s,'syslog',%s,%s::jsonb,%s::jsonb,%s::jsonb)""",
            (
                str(alert_id),
                version,
                event.event_time,
                (
                    "LINK_FLAP_ACTIVATED"
                    if existing is None
                    else ("LINK_FLAP_REACTIVATED" if signal == "recovered" else "LINK_FLAP_EXTENDED")
                ),
                json.dumps(before_state),
                json.dumps(after_state),
                json.dumps(added),
            ),
        )

    def _write_checkpoint(self, cursor, group_key, expected_version, event, checkpoint, next_check_at):
        if checkpoint.version != expected_version + 1:
            raise RuntimeError("checkpoint generation must advance exactly once per operation")
        payload = checkpoint_payload(checkpoint)
        encoded = json.dumps(payload)
        if len(encoded.encode()) > 262_144:
            raise RuntimeError("checkpoint payload budget exceeded")
        rule_id = self._rule_id(cursor, group_key)
        if expected_version == 0:
            cursor.execute(
                """INSERT INTO rule_group_states
                (rule_id,correlation_scope,group_values,state_schema_version,state_payload,
                 checkpoint_version,last_event_id,last_event_received_at,next_check_at)
                VALUES (%s,%s,%s::jsonb,1,%s::jsonb,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (
                    str(rule_id),
                    self.scope,
                    self._group_values(group_key),
                    encoded,
                    checkpoint.version,
                    str(event.event_id),
                    event.received_at,
                    next_check_at,
                ),
            )
        else:
            cursor.execute(
                """UPDATE rule_group_states SET state_payload=%s::jsonb,checkpoint_version=%s,
                last_event_id=%s,last_event_received_at=%s,next_check_at=%s,updated_at=now()
                WHERE rule_id=%s AND correlation_scope=%s AND group_values=%s::jsonb AND checkpoint_version=%s""",
                (
                    encoded,
                    checkpoint.version,
                    str(event.event_id),
                    event.received_at,
                    next_check_at,
                    str(rule_id),
                    self.scope,
                    self._group_values(group_key),
                    expected_version,
                ),
            )
        if cursor.rowcount != 1:
            raise RuntimeError("checkpoint version changed during evaluation")

    def commit_result(
        self,
        *,
        group_key: GroupKey,
        expected_version: int,
        batch_id: UUID,
        event: NormalizedEvent,
        checkpoint: Checkpoint,
        evaluation: WindowEvaluation,
    ) -> None:
        self._require_owner()
        last_transition = checkpoint.last_transition_at
        next_check_at = (
            last_transition + timedelta(seconds=LINK_FLAP_QUIET_SECONDS) if last_transition is not None else None
        )
        with self.connection:
            with self.connection.cursor() as cursor:
                rule_id = self._rule_id(cursor, group_key)
                cursor.execute(
                    """SELECT details->'inflight' FROM pipeline_runtime_status
                       WHERE component='correlation' AND correlation_scope=%s FOR UPDATE""",
                    (self.scope,),
                )
                row = cursor.fetchone()
                receipt = row[0] if row is not None else None
                locator = {"event_id": str(event.event_id), "received_at": event.received_at.isoformat()}
                if (
                    receipt is None
                    or receipt.get("batch_id") != str(batch_id)
                    or receipt.get("event_locators") != [locator]
                    or receipt.get("registry_rule_ids") != [str(rule_id)]
                    or receipt.get("owner_instance_id") != self.owner_instance_id
                ):
                    raise RuntimeError("work receipt does not match the result")
                self._write_checkpoint(cursor, group_key, expected_version, event, checkpoint, next_check_at)
                if evaluation.threshold_met:
                    self._commit_alert(cursor, group_key, event, checkpoint, evaluation)
                details = {
                    "contract_version": 1,
                    "registry_rule_ids": [str(rule_id)],
                    "rule_dispositions": [{"rule_id": str(rule_id), "kind": "APPLY"}],
                }
                cursor.execute(
                    """UPDATE events SET correlation_status='processed',
                           correlation_details=correlation_details || %s::jsonb
                       WHERE id=%s AND received_at=%s AND correlation_scope=%s
                         AND correlation_status='pending'""",
                    (json.dumps(details), str(event.event_id), event.received_at, self.scope),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("event locator is no longer pending")
                cursor.execute(
                    """UPDATE pipeline_runtime_status
                       SET details=details-'inflight',row_version=row_version+1
                       WHERE component='correlation' AND correlation_scope=%s""",
                    (self.scope,),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("work receipt disappeared during commit")

    def recover_due_alerts(self, decision: CutoffDecision, *, limit: int = 100, touched=None) -> int:
        if not decision.timer_allowed or decision.source_cutoff is None or decision.safe_since is None:
            return 0
        with self.connection:
            with self.connection.cursor() as cursor:
                return self._recover_due_alerts(cursor, decision, limit=limit, touched=touched)

    def _recover_due_alerts(
        self, cursor, decision: CutoffDecision, *, limit: int = 100, batch_id=None, touched=None
    ) -> int:
        self._require_owner()
        cutoff = decision.source_cutoff
        if not decision.timer_allowed or cutoff is None or decision.safe_since is None:
            return 0
        if type(limit) is not int or limit <= 0:
            raise ValueError("limit must be positive")
        resolved = 0
        cursor.execute(
            "SELECT 1 FROM events WHERE correlation_scope=%s AND correlation_status='failed' LIMIT 1", (self.scope,)
        )
        if cursor.fetchone() is not None:
            return 0
        cursor.execute(
            """SELECT details->'inflight' FROM pipeline_runtime_status
               WHERE component='correlation' AND correlation_scope=%s FOR UPDATE""",
            (self.scope,),
        )
        receipt = cursor.fetchone()
        if receipt is None:
            return 0
        if receipt[0] is not None:
            inflight = receipt[0]
            if (
                batch_id is None
                or inflight.get("batch_id") != str(batch_id)
                or inflight.get("owner_instance_id") != self.owner_instance_id
            ):
                return 0
        cursor.execute(
            """SELECT s.rule_id,s.group_values,s.next_check_at,s.state_payload,a.id,a.state_version,
                      a.signal_status,a.workflow_status,a.event_count,a.last_seen,
                      r.rule_key,r.version,r.handler_revision,r.definition,s.checkpoint_version
               FROM rule_group_states s JOIN rules r ON r.id=s.rule_id
               JOIN alerts a ON a.rule_key=r.rule_key AND a.correlation_scope=s.correlation_scope
                 AND a.group_values=s.group_values AND a.workflow_status<>'closed'
               WHERE s.correlation_scope=%s AND s.next_check_at<=%s
                 AND a.signal_status='active'
               ORDER BY s.next_check_at LIMIT %s FOR UPDATE OF s,a""",
            (self.scope, cutoff, limit),
        )
        due = cursor.fetchall()
        for (
            rule_id,
            group_values,
            deadline,
            payload,
            alert_id,
            version,
            signal,
            workflow,
            count,
            last_seen,
            rule_key,
            config_version,
            handler_revision,
            definition_payload,
            checkpoint_version,
        ) in due:
            group = GroupKey(
                rule_key,
                canonical_rule_version(config_version),
                handler_revision,
                self.scope,
                UUID(group_values["device_id"]),
                group_values["interface_name"],
            )
            definition = LinkFlapDefinition.model_validate(definition_payload)
            handler = LinkFlapHandler(
                definition.parameters.window_seconds,
                definition.parameters.min_transitions,
                definition.recovery.quiet_seconds,
                definition.parameters.interface_layer,
            )
            state = restore_checkpoint(group, payload, checkpoint_version)
            context = EvaluationContext(
                group,
                cutoff,
                datetime.now(timezone.utc),
                timer_allowed=False,
                safe_since=decision.safe_since,
                signal_active=signal == "active",
            )
            facts = handler.on_time(state, context)
            validate_result(handler.metadata, facts, state, context)
            if facts.next_check_at is None or facts.next_check_at > cutoff:
                continue
            effective_deadline = facts.next_check_at
            cursor.execute(
                """SELECT 1 FROM events e
                   WHERE e.correlation_scope=%s
                     AND (e.device_id IS NULL OR (e.device_id=%s AND (
                       e.attributes->>'interface_name'=%s
                       OR NULLIF(BTRIM(e.attributes->>'interface_name'),'') IS NULL
                       OR jsonb_typeof(e.attributes->'interface_name') IS DISTINCT FROM 'string'
                     )))
                     AND e.event_type='interface_state_change'
                     AND e.normalization_status IN ('success','partial')
                     AND e.correlation_status='pending'
                     AND (e.event_time<=%s OR e.event_time IS NULL) LIMIT 1""",
                (self.scope, group_values["device_id"], group_values["interface_name"], effective_deadline),
            )
            if cursor.fetchone() is not None:
                continue
            cursor.execute(
                """SELECT 1 FROM events e CROSS JOIN LATERAL jsonb_array_elements(
                       CASE WHEN jsonb_typeof(e.correlation_details->'guards')='array'
                            THEN e.correlation_details->'guards'
                            ELSE jsonb_build_array(e.correlation_details->'guard') END) g
                   WHERE e.correlation_scope=%s AND g->>'kind'='BLOCKED_FOR_QUIET'
                     AND g->>'released_at' IS NULL
                     AND (g->>'rule_id' IS NULL OR g->>'rule_id'=%s)
                     AND (g->>'scope_kind'='scope' OR (g->>'device_id'=%s AND
                          (g->>'scope_kind'='device' OR g->>'interface_name'=%s))) LIMIT 1""",
                (self.scope, str(rule_id), group_values["device_id"], group_values["interface_name"]),
            )
            if cursor.fetchone() is not None:
                continue
            before = {
                "signal_status": signal,
                "workflow_status": workflow,
                "event_count": count,
                "last_seen": last_seen.isoformat(),
            }
            safe_context = replace(context, timer_allowed=True)
            facts = handler.on_time(state, safe_context)
            validate_result(handler.metadata, facts, state, safe_context)
            if facts.decision != "RECOVER":
                continue
            effective_deadline = facts.effective_at
            outcome = facts.outcome
            timer_evidence = [
                {"event_id": str(item.event_id), "received_at": item.received_at.isoformat()}
                for item in state.observations
                if item.event_id in facts.evidence_ids
            ]
            after = dict(before, signal_status="recovered", outcome=outcome)
            cursor.execute(
                """UPDATE alerts SET signal_status='recovered'
                   WHERE id=%s AND state_version=%s AND signal_status='active'
                   RETURNING state_version""",
                (str(alert_id), version),
            )
            changed = cursor.fetchone()
            if changed is None:
                raise RuntimeError("alert changed while applying quiet timer")
            cursor.execute(
                """INSERT INTO alert_state_history(alert_id,state_version,effective_at,
                      decision_source,reason_code,before_state,after_state,changed_event_locators)
                   VALUES (%s,%s,%s,'timer',%s,%s::jsonb,%s::jsonb,%s::jsonb)""",
                (
                    str(alert_id),
                    changed[0],
                    effective_deadline,
                    facts.reason_code,
                    json.dumps(before),
                    json.dumps(after),
                    json.dumps(timer_evidence),
                ),
            )
            payload["last_outcome"] = outcome
            payload["episode_boundary"] = {
                "effective_at": effective_deadline.isoformat(),
                "history_version": changed[0],
            }
            payload["boundary_baseline_pruned"] = facts.new_state.boundary_baseline_pruned
            cursor.execute(
                """UPDATE rule_group_states SET next_check_at=NULL,state_payload=%s::jsonb,
                   checkpoint_version=checkpoint_version+1,
                   updated_at=now()
                   WHERE rule_id=%s AND correlation_scope=%s AND group_values=%s::jsonb""",
                (json.dumps(payload), str(rule_id), self.scope, json.dumps(group_values)),
            )
            if touched is not None:
                touched.add(group)
            resolved += 1
        return resolved
