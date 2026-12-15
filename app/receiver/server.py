import asyncio
import logging
import socket
import sys
from typing import Any, Dict, Optional

from app.models.raw_event import RawEvent
from app.receiver.metrics import ReceiverMetrics
from app.receiver.protocol import DEFAULT_MAX_UDP_PAYLOAD_BYTES, SyslogUDPProtocol

logger = logging.getLogger(__name__)

DEFAULT_UDP_HOST = "0.0.0.0"
DEFAULT_UDP_PORT = 5514
DEFAULT_QUEUE_SIZE = 10_000
DEFAULT_SO_RCVBUF = 4 * 1024 * 1024  # 4MB theo NFR-03, TDD v2 Mục 2.1 & tiêu chuẩn DoD N42-13


def expected_min_rcvbuf_readback(requested_bytes: int) -> int:
    """Tính ngưỡng SO_RCVBUF readback tối thiểu kỳ vọng theo hệ điều hành.

    Linux nhân đôi giá trị SO_RCVBUF cho kernel bookkeeping (socket(7)),
    trong khi Windows giữ nguyên giá trị được cấp phát.
    """
    if sys.platform.startswith("linux"):
        return 2 * requested_bytes
    return requested_bytes


def _require_int(value: int, name: str, *, min_value: int, max_value: Optional[int] = None) -> int:
    """Xác thực tham số số nguyên thuần (từ chối bool/float) trong miền hợp lệ."""
    if type(value) is not int:
        raise ValueError(f"{name} phải là số nguyên (không phải {type(value).__name__}), nhận được: {value!r}")
    if value < min_value:
        raise ValueError(f"{name} phải >= {min_value}, nhận được: {value}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name} phải <= {max_value}, nhận được: {value}")
    return value


class SyslogReceiverServer:
    """Quản lý vòng đời máy chủ tiếp nhận Syslog UDP (Module M1 - BE1)."""

    def __init__(
        self,
        host: str = DEFAULT_UDP_HOST,
        port: int = DEFAULT_UDP_PORT,
        queue_size: int = DEFAULT_QUEUE_SIZE,
        queue: Optional[asyncio.Queue[RawEvent]] = None,
        metrics: Optional[ReceiverMetrics] = None,
        so_rcvbuf: int = DEFAULT_SO_RCVBUF,
        max_payload_bytes: int = DEFAULT_MAX_UDP_PAYLOAD_BYTES,
        device_cache=None,
    ) -> None:
        _require_int(port, "port", min_value=0, max_value=65535)
        if queue is None:
            _require_int(queue_size, "queue_size", min_value=1)
        _require_int(so_rcvbuf, "so_rcvbuf", min_value=0)
        _require_int(max_payload_bytes, "max_payload_bytes", min_value=1)

        self.device_cache = device_cache
        self.host = host
        self.port = port
        self.queue_size = queue.maxsize if queue is not None else queue_size
        self.queue: asyncio.Queue[RawEvent] = queue if queue is not None else asyncio.Queue(maxsize=queue_size)
        self.metrics: ReceiverMetrics = metrics or ReceiverMetrics()
        self.so_rcvbuf = so_rcvbuf
        self.max_payload_bytes = max_payload_bytes
        self.transport: Optional[asyncio.DatagramTransport] = None
        self.protocol: Optional[SyslogUDPProtocol] = None
        self._is_running: bool = False

    @property
    def is_running(self) -> bool:
        return self._is_running

    @property
    def bound_port(self) -> int:
        """Trả về port thực tế socket đang bind (hữu ích khi bind port 0)."""
        if self.transport:
            sockname = self.transport.get_extra_info("sockname")
            if sockname and len(sockname) > 1:
                return sockname[1]
        return self.port

    @property
    def rcvbuf_size(self) -> Optional[int]:
        """Trả về kích thước thực tế của socket receive buffer (SO_RCVBUF)."""
        if self.transport:
            sock = self.transport.get_extra_info("socket")
            if sock:
                return sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
        return None

    async def start(self) -> None:
        """Khởi động lắng nghe UDP socket trên cổng cấu hình."""
        if self._is_running:
            logger.warning("SyslogReceiverServer is already running on %s:%d", self.host, self.port)
            return

        loop = asyncio.get_running_loop()
        transport, protocol = await loop.create_datagram_endpoint(
            lambda: SyslogUDPProtocol(
                queue=self.queue,
                metrics=self.metrics,
                max_payload_bytes=self.max_payload_bytes,
                device_cache=self.device_cache,
            ),
            local_addr=(self.host, self.port),
        )

        # Cấu hình SO_RCVBUF tối thiểu 4MB phòng chống tràn đệm tầng nhân hệ điều hành (DoD N42-13)
        sock = transport.get_extra_info("socket")
        if sock and self.so_rcvbuf > 0:
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, self.so_rcvbuf)
            except OSError as err:
                logger.warning("Could not set SO_RCVBUF to %d: %s", self.so_rcvbuf, err)

        self.transport = transport
        self.protocol = protocol
        self._is_running = True

        actual_rcvbuf = self.rcvbuf_size
        if self.so_rcvbuf > 0 and actual_rcvbuf is not None:
            expected_min = expected_min_rcvbuf_readback(self.so_rcvbuf)
            if actual_rcvbuf < expected_min:
                logger.warning(
                    "OS capped SO_RCVBUF: requested=%d, expected_min_readback=%d, actual=%d "
                    "(on Linux check net.core.rmem_max)",
                    self.so_rcvbuf,
                    expected_min,
                    actual_rcvbuf,
                )

        logger.info(
            "Syslog UDP Receiver listening on %s:%d (queue_size=%d, requested_SO_RCVBUF=%d, actual_SO_RCVBUF=%s)",
            self.host,
            self.bound_port,
            self.queue_size,
            self.so_rcvbuf,
            actual_rcvbuf,
        )

    def status_snapshot(self) -> Dict[str, Any]:
        """Trả về ảnh chụp cấu hình socket, độ sâu queue và metrics hiện tại (N42-32)."""
        return {
            "host": self.host,
            "port": self.bound_port,
            "is_running": self._is_running,
            "requested_so_rcvbuf": self.so_rcvbuf,
            "actual_so_rcvbuf": self.rcvbuf_size,
            "max_payload_bytes": self.max_payload_bytes,
            "queue_size": self.queue_size,
            "queue_depth": self.queue.qsize(),
            "metrics": self.metrics.snapshot(),
        }

    async def stop(self) -> None:
        """Dừng lắng nghe UDP socket và giải phóng tài nguyên (Graceful Shutdown)."""
        if not self._is_running:
            return

        if self.transport and not self.transport.is_closing():
            self.transport.close()

        self._is_running = False
        logger.info("Syslog UDP Receiver stopped on %s:%d", self.host, self.port)
