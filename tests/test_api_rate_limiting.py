"""Kiểm thử giới hạn tốc độ tiếp nhận API (Rate Limiting - N42-40 / TC-SEC-007)."""

import asyncio
from datetime import datetime, timezone
import time

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
import httpx
import pytest

from app.api.ingest import default_ingest_rate_limiter, ingest_metrics, ingest_queue
from app.api.rate_limiter import (
    MIN_RATE_LIMIT_WINDOW_SECONDS,
    InMemoryRateLimiter,
    RateLimitConfig,
    RateLimitHeaderMiddleware,
    create_rate_limit_dependency,
    summarize_bucket_count,
)
from app.main import create_app
from app.models.raw_event import RawEvent


class _FakeClock:
    """Đồng hồ đơn điệu giả lập phục vụ kiểm thử cửa sổ thời gian không cần sleep."""

    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


@pytest.fixture(autouse=True)
def _clean_ingest_state():
    """Đảm bảo hàng đợi và bộ đếm sạch trước và sau mỗi test."""
    while not ingest_queue.empty():
        ingest_queue.get_nowait()
    default_ingest_rate_limiter.reset()
    ingest_metrics.reset()
    yield
    while not ingest_queue.empty():
        ingest_queue.get_nowait()
    default_ingest_rate_limiter.reset()
    ingest_metrics.reset()


class TestRateLimitConfigValidation:
    """Kiểm tra validation cấu hình biên cho RateLimitConfig."""

    def test_rejects_invalid_config_values(self) -> None:
        with pytest.raises(ValueError):
            RateLimitConfig(enabled="true")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            RateLimitConfig(max_requests=0)
        with pytest.raises(ValueError):
            RateLimitConfig(max_requests=True)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            RateLimitConfig(window_seconds=0.0)
        with pytest.raises(ValueError):
            RateLimitConfig(window_seconds=1e-323)
        with pytest.raises(ValueError):
            RateLimitConfig(window_seconds=MIN_RATE_LIMIT_WINDOW_SECONDS / 10)
        with pytest.raises(ValueError):
            RateLimitConfig(window_seconds=-1.0)
        with pytest.raises(ValueError):
            RateLimitConfig(window_seconds=float("nan"))
        with pytest.raises(ValueError):
            RateLimitConfig(window_seconds=float("inf"))
        with pytest.raises(ValueError):
            RateLimitConfig(window_seconds=True)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            RateLimitConfig(max_keys=0)
        with pytest.raises(ValueError):
            RateLimitConfig(per_route=1)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            RateLimitConfig(trust_proxy_headers="no")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            RateLimitConfig(trusted_proxy_hops=0)
        with pytest.raises(ValueError):
            RateLimitConfig(trusted_proxy_hops=True)  # type: ignore[arg-type]


