"""Real parser, raw-first storage, normalized projection and poller against isolated DB."""

from datetime import timedelta
import json
from uuid import uuid4

from app.models.raw_event import RawEvent
from app.pipeline.ip_conflict_mapping import NetworkDomainSnapshot
from app.pipeline.source_context import SourceContext
from app.pipeline.storage_mapping import map_normalized_event
from app.receiver.consumer import normalize_raw_event
from app.store.normalization import NormalizationStore
import pytest
from tests.test_ip_conflict_postgres import db as _db, rows, T0, DEVICE, RULE
from tests.test_ip_conflict_definition import definition
from tests.test_worker_retry import poller
from app.store.postgres_correlation import PostgresCorrelationStore
from app.workers.correlation_poller import CorrelationPoller
from tests.test_worker_retry import SafeCoverage


@pytest.fixture
def db():
    yield from _db.__wrapped__()


def test_parser_to_alert_missing_mac_and_receipt_retry(db):
    with db, db.cursor() as c:
        c.execute("INSERT INTO devices(id,hostname) VALUES (%s,'nexus-fixture')", (str(DEVICE),))
        c.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
            activated_at,alert_severity,definition) VALUES (%s,'ip_conflict','1','IP Conflict',
            'ip_conflict','1',true,%s,4,%s::jsonb)""",
            (str(RULE), T0 - timedelta(seconds=1), json.dumps(definition())),
        )
    context = SourceContext(
        device_id=DEVICE,
        hostname="nexus-fixture",
        reference="synthetic-clock",
        clock_margin_ms=0,
        verified_until=T0 + timedelta(days=1),
    )
    domains = NetworkDomainSnapshot("kb04-test-v1", "synthetic-approved-context", {(DEVICE, 100): "default"})
    writer = NormalizationStore(connection=db)
    engine = poller(db)
    for iteration in range(2):
        raw = RawEvent(
            (
                f"<132>{(T0+timedelta(seconds=iteration)).isoformat()} nexus-fixture %IP-4-DUPADDR: "
                "Duplicate address 10.10.5.100 on Vlan100"
            ).encode(),
            "192.0.2.30",
            T0 + timedelta(seconds=iteration + 1),
            "udp",
        )
        receipt = writer.append_raw(raw, raw_id=uuid4(), scope="live")
        event = normalize_raw_event(raw)
        mapped = map_normalized_event(raw, event, context=context, network_domains=domains)
        assert mapped.event_row["attributes"]["mac_address"] is None
        assert "MISSING_MAC" in mapped.diagnostics
        writer.finalize(receipt, mapped)
        writer.finalize(receipt, mapped)  # uncertain commit retry
    assert engine.run_once(T0 + timedelta(seconds=100)) == 2
    assert rows(db, "SELECT root_cause_type,event_count,severity FROM alerts") == [("IP_CONFLICT", 2, 4)]
    assert rows(db, "SELECT count(*) FROM alert_events") == [(2,)]


def test_labeled_replay_is_deterministic_and_scope_isolated(db):
    corpus = [(100, "aabb.ccdd.1234"), (100, None), (200, "aabb.ccdd.5678"), (300, None)]
    with db, db.cursor() as c:
        c.execute("INSERT INTO devices(id,hostname) VALUES (%s,'nexus-fixture')", (str(DEVICE),))
        c.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
            activated_at,alert_severity,definition) VALUES (%s,'ip_conflict','1','IP Conflict',
            'ip_conflict','1',true,%s,4,%s::jsonb)""",
            (str(RULE), T0 - timedelta(seconds=1), json.dumps(definition())),
        )
    context = SourceContext(
        device_id=DEVICE,
        hostname="nexus-fixture",
        reference="synthetic-clock",
        clock_margin_ms=0,
        verified_until=T0 + timedelta(days=1),
    )
    domains = NetworkDomainSnapshot(
        "kb04-test-v1", "synthetic-context", {(DEVICE, 100): "default", (DEVICE, 200): "default"}
    )
    summaries = []
    scopes = [f"replay:{uuid4()}" for _ in range(2)]
    for scope in scopes:
        writer = NormalizationStore(connection=db)
        for index, (vlan, mac) in enumerate(corpus):
            payload = (
                f"<132>{(T0+timedelta(seconds=index)).isoformat()} nexus-fixture %IP-4-DUPADDR: "
                f"Duplicate address 10.10.5.100 on Vlan{vlan}"
            )
            if mac:
                payload += f", sourced by {mac}"
            raw = RawEvent(payload.encode(), "192.0.2.30", T0 + timedelta(seconds=index + 1), "udp")
            receipt = writer.append_raw(raw, raw_id=uuid4(), scope=scope)
            mapped = map_normalized_event(
                raw, normalize_raw_event(raw), context=context, scope=scope, network_domains=domains
            )
            writer.finalize(receipt, mapped)
        store = PostgresCorrelationStore(db, scope=scope, owner_instance_id=f"fixture-{scope}")
        store.acquire_owner()
        worker = CorrelationPoller(store, SafeCoverage())
        assert worker.run_once(T0 + timedelta(seconds=100)) == 4
        with db, db.cursor() as c:
            c.execute(
                "SELECT group_values,event_count FROM alerts WHERE correlation_scope=%s ORDER BY group_values", (scope,)
            )
            actual = c.fetchall()
            summaries.append([(g["vrf"], g["vlan_id"], g["duplicate_ip"], n) for g, n in actual])
            expected = {("default", "100", "10.10.5.100"), ("default", "200", "10.10.5.100")}
            actual_groups = {tuple(g[k] for k in ("vrf", "vlan_id", "duplicate_ip")) for g, _ in actual}
            assert (len(expected & actual_groups), len(actual_groups - expected), len(expected - actual_groups)) == (
                2,
                0,
                0,
            )
            c.execute(
                """SELECT count(*) FROM alert_events ae JOIN events e
                       ON (e.id,e.received_at)=(ae.event_id,ae.event_received_at)
                       WHERE ae.correlation_scope=%s AND e.correlation_scope<>ae.correlation_scope""",
                (scope,),
            )
            assert c.fetchone()[0] == 0
    assert summaries[0] == summaries[1]
