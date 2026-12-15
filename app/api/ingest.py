import asyncio
from datetime import datetime, timezone
import logging
import os
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status

from app.models.ingest import BatchImportResponse, IngestRequest, IngestResponse
from app.models.raw_event import RawEvent
from app.api.ingest_limits import MAX_FILE_BYTES, MAX_MESSAGE_BYTES
from app.api.admin_auth import require_admin_actor
from app.pipeline.contracts import IngressEnvelope

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/events", tags=["Ingestion"])

# Hàng đợi trung chuyển trong bộ nhớ (M1 -> BE2 Pipeline)
ingest_queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=10_000)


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
    device = authenticate_device(request)
    now_utc = datetime.now(timezone.utc)
    event_id = uuid4()
    encoded = payload.raw_message.encode("utf-8")
    if len(encoded) > MAX_MESSAGE_BYTES:
        raise HTTPException(status_code=413, detail="Raw message exceeds 65535 bytes")
    queue = get_ingest_queue(request)

    raw_event = RawEvent(
        payload=encoded,
        source_ip=client_ip,
        received_at=now_utc,
        channel="api",
    )

    try:
        runtime = getattr(request.app.state, "normalization_runtime", None)
        item = IngressEnvelope(
            raw_event, device.device_id if device else None, "device_token" if device else None, event_id
        )
        queue.put_nowait(item if runtime is not None or device else raw_event)
    except asyncio.QueueFull:
        logger.warning("Ingest queue is full; dropping REST event %s", event_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ingest queue is full",
        )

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
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tên tệp không hợp lệ: phát hiện dấu hiệu Path Traversal",
        )

    content = await file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="Log file exceeds 10 MiB")
    queue = get_ingest_queue(request)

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

            try:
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
    return BatchImportResponse(
        total=total,
        success=success,
        failed=failed,
        error_lines=error_lines,
    )
