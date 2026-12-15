"""Isolated BGP resource probes: real state codecs, bounded caches, temporary DB storage."""

import argparse
import dataclasses
import json
import os
import platform
import sys
import tracemalloc
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from time import perf_counter, process_time
from uuid import UUID

from pydantic import BaseModel

from app.handlers.bgp_peer_down import BgpPeerDownHandler
from app.services.bgp_history import replay_bgp
from app.services.bgp_runtime import history_fact
from app.services.handler_contract import HistoryContext, HistoryRequest
from tests.performance.bgp_rule_load import peak_rss_bytes
from tests.performance.correlation_workload import disposable_db
from tests.test_bgp_peer_down_core import BASE, GROUP, context as bgp_context, event as bgp_event


def deep_bytes(root):
    """Owned Python object graph, identity-deduplicated; excludes classes/code/allocator slack."""
    seen = set()

    def visit(value):
        if id(value) in seen:
            return 0
        seen.add(id(value))
        size = sys.getsizeof(value)
        if isinstance(value, dict):
            return size + sum(visit(key) + visit(item) for key, item in value.items())
        if isinstance(value, (tuple, list, set, frozenset)):
            return size + sum(visit(item) for item in value)
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            if hasattr(value, "__dict__"):
                return size + visit(vars(value))
            return size + sum(visit(getattr(value, field.name)) for field in dataclasses.fields(value))
        if isinstance(value, BaseModel):
            return size + sum(
                visit(getattr(value, key, None))
                for key in ("__dict__", "__pydantic_fields_set__", "__pydantic_extra__", "__pydantic_private__")
            )
        if isinstance(value, UUID):
            return size + visit(value.int)
        return size

    return visit(root)


def payload(state):
    return state.model_dump(mode="json")


def snapshot(states, stage):
    sizes = [len(json.dumps(payload(state), separators=(",", ":")).encode()) for state in states]
    assert max(sizes) <= 262144
    markers = []
    observations = [state.observations for state in states]
    result = {
        "stage": stage,
        "groups": len(states),
        "state_graph_bytes": deep_bytes(states),
        "observation_graph_bytes_isolated_nonadditive": deep_bytes(observations),
        "threshold_markers": sum(map(len, markers)),
        "threshold_tuple_container_bytes": sum(sys.getsizeof(items) for items in markers),
        "observations": sum(map(len, observations)),
        "maximum_observations_per_group": max(map(len, observations)),
        "checkpoint_json_bytes_total": sum(sizes),
        "checkpoint_json_bytes_max": max(sizes),
        "process_peak_working_set_bytes": peak_rss_bytes(),
    }
    # Round-trip the production codec, including aliasing threshold refs back to
    # observations, rather than measuring a smaller stand-in data structure.
    for state in states:
        assert type(state).model_validate_json(state.model_dump_json()) == state
    print(json.dumps(result), flush=True)
    return result


def storage(states):
    """Measure actual PostgreSQL JSONB/TOAST in a fresh disposable database.

    Only checkpoint payloads are stored. No production schema or live DB rows are
    changed; heap totals are not application indexes/evidence retention/WAL.
    """
    import psycopg2
    from psycopg2.extras import execute_values

    dsn = os.environ["N42_TEST_DB_DSN"]
    with disposable_db(dsn) as parameters:
        with closing(psycopg2.connect(**parameters)) as connection, connection, connection.cursor() as cursor:
            cursor.execute("CREATE TEMP TABLE resource_checkpoints (payload jsonb NOT NULL)")
            execute_values(
                cursor,
                "INSERT INTO resource_checkpoints(payload) VALUES %s",
                ((json.dumps(payload(state)),) for state in states),
                template="(%s::jsonb)",
                page_size=100,
            )
            cursor.execute("""SELECT count(*),sum(pg_column_size(payload)),max(pg_column_size(payload)),
                pg_total_relation_size('pg_temp.resource_checkpoints'::regclass) FROM resource_checkpoints""")
            count, total, maximum, relation = cursor.fetchone()
            assert count == len(states)
            return {
                "checkpoint_rows": count,
                "jsonb_column_bytes_total": int(total),
                "jsonb_column_bytes_max": maximum,
                "temporary_heap_and_toast_bytes": relation,
            }


