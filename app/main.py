from contextlib import asynccontextmanager
import logging
import math
import os
from typing import Literal, Optional, cast

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.ingest import ingest_metrics, ingest_queue, router as ingest_router
from app.api.rate_limiter import (
    DEFAULT_RATE_LIMIT_ENABLED,
    DEFAULT_RATE_LIMIT_MAX_KEYS,
    DEFAULT_RATE_LIMIT_PER_ROUTE,
    DEFAULT_RATE_LIMIT_REQUESTS,
    DEFAULT_RATE_LIMIT_TRUST_PROXY,
    DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
    InMemoryRateLimiter,
    RateLimitConfig,
)
from app.api.rules import router as rules_router
from app.receiver.consumer import RawEventQueueConsumer, parse_source_timezone
from app.receiver.file_tailer import (
    DEFAULT_ROTATION_MODE,
    DEFAULT_ROTATION_NAMING,
    FileTailer,
    FileTailerConfig,
)
from app.receiver.protocol import DEFAULT_MAX_UDP_PAYLOAD_BYTES
from app.receiver.server import (
    DEFAULT_QUEUE_SIZE,
    DEFAULT_SO_RCVBUF,
    DEFAULT_UDP_HOST,
    DEFAULT_UDP_PORT,
    SyslogReceiverServer,
)

logger = logging.getLogger(__name__)


def _parse_int_env(
    name: str,
    default: int,
    *,
    min_value: int,
    max_value: Optional[int] = None,
) -> int:
    """Đọc cấu hình số nguyên từ biến môi trường và kiểm tra miền hợp lệ."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as err:
        raise ValueError(f"{name} không hợp lệ: '{raw}'") from err
    if value < min_value:
        raise ValueError(f"{name} phải >= {min_value}, nhận được: {value}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name} phải <= {max_value}, nhận được: {value}")
    return value


def _parse_bool_env(name: str, default: bool) -> bool:
    """Đọc cấu hình boolean từ biến môi trường và từ chối giá trị không hợp lệ."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    normalized = raw.strip().lower()
    if normalized in ("true", "1", "yes"):
        return True
    if normalized in ("false", "0", "no"):
        return False
    raise ValueError(f"{name} không hợp lệ: '{raw}'")


