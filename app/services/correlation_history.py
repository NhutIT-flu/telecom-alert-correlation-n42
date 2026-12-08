"""Read bounded history from the batch transaction's existing database snapshot."""

from datetime import timedelta
from uuid import UUID

from app.services.correlation_input import classify_rule_input
from app.services.handler_contract import HistoryContext, HistoryFact
from app.store.correlation_events import project_pending_event


def resolve_history(result, evaluate, load, policy):
    """Only expanding requests can spend another history round."""
    previous = None
    for _ in range(policy.max_rounds):
        if result.evaluation_status != "NEEDS_HISTORY":
            return result
        request = result.history_request
        if previous and (
            request.start > previous.start
            or request.end < previous.end
            or (request.start == previous.start and request.end == previous.end)
        ):
            return incomplete(request, "HISTORY_REQUEST_NO_PROGRESS")
        context = load(request)
        if context.completeness != "complete":
            return context
        previous = request
        result = evaluate(context)
    if result.evaluation_status == "NEEDS_HISTORY":
        return incomplete(result.history_request, "HISTORY_ROUND_LIMIT")
    return result


def incomplete(request, reason):
    return HistoryContext(request, reason_code=reason)


def load_link_history(cursor, rule, group, state, event, request, decision, clock_verified):
    policy = rule.handler.metadata.history_policy
    start = request.start
    if request.end > decision.source_cutoff or request.end - start > timedelta(
        seconds=2 * policy.lookback_seconds + policy.horizon_seconds
    ):
        return incomplete(request, "HISTORY_RANGE_LIMIT")
    if decision.safe_since is None or state.observations[-1].event_time < decision.safe_since:
        return incomplete(request, "HISTORY_COVERAGE_UNPROVEN")
    if (
        start < decision.safe_since
        and state.observations[0].event_time < decision.safe_since
        and (state.episode_boundary is None or state.episode_boundary < decision.safe_since)
        and not decision.gap_epoch
    ):
        return incomplete(request, "HISTORY_COVERAGE_GAP")
    # The latest applied observation is the end of the frozen work prefix.
    # A previous episode can contribute a baseline but not a new transition.
    floor = max(start, state.episode_boundary or start, state.handoff_floor or start, decision.safe_since)
    if floor > request.end:
        return incomplete(request, "HISTORY_COVERAGE_UNPROVEN")
    predicates = """
        FROM events WHERE correlation_scope=%s AND device_id=%s
        AND event_type='interface_state_change' AND attributes->>'interface_name'=%s
        AND normalization_status IN ('success','partial')
        AND (attributes->>'interface_layer'=%s OR attributes->>'interface_layer' IS NULL)
        AND (event_time IS NOT NULL OR correlation_status='pending')
    """
    columns = """
        SELECT id,event_time,time_status,received_at,attributes,source_metadata,
               normalization_status,correlation_status,correlation_details
    """
    params = (group.correlation_scope, str(group.device_id), group.interface_name, rule.handler.interface_layer)
    cursor.execute("SHOW statement_timeout")
    old_timeout = cursor.fetchone()[0]
    cursor.execute("SAVEPOINT correlation_history_read")
    try:
        cursor.execute("SELECT set_config('statement_timeout', %s, true)", (f"{policy.query_timeout_seconds}s",))
        cursor.execute(
            columns + predicates + """
            AND (event_time BETWEEN %s AND %s OR event_time IS NULL)
            ORDER BY event_time,received_at,id LIMIT %s
            """,
            (*params, floor, request.end, policy.max_observations + 1),
        )
        rows = cursor.fetchall()
        # Read every row at the last timestamp before the range, including ties.
        # This deliberately does not select an arbitrary single baseline.
        cursor.execute(
            columns
            + predicates
            + " AND event_time=("
            + "SELECT max(event_time)"
            + predicates
            + " AND event_time<%s)"
            + " ORDER BY received_at,id LIMIT %s",
            (*params, *params, floor, policy.max_observations + 1 - min(len(rows), policy.max_observations)),
        )
        baseline_rows = cursor.fetchall()
    except Exception as error:
        if getattr(error, "pgcode", None) != "57014":
            raise
        cursor.execute("ROLLBACK TO SAVEPOINT correlation_history_read")
        return incomplete(request, "HISTORY_QUERY_TIMEOUT")
    finally:
        # Other DB errors must reach the batch retry logic without masking them.
        if cursor.connection.get_transaction_status() != 3:
            cursor.execute("RELEASE SAVEPOINT correlation_history_read")
            cursor.execute("SELECT set_config('statement_timeout', %s, true)", (old_timeout,))
    if len(rows) + len(baseline_rows) > policy.max_observations:
        return incomplete(request, "HISTORY_OBSERVATION_LIMIT")
    known = {(item.event_id, item.received_at) for item in state.observations}
    facts = []
    baseline = []
    for row in baseline_rows + rows:
        event_id, t, time_status, received_at, fields, metadata, normalization, status, details = row
        event_id = UUID(str(event_id))
        if decision.gap_epoch and t is not None and t < decision.safe_since:
            continue
        disposition = next(
            (item["kind"] for item in details.get("rule_dispositions", []) if item["rule_id"] == str(rule.rule_id)),
            None,
        )
        if status == "pending" and t is None:
            return incomplete(request, "HISTORY_PENDING_TIME_UNKNOWN")
        if (
            status == "pending"
            and t == event.event_time
            and (event_id, received_at) != (event.event_id, event.received_at)
            and fields.get("interface_state") != event.fields["interface_state"]
        ):
            return incomplete(request, "HISTORY_ORDERING_AMBIGUOUS")
        if status != "processed":
            # The caller adds its exact current event separately. Other pending
            # rows are neither evidence nor proof that a historical gap is empty.
            continue
        if disposition != "APPLY" and (event_id, received_at) not in known:
            continue
        projected = project_pending_event(
            dict(
                id=event_id,
                event_type="interface_state_change",
                event_time=t,
                time_status=time_status,
                received_at=received_at,
                device_id=group.device_id,
                correlation_scope=group.correlation_scope,
                attributes=fields,
                source_metadata=metadata,
                normalization_status=normalization,
                correlation_status="pending",
            )
        )
        if (
            classify_rule_input(
                projected,
                rule,
                scope=group.correlation_scope,
                source_cutoff=decision.source_cutoff,
                time_verified=clock_verified,
            ).kind
            != "APPLY"
        ):
            return incomplete(request, "HISTORY_INPUT_UNPROVEN")
        fact = HistoryFact(group, event_id, received_at, t, (("interface_state", fields["interface_state"]),))
        (baseline if t < floor else facts).append(fact)
    if len({dict(item.fields)["interface_state"] for item in baseline}) > 1:
        return incomplete(request, "HISTORY_ORDERING_AMBIGUOUS")
    observed = {(item.event_id, item.received_at) for item in facts}
    if any(
        (item.event_id, item.received_at) not in observed
        for item in state.observations
        if floor <= item.event_time <= request.end
    ):
        return incomplete(request, "HISTORY_APPLIED_OBSERVATION_MISSING")
    if request.requires_baseline and not baseline and (not facts or facts[0].event_time > floor):
        return incomplete(request, "HISTORY_BASELINE_MISSING")
    if (
        state.episode_boundary is not None
        and start <= state.episode_boundary
        and not baseline
        and (not facts or facts[0].event_time > state.episode_boundary)
    ):
        return incomplete(request, "HISTORY_EPISODE_BASELINE_MISSING")
    return HistoryContext(
        request,
        tuple(facts),
        baseline[-1] if baseline else None,
        (state.episode_boundary,) if state.episode_boundary else (),
        "complete",
        "HISTORY_LOADED",
    )