class TestInMemoryRateLimiterUnit:
    """Kiểm thử đơn vị cho thuật toán Sliding Window, đồng thời và bounded memory."""

    def test_under_at_above_threshold_and_recovery(self) -> None:
        clock = _FakeClock(100.0)
        limiter = InMemoryRateLimiter(
            RateLimitConfig(max_requests=3, window_seconds=10.0),
            clock=clock,
        )

        # Dưới ngưỡng & đúng ngưỡng (3 request tại các mốc 100, 101, 102)
        d1 = limiter.check("10.10.1.1|/api/v1/events/ingest")
        clock.advance(1.0)
        d2 = limiter.check("10.10.1.1|/api/v1/events/ingest")
        clock.advance(1.0)
        d3 = limiter.check("10.10.1.1|/api/v1/events/ingest")
        assert (d1.allowed, d1.remaining) == (True, 2)
        assert (d2.allowed, d2.remaining) == (True, 1)
        assert (d3.allowed, d3.remaining) == (True, 0)

        # Vượt ngưỡng tại t=103 (oldest=100, còn 7.0s)
        clock.advance(1.0)
        d4 = limiter.check("10.10.1.1|/api/v1/events/ingest")
        assert d4.allowed is False
        assert d4.remaining == 0
        assert d4.retry_after_seconds == pytest.approx(7.0)

        # Chưa hết cửa sổ (t=109.9) vẫn bị từ chối
        clock.advance(6.9)
        d5 = limiter.check("10.10.1.1|/api/v1/events/ingest")
        assert d5.allowed is False

        # Đúng mốc hết cửa sổ của request đầu tiên (t=110.0) -> hồi phục đúng 1 slot
        clock.advance(0.1)
        d6 = limiter.check("10.10.1.1|/api/v1/events/ingest")
        assert d6.allowed is True
        assert d6.remaining == 0

        # Đối soát bộ đếm
        snap = limiter.snapshot()["metrics"]
        assert snap["requests_total"] == 6
        assert snap["accepted_total"] == 4
        assert snap["rejected_total"] == 2
        assert snap["requests_total"] == snap["accepted_total"] + snap["rejected_total"]

    def test_sliding_window_prevents_boundary_double_burst(self) -> None:
        clock = _FakeClock(0.0)
        limiter = InMemoryRateLimiter(
            RateLimitConfig(max_requests=4, window_seconds=10.0),
            clock=clock,
        )

        # Gửi 4 request tại t=9.0
        clock.advance(9.0)
        for _ in range(4):
            assert limiter.check("10.10.2.1").allowed is True

        # Tại t=11.0 (chỉ cách 2 giây, dù đã sang thập kỷ thứ 2 nếu dùng fixed window) vẫn phải chặn
        clock.advance(2.0)
        assert limiter.check("10.10.2.1").allowed is False

        # Đến t=19.0 (đúng 10s sau đợt đầu) mới cho phép lại
        clock.advance(8.0)
        assert limiter.check("10.10.2.1").allowed is True

    def test_isolates_multiple_sources_and_bounded_memory_eviction(self) -> None:
        clock = _FakeClock(50.0)
        limiter = InMemoryRateLimiter(
            RateLimitConfig(max_requests=2, window_seconds=5.0, max_keys=3),
            clock=clock,
        )

        assert limiter.check("10.10.0.1").allowed is True
        assert limiter.check("10.10.0.1").allowed is True
        assert limiter.check("10.10.0.1").allowed is False

        # Nguồn khác không bị từ chối nhầm
        assert limiter.check("10.10.0.2").allowed is True
        assert limiter.check("10.10.0.3").allowed is True

        # Thêm nguồn thứ 4 khi bảng key đã đầy (max_keys=3)
        clock.advance(6.0)  # Các key cũ hết hạn nên sẽ được thu hồi sạch trước khi chèn key mới
        assert limiter.check("10.10.0.4").allowed is True

        active_keys, total_ts = summarize_bucket_count(limiter)
        assert active_keys <= 3
        assert total_ts == 1
        assert limiter.metrics.evicted_keys_total == 3

        # Trường hợp bảng đầy nhưng tất cả key vẫn đang trong cửa sổ (LRU eviction)
        limiter.check("10.10.0.5")
        limiter.check("10.10.0.6")
        limiter.check("10.10.0.7")
        active_keys_lru, _ = summarize_bucket_count(limiter)
        assert active_keys_lru == 3

    async def test_concurrent_requests_respect_exact_limit(self) -> None:
        clock = _FakeClock(200.0)
        limiter = InMemoryRateLimiter(
            RateLimitConfig(max_requests=25, window_seconds=5.0),
            clock=clock,
        )

        async def _hit() -> bool:
            return limiter.check("10.10.9.9").allowed

        results = await asyncio.gather(*(_hit() for _ in range(40)))
        assert results.count(True) == 25
        assert results.count(False) == 15
        assert limiter.metrics.requests_total == 40
        assert limiter.metrics.accepted_total == 25
        assert limiter.metrics.rejected_total == 15

    def test_disabled_limiter_bypasses_all_requests(self) -> None:
        limiter = InMemoryRateLimiter(RateLimitConfig(enabled=False, max_requests=1, window_seconds=10.0))
        for _ in range(5):
            decision = limiter.check("10.10.1.1")
            assert decision.allowed is True
            assert decision.enforced is False
            assert decision.to_headers() == {}
        assert limiter.metrics.bypassed_total == 5
        assert limiter.metrics.rejected_total == 0

    def test_bounded_eviction_at_default_max_keys_is_o1_fast(self) -> None:
        clock = _FakeClock(1000.0)
        limiter = InMemoryRateLimiter(
            RateLimitConfig(max_requests=5, window_seconds=60.0, max_keys=10_000),
            clock=clock,
        )

        # Nạp đầy 10.000 key chưa hết hạn
        for idx in range(10_000):
            assert limiter.check(f"10.10.{idx // 256}.{idx % 256}").allowed is True

        # Flood thêm 2.000 key mới -> không được nghẽn event loop O(max_keys)
        started = time.perf_counter()
        for idx in range(2_000):
            assert limiter.check(f"192.168.{idx // 256}.{idx % 256}").allowed is True
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        active_keys, _ = summarize_bucket_count(limiter)
        assert active_keys == 10_000
        assert limiter.metrics.evicted_keys_total == 2_000
        assert elapsed_ms < 500.0

    def test_eviction_preserves_blocked_attacker_over_low_traffic_key(self) -> None:
        clock = _FakeClock(2000.0)
        limiter = InMemoryRateLimiter(
            RateLimitConfig(max_requests=3, window_seconds=30.0, max_keys=5),
            clock=clock,
        )

        # Attacker đẩy full 3/3 (bị chặn), 4 nguồn khác mỗi nguồn chỉ có 1 req
        for _ in range(3):
            assert limiter.check("10.10.9.1").allowed is True
        assert limiter.check("10.10.9.1").allowed is False
        for host in ("10.10.9.2", "10.10.9.3", "10.10.9.4", "10.10.9.5"):
            assert limiter.check(host).allowed is True

        # Khi có key thứ 6 vào làm tràn max_keys=5, victim là key nhẹ nhất, KHÔNG phải bucket bị 429 của 10.10.9.1
        assert limiter.check("10.10.9.6").allowed is True
        assert limiter.check("10.10.9.1").allowed is False