def _parse_positive_float_env(name: str, default: float) -> float:
    """Đọc cấu hình số thực dương hữu hạn từ biến môi trường."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as err:
        raise ValueError(f"{name} không hợp lệ: '{raw}'") from err
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{name} phải là số hữu hạn > 0, nhận được: {value}")
    return value


def build_rate_limit_config_from_env() -> RateLimitConfig:
    """Đọc chính sách giới hạn tốc độ tiếp nhận API từ biến môi trường N42_RATE_LIMIT_*."""
    return RateLimitConfig(
        enabled=_parse_bool_env("N42_RATE_LIMIT_ENABLED", DEFAULT_RATE_LIMIT_ENABLED),
        max_requests=_parse_int_env("N42_RATE_LIMIT_REQUESTS", DEFAULT_RATE_LIMIT_REQUESTS, min_value=1),
        window_seconds=_parse_positive_float_env(
            "N42_RATE_LIMIT_WINDOW_SECONDS",
            DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
        ),
        max_keys=_parse_int_env("N42_RATE_LIMIT_MAX_KEYS", DEFAULT_RATE_LIMIT_MAX_KEYS, min_value=1),
        per_route=_parse_bool_env("N42_RATE_LIMIT_PER_ROUTE", DEFAULT_RATE_LIMIT_PER_ROUTE),
        trust_proxy_headers=_parse_bool_env("N42_RATE_LIMIT_TRUST_PROXY", DEFAULT_RATE_LIMIT_TRUST_PROXY),
    )


def _configure_app_logging() -> None:
    """Đảm bảo logger 'app' xuất log INFO khi chạy dưới Uvicorn (vốn không cấu hình root logger)."""
    app_logger = logging.getLogger("app")
    if app_logger.level == logging.NOTSET:
        app_logger.setLevel(logging.INFO)
    if not app_logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler()
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        app_logger.addHandler(handler)
        app_logger.propagate = False


@asynccontextmanager
async def lifespan(application: FastAPI):
    _configure_app_logging()

    # Tích hợp Syslog UDP Receiver vào vòng đời ứng dụng (DoD N42-13, N42-32)
    receiver: Optional[SyslogReceiverServer] = None
    udp_consumer: Optional[RawEventQueueConsumer] = None
    enable_udp = os.getenv("N42_ENABLE_UDP_RECEIVER", "true").lower() in ("true", "1", "yes")
    enable_udp_consumer = os.getenv("N42_ENABLE_UDP_CONSUMER", "false").lower() in ("true", "1", "yes")

    if enable_udp:
        udp_host = os.getenv("N42_UDP_HOST", DEFAULT_UDP_HOST)
        udp_port = _parse_int_env("N42_UDP_PORT", DEFAULT_UDP_PORT, min_value=0, max_value=65535)
        udp_so_rcvbuf = _parse_int_env("N42_UDP_SO_RCVBUF", DEFAULT_SO_RCVBUF, min_value=0)
        udp_queue_size = _parse_int_env("N42_UDP_QUEUE_SIZE", DEFAULT_QUEUE_SIZE, min_value=1)
        udp_max_payload_bytes = _parse_int_env("N42_UDP_MAX_PAYLOAD_BYTES", DEFAULT_MAX_UDP_PAYLOAD_BYTES, min_value=1)
        source_timezone = parse_source_timezone(os.getenv("N42_SOURCE_TIMEZONE"))
        receiver = SyslogReceiverServer(
            host=udp_host,
            port=udp_port,
            queue_size=udp_queue_size,
            so_rcvbuf=udp_so_rcvbuf,
            max_payload_bytes=udp_max_payload_bytes,
        )
        await receiver.start()
        application.state.syslog_receiver = receiver
        application.state.udp_queue = receiver.queue

        if enable_udp_consumer:
            udp_consumer = RawEventQueueConsumer(queue=receiver.queue, source_timezone=source_timezone)
            await udp_consumer.start()
            application.state.udp_consumer = udp_consumer

    # Tích hợp File Watcher / Tailer vào vòng đời ứng dụng (DoD N42-22)
    file_tailer: Optional[FileTailer] = None
    enable_tailer = os.getenv("N42_ENABLE_FILE_TAILER", "false").lower() in ("true", "1", "yes")
    tailer_path = os.getenv("N42_FILE_TAILER_PATH")

    if enable_tailer and tailer_path:
        lab_dir = os.getenv("N42_LAB_LOGS_DIR")
        rotation_mode = cast(
            Literal["rename", "rename_or_truncate"],
            os.getenv("N42_FILE_TAILER_ROTATION_MODE", DEFAULT_ROTATION_MODE),
        )
        rotation_naming = cast(
            Literal["auto", "logrotate", "sequential"],
            os.getenv("N42_FILE_TAILER_ROTATION_NAMING", DEFAULT_ROTATION_NAMING),
        )
        poll_interval_raw = os.getenv("N42_FILE_TAILER_POLL_INTERVAL", "0.1")
        try:
            poll_interval = float(poll_interval_raw)
        except ValueError as err:
            raise ValueError(f"N42_FILE_TAILER_POLL_INTERVAL không hợp lệ: '{poll_interval_raw}'") from err
        config = FileTailerConfig(
            file_path=tailer_path,
            allowed_dir=lab_dir,
            poll_interval=poll_interval,
            from_beginning=os.getenv("N42_FILE_TAILER_FROM_BEGINNING", "false").lower() in ("true", "1", "yes"),
            rotation_mode=rotation_mode,
            rotation_naming=rotation_naming,
        )
        file_tailer = FileTailer(config=config, queue=ingest_queue)
        await file_tailer.start()
        application.state.file_tailer = file_tailer

    try:
        yield
    finally:
        if file_tailer and file_tailer.is_running:
            await file_tailer.stop()
        if udp_consumer and udp_consumer.is_running:
            await udp_consumer.stop()
        if receiver and receiver.is_running:
            await receiver.stop()


def create_app() -> FastAPI:
    application = FastAPI(
        title="N42 — Hệ thống phân tích cảnh báo mạng",
        version="0.1.0",
        description="Khung ứng dụng khởi đầu cho dự án N4.2.",
        lifespan=lifespan,
    )
    application.state.ingest_rate_limiter = InMemoryRateLimiter(build_rate_limit_config_from_env())
    application.state.ingest_metrics = ingest_metrics
    application.include_router(health_router, prefix="/api", tags=["Health"])
    application.include_router(ingest_router, prefix="/api")
    # Lab-only, read-only contract; no new identity or role system in N42-38.
    if os.getenv("N42_ENABLE_RULE_READ_API", "false").lower() in ("true", "1", "yes"):
        application.include_router(rules_router, prefix="/api")
    return application


app = create_app()
