"""Giới hạn tốc độ tiếp nhận API (Rate Limiting - Module M1 - BE1 - N42-40).

Cơ chế lưu trạng thái in-memory (Sliding Window Log) với bộ nhớ giới hạn (bounded LRU/TTL),
đồng hồ đơn điệu (time.monotonic) và thao tác nguyên tử trong event loop asyncio đơn tiến trình.
Truy vết: FR-02, AC-01, NFR-08, TC-SEC-007.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
import ipaddress
import logging
import math
import time
from typing import Any, Callable, Deque, Dict, Optional, Tuple

from fastapi import Request, Response
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

DEFAULT_RATE_LIMIT_ENABLED = True
DEFAULT_RATE_LIMIT_REQUESTS = 100
DEFAULT_RATE_LIMIT_WINDOW_SECONDS = 1.0
DEFAULT_RATE_LIMIT_MAX_KEYS = 10_000
DEFAULT_RATE_LIMIT_PER_ROUTE = True
DEFAULT_RATE_LIMIT_TRUST_PROXY = False

_MAX_NON_IP_HOST_LEN = 128


def _require_bool(value: Any, name: str) -> bool:
    """Xác thực tham số kiểu bool thuần."""
    if type(value) is not bool:
        raise ValueError(f"{name} phải là bool, nhận được: {value!r}")
    return value


def _require_int(value: Any, name: str, *, min_value: int) -> int:
    """Xác thực tham số số nguyên thuần (từ chối bool/float) >= min_value."""
    if type(value) is not int:
        raise ValueError(f"{name} phải là số nguyên (không phải {type(value).__name__}), nhận được: {value!r}")
    if value < min_value:
        raise ValueError(f"{name} phải >= {min_value}, nhận được: {value}")
    return value


def _require_positive_float(value: Any, name: str) -> float:
    """Xác thực tham số số thực hữu hạn dương (từ chối bool/NaN/Inf)."""
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{name} phải là số thực dương, nhận được: {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{name} phải là số hữu hạn > 0, nhận được: {value!r}")
    return numeric


@dataclass(frozen=True, slots=True)
class RateLimitConfig:
    """Cấu hình giới hạn tốc độ tiếp nhận qua HTTP API (N42-40)."""

    enabled: bool = DEFAULT_RATE_LIMIT_ENABLED
    max_requests: int = DEFAULT_RATE_LIMIT_REQUESTS
    window_seconds: float = DEFAULT_RATE_LIMIT_WINDOW_SECONDS
    max_keys: int = DEFAULT_RATE_LIMIT_MAX_KEYS
    per_route: bool = DEFAULT_RATE_LIMIT_PER_ROUTE
    trust_proxy_headers: bool = DEFAULT_RATE_LIMIT_TRUST_PROXY

    def __post_init__(self) -> None:
        _require_bool(self.enabled, "enabled")
        _require_int(self.max_requests, "max_requests", min_value=1)
        object.__setattr__(
            self,
            "window_seconds",
            _require_positive_float(self.window_seconds, "window_seconds"),
        )
        _require_int(self.max_keys, "max_keys", min_value=1)
        _require_bool(self.per_route, "per_route")
        _require_bool(self.trust_proxy_headers, "trust_proxy_headers")


@dataclass
class RateLimitMetrics:
    """Bộ đếm đối soát cho lớp giới hạn tốc độ tiếp nhận HTTP (N42-40)."""

    requests_total: int = 0
    accepted_total: int = 0
    rejected_total: int = 0
    bypassed_total: int = 0
    evicted_keys_total: int = 0

    def snapshot(self, *, active_keys: int = 0) -> Dict[str, int]:
        """Trả về bản sao bộ đếm hiện tại phục vụ đối soát và kiểm thử."""
        return {
            "requests_total": self.requests_total,
            "accepted_total": self.accepted_total,
            "rejected_total": self.rejected_total,
            "bypassed_total": self.bypassed_total,
            "evicted_keys_total": self.evicted_keys_total,
            "active_keys": active_keys,
        }

    def reset(self) -> None:
        """Đặt lại toàn bộ bộ đếm về 0."""
        self.requests_total = 0
        self.accepted_total = 0
        self.rejected_total = 0
        self.bypassed_total = 0
        self.evicted_keys_total = 0


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Kết quả đánh giá một lượt gọi API đối với chính sách hạn mức."""

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: float
    reset_after_seconds: float
    key: str
    enforced: bool = True

    def to_headers(self) -> Dict[str, str]:
        """Tạo HTTP headers chuẩn thông báo hạn mức cho client."""
        if not self.enforced:
            return {}
        reset_int = max(0, math.ceil(self.reset_after_seconds))
        headers = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(self.remaining),
            "X-RateLimit-Reset": str(reset_int),
        }
        if not self.allowed:
            headers["Retry-After"] = str(max(1, math.ceil(self.retry_after_seconds)))
        return headers


