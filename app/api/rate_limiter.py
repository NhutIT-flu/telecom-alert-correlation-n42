"""Giới hạn tốc độ tiếp nhận API (Rate Limiting - Module M1 - BE1 - N42-40).

Cơ chế lưu trạng thái in-memory (Sliding Window Log) với bộ nhớ giới hạn theo TTL chính xác
(min-heap thời gian hết hạn), đồng hồ đơn điệu (time.monotonic) và thao tác nguyên tử
trong event loop asyncio đơn tiến trình.
Truy vết: FR-02, AC-01, NFR-08, TC-SEC-007.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from functools import lru_cache
import heapq
import ipaddress
import logging
import math
import time
from typing import Any, Awaitable, Callable, Deque, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders

logger = logging.getLogger(__name__)

# Mặc định tắt để không tự ép 429 khi chính sách ngưỡng/khóa/endpoint chưa được phê duyệt (TC-SEC-007).
# Bật tường minh qua biến môi trường N42_RATE_LIMIT_ENABLED=true khi triển khai chính sách đã chốt.
DEFAULT_RATE_LIMIT_ENABLED = False
DEFAULT_RATE_LIMIT_REQUESTS = 100
DEFAULT_RATE_LIMIT_WINDOW_SECONDS = 1.0
DEFAULT_RATE_LIMIT_MAX_KEYS = 10_000
DEFAULT_RATE_LIMIT_PER_ROUTE = True
DEFAULT_RATE_LIMIT_TRUST_PROXY = False
DEFAULT_RATE_LIMIT_TRUSTED_PROXY_HOPS = 1
DEFAULT_RATE_LIMIT_TRUSTED_PROXIES: Tuple[str, ...] = ()

MIN_RATE_LIMIT_WINDOW_SECONDS = 1e-3
_MAX_NON_IP_HOST_LEN = 128
_SATURATION_LOG_INTERVAL_SECONDS = 5.0

IPNetwork = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]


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


def _require_window_seconds(value: Any, name: str) -> float:
    """Xác thực cửa sổ thời gian là số thực hữu hạn >= MIN_RATE_LIMIT_WINDOW_SECONDS."""
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{name} phải là số thực >= {MIN_RATE_LIMIT_WINDOW_SECONDS}, nhận được: {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < MIN_RATE_LIMIT_WINDOW_SECONDS:
        raise ValueError(
            f"{name} phải là số hữu hạn >= {MIN_RATE_LIMIT_WINDOW_SECONDS}, nhận được: {value!r}",
        )
    return numeric


def _parse_proxy_network(entry: str) -> IPNetwork:
    """Parse IP hoặc CIDR proxy tin cậy, quy chuẩn mạng IPv4-mapped IPv6 về IPv4."""
    net = ipaddress.ip_network(entry, strict=False)
    if isinstance(net, ipaddress.IPv6Network) and net.network_address.ipv4_mapped is not None and net.prefixlen >= 96:
        return ipaddress.IPv4Network((net.network_address.ipv4_mapped, net.prefixlen - 96), strict=False)
    return net


def _normalize_trusted_proxies(value: Any) -> Tuple[str, ...]:
    """Xác thực và chuẩn hóa danh sách IP/CIDR proxy tin cậy."""
    if isinstance(value, (str, bytes, dict)) or not isinstance(value, Iterable):
        raise ValueError(f"trusted_proxies phải là danh sách chuỗi IP/CIDR, nhận được: {value!r}")

    normalized: List[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"trusted_proxies chứa phần tử không phải chuỗi: {item!r}")
        token = item.strip()
        if not token:
            raise ValueError("trusted_proxies không được chứa phần tử rỗng")
        try:
            net = _parse_proxy_network(token)
        except ValueError as err:
            raise ValueError(f"trusted_proxies chứa địa chỉ/CIDR không hợp lệ: {item!r}") from err
        normalized.append(str(net))
    return tuple(dict.fromkeys(normalized))


@lru_cache(maxsize=64)
def _compile_trusted_proxy_networks(proxies: Tuple[str, ...]) -> Tuple[IPNetwork, ...]:
    """Xác thực, chuẩn hóa và cache danh sách mạng proxy tin cậy."""
    normalized = _normalize_trusted_proxies(proxies)
    return tuple(_parse_proxy_network(token) for token in normalized)


def _resolve_trusted_proxy_networks(trusted_proxies: Sequence[str]) -> Tuple[IPNetwork, ...]:
    """Chuyển đổi tập proxy sang tuple hashable để tra cache đã biên dịch."""
    if isinstance(trusted_proxies, (str, bytes, dict)) or not isinstance(trusted_proxies, Iterable):
        raise ValueError(f"trusted_proxies phải là danh sách chuỗi IP/CIDR, nhận được: {trusted_proxies!r}")
    proxies_key = trusted_proxies if type(trusted_proxies) is tuple else tuple(trusted_proxies)
    try:
        return _compile_trusted_proxy_networks(proxies_key)
    except TypeError:
        _normalize_trusted_proxies(proxies_key)
        raise


@dataclass(frozen=True, slots=True)
class RateLimitConfig:
    """Cấu hình giới hạn tốc độ tiếp nhận qua HTTP API (N42-40)."""

    enabled: bool = DEFAULT_RATE_LIMIT_ENABLED
    max_requests: int = DEFAULT_RATE_LIMIT_REQUESTS
    window_seconds: float = DEFAULT_RATE_LIMIT_WINDOW_SECONDS
    max_keys: int = DEFAULT_RATE_LIMIT_MAX_KEYS
    per_route: bool = DEFAULT_RATE_LIMIT_PER_ROUTE
    trust_proxy_headers: bool = DEFAULT_RATE_LIMIT_TRUST_PROXY
    trusted_proxy_hops: int = DEFAULT_RATE_LIMIT_TRUSTED_PROXY_HOPS
    trusted_proxies: Tuple[str, ...] = DEFAULT_RATE_LIMIT_TRUSTED_PROXIES

    def __post_init__(self) -> None:
        _require_bool(self.enabled, "enabled")
        _require_int(self.max_requests, "max_requests", min_value=1)
        object.__setattr__(
            self,
            "window_seconds",
            _require_window_seconds(self.window_seconds, "window_seconds"),
        )
        _require_int(self.max_keys, "max_keys", min_value=1)
        _require_bool(self.per_route, "per_route")
        _require_bool(self.trust_proxy_headers, "trust_proxy_headers")
        _require_int(self.trusted_proxy_hops, "trusted_proxy_hops", min_value=1)
        normalized_proxies = _normalize_trusted_proxies(self.trusted_proxies)
        object.__setattr__(self, "trusted_proxies", normalized_proxies)
        if self.trust_proxy_headers and not normalized_proxies:
            raise ValueError("Phải cấu hình trusted_proxies khi bật trust_proxy_headers=True")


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


def _normalize_ip_object(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    """Quy chuẩn địa chỉ IP; chuyển IPv4-mapped IPv6 (::ffff:a.b.c.d) về IPv4 chuẩn."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return str(ip_obj.ipv4_mapped)
    return str(ip_obj)


