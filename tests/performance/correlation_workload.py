"""Run a paced synthetic Storage v2 workload in a disposable PostgreSQL database."""

import argparse
import cProfile
import bisect
import json
import math
import os
import platform
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from app.store.postgres_correlation import PostgresCorrelationStore
from app.workers.correlation_poller import CorrelationPoller
from app.workers.coverage_publisher import CoverageProof, PostgresCoveragePublisher
from app.workers.recovery_timer import PostgresCoverageReader

SCHEMA = Path(__file__).resolve().parents[2] / "docker/migrations/20261201_n42_storage_v2_fresh.sql"
RULE_IDS = tuple(str(UUID(int=100_000 + index)) for index in range(5))
FIELDS = {
    signal: json.dumps({"interface_name": "Gi0/0", "interface_layer": "physical", "interface_state": signal})
    for signal in ("UP", "DOWN")
}
METADATA = json.dumps({"normalization_schema_version": 1, "parser_revision": "synthetic-load-v1"})


def schedule(groups, transitions, rate, pattern):
    for index in range(groups):
        yield index + 1, index + 1, 0.0, "UP"
    for index in range(transitions):
        cycle, group = divmod(index, groups)
        offset = (index + 1) / rate if pattern == "steady" else (cycle + 1) * groups / rate
        yield groups + index + 1, group + 1, offset, "DOWN" if cycle % 2 == 0 else "UP"


def expected_groups(groups, transitions, rules, rate):
    complete, remaining = divmod(transitions, groups)
    return {
        f"synthetic_flap_{index}": (groups if complete >= threshold else remaining if complete + 1 >= threshold else 0)
        for index, threshold in enumerate(range(5, 5 + rules))
        if (threshold - 1) * groups < 60 * rate
    }


def expected_alerts(groups, transitions, rules, rate):
    return sum(expected_groups(groups, transitions, rules, rate).values())


@contextmanager
def disposable_db(dsn):
    import psycopg2
    from psycopg2 import sql

    name = f"n42_corr_load_{uuid4().hex[:12]}"
    params = psycopg2.extensions.parse_dsn(dsn)
    with closing(psycopg2.connect(**params)) as admin:
        admin.autocommit = True
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield dict(params, dbname=name)
        finally:
            with admin.cursor() as cursor:
                cursor.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def seed_catalog(db, groups, rules, start):
    from psycopg2.extras import execute_values

    with db, db.cursor() as cursor:
        execute_values(
            cursor,
            "INSERT INTO devices(id,hostname) VALUES %s",
            [(str(UUID(int=i)), f"synthetic-device-{i}") for i in range(1, groups + 1)],
        )
        for i in range(rules):
            definition = {
                "subscribed_event_types": ["interface_state_change"],
                "group_by": ["device_id", "interface_name"],
                "parameters": {"window_seconds": 60, "min_transitions": 5 + i, "interface_layer": "physical"},
                "recovery": {"mode": "quiet_period", "quiet_seconds": 60},
            }
            cursor.execute(
                """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,activated_at,
                                     alert_severity,definition)
                   VALUES (%s,%s,'1',%s,'link_flap','1',true,%s,4,%s::jsonb)""",
                (
                    RULE_IDS[i],
                    f"synthetic_flap_{i}",
                    f"synthetic LinkFlap {i}",
                    start - timedelta(seconds=1),
                    json.dumps(definition),
                ),
            )


def write_events(db, pending, start):
    from psycopg2.extras import execute_values

    received = datetime.now(timezone.utc)
    rows = [
        (
            str(UUID(int=event_id)),
            str(UUID(int=event_id)),
            received,
            start + timedelta(seconds=offset),
            str(UUID(int=device)),
            FIELDS[signal],
            METADATA,
        )
        for event_id, device, offset, signal in pending
    ]
    with db, db.cursor() as cursor:
        execute_values(
            cursor,
            "INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source) VALUES %s",
            [(row[0], "synthetic LinkFlap", received, "api") for row in rows],
            page_size=500,
        )
        execute_values(
            cursor,
            """INSERT INTO events(id,creator_raw_id,received_at,event_time,device_id,attributes,source_metadata,
                                      time_status,event_type,correlation_scope,normalization_status) VALUES %s""",
            rows,
            template="(%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,'parsed','interface_state_change','live','success')",
            page_size=500,
        )
        execute_values(
            cursor,
            """UPDATE raw_syslogs r SET parse_status='success',event_id=p.event_id,event_received_at=p.received_at
                       FROM (VALUES %s) p(event_id,received_at) WHERE r.raw_id=p.event_id""",
            [(row[0], received) for row in rows],
            template="(%s::uuid,%s::timestamptz)",
            page_size=500,
        )


