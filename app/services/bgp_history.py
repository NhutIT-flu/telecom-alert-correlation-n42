"""Bounded BGP history replay. All effects remain facts until an atomic commit."""

from dataclasses import dataclass
from datetime import timedelta
from app.models.bgp_rule import BgpState, BgpObservation, Locator


@dataclass(frozen=True)
class BgpFact:
    decision: str
    effective_at: object
    evidence: tuple[Locator, ...]
    role: str
    reason: str
    outcome: str | None = None


@dataclass(frozen=True)
class BgpReplay:
    evaluation_status: str
    state: BgpState | None = None
    facts: tuple[BgpFact, ...] = ()
    reason_code: str = "HISTORY_REPLAYED"
    review_required: bool = False


def replay_bgp(handler, original, context, history, *, closed=False):
    """Rebuild a certified prefix, never pending rows or a truncated history page.

    The loader must return exactly the already-applied work prefix plus the current
    event and certify coverage from the requested anchor through the frontier.
    No fixed timestamp horizon may discard an event affecting a live episode.
    """

    def incomplete(reason):
        return BgpReplay("INCOMPLETE", reason_code=reason)

    if closed:
        return BgpReplay("READY", original, reason_code="LATE_CONFLICT_CLOSED")
    if history.completeness != "complete":
        return incomplete(history.reason_code)
    if (
        not context.timer_allowed
        or context.safe_since is None
        or history.requested_range.end < context.source_cutoff
        or history.requested_range.start < context.safe_since
    ):
        return incomplete("HISTORY_COVERAGE_UNPROVEN")
    if original.activation_effective_at is not None and original.activation_effective_at < context.safe_since:
        return incomplete("ACTIVE_HISTORY_CROSSES_UNPROVEN_GAP")
    rows = ((history.baseline,) if history.baseline else ()) + history.observations
    if len(rows) > 20_000:
        return incomplete("HISTORY_OBSERVATION_LIMIT")
    unique = {}
    for row in rows:
        if row.group_key != context.group_key or row.event_time > context.source_cutoff:
            return incomplete("HISTORY_GROUP_OR_FRONTIER_INVALID")
        key = (row.event_id, row.received_at)
        if key in unique and unique[key] != row:
            return incomplete("HISTORY_LOCATOR_CONFLICT")
        unique[key] = row
    rows = sorted(unique.values(), key=lambda row: row.event_time)
    if not rows:
        return incomplete("HISTORY_ANCHOR_MISSING")
    # Coverage before safe_since is not certified. A DOWN there cannot seed a candidate.
    rows = [row for row in rows if row.event_time >= context.safe_since]
    by_time = {}
    for row in rows:
        fields = dict(row.fields)
        if fields.get("event_type", "bgp_session_observation") == "bgp_session_diagnostic":
            continue
        status = fields.get("session_state")
        if status not in ("DOWN", "ESTABLISHED"):
            return incomplete("HISTORY_INPUT_UNPROVEN")
        by_time.setdefault(row.event_time, set()).add(status)
    if any(len(states) != 1 for states in by_time.values()):
        return incomplete("HISTORY_ORDERING_AMBIGUOUS")
    state = BgpState(version=original.version, coverage_epoch=context.coverage_epoch)
    facts, episode, reasons, seen, cache = [], [], [], set(), []
    deadline = None
    activation = None
    episodes = 0
    episode_published = False
    qualified_targets = set()

    def activate():
        nonlocal state, activation, episodes, deadline, episode_published
        episode_published = True
        qualified_targets.update((str(x.event_id), x.received_at.isoformat()) for x in episode)
        activation = deadline
        episodes += 1
        facts.append(
            BgpFact(
                "ACTIVATE", deadline, tuple(episode + reasons), "trigger", "BGP_DOWN_PERSISTENT", "bgp_down_persistent"
            )
        )
        state = state.model_copy(update={"phase": "ACTIVE"})
        deadline = None

    for row in rows:
        fields = dict(row.fields)
        stamp = row.event_time
        if deadline is not None and deadline < stamp:
            activate()
        locator = Locator(event_id=row.event_id, received_at=row.received_at)
        if fields.get("event_type", "bgp_session_observation") == "bgp_session_diagnostic":
            target = (str(fields.get("related_event_id")), str(fields.get("related_event_received_at")))
            episode_targets = {(str(x.event_id), x.received_at.isoformat()) for x in episode}
            if fields.get("link_verified") is not True:
                continue
            if target not in episode_targets:
                if target in qualified_targets:
                    facts.append(BgpFact("NONE", stamp, (locator,), "supporting_reason", "SUPPORTING_REASON"))
                continue
            reasons.append(locator)
            if episode_published:
                facts.append(BgpFact("NONE", stamp, (locator,), "supporting_reason", "SUPPORTING_REASON"))
            continue
        status = fields["session_state"]
        if context.activation_floor is not None and stamp <= context.activation_floor:
            continue
        seen.add((str(row.event_id), row.received_at.isoformat()))
        observation = BgpObservation(locator=locator, event_time=stamp, session_state=status)
        cache.append(observation)
        if status == "DOWN":
            if state.phase in ("UNKNOWN", "ESTABLISHED"):
                episode, reasons = [], []
                episode_published = False
                deadline = stamp + timedelta(seconds=handler.hold_down_seconds)
                state = state.model_copy(
                    update={
                        "phase": "WAITING",
                        "started_at": stamp,
                        "start_locator": locator,
                        "down_report_count": 0,
                        "history_anchor": state.history_anchor if episodes else stamp,
                    }
                )
            episode.append(locator)
            state = state.model_copy(update={"down_report_count": state.down_report_count + 1})
            if state.phase == "ACTIVE":
                facts.append(
                    BgpFact(
                        "ACTIVATE", stamp, (locator,), "supporting_down", "BGP_DOWN_EXTENDED", "bgp_down_persistent"
                    )
                )
        else:
            if state.phase == "ACTIVE":
                facts.append(
                    BgpFact(
                        "RECOVER", stamp, (locator,), "recovery", "BGP_SESSION_ESTABLISHED", "bgp_session_established"
                    )
                )
            deadline = None
            state = state.model_copy(update={"phase": "ESTABLISHED"})
        state = state.model_copy(update={"last_time": stamp, "last_locator": locator, "last_state": status})
    if deadline is not None and deadline <= context.source_cutoff:
        activate()
    review = False
    # An invalidated published activation remains auditable; recovery cannot precede it.
    if original.activation_effective_at is not None:
        activation_facts = [fact for fact in facts if fact.decision == "ACTIVATE"]
        proven = any(
            f.role == "trigger" and f.effective_at == original.activation_effective_at for f in activation_facts
        )
        if not proven:
            facts.insert(0, BgpFact("NONE", context.source_cutoff, (), "audit", "ACTIVATION_EVIDENCE_INVALIDATED"))
            positive = any(
                f.decision == "ACTIVATE"
                and f.role == "trigger"
                and (
                    f.effective_at >= original.activation_effective_at
                    or (state.phase == "ACTIVE" and f.effective_at == activation)
                )
                for f in facts
            )
            if not positive:
                review = True
                if (
                    state.last_state == "ESTABLISHED"
                    and state.phase == "ESTABLISHED"
                    and context.source_cutoff >= original.activation_effective_at
                ):
                    facts.append(
                        BgpFact(
                            "RECOVER",
                            context.source_cutoff,
                            (state.last_locator,),
                            "recovery",
                            "EVIDENCE_REVIEW_RESOLVED_ESTABLISHED",
                            "bgp_session_established",
                        )
                    )
                    review = False
                # Observed WAITING/ESTABLISHED and DB active/review are separate dimensions.
                # Preserve a fresh candidate so it can qualify later at its own deadline.
    state = BgpState(
        **{
            **state.model_dump(),
            "deadline": deadline,
            "observations": tuple(cache[-256:]),
            "supporting_reasons": tuple(reasons[-256:]),
            "activation_effective_at": (
                original.activation_effective_at if review else activation or original.activation_effective_at
            ),
            "qualified_episode_count": episodes,
            "evidence_review_required": review,
            "history_required": len(cache) > 256 or len(reasons) > 256,
        }
    )
    return BgpReplay("READY", state, tuple(facts), review_required=review)


