"""Deterministic replay of proven Signal history; incomplete history publishes nothing."""

from dataclasses import replace
from datetime import timedelta

from app.handlers.signal_window import SignalHandler
from app.models.normalized_event import NormalizedEvent
from app.services.handler_contract import HistoryFact, validate_result


def history_fact(event, group):
    return HistoryFact(
        group,
        event.event_id,
        event.received_at,
        event.event_time,
        tuple((k, v) for k, v in event.fields.items() if type(v) in (str, int, type(None))),
    )


def replay_signal_window(history, *, definition, context):
    if history.completeness != "complete":
        return ()
    h = SignalHandler(definition)
    state = h.initialize(context)
    results = []
    unique = {}
    for fact in history.observations:
        if (
            fact.group_key != context.group_key
            or not history.requested_range.start <= fact.event_time <= history.requested_range.end
        ):
            raise ValueError("signal history range/group mismatch")
        key = (fact.event_id, fact.received_at)
        if key in unique and unique[key] != fact:
            raise ValueError("conflicting signal history locator")
        unique[key] = fact
    for fact in sorted(unique.values(), key=lambda r: (r.event_time, r.received_at, r.event_id.int)):
        if state.deadline is not None and state.deadline < fact.event_time:
            timer_context = replace(context, source_cutoff=fact.event_time - timedelta(microseconds=1))
            timer = h.on_time(state, timer_context)
            if timer.decision != "RECOVER":
                return ()
            validate_result(h.metadata, timer, state, timer_context)
            results.append(timer)
            state = timer.new_state
        values = dict(context.group_key.values)
        from uuid import UUID

        event = NormalizedEvent(
            event_id=fact.event_id,
            event_type="signal_window_observation",
            event_time=fact.event_time,
            time_status="parsed",
            received_at=fact.received_at,
            device_id=UUID(values["device_id"]),
            correlation_scope=context.group_key.correlation_scope,
            fields=dict(fact.fields),
            normalization_schema_version=1,
            parser_revision="proven-history",
        )
        result = h.on_event(event, state, context)
        validate_result(h.metadata, result, state, context)
        results.append(result)
        state = result.new_state
    return tuple(results)
