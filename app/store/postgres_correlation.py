"""Storage v2 adapter for one finalized LinkFlap event per transaction."""

import json
import logging
import hashlib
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
from app.services.result_committer import AlertSnapshot, ResultCommitter
from app.services.revision_owner import RevisionOwner
from app.services.rule_registry import RegistryError, RegistrySnapshot, RuleRegistry, default_registrations
from app.services.registry_acceptance import publication, restore as restore_accepted_registry
from app.store.correlation_events import project_pending_event
from app.store.coverage import lock_current_coverage

MAX_CHECKPOINT_OBSERVATIONS = 10_000
LINK_FLAP_QUIET_SECONDS = 60
logger = logging.getLogger(__name__)


class PostgresCorrelationStore:
    def __init__(self, connection: Any, *, scope: str, owner_instance_id: str, owner_lock_key: int = 37) -> None:
        self.connection = connection
        self.scope = scope
        self.lifecycle = ResultCommitter(connection, scope)
        self.revision_owner = RevisionOwner(scope)
        self.owner_instance_id = owner_instance_id
        self.owner_lock_key = owner_lock_key
        self._owns_lock = False
        self._rule_registry = RuleRegistry(default_registrations())
        self._registry_snapshot: RegistrySnapshot | None = None
        self._registry_signature = None
        self._rule_ids = {}
        self._invalidated_cache_groups = set()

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
                              r.definition,s.state_payload,s.state_schema_version,r.handler_key
                       FROM rule_group_states s JOIN rules r ON r.id=s.rule_id
                       WHERE s.rule_id=%s AND s.correlation_scope=%s AND s.group_values=%s::jsonb
                       FOR UPDATE OF s""",
                    (source_cutoff, str(rule_id), self.scope, self._group_values(group)),
                )
                row = cursor.fetchone()
                if row is None or row[0] != expected_version or not row[1] or not row[2]:
                    return False
                if row[6] == "signal_window":
                    from app.store.signal_window_batch import restore_signal_window_checkpoint, timer_safe

                    state = restore_signal_window_checkpoint((row[5], row[4], row[0]))
                    if state.phase == "ACTIVE" or state.deadline is not None:
                        return False
                    cursor.execute(
                        """SELECT 1 FROM pipeline_runtime_status WHERE component='correlation'
                        AND correlation_scope=%s AND details->'inflight' IS NOT NULL
                        AND (%s IS NULL OR details->'inflight'->>'batch_id' IS DISTINCT FROM %s)""",
                        (
                            self.scope,
                            str(allow_batch_id) if allow_batch_id else None,
                            str(allow_batch_id) if allow_batch_id else None,
                        ),
                    )
                    if cursor.fetchone():
                        return False
                    return timer_safe(cursor, self.scope, group, rule_id, datetime.max.replace(tzinfo=timezone.utc))
                if row[6] == "bgp_peer_down":
                    from app.store.bgp_batch import can_evict_bgp_group

                    return can_evict_bgp_group(self, cursor, group, row, source_cutoff, allow_batch_id)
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
                       OR EXISTS(SELECT 1 FROM events e CROSS JOIN LATERAL jsonb_array_elements(
                         CASE WHEN jsonb_typeof(e.correlation_details->'guards')='array'
                              THEN e.correlation_details->'guards'
                              ELSE jsonb_build_array(e.correlation_details->'guard') END) g
                         WHERE e.correlation_scope=%s AND g->>'kind'='BLOCKED_FOR_QUIET'
                         AND g->>'released_at' IS NULL
                         AND (g->>'rule_id' IS NULL OR g->>'rule_id'=%s)
                         AND (g->>'scope_kind' IN ('scope','source')
                           OR (g->>'device_id'=%s AND (g->>'scope_kind'='device'
                             OR g->>'interface_name'=%s))))""",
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
                        str(rule_id),
                        str(group.device_id),
                        group.interface_name,
                    ),
                )
                return not cursor.fetchone()[0]

    def _rule_id(self, cursor: Any, group: GroupKey) -> UUID:
        identity = (group.rule_key, str(group.config_version), group.handler_revision)
        if identity in self._rule_ids:
            return self._rule_ids[identity]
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
        from app.services.handler_contract import GroupIdentity

        if isinstance(group, GroupIdentity):
            return json.dumps(dict(group.values))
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
        from app.services.handler_contract import GroupIdentity

        if isinstance(group_key, GroupIdentity):
            return self.restore_handler_checkpoint(rule_id, row)
        if row is None:
            return Checkpoint(0, (), True)
        schema_version, payload, checkpoint_version = row
        return restore_checkpoint(group_key, payload, checkpoint_version, schema_version)

    def restore_handler_checkpoint(self, rule_id, row):
        if self._registry_snapshot is None:
            raise RuntimeError("checkpoint restore requires a pinned registry")
        handler_key = self._registry_snapshot.by_id(UUID(str(rule_id))).handler_key
        if handler_key == "signal_window":
            from app.store.signal_window_batch import restore_signal_window_checkpoint

            return restore_signal_window_checkpoint(row)
        if handler_key == "bgp_peer_down":
            from app.store.bgp_batch import restore_bgp_checkpoint

            return restore_bgp_checkpoint(row)
        raise ValueError("unsupported generic checkpoint handler")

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

    def _save_registry_acceptance(self, cursor, saved):
        from app.store.correlation_batch import PostgresBatchStore

        PostgresBatchStore(self).assert_owner(cursor)
        cursor.execute(
            """INSERT INTO pipeline_runtime_status(component,correlation_scope,owner_instance_id,status,details)
               VALUES ('correlation',%s,%s,'starting',jsonb_build_object('accepted_registry',%s::jsonb))
               ON CONFLICT (component,correlation_scope) DO UPDATE SET
                 details=jsonb_set(pipeline_runtime_status.details,'{accepted_registry}',%s::jsonb,true),
                 row_version=pipeline_runtime_status.row_version+1
               WHERE pipeline_runtime_status.details->'accepted_registry' IS DISTINCT FROM %s::jsonb""",
            (self.scope, self.owner_instance_id, json.dumps(saved), json.dumps(saved), json.dumps(saved)),
        )

    def load_rule_registry(self, *, refresh=False) -> RegistrySnapshot:
        """Validate, durably accept in DB, then publish the in-memory snapshot.

        Receipts pin unfinished work. accepted_registry pins the last executable
        publication even after a receipt is cleared or the process is restarted.
        """
        self._require_owner()
        if self._registry_snapshot is not None and not refresh:
            return self._registry_snapshot
        with self.connection, self.connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute(
                """SELECT DISTINCT r.id FROM alerts a JOIN rules r
                   ON r.rule_key=a.rule_key AND r.version=a.rule_version
                   WHERE a.correlation_scope=%s AND a.workflow_status<>'closed'""",
                (self.scope,),
            )
            unclosed = {UUID(str(row[0])) for row in cursor.fetchall()}
            cursor.execute("SELECT DISTINCT rule_id FROM rule_group_states WHERE correlation_scope=%s", (self.scope,))
            required = unclosed | {UUID(str(row[0])) for row in cursor.fetchall()}
            cursor.execute(
                "SELECT details FROM pipeline_runtime_status WHERE component='correlation' AND correlation_scope=%s",
                (self.scope,),
            )
            runtime = cursor.fetchone()
            metadata = runtime[0] if runtime else {}
            receipt = metadata.get("inflight")
            accepted = metadata.get("accepted_registry")
            if receipt is not None:
                if not isinstance(receipt, dict) or not isinstance(receipt.get("registry_rule_ids"), list):
                    raise RegistryError("invalid durable registry receipt")
                try:
                    required.update(UUID(value) for value in receipt["registry_rule_ids"])
                except (ValueError, TypeError, AttributeError) as exc:
                    raise RegistryError("invalid durable registry revision references") from exc
            cursor.execute("""SELECT id,rule_key,version,name,handler_key,handler_revision,
                              enabled,activated_at,alert_severity,definition FROM rules ORDER BY rule_key,version""")
            columns = [column[0] for column in cursor.description]
            rows = [dict(zip(columns, values, strict=True)) for values in cursor.fetchall()]
            for row in rows:
                row["id"] = UUID(str(row["id"]))
            if not required <= {row["id"] for row in rows if row["activated_at"] is not None}:
                raise RegistryError("required published revisions are missing")

            def signature(saved):
                return hashlib.sha256(
                    json.dumps(
                        [
                            rows,
                            sorted(map(str, required)),
                            sorted(map(str, unclosed)),
                            receipt.get("registry_snapshot") if receipt else None,
                            saved,
                        ],
                        sort_keys=True,
                        default=str,
                    ).encode()
                ).hexdigest()

            if signature(accepted) == self._registry_signature:
                return self._registry_snapshot
            self._rule_registry.stage(
                [dict(row, enabled=False) for row in rows if row["id"] in required],
                scope=self.scope,
                required_rule_ids=required,
            )
            rejected = False
            if receipt is not None:
                candidate = restore_accepted_registry(
                    self._rule_registry,
                    rows,
                    {"contract_version": 1, "scope": self.scope, "references": receipt.get("registry_snapshot")},
                    scope=self.scope,
                    required_rule_ids=required,
                )
                self.revision_owner.validate_grouping(candidate.snapshot, unclosed)
            else:
                try:
                    candidate = self._rule_registry.stage(
                        [row for row in rows if row["enabled"] or row["activated_at"] is None or row["id"] in required],
                        scope=self.scope,
                        required_rule_ids=required,
                    )
                    self.revision_owner.validate_grouping(candidate.snapshot, unclosed)
                except RegistryError as error:
                    if accepted is None:
                        raise
                    candidate = restore_accepted_registry(
                        self._rule_registry,
                        rows,
                        accepted,
                        scope=self.scope,
                        required_rule_ids=required,
                    )
                    self.revision_owner.validate_grouping(candidate.snapshot, unclosed)
                    rejected = True
                    logger.warning(
                        "rule reload rejected scope=%s reason=%s; DB accepted publication retained", self.scope, error
                    )
            snapshot = candidate.snapshot
            saved = publication(snapshot)
            if rejected and self._registry_snapshot is not None and saved == publication(self._registry_snapshot):
                snapshot = self._registry_snapshot
                candidate = self._rule_registry
            cancelled = set()
            if receipt is None and not rejected and any(rule.handler_key == "bgp_peer_down" for rule in snapshot.rules):
                from app.store.bgp_batch import cancel_replaced_candidates

                cancelled = cancel_replaced_candidates(self, cursor, snapshot)

            self._save_registry_acceptance(cursor, saved)
            source_signature = signature(saved)

        # Never move RAM ahead of a confirmed acceptance commit.
        self._invalidated_cache_groups.update(cancelled)
        before = (
            {(r.rule_key, r.version, r.enabled) for r in self._registry_snapshot.rules}
            if self._registry_snapshot
            else set()
        )
        after = {(r.rule_key, r.version, r.enabled) for r in snapshot.rules}
        self._rule_registry = candidate
        self._rule_ids = {(r.rule_key, r.version, r.handler_revision): r.rule_id for r in snapshot.rules}
        self._registry_snapshot = snapshot
        self._registry_signature = source_signature
        if before != after:
            logger.info("rule registry applied scope=%s before=%s after=%s", self.scope, sorted(before), sorted(after))
        return snapshot

    def lookup_rule_owners(self, event: NormalizedEvent, snapshot: RegistrySnapshot) -> dict[str, UUID]:
        """Read current unclosed owners, including recovered alerts absent from RAM."""
        self._require_owner()
        with self.connection, self.connection.cursor() as cursor:
            return self.revision_owner.lookup(cursor, event, snapshot)

    def pending_workset(self, snapshot, *, source_cutoff, limit):
        """Read planned events and open owners with two scope-bounded queries."""
        self._require_owner()
        if snapshot.scope != self.scope:
            raise RegistryError("workset scope mismatch")
        with self.connection, self.connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,event_type,event_time,time_status,received_at,device_id,correlation_scope,
                          attributes,source_metadata,normalization_status,correlation_status
                   FROM events e WHERE correlation_scope=%s AND normalization_status IN ('success','partial')
                     AND correlation_status='pending' AND (event_time<=%s OR event_time IS NULL)
                     AND (correlation_details->'rebuild'->>'status' IS DISTINCT FROM 'BLOCKED_REBUILD'
                          OR correlation_details->'rebuild'->>'reason_code' IN
                             ('LATE_HISTORY_OR_ALERT','LATE_THRESHOLD_RECONCILIATION')
                          OR (event_type='bgp_session_observation'
                              AND correlation_details->'rebuild'->>'reason_code' IN
                                  ('HISTORY_COVERAGE_UNPROVEN','GROUP_REBUILD_BARRIER')
                              AND EXISTS(SELECT 1 FROM rule_group_states s JOIN rules r ON r.id=s.rule_id
                                  WHERE r.handler_key='bgp_peer_down' AND s.correlation_scope=e.correlation_scope
                                    AND s.rule_id::text=e.correlation_details->'rule_dispositions'->0->>'rule_id'
                                    AND s.group_values->>'device_id'=e.device_id::text
                                    AND s.group_values->>'routing_instance'=e.attributes->>'routing_instance'
                                    AND s.group_values->>'peer_ip'=e.attributes->>'peer_ip'
                                    AND e.event_time<=GREATEST(
                                        (s.state_payload->>'last_time')::timestamptz,
                                        (s.state_payload->>'activation_effective_at')::timestamptz))))
                   ORDER BY event_time NULLS FIRST,received_at,id LIMIT %s""",
                (self.scope, source_cutoff, limit),
            )
            columns = [column[0] for column in cursor.description]
            events = []
            for values in cursor.fetchall():
                row = dict(zip(columns, values, strict=True))
                row["id"] = UUID(str(row["id"]))
                if row["device_id"] is not None:
                    row["device_id"] = UUID(str(row["device_id"]))
                events.append(project_pending_event(row))
            identities, event_keys = {}, []
            for event in events:
                keys = []
                subscribed = {rule.rule_key for rule in snapshot.subscribed(event.event_type)}
                for rule in snapshot.rules:
                    if rule.rule_key in subscribed:
                        values = self.revision_owner.group_values(rule, event)
                        if values is not None:
                            key = (rule.rule_key, values)
                            identities[key] = {"rule_key": rule.rule_key, "group_values": json.loads(values)}
                            keys.append(key)
                event_keys.append(set(keys))
            owners = {}
            if identities:
                cursor.execute(
                    """SELECT a.rule_key,a.group_values,r.id FROM alerts a JOIN rules r
                         ON r.rule_key=a.rule_key AND r.version=a.rule_version
                       JOIN jsonb_to_recordset(%s::jsonb) q(rule_key text,group_values jsonb)
                         ON a.rule_key=q.rule_key AND a.group_values=q.group_values
                       WHERE a.correlation_scope=%s AND a.workflow_status<>'closed'""",
                    (json.dumps(list(identities.values())), self.scope),
                )
                for key, values, rule_id in cursor.fetchall():
                    # Use a canonical JSON key independent of PostgreSQL jsonb key order.
                    identity = (key, json.dumps(values, sort_keys=True))
                    rule_id = UUID(str(rule_id))
                    snapshot.by_id(rule_id)
                    owners[identity] = rule_id
            return [
                (
                    event,
                    {
                        key: owners[(key, json.dumps(json.loads(values), sort_keys=True))]
                        for key, values in keys
                        if (key, json.dumps(json.loads(values), sort_keys=True)) in owners
                    },
                )
                for event, keys in zip(events, event_keys, strict=True)
            ]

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
                     AND (correlation_details->'rebuild'->>'status' IS DISTINCT FROM 'BLOCKED_REBUILD'
                          OR correlation_details->'rebuild'->>'reason_code' IN
                             ('LATE_HISTORY_OR_ALERT','LATE_THRESHOLD_RECONCILIATION'))
                     AND (event_time<=%s OR event_time IS NULL)
                   ORDER BY event_time NULLS FIRST,received_at,id LIMIT %s""",
                (self.scope, source_cutoff, limit),
            )
            rows = cursor.fetchall()
        self.connection.commit()
        return [(UUID(str(event_id)), received_at, event_time) for event_id, received_at, event_time in rows]

    def _commit_alert(self, cursor, group_key, event, checkpoint, evaluation):
        self.lifecycle.activate(cursor, group_key, event, checkpoint, evaluation, self._group_values(group_key))

    def _write_checkpoint(self, cursor, group_key, expected_version, event, checkpoint, next_check_at):
        if checkpoint.version != expected_version + 1:
            raise RuntimeError("checkpoint generation must advance exactly once per operation")
        from app.models.bgp_rule import BgpState
        from app.models.signal_window_rule import SignalState

        payload = (
            checkpoint.model_dump(mode="json")
            if isinstance(checkpoint, (BgpState, SignalState))
            else checkpoint_payload(checkpoint)
        )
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
                if not lock_current_coverage(cursor, decision, self.scope):
                    return 0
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
            """SELECT details->'inflight', EXISTS (
                 SELECT 1 FROM events WHERE correlation_scope=%s AND correlation_status='failed'
               ) FROM pipeline_runtime_status
               WHERE component='correlation' AND correlation_scope=%s FOR UPDATE""",
            (self.scope, self.scope),
        )
        receipt = cursor.fetchone()
        if receipt is None or receipt[1]:
            return 0
        if receipt[0] is not None:
            inflight = receipt[0]
            if (
                batch_id is None
                or inflight.get("batch_id") != str(batch_id)
                or inflight.get("owner_instance_id") != self.owner_instance_id
            ):
                return 0
        from app.store.bgp_batch import run_bgp_deadlines
        from app.store.signal_window_batch import run_signal_window_deadlines

        if self._registry_snapshot is not None and any(
            rule.handler_key == "signal_window" for rule in self._registry_snapshot.rules
        ):
            resolved += run_signal_window_deadlines(self, cursor, decision, limit=limit, touched=touched)

        if self._registry_snapshot is None or any(
            rule.handler_key == "bgp_peer_down" for rule in self._registry_snapshot.rules
        ):
            resolved += run_bgp_deadlines(self, cursor, decision, limit=limit, touched=touched)
        cursor.execute(
            """SELECT s.rule_id,s.group_values,s.next_check_at,s.state_payload,a.id,a.state_version,
                      a.signal_status,a.workflow_status,a.event_count,a.last_seen,a.evidence_review_required,
                      r.rule_key,r.version,r.handler_revision,r.definition,s.checkpoint_version,r.activated_at
               FROM rule_group_states s JOIN rules r ON r.id=s.rule_id
               JOIN alerts a ON a.rule_key=r.rule_key AND a.rule_version=r.version
                 AND a.correlation_scope=s.correlation_scope
                 AND a.group_values=s.group_values AND a.workflow_status<>'closed'
               WHERE r.handler_key='link_flap' AND s.correlation_scope=%s AND s.next_check_at<=%s
                 AND a.signal_status='active' AND NOT a.evidence_review_required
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
            review_required,
            rule_key,
            config_version,
            handler_revision,
            definition_payload,
            checkpoint_version,
            activated_at,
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
                activation_floor=activated_at if self.scope == "live" else None,
                coverage_epoch=decision.gap_epoch,
            )
            facts = handler.on_time(state, context)
            validate_result(handler.metadata, facts, state, context)
            if facts.next_check_at is None:
                continue
            if facts.next_check_at > cutoff:
                if decision.gap_epoch and facts.next_check_at != deadline:
                    cursor.execute(
                        """UPDATE rule_group_states SET next_check_at=%s,
                                  checkpoint_version=checkpoint_version+1,updated_at=now()
                           WHERE rule_id=%s AND correlation_scope=%s AND group_values=%s::jsonb
                             AND checkpoint_version=%s""",
                        (
                            facts.next_check_at,
                            str(rule_id),
                            self.scope,
                            json.dumps(group_values),
                            checkpoint_version,
                        ),
                    )
                    if touched is not None:
                        touched.add(group)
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
                     AND (g->>'scope_kind'='scope' AND
                          (g->>'interface_name' IS NULL OR g->>'interface_name'=%s)
                          OR (g->>'device_id'=%s AND
                          (g->>'scope_kind'='device' OR g->>'interface_name'=%s))) LIMIT 1""",
                (
                    self.scope,
                    str(rule_id),
                    group_values["interface_name"],
                    group_values["device_id"],
                    group_values["interface_name"],
                ),
            )
            if cursor.fetchone() is not None:
                continue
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
            snapshot = AlertSnapshot(
                version, signal, workflow, count, last_seen, review_required, rule_key, config_version, group_values
            )
            recovered_version = self.lifecycle.recover(
                cursor,
                alert_id,
                snapshot,
                effective_at=effective_deadline,
                reason=facts.reason_code,
                outcome=outcome,
                evidence=timer_evidence,
                coverage={
                    "gap_epoch": decision.gap_epoch,
                    "safe_since": decision.safe_since.isoformat(),
                    "source_cutoff": cutoff.isoformat(),
                },
            )
            payload["last_outcome"] = outcome
            payload["episode_boundary"] = {
                "effective_at": effective_deadline.isoformat(),
                "history_version": recovered_version,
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