def load_bgp_history(cursor, rule, group, request, decision, clock_verified):
    """Read the applied BGP prefix from the existing transaction, bounded by rows/time.

    Pending rows are excluded. The caller adds only its exact current event.
    Caller coverage and durable guards must already be locked by the batch adapter.
    """
    from uuid import UUID
    from app.models.normalized_event import NormalizedEvent
    from app.services.correlation_input import classify_bgp_input
    from app.services.handler_contract import HistoryContext

    def incomplete(reason):
        return HistoryContext(request, reason_code=reason)

    if (
        not decision.timer_allowed
        or not clock_verified
        or decision.safe_since is None
        or request.end > decision.source_cutoff
        or request.start < decision.safe_since
    ):
        return incomplete("HISTORY_COVERAGE_UNPROVEN")
    values = dict(group.values)
    cursor.execute("SHOW statement_timeout")
    previous_timeout = cursor.fetchone()[0]
    cursor.execute("SAVEPOINT bgp_history_read")
    try:
        cursor.execute("SELECT set_config('statement_timeout', %s, true)", ("2s",))
        cursor.execute(
            """SELECT id,event_type,event_time,time_status,received_at,attributes,source_metadata,
                      correlation_details
               FROM events WHERE correlation_scope=%s AND device_id=%s
                 AND attributes->>'routing_instance'=%s AND attributes->>'peer_ip'=%s
                 AND event_type IN ('bgp_session_observation','bgp_session_diagnostic')
                 AND normalization_status IN ('success','partial') AND correlation_status='processed'
                 AND event_time BETWEEN %s AND %s
               ORDER BY event_time,received_at,id LIMIT 20001""",
            (
                group.correlation_scope,
                values["device_id"],
                values["routing_instance"],
                values["peer_ip"],
                request.start,
                request.end,
            ),
        )
        rows = cursor.fetchall()
    except Exception as error:
        if getattr(error, "pgcode", None) != "57014":
            raise
        cursor.execute("ROLLBACK TO SAVEPOINT bgp_history_read")
        return incomplete("HISTORY_QUERY_TIMEOUT")
    finally:
        if cursor.connection.get_transaction_status() != 3:
            cursor.execute("RELEASE SAVEPOINT bgp_history_read")
            cursor.execute("SELECT set_config('statement_timeout', %s, true)", (previous_timeout,))
    if len(rows) > 20_000:
        return incomplete("HISTORY_OBSERVATION_LIMIT")
    facts = []
    for event_id, kind, stamp, time_status, received, fields, metadata, details in rows:
        applied = any(
            item.get("rule_id") == str(rule.rule_id) and item.get("kind") == "APPLY"
            for item in (details or {}).get("rule_dispositions", [])
        )
        if not applied:
            continue
        projected = NormalizedEvent(
            event_id=UUID(str(event_id)),
            event_type=kind,
            event_time=stamp,
            time_status=time_status,
            received_at=received,
            device_id=UUID(values["device_id"]),
            correlation_scope=group.correlation_scope,
            fields=fields,
            source_metadata=metadata,
            normalization_schema_version=metadata["normalization_schema_version"],
            parser_revision=metadata["parser_revision"],
        )
        disposition = classify_bgp_input(
            projected, scope=group.correlation_scope, source_cutoff=decision.source_cutoff, time_verified=clock_verified
        )
        if disposition.kind != "APPLY":
            return incomplete("HISTORY_INPUT_UNPROVEN")
        from app.services.bgp_runtime import history_fact

        facts.append(history_fact(projected, group))
    return HistoryContext(request, tuple(facts), completeness="complete", reason_code="HISTORY_LOADED")
