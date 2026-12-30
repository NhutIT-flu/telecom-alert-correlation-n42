"""Durable work receipts and one PostgreSQL transaction for a whole workset."""

import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.models.correlation_batch import (
    BatchDeferred,
    BatchFailed,
    BatchOwnerChanged,
    MAX_RECEIPT_BYTES,
    fingerprint,
    input_guard,
    receipt_json,
)
from app.models.correlation_state import Checkpoint, checkpoint_payload, restore_checkpoint
from app.services.correlation_history import load_link_history, resolve_history
from app.services.handler_contract import HistoryContext
from app.services.sliding_window import AmbiguousOrdering, HistoryIncomplete, WindowEvaluation
from app.services.source_scheduler import strictly_before_event


def pinned(receipt):
    return {
        key: receipt[key]
        for key in (
            "contract_version",
            "batch_id",
            "scope",
            "event_locators",
            "registry_rule_ids",
            "registry_snapshot",
            "inputs",
            "source_cutoff",
            "safe_since",
            "clock_verified",
        )
    }


class PostgresBatchStore:
    def __init__(self, store):
        self.store = store

    @property
    def connection(self):
        return self.store.connection

    def assert_owner(self, cursor):
        self.store._require_owner()
        cursor.execute("SET LOCAL lock_timeout='2s'")
        cursor.execute("SET LOCAL statement_timeout='2s'")
        cursor.execute(
            """SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory'
            AND pid=pg_backend_pid() AND classid=42 AND objid=%s AND objsubid=2 AND granted)""",
            (self.store.owner_lock_key,),
        )
        if not cursor.fetchone()[0]:
            raise BatchFailed("correlation ownership lost")

    def _read_receipt(self, cursor, lock=False):
        cursor.execute(
            """SELECT details->'inflight' FROM pipeline_runtime_status
            WHERE component='correlation' AND correlation_scope=%s""" + (" FOR UPDATE" if lock else ""),
            (self.store.scope,),
        )
        row = cursor.fetchone()
        return row[0] if row else None

    def existing(self):
        with self.connection:
            with self.connection.cursor() as cursor:
                self.assert_owner(cursor)
                cursor.execute(
                    "SELECT 1 FROM events WHERE correlation_scope=%s AND correlation_status='failed' LIMIT 1",
                    (self.store.scope,),
                )
                if cursor.fetchone():
                    raise BatchFailed("failed input barrier requires authorized recovery")
                receipt = self._read_receipt(cursor)
                if receipt and receipt.get("state") == "FAILED":
                    raise BatchFailed("failed batch barrier requires authorized recovery")
                return receipt

    def claim(self, proposal):
        if proposal.get("scope") != self.store.scope or proposal.get("contract_version") != 2:
            raise BatchFailed("invalid receipt scope/schema")
        with self.connection:
            with self.connection.cursor() as cursor:
                self.assert_owner(cursor)
                cursor.execute(
                    """INSERT INTO pipeline_runtime_status(component,correlation_scope,owner_instance_id,status)
                    VALUES ('correlation',%s,%s,'running') ON CONFLICT DO NOTHING""",
                    (self.store.scope, self.store.owner_instance_id),
                )
                existing = self._read_receipt(cursor, True)
                if existing is not None and pinned(existing) != pinned(proposal):
                    raise BatchFailed("a different batch receipt is already inflight")
                receipt = dict(existing or proposal)
                if receipt.get("state") == "FAILED":
                    raise BatchFailed("failed batch requires authorized recovery")
                if receipt.get("owner_instance_id") != self.store.owner_instance_id:
                    receipt["previous_owner_instance_id"] = receipt.get("owner_instance_id")
                    receipt["owner_adoptions"] = receipt.get("owner_adoptions", 0) + 1
                receipt["owner_instance_id"] = self.store.owner_instance_id
                self._lock_claim_inputs(cursor, receipt["inputs"])
                self._save_receipt(cursor, receipt, "running")
                return receipt

    def _save_receipt(self, cursor, receipt, status):
        encoded = receipt_json(receipt)
        if len(encoded.encode()) > MAX_RECEIPT_BYTES:
            raise BatchFailed("receipt budget exceeded")
        cursor.execute(
            """UPDATE pipeline_runtime_status SET details=jsonb_set(details,'{inflight}',%s::jsonb,true),
            owner_instance_id=%s,status=%s,row_version=row_version+1
            WHERE component='correlation' AND correlation_scope=%s""",
            (encoded, self.store.owner_instance_id, status, self.store.scope),
        )
        if cursor.rowcount != 1:
            raise BatchFailed("durable receipt disappeared")

    def start_attempt(self, receipt):
        with self.connection:
            with self.connection.cursor() as cursor:
                self.assert_owner(cursor)
                current = self._read_receipt(cursor, True)
                self._match(current, receipt)
                current["attempts"] = current.get("attempts", 0) + 1
                self._save_receipt(cursor, current, "running")
                return current

    def pause_unstarted_attempt(self, receipt):
        """Coverage changed before evaluations; preserve the receipt and retry budget."""
        with self.connection, self.connection.cursor() as cursor:
            self.assert_owner(cursor)
            current = self._read_receipt(cursor, True)
            self._match(current, receipt)
            if current["attempts"] != receipt["attempts"] or current["attempts"] <= 0:
                raise BatchFailed("coverage pause does not match the started attempt")
            current["attempts"] -= 1
            self._save_receipt(cursor, current, "running")

    def _match(self, current, expected):
        if (
            current is None
            or pinned(current) != pinned(expected)
            or current.get("owner_instance_id") != self.store.owner_instance_id
        ):
            raise BatchFailed("batch receipt does not match the frozen workset")
        if current.get("state") == "FAILED":
            raise BatchFailed("failed batch barrier")

    def load_event(self, cursor, entry):
        cursor.execute(
            """SELECT id,event_type,event_time,time_status,received_at,device_id,
            correlation_scope,attributes,source_metadata,normalization_status,correlation_status,correlation_details
            FROM events WHERE id=%s AND received_at=%s AND correlation_scope=%s FOR UPDATE""",
            (entry["event_id"], datetime.fromisoformat(entry["received_at"]), self.store.scope),
        )
        values = cursor.fetchone()
        if values is None:
            raise BatchFailed("batch input locator is missing")
        row = dict(zip((column[0] for column in cursor.description), values, strict=True))
        return self._validate_event(row, entry)

    def _lock_claim_inputs(self, cursor, entries):
        if not isinstance(entries, list) or not 1 <= len(entries) <= 500:
            raise BatchFailed("invalid claim input count")
        locators = [
            {"event_id": entry["event_id"], "received_at": entry["received_at"], "input_order": index}
            for index, entry in enumerate(entries)
        ]
        identities = {(UUID(row["event_id"]), datetime.fromisoformat(row["received_at"])) for row in locators}
        if len(identities) != len(locators):
            raise BatchFailed("duplicate claim input locators")
        cursor.execute(
            """SELECT e.id,e.event_type,e.event_time,e.time_status,e.received_at,e.device_id,
            e.correlation_scope,e.attributes,e.source_metadata,e.normalization_status,
            e.correlation_status,e.correlation_details
            FROM jsonb_to_recordset(%s::jsonb)
              AS p(event_id uuid,received_at timestamptz,input_order integer)
            JOIN events e ON e.id=p.event_id AND e.received_at=p.received_at
            WHERE e.correlation_scope=%s ORDER BY p.input_order FOR UPDATE OF e""",
            (json.dumps(locators), self.store.scope),
        )
        rows = cursor.fetchall()
        if len(rows) != len(entries):
            raise BatchFailed("batch input locator is missing")
        columns = [column[0] for column in cursor.description]
        for entry, values in zip(entries, rows, strict=True):
            self._validate_event(dict(zip(columns, values, strict=True)), entry)

    @staticmethod
    def _validate_event(row, entry):
        if row["correlation_status"] != "pending":
            raise BatchFailed("batch input is no longer pending")
        row["id"] = UUID(str(row["id"]))
        if row["device_id"] is not None:
            row["device_id"] = UUID(str(row["device_id"]))
        from app.store.correlation_events import project_pending_event

        event = project_pending_event(row)
        if fingerprint(event) != entry["event_hash"]:
            raise BatchFailed("batch input changed after claim")
        return event, row["correlation_details"]

    @contextmanager
    def transaction(self, receipt):
        with self.connection:
            with self.connection.cursor() as cursor:
                self.assert_owner(cursor)
                self._match(self._read_receipt(cursor, True), receipt)
                yield BatchTransaction(self, cursor, receipt)

    def outcome(self, receipt):
        """Resolve an uncertain commit from exact locators and durable batch IDs."""
        with self.connection:
            with self.connection.cursor() as cursor:
                self.assert_owner(cursor)
                current = self._read_receipt(cursor)
                states = []
                for entry in receipt["inputs"]:
                    cursor.execute(
                        """SELECT correlation_status,correlation_details->>'batch_id' FROM events
                        WHERE id=%s AND received_at=%s AND correlation_scope=%s""",
                        (entry["event_id"], datetime.fromisoformat(entry["received_at"]), self.store.scope),
                    )
                    states.append(cursor.fetchone())
                if current is None and all(row == ("processed", receipt["batch_id"]) for row in states):
                    return "COMMITTED"
                if (
                    current is not None
                    and pinned(current) == pinned(receipt)
                    and all(row and row[0] == "pending" for row in states)
                ):
                    return "PENDING"
                raise BatchFailed("inconsistent batch progress; stop for controlled recovery")

    def fail(self, receipt, code, *, context=None):
        with self.connection:
            with self.connection.cursor() as cursor:
                self.assert_owner(cursor)
                current = self._read_receipt(cursor, True)
                self._match(current, receipt)
                current.update(state="FAILED", failure_code=code)
                current["failure_context"] = context or {"phase": "retry_budget"}
                failed_locator = current["failure_context"].get("event_locator")
                for entry in current["inputs"]:
                    if failed_locator is not None and (entry["event_id"], entry["received_at"]) != (
                        failed_locator["event_id"],
                        failed_locator["received_at"],
                    ):
                        continue
                    cursor.execute(
                        """UPDATE events SET correlation_status='failed',
                        correlation_details=correlation_details || %s::jsonb
                        WHERE id=%s AND received_at=%s AND correlation_scope=%s AND correlation_status='pending'""",
                        (
                            json.dumps(
                                {
                                    "failure": {
                                        "batch_id": receipt["batch_id"],
                                        "reason_code": code,
                                        "context": current["failure_context"],
                                    }
                                }
                            ),
                            entry["event_id"],
                            datetime.fromisoformat(entry["received_at"]),
                            self.store.scope,
                        ),
                    )
                self._save_receipt(cursor, current, "failed")

    def defer(self, receipt, deferred):
        with self.connection:
            with self.connection.cursor() as cursor:
                self.assert_owner(cursor)
                self._match(self._read_receipt(cursor, True), receipt)
                guard = input_guard(deferred.event, deferred.rule_id, deferred.reason_code)
                cursor.execute(
                    """SELECT correlation_details FROM events WHERE id=%s AND received_at=%s
                       AND correlation_scope=%s AND correlation_status='pending' FOR UPDATE""",
                    (str(deferred.event.event_id), deferred.event.received_at, self.store.scope),
                )
                row = cursor.fetchone()
                if row is None:
                    raise BatchFailed("deferred input locator changed")
                previous = row[0]
                guards = previous.get("guards", [previous["guard"]] if previous.get("guard") else [])
                others = [item for item in guards if item.get("rule_id") != guard["rule_id"] or item.get("released_at")]
                rank = {"scope": 3, "source": 2, "device": 1, "group": 0}
                details = {
                    "rebuild": {
                        "status": "BLOCKED_REBUILD",
                        "completeness": "incomplete",
                        "reason_code": deferred.reason_code,
                        "detected_at": datetime.now(timezone.utc).isoformat(),
                    },
                    "guard": max(
                        others + [guard],
                        key=lambda item: (not item.get("released_at"), rank.get(item.get("scope_kind"), 3)),
                    ),
                    "guards": others + [guard],
                    "rule_dispositions": [
                        {"rule_id": str(deferred.rule_id), "kind": "DEFER", "reason_code": deferred.reason_code}
                    ],
                }
                cursor.execute(
                    """UPDATE events SET correlation_details=correlation_details || %s::jsonb
                    WHERE id=%s AND received_at=%s AND correlation_scope=%s AND correlation_status='pending'""",
                    (json.dumps(details), str(deferred.event.event_id), deferred.event.received_at, self.store.scope),
                )
                if cursor.rowcount != 1:
                    raise BatchFailed("deferred input locator changed")
                self._clear(cursor, receipt)

    def _clear(self, cursor, receipt):
        self.assert_owner(cursor)
        cursor.execute(
            """UPDATE pipeline_runtime_status SET details=details-'inflight',row_version=row_version+1,
            status='running' WHERE component='correlation' AND correlation_scope=%s
            AND details->'inflight'->>'batch_id'=%s AND owner_instance_id=%s""",
            (self.store.scope, receipt["batch_id"], self.store.owner_instance_id),
        )
        if cursor.rowcount != 1:
            raise BatchFailed("receipt changed before completion")

    def replan_closed_owner(self, receipt):
        with self.connection, self.connection.cursor() as cursor:
            self.assert_owner(cursor)
            self._match(self._read_receipt(cursor, True), receipt)
            self._clear(cursor, receipt)

    def stopped(self):
        with self.connection:
            with self.connection.cursor() as cursor:
                self.assert_owner(cursor)
                cursor.execute(
                    """INSERT INTO pipeline_runtime_status(component,correlation_scope,owner_instance_id,status)
                    VALUES ('correlation',%s,%s,'stopped')
                    ON CONFLICT (component,correlation_scope) DO UPDATE
                    SET status=CASE WHEN pipeline_runtime_status.status='failed' THEN 'failed' ELSE 'stopped' END,
                        row_version=pipeline_runtime_status.row_version+1""",
                    (self.store.scope, self.store.owner_instance_id),
                )

    def heartbeat(self, state, reason=None):
        if state not in ("starting", "running", "waiting_coverage", "stopped", "failed"):
            raise ValueError("invalid worker state")
        with self.connection, self.connection.cursor() as cursor:
            self.assert_owner(cursor)
            cursor.execute(
                """INSERT INTO pipeline_runtime_status
                (component,correlation_scope,owner_instance_id,status,heartbeat_at,details)
                VALUES ('correlation',%s,%s,%s,clock_timestamp(),%s::jsonb)
                ON CONFLICT (component,correlation_scope) DO UPDATE
                SET owner_instance_id=EXCLUDED.owner_instance_id,heartbeat_at=EXCLUDED.heartbeat_at,
                status=CASE WHEN pipeline_runtime_status.status='failed' THEN 'failed' ELSE EXCLUDED.status END,
                details=pipeline_runtime_status.details || EXCLUDED.details,
                row_version=pipeline_runtime_status.row_version+1""",
                (
                    self.store.scope,
                    self.store.owner_instance_id,
                    "failed" if state == "failed" else ("stopped" if state == "stopped" else "running"),
                    json.dumps({"worker": {"state": state, "reason": reason}}),
                ),
            )

    def requeue_failed(self, *, actor, reason, request_id, authorize=None):
        """Trusted administrative boundary; no unauthenticated reset or skip path."""
        if authorize is None or authorize(actor, self.store.scope) is not True:
            raise PermissionError("operator authorization required for failed batch recovery")
        if (
            not isinstance(actor, str)
            or not actor.strip()
            or len(actor) > 255
            or not isinstance(reason, str)
            or not reason.strip()
            or len(reason) > 2000
            or not isinstance(request_id, UUID)
        ):
            raise ValueError("actor, reason and UUID request_id are required")
        with self.connection:
            with self.connection.cursor() as cursor:
                self.assert_owner(cursor)
                cursor.execute(
                    """SELECT details FROM pipeline_runtime_status
                    WHERE component='correlation' AND correlation_scope=%s FOR UPDATE""",
                    (self.store.scope,),
                )
                row = cursor.fetchone()
                if row is None:
                    raise BatchFailed("no failed batch receipt")
                details = row[0]
                requests = details.get("recovery_requests", {})
                key = str(request_id)
                if key in requests:
                    previous = requests[key]
                    if previous["actor"] != actor or previous["reason"] != reason:
                        raise ValueError("recovery request_id reused with different parameters")
                    return UUID(previous["batch_id"])
                receipt = details.get("inflight")
                if not receipt or receipt.get("state") != "FAILED" or receipt.get("contract_version") != 2:
                    raise BatchFailed("a failed v2 receipt is required for recovery")
                audit = {
                    "request_id": key,
                    "actor": actor,
                    "reason": reason,
                    "batch_id": receipt["batch_id"],
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                    "failure_code": receipt.get("failure_code"),
                    "failure_context": receipt.get("failure_context"),
                    "registry_rule_ids": receipt["registry_rule_ids"],
                }
                for entry in receipt["inputs"]:
                    cursor.execute(
                        """SELECT correlation_status,correlation_details FROM events
                        WHERE id=%s AND received_at=%s AND correlation_scope=%s FOR UPDATE""",
                        (entry["event_id"], datetime.fromisoformat(entry["received_at"]), self.store.scope),
                    )
                    event_row = cursor.fetchone()
                    if event_row is None or event_row[0] not in ("failed", "pending"):
                        raise BatchFailed("failed workset changed; no partial recovery allowed")
                    event_details = event_row[1]
                    if (
                        event_row[0] == "failed"
                        and event_details.get("failure", {}).get("batch_id") != receipt["batch_id"]
                    ):
                        raise BatchFailed("failed locator belongs to another recovery workset")
                    history = event_details.get("recovery_audit", [])
                    if not isinstance(history, list):
                        raise ValueError("invalid recovery audit schema")
                    new_details = {
                        name: value
                        for name, value in event_details.items()
                        if name not in ("failure", "correlation_error", "correlated_at")
                    }
                    new_details["recovery_audit"] = history + [audit]
                    if len(json.dumps(new_details).encode()) > 262_144:
                        raise ValueError("recovery audit budget exceeded")
                    cursor.execute(
                        """UPDATE events SET correlation_status='pending',correlation_details=%s::jsonb
                        WHERE id=%s AND received_at=%s AND correlation_scope=%s""",
                        (
                            json.dumps(new_details),
                            entry["event_id"],
                            datetime.fromisoformat(entry["received_at"]),
                            self.store.scope,
                        ),
                    )
                receipt = dict(receipt, state="PENDING", attempts=0)
                receipt.pop("failure_code", None)
                self._save_receipt(cursor, receipt, "running")
                requests[key] = audit
                cursor.execute(
                    """UPDATE pipeline_runtime_status
                    SET details=jsonb_set(details,'{recovery_requests}',%s::jsonb,true)
                    WHERE component='correlation' AND correlation_scope=%s""",
                    (json.dumps(requests), self.store.scope),
                )
                return UUID(receipt["batch_id"])