def bgp_probe(groups=1000, reports=512):
    handler = BgpPeerDownHandler()
    contexts = [
        replace(
            bgp_context(45),
            group_key=replace(
                GROUP,
                values=tuple(
                    (key, f"10.{index // 256}.{index % 256}.1" if key == "peer_ip" else value)
                    for key, value in GROUP.values
                ),
            ),
        )
        for index in range(groups)
    ]
    fields = [dict(dict(ctx.group_key.values), session_state="DOWN") for ctx in contexts]
    states = [handler.initialize(ctx) for ctx in contexts]
    template = bgp_event(0)
    samples = []
    for report in range(reports):
        for index, ctx in enumerate(contexts):
            instant = BASE + timedelta(seconds=report * 20 / reports, microseconds=index)
            incoming = template.model_copy(
                update={
                    "event_id": UUID(int=report * groups + index + 1),
                    "event_time": instant,
                    "received_at": instant + timedelta(seconds=1),
                    "fields": fields[index],
                }
            )
            result = handler.on_event(incoming, states[index], ctx)
            assert result.evaluation_status == "READY"
            states[index] = result.new_state
        if report + 1 in (1, 32, 128, 256, reports):
            samples.append(snapshot(states, f"waiting_{report+1}_DOWN_per_session"))
    assert all(state.down_report_count == reports for state in states)
    full_storage = storage(states)
    for index, state in enumerate(states):
        result = handler.on_time(state, contexts[index])
        assert result.decision == "ACTIVATE" and len(result.evidence_ids) == reports
        states[index] = handler.prune(result.new_state, contexts[index]).new_state
        assert states[index].down_report_count == reports
    samples.append(snapshot(states, "active_after_bounded_prune"))
    for index, state in enumerate(states):
        incoming = template.model_copy(
            update={
                "event_id": UUID(int=reports * groups + index + 1),
                "event_time": BASE + timedelta(seconds=40),
                "received_at": BASE + timedelta(seconds=41),
                "fields": dict(fields[index], session_state="ESTABLISHED"),
            }
        )
        result = handler.on_event(incoming, state, contexts[index])
        assert result.decision == "RECOVER" and result.new_state.qualified_episode_count == 1
        states[index] = result.new_state
    samples.append(snapshot(states, "recovered_preserving_historical_count"))
    rebuilt = []
    ctx = bgp_context(45)
    original = handler.on_event(bgp_event(0), handler.initialize(ctx), ctx).new_state
    original = handler.on_time(original, ctx).new_state
    for count in (600, 20000):
        events = [bgp_event(number * 20 / (count - 1), number=number + 1) for number in range(count - 1)]
        events.append(bgp_event(40, "ESTABLISHED", count))
        facts = tuple(history_fact(item, ctx.group_key) for item in events)
        history = HistoryContext(HistoryRequest(BASE, ctx.source_cutoff, False), facts, completeness="complete")
        tracemalloc.start()
        result = replay_bgp(handler, original, ctx, history)
        _, allocation_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert result.evaluation_status == "READY" and result.state.phase == "ESTABLISHED"
        assert result.state.down_report_count == count - 1 and result.state.qualified_episode_count == 1
        assert len(result.state.observations) + len(result.state.supporting_reasons) <= 512
        assert len(result.facts[0].evidence) == count - 1
        rejected = replay_bgp(
            handler, original, ctx, replace(history, observations=facts + (facts[0],) * (20001 - count))
        )
        assert rejected.evaluation_status == "INCOMPLETE" and rejected.state is None
        rebuilt.append(
            {
                "history_observations": count,
                "history_graph_bytes": deep_bytes(history),
                "fact_graph_bytes": deep_bytes(result.facts),
                "checkpoint_json_bytes": len(result.state.model_dump_json().encode()),
                "python_rebuild_allocation_peak_bytes": allocation_peak,
                "budget_20001_rejected": rejected.reason_code,
            }
        )
    return {
        "sessions": groups,
        "reports_per_session": reports,
        "snapshots": samples,
        "full_checkpoint_storage": full_storage,
        "recovered_checkpoint_storage": storage(states),
        "rebuilds": rebuilt,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("bgp",), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--groups", type=int, default=1000)
    parser.add_argument("--reports", type=int, default=512)
    args = parser.parse_args()
    wall, cpu = perf_counter(), process_time()
    baseline_peak = peak_rss_bytes()
    result = bgp_probe(args.groups, args.reports)
    report = {
        "scenario": args.scenario,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "baseline_peak_working_set_bytes": baseline_peak,
        "whole_probe_peak_working_set_bytes": peak_rss_bytes(),
        "cpu_seconds": round(process_time() - cpu, 3),
        "wall_seconds": round(perf_counter() - wall, 3),
        "measurement_scope": (
            "whole isolated process incl measurement/serialization overhead; deep graphs deduplicate aliases; "
            "checkpoint heap only, no app indexes/WAL/raw/DB SLA"
        ),
        "result": result,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"scenario": args.scenario, "status": "PASS", "output": str(args.output)}), flush=True)


if __name__ == "__main__":
    main()
