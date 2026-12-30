"""Atomic batch coordinator. Handler facts and cache become visible only at commit."""

import hashlib
import time
from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID, uuid4

from app.models.correlation_batch import (
    BatchDeferred,
    BatchFailed,
    BatchOwnerChanged,
    BatchShutdown,
    MAX_RECEIPT_BYTES,
    RECEIPT_METADATA_RESERVE_BYTES,
    fingerprint,
    group_for,
    input_guard,
    locator,
    receipt_json,
)
from app.models.correlation_state import Checkpoint
from app.services.cleanup_manager import CacheCapacityExceeded, make_cache_room
from app.services.correlation_input import classify_rule_input
from app.services.correlation_metrics import CorrelationMetrics
from app.services.handler_contract import EvaluationContext, validate_result
from app.services.rule_dispatcher import RuleCandidate, RuleDispatcher
from app.services.rule_registry import RegistrySnapshot
from app.services.sliding_window import AmbiguousOrdering, _require_utc, canonical_rule_version
from app.store.correlation_batch import PostgresBatchStore
from app.store.coverage import lock_current_coverage


def snapshot_references(snapshot):
    return [
        {
            "rule_id": str(rule.rule_id),
            "enabled": rule.enabled,
            "activated_at": rule.activated_at.isoformat(),
            "definition_hash": hashlib.sha256(rule.definition_json.encode()).hexdigest(),
        }
        for rule in snapshot.rules
    ]


