import socket
import time

from fastapi.testclient import TestClient
import pytest

from app.main import create_app
from tests.test_normalization_runtime import MemoryStore

MESSAGE = "<134>Dec 14 12:00:00 lab kernel: test"


def test_lifespan_routes_udp_rest_import_and_tailer_through_raw_first(monkeypatch, tmp_path):
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_UDP_CONSUMER", "true")  # Must not create a competing log consumer.
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "true")
    path = tmp_path / "tail.log"
    path.write_text(MESSAGE + "\n", encoding="utf-8")
    monkeypatch.setenv("N42_FILE_TAILER_PATH", str(path))
    monkeypatch.setenv("N42_FILE_TAILER_FROM_BEGINNING", "true")
    store = MemoryStore()
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    app = create_app(normalization_store_factory=lambda: store)
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert client.post("/api/v1/events/ingest", json={"raw_message": MESSAGE}).status_code == 201
        assert (
            client.post("/api/v1/events/import-file", files={"file": ("test.log", MESSAGE.encode())}).status_code == 200
        )
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(MESSAGE.encode(), ("127.0.0.1", app.state.syslog_receiver.bound_port))
        for _ in range(200):
            if len(store.events) == 4:
                break
            time.sleep(0.01)
        assert len(store.events) == 4
        assert sorted(r.raw.channel for r in store.raws.values()) == ["api", "file", "file", "udp"]
        assert not hasattr(app.state, "udp_consumer")
        health = client.get("/api/pipeline/health")
        assert health.status_code == 200
        assert health.json()["normalized_partial"] == 4


def test_rest_worker_runs_with_udp_disabled(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    store = MemoryStore()
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    app = create_app(normalization_store_factory=lambda: store)
    with TestClient(app, client=("127.0.0.1", 1)) as client:
        assert client.post("/api/v1/events/ingest", json={"raw_message": MESSAGE}).status_code == 201
    assert len(store.events) == 1


def test_size_limits_reject_before_enqueue(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    app = create_app()
    from app.api.ingest import ingest_queue

    while not ingest_queue.empty():
        ingest_queue.get_nowait()
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert client.post("/api/v1/events/ingest", json={"raw_message": "x" * 65536}).status_code == 413
        assert (
            client.post(
                "/api/v1/events/import-file", files={"file": ("big.log", b"x" * (10 * 1024 * 1024 + 1))}
            ).status_code
            == 413
        )
    assert ingest_queue.empty()


def test_chunked_body_limit_and_utf8_byte_limit(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    with TestClient(create_app()) as client:
        response = client.post(
            "/api/v1/events/ingest",
            content=iter([b"x" * (1024 * 1024 + 1)]),
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 413
        assert client.post("/api/v1/events/ingest", json={"raw_message": "\u1ec7" * 22000}).status_code == 413


def test_normalization_and_upstream_batch_writer_are_mutually_exclusive(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_BATCH_WRITER", "true")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    app = create_app(normalization_store_factory=MemoryStore)
    with pytest.raises(ValueError, match="cannot be enabled together"):
        with TestClient(app):
            pass
    assert not hasattr(app.state, "syslog_receiver")


def test_upstream_event_query_routes_remain_registered():
    paths = create_app().openapi()["paths"]
    assert "get" in paths["/api/v1/events"]
    assert "get" in paths["/api/v1/events/{id}"]
