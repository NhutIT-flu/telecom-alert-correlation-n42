"""BGP history and runtime safety scenarios from B04/B05/B07/B19/B20/B24/B30."""

from dataclasses import replace
from datetime import timedelta
from uuid import UUID
import pytest
from app.handlers.bgp_peer_down import BgpPeerDownHandler
from app.models.bgp_rule import BgpState
from app.services.bgp_history import replay_bgp
from app.services.bgp_runtime import BgpRuntime, history_fact
from app.services.handler_contract import HistoryContext, HistoryRequest, validate_result
from app.services.rule_registry import RuleRegistry, RegistryError, default_registrations
from app.services.correlation_input import classify_bgp_input
from tests.test_bgp_peer_down_core import BASE, GROUP, context, event


def history(events, ctx, *, complete=True):
    return HistoryContext(
        HistoryRequest(BASE, ctx.source_cutoff, False),
        tuple(history_fact(e, GROUP) for e in events),
        completeness="complete" if complete else "incomplete",
    )


def waiting():
    h = BgpPeerDownHandler()
    return h.on_event(event(0), h.initialize(context()), context()).new_state


def diagnostic(target=1, *, verified=True, number=9):
    return event(15, number=number).model_copy(
        update={
            "event_type": "bgp_session_diagnostic",
            "fields": {
                "peer_ip": "192.0.2.10",
                "routing_instance": "VRF-A",
                "related_event_id": str(UUID(int=target)),
                "related_event_received_at": (BASE + timedelta(seconds=1)).isoformat(),
                "down_reason": "hold_timer_expired",
            },
            "source_metadata": {**event(15).source_metadata, "bgp_diagnostic_link_verified": verified},
        }
    )


def test_many_downs_replay_keeps_all_evidence_and_one_episode():
    ctx = context(40)
    events = [event(i / 100, number=i + 1) for i in range(600)]
    replay = replay_bgp(BgpPeerDownHandler(), BgpState(), ctx, history(events, ctx))
    assert replay.evaluation_status == "READY"
    assert replay.state.down_report_count == 600
    assert replay.state.qualified_episode_count == 1
    assert len(replay.facts) == 1 and len(replay.facts[0].evidence) == 600
    assert replay.facts[0].effective_at == BASE + timedelta(seconds=30)
    assert len(replay.state.observations) <= 256


def test_backlog_records_activate_before_recover():
    runtime = BgpRuntime(BgpPeerDownHandler())
    result = runtime.evaluate(waiting(), context(), event=event(31, "ESTABLISHED", 2), clock_verified=True)
    assert result.evaluation_status == "READY"
    assert [x.decision for x in result.facts] == ["ACTIVATE", "RECOVER"]
    assert [x.effective_at for x in result.facts] == [BASE + timedelta(seconds=x) for x in (30, 31)]
    assert result.state.phase == "ESTABLISHED"


@pytest.mark.parametrize("at", [29, 30])
def test_runtime_event_precedes_equal_timer(at):
    runtime = BgpRuntime(BgpPeerDownHandler())
    result = runtime.evaluate(waiting(), context(), event=event(at, "ESTABLISHED", 2), clock_verified=True)
    assert not result.facts and result.state.phase == "ESTABLISHED"


def test_late_established_invalidates_and_resolves_at_frontier():
    h = BgpPeerDownHandler()
    active = h.on_time(waiting(), context(30)).new_state
    runtime = BgpRuntime(h)
    late = event(20, "ESTABLISHED", 2)
    result = runtime.evaluate(
        active,
        context(50),
        event=late,
        clock_verified=True,
        load_history=lambda request: replace(history([event(0)], context(50)), requested_range=request),
    )
    assert result.evaluation_status == "READY" and result.correction
    assert [x.reason for x in result.facts] == [
        "ACTIVATION_EVIDENCE_INVALIDATED",
        "EVIDENCE_REVIEW_RESOLVED_ESTABLISHED",
    ]
    assert result.facts[-1].effective_at == BASE + timedelta(seconds=50)
    assert result.state.phase == "ESTABLISHED" and not result.review_required


