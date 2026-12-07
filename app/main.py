from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
from typing import Literal, Optional, cast

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.ingest import ingest_queue, router as ingest_router
from app.receiver.consumer import RawEventQueueConsumer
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
from app.services.rule_config_loader import load_rule_configuration

logger = logging.getLogger(__name__)

RULES_PATH = Path(__file__).resolve().parent / "services" / "rules.yaml"


def _parse_positive_int_env(name: str, default: int) -> int:
    """Đọc cấu hình số nguyên dương từ biến môi trường."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as err:
        raise ValueError(f"{name} không hợp lệ: '{raw}'") from err
    if value <= 0:
        raise ValueError(f"{name} phải lớn hơn 0, nhận được: {value}")
    return value


@asynccontextmanager
async def lifespan(application: FastAPI):
    # Khởi tạo cấu hình tập luật
    application.state.rule_configuration = load_rule_configuration(RULES_PATH)

    # Tích hợp Syslog UDP Receiver vào vòng đời ứng dụng (DoD N42-13, N42-32)
    receiver: Optional[SyslogReceiverServer] = None
    udp_consumer: Optional[RawEventQueueConsumer] = None
    enable_udp = os.getenv("N42_ENABLE_UDP_RECEIVER", "true").lower() in ("true", "1", "yes")
    enable_udp_consumer = os.getenv("N42_ENABLE_UDP_CONSUMER", "false").lower() in ("true", "1", "yes")

    if enable_udp:
        udp_host = os.getenv("N42_UDP_HOST", DEFAULT_UDP_HOST)
        udp_port = int(os.getenv("N42_UDP_PORT", str(DEFAULT_UDP_PORT)))
        udp_so_rcvbuf = _parse_positive_int_env("N42_UDP_SO_RCVBUF", DEFAULT_SO_RCVBUF)
        udp_queue_size = _parse_positive_int_env("N42_UDP_QUEUE_SIZE", DEFAULT_QUEUE_SIZE)
        udp_max_payload_bytes = _parse_positive_int_env("N42_UDP_MAX_PAYLOAD_BYTES", DEFAULT_MAX_UDP_PAYLOAD_BYTES)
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
            udp_consumer = RawEventQueueConsumer(queue=receiver.queue)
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


app = FastAPI(
    title="N42 — Hệ thống phân tích cảnh báo mạng",
    version="0.1.0",
    description="Khung ứng dụng khởi đầu cho dự án N4.2.",
    lifespan=lifespan,
)

app.include_router(health_router, prefix="/api", tags=["Health"])
app.include_router(ingest_router, prefix="/api")