def percentiles(values):
    if not values:
        return {"samples": 0, "p50_ms": None, "p95_ms": None, "p99_ms": None}
    values.sort()
    return {
        "samples": len(values),
        **{f"p{rank}_ms": round(values[math.ceil(len(values) * rank / 100) - 1] * 1000, 2) for rank in (50, 95, 99)},
    }


def reconcile(db, expected, offered, proofs, normalization, commits, rules, groups, transitions, rate):
    outcomes = {rule: "APPLY" for rule in RULE_IDS[:rules]}
    frontiers = [cutoff for cutoff, _ in proofs]
    proof_seen = [seen for _, seen in proofs]
    normalized_ids = [end for end, _ in normalization]
    eligible_latencies, committed_latencies = [], []
    durable = processed = bad_dispositions = bad_inputs = 0
    with db.cursor(name="reconcile_synthetic_inputs") as cursor:
        cursor.itersize = 2_000
        cursor.execute("""SELECT e.id,e.device_id,e.event_time,e.received_at,e.correlation_status,e.correlation_details,
                      e.attributes,r.raw_id FROM events e
               LEFT JOIN raw_syslogs r ON r.raw_id=e.creator_raw_id ORDER BY e.id""")
        for event_id, device, source, received, status, details, fields, raw_id in cursor:
            durable += 1
            expected_group = (durable - 1) % groups + 1
            cycle = (durable - groups - 1) // groups
            signal = "DOWN" if cycle >= 0 and cycle % 2 == 0 else "UP"
            if (
                UUID(str(event_id)).int != durable
                or UUID(str(device)).int != expected_group
                or not raw_id
                or (fields.get("interface_name"), fields.get("interface_state")) != ("Gi0/0", signal)
            ):
                bad_inputs += 1
            ingest_index = bisect.bisect_left(normalized_ids, UUID(str(event_id)).int)
            normalized_at = normalization[ingest_index][1] if ingest_index < len(normalization) else None
            index = (
                max(bisect.bisect_left(frontiers, source), bisect.bisect_left(proof_seen, normalized_at))
                if normalized_at
                else len(proofs)
            )
            ready = proof_seen[index] if index < len(proof_seen) else None
            if ready:
                eligible_latencies.append((ready - received).total_seconds())
            if status != "processed":
                continue
            processed += 1
            actual = details.get("rule_dispositions", [])
            if len(actual) != rules or {item["rule_id"]: item["kind"] for item in actual} != outcomes:
                bad_dispositions += 1
            commit = commits.get(details.get("batch_id"))
            if ready is not None and commit is not None and commit >= ready:
                committed_latencies.append((commit - ready).total_seconds())
    with db, db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM raw_syslogs")
        raw = cursor.fetchone()[0]
        cursor.execute("SELECT rule_key,rule_version,correlation_scope,group_values FROM alerts")
        alert_rows = cursor.fetchall()
        wanted_groups = expected_groups(groups, transitions, rules, rate)
        bad_alerts = sum(
            scope != "live"
            or version != "1"
            or values.get("interface_name") != "Gi0/0"
            or not (1 <= UUID(values["device_id"]).int <= wanted_groups.get(key, 0))
            for key, version, scope, values in alert_rows
        )
        cursor.execute("""SELECT count(*) FROM alert_events ae JOIN alerts a ON ae.alert_id=a.id
               JOIN events e ON e.id=ae.event_id AND e.received_at=ae.event_received_at
               WHERE a.group_values->>'device_id' IS DISTINCT FROM e.device_id::text
                  OR a.group_values->>'interface_name' IS DISTINCT FROM e.attributes->>'interface_name'
                  OR a.correlation_scope IS DISTINCT FROM e.correlation_scope""")
        wrong_evidence = cursor.fetchone()[0]
    alerts = len(alert_rows)
    wanted_alerts = expected_alerts(groups, transitions, rules, rate)
    return {
        "expected_inputs": expected,
        "offered": offered,
        "raw": raw,
        "durable": durable,
        "processed": processed,
        "unprocessed": durable - processed,
        "bad_inputs": bad_inputs,
        "bad_dispositions": bad_dispositions,
        "alerts": alerts,
        "bad_alerts": bad_alerts,
        "expected_alerts": wanted_alerts,
        "wrong_group_evidence": wrong_evidence,
        "complete": expected == offered == raw == durable == processed
        and alerts == wanted_alerts
        and not (bad_inputs or bad_dispositions or bad_alerts or wrong_evidence),
        "received_to_first_sampled_cutoff": percentiles(eligible_latencies),
        "sampled_cutoff_to_db_commit_observed": percentiles(committed_latencies),
        "cutoff_to_ui_visibility": "NOT RUN",
    }