def _normalize_host_token(raw_host: Optional[str]) -> Optional[str]:
    """Chuẩn hóa IP nguồn (hoặc host giả lập từ TestClient) thành khóa ổn định."""
    if not raw_host or not isinstance(raw_host, str):
        return None
    candidate = raw_host.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        sanitized = "".join(ch for ch in candidate if 32 <= ord(ch) < 127)
        if not sanitized:
            return None
        return f"host:{sanitized[:_MAX_NON_IP_HOST_LEN]}"


def extract_client_ip(request: Request, *, trust_proxy_headers: bool = False) -> str:
    """Trích xuất địa chỉ nguồn từ request; chỉ đọc X-Forwarded-For khi bật trust_proxy_headers."""
    if trust_proxy_headers:
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for:
            first_hop = forwarded_for.split(",", 1)[0].strip()
            try:
                return str(ipaddress.ip_address(first_hop))
            except ValueError:
                logger.warning("Ignoring invalid X-Forwarded-For IP token")

    client_host = request.client.host if request.client else None
    normalized = _normalize_host_token(client_host)
    return normalized if normalized is not None else "unknown"


def extract_client_key(
    request: Request,
    *,
    per_route: bool = True,
    trust_proxy_headers: bool = False,
) -> str:
    """Tạo khóa tính hạn mức theo nguồn (và tùy chọn theo route)."""
    client_ip = extract_client_ip(request, trust_proxy_headers=trust_proxy_headers)
    if per_route:
        route_key = request.url.path
        return f"{client_ip}|{route_key}"
    return client_ip


class InMemoryRateLimiter:
    """Bộ giới hạn tốc độ Sliding Window Log lưu trong RAM cho môi trường đơn tiến trình.

    Giới hạn kiến trúc: trạng thái nằm trong bộ nhớ của tiến trình hiện tại; nếu triển khai
    đa tiến trình (nhiều worker uvicorn), cần chuyển sang kho trạng thái dùng chung (ví dụ Redis).
    """

    def __init__(
        self,
        config: Optional[RateLimitConfig] = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        metrics: Optional[RateLimitMetrics] = None,
    ) -> None:
        self.config: RateLimitConfig = config or RateLimitConfig()
        self._clock = clock
        self.metrics: RateLimitMetrics = metrics or RateLimitMetrics()
        self._buckets: OrderedDict[str, Deque[float]] = OrderedDict()

    def _prune_bucket(self, bucket: Deque[float], cutoff: float) -> None:
        """Loại bỏ các dấu thời gian đã ra khỏi cửa sổ trượt."""
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def _evict_expired_or_oldest(self, cutoff: float) -> None:
        """Thu hồi key hết hạn trước khi đẩy key cũ nhất (LRU) nếu bảng đạt trần max_keys."""
        expired_keys = []
        for key, bucket in self._buckets.items():
            self._prune_bucket(bucket, cutoff)
            if not bucket:
                expired_keys.append(key)
        for key in expired_keys:
            del self._buckets[key]
            self.metrics.evicted_keys_total += 1

        while len(self._buckets) >= self.config.max_keys:
            self._buckets.popitem(last=False)
            self.metrics.evicted_keys_total += 1

    def check(self, key: str) -> RateLimitDecision:
        """Kiểm tra và ghi nhận một lượt gọi theo khóa đã chuẩn hóa.

        Thao tác thực hiện đồng bộ (không có await xen giữa) để bảo toàn tính nguyên tử
        khi nhiều coroutine xử lý request đồng thời trong cùng một event loop.
        """
        if not key or not isinstance(key, str):
            raise ValueError("Rate-limit key phải là chuỗi khác rỗng")

        self.metrics.requests_total += 1

        if not self.config.enabled:
            self.metrics.bypassed_total += 1
            self.metrics.accepted_total += 1
            return RateLimitDecision(
                allowed=True,
                limit=self.config.max_requests,
                remaining=self.config.max_requests,
                retry_after_seconds=0.0,
                reset_after_seconds=0.0,
                key=key,
                enforced=False,
            )

        now = self._clock()
        window = self.config.window_seconds
        cutoff = now - window

        bucket = self._buckets.get(key)
        if bucket is not None:
            self._prune_bucket(bucket, cutoff)
            self._buckets.move_to_end(key)
        else:
            if len(self._buckets) >= self.config.max_keys:
                self._evict_expired_or_oldest(cutoff)
            bucket = deque()
            self._buckets[key] = bucket

        current_count = len(bucket)
        if current_count >= self.config.max_requests:
            oldest_ts = bucket[0]
            retry_after = max(0.0, (oldest_ts + window) - now)
            self.metrics.rejected_total += 1
            return RateLimitDecision(
                allowed=False,
                limit=self.config.max_requests,
                remaining=0,
                retry_after_seconds=retry_after,
                reset_after_seconds=retry_after,
                key=key,
                enforced=True,
            )

        bucket.append(now)
        remaining = self.config.max_requests - len(bucket)
        reset_after = max(0.0, (bucket[0] + window) - now)
        self.metrics.accepted_total += 1
        return RateLimitDecision(
            allowed=True,
            limit=self.config.max_requests,
            remaining=remaining,
            retry_after_seconds=0.0,
            reset_after_seconds=reset_after,
            key=key,
            enforced=True,
        )

    def check_request(self, request: Request) -> RateLimitDecision:
        """Trích xuất khóa từ FastAPI Request và đánh giá hạn mức."""
        key = extract_client_key(
            request,
            per_route=self.config.per_route,
            trust_proxy_headers=self.config.trust_proxy_headers,
        )
        return self.check(key)

    def snapshot(self) -> Dict[str, Any]:
        """Trả về cấu hình hiệu lực và bộ đếm hiện tại (phục vụ đối soát)."""
        return {
            "enabled": self.config.enabled,
            "max_requests": self.config.max_requests,
            "window_seconds": self.config.window_seconds,
            "max_keys": self.config.max_keys,
            "per_route": self.config.per_route,
            "trust_proxy_headers": self.config.trust_proxy_headers,
            "metrics": self.metrics.snapshot(active_keys=len(self._buckets)),
        }

    def reset(self) -> None:
        """Xóa toàn bộ trạng thái bucket và đặt lại bộ đếm."""
        self._buckets.clear()
        self.metrics.reset()