class BatchTransaction:
    def __init__(self, repository, cursor, receipt):
        self.repository, self.cursor, self.receipt = repository, cursor, receipt
        self.store = repository.store
        self.touched = set()
        self.states = {}

    def checkpoint(self, group):
        if group in self.states:
            return self.states[group]
        rule_id = self.store._rule_id(self.cursor, group)
        self.cursor.execute(
            """SELECT state_schema_version,state_payload,checkpoint_version FROM rule_group_states
            WHERE rule_id=%s AND correlation_scope=%s AND group_values=%s::jsonb FOR UPDATE""",
            (str(rule_id), self.store.scope, self.store._group_values(group)),
        )
        row = self.cursor.fetchone()
        from app.services.handler_contract import GroupIdentity

        if isinstance(group, GroupIdentity):
            rule = self.store._registry_snapshot.by_id(rule_id)
            if rule.handler_key == "cpu_high_temperature":
                from app.store.cpu_temperature_batch import restore_cpu_checkpoint

                state = restore_cpu_checkpoint(row)
            else:
                from app.store.bgp_batch import restore_bgp_checkpoint

                state = restore_bgp_checkpoint(row)
        else:
            state = restore_checkpoint(group, row[1], row[2], row[0]) if row else Checkpoint(0, (), True)
        self.states[group] = state
        return state

    def lock_revision(self, candidate, event):
        resolver = self.store.revision_owner
        values = resolver.group_values(candidate.rule, event)
        if values is None:
            return None
        owner = resolver.current(self.cursor, candidate.rule.rule_key, values, lock=True)
        if (owner and owner != candidate.rule_id) or (not owner and not candidate.allow_new_group):
            raise BatchOwnerChanged("unclosed revision owner changed before evaluation")
        return owner

    def revision_state(self, candidate, group, event, context, state, owner, clock_verified):
        if owner:
            if state.version == 0:
                raise BatchFailed("unclosed alert has no checkpoint for its pinned revision")
            return state, False
        resolver = self.store.revision_owner
        previous_id, floor = resolver.latest_closed(self.cursor, group.rule_key, self.store._group_values(group))
        if floor is not None and event.event_time <= floor:
            self.touched.add(group)
            return state, True
        if state.version > 0 and state.handoff_alert_id == previous_id:
            return state, False
        baseline = resolver.baseline(self.cursor, candidate.rule, group, event, context, clock_verified)
        if baseline is not None:
            floor = max(floor, baseline.event_time) if floor is not None else baseline.event_time
        return (
            Checkpoint(
                state.version,
                (baseline,) if baseline else (),
                True,
                handoff_alert_id=previous_id,
                handoff_floor=floor,
            ),
            False,
        )

    def blocked_history(self, rule_id, event):
        self.cursor.execute(
            """SELECT 1 FROM events WHERE correlation_scope=%s AND correlation_status='pending'
            AND correlation_details->'rebuild'->>'status'='BLOCKED_REBUILD'
            AND correlation_details->'guard'->>'rule_id'=%s
            AND device_id=%s AND attributes->>'interface_name'=%s
            AND (id,received_at)<>(%s,%s) LIMIT 1""",
            (
                self.store.scope,
                str(rule_id),
                str(event.device_id),
                event.fields.get("interface_name"),
                str(event.event_id),
                event.received_at,
            ),
        )
        return self.cursor.fetchone() is not None

    def recover_before(self, event_time, decision):
        scheduled = strictly_before_event(event_time, decision)
        if scheduled:
            recovered = set()
            self.store._recover_due_alerts(
                self.cursor,
                scheduled,
                batch_id=self.receipt["batch_id"],
                touched=recovered,
            )
            self.touched.update(recovered)
            for group in recovered:
                self.states.pop(group, None)

    def reconcile(self, candidate, event, group, state, context, pending, cutoff, clock_verified):
        rule = candidate.rule
        policy = rule.handler.metadata.history_policy
        cursor = self.cursor
        lifecycle = self.store.lifecycle
        group_values = self.store._group_values(group)

        def diagnostic(status, reason, effective_at=None):
            return {
                "rule_id": str(rule.rule_id),
                "status": status,
                "reason_code": reason,
                "effective_at": effective_at.isoformat() if effective_at else None,
            }

        def defer(reason):
            raise BatchDeferred(event, rule.rule_id, group, reason)

        cursor.execute(
            """SELECT id FROM alerts WHERE rule_key=%s AND correlation_scope=%s AND group_values=%s::jsonb
               AND workflow_status<>'closed' FOR UPDATE""",
            (group.rule_key, self.store.scope, group_values),
        )
        owner = cursor.fetchone()
        alert_id = owner[0] if owner else None
        alert = lifecycle.lock(cursor, alert_id) if owner else None
        if (alert and alert.rule_version != rule.version) or (not alert and not candidate.allow_new_group):
            defer("HISTORY_REVISION_OWNER_CHANGED")
        cursor.execute(
            """SELECT 1 FROM alerts a JOIN alert_state_history h ON h.alert_id=a.id
               WHERE a.rule_key=%s AND a.correlation_scope=%s AND a.group_values=%s::jsonb
                 AND a.workflow_status='closed' AND h.effective_at>=%s
                 AND h.decision_source IS NOT NULL LIMIT 1""",
            (group.rule_key, self.store.scope, group_values, event.event_time),
        )
        if cursor.fetchone():
            if alert:
                defer("HISTORY_CLOSED_CONFLICT_WITH_OPEN_EPISODE")
            self.touched.add(group)
            return diagnostic("CLOSED_CONFLICT", "LATE_CONFLICT_CLOSED", event.event_time)
        if state.handoff_floor is not None and event.event_time < state.handoff_floor:
            self.touched.add(group)
            return diagnostic("PRE_HANDOFF", "LATE_BASELINE_SUPERSEDED", event.event_time)
        boundary = state.episode_boundary
        revisiting_recovery = boundary is not None and event.event_time <= boundary
        replay_state = state
        if revisiting_recovery:
            if (
                not alert
                or alert.signal != "recovered"
                or event.event_time <= alert.last_seen
                or state.observations[-1].event_time > boundary
            ):
                defer("HISTORY_PUBLISHED_RECOVERY_UNPROVEN")
            cursor.execute(
                """SELECT state_version,effective_at FROM alert_state_history
                   WHERE alert_id=%s AND decision_source='timer' AND after_state->>'signal_status'='recovered'
                   ORDER BY state_version DESC LIMIT 2""",
                (alert_id,),
            )
            boundaries = cursor.fetchall()
            if not boundaries or boundaries[0] != (state.episode_history_version, boundary):
                defer("HISTORY_PUBLISHED_RECOVERY_UNPROVEN")
            if len(boundaries) == 2:
                # A superseded historical boundary must be reconstructed with
                # its audit and coverage, rather than assumed as the baseline.
                defer("HISTORY_PRIOR_RECOVERY_UNPROVEN")
            replay_state = replace(
                state, episode_boundary=None, episode_history_version=None, boundary_baseline_pruned=False
            )
        live_start = cutoff.source_cutoff - timedelta(seconds=policy.horizon_seconds)
        if event.event_time < live_start and any(
            event.event_time < item.event_time <= live_start - timedelta(seconds=policy.lookback_seconds)
            for item in state.observations
        ):
            self.touched.add(group)
            return diagnostic("OUT_OF_HORIZON", "LATE_OUT_OF_HORIZON", event.event_time)
        if cutoff.safe_since is None or event.event_time < cutoff.safe_since:
            defer("HISTORY_COVERAGE_UNPROVEN")
        cursor.execute(
            """SELECT 1 FROM events e CROSS JOIN LATERAL jsonb_array_elements(
                 CASE WHEN jsonb_typeof(e.correlation_details->'guards')='array'
                      THEN e.correlation_details->'guards' ELSE jsonb_build_array(e.correlation_details->'guard') END
               ) g
               WHERE e.correlation_scope=%s AND (e.id,e.received_at)<>(%s,%s)
                 AND g->>'kind'='BLOCKED_FOR_QUIET' AND g->>'released_at' IS NULL
                 AND (g->>'rule_id' IS NULL OR g->>'rule_id'=%s)
                 AND (e.event_time IS NULL OR e.event_time<=%s)
                 AND (g->>'scope_kind' IN ('scope','source') OR (g->>'device_id'=%s AND
                      (g->>'scope_kind'='device' OR g->>'interface_name'=%s))) LIMIT 1""",
            (
                self.store.scope,
                str(event.event_id),
                event.received_at,
                str(rule.rule_id),
                pending.history_request.end,
                str(group.device_id),
                group.interface_name,
            ),
        )
        if cursor.fetchone():
            defer("HISTORY_UNRESOLVED_INPUT_GUARD")
        previously_supported, affected_at = set(), set()
        current_episode_supported = False
        if alert:
            cursor.execute(
                """SELECT h.effective_at,loc.item FROM alert_state_history h
                   LEFT JOIN LATERAL jsonb_array_elements(h.changed_event_locators) WITH ORDINALITY
                     AS loc(item,position) ON true
                   WHERE h.alert_id=%s AND h.reason_code IN ('LINK_FLAP_ACTIVATED','LINK_FLAP_REACTIVATED',
                      'LINK_FLAP_EXTENDED','LATE_LINK_FLAP_DETECTED','LATE_LINK_FLAP_EVIDENCE')
                   ORDER BY h.state_version,loc.position LIMIT %s""",
                (alert_id, policy.max_observations + 1),
            )
            history = cursor.fetchall()
            if len(history) > policy.max_observations:
                defer("HISTORY_AUDIT_LIMIT")
            for at, item in history:
                if at >= event.event_time:
                    affected_at.add(at)
                else:
                    current_episode_supported |= state.episode_boundary is None or at > state.episode_boundary
                    if item:
                        key = (item["event_id"], datetime.fromisoformat(item["received_at"]))
                        if item.get("evidence_active", True):
                            previously_supported.add(key)
                        else:
                            previously_supported.discard(key)
                if len(previously_supported) > policy.max_observations:
                    defer("HISTORY_AUDIT_LIMIT")

        try:
            result = resolve_history(
                pending,
                lambda history: rule.handler.replay_history(
                    event,
                    replay_state,
                    replace(context, history=history, mode="rebuild", safe_since=cutoff.safe_since),
                    active_before_input=bool(
                        revisiting_recovery or (alert and alert.signal == "active" and current_episode_supported)
                    ),
                ),
                lambda request: load_link_history(
                    cursor, rule, group, replay_state, event, request, cutoff, clock_verified
                ),
                policy,
            )
        except AmbiguousOrdering:
            defer("HISTORY_ORDERING_AMBIGUOUS")
        except HistoryIncomplete as error:
            defer(str(error) if str(error) == "HISTORY_QUIET_BOUNDARY_UNPROVEN" else "HISTORY_BASELINE_UNPROVEN")
        if isinstance(result, HistoryContext):
            defer(result.reason_code)
        checkpoint = replace(result.state, version=state.version + 1)
        if len(checkpoint.observations) > 10_000 or len(json.dumps(checkpoint_payload(checkpoint)).encode()) > 262_144:
            defer("HISTORY_CHECKPOINT_LIMIT")

        status, reason = "REBUILT", "LATE_HISTORY_REBUILT"
        effective_at = event.event_time
        if revisiting_recovery:
            # A real transition inside the committed quiet interval disproves
            # that boundary even if its original upstream proof is unavailable.
            if result.next_check_at is None or result.next_check_at <= boundary:
                defer("HISTORY_PUBLISHED_RECOVERY_UNPROVEN")
            lifecycle.revoke_recovery(
                cursor,
                alert_id,
                alert,
                boundary=boundary,
                evidence={"event_id": str(event.event_id), "received_at": event.received_at.isoformat()},
            )
            alert = lifecycle.lock(cursor, alert_id)
            effective_at = boundary
            status, reason = "CORRECTED", "LATE_LINK_FLAP_RECOVERY_REVOKED"
        if result.first_positive and (not alert or alert.signal == "recovered"):
            effective_at = result.first_positive.event_time
            lifecycle.activate_evidence(
                cursor,
                group,
                group_values,
                result.evidence,
                effective_at,
                result.last_positive.event_time,
                late=True,
            )
            status, reason = "DETECTED", "LATE_LINK_FLAP_DETECTED"
        elif alert and alert.signal == "active":
            cursor.execute(
                """SELECT event_id,event_received_at FROM alert_events WHERE alert_id=%s AND evidence_active
                   LIMIT %s""",
                (alert_id, policy.max_observations + 1),
            )
            rows = cursor.fetchall()
            if len(rows) > policy.max_observations:
                defer("HISTORY_EVIDENCE_LIMIT")
            active = {(str(event_id), stamp) for event_id, stamp in rows}
            supported = {(str(item.event_id), item.received_at) for item in result.evidence}
            invalidated = active - previously_supported - supported
            additions = supported - active
            confirmed = result.first_positive is not None
            require_review = bool(affected_at and not (confirmed or current_episode_supported))
            if (
                invalidated
                or additions
                or (alert.review_required and confirmed)
                or (require_review and not alert.review_required)
            ):
                times = affected_at | ({result.first_positive.event_time} if confirmed else set())
                effective_at = min(times, default=event.event_time)
                lifecycle.correct(
                    cursor,
                    alert_id,
                    rule_key=group.rule_key,
                    rule_version=rule.version,
                    group_values=alert.group_values,
                    expected_version=alert.version,
                    invalidated=invalidated,
                    added=additions,
                    confirmed=confirmed,
                    require_review=require_review,
                    effective_at=effective_at,
                    reason="LATE_LINK_FLAP_EVIDENCE",
                )
                status, reason = "CORRECTED", "LATE_LINK_FLAP_EVIDENCE"
        self.store._write_checkpoint(cursor, group, state.version, event, checkpoint, result.next_check_at)
        self.states[group] = checkpoint
        self.touched.add(group)
        return diagnostic(status, reason, effective_at)

    def apply(self, event, group, original, facts):
        checkpoint = replace(facts.new_state, version=original.version + 1)
        self.store._write_checkpoint(self.cursor, group, original.version, event, checkpoint, facts.next_check_at)
        self.states[group] = checkpoint
        if facts.decision == "ACTIVATE":
            evaluation = WindowEvaluation(facts.evidence_ids, len(facts.evidence_ids), True)
            self.store._commit_alert(self.cursor, group, event, checkpoint, evaluation)
        elif facts.decision != "NONE":
            raise ValueError("event result requires an unsupported lifecycle adapter")
        self.touched.add(group)

    def finish_event(self, event, existing, candidates, dispositions, guards, no_candidate_reason=None, *, rebuilt=()):
        old_guards = existing.get("guards", [existing["guard"]] if isinstance(existing.get("guard"), dict) else [])
        if not isinstance(old_guards, list):
            raise ValueError("invalid durable guard schema")
        evaluated = {item["rule_id"] for item in rebuilt}
        merged = [
            (
                dict(guard, released_at=datetime.now(timezone.utc).isoformat())
                if (
                    guard.get("rule_id") in evaluated
                    and not guard.get("released_at")
                    and existing.get("rebuild", {}).get("reason_code") == guard.get("reason_code")
                )
                else guard
            )
            for guard in old_guards
        ]
        for guard in guards:
            if guard not in merged:
                merged.append(guard)
        details = {
            "contract_version": 1,
            "batch_id": self.receipt["batch_id"],
            "registry_rule_ids": [str(candidate.rule_id) for candidate in candidates],
            "rule_dispositions": dispositions,
            "guards": merged,
        }
        if merged:
            rank = {"scope": 3, "source": 2, "device": 1, "group": 0}
            details["guard"] = max(
                merged, key=lambda guard: (not guard.get("released_at"), rank.get(guard.get("scope_kind"), 3))
            )
        if rebuilt:
            details["reconciliations"] = rebuilt
            details["rebuild"] = {"status": "EVALUATED", "detected_at": datetime.now(timezone.utc).isoformat()}
        if not candidates:
            details["input_result"] = {
                "kind": "NOT_APPLICABLE",
                "reason_code": "NO_CANDIDATE_RULE",
                "detail_reason": no_candidate_reason,
            }
        if len(json.dumps(dict(existing, **details)).encode()) > 262_144:
            raise ValueError("correlation details budget exceeded")
        self.cursor.execute(
            """UPDATE events SET correlation_status='processed',
            correlation_details=correlation_details || %s::jsonb
            WHERE id=%s AND received_at=%s AND correlation_scope=%s AND correlation_status='pending'""",
            (json.dumps(details), str(event.event_id), event.received_at, self.store.scope),
        )
        if self.cursor.rowcount != 1:
            raise BatchFailed("input changed before batch completion")

    def finish(self):
        self.repository._clear(self.cursor, self.receipt)