def _normalize_host_token(raw_host: Optional[str]) -> Optional[str]:
    """Chuẩn hóa IP nguồn (hoặc host giả lập từ TestClient) thành khóa ổn định."""
    if not raw_host or not isinstance(raw_host, str):
        return None
    candidate = raw_host.strip()
    if not candidate:
        return None
    try:
        return _normalize_ip_object(ipaddress.ip_address(candidate))
    except ValueError:
        sanitized = "".join(ch for ch in candidate if 32 <= ord(ch) < 127)
        if not sanitized:
            return None
        return f"host:{sanitized[:_MAX_NON_IP_HOST_LEN]}"


def _extract_trusted_forwarded_ip(header_values: Iterable[str], *, trusted_proxy_hops: int) -> Optional[str]:
    """Lấy IP nguồn đáng tin cậy từ chuỗi X-Forwarded-For tính từ phía phải theo số hop proxy."""
    hops: List[str] = []
    for raw_header in header_values:
        for part in raw_header.split(","):
            token = part.strip()
            if token:
                hops.append(token)
    if len(hops) < trusted_proxy_hops:
        return None
    candidate = hops[len(hops) - trusted_proxy_hops]
    try:
        return _normalize_ip_object(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def _is_trusted_proxy_peer(peer_host: Optional[str], trusted_networks: Tuple[IPNetwork, ...]) -> bool:
    """Kiểm tra địa chỉ kết nối TCP trực tiếp có thuộc danh sách proxy tin cậy hay không."""
    if not peer_host or not isinstance(peer_host, str) or not trusted_networks:
        return False
    try:
        ip_obj = ipaddress.ip_address(peer_host.strip())
    except ValueError:
        return False
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return any(ip_obj in net for net in trusted_networks)


def extract_client_ip(
    request: Request,
    *,
    trust_proxy_headers: bool = False,
    trusted_proxy_hops: int = DEFAULT_RATE_LIMIT_TRUSTED_PROXY_HOPS,
    trusted_proxies: Sequence[str] = DEFAULT_RATE_LIMIT_TRUSTED_PROXIES,
    _trusted_proxy_networks: Optional[Tuple[IPNetwork, ...]] = None,
) -> str:
    """Trích xuất địa chỉ nguồn; chỉ đọc X-Forwarded-For khi TCP peer thuộc trusted_proxies."""
    client_host = request.client.host if request.client else None
    normalized_peer = _normalize_host_token(client_host)
    fallback_ip = normalized_peer if normalized_peer is not None else "unknown"

    if trust_proxy_headers:
        trusted_networks = (
            _trusted_proxy_networks
            if _trusted_proxy_networks is not None
            else _resolve_trusted_proxy_networks(trusted_proxies)
        )
        forwarded_headers = request.headers.getlist("x-forwarded-for")

        if not _is_trusted_proxy_peer(client_host, trusted_networks):
            if forwarded_headers:
                logger.warning("Ignoring X-Forwarded-For header from untrusted peer %s", fallback_ip)
            return fallback_ip

        if forwarded_headers:
            forwarded_ip = _extract_trusted_forwarded_ip(
                forwarded_headers,
                trusted_proxy_hops=trusted_proxy_hops,
            )
            if forwarded_ip is not None:
                return forwarded_ip
            logger.warning("Ignoring invalid or short X-Forwarded-For header chain from proxy %s", fallback_ip)

    return fallback_ip


def _extract_route_template(request: Request) -> str:
    """Lấy route template đầy đủ (gồm prefix khi include_router) để tránh đụng bucket giữa các prefix."""
    fastapi_ctx = request.scope.get("fastapi")
    effective_ctx = fastapi_ctx.get("effective_route_context") if isinstance(fastapi_ctx, dict) else None
    route = request.scope.get("route")
    template = getattr(effective_ctx, "path", None) or getattr(route, "path", None)
    if isinstance(template, str) and template:
        root_path = request.scope.get("root_path", "")
        if isinstance(root_path, str) and root_path:
            return f"{root_path.rstrip('/')}{template}"
        return template
    return request.url.path


def extract_client_key(
    request: Request,
    *,
    per_route: bool = True,
    trust_proxy_headers: bool = False,
    trusted_proxy_hops: int = DEFAULT_RATE_LIMIT_TRUSTED_PROXY_HOPS,
    trusted_proxies: Sequence[str] = DEFAULT_RATE_LIMIT_TRUSTED_PROXIES,
    _trusted_proxy_networks: Optional[Tuple[IPNetwork, ...]] = None,
) -> str:
    """Tạo khóa tính hạn mức theo nguồn (và tùy chọn theo route template)."""
    client_ip = extract_client_ip(
        request,
        trust_proxy_headers=trust_proxy_headers,
        trusted_proxy_hops=trusted_proxy_hops,
        trusted_proxies=trusted_proxies,
        _trusted_proxy_networks=_trusted_proxy_networks,
    )
    if per_route:
        return f"{client_ip}|{_extract_route_template(request)}"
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
        self._trusted_proxy_networks: Tuple[IPNetwork, ...] = _compile_trusted_proxy_networks(
            self.config.trusted_proxies
        )
        self._buckets: Dict[str, Deque[float]] = {}
        self._key_expiries: Dict[str, float] = {}
        self._key_generations: Dict[str, int] = {}
        self._expiry_heap: List[Tuple[float, int, str]] = []
        self._next_generation: int = 0
        self._last_saturation_log_at: Optional[float] = None

    def _prune_bucket(self, bucket: Deque[float], cutoff: float) -> None:
        """Loại bỏ các dấu thời gian đã ra khỏi cửa sổ trượt."""
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def _remove_bucket(self, key: str) -> None:
        """Gỡ hoàn toàn một bucket đã hết hạn khỏi các bảng chỉ mục."""
        self._buckets.pop(key, None)
        self._key_expiries.pop(key, None)
        self._key_generations.pop(key, None)

    def _evict_expired_buckets(self, now: float, cutoff: float) -> Optional[float]:
        """Thu hồi chính xác các bucket đã hết cửa sổ theo min-heap; không bao giờ xóa bucket còn hạn.

        Trả về thời điểm hết hạn sớm nhất của bucket đang hoạt động nếu bảng vẫn đầy sau khi dọn,
        hoặc None nếu đã có slot trống.
        """
        window = self.config.window_seconds

        while self._expiry_heap:
            exp_ts, gen, key = self._expiry_heap[0]
            if self._key_generations.get(key) != gen:
                heapq.heappop(self._expiry_heap)
                continue

            actual_exp = self._key_expiries.get(key)
            if actual_exp is None:
                heapq.heappop(self._expiry_heap)
                continue

            if exp_ts < actual_exp:
                heapq.heappop(self._expiry_heap)
                heapq.heappush(self._expiry_heap, (actual_exp, gen, key))
                continue

            bucket = self._buckets.get(key)
            if not bucket:
                heapq.heappop(self._expiry_heap)
                self._remove_bucket(key)
                continue

            if bucket[-1] <= cutoff:
                heapq.heappop(self._expiry_heap)
                self._remove_bucket(key)
                self.metrics.evicted_keys_total += 1
                continue

            # Phần tử hết hạn sớm nhất vẫn còn hiệu lực (chưa hết cửa sổ)
            if len(self._buckets) >= self.config.max_keys:
                return bucket[-1] + window
            return None

        if len(self._buckets) >= self.config.max_keys:
            return now + window
        return None

    def _record_bypass(self, key: str) -> RateLimitDecision:
        """Ghi nhận lượt đi qua không áp hạn mức khi limiter đang tắt."""
        self.metrics.requests_total += 1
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

    def check(self, key: str) -> RateLimitDecision:
        """Kiểm tra và ghi nhận một lượt gọi theo khóa đã chuẩn hóa.

        Thao tác thực hiện đồng bộ (không có await xen giữa) để bảo toàn tính nguyên tử
        khi nhiều coroutine xử lý request đồng thời trong cùng một event loop.
        """
        if not key or not isinstance(key, str):
            raise ValueError("Rate-limit key phải là chuỗi khác rỗng")

        if not self.config.enabled:
            return self._record_bypass(key)

        self.metrics.requests_total += 1

        now = self._clock()
        window = self.config.window_seconds
        cutoff = now - window

        bucket = self._buckets.get(key)
        if bucket is not None:
            self._prune_bucket(bucket, cutoff)
        else:
            if len(self._buckets) >= self.config.max_keys:
                earliest_expiry = self._evict_expired_buckets(now, cutoff)
                if len(self._buckets) >= self.config.max_keys:
                    retry_after = max(0.0, (earliest_expiry - now) if earliest_expiry is not None else window)
                    if (
                        self._last_saturation_log_at is None
                        or (now - self._last_saturation_log_at) >= _SATURATION_LOG_INTERVAL_SECONDS
                    ):
                        self._last_saturation_log_at = now
                        logger.warning(
                            "Rate-limit table saturated with %d active keys; rejecting unseen key fail-closed",
                            len(self._buckets),
                        )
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

            bucket = deque()
            self._buckets[key] = bucket
            self._next_generation += 1
            gen = self._next_generation
            self._key_generations[key] = gen
            expires_at = now + window
            self._key_expiries[key] = expires_at
            heapq.heappush(self._expiry_heap, (expires_at, gen, key))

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
        self._key_expiries[key] = now + window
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
        """Trích xuất khóa từ FastAPI Request và đánh giá hạn mức; bỏ qua parse khóa khi đang tắt."""
        if not self.config.enabled:
            return self._record_bypass("disabled")
        key = extract_client_key(
            request,
            per_route=self.config.per_route,
            trust_proxy_headers=self.config.trust_proxy_headers,
            trusted_proxy_hops=self.config.trusted_proxy_hops,
            trusted_proxies=self.config.trusted_proxies,
            _trusted_proxy_networks=self._trusted_proxy_networks,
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
            "trusted_proxy_hops": self.config.trusted_proxy_hops,
            "trusted_proxies": list(self.config.trusted_proxies),
            "metrics": self.metrics.snapshot(active_keys=len(self._buckets)),
        }

    def reset(self) -> None:
        """Xóa toàn bộ trạng thái bucket và đặt lại bộ đếm."""
        self._buckets.clear()
        self._key_expiries.clear()
        self._key_generations.clear()
        self._expiry_heap.clear()
        self._next_generation = 0
        self._last_saturation_log_at = None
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


def record_rate_limit_decision(request: Request, decision: RateLimitDecision) -> None:
    """Lưu quyết định rate limit vào scope state để ASGI middleware gắn header kể cả khi ném exception."""
    request.state.rate_limit_decision = decision


class RateLimitHeaderMiddleware:
    """ASGI middleware gắn header X-RateLimit-* lên cả các phản hồi lỗi (400/422/503)."""

    def __init__(self, app: Callable[..., Awaitable[None]]) -> None:
        self.app = app

    async def __call__(
        self,
        scope: Dict[str, Any],
        receive: Callable[[], Awaitable[Dict[str, Any]]],
        send: Callable[[Dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_rate_limit_headers(message: Dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                state = scope.get("state")
                decision = state.get("rate_limit_decision") if isinstance(state, dict) else None
                if isinstance(decision, RateLimitDecision) and decision.enforced:
                    headers = MutableHeaders(scope=message)
                    for header_name, header_value in decision.to_headers().items():
                        if header_name not in headers:
                            headers[header_name] = header_value
            await send(message)

        await self.app(scope, receive, send_with_rate_limit_headers)


def create_rate_limit_dependency(
    get_limiter: Callable[[Request], InMemoryRateLimiter],
) -> Callable[[Request, Response], RateLimitDecision]:
    """Tạo FastAPI dependency kiểm tra hạn mức tốc độ có thể tái sử dụng cho nhiều endpoint."""

    def _dependency(request: Request, response: Response) -> RateLimitDecision:
        limiter = get_limiter(request)
        decision = limiter.check_request(request)
        if not decision.enforced:
            return decision
        record_rate_limit_decision(request, decision)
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
