"""Kiểm thử tự động cho N42-111: Liveness, Readiness, bộ đếm pipeline và phục hồi.

Truy vết: FR-12, NFR-08, UC-16, TC-HLT-001..004, TC-ING-016.
"""

import asyncio
from datetime import datetime, timezone
import gc
import json
import socket
import threading
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg2
import pytest

from app.api.ingest import default_ingest_rate_limiter, ingest_metrics, ingest_queue
from app.main import create_app
from app.models.raw_event import RawEvent
from app.pipeline.contracts import EventReceipt
from tests.test_normalization_runtime import MemoryStore

VALID_SYSLOG = "<134>Dec 14 12:00:00 lab-router kernel: interface Gi0/1 up"
FALLBACK_SYSLOG = "not-a-valid-rfc3164-syslog-line"


@pytest.fixture(autouse=True)
def _reset_http_ingest_state():
    default_ingest_rate_limiter.reset()
    ingest_metrics.reset()
    while not ingest_queue.empty():
        ingest_queue.get_nowait()
    yield
    default_ingest_rate_limiter.reset()
    ingest_metrics.reset()
    while not ingest_queue.empty():
        ingest_queue.get_nowait()


class ControllableMemoryStore(MemoryStore):
    """MemoryStore hỗ trợ mô phỏng gián đoạn DB (OperationalError) và tạm giữ worker."""

    def __init__(self):
        super().__init__()
        self.db_outage = threading.Event()
        self.append_gate = threading.Event()
        self.append_gate.set()
        self.append_entered = threading.Event()
        self.finalize_gate = threading.Event()
        self.finalize_gate.set()
        self.finalize_entered = threading.Event()

    def append_raw(self, raw, *, raw_id, scope="live"):
        self.append_entered.set()
        self.append_gate.wait(timeout=5.0)
        if self.db_outage.is_set():
            raise psycopg2.OperationalError("connection refused: postgresql://n42:supersecret@127.0.0.1:5432/n42")
        return super().append_raw(raw, raw_id=raw_id, scope=scope)

    def finalize(self, receipt, mapped):
        self.finalize_entered.set()
        self.finalize_gate.wait(timeout=5.0)
        return super().finalize(receipt, mapped)

    def publish_coverage(self, scope, proof, now):
        if self.db_outage.is_set():
            raise psycopg2.OperationalError("connection refused: postgresql://n42:supersecret@127.0.0.1:5432/n42")
        return super().publish_coverage(scope, proof, now)


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def test_tc_hlt_001_liveness_and_startup_readiness(monkeypatch):
    """TC-HLT-001: Liveness trả 200 độc lập; readiness phân biệt disabled (503) và running (200)."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_ENABLE_NORMALIZATION", "false")

    disabled_app = create_app()
    with TestClient(disabled_app, client=("127.0.0.1", 12345)) as client:
        liveness = client.get("/api/health")
        assert liveness.status_code == 200
        assert liveness.json() == {"status": "UP", "service": "n42-api", "version": "0.1.0"}

        readiness = client.get("/api/pipeline/health")
        assert readiness.status_code == 503
        body = readiness.json()
        assert body["state"] == "disabled"
        assert body["ready"] is False
        assert "NORMALIZATION_DISABLED" in body["unready_reasons"]
        assert body["layers"]["raw"] is None
        assert body["layers"]["event"] is None
        assert body["layers"]["dispatcher"]["measured_in_api_process"] is False

    store = MemoryStore()
    running_app = create_app(normalization_store_factory=lambda: store)
    with TestClient(running_app, client=("127.0.0.1", 12345)) as client:
        liveness = client.get("/api/health")
        assert liveness.status_code == 200
        assert _wait_until(lambda: client.get("/api/pipeline/health").status_code == 200)
        readiness = client.get("/api/pipeline/health")
        assert readiness.status_code == 200
        body = readiness.json()
        assert body["state"] == "running"
        assert body["ready"] is True
        assert body["unready_reasons"] == []
        assert body["components"]["normalization_runtime"]["status"] == "running"
        assert body["layers"]["dispatcher"]["probe_command"] == "python -m app.workers.rule_health"


def test_tc_hlt_002_storage_disruption_and_recovery_no_ram_persisted(monkeypatch):
    """TC-HLT-002: DB gián đoạn -> liveness 200, readiness 503, không báo persisted từ RAM ACK; phục hồi -> 200."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    store = ControllableMemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        # Ban đầu đợi worker hoàn tất khởi động (recovery_complete=True) -> sẵn sàng 200
        assert _wait_until(lambda: client.get("/api/pipeline/health").status_code == 200)

        # Giả lập gián đoạn DB và gửi 1 bản tin REST (nhận 201 RAM ACK)
        store.db_outage.set()
        ingest_resp = client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG})
        assert ingest_resp.status_code == 201

        # Đợi worker thử ghi DB và chuyển trạng thái degraded
        assert _wait_until(lambda: client.get("/api/pipeline/health").status_code == 503)

        # Liveness vẫn UP (200)
        assert client.get("/api/health").status_code == 200

        degraded = client.get("/api/pipeline/health")
        assert degraded.status_code == 503
        body = degraded.json()
        assert body["state"] == "degraded"
        assert body["ready"] is False
        assert "NORMALIZATION_DEGRADED" in body["unready_reasons"]
        assert body["layers"]["event"]["db_retries"] >= 1
        # Không báo persisted chỉ từ ACK RAM
        assert body["routes"]["rest"]["accepted"] == 1
        assert body["routes"]["rest"]["pending"] == 1
        assert body["layers"]["raw"]["committed"] == 0
        assert body["layers"]["event"]["persisted_total"] == 0

        # Phục hồi DB -> readiness quay về 200 và bản tin pending được commit bền vững
        store.db_outage.clear()
        assert _wait_until(
            lambda: (
                client.get("/api/pipeline/health").status_code == 200
                and client.get("/api/pipeline/health").json()["layers"]["raw"]["committed"] == 1
            )
        )
        recovered = client.get("/api/pipeline/health")
        assert recovered.status_code == 200
        rec_body = recovered.json()
        assert rec_body["state"] == "running"
        assert rec_body["ready"] is True
        assert rec_body["unready_reasons"] == []
        assert rec_body["layers"]["raw"]["committed"] == 1
        assert rec_body["layers"]["event"]["persisted_total"] == 1
        assert rec_body["routes"]["rest"]["pending"] == 0
        assert rec_body["layers"]["queue"]["pending"] == 0


