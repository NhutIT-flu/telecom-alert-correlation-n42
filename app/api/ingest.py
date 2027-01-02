import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import os
from typing import Annotated, Any, Callable, Coroutine, Dict, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.api.rate_limiter import (
    InMemoryRateLimiter,
    attach_rate_limit_headers,
    build_rate_limit_exceeded_response,
    record_rate_limit_decision,
    resolve_request_rate_limiter,
)
from app.models.ingest import BatchImportResponse, IngestRequest, IngestResponse
from app.models.raw_event import RawEvent
from app.api.ingest_limits import MAX_FILE_BYTES, MAX_MESSAGE_BYTES
from app.api.admin_auth import require_admin_actor
from app.pipeline.contracts import IngressEnvelope, ingress_route

logger = logging.getLogger(__name__)


@dataclass
class IngestMetrics:
    """Bộ đếm đối soát cho cổng tiếp nhận HTTP (Module M1 - BE1 - N42-14/N42-40/N42-111)."""

    ingest_requests_total: int = 0
    ingest_accepted_total: int = 0
    ingest_queue_full_total: int = 0
    ingest_rejected_payload_too_large_total: int = 0
    ingest_rejected_unavailable_total: int = 0
    ingest_rejected_rate_limited_total: int = 0
    ingest_rejected_auth_total: int = 0
    ingest_rejected_validation_total: int = 0
    import_requests_total: int = 0
    import_requests_rejected_total: int = 0
    import_rejected_rate_limited_total: int = 0
    import_lines_total: int = 0
    import_lines_accepted_total: int = 0
    import_lines_failed_total: int = 0

    def snapshot(self) -> Dict[str, int]:
        """Trả về bản sao bộ đếm hiện tại phục vụ đối soát."""
        return {
            "ingest_requests_total": self.ingest_requests_total,
            "ingest_accepted_total": self.ingest_accepted_total,
            "ingest_queue_full_total": self.ingest_queue_full_total,
            "ingest_rejected_payload_too_large_total": self.ingest_rejected_payload_too_large_total,
            "ingest_rejected_unavailable_total": self.ingest_rejected_unavailable_total,
            "ingest_rejected_rate_limited_total": self.ingest_rejected_rate_limited_total,
            "ingest_rejected_auth_total": self.ingest_rejected_auth_total,
            "ingest_rejected_validation_total": self.ingest_rejected_validation_total,
            "import_requests_total": self.import_requests_total,
            "import_requests_rejected_total": self.import_requests_rejected_total,
            "import_rejected_rate_limited_total": self.import_rejected_rate_limited_total,
            "import_lines_total": self.import_lines_total,
            "import_lines_accepted_total": self.import_lines_accepted_total,
            "import_lines_failed_total": self.import_lines_failed_total,
        }

    def reset(self) -> None:
        """Đặt lại toàn bộ bộ đếm về 0."""
        self.ingest_requests_total = 0
        self.ingest_accepted_total = 0
        self.ingest_queue_full_total = 0
        self.ingest_rejected_payload_too_large_total = 0
        self.ingest_rejected_unavailable_total = 0
        self.ingest_rejected_rate_limited_total = 0
        self.ingest_rejected_auth_total = 0
        self.ingest_rejected_validation_total = 0
        self.import_requests_total = 0
        self.import_requests_rejected_total = 0
        self.import_rejected_rate_limited_total = 0
        self.import_lines_total = 0
        self.import_lines_accepted_total = 0
        self.import_lines_failed_total = 0


# Limiter dự phòng khi router được dùng trực tiếp không qua create_app()
default_ingest_rate_limiter = InMemoryRateLimiter()
ingest_metrics = IngestMetrics()