def build_rate_limit_exceeded_response(decision: RateLimitDecision) -> JSONResponse:
    """Tạo HTTP 429 Too Many Requests đồng nhất chuẩn lỗi với N42-14 và kèm headers chuẩn."""
    return JSONResponse(
        status_code=429,
        content={"detail": "Rate limit exceeded"},
        headers=decision.to_headers(),
    )


def attach_rate_limit_headers(response: Response, decision: RateLimitDecision) -> None:
    """Gắn các header X-RateLimit-* lên phản hồi HTTP khi limiter đang bật."""
    for header_name, header_value in decision.to_headers().items():
        response.headers[header_name] = header_value


def create_rate_limit_dependency(
    get_limiter: Callable[[Request], InMemoryRateLimiter],
) -> Callable[[Request, Response], RateLimitDecision]:
    """Tạo FastAPI dependency kiểm tra hạn mức tốc độ có thể tái sử dụng cho nhiều endpoint."""

    def _dependency(request: Request, response: Response) -> RateLimitDecision:
        limiter = get_limiter(request)
        decision = limiter.check_request(request)
        if not decision.allowed:
            from fastapi import HTTPException

            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded",
                headers=decision.to_headers(),
            )
        attach_rate_limit_headers(response, decision)
        return decision

    return _dependency


def resolve_request_rate_limiter(
    request: Request,
    fallback_limiter: InMemoryRateLimiter,
) -> InMemoryRateLimiter:
    """Lấy limiter gắn trên app.state (nếu có) hoặc dùng fallback cho môi trường test trực tiếp."""
    app_state = getattr(request.app, "state", None)
    state_limiter: Optional[InMemoryRateLimiter] = getattr(app_state, "ingest_rate_limiter", None)
    return state_limiter if state_limiter is not None else fallback_limiter


def summarize_bucket_count(limiter: InMemoryRateLimiter) -> Tuple[int, int]:
    """Trả về (active_keys, total_timestamps) phục vụ kiểm tra bộ nhớ trong unit test."""
    return len(limiter._buckets), sum(len(bucket) for bucket in limiter._buckets.values())