def test_nfr_08_queue_full_backpressure_and_recovery(monkeypatch):
    """NFR-08 / TC-ING-016: Queue đầy -> readiness 503 (QUEUE_FULL), REST 503, UDP drop, phục hồi sau drain."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_NORMALIZATION_QUEUE_SIZE", "2")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    store = ControllableMemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        # Chặn worker ở append_raw để giữ 1 item in-flight rồi lấp đầy 2 slot queue
        store.append_gate.clear()
        assert client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG}).status_code == 201
        assert store.append_entered.wait(timeout=3.0)

        assert client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG}).status_code == 201
        assert client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG}).status_code == 201

        # Queue hiện đã đầy (depth == maxsize == 2, tổng pending == 3 tính cả in-flight)
        full_health = client.get("/api/pipeline/health")
        assert full_health.status_code == 503
        full_body = full_health.json()
        assert full_body["ready"] is False
        assert "QUEUE_FULL" in full_body["unready_reasons"]
        assert full_body["layers"]["queue"]["full"] is True
        assert full_body["layers"]["queue"]["depth"] == 2
        assert full_body["layers"]["queue"]["maxsize"] == 2
        assert full_body["layers"]["queue"]["pending"] == 3
        assert full_body["layers"]["raw"]["committed"] == 0

        # TC-ING-016: REST khi queue đầy trả 503, không tăng accepted, tăng rejected
        rejected_rest = client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG})
        assert rejected_rest.status_code == 503
        assert rejected_rest.json()["detail"] == "Ingest queue is full"

        # UDP khi queue đầy tăng udp_queue_full_drops và routes.udp.rejected
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(VALID_SYSLOG.encode(), ("127.0.0.1", app.state.syslog_receiver.bound_port))
        assert _wait_until(
            lambda: client.get("/api/pipeline/health").json()["layers"]["receive"]["udp"]["udp_queue_full_drops"] >= 1
        )
        after_reject = client.get("/api/pipeline/health").json()
        assert after_reject["routes"]["rest"]["accepted"] == 3
        assert after_reject["routes"]["rest"]["rejected"] == 1
        assert after_reject["routes"]["udp"]["accepted"] == 0
        assert after_reject["routes"]["udp"]["rejected"] >= 1

        # Giải phóng worker -> drain xong -> readiness hồi 200 -> nhận mới thành công
        store.append_gate.set()
        assert _wait_until(
            lambda: (
                client.get("/api/pipeline/health").status_code == 200
                and client.get("/api/pipeline/health").json()["layers"]["raw"]["committed"] == 3
            )
        )
        assert client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG}).status_code == 201
        assert _wait_until(lambda: client.get("/api/pipeline/health").json()["layers"]["raw"]["committed"] == 4)
        final_body = client.get("/api/pipeline/health").json()
        assert final_body["ready"] is True
        assert final_body["layers"]["queue"]["full"] is False
        assert final_body["layers"]["queue"]["pending"] == 0


def test_producer_unhealthy_marks_readiness_503(monkeypatch):
    """Khi UDP receiver đang bật nhưng dừng bất ngờ -> readiness trả 503 (PRODUCER_UNHEALTHY)."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert _wait_until(lambda: client.get("/api/pipeline/health").status_code == 200)
        # Giả lập UDP receiver ngừng chạy
        app.state.syslog_receiver._is_running = False
        resp = client.get("/api/pipeline/health")
        assert resp.status_code == 503
        body = resp.json()
        assert body["ready"] is False
        assert "PRODUCER_UNHEALTHY" in body["unready_reasons"]
        assert body["components"]["udp_receiver"]["status"] == "stopped"
        app.state.syslog_receiver._is_running = True


