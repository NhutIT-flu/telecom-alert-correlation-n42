"""Handler boundary: immutable snapshots, validated facts and safe defaults."""

from dataclasses import replace
from datetime import timedelta

import pytest

from app.handlers.link_flap import LinkFlapHandler
from app.services.handler_contract import EvaluationContext, RuleResult, validate_result
from app.services.handler_contract import HistoryContext, HistoryFact, HistoryRequest, SafeHandlerDefaults
from app.models.correlation_state import Checkpoint, checkpoint_payload, restore_checkpoint
from app.services.sliding_window import Observation
from tests.test_worker_restart import GROUP, T0, event


def context(seconds=200, **changes):
    return EvaluationContext(
        group_key=GROUP,
        source_cutoff=T0 + timedelta(seconds=seconds),
        now_utc=T0 + timedelta(seconds=seconds + 3),
        **changes,
    )


def test_restore_rejects_observation_budget_before_decoding():
    observation = {
        "event_id": str(event(1, 0, "UP").event_id),
        "event_time": T0.isoformat(),
        "received_at": T0.isoformat(),
        "interface_state": "UP",
    }
    payload = {"history_complete": True, "observations": [observation] * 10_001}
    with pytest.raises(RuntimeError, match="budget"):
        restore_checkpoint(GROUP, payload, 1)


def test_checkpoint_observation_limit_roundtrips_and_rejects_overflow_on_write():
    observations = tuple(Observation(GROUP, event(i, 0, "UP").event_id, T0, "UP", T0) for i in range(1, 10_001))
    state = Checkpoint(1, observations, True)
    assert restore_checkpoint(GROUP, checkpoint_payload(state), 1) == state
    with pytest.raises(RuntimeError, match="budget"):
        checkpoint_payload(replace(state, observations=observations + (observations[-1],)))


def test_handler_has_five_operations_and_versioned_metadata():
    handler = LinkFlapHandler(window_seconds=60, min_transitions=5)
    assert handler.metadata.handler_key == "link_flap"
    assert handler.metadata.state_schema_version == 1
    assert handler.metadata.supported_event_types == ("interface_state_change",)
    for name in ("initialize", "on_event", "on_time", "prune", "can_evict"):
        assert callable(getattr(handler, name))
    assert handler.metadata.history_policy.requires_baseline


def test_handler_does_not_mutate_state_event_or_config_and_roundtrips():
    handler = LinkFlapHandler(window_seconds=60, min_transitions=5)
    ctx = context()
    original = handler.initialize(ctx)
    first = event(1, 0, "UP")
    first_json = first.model_dump_json()
    result = handler.on_event(first, original, ctx)
    validate_result(handler.metadata, result, original, ctx)
    assert original.observations == ()
    assert first.model_dump_json() == first_json
    assert result.new_state.version == original.version
    restored = handler.metadata.state_schema.validate_json(handler.metadata.state_schema.dump_json(result.new_state))
    assert restored == result.new_state
    with pytest.raises((AttributeError, TypeError)):
        handler.window_seconds = 5


def test_handler_detection_and_recovery_are_pure_and_repeat_safe():
    handler = LinkFlapHandler(window_seconds=60, min_transitions=5)
    ctx = context()
    state = handler.initialize(ctx)
    for number, seconds in enumerate([0, 5, 10, 15, 20, 25], start=1):
        result = handler.on_event(event(number, seconds, "UP" if number % 2 else "DOWN"), state, ctx)
        validate_result(handler.metadata, result, state, ctx)
        state = result.new_state
    assert result.decision == "ACTIVATE"
    assert result.effective_at == T0 + timedelta(seconds=25)
    assert len(result.evidence_ids) == 5
    assert result.next_check_at == T0 + timedelta(seconds=85)
    guarded = handler.on_time(state, context(signal_active=True, timer_allowed=False, safe_since=T0))
    assert guarded.decision == "NONE"
    recovered = handler.on_time(state, context(signal_active=True, timer_allowed=True, safe_since=T0))
    validate_result(handler.metadata, recovered, state, ctx)
    assert recovered.decision == "RECOVER"
    assert recovered.outcome == "flap_stopped_down"
    assert recovered.new_state.episode_boundary == T0 + timedelta(seconds=85)
    assert (
        handler.on_time(recovered.new_state, context(signal_active=True, timer_allowed=True, safe_since=T0)).decision
        == "NONE"
    )


def test_rebuild_and_live_use_identical_algorithm_without_io():
    handler = LinkFlapHandler(window_seconds=60, min_transitions=2)
    live, rebuild = handler.initialize(context()), handler.initialize(context())
    for number in range(1, 4):
        item = event(number, number * 5, "UP" if number % 2 else "DOWN")
        live = handler.on_event(item, live, context()).new_state
        rebuild = handler.on_event(item, rebuild, context(mode="rebuild")).new_state
    assert live == rebuild


def test_prune_cannot_propose_lifecycle_and_eviction_is_handler_policy():
    handler = LinkFlapHandler(window_seconds=60, min_transitions=5)
    ctx = context()
    state = handler.on_event(event(1, 0, "UP"), handler.initialize(ctx), ctx).new_state
    assert not handler.can_evict(state, context(60)).allowed
    assert handler.can_evict(state, context(200)).allowed
    assert not handler.can_evict(state, context(200, signal_active=True)).allowed
    pruned = handler.prune(state, context())
    assert not hasattr(pruned, "decision")
    assert state.observations