def run_load(dsn, *, groups, rate, seconds, pattern, rules, batch_size, drain_seconds):
    import psycopg2

    if min(groups, rate, seconds, drain_seconds) <= 0 or rules not in (1, 3, 5):
        raise ValueError("positive load sizes and 1, 3, or 5 rules required")
    transitions = rate * seconds
    if pattern == "burst" and transitions % groups:
        raise ValueError("burst duration must contain whole interface waves")
    with disposable_db(dsn) as params, closing(psycopg2.connect(**params)) as db:
        with db, db.cursor() as cursor:
            cursor.execute(SCHEMA.read_text(encoding="utf-8"))
            cursor.execute("SHOW server_version")
            server_version = cursor.fetchone()[0]
        start = datetime.now(timezone.utc) + timedelta(seconds=2)
        seed_catalog(db, groups, rules, start)
        store = PostgresCorrelationStore(db, scope="live", owner_instance_id="synthetic-load")
        store.acquire_owner()
        poller = CorrelationPoller(
            store,
            PostgresCoverageReader(db, scope="live", component="normalizer"),
            batch_max_events=batch_size,
            max_cache_groups=groups * rules,
        )
        stop, offered_all = threading.Event(), threading.Event()
        lock = threading.Lock()
        progress = {"offered": 0, "next_at": start}
        proofs, normalization, commits, errors = [], [], {}, []

        def ingest():
            with closing(psycopg2.connect(**params)) as upstream:
                entries = iter(schedule(groups, transitions, rate, pattern))
                entry = next(entries, None)
                while entry is not None and not stop.is_set():
                    due = start + timedelta(seconds=entry[2])
                    wait = (due - datetime.now(timezone.utc)).total_seconds()
                    if stop.wait(max(0, wait)):
                        return
                    ready = (datetime.now(timezone.utc) - start).total_seconds()
                    pending = []
                    while entry is not None and (len(pending) == 0 or entry[2] <= ready):
                        pending.append(entry)
                        entry = next(entries, None)
                        if len(pending) >= 1_000:
                            break
                    write_events(upstream, pending, start)
                    normalized_at = datetime.now(timezone.utc)
                    with lock:
                        normalization.append((pending[-1][0], normalized_at))
                        progress["offered"] += len(pending)
                        progress["next_at"] = start + timedelta(seconds=entry[2]) if entry else None
                    stop.wait(0.2)
                offered_all.set()

        def coverage():
            with closing(psycopg2.connect(**params)) as upstream:
                publisher = PostgresCoveragePublisher(upstream, scope="live")
                while not stop.is_set():
                    now = datetime.now(timezone.utc)
                    with lock:
                        next_at = progress["next_at"]
                    covered = min(now, next_at - timedelta(microseconds=1)) if next_at else now
                    if now >= start and covered >= start:
                        published = publisher.publish(CoverageProof(covered, True, False, True, 0, start), now_utc=now)
                        cutoff = now - timedelta(seconds=3)
                        if published and covered >= cutoff:
                            proofs.append((cutoff, datetime.now(timezone.utc)))
                    stop.wait(0.25)

        def guarded(operation):
            try:
                operation()
            except Exception as error:
                errors.append({"component": operation.__name__, "error_type": type(error).__name__})
                stop.set()

        threads = [threading.Thread(target=guarded, args=(operation,)) for operation in (ingest, coverage)]
        for thread in threads:
            thread.start()
        processed = backlog_peak = 0
        at_offer_end = None
        deadline = start + timedelta(seconds=seconds + drain_seconds)
        try:
            while not stop.is_set() and datetime.now(timezone.utc) < deadline:
                count = poller.run_once()
                observed = datetime.now(timezone.utc)
                if count:
                    commits[str(poller.batch.current_batch_id)] = observed
                processed += count
                with lock:
                    backlog_peak = max(backlog_peak, progress["offered"] - processed)
                if observed >= start + timedelta(seconds=seconds) and at_offer_end is None:
                    at_offer_end = processed
                if offered_all.is_set() and processed >= groups + transitions:
                    break
                if count == 0:
                    stop.wait(0.025)
        except Exception as error:
            errors.append({"component": "poller", "error_type": type(error).__name__})
        finally:
            stop.set()
            for thread in threads:
                thread.join()
        elapsed = (datetime.now(timezone.utc) - start).total_seconds()
        metrics = poller.metrics.snapshot(store, poller.worker)
        reconciled = reconcile(
            db,
            groups + transitions,
            progress["offered"],
            proofs,
            normalization,
            commits,
            rules,
            groups,
            transitions,
            rate,
        )
    return {
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "logical_cpu_count": os.cpu_count(),
            "postgresql": server_version,
        },
        "workload": {
            "groups": groups,
            "rate": rate,
            "seconds": seconds,
            "pattern": pattern,
            "rules": rules,
            "batch_size": batch_size,
            "drain_seconds": drain_seconds,
            "transitions": transitions,
        },
        "elapsed_seconds": elapsed,
        "input_rate_observed": (
            max(0, progress["offered"] - groups) / max(seconds, (normalization[-1][1] - start).total_seconds())
            if normalization
            else 0
        ),
        "processed_at_offer_end": at_offer_end,
        "observed_peak_backlog": backlog_peak,
        "errors": errors,
        "metrics": metrics,
        "reconciliation": reconciled,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groups", type=int, default=1000)
    parser.add_argument("--rate", type=int, default=250)
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("--pattern", choices=("steady", "burst"), default="steady")
    parser.add_argument("--rules", type=int, choices=(1, 3, 5), default=1)
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--drain-seconds", type=int, default=60)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--profile", action="store_true")
    options = vars(parser.parse_args())
    output = options.pop("output")
    profile_enabled = options.pop("profile")
    dsn = os.getenv("N42_TEST_DB_DSN")
    if not dsn:
        parser.error("N42_TEST_DB_DSN is required and must allow disposable lab databases")
    profiler = cProfile.Profile()
    report = profiler.runcall(run_load, dsn, **options) if profile_enabled else run_load(dsn, **options)
    if profile_enabled:
        import pstats

        stats = pstats.Stats(profiler)
        report["profile"] = [
            {
                "file": Path(filename).name,
                "function": name,
                "calls": calls,
                "self_seconds": own,
                "cumulative_seconds": total,
            }
            for (filename, _, name), (_, calls, own, total, _) in sorted(
                stats.stats.items(), key=lambda item: item[1][3], reverse=True
            )
            if ("app" in filename or "execute" in name or name in ("commit", "run_load"))
        ][:35]
    rendered = json.dumps(report, indent=2)
    if output:
        output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    raise SystemExit(0 if report["reconciliation"]["complete"] and not report["errors"] else 2)


if __name__ == "__main__":
    main()
