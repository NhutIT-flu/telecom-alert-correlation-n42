"""BGP event/deadline execution using the shared handler and history contracts.

This stages immutable facts. A durable adapter must atomically write the complete
plan, checkpoint, evidence, guards and progress before swapping a worker cache.
The default registry intentionally forbids publishing BGP until that adapter passes.
"""

from dataclasses import dataclass, replace
from datetime import timedelta
from app.models.bgp_rule import BgpState
from app.services.bgp_history import BgpFact, replay_bgp
from app.services.correlation_input import classify_bgp_input
from app.services.handler_contract import HistoryFact, HistoryContext, validate_result


@dataclass(frozen=True)
class BgpExecution:
    evaluation_status: str
    state: BgpState | None
    facts: tuple[BgpFact, ...] = ()
    reason_code: str = "READY"
    correction: bool = False
    review_required: bool = False


def history_fact(event, group):
    fields = tuple(
        (key, value) for key, value in event.fields.items() if type(value) in (str, int, float, bool, type(None))
    )
    fields += (("event_type", event.event_type),)
    if event.event_type == "bgp_session_diagnostic":
        fields += (("link_verified", event.source_metadata.get("bgp_diagnostic_link_verified") is True),)
    return HistoryFact(group, event.event_id, event.received_at, event.event_time, fields)


class BgpRuntime:
    def __init__(self, handler):
        self.handler = handler

    def _facts(self, result, state):
        known = {item.locator.event_id: item.locator for item in state.observations}
        known.update((item.event_id, item) for item in state.supporting_reasons)
        return (
            (
                BgpFact(
                    result.decision,
                    result.effective_at,
                    tuple(known[key] for key in result.evidence_ids),
                    (
                        "supporting_reason"
                        if result.reason_code == "SUPPORTING_REASON"
                        else (
                            "recovery"
                            if result.decision == "RECOVER"
                            else "supporting_down" if result.reason_code == "BGP_DOWN_EXTENDED" else "trigger"
                        )
                    ),
                    result.reason_code,
                    result.outcome,
                ),
            )
            if result.evidence_ids
            else ()
        )

    def evaluate(self, state, context, *, event=None, clock_verified=False, load_history=None, closed=False):
        """No IO except the supplied bounded history reader; no lifecycle writes."""
        h = self.handler
        if closed:
            return BgpExecution("READY", state, reason_code="LATE_CONFLICT_CLOSED")
        if event is not None:
            disposition = classify_bgp_input(
                event,
                scope=context.group_key.correlation_scope,
                source_cutoff=context.source_cutoff,
                time_verified=clock_verified,
            )
            if disposition.kind != "APPLY":
                return BgpExecution(
                    "READY" if disposition.kind == "NOT_APPLICABLE" else "INCOMPLETE",
                    state if disposition.kind == "NOT_APPLICABLE" else None,
                    reason_code=disposition.reason_code,
                )
        effects = []
        current = state
        # A deadline strictly earlier than this event must be committed as a fact
        # even if the final checkpoint is recovered. Equal timestamps are event-first.
        if event is not None and current.deadline is not None and current.deadline < event.event_time:
            timer_context = replace(context, source_cutoff=event.event_time - timedelta(microseconds=1))
            timer = h.on_time(current, timer_context)
            if timer.evaluation_status == "READY":
                validate_result(h.metadata, timer, current, timer_context)
                effects.extend(self._facts(timer, timer.new_state))
                current = timer.new_state
            else:
                return self._rebuild(state, context, event, timer, load_history)
        result = h.on_event(event, current, context) if event is not None else h.on_time(current, context)
        validate_result(h.metadata, result, current, context)
        if result.evaluation_status == "NEEDS_HISTORY":
            return self._rebuild(state, context, event, result, load_history)
        if result.evaluation_status != "READY":
            return BgpExecution("INCOMPLETE", None, reason_code=result.reason_code)
        effects.extend(self._facts(result, result.new_state))
        return BgpExecution("READY", result.new_state, tuple(effects))

    def _rebuild(self, state, context, event, pending, load_history):
        if load_history is None:
            return BgpExecution("INCOMPLETE", None, reason_code="HISTORY_LOADER_REQUIRED")
        request = pending.history_request
        if request is None:
            return BgpExecution("INCOMPLETE", None, reason_code=pending.reason_code)
        history = load_history(request)
        if not isinstance(history, HistoryContext) or history.completeness != "complete":
            return BgpExecution("INCOMPLETE", None, reason_code=getattr(history, "reason_code", "INVALID_HISTORY"))
        if history.requested_range != request:
            return BgpExecution("INCOMPLETE", None, reason_code="HISTORY_RANGE_MISMATCH")
        # Include the exact current event, never other unprocessed work.
        rows = history.observations
        if event is not None:
            incoming = history_fact(event, context.group_key)
            rows += (incoming,)
        history = replace(history, observations=rows)
        if event is not None and event.event_type == "bgp_session_diagnostic":
            if len(rows) > 20_000:
                return BgpExecution("INCOMPLETE", None, reason_code="HISTORY_OBSERVATION_LIMIT")
            result = self.handler.on_event(event, state, replace(context, history=history))
            validate_result(self.handler.metadata, result, state, replace(context, history=history))
            if result.evaluation_status != "READY":
                return BgpExecution("INCOMPLETE", None, reason_code=result.reason_code)
            return BgpExecution("READY", result.new_state, self._facts(result, result.new_state))
        replay = replay_bgp(self.handler, state, context, history)
        return BgpExecution(
            replay.evaluation_status,
            replay.state,
            replay.facts,
            replay.reason_code,
            correction=True,
            review_required=replay.review_required,
        )