def test_tc_hlt_003_health_payload_sanitizes_secrets_and_errors(monkeypatch):
    """TC-HLT-003: Payload health/readiness chỉ giữ trường allowlist, không lộ DSN/password/token/traceback."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        app.state.normalization_runtime.state = "failed"
        app.state.normalization_runtime.last_error = {
            "type": "OperationalError",
            "stage": "append_raw",
            "code": "CONNECTION_ERROR",
            "dsn": "postgresql://admin:secret_password_123@10.0.0.9:5432/n42",
            "token": "Bearer super_secret_token",
            "traceback": "Traceback (most recent call last): ...",
        }

        liveness_text = json.dumps(client.get("/api/health").json())
        readiness_resp = client.get("/api/pipeline/health")
        assert readiness_resp.status_code == 503
        readiness_json = readiness_resp.json()
        readiness_text = json.dumps(readiness_json)

        assert readiness_json["last_error"] == {
            "type": "OperationalError",
            "stage": "append_raw",
            "code": "CONNECTION_ERROR",
        }
        for forbidden in ("secret_password_123", "super_secret_token", "postgresql://", "Traceback"):
            assert forbidden not in liveness_text
            assert forbidden not in readiness_text


def test_tc_hlt_004_delta_counters_across_all_routes_and_layers(monkeypatch, tmp_path):
    """TC-HLT-004: Đối soát chính xác delta accepted/pending/rejected theo từng tuyến (UDP, REST, File) và từng tầng."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "true")
    tail_file = tmp_path / "tail.log"
    tail_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("N42_FILE_TAILER_PATH", str(tail_file))
    monkeypatch.setenv("N42_FILE_TAILER_FROM_BEGINNING", "true")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")

    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        before = client.get("/api/pipeline/health").json()

        # 1. REST: 2 hợp lệ (1 chuẩn + 1 fallback) + 1 quá cỡ 413 (rejected)
        assert client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG}).status_code == 201
        assert client.post("/api/v1/events/ingest", json={"raw_message": FALLBACK_SYSLOG}).status_code == 201
        assert client.post("/api/v1/events/ingest", json={"raw_message": "x" * 65536}).status_code == 413

        # 2. File Import: 2 dòng hợp lệ + 1 dòng trắng (rejected)
        import_payload = f"{VALID_SYSLOG}\n   \n{FALLBACK_SYSLOG}\n".encode("utf-8")
        imp = client.post("/api/v1/events/import-file", files={"file": ("batch.log", import_payload)})
        assert imp.status_code == 200
        assert imp.json() == {"total": 3, "success": 2, "failed": 1, "error_lines": [2]}

        # 3. UDP: 2 datagram hợp lệ + 1 datagram rỗng (rejected/dropped)
        udp_port = app.state.syslog_receiver.bound_port
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(VALID_SYSLOG.encode(), ("127.0.0.1", udp_port))
            sock.sendto(FALLBACK_SYSLOG.encode(), ("127.0.0.1", udp_port))
            sock.sendto(b"", ("127.0.0.1", udp_port))

        # 4. File Tailer: ghi thêm 1 dòng hợp lệ
        with tail_file.open("a", encoding="utf-8") as handle:
            handle.write(VALID_SYSLOG + "\n")

        # Tổng accepted kỳ vọng đi qua pipeline: 2 (REST) + 2 (File Import) + 2 (UDP) + 1 (File Tailer) = 7
        assert _wait_until(
            lambda: (
                client.get("/api/pipeline/health").json()["layers"]["raw"]["committed"]
                - before["layers"]["raw"]["committed"]
                == 7
                and client.get("/api/pipeline/health").json()["layers"]["queue"]["pending"] == 0
                and client.get("/api/pipeline/health").json()["routes"]["udp"]["rejected"]
                - before["routes"]["udp"]["rejected"]
                >= 1
            )
        )

        after = client.get("/api/pipeline/health").json()

        # Đối soát tuyến REST
        assert after["routes"]["rest"]["accepted"] - before["routes"]["rest"]["accepted"] == 2
        assert after["routes"]["rest"]["rejected"] - before["routes"]["rest"]["rejected"] == 1
        assert after["routes"]["rest"]["pending"] == 0

        # Đối soát tuyến File Import
        assert after["routes"]["file_import"]["accepted"] - before["routes"]["file_import"]["accepted"] == 2
        assert after["routes"]["file_import"]["rejected"] - before["routes"]["file_import"]["rejected"] == 1
        assert after["routes"]["file_import"]["pending"] == 0

        # Đối soát tuyến UDP
        assert after["routes"]["udp"]["accepted"] - before["routes"]["udp"]["accepted"] == 2
        assert after["routes"]["udp"]["rejected"] - before["routes"]["udp"]["rejected"] == 1
        assert after["routes"]["udp"]["pending"] == 0

        # Đối soát tuyến File Tailer
        assert after["routes"]["file_tailer"]["accepted"] - before["routes"]["file_tailer"]["accepted"] == 1
        assert after["routes"]["file_tailer"]["rejected"] - before["routes"]["file_tailer"]["rejected"] == 0
        assert after["routes"]["file_tailer"]["pending"] == 0

        # Đối soát tầng Raw & Event (4 mẫu hợp lệ -> persisted_total=4, 3 mẫu fallback -> normalized_failed=3)
        delta_raw = after["layers"]["raw"]["committed"] - before["layers"]["raw"]["committed"]
        delta_persisted = after["layers"]["event"]["persisted_total"] - before["layers"]["event"]["persisted_total"]
        delta_failed = after["layers"]["event"]["normalized_failed"] - before["layers"]["event"]["normalized_failed"]
        assert delta_raw == 7
        assert delta_persisted == 4
        assert delta_failed == 3
        assert delta_persisted + delta_failed == delta_raw
        assert after["layers"]["queue"]["pending"] == 0


def test_adv1_no_double_count_pending_between_file_import_and_file_tailer(monkeypatch):
    """ADV1: Khi file_tailer tắt và file_import đang pending -> không double-count sang file_tailer."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "false")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    store = ControllableMemoryStore()
    store.append_gate.clear()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert _wait_until(lambda: client.get("/api/pipeline/health").status_code == 200)
        payload = f"{VALID_SYSLOG}\n{VALID_SYSLOG}\n{VALID_SYSLOG}\n".encode("utf-8")
        resp = client.post("/api/v1/events/import-file", files={"file": ("three.log", payload)})
        assert resp.status_code == 200
        assert store.append_entered.wait(timeout=3.0)

        health = client.get("/api/pipeline/health").json()
        assert health["routes"]["file_tailer"]["enabled"] is False
        assert health["routes"]["file_tailer"]["pending"] == 0
        assert health["routes"]["file_import"]["pending"] == 3
        assert health["layers"]["queue"]["pending"] == 3
        assert sum(r["pending"] for r in health["routes"].values()) == health["layers"]["queue"]["pending"]

        store.append_gate.set()
        assert _wait_until(lambda: client.get("/api/pipeline/health").json()["layers"]["queue"]["pending"] == 0)


def test_adv4_starting_readiness_503_while_draining_pending_recovery(monkeypatch):
    """ADV4: Khi worker đang drain pending sau restart (recovery_complete=False) -> readiness 503 STARTING."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    store = ControllableMemoryStore()
    store.finalize_gate.clear()
    raw_id = uuid4()
    raw = RawEvent(
        payload=VALID_SYSLOG.encode("utf-8"),
        source_ip="127.0.0.1",
        received_at=datetime.now(timezone.utc),
        channel="api",
    )
    store.raws[raw_id] = EventReceipt(raw_id=raw_id, received_at=raw.received_at, scope="live", raw=raw)

    app = create_app(normalization_store_factory=lambda: store)
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert store.finalize_entered.wait(timeout=3.0)
        starting = client.get("/api/pipeline/health")
        assert starting.status_code == 503
        body = starting.json()
        assert body["ready"] is False
        assert body["state"] == "starting"
        assert body["recovery_complete"] is False
        assert "NORMALIZATION_STARTING" in body["unready_reasons"]
        assert body["components"]["normalization_runtime"]["status"] == "starting"

        store.finalize_gate.set()
        assert _wait_until(lambda: client.get("/api/pipeline/health").status_code == 200)
        recovered = client.get("/api/pipeline/health").json()
        assert recovered["ready"] is True
        assert recovered["state"] == "running"
        assert recovered["recovery_complete"] is True
        assert recovered["unready_reasons"] == []


