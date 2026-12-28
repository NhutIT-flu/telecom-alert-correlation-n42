import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import logging
import math
import os
from typing import Callable, Literal, Optional, Tuple, cast
from uuid import uuid4

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from app.api.alert_stream import router as alert_stream_router
from app.api.event_stream import router as event_stream_router
from app.api.events import router as events_router
from app.api.event_raws import router as event_raws_router
from app.api.alerts import router as alerts_router
from app.api.statistics import router as statistics_router
from app.api.devices import router as devices_router
from app.api.devices import udp_router
from app.api.user_auth import router as user_auth_router
from app.api.users import router as users_router
from app.security.http_policy import local_auth_middleware
from app.security.local_auth import is_http_loopback_origin
from app.pipeline.device_cache import DeviceRegistryCache
from app.store.device_registry import DeviceRegistryStore
from app.api.health import router as health_router
from app.api.ingest import ingest_metrics, ingest_queue, router as ingest_router
from app.api.rate_limiter import (
    DEFAULT_RATE_LIMIT_ENABLED,
    DEFAULT_RATE_LIMIT_MAX_KEYS,
    DEFAULT_RATE_LIMIT_PER_ROUTE,
    DEFAULT_RATE_LIMIT_REQUESTS,
    DEFAULT_RATE_LIMIT_TRUSTED_PROXIES,
    DEFAULT_RATE_LIMIT_TRUSTED_PROXY_HOPS,
    DEFAULT_RATE_LIMIT_TRUST_PROXY,
    DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
    MIN_RATE_LIMIT_WINDOW_SECONDS,
    InMemoryRateLimiter,
    RateLimitConfig,
    RateLimitHeaderMiddleware,
)
from app.api.rules import router as rules_router, rule_read_lifespan
from app.api.validation import request_validation_handler
from app.api.pipeline_health import router as pipeline_health_router
from app.api.ingest_limits import IngestBodyLimit
from app.pipeline.runtime import NormalizationRuntime
from app.pipeline.ip_conflict_mapping import load_network_domains
from app.pipeline.source_context import SourceInventory
from app.store.normalization import NormalizationStore
from app.store import alert_stream as alert_stream_store
from app.api.sse import validate_sse_env_config
from app.store import event_stream as event_stream_store
from app.store.event_read import EventStoreUnavailable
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

from app.workers.batch_insert import (
    DEFAULT_DEAD_LETTER_FALLBACK_PATH,
    BatchInsertWorker,
    BatchWriterConfig,
)

from app.services.rule_bootstrap import bootstrap_rules_from_environment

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


def _parse_float_env(name: str, default: float, *, min_value: float, allow_equal: bool = True) -> float:
    """Đọc cấu hình số thực từ biến môi trường và kiểm tra miền hợp lệ."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as err:
        raise ValueError(f"{name} không hợp lệ: '{raw}'") from err
    if not math.isfinite(value):
        raise ValueError(f"{name} phải là số hữu hạn, nhận được: {value}")
    if allow_equal and value < min_value:
        raise ValueError(f"{name} phải >= {min_value}, nhận được: {value}")
    if not allow_equal and value <= min_value:
        raise ValueError(f"{name} phải > {min_value}, nhận được: {value}")
    return value


def _parse_csv_env(name: str, default: Tuple[str, ...]) -> Tuple[str, ...]:
    """Đọc danh sách chuỗi phân tách dấu phẩy từ biến môi trường, từ chối phần tử rỗng."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    parts = [part.strip() for part in raw.split(",")]
    if any(not part for part in parts):
        raise ValueError(f"{name} chứa mục rỗng không hợp lệ: '{raw}'")
    return tuple(parts)