@pytest.mark.parametrize(
    "changes",
    [
        {"outcome": "invented"},
        {"decision": "CLOSE"},
        {"new_state": None},
        {"effective_at": T0.replace(tzinfo=None)},
    ],
)
def test_invalid_handler_result_is_execution_error(changes):
    handler = LinkFlapHandler(window_seconds=60, min_transitions=5)
    ctx = context()
    state = handler.initialize(ctx)
    result = RuleResult(new_state=state)
    with pytest.raises((ValueError, TypeError)):
        validate_result(handler.metadata, replace(result, **changes), state, ctx)


def test_handler_cannot_change_checkpoint_generation_or_mix_groups():
    handler = LinkFlapHandler(window_seconds=60, min_transitions=5)
    ctx = context()
    state = handler.initialize(ctx)
    with pytest.raises(ValueError, match="generation"):
        validate_result(handler.metadata, RuleResult(new_state=replace(state, version=4)), state, ctx)
    other = replace(GROUP, interface_name="Gi0/1")
    with pytest.raises(ValueError, match="group"):
        handler.on_event(event(1, 0, "UP"), state, replace(ctx, group_key=other))
    with pytest.raises(ValueError, match="evidence"):
        validate_result(
            handler.metadata, RuleResult(new_state=state, evidence_ids=(event(999, 0, "UP").event_id,)), state, ctx
        )


def test_optional_operations_default_to_no_side_effect_and_no_eviction():
    handler = SafeHandlerDefaults()
    state = LinkFlapHandler().initialize(context())
    assert handler.on_time(state, context()).decision == "NONE"
    assert handler.prune(state, context()).new_state is state
    assert not handler.can_evict(state, context()).allowed
    assert not hasattr(handler, "on_event")


def test_history_context_rejects_mutable_fields_and_foreign_group():
    request = HistoryRequest(T0, T0 + timedelta(seconds=20))
    with pytest.raises(ValueError):
        HistoryFact(GROUP, event(1, 0, "UP").event_id, T0, T0, (("mutable", []),))
    fact = HistoryFact(
        replace(GROUP, interface_name="Gi0/1"), event(1, 0, "UP").event_id, T0, T0, (("interface_state", "UP"),)
    )
    with pytest.raises(ValueError, match="group"):
        context(history=HistoryContext(request, observations=(fact,)))


def test_late_event_requests_history_without_publishing_temporary_state():
    handler = LinkFlapHandler()
    state = handler.on_event(event(1, 10, "UP"), handler.initialize(context()), context()).new_state
    result = handler.on_event(event(2, 5, "DOWN"), state, context())
    validate_result(handler.metadata, result, state, context())
    assert result.evaluation_status == "NEEDS_HISTORY"
    assert result.new_state is None and result.decision == "NONE"
    assert len(state.observations) == 1


@pytest.mark.parametrize(
    "payload,version",
    [
        ({}, 1),
        ({"history_complete": True, "observations": []}, 2),
        ({"history_complete": True, "observations": [{"event_id": "bad"}]}, 1),
    ],
)
def test_restore_failure_never_initializes_empty_state(payload, version):
    with pytest.raises(RuntimeError, match="checkpoint"):
        restore_checkpoint(GROUP, payload, 4, version)


def test_gap_delays_recovery_and_preserves_original_snapshot():
    handler = LinkFlapHandler(min_transitions=1)
    state = handler.initialize(context())
    for n, secs in enumerate([0, 20], start=1):
        state = handler.on_event(event(n, secs, "UP" if n == 1 else "DOWN"), state, context()).new_state
    gap = T0 + timedelta(seconds=100)
    result = handler.on_time(state, context(159, signal_active=True, timer_allowed=True, safe_since=gap))
    assert result.decision == "NONE" and result.next_check_at == T0 + timedelta(seconds=160)
    recovered = handler.on_time(state, context(160, signal_active=True, timer_allowed=True, safe_since=gap))
    assert recovered.decision == "RECOVER" and recovered.effective_at == T0 + timedelta(seconds=160)
    assert state.episode_boundary is None


def test_worker_gives_handler_an_isolated_event_snapshot(monkeypatch):
    from tests.test_worker_restart import TransactionalStoreFake, process
    from app.workers.correlation import CorrelationWorker

    item = event(1, 0, "UP")
    store = TransactionalStoreFake([item])
    original_method = LinkFlapHandler.on_event

    def evaluate_and_mutate_private_copy(self, incoming, state, ctx):
        result = original_method(self, incoming, state, ctx)
        incoming.fields["interface_state"] = "DOWN"
        incoming.source_metadata["private"] = {"changed": True}
        return result

    monkeypatch.setattr(LinkFlapHandler, "on_event", evaluate_and_mutate_private_copy)
    process(CorrelationWorker(store), item)
    assert item.fields["interface_state"] == "UP"
    assert "private" not in item.source_metadata
    assert store.checkpoints[GROUP].observations[0].interface_state == "UP"