def test_adv2_file_import_rejected_includes_file_level_rejections(monkeypatch):
    """ADV2: Request import-file bị chặn cấp file (Path Traversal 400) phải phản ánh ở routes.file_import.rejected."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        resp = client.post("/api/v1/events/import-file", files={"file": ("../etc/passwd", b"hello\n")})
        assert resp.status_code == 400

        body = client.get("/api/pipeline/health").json()
        assert body["layers"]["receive"]["file_import"]["import_requests_rejected_total"] == 1
        assert body["routes"]["file_import"]["rejected_requests"] == 1
        assert body["routes"]["file_import"]["rejected_lines"] == 0
        assert body["routes"]["file_import"]["rejected"] == 1


def test_adv3_rest_rejected_counts_rate_limit_429_and_middleware_413(monkeypatch):
    """ADV3 & ADV3B: routes.rest.rejected đếm đủ cả 429 (rate limit) và 413 từ IngestBodyLimit middleware."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "1")
    monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "60")
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        r1 = client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG})
        assert r1.status_code == 201
        r2 = client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG})
        assert r2.status_code == 429
        r3 = client.post(
            "/api/v1/events/ingest",
            content=b"x" * (1024 * 1024 + 10),
            headers={"content-type": "application/json"},
        )
        assert r3.status_code == 413

        body = client.get("/api/pipeline/health").json()
        rest_layer = body["layers"]["receive"]["rest"]
        assert rest_layer["ingest_requests_total"] == 3
        assert rest_layer["ingest_accepted_total"] == 1
        assert rest_layer["ingest_rejected_rate_limited_total"] == 1
        assert rest_layer["ingest_rejected_payload_too_large_total"] == 1
        assert body["routes"]["rest"]["accepted"] == 1
        assert body["routes"]["rest"]["rejected"] == 2


def test_adv5_disabled_normalization_reports_pending_producer_and_queue_full(monkeypatch):
    """ADV5: Khi normalization tắt vẫn báo đủ routes.*.pending, PRODUCER_UNHEALTHY và QUEUE_FULL."""
    monkeypatch.setenv("N42_ENABLE_NORMALIZATION", "false")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    app = create_app()

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        app.state.ingest_queue = asyncio.Queue(maxsize=1)
        assert client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG}).status_code == 201
        app.state.syslog_receiver._is_running = False

        resp = client.get("/api/pipeline/health")
        assert resp.status_code == 503
        body = resp.json()
        assert body["ready"] is False
        assert "NORMALIZATION_DISABLED" in body["unready_reasons"]
        assert "PRODUCER_UNHEALTHY" in body["unready_reasons"]
        assert "QUEUE_FULL" in body["unready_reasons"]
        assert body["routes"]["rest"]["pending"] == 1
        assert body["layers"]["queue"]["pending"] == 1
        assert body["layers"]["queue"]["full"] is True
        app.state.syslog_receiver._is_running = True


