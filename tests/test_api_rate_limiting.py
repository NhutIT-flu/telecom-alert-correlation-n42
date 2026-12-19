"""Kiểm thử giới hạn tốc độ tiếp nhận API (Rate Limiting - N42-40 / TC-SEC-007)."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import socket
import time

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
import httpx
import pytest
from starlette.requests import Request
import uvicorn

from app.api.ingest import default_ingest_rate_limiter, ingest_metrics, ingest_queue
import app.api.rate_limiter as rate_limiter_mod
from app.api.rate_limiter import (
    MIN_RATE_LIMIT_WINDOW_SECONDS,
    InMemoryRateLimiter,
    RateLimitConfig,
    RateLimitHeaderMiddleware,
    create_rate_limit_dependency,
    extract_client_ip,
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
        with pytest.raises(ValueError):
            RateLimitConfig(trust_proxy_headers=True)
        with pytest.raises(ValueError):
            RateLimitConfig(trust_proxy_headers=True, trusted_proxies=("not-an-ip",))
        with pytest.raises(ValueError):
            RateLimitConfig(trusted_proxies=("10.10.0.1", ""))
        with pytest.raises(ValueError):
            RateLimitConfig(trusted_proxies="127.0.0.1")  # type: ignore[arg-type]

        cfg = RateLimitConfig(
            trust_proxy_headers=True,
            trusted_proxies=("10.10.0.1", "::ffff:10.10.0.0/120", "10.10.0.1/32"),
        )
        assert cfg.trusted_proxies == ("10.10.0.1/32", "10.10.0.0/24")


class TestInMemoryRateLimiterUnit:
    """Kiểm thử đơn vị cho thuật toán Sliding Window, đồng thời và bounded memory."""

    def test_under_at_above_threshold_and_recovery(self) -> None:
        clock = _FakeClock(100.0)
        limiter = InMemoryRateLimiter(
            RateLimitConfig(enabled=True, max_requests=3, window_seconds=10.0),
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
            RateLimitConfig(enabled=True, max_requests=4, window_seconds=10.0),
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
            RateLimitConfig(enabled=True, max_requests=2, window_seconds=5.0, max_keys=3),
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

        # Trường hợp bảng đầy nhưng tất cả key vẫn đang trong cửa sổ -> fail-closed 429 cho key mới, giữ nguyên key cũ
        assert limiter.check("10.10.0.5").allowed is True
        assert limiter.check("10.10.0.6").allowed is True
        assert limiter.metrics.evicted_keys_total == 3
        saturated = limiter.check("10.10.0.7")
        assert saturated.allowed is False
        assert saturated.remaining == 0
        assert saturated.retry_after_seconds > 0.0
        # Key đã có trong bảng vẫn giữ đúng trạng thái cũ (0.4 còn 1 slot, 0.5 đã dùng hết nên bị chặn)
        assert limiter.check("10.10.0.4").allowed is True
        assert limiter.check("10.10.0.4").allowed is False
        active_keys_full, _ = summarize_bucket_count(limiter)
        assert active_keys_full == 3

    async def test_concurrent_requests_respect_exact_limit(self) -> None:
        clock = _FakeClock(200.0)
        limiter = InMemoryRateLimiter(
            RateLimitConfig(enabled=True, max_requests=25, window_seconds=5.0),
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

    def test_disabled_limiter_bypasses_all_requests(self, monkeypatch: pytest.MonkeyPatch) -> None:
        limiter = InMemoryRateLimiter(RateLimitConfig(enabled=False, max_requests=1, window_seconds=10.0))
        for _ in range(5):
            decision = limiter.check("10.10.1.1")
            assert decision.allowed is True
            assert decision.enforced is False
            assert decision.to_headers() == {}

        # Khi gọi check_request lúc đang tắt, phải bỏ qua hoàn toàn bước extract_client_key
        extract_calls = 0

        def _should_not_extract(*_args, **_kwargs):
            nonlocal extract_calls
            extract_calls += 1
            return "unexpected"

        monkeypatch.setattr(rate_limiter_mod, "extract_client_key", _should_not_extract)
        req = Request({"type": "http", "method": "POST", "path": "/api/v1/events/ingest", "headers": []})
        req_decision = limiter.check_request(req)
        assert req_decision.allowed is True
        assert req_decision.enforced is False
        assert extract_calls == 0
        assert limiter.metrics.requests_total == 6
        assert limiter.metrics.bypassed_total == 6
        assert limiter.metrics.accepted_total == 6
        assert limiter.metrics.rejected_total == 0

    def test_bounded_eviction_at_default_max_keys_is_o1_fast(self) -> None:
        clock = _FakeClock(1000.0)
        limiter = InMemoryRateLimiter(
            RateLimitConfig(enabled=True, max_requests=5, window_seconds=60.0, max_keys=10_000),
            clock=clock,
        )

        # Nạp đầy 10.000 key chưa hết hạn
        for idx in range(10_000):
            assert limiter.check(f"10.10.{idx // 256}.{idx % 256}").allowed is True

        # Flood thêm 2.000 key mới khi bảng đang đầy bucket còn hạn -> không xóa bucket cũ, từ chối nhanh O(1)
        started_saturated = time.perf_counter()
        for idx in range(2_000):
            decision = limiter.check(f"192.168.{idx // 256}.{idx % 256}")
            assert decision.allowed is False
            assert decision.remaining == 0
        elapsed_saturated_ms = (time.perf_counter() - started_saturated) * 1000.0

        active_keys, _ = summarize_bucket_count(limiter)
        assert active_keys == 10_000
        assert limiter.metrics.evicted_keys_total == 0
        assert elapsed_saturated_ms < 500.0

        # Các key đang hoạt động trong bảng vẫn còn nguyên hạn mức (4 lượt còn lại)
        assert limiter.check("10.10.0.0").remaining == 3

        # Khi toàn bộ cửa sổ 60s trôi qua, gửi key mới -> thu hồi sạch bucket hết hạn và cho phép lại nhanh
        clock.advance(60.0)
        started_recovery = time.perf_counter()
        for idx in range(2_000):
            assert limiter.check(f"192.168.{idx // 256}.{idx % 256}").allowed is True
        elapsed_recovery_ms = (time.perf_counter() - started_recovery) * 1000.0

        active_keys_after, _ = summarize_bucket_count(limiter)
        assert active_keys_after == 2_000
        assert limiter.metrics.evicted_keys_total == 10_000
        assert elapsed_recovery_ms < 500.0

    def test_full_table_never_evicts_active_or_blocked_buckets(self) -> None:
        clock = _FakeClock(2000.0)
        limiter = InMemoryRateLimiter(
            RateLimitConfig(enabled=True, max_requests=3, window_seconds=30.0, max_keys=5),
            clock=clock,
        )

        # Attacker 10.10.9.1 đẩy full 3/3 (bị chặn), 4 nguồn khác mỗi nguồn 1 req ở t=2000
        for _ in range(3):
            assert limiter.check("10.10.9.1").allowed is True
        assert limiter.check("10.10.9.1").allowed is False
        for host in ("10.10.9.2", "10.10.9.3", "10.10.9.4", "10.10.9.5"):
            assert limiter.check(host).allowed is True

        # Gia hạn 10.10.9.2 tại t=2010 (sẽ hết hạn ở t=2040, muộn hơn 9.1/9.3/9.4/9.5 hết hạn ở t=2030)
        clock.advance(10.0)
        assert limiter.check("10.10.9.2").remaining == 1

        # Tại t=2010 bảng vẫn đầy 5 bucket còn hiệu lực -> key thứ 6 bị từ chối fail-closed, 9.1 vẫn bị 429
        blocked_new = limiter.check("10.10.9.6")
        assert blocked_new.allowed is False
        assert blocked_new.retry_after_seconds == pytest.approx(20.0)
        assert limiter.check("10.10.9.1").allowed is False
        assert limiter.metrics.evicted_keys_total == 0

        # Tới t=2031: 4 bucket cũ (9.1, 9.3, 9.4, 9.5) hết hạn, còn 9.2 vẫn giữ timestamp ở t=2010 (hết hạn ở t=2040)
        clock.advance(21.0)
        assert limiter.check("10.10.9.6").allowed is True
        assert limiter.metrics.evicted_keys_total == 4
        # Do còn 1 timestamp ở t=2010, lượt gọi tiếp theo còn remaining=1 rồi mới tới remaining=0 và 429
        assert limiter.check("10.10.9.2").remaining == 1
        assert limiter.check("10.10.9.2").remaining == 0
        assert limiter.check("10.10.9.2").allowed is False

    def test_extract_client_ip_caches_many_trusted_proxy_cidrs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cidrs = tuple(f"10.{idx}.0.0/24" for idx in range(20))
        rate_limiter_mod._compile_trusted_proxy_networks.cache_clear()

        parse_calls = 0
        original_parse = rate_limiter_mod._parse_proxy_network

        def _counting_parse(entry: str):
            nonlocal parse_calls
            parse_calls += 1
            return original_parse(entry)

        monkeypatch.setattr(rate_limiter_mod, "_parse_proxy_network", _counting_parse)

        req = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/v1/events/ingest",
                "headers": [(b"x-forwarded-for", b"203.0.113.50")],
                "client": ("10.19.0.5", 50000),
            }
        )

        # Khởi tạo RateLimitConfig + gọi extract_client_ip 2.000 lần với 20 CIDR chỉ parse 1 lần duy nhất
        cfg = RateLimitConfig(enabled=True, trust_proxy_headers=True, trusted_proxies=cidrs)
        limiter = InMemoryRateLimiter(cfg)
        parse_calls_after_init = parse_calls

        started = time.perf_counter()
        for _ in range(2_000):
            assert (
                extract_client_ip(
                    req,
                    trust_proxy_headers=True,
                    trusted_proxies=cidrs,
                )
                == "203.0.113.50"
            )
            assert limiter.check_request(req).key == "203.0.113.50|/api/v1/events/ingest"
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        assert parse_calls == parse_calls_after_init
        assert elapsed_ms < 250.0

        with pytest.raises(ValueError):
            extract_client_ip(
                req,
                trust_proxy_headers=True,
                trusted_proxies=[{"bad": 1}],  # type: ignore[list-item]
            )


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

        client = TestClient(test_app, client=("127.0.0.1", 1))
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

        client = TestClient(test_app, client=("127.0.0.1", 1))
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
        client = TestClient(test_app, client=("127.0.0.1", 1))
        r_400 = client.post(
            "/api/v1/events/import-file",
            files={"file": ("../../../etc/passwd", b"x", "text/plain")},
        )
        assert r_400.status_code == 400
        assert r_400.headers["X-RateLimit-Limit"] == "3"
        assert r_400.headers["X-RateLimit-Remaining"] == "2"

        # Kiểm tra create_rate_limit_dependency với APIRouter mount ở nhiều prefix và HTTPException(503)
        dep_app = FastAPI()
        dep_limiter = InMemoryRateLimiter(
            RateLimitConfig(enabled=True, max_requests=2, window_seconds=10.0),
            clock=clock,
        )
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
        client = TestClient(test_app, client=("127.0.0.1", 1))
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

    async def test_trust_proxy_headers_requires_trusted_proxies_and_verifies_peer(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clock = _FakeClock(1200.0)
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "1")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "10")
        monkeypatch.setenv("N42_RATE_LIMIT_TRUST_PROXY", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_TRUSTED_PROXY_HOPS", "1")
        monkeypatch.delenv("N42_RATE_LIMIT_TRUSTED_PROXIES", raising=False)

        # Bật trust_proxy nhưng không khai báo trusted_proxies -> fail-fast ValueError
        with pytest.raises(ValueError, match="trusted_proxies"):
            create_app()

        monkeypatch.setenv("N42_RATE_LIMIT_TRUSTED_PROXIES", "10.10.0.0/24")
        test_app = create_app()
        test_app.state.ingest_rate_limiter = InMemoryRateLimiter(
            test_app.state.ingest_rate_limiter.config,
            clock=clock,
        )
        payload = {"raw_message": "<134>Nov 06 15:10:00 fw-01 proxy-test"}

        trusted_proxy_v4 = httpx.ASGITransport(app=test_app, client=("10.10.0.50", 51001))
        trusted_proxy_v6_mapped = httpx.ASGITransport(app=test_app, client=("::ffff:10.10.0.50", 51002))
        untrusted_peer = httpx.ASGITransport(app=test_app, client=("198.51.100.77", 51003))

        async with (
            httpx.AsyncClient(transport=trusted_proxy_v4, base_url="http://testserver") as c_proxy,
            httpx.AsyncClient(transport=trusted_proxy_v6_mapped, base_url="http://testserver") as c_proxy_v6,
            httpx.AsyncClient(transport=untrusted_peer, base_url="http://testserver") as c_untrusted,
        ):
            # Kết nối từ proxy tin cậy với 2 header X-Forwarded-For -> lấy hop cuối 203.0.113.50
            resp_ok = await c_proxy.post(
                "/api/v1/events/ingest",
                json=payload,
                headers=[("X-Forwarded-For", "198.51.100.99"), ("X-Forwarded-For", "203.0.113.50")],
            )
            assert resp_ok.status_code == 201

            # Đổi header giả mạo đầu nhưng hop cuối (kể cả qua ::ffff:10.10.0.50) vẫn 203.0.113.50 -> 429
            resp_blocked = await c_proxy_v6.post(
                "/api/v1/events/ingest",
                json=payload,
                headers=[("X-Forwarded-For", "198.51.100.100"), ("X-Forwarded-For", "203.0.113.50")],
            )
            assert resp_blocked.status_code == 429

            # Nguồn khác đi qua proxy tin cậy vẫn được tách bucket riêng -> 201
            resp_other = await c_proxy.post(
                "/api/v1/events/ingest",
                json=payload,
                headers={"X-Forwarded-For": "198.51.100.99, 203.0.113.51"},
            )
            assert resp_other.status_code == 201

            # Peer KHÔNG thuộc trusted_proxies -> bỏ qua X-Forwarded-For, chặn theo 198.51.100.77
            assert (
                await c_untrusted.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "203.0.113.10"},
                )
            ).status_code == 201
            assert (
                await c_untrusted.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "203.0.113.11"},
                )
            ).status_code == 429

        # Kiểm tra cấu hình 2 trusted proxy hops qua proxy tin cậy -> lấy hop thứ 2 từ phải sang (10.10.20.1)
        monkeypatch.setenv("N42_RATE_LIMIT_TRUSTED_PROXY_HOPS", "2")
        app_2hops = create_app()
        app_2hops.state.ingest_rate_limiter = InMemoryRateLimiter(
            app_2hops.state.ingest_rate_limiter.config,
            clock=clock,
        )
        transport_2hops = httpx.ASGITransport(app=app_2hops, client=("10.10.0.50", 51004))
        async with httpx.AsyncClient(transport=transport_2hops, base_url="http://testserver") as c_2hops:
            assert (
                await c_2hops.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "10.10.20.1, 10.10.0.1"},
                )
            ).status_code == 201
            assert (
                await c_2hops.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "10.10.20.1, 10.10.0.2"},
                )
            ).status_code == 429
            assert (
                await c_2hops.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "10.10.20.2, 10.10.0.1"},
                )
            ).status_code == 201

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
        client = TestClient(test_app, client=("127.0.0.1", 1))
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

        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "1.0")
        monkeypatch.setenv("N42_RATE_LIMIT_TRUSTED_PROXIES", "127.0.0.1,,10.10.0.1")
        with pytest.raises(ValueError, match="N42_RATE_LIMIT_TRUSTED_PROXIES"):
            create_app()

    def test_default_app_does_not_enforce_429_until_explicitly_enabled(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("N42_RATE_LIMIT_ENABLED", raising=False)
        assert RateLimitConfig().enabled is False

        test_app = create_app()
        assert test_app.state.ingest_rate_limiter.config.enabled is False

        client = TestClient(test_app, client=("127.0.0.1", 1))
        payload = {"raw_message": "<134>Nov 06 15:10:00 fw-01 default-disabled"}
        # Vượt ngưỡng tham khảo mặc định (100) nhưng chưa bật chính sách -> không tự ép 429
        for _ in range(120):
            resp = client.post("/api/v1/events/ingest", json=payload)
            assert resp.status_code == 201
            assert "X-RateLimit-Limit" not in resp.headers
        assert test_app.state.ingest_rate_limiter.metrics.bypassed_total == 120
        assert test_app.state.ingest_rate_limiter.metrics.rejected_total == 0


class _NoSignalUvicornServer(uvicorn.Server):
    """Uvicorn server nhúng trong pytest, bỏ qua đăng ký signal handler trên event loop."""

    def install_signal_handlers(self) -> None:
        return


@asynccontextmanager
async def _running_uvicorn_server(
    app: FastAPI,
    *,
    proxy_headers: bool,
    forwarded_allow_ips: str = "127.0.0.1",
):
    """Khởi chạy Uvicorn trên TCP socket 127.0.0.1:0 thật để kiểm chứng ranh giới proxy end-to-end."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        proxy_headers=proxy_headers,
        forwarded_allow_ips=forwarded_allow_ips,
    )
    server = _NoSignalUvicornServer(config)
    serve_task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        deadline = time.monotonic() + 5.0
        while not server.started:
            if serve_task.done():
                await serve_task
                raise RuntimeError("Uvicorn server dừng trước khi sẵn sàng")
            if time.monotonic() > deadline:
                raise TimeoutError("Hết thời gian chờ Uvicorn server khởi động")
            await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await serve_task
        sock.close()


