"""Durable work receipts and one PostgreSQL transaction for a whole workset."""

import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.models.correlation_batch import BatchFailed, fingerprint, input_guard
from app.models.correlation_state import Checkpoint, restore_checkpoint
from app.services.sliding_window import WindowEvaluation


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
                for entry in receipt["inputs"]:
                    self.load_event(cursor, entry)
                self._save_receipt(cursor, receipt, "running")
                return receipt

    def _save_receipt(self, cursor, receipt, status):
        cursor.execute(
            """UPDATE pipeline_runtime_status SET details=jsonb_set(details,'{inflight}',%s::jsonb,true),
            owner_instance_id=%s,status=%s,row_version=row_version+1
            WHERE component='correlation' AND correlation_scope=%s""",
            (json.dumps(receipt), self.store.owner_instance_id, status, self.store.scope),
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
                details = {
                    "rebuild": {"status": "BLOCKED_REBUILD", "reason_code": deferred.reason_code},
                    "guard": guard,
                    "guards": [guard],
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

    def checkpoint(self, group):
        rule_id = self.store._rule_id(self.cursor, group)
        self.cursor.execute(
            """SELECT state_schema_version,state_payload,checkpoint_version FROM rule_group_states
            WHERE rule_id=%s AND correlation_scope=%s AND group_values=%s::jsonb FOR UPDATE""",
            (str(rule_id), self.store.scope, self.store._group_values(group)),
        )
        row = self.cursor.fetchone()
        return restore_checkpoint(group, row[1], row[2], row[0]) if row else Checkpoint(0, (), True)

    def has_alert_history(self, group):
        self.cursor.execute(
            """SELECT 1 FROM alerts WHERE rule_key=%s AND correlation_scope=%s AND group_values=%s::jsonb LIMIT 1""",
            (group.rule_key, self.store.scope, self.store._group_values(group)),
        )
        return self.cursor.fetchone() is not None

    def blocked_history(self, rule_id, event):
        self.cursor.execute(
            """SELECT 1 FROM events WHERE correlation_scope=%s AND correlation_status='pending'
            AND correlation_details->'rebuild'->>'status'='BLOCKED_REBUILD'
            AND correlation_details->'guard'->>'rule_id'=%s
            AND device_id=%s AND attributes->>'interface_name'=%s LIMIT 1""",
            (self.store.scope, str(rule_id), str(event.device_id), event.fields.get("interface_name")),
        )
        return self.cursor.fetchone() is not None

    def recover_before(self, event_time, decision):
        if event_time is None or not decision.timer_allowed:
            return
        cutoff = min(decision.source_cutoff, event_time - timedelta(microseconds=1))
        self.store._recover_due_alerts(
            self.cursor,
            replace(decision, source_cutoff=cutoff),
            batch_id=self.receipt["batch_id"],
            touched=self.touched,
        )

    def apply(self, candidate, event, group, original, facts):
        checkpoint = replace(facts.new_state, version=original.version + 1)
        self.cursor.execute(
            """SELECT rule_version FROM alerts WHERE rule_key=%s AND correlation_scope=%s
            AND group_values=%s::jsonb AND workflow_status<>'closed' FOR UPDATE""",
            (group.rule_key, self.store.scope, self.store._group_values(group)),
        )
        owner = self.cursor.fetchone()
        if (owner is not None and owner[0] != candidate.rule.version) or (
            not candidate.allow_new_group and owner is None
        ):
            raise BatchFailed("unclosed owner changed during batch")
        self.store._write_checkpoint(self.cursor, group, original.version, event, checkpoint, facts.next_check_at)
        if facts.decision == "ACTIVATE":
            evaluation = WindowEvaluation(facts.evidence_ids, len(facts.evidence_ids), True)
            self.store._commit_alert(self.cursor, group, event, checkpoint, evaluation)
        elif facts.decision != "NONE":
            raise ValueError("event result requires an unsupported lifecycle adapter")
        self.touched.add(group)

    def finish_event(self, event, existing, candidates, dispositions, guards, no_candidate_reason=None):
        old_guards = existing.get("guards", [existing["guard"]] if isinstance(existing.get("guard"), dict) else [])
        if not isinstance(old_guards, list):
            raise ValueError("invalid durable guard schema")
        merged = old_guards.copy()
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
            details["guard"] = max(merged, key=lambda guard: rank.get(guard.get("scope_kind"), 3))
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