def test_chaos4_rest_rejected_counts_auth_401_403_and_validation_422(monkeypatch):
    """CHAOS 4: routes.rest.rejected đếm đủ lỗi auth (401/403) và schema validation (422) đối xứng với UDP."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_REQUIRE_REST_DEVICE_AUTH", "true")
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    class _FakeDisabledDevice:
        device_id = uuid4()
        status = "disabled"
        channels = ("api",)

    class _FakeDeviceCache:
        def token_device(self, token):
            if token == "disabled-token":
                return _FakeDisabledDevice()
            return None

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        app.state.device_registry_cache = _FakeDeviceCache()
        # 1. Thiếu token -> 401
        assert client.post("/api/v1/events/ingest", json={"raw_message": VALID_SYSLOG}).status_code == 401
        # 2. Sai token -> 401
        assert (
            client.post(
                "/api/v1/events/ingest",
                json={"raw_message": VALID_SYSLOG},
                headers={"X-Device-Token": "wrong-token"},
            ).status_code
            == 401
        )
        # 3. Thiết bị bị khóa -> 403
        assert (
            client.post(
                "/api/v1/events/ingest",
                json={"raw_message": VALID_SYSLOG},
                headers={"X-Device-Token": "disabled-token"},
            ).status_code
            == 403
        )
        # 4. Thiếu field bắt buộc raw_message -> 422
        assert client.post("/api/v1/events/ingest", json={}).status_code == 422

        body = client.get("/api/pipeline/health").json()
        rest_layer = body["layers"]["receive"]["rest"]
        assert rest_layer["ingest_requests_total"] == 4
        assert rest_layer["ingest_accepted_total"] == 0
        assert rest_layer["ingest_rejected_auth_total"] == 3
        assert rest_layer["ingest_rejected_validation_total"] == 1
        assert body["routes"]["rest"]["accepted"] == 0
        assert body["routes"]["rest"]["rejected"] == 4


def test_adv_c_disabled_normalization_separate_udp_queue_full_marks_queue_full(monkeypatch):
    """ADV_C: Khi normalization tắt và UDP queue riêng bị đầy -> phải báo QUEUE_FULL và layers.queue.full=True."""
    monkeypatch.setenv("N42_ENABLE_NORMALIZATION", "false")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_UDP_QUEUE_SIZE", "1")
    app = create_app()

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(VALID_SYSLOG.encode("utf-8"), ("127.0.0.1", app.state.syslog_receiver.bound_port))
        assert _wait_until(lambda: app.state.syslog_receiver.queue.qsize() == 1)

        resp = client.get("/api/pipeline/health")
        assert resp.status_code == 503
        body = resp.json()
        assert "NORMALIZATION_DISABLED" in body["unready_reasons"]
        assert "QUEUE_FULL" in body["unready_reasons"]
        assert body["layers"]["queue"]["full"] is True
        assert body["routes"]["udp"]["pending"] == 1


def test_adv_g_disabled_normalization_file_import_vs_file_tailer_pending_separated(monkeypatch, tmp_path):
    """ADV_G: Khi normalization tắt + bật FileTailer -> pending của file_import và file_tailer tách bạch."""
    monkeypatch.setenv("N42_ENABLE_NORMALIZATION", "false")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "true")
    tail_file = tmp_path / "tail.log"
    tail_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("N42_FILE_TAILER_PATH", str(tail_file))
    monkeypatch.setenv("N42_FILE_TAILER_FROM_BEGINNING", "true")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    app = create_app()

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        # 2 dòng qua /import-file
        imp = client.post(
            "/api/v1/events/import-file",
            files={"file": ("batch.log", f"{VALID_SYSLOG}\n{VALID_SYSLOG}\n".encode("utf-8"))},
        )
        assert imp.status_code == 200
        # 1 dòng qua FileTailer
        with tail_file.open("a", encoding="utf-8") as handle:
            handle.write(VALID_SYSLOG + "\n")
        assert _wait_until(lambda: ingest_queue.qsize() == 3)

        body = client.get("/api/pipeline/health").json()
        assert body["routes"]["file_import"]["pending"] == 2
        assert body["routes"]["file_tailer"]["pending"] == 1
        assert body["layers"]["queue"]["pending"] == 3
        assert sum(r["pending"] for r in body["routes"].values()) == 3


def test_import_file_emits_exact_raw_event_class_no_receipt_collision(monkeypatch):
    """Đảm bảo /import-file luôn phát RawEvent thuần (không subclass) để khớp NormalizationStore.append_raw."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert _wait_until(lambda: client.get("/api/pipeline/health").status_code == 200)
        resp = client.post("/api/v1/events/import-file", files={"file": ("ok.log", (VALID_SYSLOG + "\n").encode())})
        assert resp.status_code == 200
        assert _wait_until(lambda: len(store.raws) == 1)

        receipt = next(iter(store.raws.values()))
        reconstructed = RawEvent(
            payload=receipt.raw.payload,
            source_ip=receipt.raw.source_ip,
            received_at=receipt.raw.received_at,
            channel=receipt.raw.channel,
            payload_truncated=receipt.raw.payload_truncated,
            original_payload_size=receipt.raw.original_payload_size,
        )
        assert type(receipt.raw) is RawEvent
        assert receipt.raw == reconstructed


def test_import_file_403_admin_dependency_counts_rejected_request(monkeypatch):
    """L3_2A: /import-file bị chặn 403 ở Depends(require_admin_actor) vẫn tăng import_requests_rejected_total."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "false")
    monkeypatch.delenv("N42_LAB_OPERATOR_TOKEN", raising=False)
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        resp = client.post("/api/v1/events/import-file", files={"file": ("denied.log", (VALID_SYSLOG + "\n").encode())})
        assert resp.status_code == 403

        body = client.get("/api/pipeline/health").json()
        assert body["layers"]["receive"]["file_import"]["import_requests_total"] == 1
        assert body["layers"]["receive"]["file_import"]["import_requests_rejected_total"] == 1
        assert body["routes"]["file_import"]["rejected_requests"] == 1
        assert body["routes"]["file_import"]["rejected"] == 1


def test_file_tailer_oversized_line_rejected_counted_once(monkeypatch, tmp_path):
    """PR #74 fix 1: Gửi 1 dòng quá cỡ vào FileTailer -> routes.file_tailer.rejected chỉ tăng 1 (không cộng trùng)."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "true")
    tail_file = tmp_path / "oversized_tail.log"
    tail_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("N42_FILE_TAILER_PATH", str(tail_file))
    monkeypatch.setenv("N42_FILE_TAILER_FROM_BEGINNING", "true")
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert _wait_until(lambda: client.get("/api/pipeline/health").status_code == 200)
        before = client.get("/api/pipeline/health").json()

        # Ghi 1 dòng vượt quá DEFAULT_MAX_LINE_LENGTH (65536 bytes) và 1 dòng hợp lệ
        oversized_line = ("A" * 70_000) + "\n"
        with tail_file.open("a", encoding="utf-8") as handle:
            handle.write(oversized_line)
            handle.write(VALID_SYSLOG + "\n")

        assert _wait_until(
            lambda: (
                client.get("/api/pipeline/health").json()["layers"]["receive"]["file_tailer"]["oversized_lines_dropped"]
                == 1
                and client.get("/api/pipeline/health").json()["layers"]["raw"]["committed"] == 1
            )
        )
        after = client.get("/api/pipeline/health").json()
        tailer_layer = after["layers"]["receive"]["file_tailer"]
        assert tailer_layer["dropped_lines"] == 1
        assert tailer_layer["oversized_lines_dropped"] == 1
        assert after["routes"]["file_tailer"]["rejected"] - before["routes"]["file_tailer"]["rejected"] == 1
        assert after["routes"]["file_tailer"]["oversized_lines_dropped"] == 1
        assert after["routes"]["file_tailer"]["accepted"] - before["routes"]["file_tailer"]["accepted"] == 1