class RateLimitedIngestRoute(APIRoute):
    """Route tùy chỉnh áp dụng giới hạn tốc độ trước khi đọc/validate payload (N42-40)."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            limiter = resolve_request_rate_limiter(request, default_ingest_rate_limiter)
            decision = limiter.check_request(request)
            if decision.enforced:
                record_rate_limit_decision(request, decision)
                if not decision.allowed:
                    if request.url.path.endswith("/ingest"):
                        ingest_metrics.ingest_requests_total += 1
                        ingest_metrics.ingest_rejected_rate_limited_total += 1
                    elif request.url.path.endswith("/import-file"):
                        ingest_metrics.import_requests_total += 1
                        ingest_metrics.import_requests_rejected_total += 1
                        ingest_metrics.import_rejected_rate_limited_total += 1
                    logger.warning(
                        "Rate limit exceeded on %s for %s (limit=%d, window=%.2fs)",
                        request.url.path,
                        decision.key,
                        decision.limit,
                        limiter.config.window_seconds,
                    )
                    return build_rate_limit_exceeded_response(decision)

            try:
                response = await original_route_handler(request)
            except RequestValidationError:
                if request.url.path.endswith("/ingest"):
                    ingest_metrics.ingest_requests_total += 1
                    ingest_metrics.ingest_rejected_validation_total += 1
                elif request.url.path.endswith("/import-file"):
                    ingest_metrics.import_requests_total += 1
                    ingest_metrics.import_requests_rejected_total += 1
                raise
            except HTTPException as exc:
                if request.url.path.endswith("/import-file") and exc.status_code in (401, 403):
                    ingest_metrics.import_requests_total += 1
                    ingest_metrics.import_requests_rejected_total += 1
                raise

            if decision.enforced:
                attach_rate_limit_headers(response, decision)
            return response

        return custom_route_handler


router = APIRouter(prefix="/v1/events", tags=["Ingestion"], route_class=RateLimitedIngestRoute)


class TrackedIngestQueue(asyncio.Queue):
    """Hàng đợi trung chuyển giữ nhãn tuyến gắn chặt theo vòng đời _put/_get của từng mục.

    Trả về đúng RawEvent thuần ở get()/get_nowait(), không dùng id() và không đổi kiểu dữ liệu.
    """

    def _init(self, maxsize: int) -> None:
        super()._init(maxsize)
        self._routes: deque[str] = deque()
        self._pending_by_route: Dict[str, int] = {
            "udp": 0,
            "rest": 0,
            "file_import": 0,
            "file_tailer": 0,
        }
        self._next_route: Optional[str] = None

    def put_nowait_with_route(self, item: Any, route: str) -> None:
        """Đẩy item vào queue kèm nhãn tuyến xác định (dùng cho /import-file khi tắt normalization)."""
        self._next_route = route
        try:
            self.put_nowait(item)
        finally:
            self._next_route = None

    def _put(self, item: Any) -> None:
        route = self._next_route if self._next_route is not None else ingress_route(item)
        super()._put(item)
        self._routes.append(route)
        self._pending_by_route[route] = self._pending_by_route.get(route, 0) + 1

    def _get(self) -> Any:
        item = super()._get()
        if self._routes:
            route = self._routes.popleft()
            self._pending_by_route[route] = max(0, self._pending_by_route.get(route, 0) - 1)
        return item

    def pending_by_route_snapshot(self) -> Dict[str, int]:
        """Trả về bản sao bộ đếm pending theo tuyến ở O(1), gắn đúng vòng đời mục trong queue."""
        return dict(self._pending_by_route)


# Hàng đợi trung chuyển trong bộ nhớ (M1 -> BE2 Pipeline)
ingest_queue: TrackedIngestQueue = TrackedIngestQueue(maxsize=10_000)


def get_ingest_queue(request: Request) -> asyncio.Queue[RawEvent]:
    runtime = getattr(request.app.state, "normalization_runtime", None)
    if runtime is not None and (runtime.stopping or runtime.state not in ("running", "degraded")):
        raise HTTPException(status_code=503, detail="Normalization pipeline is unavailable")
    return getattr(request.app.state, "ingest_queue", ingest_queue)


def authenticate_device(request):
    cache = getattr(request.app.state, "device_registry_cache", None)
    if request.app.state.user_auth_mode == "local" and cache is None:
        raise HTTPException(503, detail="Device registry is unavailable")
    if request.app.state.user_auth_mode != "local" and (
        cache is None or os.getenv("N42_REQUIRE_REST_DEVICE_AUTH", "true").lower() in ("false", "0", "no")
    ):
        return None
    token = request.headers.get("X-Device-Token")
    authorization = request.headers.get("Authorization")
    bearer = None
    if authorization:
        parts = authorization.split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            bearer = parts[1]
    if token is not None and bearer is not None and token != bearer:
        raise HTTPException(400, detail="Conflicting device authentication tokens")
    token = token if token is not None else bearer
    if not token:
        raise HTTPException(401, detail="Missing device authentication token", headers={"WWW-Authenticate": "Bearer"})
    device = cache.token_device(token)
    if device is None:
        raise HTTPException(401, detail="Invalid device authentication token", headers={"WWW-Authenticate": "Bearer"})
    if device.status != "active":
        raise HTTPException(403, detail="Device is disabled")
    if "api" not in device.channels:
        raise HTTPException(403, detail="REST ingestion channel is not enabled for this device")
    return device


@router.post(
    "/ingest",
    status_code=status.HTTP_201_CREATED,
    response_model=IngestResponse,
    summary="Tiếp nhận bản tin Syslog qua REST API (FR-02)",
)
async def ingest_event(
    payload: IngestRequest,
    request: Request,
) -> IngestResponse:
    """Tiếp nhận bản tin thô qua REST API, đóng gói thành RawEvent và đẩy vào queue.

    Không thực hiện parse nghiệp vụ tại đây (theo nguyên tắc BE1).
    HTTP 201 là ACK hàng đợi, chưa phải commit DB. Với normalization runtime,
    event_id được giữ làm raw receipt ID và event ID nếu parse tạo được event.
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    try:
        device = authenticate_device(request)
    except HTTPException as exc:
        ingest_metrics.ingest_requests_total += 1
        if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            ingest_metrics.ingest_rejected_unavailable_total += 1
        else:
            ingest_metrics.ingest_rejected_auth_total += 1
        raise
    now_utc = datetime.now(timezone.utc)
    event_id = uuid4()
    ingest_metrics.ingest_requests_total += 1
    encoded = payload.raw_message.encode("utf-8")
    if len(encoded) > MAX_MESSAGE_BYTES:
        ingest_metrics.ingest_rejected_payload_too_large_total += 1
        raise HTTPException(status_code=413, detail="Raw message exceeds 65535 bytes")
    try:
        queue = get_ingest_queue(request)
    except HTTPException:
        ingest_metrics.ingest_rejected_unavailable_total += 1
        raise

    raw_event = RawEvent(
        payload=encoded,
        source_ip=client_ip,
        received_at=now_utc,
        channel="api",
    )

    try:
        runtime = getattr(request.app.state, "normalization_runtime", None)
        item = IngressEnvelope(
            raw_event,
            device.device_id if device else None,
            "device_token" if device else None,
            event_id,
            route="rest",
        )
        queue.put_nowait(item if runtime is not None or device else raw_event)
    except asyncio.QueueFull:
        ingest_metrics.ingest_queue_full_total += 1
        logger.warning("Ingest queue is full; dropping REST event %s", event_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ingest queue is full",
        )

    ingest_metrics.ingest_accepted_total += 1
    return IngestResponse(
        status="SUCCESS",
        event_id=event_id,
        received_at=now_utc,
    )


