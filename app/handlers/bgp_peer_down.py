"""Pure BGP hold-down evaluator; publication awaits Cisco integration gates."""

from dataclasses import dataclass
from datetime import timedelta
from ipaddress import ip_address
from pydantic import TypeAdapter
from app.models.bgp_rule import BgpDefinition, BgpParameters, BgpState, Locator, BgpObservation
from app.services.handler_contract import (
    HandlerMetadata,
    HistoryPolicy,
    HistoryRequest,
    PruneResult,
    EvictionDecision,
    RuleResult,
    SafeHandlerDefaults,
    GroupIdentity,
)


@dataclass(frozen=True)
class BgpPeerDownHandler(SafeHandlerDefaults[BgpState]):
    hold_down_seconds: int = 30

    def __post_init__(self):
        BgpParameters(hold_down_seconds=self.hold_down_seconds)

    @property
    def metadata(self):
        return HandlerMetadata(
            handler_key="bgp_peer_down",
            handler_revision="1",
            supported_event_types=("bgp_session_observation", "bgp_session_diagnostic"),
            required_fields=("device_id", "event_time"),
            required_group_fields=("device_id", "routing_instance", "peer_ip"),
            parameter_schema=BgpDefinition,
            state_schema=TypeAdapter(BgpState),
            state_schema_version=1,
            supported_outcomes=("bgp_down_persistent", "bgp_session_established"),
            history_policy=HistoryPolicy(None, None, live_fact_history=True),
            state_validator=self._validate_state,
            result_validator=self._validate_result,
        )

    def _validate_state(self, state, context):
        if not isinstance(state, BgpState) or not isinstance(context.group_key, GroupIdentity):
            raise ValueError("BGP requires typed state and generic group identity")
        if context.group_key.handler_revision != "1":
            raise ValueError("unsupported BGP revision")

    def _validate_result(self, result, original, context):
        known = {x.locator.event_id for x in original.observations + result.new_state.observations}
        known.update(x.event_id for x in original.supporting_reasons + result.new_state.supporting_reasons)
        known.update(x.event_id for x in (context.history.observations if context.history else ()))
        known.update(
            x.event_id
            for x in (
                original.start_locator,
                original.last_locator,
                result.new_state.start_locator,
                result.new_state.last_locator,
            )
            if x
        )
        if not set(result.evidence_ids) <= known:
            raise ValueError("unknown BGP evidence")

    def initialize(self, context):
        state = BgpState(coverage_epoch=context.coverage_epoch)
        self._validate_state(state, context)
        return state

    @staticmethod
    def _incomplete(reason):
        return RuleResult(new_state=None, evaluation_status="INCOMPLETE", reason_code=reason)

    def _history(self, state, context, at, reason):
        start = min(t for t in (at, state.started_at, state.last_time, state.history_anchor) if t is not None)
        return RuleResult(
            new_state=None,
            evaluation_status="NEEDS_HISTORY",
            reason_code=reason,
            history_request=HistoryRequest(start, context.source_cutoff, False),
        )

    def _diagnostic(self, event, state, context):
        fields = event.fields
        if "session_state" in fields:
            return self._incomplete("DIAGNOSTIC_MUST_NOT_OBSERVE_STATE")
        target_id = fields.get("related_event_id")
        target_time = fields.get("related_event_received_at")
        if target_id is None and target_time is None:
            return RuleResult(new_state=state, next_check_at=state.deadline, reason_code="UNLINKED_DIAGNOSTIC")
        from uuid import UUID
        from datetime import datetime

        try:
            target = Locator(
                event_id=UUID(str(target_id)),
                received_at=datetime.fromisoformat(target_time) if isinstance(target_time, str) else target_time,
            )
        except (ValueError, TypeError):
            return self._incomplete("INVALID_DIAGNOSTIC_LINK")
        if event.source_metadata.get("bgp_diagnostic_link_verified") is not True:
            return self._incomplete("DIAGNOSTIC_LINK_UNVERIFIED")
        known = {item.locator for item in state.observations}
        if context.history and context.history.completeness == "complete":
            known.update(Locator(event_id=x.event_id, received_at=x.received_at) for x in context.history.observations)
        target_times = {x.locator: x.event_time for x in state.observations}
        if context.history:
            target_times.update(
                (Locator(event_id=x.event_id, received_at=x.received_at), x.event_time)
                for x in context.history.observations
                if dict(x.fields).get("event_type", "bgp_session_observation") == "bgp_session_observation"
            )
        if target not in known:
            return self._history(state, context, event.event_time, "DIAGNOSTIC_TARGET_HISTORY_REQUIRED")
        earlier_episode = state.started_at is None or target_times.get(target, event.event_time) < state.started_at
        if earlier_episode:
            if not context.history or context.history.completeness != "complete":
                return self._history(state, context, event.event_time, "DIAGNOSTIC_TARGET_HISTORY_REQUIRED")
            from app.services.bgp_history import replay_bgp

            replay = replay_bgp(self, BgpState(), context, context.history)
            if replay.evaluation_status != "READY":
                return self._incomplete(replay.reason_code)
            qualified = {ref for fact in replay.facts if fact.decision == "ACTIVATE" for ref in fact.evidence}
            if target not in qualified:
                return RuleResult(
                    new_state=state, next_check_at=state.deadline, reason_code="DIAGNOSTIC_OUTSIDE_EPISODE"
                )
        locator = Locator(event_id=event.event_id, received_at=event.received_at)
        if locator in state.supporting_reasons:
            return RuleResult(new_state=state, next_check_at=state.deadline, reason_code="DUPLICATE_DIAGNOSTIC")
        if len(state.observations) + len(state.supporting_reasons) >= 512:
            state = self.prune(state, context).new_state
        new = BgpState(**{**state.model_dump(), "supporting_reasons": state.supporting_reasons + (locator,)})
        # NONE enriches a recovered alert without reactivating it; committer owns target checks.
        evidence = (
            (event.event_id,)
            if state.activation_effective_at is not None
            and (earlier_episode or state.phase in ("ACTIVE", "ESTABLISHED"))
            else ()
        )
        return RuleResult(
            new_state=new,
            next_check_at=new.deadline,
            evidence_ids=evidence,
            reason_code="SUPPORTING_REASON",
            effective_at=event.event_time if evidence else None,
        )

    def _coverage(self, state, context):
        if state.phase == "WAITING" and (
            state.coverage_epoch != context.coverage_epoch
            or (context.safe_since is not None and state.started_at < context.safe_since)
        ):
            return BgpState(
                **{
                    **state.model_dump(),
                    "phase": "UNCERTAIN",
                    "deadline": None,
                    "coverage_epoch": context.coverage_epoch,
                    "reason": "GAP_REQUIRES_NEW_DOWN",
                }
            )
        return state

    def on_event(self, event, state, context):
        self._validate_state(state, context)
        if event.event_type not in self.metadata.supported_event_types:
            return self._incomplete("UNSUPPORTED_EVENT_TYPE")
        if event.event_type == "bgp_session_diagnostic" and not any(
            key in event.fields for key in ("related_event_id", "related_event_received_at")
        ):
            return self._diagnostic(event, state, context)
        fields = event.fields
        instance = fields.get("routing_instance")
        try:
            peer = fields["peer_ip"]
            if not isinstance(peer, str) or str(ip_address(peer)) != peer:
                raise ValueError("noncanonical peer")
        except (KeyError, ValueError):
            return self._incomplete("INVALID_PEER")
        from app.services.correlation_input import bgp_peer_identity_supported

        if not bgp_peer_identity_supported(peer):
            return self._incomplete("INSUFFICIENT_SESSION_IDENTITY")
        expected = dict(context.group_key.values)
        actual = {"device_id": str(event.device_id), "routing_instance": instance, "peer_ip": peer}
        if (
            event.device_id is None
            or not isinstance(instance, str)
            or not instance.strip()
            or len(instance) > 255
            or actual != expected
            or event.correlation_scope != context.group_key.correlation_scope
        ):
            return self._incomplete("INVALID_GROUP")
        if event.event_type == "bgp_session_diagnostic":
            return self._diagnostic(event, state, context)
        status = fields.get("session_state")
        if status not in ("DOWN", "ESTABLISHED") or event.event_time is None:
            return self._incomplete("INVALID_OBSERVATION")
        from app.services.correlation_input import has_source_time_evidence

        # The dispatcher verifies source clock; inferred values additionally carry proof.
        if not has_source_time_evidence(event, clock_verified=True) or event.event_time > context.source_cutoff:
            return self._incomplete("TIME_NOT_VERIFIED_OR_FINALIZED")
        locator = Locator(event_id=event.event_id, received_at=event.received_at)
        if locator in {item.locator for item in state.observations}:
            return RuleResult(new_state=state, next_check_at=state.deadline, reason_code="DUPLICATE")
        if state.evidence_review_required and status == "ESTABLISHED":
            return self._history(state, context, event.event_time, "EVIDENCE_REVIEW_REBUILD_REQUIRED")
        if (state.last_time is not None and event.event_time <= state.last_time) or (
            state.activation_effective_at is not None and event.event_time <= state.activation_effective_at
        ):
            return self._history(state, context, event.event_time, "HISTORY_OR_ORDERING_REQUIRED")
        state = self._coverage(state, context)
        if state.phase == "WAITING" and event.event_time > state.deadline:
            return self._incomplete("PROCESS_DEADLINE_BEFORE_EVENT")
        if (
            context.activation_floor is not None
            and event.event_time <= context.activation_floor
            and state.phase != "ACTIVE"
        ):
            return RuleResult(new_state=state, reason_code="BEFORE_REVISION_ACTIVATION", next_check_at=state.deadline)
        if len(state.observations) + len(state.supporting_reasons) >= 512:
            return self._history(state, context, event.event_time, "CHECKPOINT_HISTORY_REQUIRED")
        observation = BgpObservation(locator=locator, event_time=event.event_time, session_state=status)
        values = {
            **state.model_dump(),
            "last_locator": locator,
            "last_time": event.event_time,
            "last_state": status,
            "observations": state.observations + (observation,),
        }
        if status == "ESTABLISHED":
            active = state.phase == "ACTIVE"
            values.update(phase="ESTABLISHED", deadline=None)
            return RuleResult(
                new_state=BgpState(**values),
                decision="RECOVER" if active else "NONE",
                reason_code="BGP_SESSION_ESTABLISHED" if active else "NO_CHANGE",
                evidence_ids=(event.event_id,) if active else (),
                effective_at=event.event_time if active else None,
                outcome="bgp_session_established" if active else None,
            )
        if state.phase in ("UNKNOWN", "ESTABLISHED", "UNCERTAIN"):
            if context.safe_since is None or event.event_time < context.safe_since:
                return self._incomplete("SAFE_OBSERVATION_START_REQUIRED")
            values.update(
                phase="WAITING",
                history_required=False,
                history_anchor=state.history_anchor if state.qualified_episode_count else event.event_time,
                observations=(observation,),
                supporting_reasons=(),
                started_at=event.event_time,
                start_locator=locator,
                deadline=event.event_time + timedelta(seconds=self.hold_down_seconds),
                coverage_epoch=context.coverage_epoch,
                down_report_count=1,
                reason=None,
            )
        else:
            values["down_report_count"] += 1
        new = BgpState(**values)
        active = new.phase == "ACTIVE"
        return RuleResult(
            new_state=new,
            next_check_at=new.deadline,
            decision="ACTIVATE" if active else "NONE",
            reason_code="BGP_DOWN_EXTENDED" if active else "BGP_DOWN_PENDING",
            evidence_ids=(event.event_id,) if active else (),
            effective_at=event.event_time if active else None,
            outcome="bgp_down_persistent" if active else None,
        )

    def on_time(self, state, context):
        self._validate_state(state, context)
        state = self._coverage(state, context)
        if state.phase != "WAITING":
            return RuleResult(new_state=state, reason_code=state.reason or "NO_CANDIDATE")
        if not context.timer_allowed or context.safe_since is None or state.deadline > context.source_cutoff:
            return RuleResult(new_state=state, next_check_at=state.deadline, reason_code="NOT_SAFE_OR_DUE")
        observations = tuple(
            x
            for x in state.observations
            if x.session_state == "DOWN" and state.started_at <= x.event_time <= state.deadline
        )
        if state.history_required or len(observations) != state.down_report_count:
            return self._history(state, context, state.started_at, "CANDIDATE_EVIDENCE_HISTORY_REQUIRED")
        new = BgpState(
            **{
                **state.model_dump(),
                "phase": "ACTIVE",
                "deadline": None,
                "activation_effective_at": state.deadline,
                "qualified_episode_count": state.qualified_episode_count + 1,
                "evidence_review_required": False,
            }
        )
        return RuleResult(
            new_state=new,
            decision="ACTIVATE",
            effective_at=state.deadline,
            reason_code="BGP_DOWN_PERSISTENT",
            evidence_ids=tuple(x.locator.event_id for x in observations)
            + tuple(x.event_id for x in state.supporting_reasons),
            outcome="bgp_down_persistent",
        )

    def prune(self, state, context):
        self._validate_state(state, context)
        observations = state.observations[-255:]
        if state.start_locator is not None and state.started_at is not None:
            if state.start_locator not in {item.locator for item in observations}:
                observations = (
                    BgpObservation(locator=state.start_locator, event_time=state.started_at, session_state="DOWN"),
                ) + observations
        room = max(0, 256 - len(observations))
        reasons = state.supporting_reasons[-room:] if room else ()
        removed = len(state.observations) + len(state.supporting_reasons) - len(observations) - len(reasons)
        new = BgpState(
            **{
                **state.model_dump(),
                "observations": observations,
                "supporting_reasons": reasons,
                "history_required": state.history_required or removed > 0,
            }
        )
        return PruneResult(new_state=new, removed_items=max(0, removed), reason_code="BOUNDED_REFS_WITH_HISTORY")

    def can_evict(self, state, context):
        self._validate_state(state, context)
        if context.signal_active or state.phase in ("WAITING", "ACTIVE") or state.deadline is not None:
            return EvictionDecision(False, "LIVE_BGP_EPISODE")
        if state.evidence_review_required:
            return EvictionDecision(False, "EVIDENCE_REVIEW_REQUIRED")
        # No timestamp horizon is imposed on BGP live facts. Durable anchors stay
        # in the checkpoint; the store must approve idle/work/lifecycle guards.
        return EvictionDecision(True, "ALGORITHM_COLD_CHECK_DURABLE_GUARDS")