def test_disabled_normalization_drain_between_snapshots_preserves_route_isolation(monkeypatch, tmp_path):
    """PR #74 fix 2: Xả hàng đợi giữa 2 lần lấy snapshot khi cả file_import & file_tailer chạy -> không gán nhầm."""
    monkeypatch.setenv("N42_ENABLE_NORMALIZATION", "false")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "true")
    tail_file = tmp_path / "interleaved_tail.log"
    tail_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("N42_FILE_TAILER_PATH", str(tail_file))
    monkeypatch.setenv("N42_FILE_TAILER_FROM_BEGINNING", "true")
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
    app = create_app()

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        # 1. Nạp 2 dòng qua /import-file và xả sạch trước khi gọi health (kích hoạt thu hồi/tái sử dụng bộ nhớ)
        imp = client.post(
            "/api/v1/events/import-file",
            files={"file": ("batch1.log", f"{VALID_SYSLOG}\n{VALID_SYSLOG}\n".encode("utf-8"))},
        )
        assert imp.status_code == 200
        assert ingest_queue.qsize() == 2
        drained_first = [ingest_queue.get_nowait(), ingest_queue.get_nowait()]
        assert all(type(item) is RawEvent for item in drained_first)
        drained_first.clear()
        gc.collect()

        # 2. Nạp 2 dòng mới từ FileTailer rồi mới chụp snapshot đầu tiên
        with tail_file.open("a", encoding="utf-8") as handle:
            handle.write(VALID_SYSLOG + "\n")
            handle.write(VALID_SYSLOG + "\n")
        assert _wait_until(lambda: ingest_queue.qsize() == 2)

        snap1 = client.get("/api/pipeline/health").json()
        assert snap1["routes"]["file_import"]["pending"] == 0
        assert snap1["routes"]["file_tailer"]["pending"] == 2
        assert snap1["layers"]["queue"]["pending"] == 2

        # 3. Xen kẽ thêm 1 dòng từ /import-file, xả 1 mục cũ nhất (của file_tailer), rồi chụp snapshot thứ hai
        imp2 = client.post(
            "/api/v1/events/import-file",
            files={"file": ("batch2.log", (VALID_SYSLOG + "\n").encode("utf-8"))},
        )
        assert imp2.status_code == 200
        popped = ingest_queue.get_nowait()
        assert type(popped) is RawEvent

        snap2 = client.get("/api/pipeline/health").json()
        assert snap2["routes"]["file_tailer"]["pending"] == 1
        assert snap2["routes"]["file_import"]["pending"] == 1
        assert snap2["layers"]["queue"]["pending"] == 2
        assert sum(r["pending"] for r in snap2["routes"].values()) == 2

        # 4. Xả nốt toàn bộ hàng đợi -> pending về 0
        while not ingest_queue.empty():
            ingest_queue.get_nowait()
        snap3 = client.get("/api/pipeline/health").json()
        assert snap3["routes"]["file_tailer"]["pending"] == 0
        assert snap3["routes"]["file_import"]["pending"] == 0
        assert snap3["layers"]["queue"]["pending"] == 0


def test_udp_socket_errors_do_not_increment_rejected(monkeypatch):
    """PR #74 rev2: Lỗi socket / mất kết nối UDP chỉ tăng socket_errors, không cộng vào routes.udp.rejected."""
    from types import SimpleNamespace
    from app.api.pipeline_health import _build_receive_and_routes
    from app.receiver.metrics import ReceiverMetrics

    # 1. Kiểm tra trực tiếp hàm tổng hợp với udp_socket_errors=1 và udp_errors=1, không có datagram bị từ chối
    metrics = ReceiverMetrics(udp_errors=1, udp_socket_errors=1)
    fake_request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                syslog_receiver=SimpleNamespace(metrics=metrics, is_running=True),
                file_tailer=None,
                batch_writer=None,
                ingest_metrics=ingest_metrics,
            )
        )
    )
    receive_layer, routes, _ = _build_receive_and_routes(fake_request, {})
    assert receive_layer["udp"]["udp_socket_errors"] == 1
    assert receive_layer["udp"]["udp_errors"] == 1
    assert routes["udp"]["socket_errors"] == 1
    assert routes["udp"]["processing_errors"] == 1
    assert routes["udp"]["rejected"] == 0

    # 2. Kiểm tra qua API /api/pipeline/health khi gọi error_received() và connection_lost() trên protocol thật
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert _wait_until(lambda: client.get("/api/pipeline/health").status_code == 200)
        proto = app.state.syslog_receiver.protocol
        proto.error_received(OSError("simulated UDP socket error"))
        proto.connection_lost(OSError("simulated UDP connection lost"))

        body = client.get("/api/pipeline/health").json()
        assert body["layers"]["receive"]["udp"]["udp_socket_errors"] == 2
        assert body["layers"]["receive"]["udp"]["udp_errors"] == 0
        assert body["routes"]["udp"]["socket_errors"] == 2
        assert body["routes"]["udp"]["processing_errors"] == 0
        assert body["routes"]["udp"]["rejected"] == 0
        assert body["routes"]["udp"]["accepted"] == 0