def test_late_down_does_not_reactivate_after_recovery():
    ctx = context(60)
    h = BgpPeerDownHandler()
    original = h.on_time(waiting(), context(30)).new_state
    replay = replay_bgp(h, original, ctx, history([event(0), event(40, "ESTABLISHED", 3), event(20, number=2)], ctx))
    assert replay.evaluation_status == "READY"
    assert replay.state.phase == "ESTABLISHED"
    assert [f.decision for f in replay.facts] == ["ACTIVATE", "RECOVER"]
    assert len(replay.facts[0].evidence) == 2


def test_closed_history_never_generates_effects():
    ctx = context()
    result = replay_bgp(BgpPeerDownHandler(), waiting(), ctx, history([event(0)], ctx), closed=True)
    assert not result.facts and result.reason_code == "LATE_CONFLICT_CLOSED"


def test_history_incomplete_and_ambiguity_preserve_original():
    h = BgpPeerDownHandler()
    state = waiting()
    ctx = context()
    result = replay_bgp(h, state, ctx, history([event(0)], ctx, complete=False))
    assert result.evaluation_status == "INCOMPLETE" and result.state is None
    tied = history([event(0), event(0, "ESTABLISHED", 2)], ctx)
    assert replay_bgp(h, state, ctx, tied).reason_code == "HISTORY_ORDERING_AMBIGUOUS"
    assert state.phase == "WAITING"


def test_diagnostic_is_supporting_without_reset_or_count():
    h = BgpPeerDownHandler()
    state = waiting()
    result = h.on_event(diagnostic(), state, context())
    validate_result(h.metadata, result, state, context())
    assert result.new_state.down_report_count == 1
    assert result.new_state.deadline == state.deadline
    assert result.decision == "NONE"
    active = h.on_time(result.new_state, context(30))
    assert active.evidence_ids == (UUID(int=1), UUID(int=9))
    repeat = h.on_event(diagnostic(), active.new_state, context())
    assert repeat.reason_code == "DUPLICATE_DIAGNOSTIC"


def test_unverified_or_unlinked_diagnostic_does_not_create_group():
    ctx = context()
    assert (
        classify_bgp_input(
            diagnostic(verified=False), scope="live", source_cutoff=ctx.source_cutoff, time_verified=True
        ).kind
        == "NOT_APPLICABLE"
    )
    unlinked = diagnostic().model_copy(update={"fields": {"down_reason": "unknown"}})
    assert (
        classify_bgp_input(unlinked, scope="live", source_cutoff=ctx.source_cutoff, time_verified=True).reason_code
        == "UNLINKED_DIAGNOSTIC"
    )


def draft(**changes):
    row = dict(
        id=UUID(int=99),
        rule_key="bgp_peer_down",
        version="1",
        name="BGP",
        handler_key="bgp_peer_down",
        handler_revision="1",
        enabled=False,
        activated_at=None,
        alert_severity=3,
        definition={
            "subscribed_event_types": ["bgp_session_observation", "bgp_session_diagnostic"],
            "group_by": ["device_id", "routing_instance", "peer_ip"],
            "parameters": {"hold_down_seconds": 30},
            "recovery": {"mode": "observed_state", "state": "ESTABLISHED"},
        },
    )
    row.update(changes)
    return row


def gated_registrations():
    return tuple(
        replace(binding, activation_supported=False) if binding.handler_key == "bgp_peer_down" else binding
        for binding in default_registrations()
    )


def test_registry_retains_valid_draft_but_cannot_enable_before_gate():
    registry = RuleRegistry(gated_registrations())
    snapshot = registry.load([draft()], scope="live")
    assert not snapshot.rules and len(snapshot.drafts) == 1
    with pytest.raises(RegistryError, match="unpublished Major draft"):
        registry.load([draft(enabled=True, activated_at=BASE)], scope="live")
    assert registry.snapshot is snapshot


@pytest.mark.parametrize("changes", [{"alert_severity": 4}, {"definition": {}}, {"activated_at": BASE}])
def test_invalid_bgp_draft_rejected(changes):
    with pytest.raises(RegistryError):
        RuleRegistry(gated_registrations()).load([draft(**changes)], scope="live")


