"""Measure bounded BGP rebuild/evidence plans independently of checkpoint storage."""

import json
import os
import platform
from contextlib import closing
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values

from app.handlers.bgp_peer_down import BgpPeerDownHandler
from app.services.bgp_history import replay_bgp
from app.services.bgp_runtime import history_fact
from app.services.handler_contract import HistoryContext, HistoryRequest
from tests.performance.bgp_rule_load import peak_rss_bytes
from tests.performance.correlation_workload import disposable_db
from tests.performance.rule_resource_probe import deep_bytes
from tests.test_bgp_peer_down_core import BASE, context, event


def run():
    handler, ctx = BgpPeerDownHandler(), context(45)
    original = handler.on_event(event(0), handler.initialize(ctx), ctx).new_state
    original = handler.on_time(original, ctx).new_state
    measured = []
    for count in (600, 20000):
        rows = tuple(
            history_fact(event(index * 20 / (count - 1), number=index + 1), ctx.group_key) for index in range(count - 1)
        )
        rows += (history_fact(event(40, "ESTABLISHED", count), ctx.group_key),)
        history = HistoryContext(HistoryRequest(BASE, ctx.source_cutoff, False), rows, completeness="complete")
        result = replay_bgp(handler, original, ctx, history)
        assert result.evaluation_status == "READY" and result.state.phase == "ESTABLISHED"
        plans = [
            {
                "decision": fact.decision,
                "effective_at": fact.effective_at.isoformat(),
                "role": fact.role,
                "reason": fact.reason,
                "outcome": fact.outcome,
                "evidence": [locator.model_dump(mode="json") for locator in fact.evidence],
            }
            for fact in result.facts
        ]
        evidence_count = sum(len(fact.evidence) for fact in result.facts)
        assert evidence_count == count
        encoded = [json.dumps(plan, separators=(",", ":")) for plan in plans]
        with disposable_db(os.environ["N42_TEST_DB_DSN"]) as parameters:
            with closing(psycopg2.connect(**parameters)) as connection, connection, connection.cursor() as cursor:
                cursor.execute("CREATE TEMP TABLE resource_evidence_plans (payload jsonb NOT NULL)")
                execute_values(
                    cursor,
                    "INSERT INTO resource_evidence_plans(payload) VALUES %s",
                    ((value,) for value in encoded),
                    template="(%s::jsonb)",
                )
                cursor.execute("""SELECT sum(pg_column_size(payload)),max(pg_column_size(payload)),
                    pg_total_relation_size('pg_temp.resource_evidence_plans'::regclass) FROM resource_evidence_plans""")
                stored, maximum, relation = cursor.fetchone()
        measured.append(
            {
                "history_observations": count,
                "facts": len(plans),
                "evidence_locators": evidence_count,
                "fact_graph_bytes": deep_bytes(result.facts),
                "serialized_plan_json_bytes": sum(map(len, encoded)),
                "maximum_single_fact_json_bytes": max(map(len, encoded)),
                "jsonb_plan_column_bytes_total": int(stored),
                "jsonb_plan_column_bytes_max": maximum,
                "temporary_heap_and_toast_bytes": relation,
            }
        )
    report = {
        "python": platform.python_version(),
        "scope": (
            "actual replay fact/locator payloads; disposable JSONB/TOAST; excludes alerts/history row metadata, "
            "indexes, retained raw/events and WAL; fact plan differs from bounded checkpoint and receipt"
        ),
        "whole_probe_peak_working_set_bytes": peak_rss_bytes(),
        "results": measured,
    }
    Path("docs/evidence/N42-65/resource-bgp-evidence-py312.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    run()