class TestUvicornProxyBoundaryIntegration:
    """Kiểm chứng tương tác giữa Uvicorn ProxyHeadersMiddleware và lớp trusted_proxies của ứng dụng."""

    async def test_uvicorn_real_server_proxy_boundary_with_proxy_headers_disabled(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        payload = {"raw_message": "<134>Nov 06 15:10:00 fw-01 uvicorn-proxy-off"}
        monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "1")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "10")

        # 1. N42_RATE_LIMIT_TRUST_PROXY=false + Uvicorn proxy_headers=False -> bỏ qua XFF, chặn theo TCP peer 127.0.0.1
        monkeypatch.setenv("N42_RATE_LIMIT_TRUST_PROXY", "false")
        monkeypatch.delenv("N42_RATE_LIMIT_TRUSTED_PROXIES", raising=False)
        app_no_trust = create_app()
        async with _running_uvicorn_server(app_no_trust, proxy_headers=False) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
                r1 = await client.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "203.0.113.10"},
                )
                r2 = await client.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "203.0.113.11"},
                )
                assert r1.status_code == 201
                assert r2.status_code == 429

        # 2. trust_proxy=true nhưng peer 127.0.0.1 KHÔNG nằm trong trusted_proxies -> bỏ qua XFF, chặn theo 127.0.0.1
        monkeypatch.setenv("N42_RATE_LIMIT_TRUST_PROXY", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_TRUSTED_PROXIES", "10.10.0.0/24")
        app_untrusted_peer = create_app()
        async with _running_uvicorn_server(app_untrusted_peer, proxy_headers=False) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
                r1 = await client.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "203.0.113.20"},
                )
                r2 = await client.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "203.0.113.21"},
                )
                assert r1.status_code == 201
                assert r2.status_code == 429

        # 3. trust_proxy=true và peer 127.0.0.1 thuộc trusted_proxies + Uvicorn proxy_headers=False -> bóc đúng XFF
        monkeypatch.setenv("N42_RATE_LIMIT_TRUSTED_PROXIES", "127.0.0.1")
        monkeypatch.setenv("N42_RATE_LIMIT_TRUSTED_PROXY_HOPS", "1")
        app_trusted_peer = create_app()
        async with _running_uvicorn_server(app_trusted_peer, proxy_headers=False) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
                ok_1 = await client.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "198.51.100.99, 203.0.113.50"},
                )
                blocked_1 = await client.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "198.51.100.100, 203.0.113.50"},
                )
                ok_other = await client.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "198.51.100.99, 203.0.113.51"},
                )
                assert ok_1.status_code == 201
                assert blocked_1.status_code == 429
                assert ok_other.status_code == 201

    async def test_uvicorn_real_server_default_proxy_headers_rewrites_client_before_app(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Tái hiện hành vi mặc định của Uvicorn (proxy_headers=True) ghi đè scope['client'] trước FastAPI."""
        payload = {"raw_message": "<134>Nov 06 15:10:00 fw-01 uvicorn-proxy-on"}
        monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
        monkeypatch.setenv("N42_RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("N42_RATE_LIMIT_REQUESTS", "1")
        monkeypatch.setenv("N42_RATE_LIMIT_WINDOW_SECONDS", "10")
        monkeypatch.setenv("N42_RATE_LIMIT_TRUST_PROXY", "false")

        test_app = create_app()
        async with _running_uvicorn_server(
            test_app,
            proxy_headers=True,
            forwarded_allow_ips="127.0.0.1",
        ) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
                # Uvicorn thấy TCP peer 127.0.0.1 khớp forwarded_allow_ips nên ghi đè client thành IP trong XFF
                r1 = await client.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "203.0.113.71"},
                )
                r2 = await client.post(
                    "/api/v1/events/ingest",
                    json=payload,
                    headers={"X-Forwarded-For": "203.0.113.72"},
                )
                assert r1.status_code == 201
                assert r2.status_code == 201
                assert any(k.startswith("203.0.113.71|") for k in test_app.state.ingest_rate_limiter._buckets)
                assert any(k.startswith("203.0.113.72|") for k in test_app.state.ingest_rate_limiter._buckets)

    def test_dockerfile_disables_uvicorn_proxy_headers_override(self) -> None:
        """Đảm bảo Dockerfile tắt ProxyHeadersMiddleware của Uvicorn để giữ TCP peer thật cho app."""
        dockerfile_path = Path(__file__).resolve().parents[1] / "Dockerfile"
        content = dockerfile_path.read_text(encoding="utf-8")
        assert "--no-proxy-headers" in content


@pytest.fixture(autouse=True)
def explicit_loopback_import_permission(monkeypatch):
    """These import/rate-limit cases exercise the explicit isolated lab path."""
    monkeypatch.setenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "true")
