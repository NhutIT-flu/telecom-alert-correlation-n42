"""Acceptance gaps found while comparing BGP004 with its implementation."""

from datetime import timedelta
from uuid import UUID
from app.handlers.bgp_peer_down import BgpPeerDownHandler
from app.models.bgp_rule import BgpState
from app.services.bgp_history import replay_bgp
from tests.test_bgp_peer_down_core import BASE, context, event
from tests.test_bgp_history_runtime import history, diagnostic, waiting


def test_shifted_activation_keeps_positive_facts_and_valid_evidence():
    handler = BgpPeerDownHandler()
    candidate = handler.on_event(event(10), handler.initialize(context()), context()).new_state
    original = handler.on_time(candidate, context(40)).new_state
    replay = replay_bgp(handler, original, context(60), history([event(10), event(5, number=2)], context(60)))
    assert replay.evaluation_status == "READY"
    activations = [fact for fact in replay.facts if fact.decision == "ACTIVATE" and fact.role == "trigger"]
    assert len(activations) == 1
    assert activations[0].effective_at == BASE + timedelta(seconds=35)
    assert {ref.event_id for ref in activations[0].evidence} == {UUID(int=1), UUID(int=2)}
    assert replay.state.phase == "ACTIVE" and not replay.review_required


def test_invalidated_activation_preserves_new_candidate_and_deadline():
    handler = BgpPeerDownHandler()
    original = handler.on_time(waiting(), context(30)).new_state
    events = [event(0), event(20, "ESTABLISHED", 2), event(50, number=3)]
    replay = replay_bgp(handler, original, context(60), history(events, context(60)))
    assert replay.evaluation_status == "READY" and replay.review_required
    assert replay.state.phase == "WAITING"
    assert replay.state.deadline == BASE + timedelta(seconds=80)
    assert replay.state.started_at == BASE + timedelta(seconds=50)
    assert all(f.decision != "RECOVER" for f in replay.facts)


def test_prune_releases_refs_but_preserves_candidate_and_requests_history():
    handler = BgpPeerDownHandler()
    state = waiting()
    for n in range(2, 400):
        state = handler.on_event(event(n / 100, number=n), state, context()).new_state
    pruned = handler.prune(state, context()).new_state
    assert len(pruned.observations) <= 256
    assert pruned.deadline == state.deadline and pruned.down_report_count == state.down_report_count
    assert handler.on_time(pruned, context()).evaluation_status == "NEEDS_HISTORY"


def test_diagnostic_cache_limit_does_not_permanently_block_progress():
    handler = BgpPeerDownHandler()
    state = handler.on_time(waiting(), context(30)).new_state
    for n in range(2, 515):
        result = handler.on_event(diagnostic(number=n), state, context())
        assert result.evaluation_status == "READY"
        state = result.new_state
    assert len(state.observations) + len(state.supporting_reasons) <= 512
    assert state.down_report_count == 1 and state.qualified_episode_count == 1


def test_revision1_rejects_link_local_and_scoped_peers_without_extra_identity():
    from app.services.correlation_input import classify_bgp_input

    link_local_v4 = f"{169}.254.{1}.{2}"
    mapped_link_local_v4 = f"::ffff:{link_local_v4}"
    for peer in ("fe80::1", "fe80::1%eth0", link_local_v4, mapped_link_local_v4):
        incoming = event(0).model_copy(
            update={"fields": {"peer_ip": peer, "routing_instance": "VRF-A", "session_state": "DOWN"}}
        )
        result = classify_bgp_input(incoming, scope="live", source_cutoff=context().source_cutoff, time_verified=True)
        assert result.kind == "INVALID_FOR_RULE" and result.reason_code == "INSUFFICIENT_SESSION_IDENTITY"


def test_ipv6_identity_is_valid_but_never_mixed_across_groups():
    from app.services.correlation_input import classify_bgp_input

    incoming = event(0).model_copy(
        update={"fields": {"peer_ip": "2001:db8::1", "routing_instance": "VRF-A", "session_state": "DOWN"}}
    )
    assert (
        classify_bgp_input(incoming, scope="live", source_cutoff=context().source_cutoff, time_verified=True).kind
        == "APPLY"
    )
    result = BgpPeerDownHandler().on_event(incoming, BgpState(), context())
    assert result.evaluation_status == "INCOMPLETE" and result.reason_code == "INVALID_GROUP"


def test_all_down_reasons_keep_hold_and_major_rule_decision():
    handler = BgpPeerDownHandler()
    for reason in ("administrative_shutdown", "user_reset", "hold_timer_expired", "unknown"):
        incoming = event(0)
        incoming = incoming.model_copy(
            update={"fields": dict(incoming.fields, down_reason=reason, reason_raw="original text")}
        )
        state = handler.on_event(incoming, handler.initialize(context()), context()).new_state
        result = handler.on_time(state, context(30))
        assert result.decision == "ACTIVATE" and result.effective_at == BASE + timedelta(seconds=30)
        assert incoming.fields["reason_raw"] == "original text"


def test_restore_rejects_bad_schema_and_generation():
    import json
    import pytest
    from app.store.bgp_batch import restore_bgp_checkpoint

    state = waiting()
    with pytest.raises(ValueError, match="schema"):
        restore_bgp_checkpoint((2, json.loads(state.model_dump_json()), state.version))
    with pytest.raises(ValueError, match="generation"):
        restore_bgp_checkpoint((1, json.loads(state.model_dump_json()), state.version + 1))


def test_complete_reconstructed_gap_retains_original_deadline():
    handler = BgpPeerDownHandler()
    ctx = context(40, coverage_epoch=2)
    replay = replay_bgp(handler, waiting(), ctx, history([event(0)], ctx))
    assert replay.evaluation_status == "READY"
    assert replay.state.phase == "ACTIVE"
    assert replay.state.activation_effective_at == BASE + timedelta(seconds=30)


def test_gap_never_recovers_active_alert_from_down_or_silence():
    from dataclasses import replace

    handler = BgpPeerDownHandler()
    active = handler.on_time(waiting(), context(30)).new_state
    ctx = replace(context(60), coverage_epoch=2, safe_since=BASE + timedelta(seconds=50))
    assert handler.on_time(active, ctx).decision == "NONE"
    observed = handler.on_event(event(55, number=2), active, ctx)
    assert observed.new_state.phase == "ACTIVE" and observed.decision != "RECOVER"


def test_prune_preserves_active_and_recovered_episode_counters():
    handler = BgpPeerDownHandler()
    candidate = waiting()
    for number in range(2, 400):
        candidate = handler.on_event(event(number / 100, number=number), candidate, context()).new_state
    active = handler.on_time(candidate, context(30)).new_state
    recovered = handler.on_event(event(40, "ESTABLISHED", 400), active, context(50)).new_state
    for state in (active, recovered):
        pruned = handler.prune(state, context(60)).new_state
        assert len(pruned.observations) + len(pruned.supporting_reasons) <= 256
        assert pruned.phase == state.phase
        assert pruned.start_locator == state.start_locator
        assert pruned.qualified_episode_count == 1 and pruned.down_report_count == 399
        assert pruned.history_required