class TestIngestRateLimitingAPI:
    """Kiểm thử tích hợp HTTP API cho N42-40 và TC-SEC-007."""

    def test_tc_sec_007_rate_limit_enforced_and_recovers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = _FakeClock(500.0)
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "5")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "10")
        test_app = create_app()
        test_app.state.ingest_rate_limiter = InMemoryRateLimiter(
            test_app.state.ingest_rate_limiter.config,
            clock=clock,
        )

        client = TestClient(test_app)
        payload = {
            "raw_message": "<134>Nov 06 15:10:00 fw-01 %SYS-5-CONFIG: Rate limit test",
            "source": "REST_CLIENT",
        }

        # 5 request hợp lệ trong ngưỡng -> 201 Created
        for idx in range(5):
            resp = client.post("/api/v1/events/ingest", json=payload)
            assert resp.status_code == 201
            body = resp.json()
            assert body["status"] == "SUCCESS"
            assert "event_id" in body
            assert resp.headers["X-RateLimit-Limit"] == "5"
            assert resp.headers["X-RateLimit-Remaining"] == str(4 - idx)

        assert ingest_queue.qsize() == 5

        # Request thứ 6 vượt ngưỡng -> 429, không có event_id, không tăng queue
        blocked = client.post("/api/v1/events/ingest", json=payload)
        assert blocked.status_code == 429
        assert blocked.json() == {"detail": "Rate limit exceeded"}
        assert "event_id" not in blocked.json()
        assert "SUCCESS" not in blocked.text
        assert int(blocked.headers["Retry-After"]) >= 1
        assert blocked.headers["X-RateLimit-Remaining"] == "0"
        assert ingest_queue.qsize() == 5

        # Health endpoint vẫn không bị chặn
        health_resp = client.get("/api/health")
        assert health_resp.status_code == 200
        assert health_resp.json()["status"] == "UP"

        # Hết cửa sổ 10s -> hồi phục nhận tiếp
        clock.advance(10.0)
        recovered = client.post("/api/v1/events/ingest", json=payload)
        assert recovered.status_code == 201
        assert ingest_queue.qsize() == 6

        # Đối soát counters giữa tầng rate limiter và tầng ingest và xác nhận key có đủ prefix /api
        rl_limiter = test_app.state.ingest_rate_limiter
        assert any(key.endswith("|/api/v1/events/ingest") for key in rl_limiter._buckets)
        rl_metrics = rl_limiter.metrics
        assert rl_metrics.requests_total == 7
        assert rl_metrics.accepted_total == 6
        assert rl_metrics.rejected_total == 1
        assert ingest_metrics.ingest_accepted_total == 6
        assert ingest_metrics.ingest_queue_full_total == 0

    def test_distinguishes_429_422_and_503(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = _FakeClock(700.0)
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "3")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "10")
        test_app = create_app()
        test_app.state.ingest_rate_limiter = InMemoryRateLimiter(
            test_app.state.ingest_rate_limiter.config,
            clock=clock,
        )

        small_queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=1)
        small_queue.put_nowait(
            RawEvent(
                payload=b"<134>Nov 06 15:00:01 fw-01 %SYS-5-CONFIG: preloaded",
                source_ip="10.10.0.1",
                received_at=datetime(2026, 11, 6, 15, 0, 1, tzinfo=timezone.utc),
                channel="api",
            )
        )
        monkeypatch.setattr("app.api.ingest.ingest_queue", small_queue)

        client = TestClient(test_app)
        valid_payload = {"raw_message": "<134>Nov 06 15:10:00 fw-01 test", "source": "REST_CLIENT"}

        # Lượt 1 (trong ngưỡng): sai schema -> 422 vẫn phải giữ X-RateLimit-* headers
        r_invalid = client.post("/api/v1/events/ingest", json={})
        assert r_invalid.status_code == 422
        assert r_invalid.headers["X-RateLimit-Limit"] == "3"
        assert r_invalid.headers["X-RateLimit-Remaining"] == "2"
        assert "X-RateLimit-Reset" in r_invalid.headers

        # Lượt 2 (trong ngưỡng): queue đầy -> 503 vẫn phải giữ X-RateLimit-* headers
        r_full = client.post("/api/v1/events/ingest", json=valid_payload)
        assert r_full.status_code == 503
        assert r_full.json() == {"detail": "Ingest queue is full"}
        assert r_full.headers["X-RateLimit-Limit"] == "3"
        assert r_full.headers["X-RateLimit-Remaining"] == "1"

        # Lượt 3 (trong ngưỡng): queue vẫn đầy -> 503 vẫn phải giữ X-RateLimit-* headers
        r_full_2 = client.post("/api/v1/events/ingest", json=valid_payload)
        assert r_full_2.status_code == 503
        assert r_full_2.headers["X-RateLimit-Remaining"] == "0"

        # Lượt 4 (vượt ngưỡng): bị rate limit -> 429 (kể cả khi queue đầy hoặc payload lỗi)
        r_limited = client.post("/api/v1/events/ingest", json=valid_payload)
        assert r_limited.status_code == 429
        assert r_limited.json() == {"detail": "Rate limit exceeded"}
        assert "event_id" not in r_limited.json()

        r_limited_invalid = client.post("/api/v1/events/ingest", json={})
        assert r_limited_invalid.status_code == 429
        assert small_queue.qsize() == 1

    def test_error_400_and_dependency_503_keep_rate_limit_headers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = _FakeClock(800.0)
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "3")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "10")
        test_app = create_app()
        test_app.state.ingest_rate_limiter = InMemoryRateLimiter(
            test_app.state.ingest_rate_limiter.config,
            clock=clock,
        )

        # Kiểm tra 400 Path Traversal trên /import-file vẫn giữ header X-RateLimit-*
        client = TestClient(test_app)
        r_400 = client.post(
            "/api/v1/events/import-file",
            files={"file": ("../../../etc/passwd", b"x", "text/plain")},
        )
        assert r_400.status_code == 400
        assert r_400.headers["X-RateLimit-Limit"] == "3"
        assert r_400.headers["X-RateLimit-Remaining"] == "2"

        # Kiểm tra create_rate_limit_dependency với APIRouter mount ở nhiều prefix và HTTPException(503)
        dep_app = FastAPI()
        dep_limiter = InMemoryRateLimiter(RateLimitConfig(max_requests=2, window_seconds=10.0), clock=clock)
        dep_app.add_middleware(RateLimitHeaderMiddleware)
        rate_dep = create_rate_limit_dependency(lambda _req: dep_limiter)
        sub_router = APIRouter(prefix="/v1/items")

        @sub_router.get("/{item_id}")
        def _get_item(item_id: str, _rl=Depends(rate_dep)):
            if item_id == "boom":
                raise HTTPException(status_code=503, detail="down")
            return {"item_id": item_id}

        dep_app.include_router(sub_router, prefix="/api")
        dep_app.include_router(sub_router, prefix="/v2")

        dep_client = TestClient(dep_app)
        r1 = dep_client.get("/api/v1/items/a")
        assert r1.status_code == 200
        assert r1.headers["X-RateLimit-Remaining"] == "1"

        # Path param khác nhau trên cùng prefix dùng chung bucket /api/v1/items/{item_id} và lỗi 503 vẫn giữ header
        r2 = dep_client.get("/api/v1/items/boom")
        assert r2.status_code == 503
        assert r2.headers["X-RateLimit-Limit"] == "2"
        assert r2.headers["X-RateLimit-Remaining"] == "0"

        # Request thứ 3 với path param khác nữa (/api/v1/items/b) phải bị 429
        r3 = dep_client.get("/api/v1/items/b")
        assert r3.status_code == 429

        # Cùng router nhưng mount dưới prefix /v2 phải tách bucket riêng -> vẫn 200
        r_v2 = dep_client.get("/v2/v1/items/a")
        assert r_v2.status_code == 200
        assert r_v2.headers["X-RateLimit-Remaining"] == "1"

    async def test_multiple_source_ips_and_concurrent_http_requests(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = _FakeClock(900.0)
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "4")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "10")
        test_app = create_app()
        test_app.state.ingest_rate_limiter = InMemoryRateLimiter(
            test_app.state.ingest_rate_limiter.config,
            clock=clock,
        )

        payload = {"raw_message": "<134>Nov 06 15:10:00 fw-01 concurrent-test", "source": "REST_CLIENT"}

        transport_a = httpx.ASGITransport(app=test_app, client=("10.10.10.1", 50001))
        transport_b = httpx.ASGITransport(app=test_app, client=("10.10.10.2", 50002))

        async with (
            httpx.AsyncClient(transport=transport_a, base_url="http://testserver") as client_a,
            httpx.AsyncClient(transport=transport_b, base_url="http://testserver") as client_b,
        ):
            # Gửi đồng thời 6 request từ IP A -> đúng 4 thành công (201) và 2 bị chặn (429)
            responses_a = await asyncio.gather(
                *(client_a.post("/api/v1/events/ingest", json=payload) for _ in range(6))
            )
            statuses_a = [r.status_code for r in responses_a]
            assert statuses_a.count(201) == 4
            assert statuses_a.count(429) == 2

            # IP B hoàn toàn độc lập -> gửi 2 request vẫn thành công 201
            responses_b = await asyncio.gather(
                *(client_b.post("/api/v1/events/ingest", json=payload) for _ in range(2))
            )
            assert [r.status_code for r in responses_b] == [201, 201]

        assert ingest_queue.qsize() == 6

    def test_per_route_isolation_and_proxy_header_option(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = _FakeClock(1100.0)
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "2")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "10")
        monkeypatch.setenv("N42_RATE_LIMIT_PER_ROUTE", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_TRUST_PROXY", "false")
        test_app = create_app()
        test_app.state.ingest_rate_limiter = InMemoryRateLimiter(
            test_app.state.ingest_rate_limiter.config,
            clock=clock,
        )
        client = TestClient(test_app)
        payload = {"raw_message": "<134>Nov 06 15:10:00 fw-01 route-test"}

        # Đạt trần trên /ingest kể cả khi giả mạo X-Forwarded-For (vì trust_proxy=false)
        assert (
            client.post(
                "/api/v1/events/ingest",
                json=payload,
                headers={"X-Forwarded-For": "10.10.8.1"},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/events/ingest",
                json=payload,
                headers={"X-Forwarded-For": "10.10.8.2"},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/events/ingest",
                json=payload,
                headers={"X-Forwarded-For": "10.10.8.3"},
            ).status_code
            == 429
        )

        # Route /import-file có hạn mức riêng (per_route=true) nên vẫn chấp nhận
        resp_import = client.post(
            "/api/v1/events/import-file",
            files={"file": ("sample.log", b"<134>Nov 06 15:10:00 fw-01 line1", "text/plain")},
        )
        assert resp_import.status_code == 200

    def test_trust_proxy_headers_uses_rightmost_trusted_hop_and_all_headers(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clock = _FakeClock(1200.0)
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "1")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "10")
        monkeypatch.setenv("N42_RATE_LIMIT_TRUST_PROXY", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_TRUSTED_PROXY_HOPS", "1")
        test_app = create_app()
        test_app.state.ingest_rate_limiter = InMemoryRateLimiter(
            test_app.state.ingest_rate_limiter.config,
            clock=clock,
        )
        client = TestClient(test_app)
        payload = {"raw_message": "<134>Nov 06 15:10:00 fw-01 proxy-test"}

        # Gửi 2 header X-Forwarded-For (header đầu giả mạo, header sau do proxy gắn) -> lấy hop cuối 203.0.113.50
        assert (
            client.post(
                "/api/v1/events/ingest",
                json=payload,
                headers=[("X-Forwarded-For", "198.51.100.99"), ("X-Forwarded-For", "203.0.113.50")],
            ).status_code
            == 201
        )
        # Đổi header giả mạo đầu thành IP khác nhưng hop proxy cuối vẫn 203.0.113.50 -> bị chặn 429
        assert (
            client.post(
                "/api/v1/events/ingest",
                json=payload,
                headers=[("X-Forwarded-For", "198.51.100.100"), ("X-Forwarded-For", "203.0.113.50")],
            ).status_code
            == 429
        )
        # Nguồn proxy thật khác vẫn qua bình thường
        assert (
            client.post(
                "/api/v1/events/ingest",
                json=payload,
                headers={"X-Forwarded-For": "198.51.100.99, 203.0.113.51"},
            ).status_code
            == 201
        )

        # Kiểm tra cấu hình 2 trusted proxy hops (client, proxy1) -> lấy 10.10.20.1
        monkeypatch.setenv("N42_RATE_LIMIT_TRUSTED_PROXY_HOPS", "2")
        app_2hops = create_app()
        app_2hops.state.ingest_rate_limiter = InMemoryRateLimiter(
            app_2hops.state.ingest_rate_limiter.config,
            clock=clock,
        )
        client_2hops = TestClient(app_2hops)
        assert (
            client_2hops.post(
                "/api/v1/events/ingest",
                json=payload,
                headers={"X-Forwarded-For": "10.10.20.1, 10.10.0.1"},
            ).status_code
            == 201
        )
        assert (
            client_2hops.post(
                "/api/v1/events/ingest",
                json=payload,
                headers={"X-Forwarded-For": "10.10.20.1, 10.10.0.2"},
            ).status_code
            == 429
        )
        assert (
            client_2hops.post(
                "/api/v1/events/ingest",
                json=payload,
                headers={"X-Forwarded-For": "10.10.20.2, 10.10.0.1"},
            ).status_code
            == 201
        )

    async def test_ipv4_mapped_ipv6_shares_same_bucket_as_ipv4(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = _FakeClock(1300.0)
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "1")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "10")
        test_app = create_app()
        test_app.state.ingest_rate_limiter = InMemoryRateLimiter(
            test_app.state.ingest_rate_limiter.config,
            clock=clock,
        )
        payload = {"raw_message": "<134>Nov 06 15:10:00 fw-01 dual-stack"}

        transport_v4 = httpx.ASGITransport(app=test_app, client=("192.0.2.1", 50001))
        transport_v6_mapped = httpx.ASGITransport(app=test_app, client=("::ffff:192.0.2.1", 50002))
        async with (
            httpx.AsyncClient(transport=transport_v4, base_url="http://testserver") as c4,
            httpx.AsyncClient(transport=transport_v6_mapped, base_url="http://testserver") as c6,
        ):
            assert (await c4.post("/api/v1/events/ingest", json=payload)).status_code == 201
            assert (await c6.post("/api/v1/events/ingest", json=payload)).status_code == 429

    def test_env_disable_and_invalid_env_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "false")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "1")
        test_app = create_app()
        client = TestClient(test_app)
        payload = {"raw_message": "<134>Nov 06 15:10:00 fw-01 disabled-test"}

        for _ in range(5):
            resp = client.post("/api/v1/events/ingest", json=payload)
            assert resp.status_code == 201
        assert test_app.state.ingest_rate_limiter.metrics.bypassed_total == 5

        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "maybe")
        with pytest.raises(ValueError, match="N42_RATE_LIMIT_ENABLED"):
            create_app()

        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "1e-323")
        with pytest.raises(ValueError, match="N42_RATE_LIMIT_WINDOW_SECONDS"):
            create_app()
