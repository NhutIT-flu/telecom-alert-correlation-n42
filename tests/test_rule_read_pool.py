"""Pool reuse, SQL pagination and lifespan on disposable PostgreSQL databases."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import asyncio
import os
from threading import Event, Lock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import psycopg2
from psycopg2.extensions import make_dsn, TRANSACTION_STATUS_IDLE
import pytest

from app import main
from app.store import rule_read
from tests.test_postgres_correlation_integration import (
    isolated_db as _isolated_db,
    add_registry_rule,
    seed_rule_and_event,
    RULE,
)


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


@pytest.fixture
def read_store(isolated_db, monkeypatch):
    seed_rule_and_event(isolated_db)
    dsn = make_dsn(os.environ["N42_TEST_DB_DSN"], dbname=isolated_db.get_dsn_parameters()["dbname"])
    connections = []
    connect = psycopg2.connect

    def record(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(psycopg2, "connect", record)
    store = rule_read.RuleReadStore(dsn)
    try:
        yield store, connections, dsn
    finally:
        if hasattr(store, "close"):
            store.close()
        for connection in connections:
            connection.close()


def test_pool_reuses_idle_connection_after_success_and_query_error(read_store):
    store, connections, _ = read_store
    assert store.detail("interface_link_flap", "1")["id"] == str(RULE)
    with pytest.raises(rule_read.RuleStoreUnavailable):
        store._query("SELECT 1/0", ())
    assert len(store.rules(50, None)) == 1
    assert len(connections) == 1
    assert connections[0].get_transaction_status() == TRANSACTION_STATUS_IDLE
    assert connections[0].readonly is True
    store.close()
    assert connections[0].closed
    with pytest.raises(rule_read.RuleStoreUnavailable):
        store.rules(50, None)
    assert len(connections) == 1


def test_revisions_uses_one_select_for_missing_key_and_exhausted_cursor(read_store, monkeypatch):
    store, _, _ = read_store
    statements = []

    class RecordingCursor(rule_read.RealDictCursor):
        def execute(self, query, *args, **kwargs):
            if query.lstrip().upper().startswith(("SELECT", "WITH")):
                statements.append(query)
            return super().execute(query, *args, **kwargs)

    monkeypatch.setattr(rule_read, "RealDictCursor", RecordingCursor)
    for key, after, expected in [
        ("interface_link_flap", None, 1),
        ("interface_link_flap", ["9", str(RULE)], 0),
        ("missing", None, None),
    ]:
        statements.clear()
        rows = store.revisions(key, 50, after)
        assert (len(rows) if rows is not None else None) == expected
        assert len(statements) == 1
        assert rows is None or all("_key_exists" not in row and row["id"] is not None for row in rows)


def test_broken_connection_is_discarded_and_next_read_reconnects(read_store):
    store, connections, _ = read_store
    store.rules(50, None)
    connections[0].close()
    with pytest.raises(rule_read.RuleStoreUnavailable):
        store.rules(50, None)
    assert store.detail("interface_link_flap", "1")["id"] == str(RULE)
    assert len(connections) == 2


def test_pool_exhaustion_is_bounded_and_connections_return_afterward(read_store, monkeypatch):
    store, _, _ = read_store
    store._get_pool()  # Exercise capacity after cold initialization has completed.
    ready, release, lock = Event(), Event(), Lock()
    borrowers = []

    class BlockingCursor(rule_read.RealDictCursor):
        def execute(self, query, *args, **kwargs):
            if query == "SELECT pg_backend_pid() AS pid":
                with lock:
                    borrowers.append(1)
                    if len(borrowers) == 5:
                        ready.set()
                assert release.wait(10)
            return super().execute(query, *args, **kwargs)

    monkeypatch.setattr(rule_read, "RealDictCursor", BlockingCursor)
    with ThreadPoolExecutor(max_workers=5) as executor:
        jobs = [executor.submit(store._query, "SELECT pg_backend_pid() AS pid", ()) for _ in range(5)]
        try:
            assert ready.wait(10)
            with pytest.raises(rule_read.RuleStoreUnavailable):
                store.rules(50, None)
        finally:
            release.set()
        assert len({job.result(timeout=10)[0]["pid"] for job in jobs}) == 5
    assert len(store.rules(50, None)) == 1


def test_lifespan_reuses_pool_and_initial_connect_failure_remains_retryable(read_store, monkeypatch):
    _, connections, dsn = read_store
    connect = psycopg2.connect
    attempts = []
    clock = [100.0]
    monkeypatch.setattr(rule_read, "monotonic", lambda: clock[0])

    def fail_once(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise psycopg2.OperationalError("synthetic unavailable")
        return connect(*args, **kwargs)

    monkeypatch.setattr(psycopg2, "connect", fail_once)
    monkeypatch.setenv("N42_DATABASE_DSN", dsn)
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    # This test isolates the read-pool retry lifecycle. Bootstrap's independent
    # startup behavior is covered by test_rule_startup.py.
    monkeypatch.setattr(main, "bootstrap_rules_from_environment", lambda: None)
    application = FastAPI(lifespan=main.lifespan)
    application.include_router(main.health_router, prefix="/api")
    application.include_router(main.rules_router, prefix="/api")
    with TestClient(application) as client:
        assert not attempts
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/v1/rules").status_code == 503
        assert client.get("/api/v1/rules").status_code == 503
        assert len(attempts) == 1
        clock[0] += 3.0
        assert client.get("/api/v1/rules").status_code == 200
        assert client.get("/api/v1/rules/interface_link_flap/revisions").status_code == 200
        assert len(attempts) == 2
        assert len(connections) == 1
    assert connections[0].closed
    assert application.state.rule_read_store is None


def test_pool_is_closed_when_later_startup_fails(read_store, monkeypatch):
    _, connections, dsn = read_store
    monkeypatch.setenv("N42_DATABASE_DSN", dsn)

    @asynccontextmanager
    async def fail_pipeline(application):
        await asyncio.to_thread(application.state.rule_read_store.rules, 50, None)
        raise RuntimeError("synthetic startup failure")
        yield

    monkeypatch.setattr(main, "_pipeline_lifespan", fail_pipeline, raising=False)
    application = FastAPI(lifespan=main.lifespan)
    with pytest.raises(RuntimeError, match="synthetic startup failure"):
        with TestClient(application):
            pytest.fail("startup should fail")
    assert len(connections) == 1 and connections[0].closed
    assert application.state.rule_read_store is None


def test_revision_page_preserves_limit_plus_one_and_c_collation(read_store, isolated_db):
    store, _, _ = read_store
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("UPDATE rules SET enabled=false")
    for number, version in [(38, "10"), (39, "2")]:
        add_registry_rule(isolated_db, number=number, rule_key="interface_link_flap", version=version)
        with isolated_db, isolated_db.cursor() as cursor:
            cursor.execute("UPDATE rules SET enabled=false")
    first = store.revisions("interface_link_flap", 1, None)
    assert [row["version"] for row in first] == ["1", "10"]
    second = store.revisions("interface_link_flap", 1, ["1", str(RULE)])
    assert [row["version"] for row in second] == ["10", "2"]
    last = store.revisions("interface_link_flap", 1, ["2", second[1]["id"]])
    assert last == []


def test_concurrent_cold_reads_fail_fast_then_cool_down_and_recover(monkeypatch):
    entered, release = Event(), Event()
    clock = [100.0]
    attempts = []
    recovered_pool = object()

    def create_pool(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            entered.set()
            assert release.wait(10)
            raise psycopg2.OperationalError("synthetic unavailable")
        return recovered_pool

    monkeypatch.setattr(rule_read, "ThreadedConnectionPool", create_pool)
    monkeypatch.setattr(rule_read, "monotonic", lambda: clock[0])
    store = rule_read.RuleReadStore("unused")

    def unavailable():
        with pytest.raises(rule_read.RuleStoreUnavailable):
            store.rules(50, None)

    with ThreadPoolExecutor(max_workers=11) as executor:
        first = executor.submit(unavailable)
        try:
            assert entered.wait(5)
            followers = [executor.submit(unavailable) for _ in range(10)]
            # These must finish while the initiating connection is still blocked.
            for job in followers:
                job.result(timeout=2)
            assert len(attempts) == 1
        finally:
            release.set()
        first.result(timeout=5)
        for _ in range(10):
            unavailable()
        clock[0] += 2.99
        unavailable()
        assert len(attempts) == 1
        clock[0] += 0.01
        pools = [executor.submit(store._get_pool) for _ in range(10)]
        assert all(job.result(timeout=2) is recovered_pool for job in pools)
        assert len(attempts) == 2


def test_shutdown_during_pool_initialization_closes_late_pool(monkeypatch):
    entered, release = Event(), Event()

    class LatePool:
        closed = False

        def closeall(self):
            self.closed = True

    pool = LatePool()

    def create_pool(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return pool

    monkeypatch.setattr(rule_read, "ThreadedConnectionPool", create_pool)
    store = rule_read.RuleReadStore("unused")
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(store.rules, 50, None)
        try:
            assert entered.wait(5)
            executor.submit(store.close).result(timeout=2)
        finally:
            release.set()
        with pytest.raises(rule_read.RuleStoreUnavailable):
            first.result(timeout=5)
    assert pool.closed
    with pytest.raises(rule_read.RuleStoreUnavailable):
        store.rules(50, None)
