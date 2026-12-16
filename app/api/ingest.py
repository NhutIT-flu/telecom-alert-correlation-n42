import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from typing import Callable, Coroutine, Dict, Any
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile, status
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

logger = logging.getLogger(__name__)


@dataclass
class IngestMetrics:
    """Bộ đếm đối soát cho cổng tiếp nhận HTTP (Module M1 - BE1 - N42-14/N42-40)."""

    ingest_requests_total: int = 0
    ingest_accepted_total: int = 0
    ingest_queue_full_total: int = 0
    import_requests_total: int = 0
    import_lines_total: int = 0
    import_lines_accepted_total: int = 0
    import_lines_failed_total: int = 0

    def snapshot(self) -> Dict[str, int]:
        """Trả về bản sao bộ đếm hiện tại phục vụ đối soát."""
        return {
            "ingest_requests_total": self.ingest_requests_total,
            "ingest_accepted_total": self.ingest_accepted_total,
            "ingest_queue_full_total": self.ingest_queue_full_total,
            "import_requests_total": self.import_requests_total,
            "import_lines_total": self.import_lines_total,
            "import_lines_accepted_total": self.import_lines_accepted_total,
            "import_lines_failed_total": self.import_lines_failed_total,
        }

    def reset(self) -> None:
        """Đặt lại toàn bộ bộ đếm về 0."""
        self.ingest_requests_total = 0
        self.ingest_accepted_total = 0
        self.ingest_queue_full_total = 0
        self.import_requests_total = 0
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
            if not decision.enforced:
                return await original_route_handler(request)

            record_rate_limit_decision(request, decision)
            if not decision.allowed:
                logger.warning(
                    "Rate limit exceeded on %s for %s (limit=%d, window=%.2fs)",
                    request.url.path,
                    decision.key,
                    decision.limit,
                    limiter.config.window_seconds,
                )
                return build_rate_limit_exceeded_response(decision)

            response = await original_route_handler(request)
            attach_rate_limit_headers(response, decision)
            return response

        return custom_route_handler


router = APIRouter(prefix="/v1/events", tags=["Ingestion"], route_class=RateLimitedIngestRoute)

# Hàng đợi trung chuyển trong bộ nhớ (M1 -> BE2 Pipeline)
ingest_queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=10_000)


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
    """
    client_ip = request.client.host if request.client else "127.0.0.1"
    now_utc = datetime.now(timezone.utc)
    event_id = uuid4()

    raw_event = RawEvent(
        payload=payload.raw_message.encode("utf-8"),
        source_ip=client_ip,
        received_at=now_utc,
        channel="api",
    )

    ingest_metrics.ingest_requests_total += 1
    try:
        ingest_queue.put_nowait(raw_event)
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
    file: UploadFile = File(..., description="Tệp tin log định dạng text"),
) -> BatchImportResponse:
    """Đọc từng dòng trong file log, chuyển thành RawEvent đưa vào queue.

    Xử lý an toàn: kiểm tra chống Path Traversal (TC-SEC-006), an toàn với file rỗng
    0 byte (TC-ING-013), chịu lỗi dòng hỏng mà không gián đoạn tiến trình (TC-ING-012).
    Không thực hiện parse nghiệp vụ tại đây (theo nguyên tắc BE1).
    """
    filename = file.filename or ""

    # TC-SEC-006: Kiểm tra chống tấn công Path Traversal
    if ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tên tệp không hợp lệ: phát hiện dấu hiệu Path Traversal",
        )

    ingest_metrics.import_requests_total += 1
    content = await file.read()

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
            if "\x00" in decoded or not decoded.strip():
                failed += 1
                error_lines.append(line_idx)
                continue

            raw_event = RawEvent(
                payload=line,
                source_ip=client_ip,
                received_at=now_utc,
                channel="file",
            )

            try:
                ingest_queue.put_nowait(raw_event)
                success += 1
            except asyncio.QueueFull:
                logger.warning("Ingest queue full during batch file import at line %d", line_idx)
                failed += 1
                error_lines.append(line_idx)
        except UnicodeDecodeError:
            failed += 1
            error_lines.append(line_idx)

    ingest_metrics.import_lines_total += total
    ingest_metrics.import_lines_accepted_total += success
    ingest_metrics.import_lines_failed_total += failed

    return BatchImportResponse(
        total=total,
        success=success,
        failed=failed,
        error_lines=error_lines,
    )