@router.post(
    "/import-file",
    status_code=status.HTTP_200_OK,
    response_model=BatchImportResponse,
    summary="Nhập file log batch từ máy khách (FR-03)",
)
async def import_log_file(
    request: Request,
    actor: Annotated[str, Depends(require_admin_actor)],
    file: UploadFile = File(..., description="Tệp tin log định dạng text"),
) -> BatchImportResponse:
    """Đọc từng dòng trong file log, chuyển thành RawEvent đưa vào queue.

    Xử lý an toàn: kiểm tra chống Path Traversal (TC-SEC-006), an toàn với file rỗng
    0 byte (TC-ING-013), chịu lỗi dòng hỏng mà không gián đoạn tiến trình (TC-ING-012).
    Không thực hiện parse nghiệp vụ tại đây (theo nguyên tắc BE1).
    Dòng rỗng, NUL, quá dài hoặc UTF-8 lỗi bị từ chối tại HTTP và có trong
    error_lines; các dòng đó không được tạo raw receipt. success là số dòng
    vào queue, không phải số event đã ghi DB.
    """
    filename = file.filename or ""

    # TC-SEC-006: Kiểm tra chống tấn công Path Traversal
    if ".." in filename or "/" in filename or "\\" in filename:
        ingest_metrics.import_requests_total += 1
        ingest_metrics.import_requests_rejected_total += 1
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tên tệp không hợp lệ: phát hiện dấu hiệu Path Traversal",
        )

    ingest_metrics.import_requests_total += 1
    content = await file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        ingest_metrics.import_requests_rejected_total += 1
        raise HTTPException(status_code=413, detail="Log file exceeds 10 MiB")
    try:
        queue = get_ingest_queue(request)
    except HTTPException:
        ingest_metrics.import_requests_rejected_total += 1
        raise

    # Bước 3.4 (TC-ING-013): File kích thước 0 byte
    if not content:
        return BatchImportResponse(
            total=0,
            success=0,
            failed=0,
            error_lines=[],
        )

    # Bước 3.5 (TC-ING-011, TC-ING-012): Đọc từng dòng và xử lý dòng lỗi
    raw_lines = content.splitlines()
    total = len(raw_lines)
    success = 0
    failed = 0
    error_lines: list[int] = []

    now_utc = datetime.now(timezone.utc)
    client_ip = request.client.host if request.client else "127.0.0.1"

    for line_idx, line in enumerate(raw_lines, 1):
        try:
            decoded = line.decode("utf-8")
            if len(line) > MAX_MESSAGE_BYTES or "\x00" in decoded or not decoded.strip():
                failed += 1
                error_lines.append(line_idx)
                continue

            raw_event = RawEvent(
                payload=line,
                source_ip=client_ip,
                received_at=now_utc,
                channel="file",
            )

            runtime = getattr(request.app.state, "normalization_runtime", None)
            try:
                if runtime is not None:
                    queue.put_nowait(IngressEnvelope(raw_event, route="file_import"))
                elif hasattr(queue, "put_nowait_with_route"):
                    queue.put_nowait_with_route(raw_event, "file_import")
                else:
                    queue.put_nowait(raw_event)
                success += 1
            except asyncio.QueueFull:
                logger.warning("Ingest queue full during batch file import at line %d", line_idx)
                failed += 1
                error_lines.append(line_idx)
        except UnicodeDecodeError:
            failed += 1
            error_lines.append(line_idx)

    runtime = getattr(request.app.state, "normalization_runtime", None)
    if failed and runtime is not None:
        runtime.coverage.gap = True
    ingest_metrics.import_lines_total += total
    ingest_metrics.import_lines_accepted_total += success
    ingest_metrics.import_lines_failed_total += failed

    return BatchImportResponse(
        total=total,
        success=success,
        failed=failed,
        error_lines=error_lines,
    )