def test_default_registry_can_publish_valid_bgp_after_activation_gate():
    registry = RuleRegistry(default_registrations())
    snapshot = registry.load([draft()], scope="live")
    assert not snapshot.rules and len(snapshot.drafts) == 1
    published = registry.load([draft(enabled=True, activated_at=BASE)], scope="live")
    assert not published.drafts and len(published.rules) == 1
    assert published.rules[0].handler_key == "bgp_peer_down"
    assert published.rules[0].enabled


def test_default_registry_rejects_invalid_published_bgp():
    with pytest.raises(RegistryError):
        RuleRegistry(default_registrations()).load(
            [draft(enabled=True, activated_at=BASE, definition={})], scope="live"
        )


def test_default_registry_requires_explicit_lab_activation(monkeypatch):
    monkeypatch.delenv("N42_BGP_LAB_DEVICE_IDS", raising=False)
    registry = RuleRegistry(default_registrations())
    with pytest.raises(RegistryError, match="unpublished Major draft"):
        registry.load([draft(enabled=True, activated_at=BASE)], scope="live")


def test_late_requires_loader_and_full_coverage():
    runtime = BgpRuntime(BgpPeerDownHandler())
    result = runtime.evaluate(waiting(), context(), event=event(-1, number=2), clock_verified=True)
    assert result.reason_code == "HISTORY_LOADER_REQUIRED"
    assert result.state is None and not result.facts


def test_partial_loader_does_not_publish_intermediate_timer():
    h = BgpPeerDownHandler()
    runtime = BgpRuntime(h)
    state = waiting()
    # A malformed/truncated candidate must be rebuilt, never activated on its first anchor alone.
    state = state.model_copy(update={"down_report_count": 600})
    result = runtime.evaluate(
        state,
        context(),
        event=event(40, "ESTABLISHED", 2),
        clock_verified=True,
        load_history=lambda request: HistoryContext(request, reason_code="HISTORY_QUERY_TIMEOUT"),
    )
    assert result.evaluation_status == "INCOMPLETE"
    assert result.state is None and result.facts == ()


def test_inferred_time_requires_verified_proof():
    h = BgpPeerDownHandler()
    raw = event(0).model_copy(update={"time_status": "inferred"})
    runtime = BgpRuntime(h)
    assert (
        runtime.evaluate(h.initialize(context()), context(), event=raw, clock_verified=True).reason_code
        == "UNKNOWN_EVENT_TIME"
    )
    proof = {
        "source_timestamp": "Dec 3 00:00:00",
        "context_reference": "lab-clock-v1",
        "resolved_event_time": BASE.isoformat(),
        "context_verified": True,
        "unique_utc": True,
        "clock_check_passed": True,
        "added_components": ["year", "timezone"],
    }
    verified = raw.model_copy(update={"source_metadata": {**raw.source_metadata, "time_inference": proof}})
    result = runtime.evaluate(h.initialize(context()), context(), event=verified, clock_verified=True)
    assert result.evaluation_status == "READY" and result.state.phase == "WAITING"
    assert (
        runtime.evaluate(h.initialize(context()), context(), event=verified, clock_verified=False).reason_code
        == "UNKNOWN_EVENT_TIME"
    )


def test_diagnostic_after_recovery_does_not_reactivate():
    h = BgpPeerDownHandler()
    active = h.on_time(waiting(), context(30)).new_state
    recovered = h.on_event(event(40, "ESTABLISHED", 2), active, context()).new_state
    result = h.on_event(diagnostic(number=8), recovered, context())
    assert result.decision == "NONE" and result.evidence_ids == (UUID(int=8),)
    assert result.new_state.phase == "ESTABLISHED"
    assert result.new_state.qualified_episode_count == 1


def test_history_budget_has_no_partial_effects():
    ctx = context()
    one = history_fact(event(0), GROUP)
    large = HistoryContext(HistoryRequest(BASE, ctx.source_cutoff, False), (one,) * 20001, completeness="complete")
    result = replay_bgp(BgpPeerDownHandler(), waiting(), ctx, large)
    assert result.reason_code == "HISTORY_OBSERVATION_LIMIT" and not result.facts