class BatchExecutor:
    def __init__(self, store, worker, *, max_retries=5, retry_wait=time.sleep, metrics=None):
        if type(max_retries) is not int or not 0 <= max_retries <= 5:
            raise ValueError("max_retries must be between zero and five")
        self.store, self.worker = store, worker
        self.repository = PostgresBatchStore(store)
        self.metrics = metrics if metrics is not None else CorrelationMetrics()
        self.max_retries, self.retry_wait = max_retries, retry_wait
        self.current_batch_id = None
        self.last_deferred = False
        self.failure_context = {}

    def _receipt(self, snapshot, inputs, decision, clock_verified, batch_id):
        return {
            "contract_version": 2,
            "batch_id": str(batch_id),
            "scope": snapshot.scope,
            "owner_instance_id": self.store.owner_instance_id,
            "state": "PENDING",
            "attempts": 0,
            "registry_rule_ids": [str(rule.rule_id) for rule in snapshot.rules],
            "registry_snapshot": snapshot_references(snapshot),
            "event_locators": [{"event_id": item["event_id"], "received_at": item["received_at"]} for item in inputs],
            "inputs": inputs,
            "source_cutoff": decision.source_cutoff.isoformat(),
            "safe_since": decision.safe_since.isoformat() if decision.safe_since else None,
            "clock_verified": clock_verified,
        }

    def _admit(self, cache, pinned, candidates, event, snapshot, decision, clock_verified, allow_batch_id=None):
        handlers = {(rule.rule_key, rule.version, rule.handler_revision): rule.handler for rule in snapshot.rules}
        for candidate in candidates:
            decision_input = classify_rule_input(
                event,
                candidate.rule,
                scope=snapshot.scope,
                source_cutoff=decision.source_cutoff,
                time_verified=clock_verified,
            )
            if decision_input.kind != "APPLY":
                continue
            group = group_for(candidate, event)
            if group not in cache:

                def algorithm(key, state):
                    if key in pinned:
                        return False
                    handler = handlers.get((key.rule_key, str(key.config_version), key.handler_revision))
                    return (
                        handler is not None
                        and handler.can_evict(
                            state, EvaluationContext(key, decision.source_cutoff, datetime.now(timezone.utc))
                        ).allowed
                    )

                make_cache_room(
                    cache,
                    capacity=self.worker.max_cache_groups,
                    can_evict_algorithm=algorithm,
                    can_evict=lambda key, version: self.store.can_evict_group(
                        key, version, source_cutoff=decision.source_cutoff, allow_batch_id=allow_batch_id
                    ),
                )
                cache[group] = Checkpoint(0, (), True)  # reservation only, never published before commit
            pinned.add(group)

    def prepare(self, snapshot, decision, clock_verified, limit):
        if snapshot.scope != self.store.scope:
            raise BatchFailed("registry/workset scope mismatch")
        pinned = set()
        cache = self.worker.cache.copy()
        for group in getattr(self.store, "_invalidated_cache_groups", ()):
            cache.pop(group, None)
        receipt = self._receipt(snapshot, [], decision, clock_verified, uuid4())
        receipt_bytes = len(receipt_json(receipt).encode()) + RECEIPT_METADATA_RESERVE_BYTES
        dispatcher = RuleDispatcher(snapshot)
        for event, owners in self.store.pending_workset(snapshot, source_cutoff=decision.source_cutoff, limit=limit):
            candidates = dispatcher.candidates(event, owner_rule_ids=owners)
            tentative, next_pinned = cache.copy(), pinned.copy()
            try:
                self._admit(tentative, next_pinned, candidates, event, snapshot, decision, clock_verified)
            except CacheCapacityExceeded:
                if receipt["inputs"]:
                    break
                raise
            event_locator = locator(event)
            entry = {
                **event_locator,
                "event_hash": fingerprint(event),
                "candidates": [
                    {"rule_id": str(candidate.rule_id), "allow_new_group": candidate.allow_new_group}
                    for candidate in candidates
                ],
            }
            # Compact JSON adds one comma per array between entries.
            added_bytes = len(receipt_json(entry).encode()) + len(receipt_json(event_locator).encode())
            added_bytes += 2 if receipt["inputs"] else 0
            if receipt_bytes + added_bytes > MAX_RECEIPT_BYTES:
                if receipt["inputs"]:
                    break
                raise CacheCapacityExceeded("one event's receipt exceeds the durable workset budget")
            receipt["inputs"].append(entry)
            receipt["event_locators"].append(event_locator)
            receipt_bytes += added_bytes
            cache, pinned = tentative, next_pinned
        if not receipt["inputs"]:
            return None, cache
        return receipt, cache

    def restore_snapshot(self, receipt, current):
        if receipt.get("contract_version") != 2 or receipt.get("scope") != self.store.scope:
            raise BatchFailed("unsupported receipt schema; controlled recovery required")
        if len(receipt_json(receipt).encode()) > MAX_RECEIPT_BYTES:
            raise BatchFailed("receipt budget exceeded")
        if type(receipt.get("attempts")) is not int or receipt["attempts"] < 0:
            raise BatchFailed("invalid receipt retry counter")
        if type(receipt.get("clock_verified")) is not bool:
            raise BatchFailed("invalid receipt clock proof")
        for name in ("source_cutoff", "safe_since"):
            if receipt[name] is not None:
                _require_utc(datetime.fromisoformat(receipt[name]))
        UUID(receipt["batch_id"])
        references = receipt["registry_snapshot"]
        if receipt["registry_rule_ids"] != [item["rule_id"] for item in references]:
            raise BatchFailed("receipt registry references changed")
        rules = []
        for reference in references:
            rule = current.by_id(UUID(reference["rule_id"]))
            if (
                hashlib.sha256(rule.definition_json.encode()).hexdigest() != reference["definition_hash"]
                or rule.activated_at.isoformat() != reference["activated_at"]
                or type(reference["enabled"]) is not bool
            ):
                raise BatchFailed("pinned rule snapshot is unavailable or changed")
            rules.append(replace(rule, enabled=reference["enabled"]))
        if len({rule.rule_id for rule in rules}) != len(rules):
            raise BatchFailed("duplicate receipt registry references")
        inputs = receipt["inputs"]
        if not isinstance(inputs, list) or not 1 <= len(inputs) <= 500:
            raise BatchFailed("invalid receipt input count")
        if receipt["event_locators"] != [
            {"event_id": row["event_id"], "received_at": row["received_at"]} for row in inputs
        ]:
            raise BatchFailed("receipt input locators changed")
        if len({(row["event_id"], row["received_at"]) for row in inputs}) != len(inputs):
            raise BatchFailed("duplicate receipt input locators")
        snapshot = RegistrySnapshot(receipt["scope"], tuple(rules))
        for entry in inputs:
            UUID(entry["event_id"])
            _require_utc(datetime.fromisoformat(entry["received_at"]))
            ids = [item["rule_id"] for item in entry["candidates"]]
            if len(set(ids)) != len(ids):
                raise BatchFailed("duplicate receipt candidates")
            for item in entry["candidates"]:
                snapshot.by_id(UUID(item["rule_id"]))
                if type(item["allow_new_group"]) is not bool:
                    raise BatchFailed("invalid candidate ownership flag")
        return snapshot

    def _evaluate(self, transaction, receipt, snapshot, timer_decision, should_abort):
        source_cutoff = datetime.fromisoformat(receipt["source_cutoff"])
        for entry in receipt["inputs"]:
            if should_abort():
                raise BatchShutdown("shutdown grace expired")
            event, existing = self.repository.load_event(transaction.cursor, entry)
            self.metrics.counts["events_evaluated_attempts"] += 1
            self.failure_context = {"phase": "timer", "event_locator": locator(event)}
            transaction.recover_before(event.event_time, timer_decision)
            candidates = tuple(
                RuleCandidate(snapshot.by_id(UUID(item["rule_id"])), item["allow_new_group"])
                for item in entry["candidates"]
            )
            self.metrics.counts["rule_candidates_attempted"] += len(candidates)
            dispositions, guards, rebuilt = [], [], []
            for candidate in candidates:
                if should_abort():
                    raise BatchShutdown("shutdown grace expired")
                self.failure_context = {
                    "phase": "handler",
                    "event_locator": locator(event),
                    "rule_id": str(candidate.rule_id),
                }
                rule = candidate.rule
                owner = transaction.lock_revision(candidate, event)
                decision = classify_rule_input(
                    event,
                    rule,
                    scope=snapshot.scope,
                    source_cutoff=source_cutoff,
                    time_verified=receipt["clock_verified"],
                )
                dispositions.append(
                    {"rule_id": str(rule.rule_id), "kind": decision.kind, "reason_code": decision.reason_code}
                )
                if decision.kind == "INVALID_FOR_RULE":
                    guards.append(input_guard(event, rule.rule_id, decision.reason_code))
                if decision.kind == "DEFER":
                    raise BatchDeferred(event, rule.rule_id, None, decision.reason_code)
                if decision.kind != "APPLY":
                    continue
                if (
                    timer_decision.gap_epoch > 0
                    and timer_decision.safe_since is not None
                    and event.event_time < timer_decision.safe_since
                ):
                    dispositions[-1].update(kind="NOT_APPLICABLE", reason_code="BEFORE_CURRENT_COVERAGE_EPOCH")
                    continue
                group = group_for(candidate, event)
                if rule.handler_key == "cpu_high_temperature":
                    from app.store.cpu_temperature_batch import evaluate_cpu_event

                    self.metrics.counts["handler_calls"] += 1
                    rebuilt.append(
                        evaluate_cpu_event(
                            transaction, candidate, group, event, timer_decision, receipt["clock_verified"], owner
                        )
                    )
                    if rebuilt[-1]["status"] in ("CLOSED_CONFLICT", "PRE_HANDOFF"):
                        dispositions[-1].update(kind="NOT_APPLICABLE", reason_code=rebuilt[-1]["reason_code"])
                    continue
                if rule.handler_key == "bgp_peer_down":
                    from app.store.bgp_batch import evaluate_bgp_event

                    self.metrics.counts["handler_calls"] += 1
                    rebuilt.append(
                        evaluate_bgp_event(
                            transaction, candidate, group, event, timer_decision, receipt["clock_verified"], owner
                        )
                    )
                    if rebuilt[-1]["status"] == "CLOSED_CONFLICT":
                        dispositions[-1].update(kind="NOT_APPLICABLE", reason_code="LATE_CONFLICT_CLOSED")
                    continue
                if transaction.blocked_history(rule.rule_id, event):
                    raise BatchDeferred(event, rule.rule_id, group, "GROUP_REBUILD_BARRIER")
                state = transaction.checkpoint(group)
                context = EvaluationContext(
                    group,
                    source_cutoff,
                    datetime.now(timezone.utc),
                    evaluation_time=event.event_time,
                    safe_since=timer_decision.safe_since,
                    coverage_epoch=timer_decision.gap_epoch,
                    activation_floor=rule.activated_at if group.correlation_scope == "live" else None,
                )
                if state.version == 0:
                    if state != Checkpoint(0, (), True):
                        raise ValueError("invalid initial checkpoint")
                    state = rule.handler.initialize(context)
                state, closed_conflict = transaction.revision_state(
                    candidate,
                    group,
                    event,
                    context,
                    state,
                    owner,
                    receipt["clock_verified"],
                )
                if closed_conflict:
                    dispositions[-1].update(kind="NOT_APPLICABLE", reason_code="LATE_CONFLICT_CLOSED")
                    rebuilt.append(
                        {
                            "rule_id": str(rule.rule_id),
                            "status": "CLOSED_CONFLICT",
                            "reason_code": "LATE_CONFLICT_CLOSED",
                            "effective_at": event.event_time.isoformat(),
                        }
                    )
                    continue
                try:
                    self.metrics.counts["handler_calls"] += 1
                    facts = rule.handler.on_event(event.model_copy(deep=True), state, context)
                except AmbiguousOrdering:
                    raise BatchDeferred(event, rule.rule_id, group, "HISTORY_ORDERING_AMBIGUOUS") from None
                validate_result(rule.handler.metadata, facts, state, context)
                if facts.evaluation_status == "NEEDS_HISTORY":
                    rebuilt.append(
                        transaction.reconcile(
                            candidate,
                            event,
                            group,
                            state,
                            context,
                            facts,
                            timer_decision,
                            receipt["clock_verified"],
                        )
                    )
                    # A diagnostic-only evaluation must not become applied history.
                    if rebuilt[-1]["status"] in ("OUT_OF_HORIZON", "CLOSED_CONFLICT", "PRE_HANDOFF"):
                        dispositions[-1].update(kind="NOT_APPLICABLE", reason_code=rebuilt[-1]["reason_code"])
                    continue
                if facts.evaluation_status != "READY":
                    raise BatchDeferred(event, rule.rule_id, group, facts.reason_code)
                transaction.apply(event, group, state, facts)
            if should_abort():
                raise BatchShutdown("shutdown grace expired")
            self.failure_context = {"phase": "event_finalization", "event_locator": locator(event)}
            no_candidate_reason = (
                "UNSUPPORTED_EVENT_TYPE"
                if not snapshot.subscribed(event.event_type)
                else "NO_ACTIVE_REVISION_FOR_GROUP"
            )
            transaction.finish_event(
                event, existing, candidates, dispositions, guards, no_candidate_reason, rebuilt=rebuilt
            )

    @staticmethod
    def transient(error):
        import psycopg2

        return (
            isinstance(error, (psycopg2.OperationalError, psycopg2.InterfaceError))
            or getattr(error, "pgcode", None) in ("40001", "40P01", "55P03", "57014")
            or isinstance(error, (psycopg2.errors.SerializationFailure, psycopg2.errors.DeadlockDetected))
        )

    def publish_cache(self, cache, snapshot):
        cache = {group: state for group, state in cache.items() if state.version}
        evicted = len(set(self.worker.cache) - set(cache))
        self.worker.cache = cache
        if hasattr(self.store, "_invalidated_cache_groups"):
            self.store._invalidated_cache_groups.clear()
        self.worker.cache_evictions += evicted
        for rule in snapshot.rules:
            version = canonical_rule_version(rule.version)
            self.worker.handlers[(rule.rule_key, version, rule.handler_revision)] = rule.handler

    def run(
        self,
        snapshot,
        decision,
        clock_verified,
        *,
        limit=500,
        fresh_decision=None,
        should_abort=lambda: False,
        stop_retry=lambda: False,
    ):
        batch_started = time.monotonic()
        self.last_deferred = False
        if snapshot.scope != self.store.scope:
            raise BatchFailed("registry/workset scope mismatch")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("batch size must be between 1 and 500")
        if type(clock_verified) is not bool:
            raise ValueError("batch clock proof must be a boolean")
        if not decision.timer_allowed or decision.source_cutoff is None:
            return 0
        _require_utc(decision.source_cutoff)
        existing = self.repository.existing()
        if existing is None:
            receipt, cache = self.prepare(snapshot, decision, clock_verified, limit)
            if receipt is None:
                if getattr(self.store, "_invalidated_cache_groups", None):
                    self.publish_cache(cache, snapshot)
                return 0
        else:
            receipt = existing
            snapshot = self.restore_snapshot(receipt, snapshot)
            cache = self.worker.cache.copy()
            pinned_groups = set()
            # Read/admit the original frozen workset, not today's pending query.
            for entry in receipt["inputs"]:
                event = self.store.load_pending_event(
                    UUID(entry["event_id"]), datetime.fromisoformat(entry["received_at"])
                )
                if event is None:
                    raise BatchFailed("inflight receipt contains nonpending input")
                candidates = tuple(
                    RuleCandidate(snapshot.by_id(UUID(item["rule_id"])), item["allow_new_group"])
                    for item in entry["candidates"]
                )
                self._admit(
                    cache,
                    pinned_groups,
                    candidates,
                    event,
                    snapshot,
                    replace(decision, source_cutoff=datetime.fromisoformat(receipt["source_cutoff"])),
                    receipt["clock_verified"],
                    allow_batch_id=receipt["batch_id"],
                )
        if stop_retry() or should_abort():
            self.repository.stopped()
            return 0
        receipt = self.repository.claim(receipt)
        self.current_batch_id = UUID(receipt["batch_id"])
        admitted_cache = cache.copy()
        while True:
            cache = admitted_cache.copy()
            if should_abort():
                self.repository.stopped()
                return 0
            timer_decision = fresh_decision() if fresh_decision else decision
            if not timer_decision.timer_allowed:
                return 0
            old_cutoff = datetime.fromisoformat(receipt["source_cutoff"])
            if timer_decision.source_cutoff < old_cutoff:
                return 0
            timer_decision = replace(timer_decision, source_cutoff=old_cutoff)
            if timer_decision.safe_since is not None and receipt["safe_since"] is not None:
                timer_decision = replace(
                    timer_decision,
                    safe_since=max(timer_decision.safe_since, datetime.fromisoformat(receipt["safe_since"])),
                )
            if receipt.get("attempts", 0) > self.max_retries:
                self.repository.fail(receipt, "RETRIES_EXHAUSTED")
                self.metrics.counts["failed_batches"] += 1
                self.metrics.error(None)
                raise BatchFailed("batch retry budget exhausted")
            receipt = self.repository.start_attempt(receipt)
            transaction = None
            self.failure_context = {"phase": "begin_transaction"}
            try:
                with self.repository.transaction(receipt) as transaction:
                    proof_current = lock_current_coverage(transaction.cursor, timer_decision, self.store.scope)
                    if proof_current:
                        self._evaluate(transaction, receipt, snapshot, timer_decision, should_abort)
                        if should_abort():
                            raise BatchShutdown("shutdown grace expired")
                        for group in transaction.touched & cache.keys():
                            state = transaction.checkpoint(group)
                            if state.version:
                                cache[group] = state
                            else:
                                del cache[group]
                        self.failure_context = {"phase": "commit"}
                        transaction.finish()
                if not proof_current:
                    self.repository.pause_unstarted_attempt(receipt)
                    self.metrics.counts["coverage_pauses"] += 1
                    return 0
            except BatchDeferred as deferred:
                self.repository.defer(receipt, deferred)
                self.metrics.counts["deferred_batches"] += 1
                self.last_deferred = True
                return 0
            except BatchOwnerChanged:
                self.repository.replan_closed_owner(receipt)
                self.metrics.counts["owner_replans"] += 1
                self.last_deferred = True
                return 0
            except BatchShutdown:
                self.repository.stopped()
                return 0
            except Exception as error:
                # Never guess whether a failed COMMIT response means rollback.
                outcome = self.repository.outcome(receipt)
                if outcome == "COMMITTED":
                    self.metrics.counts["commit_responses_reconciled"] += 1
                    for group in transaction.touched & cache.keys():
                        state = self.store.load_checkpoint(group)
                        if state.version:
                            cache[group] = state
                        else:
                            del cache[group]
                    break
                if self.transient(error) and receipt["attempts"] <= self.max_retries:
                    if stop_retry() or should_abort():
                        self.repository.stopped()
                        return 0
                    self.metrics.counts["batch_retries"] += 1
                    self.retry_wait(min(0.5 * 2 ** (receipt["attempts"] - 1), 8.0))
                    continue
                self.repository.fail(
                    receipt,
                    "RETRIES_EXHAUSTED" if self.transient(error) else "HANDLER_OR_SCHEMA_ERROR",
                    context=dict(self.failure_context, error_type=type(error).__name__),
                )
                self.metrics.counts["failed_batches"] += 1
                self.metrics.error(self.failure_context.get("rule_id"))
                raise BatchFailed("batch failed; progress stopped until authorized recovery") from error
            break
        self.publish_cache(cache, snapshot)
        self.metrics.counts["events_committed"] += len(receipt["inputs"])
        self.metrics.counts["rule_dispositions_committed"] += sum(
            len(entry["candidates"]) for entry in receipt["inputs"]
        )
        self.metrics.counts["batches_committed"] += 1
        self.metrics.batch(time.monotonic() - batch_started)
        return len(receipt["inputs"])
