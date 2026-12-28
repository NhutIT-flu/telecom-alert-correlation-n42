from app.services.handler_contract import HistoryContext, HistoryRequest
from app.services.ip_conflict_history import replay_ip_conflict
from tests.test_ip_conflict_core import T0, apply, context, event, handler


def test_incomplete_history_cannot_publish():
    h = handler()
    history = HistoryContext(HistoryRequest(T0, T0, False))
    assert replay_ip_conflict(history, definition=h.definition, context=context()) == ()


def test_complete_history_replays_deterministic_activation():
    from app.services.ip_conflict_history import history_fact

    h = handler()
    history = HistoryContext(
        HistoryRequest(T0, context().source_cutoff, False),
        observations=(history_fact(event(2, 10), context().group_key), history_fact(event(), context().group_key)),
        completeness="complete",
        reason_code="COMPLETE",
    )
    results = replay_ip_conflict(history, definition=h.definition, context=context())
    assert results[0].decision == "ACTIVATE"
    assert results[0].effective_at == T0
    assert results[-1].new_state.episode_event_count == 2


def test_source_cutoff_before_quiet_does_not_recover():
    h = handler()
    state = apply(h, h.initialize(context()), event()).new_state
    assert h.on_time(state, context(299.999)).decision == "NONE"