def build_rate_limit_config_from_env() -> RateLimitConfig:
    """Đọc chính sách giới hạn tốc độ tiếp nhận API từ biến môi trường N42_RATE_LIMIT_*."""
    return RateLimitConfig(
        enabled=_parse_bool_env("N42_RATE_LIMIT_ENABLED", DEFAULT_RATE_LIMIT_ENABLED),
        max_requests=_parse_int_env("N42_RATE_LIMIT_REQUESTS", DEFAULT_RATE_LIMIT_REQUESTS, min_value=1),
        window_seconds=_parse_float_env(
            "N42_RATE_LIMIT_WINDOW_SECONDS",
            DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
            min_value=MIN_RATE_LIMIT_WINDOW_SECONDS,
            allow_equal=True,
        ),
        max_keys=_parse_int_env("N42_RATE_LIMIT_MAX_KEYS", DEFAULT_RATE_LIMIT_MAX_KEYS, min_value=1),
        per_route=_parse_bool_env("N42_RATE_LIMIT_PER_ROUTE", DEFAULT_RATE_LIMIT_PER_ROUTE),
        trust_proxy_headers=_parse_bool_env("N42_RATE_LIMIT_TRUST_PROXY", DEFAULT_RATE_LIMIT_TRUST_PROXY),
        trusted_proxy_hops=_parse_int_env(
            "N42_RATE_LIMIT_TRUSTED_PROXY_HOPS",
            DEFAULT_RATE_LIMIT_TRUSTED_PROXY_HOPS,
            min_value=1,
        ),
        trusted_proxies=_parse_csv_env("N42_RATE_LIMIT_TRUSTED_PROXIES", DEFAULT_RATE_LIMIT_TRUSTED_PROXIES),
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


async def _stream_retention_loop(
    dsn: str,
    retention_hours: int,
    prune_fn: Callable[..., int],
    label: str,
) -> None:
    """Định kỳ dọn locator outbox hết hạn mà không xóa bản ghi events/alerts."""
    while True:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=retention_hours)
        try:
            removed = await asyncio.to_thread(prune_fn, dsn, before=cutoff)
            if removed:
                logger.info("Pruned %d expired %s stream outbox rows", removed, label)
        except EventStoreUnavailable:
            logger.warning("%s stream retention pass failed; will retry", label)
        await asyncio.sleep(3600)


