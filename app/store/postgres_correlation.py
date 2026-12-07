"""Storage v2 adapter for one finalized LinkFlap event per transaction.

The dedicated connection owns the session advisory lock. Activation still needs
the lifecycle result committer, so this adapter refuses threshold results.
"""

import json
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from app.models.normalized_event import NormalizedEvent
from app.services.sliding_window import GroupKey, Observation, WindowEvaluation
from app.store.correlation_events import project_pending_event
from app.workers.correlation import Checkpoint

MAX_CHECKPOINT_OBSERVATIONS = 10_000


class PostgresCorrelationStore:
    def __init__(self, connection: Any, *, scope: str, owner_instance_id: str) -> None:
        self.connection = connection
        self.scope = scope
        self.owner_instance_id = owner_instance_id
        self._owns_lock = False

    def acquire_owner(self) -> None:
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(42, 37)")
            acquired = cursor.fetchone()[0]
        self.connection.commit()
        if not acquired:
            raise RuntimeError("correlation worker is not the owner")
        self._owns_lock = True

    def _require_owner(self) -> None:
        if not self._owns_lock or self.connection.closed:
            raise RuntimeError("correlation worker has no live owner connection")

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
        if schema_version != 1 or not isinstance(payload, dict) or payload.get("history_complete") is not True:
            raise RuntimeError("checkpoint schema or history is unavailable")
        observations = tuple(
            Observation(
                group_key,
                UUID(item["event_id"]),
                datetime.fromisoformat(item["event_time"]),
                item["interface_state"],
                datetime.fromisoformat(item["received_at"]),
            )
            for item in payload["observations"]
        )
        return Checkpoint(checkpoint_version, observations, True)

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
        if evaluation.threshold_met:
            raise RuntimeError("activation requires the lifecycle result committer")
        if len(checkpoint.observations) > MAX_CHECKPOINT_OBSERVATIONS:
            raise RuntimeError("checkpoint observation budget exceeded; history policy required")
        payload = {
            "history_complete": True,
            "observations": [
                {
                    "event_id": str(item.event_id),
                    "event_time": item.event_time.isoformat(),
                    "interface_state": item.interface_state,
                    "received_at": item.received_at.isoformat() if item.received_at is not None else None,
                }
                for item in checkpoint.observations
            ],
        }
        if any(item["received_at"] is None for item in payload["observations"]):
            raise ValueError("checkpoint observations require received_at locators")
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
                if expected_version == 0:
                    cursor.execute(
                        """INSERT INTO rule_group_states
                           (rule_id,correlation_scope,group_values,state_schema_version,state_payload,
                            checkpoint_version,last_event_id,last_event_received_at)
                           VALUES (%s,%s,%s::jsonb,1,%s::jsonb,1,%s,%s)
                           ON CONFLICT DO NOTHING""",
                        (
                            str(rule_id),
                            self.scope,
                            self._group_values(group_key),
                            json.dumps(payload),
                            str(event.event_id),
                            event.received_at,
                        ),
                    )
                else:
                    cursor.execute(
                        """UPDATE rule_group_states SET state_payload=%s::jsonb,
                           checkpoint_version=%s,last_event_id=%s,last_event_received_at=%s,
                           updated_at=now() WHERE rule_id=%s AND correlation_scope=%s
                           AND group_values=%s::jsonb AND checkpoint_version=%s""",
                        (
                            json.dumps(payload),
                            checkpoint.version,
                            str(event.event_id),
                            event.received_at,
                            str(rule_id),
                            self.scope,
                            self._group_values(group_key),
                            expected_version,
                        ),
                    )
                if cursor.rowcount != 1:
                    raise RuntimeError("checkpoint version changed during evaluation")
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