def test_replay_diagnostic_only_links_current_episode():
    ctx = context(100)
    events = [event(0), event(40, "ESTABLISHED", 2), event(50, number=3), diagnostic()]
    result = replay_bgp(BgpPeerDownHandler(), BgpState(), ctx, history(events, ctx))
    assert result.evaluation_status == "READY"
    assert result.state.qualified_episode_count == 2
    assert result.state.down_report_count == 1
    # Reason15 belongs to the first episode, not to the candidate at50.
    assert len(result.facts[0].evidence) == 2
    assert len(result.facts[-1].evidence) == 1


def test_checkpoint_restore_preserves_locators_and_counters():
    h = BgpPeerDownHandler()
    state = h.on_event(diagnostic(), waiting(), context()).new_state
    restored = BgpState.model_validate_json(state.model_dump_json())
    assert restored == state
    result = h.on_time(restored, context(30))
    assert result.evidence_ids == (UUID(int=1), UUID(int=9))


def test_complete_coverage_does_not_require_established_baseline():
    ctx = context(100)
    replay = replay_bgp(BgpPeerDownHandler(), BgpState(), ctx, history([event(10)], ctx))
    assert replay.evaluation_status == "READY"
    assert replay.facts[0].effective_at == BASE + timedelta(seconds=40)


def test_bgp_history_is_fact_scoped_not_one_day_horizon():
    policy = BgpPeerDownHandler().metadata.history_policy
    assert policy.live_fact_history and policy.horizon_seconds is None
    assert policy.max_observations == 20000 and policy.query_timeout_seconds == 2


def test_timer_with_missing_safe_start_does_not_activate():
    h = BgpPeerDownHandler()
    result = h.on_time(waiting(), replace(context(), safe_since=None))
    assert result.decision == "NONE"


def test_bounded_sql_history_reader_uses_applied_prefix():
    from types import SimpleNamespace
    from app.services.bgp_history import load_bgp_history

    class Cursor:
        connection = SimpleNamespace(get_transaction_status=lambda: 0)

        def __init__(self):
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append((query, params))

        def fetchone(self):
            return ("0",)

        def fetchall(self):
            e = event(0)
            metadata = {**e.source_metadata, "normalization_schema_version": 1, "parser_revision": "test"}
            return [
                (
                    e.event_id,
                    e.event_type,
                    e.event_time,
                    e.time_status,
                    e.received_at,
                    e.fields,
                    metadata,
                    {"rule_dispositions": [{"rule_id": str(UUID(int=99)), "kind": "APPLY"}]},
                )
            ]

    cursor = Cursor()
    request = HistoryRequest(BASE, context().source_cutoff, False)
    decision = SimpleNamespace(timer_allowed=True, safe_since=BASE, source_cutoff=context().source_cutoff)
    result = load_bgp_history(cursor, SimpleNamespace(rule_id=UUID(int=99)), GROUP, request, decision, True)
    assert result.completeness == "complete" and len(result.observations) == 1
    select = next(query for query, params in cursor.calls if "FROM events" in query)
    assert "correlation_status='processed'" in select and "LIMIT 20001" in select
    assert cursor.calls[-1][1] == ("0",)


def test_sql_history_timeout_never_returns_partial_rows():
    from types import SimpleNamespace
    from app.services.bgp_history import load_bgp_history

    class Timeout(Exception):
        pgcode = "57014"

    class Cursor:
        connection = SimpleNamespace(get_transaction_status=lambda: 0)

        def __init__(self):
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append(query)
            if "FROM events" in query:
                raise Timeout()

        def fetchone(self):
            return ("0",)

    cursor = Cursor()
    request = HistoryRequest(BASE, context().source_cutoff, False)
    decision = SimpleNamespace(timer_allowed=True, safe_since=BASE, source_cutoff=context().source_cutoff)
    result = load_bgp_history(cursor, SimpleNamespace(rule_id=UUID(int=99)), GROUP, request, decision, True)
    assert result.completeness == "incomplete" and result.reason_code == "HISTORY_QUERY_TIMEOUT"
    assert "ROLLBACK TO SAVEPOINT bgp_history_read" in cursor.calls
    assert result.observations == ()