def test_udp_truly_rejected_datagram_increments_rejected_by_one(monkeypatch):
    """PR #74 rev2: Một datagram thực sự bị từ chối chỉ tăng routes.udp.rejected đúng 1, socket_errors giữ 0."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert _wait_until(lambda: client.get("/api/pipeline/health").status_code == 200)
        before = client.get("/api/pipeline/health").json()

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"", ("127.0.0.1", app.state.syslog_receiver.bound_port))

        assert _wait_until(lambda: client.get("/api/pipeline/health").json()["routes"]["udp"]["rejected"] == 1)
        after = client.get("/api/pipeline/health").json()
        assert after["routes"]["udp"]["rejected"] - before["routes"]["udp"]["rejected"] == 1
        assert after["routes"]["udp"]["socket_errors"] == 0
        assert after["layers"]["receive"]["udp"]["udp_socket_errors"] == 0
        assert after["layers"]["receive"]["udp"]["udp_dropped_empty"] == 1


def test_disabled_normalization_stopped_batch_writer_marks_unready_reason(monkeypatch):
    """HUNT 4: Khi N42_ENABLE_NORMALIZATION=false và batch_writer bị dừng -> gắn BATCH_WRITER_STOPPED."""
    from types import SimpleNamespace

    monkeypatch.setenv("N42_ENABLE_NORMALIZATION", "false")
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    app = create_app()

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        app.state.batch_writer = SimpleNamespace(is_running=False)
        resp = client.get("/api/pipeline/health")
        assert resp.status_code == 503
        body = resp.json()
        assert body["components"]["batch_writer"] == {"enabled": True, "status": "stopped"}
        assert "NORMALIZATION_DISABLED" in body["unready_reasons"]
        assert "BATCH_WRITER_STOPPED" in body["unready_reasons"]


@pytest.mark.asyncio
async def test_n42_12_udp_check_pass_when_all_packets_received_without_errors():
    """PR #74 rev3 ca 1: n42_12_udp_check nhận đủ gói và không có lỗi -> PASS, tách riêng socket/datagram errors."""
    from tools import n42_12_udp_check

    case = {"parser": "rfc3164", "source_ip": "10.10.1.1", "raw": VALID_SYSLOG}
    result = await n42_12_udp_check.check_case("udp-ok", case)
    recv = result["receiver"]
    assert recv["status"] == "PASS"
    assert recv["sent_datagrams"] == 1
    assert recv["received_datagrams"] == 1
    assert recv["rejected_datagrams"] == 0
    assert recv["rejected_unregistered_ip"] == 0
    assert recv["rejected_disabled_device"] == 0
    assert recv["truncated_datagrams"] == 0
    assert recv["datagram_errors"] == 0
    assert recv["receiver_errors"] == 0
    assert recv["socket_errors"] == 0


@pytest.mark.asyncio
async def test_n42_12_udp_check_fails_when_all_packets_received_but_socket_error_occurs(monkeypatch):
    """PR #74 rev3 ca 2: Nhận đủ gói nhưng có 1 lỗi socket -> n42_12_udp_check PHẢI FAIL (không được báo PASS)."""
    from app.receiver.server import SyslogReceiverServer
    from tools import n42_12_udp_check

    class _SocketErrorAfterReceiveServer(SyslogReceiverServer):
        async def start(self) -> None:
            await super().start()
            orig_get = self.queue.get

            async def _get_and_inject_socket_error():
                item = await orig_get()
                self.protocol.error_received(OSError("simulated UDP socket error"))
                return item

            self.queue.get = _get_and_inject_socket_error  # type: ignore[method-assign]

    monkeypatch.setattr(n42_12_udp_check, "SyslogReceiverServer", _SocketErrorAfterReceiveServer)
    case = {"parser": "rfc3164", "source_ip": "10.10.1.1", "raw": VALID_SYSLOG}

    with pytest.raises(RuntimeError, match=r"datagram_errors=0, socket_errors=1"):
        await n42_12_udp_check.check_case("udp-socket-err", case)


def test_n42_12_udp_check_fails_on_rejected_datagram_and_separates_error_types():
    """PR #74 rev3 ca 3: Một datagram bị từ chối hoặc lỗi xử lý datagram làm FAIL và tách rõ từng bộ đếm."""
    from app.receiver.metrics import ReceiverMetrics
    from tools.n42_12_udp_check import evaluate_receiver_metrics

    rejected_metrics = ReceiverMetrics(udp_received_total=1, udp_dropped_empty=1)
    with pytest.raises(RuntimeError, match=r"rejected_datagrams=1, datagram_errors=0, socket_errors=0"):
        evaluate_receiver_metrics("udp-rejected", 1, True, rejected_metrics)

    datagram_err_metrics = ReceiverMetrics(udp_received_total=1, udp_errors=1)
    with pytest.raises(RuntimeError, match=r"rejected_datagrams=0, datagram_errors=1, socket_errors=0"):
        evaluate_receiver_metrics("udp-datagram-err", 1, True, datagram_err_metrics)


@pytest.mark.asyncio
async def test_udp_buffer_benchmark_separates_socket_errors_and_preserves_datagram_reconciliation(monkeypatch):
    """PR #74 rev3: udp_buffer_benchmark hiển thị lỗi socket riêng và giữ đúng đối soát datagram."""
    from app.receiver.server import SyslogReceiverServer
    from tools import udp_buffer_benchmark as bench

    class _BenchmarkSocketErrorServer(SyslogReceiverServer):
        async def start(self) -> None:
            await super().start()
            self.protocol.error_received(OSError("simulated socket error during benchmark"))

    monkeypatch.setattr(bench, "SyslogReceiverServer", _BenchmarkSocketErrorServer)
    result = await bench.run_single_benchmark(
        label="SocketErr-Isolation",
        so_rcvbuf=262144,
        queue_size=100,
        count=5,
        rate_pps=0,
        payload_bytes=0,
        consumer_delay_ms=0.0,
        drain_timeout_sec=1.0,
    )
    assert result.sent_count == 5
    assert result.udp_received_total == 5
    assert result.udp_enqueued_total == 5
    assert result.missing_ids_count == 0
    assert result.udp_errors == 0
    assert result.udp_socket_errors == 1

    report = bench.format_markdown_report([result], count=5, payload_bytes=0)
    assert "Lỗi socket" in report
    assert "Lỗi xử lý" in report
    assert "udp_socket_errors" in report


def test_n42_12_udp_check_fails_on_enqueued_mismatch_or_truncated_datagram():
    """evaluate_receiver_metrics phải FAIL khi udp_enqueued_total != expected_count hoặc udp_truncated_total > 0."""
    from app.receiver.metrics import ReceiverMetrics
    from tools.n42_12_udp_check import evaluate_receiver_metrics

    not_enqueued = ReceiverMetrics(udp_received_total=1, udp_enqueued_total=0)
    with pytest.raises(RuntimeError, match=r"enqueued=0, expected=1"):
        evaluate_receiver_metrics("udp-not-enqueued", 1, True, not_enqueued)

    truncated = ReceiverMetrics(udp_received_total=1, udp_enqueued_total=1, udp_truncated_total=1)
    with pytest.raises(RuntimeError, match=r"truncated=1"):
        evaluate_receiver_metrics("udp-truncated", 1, True, truncated)