async def _alert_stream_lease_loop(dsn: str, owner_token: str, interval_seconds: float = 30.0) -> None:
    """Định kỳ gia hạn lease bật trigger alert_stream_outbox khi tiến trình đang chạy."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await asyncio.to_thread(alert_stream_store.renew_stream_lease, dsn, owner_token=owner_token)
        except RuntimeError:
            logger.exception("Alert stream lease schema error during renewal")
            return


@asynccontextmanager
async def lifespan(application: FastAPI):
    async with rule_read_lifespan(application):
        async with _pipeline_lifespan(application):
            yield


@asynccontextmanager
async def _pipeline_lifespan(application: FastAPI):
    _configure_app_logging()
    await asyncio.to_thread(bootstrap_rules_from_environment)

    # Tích hợp Syslog UDP Receiver, File Tailer và BatchInsertWorker vào vòng đời ứng dụng
    receiver: Optional[SyslogReceiverServer] = None
    udp_consumer: Optional[RawEventQueueConsumer] = None
    enable_udp = os.getenv("N42_ENABLE_UDP_RECEIVER", "true").lower() in ("true", "1", "yes")
    enable_udp_consumer = os.getenv("N42_ENABLE_UDP_CONSUMER", "false").lower() in ("true", "1", "yes")

    batch_writer: Optional[BatchInsertWorker] = None
    enable_batch_writer = os.getenv("N42_ENABLE_BATCH_WRITER", "false").lower() in ("true", "1", "yes")
    file_tailer: Optional[FileTailer] = None
    pipeline = None
    device_cache = None
    queue = ingest_queue

    retention_tasks: list[asyncio.Task[None]] = []
    retention_dsn = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL") or ""
    alert_stream_enabled = os.getenv("N42_ENABLE_ALERT_STREAM", "false").lower() in ("true", "1", "yes")
    alert_lease_owner: Optional[str] = None
    try:
        if retention_dsn.strip():
            if os.getenv("N42_ENABLE_EVENT_STREAM", "false").lower() in ("true", "1", "yes"):
                event_retention_hours = _parse_int_env("N42_EVENT_STREAM_RETENTION_HOURS", 168, min_value=24)
                retention_tasks.append(
                    asyncio.create_task(
                        _stream_retention_loop(retention_dsn, event_retention_hours, event_stream_store.prune, "event")
                    )
                )
            if alert_stream_enabled:
                alert_lease_owner = uuid4().hex
                await asyncio.to_thread(
                    alert_stream_store.acquire_stream_lease, retention_dsn, owner_token=alert_lease_owner
                )
                alert_retention_hours = _parse_int_env("N42_ALERT_STREAM_RETENTION_HOURS", 168, min_value=24)
                retention_tasks.append(
                    asyncio.create_task(
                        _stream_retention_loop(retention_dsn, alert_retention_hours, alert_stream_store.prune, "alert")
                    )
                )
                retention_tasks.append(asyncio.create_task(_alert_stream_lease_loop(retention_dsn, alert_lease_owner)))

        enable_normalization = os.getenv("N42_ENABLE_NORMALIZATION", "false").lower() in ("true", "1", "yes")
        factory = getattr(application.state, "normalization_store_factory", None)
        if enable_batch_writer and (enable_normalization or factory is not None):
            raise ValueError("N42_ENABLE_NORMALIZATION and N42_ENABLE_BATCH_WRITER cannot be enabled together")
        if enable_normalization or factory is not None:
            dsn = os.getenv("N42_DATABASE_DSN")
            if factory is None and not dsn:
                raise ValueError("N42_DATABASE_DSN is required for normalization")
            normalization_store = factory() if factory else NormalizationStore(dsn)
            inventory = getattr(application.state, "source_inventory", None)
            registry_factory = getattr(application.state, "device_registry_store_factory", None)
            registry_dsn = getattr(normalization_store, "dsn", None)
            if registry_factory is not None or (registry_dsn and inventory is None):
                registry_store = registry_factory() if registry_factory else DeviceRegistryStore(registry_dsn)
                await asyncio.to_thread(registry_store.seed_legacy, os.getenv("N42_SOURCE_INVENTORY"))
                device_cache = DeviceRegistryCache(
                    registry_store,
                    float(os.getenv("N42_DEVICE_CACHE_REFRESH_SECONDS", "5")),
                    float(os.getenv("N42_DEVICE_CACHE_MAX_STALE_SECONDS", "30")),
                )
                device_cache.allowlist_enabled = os.getenv("N42_UDP_ALLOWLIST_ENABLED", "true").lower() not in (
                    "false",
                    "0",
                    "no",
                )
                await device_cache.start()
                application.state.device_registry_store = registry_store
                application.state.device_registry_cache = device_cache
                inventory = device_cache
            if inventory is None:
                inventory = SourceInventory.from_file(
                    os.getenv("N42_SOURCE_INVENTORY"), timezone_name=os.getenv("N42_SOURCE_TIMEZONE", "UTC")
                )
            pipeline = NormalizationRuntime(
                normalization_store,
                inventory=inventory,
                network_domains=load_network_domains(os.getenv("N42_IP_CONFLICT_NETWORK_CONTEXT_FILE")),
                scope=os.getenv("N42_CORRELATION_SCOPE", "live"),
                queue_size=_parse_int_env("N42_NORMALIZATION_QUEUE_SIZE", DEFAULT_QUEUE_SIZE, min_value=1),
            )
            application.state.normalization_runtime = pipeline
            queue = pipeline.queue
            application.state.ingest_queue = queue
            await pipeline.start()
        if enable_udp:
            udp_host = os.getenv("N42_UDP_HOST", DEFAULT_UDP_HOST)
            udp_port = _parse_int_env("N42_UDP_PORT", DEFAULT_UDP_PORT, min_value=0, max_value=65535)
            udp_so_rcvbuf = _parse_int_env("N42_UDP_SO_RCVBUF", DEFAULT_SO_RCVBUF, min_value=0)
            udp_queue_size = _parse_int_env("N42_UDP_QUEUE_SIZE", DEFAULT_QUEUE_SIZE, min_value=1)
            udp_max_payload_bytes = _parse_int_env(
                "N42_UDP_MAX_PAYLOAD_BYTES", DEFAULT_MAX_UDP_PAYLOAD_BYTES, min_value=1
            )
            source_timezone = parse_source_timezone(os.getenv("N42_SOURCE_TIMEZONE"))
            receiver = SyslogReceiverServer(
                host=udp_host,
                port=udp_port,
                queue_size=udp_queue_size,
                so_rcvbuf=udp_so_rcvbuf,
                max_payload_bytes=udp_max_payload_bytes,
                queue=queue if pipeline else None,
                device_cache=device_cache,
            )
            await receiver.start()
            application.state.syslog_receiver = receiver
            application.state.udp_queue = receiver.queue

            if enable_udp_consumer and pipeline is None:
                udp_consumer = RawEventQueueConsumer(queue=receiver.queue, source_timezone=source_timezone)
                await udp_consumer.start()
                application.state.udp_consumer = udp_consumer

        # Tích hợp File Watcher / Tailer vào vòng đời ứng dụng (DoD N42-22)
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
            file_tailer = FileTailer(config=config, queue=queue)
            await file_tailer.start()
            application.state.file_tailer = file_tailer

        # Tích hợp BatchInsertWorker vào vòng đời ứng dụng (N42-31)
        if enable_batch_writer:
            batch_dsn = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL") or ""
            if not batch_dsn.strip():
                raise ValueError("N42_ENABLE_BATCH_WRITER=true yêu cầu N42_DATABASE_DSN hoặc DATABASE_URL")
            batch_source = os.getenv("N42_BATCH_WRITER_SOURCE", "udp" if receiver is not None else "ingest").lower()
            if batch_source not in ("udp", "ingest"):
                raise ValueError(
                    f"N42_BATCH_WRITER_SOURCE không hợp lệ: '{batch_source}' (chỉ hỗ trợ 'udp' hoặc 'ingest')"
                )
            if batch_source == "udp":
                if receiver is None:
                    raise ValueError("N42_BATCH_WRITER_SOURCE=udp yêu cầu N42_ENABLE_UDP_RECEIVER=true")
                if enable_udp_consumer:
                    raise ValueError(
                        "Không thể bật đồng thời N42_ENABLE_UDP_CONSUMER và N42_ENABLE_BATCH_WRITER trên cùng udp_queue"
                    )
            target_queue = receiver.queue if (batch_source == "udp" and receiver is not None) else ingest_queue
            batch_size = _parse_int_env("N42_BATCH_SIZE", 100, min_value=1)
            default_max_buffer = max(batch_size * 10, 1000)
            raw_dlq_path = os.getenv("N42_BATCH_DEAD_LETTER_FALLBACK_PATH")
            dead_letter_fallback_path = (
                raw_dlq_path.strip()
                if raw_dlq_path is not None and raw_dlq_path.strip() != ""
                else DEFAULT_DEAD_LETTER_FALLBACK_PATH
            )
            batch_config = BatchWriterConfig(
                dsn=batch_dsn,
                batch_size=batch_size,
                flush_interval_seconds=_parse_float_env(
                    "N42_BATCH_FLUSH_INTERVAL", 1.0, min_value=0.0, allow_equal=False
                ),
                max_retries=_parse_int_env("N42_BATCH_MAX_RETRIES", 3, min_value=0),
                retry_backoff_seconds=_parse_float_env("N42_BATCH_RETRY_BACKOFF", 0.5, min_value=0.0, allow_equal=True),
                correlation_scope=os.getenv("N42_CORRELATION_SCOPE", "live"),
                max_buffer_size=_parse_int_env("N42_BATCH_MAX_BUFFER_SIZE", default_max_buffer, min_value=batch_size),
                dead_letter_fallback_path=dead_letter_fallback_path,
            )
            batch_writer = BatchInsertWorker(
                queue=target_queue,
                config=batch_config,
                source_timezone=parse_source_timezone(os.getenv("N42_SOURCE_TIMEZONE")),
            )
            await batch_writer.start()
            application.state.batch_writer = batch_writer

        if pipeline:
            pipeline.producer_health = lambda: (
                (not enable_udp or (receiver is not None and receiver.is_running))
                and (not enable_tailer or (file_tailer is not None and file_tailer.is_running))
            )
            pipeline.drop_count = lambda: (
                (receiver.metrics.udp_queue_full_drops if receiver else 0)
                + (receiver.metrics.udp_handoff_drops if receiver else 0)
                + (file_tailer.metrics.dropped_lines if file_tailer else 0)
            )

        yield
    finally:
        for task in retention_tasks:
            task.cancel()
        if retention_tasks:
            await asyncio.gather(*retention_tasks, return_exceptions=True)
        if alert_lease_owner is not None:
            await asyncio.to_thread(
                alert_stream_store.release_stream_lease, retention_dsn, owner_token=alert_lease_owner
            )
        if receiver and receiver.is_running:
            await receiver.stop()
        if file_tailer and file_tailer.is_running:
            await file_tailer.stop()
        if udp_consumer and udp_consumer.is_running:
            await udp_consumer.stop()
        if batch_writer is not None:
            await batch_writer.stop()
        if pipeline:
            await pipeline.stop()
        if device_cache:
            await device_cache.stop()


def create_app(
    *, normalization_store_factory=None, source_inventory=None, device_registry_store_factory=None
) -> FastAPI:
    validate_sse_env_config()
    application = FastAPI(
        title="N42 — Hệ thống phân tích cảnh báo mạng",
        version="0.1.0",
        description="Khung ứng dụng khởi đầu cho dự án N4.2.",
        lifespan=lifespan,
    )
    application.add_exception_handler(RequestValidationError, request_validation_handler)
    application.add_middleware(IngestBodyLimit)
    auth_mode = os.getenv("N42_USER_AUTH_MODE", "prototype")
    if auth_mode not in ("prototype", "local"):
        raise ValueError("N42_USER_AUTH_MODE must be prototype or local")
    auth_origin = os.getenv("N42_USER_AUTH_ORIGIN", "")
    loopback_lab = os.getenv("N42_USER_AUTH_ALLOW_HTTP_LOOPBACK") == "true"
    if auth_mode == "local" and not (
        auth_origin.startswith("https://")
        and not auth_origin.endswith("/")
        or loopback_lab
        and is_http_loopback_origin(auth_origin)
    ):
        raise ValueError("N42_USER_AUTH_ORIGIN must be HTTPS, or explicit HTTP loopback lab origin")
    application.state.user_auth_mode = auth_mode
    application.state.user_auth_origin = auth_origin
    application.middleware("http")(local_auth_middleware)
    application.include_router(user_auth_router, prefix="/api")
    application.include_router(users_router, prefix="/api")
    if normalization_store_factory is not None:
        application.state.normalization_store_factory = normalization_store_factory
    if source_inventory is not None:
        application.state.source_inventory = source_inventory
    if device_registry_store_factory is not None:
        application.state.device_registry_store_factory = device_registry_store_factory
    if os.getenv("N42_ENABLE_DEVICE_REGISTRY_API", "true").lower() not in ("false", "0", "no"):
        application.include_router(devices_router, prefix="/api")
        application.include_router(udp_router, prefix="/api")
    application.include_router(pipeline_health_router, prefix="/api")
    application.state.ingest_rate_limiter = InMemoryRateLimiter(build_rate_limit_config_from_env())
    application.state.ingest_metrics = ingest_metrics
    application.add_middleware(RateLimitHeaderMiddleware)
    application.include_router(health_router, prefix="/api", tags=["Health"])
    application.include_router(ingest_router, prefix="/api")
    if os.getenv("N42_ENABLE_EVENT_STREAM", "false").lower() in ("true", "1", "yes"):
        application.include_router(event_stream_router, prefix="/api")
    application.include_router(events_router, prefix="/api")
    # Raw syslog payloads are more sensitive than normalized events; opt-in for the lab drill-down.
    if os.getenv("N42_ENABLE_RAW_READ_API", "false").lower() in ("true", "1", "yes"):
        application.include_router(event_raws_router, prefix="/api")
    if os.getenv("N42_ENABLE_ALERT_STREAM", "false").lower() in ("true", "1", "yes"):
        application.include_router(alert_stream_router, prefix="/api")
    if os.getenv("N42_ENABLE_ALERT_API", "false").lower() in ("true", "1", "yes"):
        application.include_router(alerts_router, prefix="/api")
    application.include_router(statistics_router, prefix="/api")
    # Lab-only, read-only contract; no new identity or role system in N42-38.
    if os.getenv("N42_ENABLE_RULE_READ_API", "false").lower() in ("true", "1", "yes"):
        application.include_router(rules_router, prefix="/api")
    return application


app = create_app()