def test_invalid_content_length_400_counts_as_rejected_on_rest_and_import_file(monkeypatch):
    """IngestBodyLimit trả 400 Invalid Content-Length phải ghi nhận vào routes.rest.rejected và file_import."""
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    store = MemoryStore()
    app = create_app(normalization_store_factory=lambda: store)

    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        r_rest = client.post(
            "/api/v1/events/ingest",
            content=b"{}",
            headers={"content-type": "application/json", "content-length": "not-int"},
        )
        assert r_rest.status_code == 400
        assert r_rest.json()["detail"] == "Invalid Content-Length"

        r_imp = client.post(
            "/api/v1/events/import-file",
            content=b"abc",
            headers={"content-type": "text/plain", "content-length": "abc"},
        )
        assert r_imp.status_code == 400
        assert r_imp.json()["detail"] == "Invalid Content-Length"

        body = client.get("/api/pipeline/health").json()
        assert body["layers"]["receive"]["rest"]["ingest_requests_total"] == 1
        assert body["layers"]["receive"]["rest"]["ingest_rejected_validation_total"] == 1
        assert body["routes"]["rest"]["rejected"] == 1
        assert body["layers"]["receive"]["file_import"]["import_requests_total"] == 1
        assert body["layers"]["receive"]["file_import"]["import_requests_rejected_total"] == 1
        assert body["routes"]["file_import"]["rejected_requests"] == 1
        assert body["routes"]["file_import"]["rejected"] == 1


def test_udp_expired_device_cache_keeps_sub_buckets_aligned_with_protocol():
    """Khi DeviceRegistryCache hết hạn với IP của thiết bị disabled -> protocol và cache cùng đếm unregistered."""
    from types import SimpleNamespace
    from app.pipeline.device_cache import DeviceRegistryCache, RegistrySnapshot
    from app.receiver.metrics import ReceiverMetrics
    from app.receiver.protocol import SyslogUDPProtocol

    cache = DeviceRegistryCache(SimpleNamespace(), refresh_seconds=5.0, max_stale_seconds=0.01)
    cache._snapshot = RegistrySnapshot(
        by_id={},
        by_active_udp_ip={},
        by_hostname={},
        by_token_hash={},
        disabled_or_non_udp_ips={"10.9.9.9"},
        loaded_at=datetime.now(timezone.utc),
    )
    cache._last_success_monotonic = time.monotonic() - 10.0  # Hết hạn (expired)

    metrics = ReceiverMetrics()
    proto = SyslogUDPProtocol(queue=asyncio.Queue(maxsize=10), metrics=metrics, device_cache=cache)
    proto.datagram_received(VALID_SYSLOG.encode("utf-8"), ("10.9.9.9", 5514))

    assert cache.rejected_unregistered_ip == 1
    assert cache.rejected_disabled_device == 0
    assert metrics.udp_rejected_unregistered_ip == 1
    assert metrics.udp_rejected_disabled_device == 0

    # Minimal device_cache stub chỉ có authorize_udp (không có .snapshot) không được ném AttributeError
    minimal_metrics = ReceiverMetrics()
    minimal_proto = SyslogUDPProtocol(
        queue=asyncio.Queue(maxsize=10),
        metrics=minimal_metrics,
        device_cache=SimpleNamespace(authorize_udp=lambda _ip: False),
    )
    minimal_proto.datagram_received(VALID_SYSLOG.encode("utf-8"), ("10.9.9.10", 5514))
    assert minimal_metrics.udp_rejected_unregistered_ip == 1
    assert minimal_metrics.udp_errors == 0


@pytest.mark.asyncio
async def test_ingest_body_limit_rejects_underscore_plus_and_duplicate_content_length():
    """IngestBodyLimit từ chối Content-Length kiểu '1_0', '+5' hoặc trùng lặp header -> 400 và đếm rejected."""
    from app.api.ingest_limits import IngestBodyLimit

    called = False

    async def _dummy_app(scope, receive, send):
        nonlocal called
        called = True

    middleware = IngestBodyLimit(_dummy_app)

    for headers in (
        [(b"content-length", b"1_0")],
        [(b"content-length", b"+5")],
        [(b"content-length", b"10\x0b")],
        [(b"content-length", b"10\x0c")],
        [(b"content-length", b"5"), (b"content-length", b"5")],
    ):
        responses = []

        async def _send(msg):
            responses.append(msg)

        async def _receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        scope = {"type": "http", "method": "POST", "path": "/api/v1/events/ingest", "headers": headers}
        await middleware(scope, _receive, _send)
        assert responses[0]["status"] == 400

    assert called is False
    assert ingest_metrics.ingest_requests_total == 5
    assert ingest_metrics.ingest_rejected_validation_total == 5


def test_n42_12_udp_check_main_creates_missing_parent_directory(monkeypatch, tmp_path):
    """CLI n42_12_udp_check --report tự tạo thư mục cha nếu chưa tồn tại (tránh FileNotFoundError)."""
    import sys
    from tools import n42_12_udp_check

    async def _fake_run_checks():
        return '{"status":"PASS"}\n'

    target = tmp_path / "missing_dir" / "nested" / "n42_12_udp_check.jsonl"
    monkeypatch.setattr(n42_12_udp_check, "run_checks", _fake_run_checks)
    monkeypatch.setattr(sys, "argv", ["n42_12_udp_check", "--report", str(target)])
    n42_12_udp_check.main()
    assert target.read_text(encoding="utf-8") == '{"status":"PASS"}\n'
