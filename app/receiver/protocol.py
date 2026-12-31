import asyncio
from datetime import datetime, timezone
import ipaddress
import logging
from typing import Callable, Optional

from app.models.raw_event import RawEvent
from app.receiver.metrics import ReceiverMetrics

logger = logging.getLogger(__name__)

# Ngưỡng biên B cho một datagram Syslog UDP theo UC-03 (E2) & TC-ING-004/005 (N42-32)
DEFAULT_MAX_UDP_PAYLOAD_BYTES = 8192
FALLBACK_SOURCE_IP = "0.0.0.0"


def _extract_source_ip(addr: Optional[tuple[str, int]]) -> str:
    """Trích xuất và xác thực IP nguồn từ peer address; fallback '0.0.0.0' nếu thiếu/không hợp lệ."""
    if addr and len(addr) >= 1 and isinstance(addr[0], str):
        candidate = addr[0].strip()
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            logger.warning("Invalid UDP peer address %r; using fallback %s", addr[0], FALLBACK_SOURCE_IP)
            return FALLBACK_SOURCE_IP
    logger.warning("Missing UDP peer address %r; using fallback %s", addr, FALLBACK_SOURCE_IP)
    return FALLBACK_SOURCE_IP


class SyslogUDPProtocol(asyncio.DatagramProtocol):
    """Giao thức xử lý Syslog UDP Socket (Module M1 - BE1).

    Tuân thủ tuyệt đối nguyên tắc non-blocking: không parse nghiệp vụ,
    chỉ kiểm tra biên kích thước, đóng gói RawEvent và chuyển tiếp vào bounded queue cho BE2.
    """

    def __init__(
        self,
        queue: asyncio.Queue[RawEvent],
        metrics: Optional[ReceiverMetrics] = None,
        max_payload_bytes: int = DEFAULT_MAX_UDP_PAYLOAD_BYTES,
        device_cache=None,
        enqueue_callback: Optional[Callable[[RawEvent, int], None]] = None,
    ) -> None:
        if type(max_payload_bytes) is not int or max_payload_bytes <= 0:
            raise ValueError(f"max_payload_bytes phải là số nguyên lớn hơn 0, nhận được: {max_payload_bytes!r}")
        self.queue = queue
        self.metrics = metrics or ReceiverMetrics()
        self.max_payload_bytes = max_payload_bytes
        self.device_cache = device_cache
        self._enqueue_callback = enqueue_callback
        self.transport: Optional[asyncio.DatagramTransport] = None

    def enqueue_event(self, event: RawEvent, *, epoch: Optional[int] = None) -> None:
        """Đẩy RawEvent vào bounded queue theo cơ chế non-blocking và cập nhật metrics."""
        try:
            self.queue.put_nowait(event)
            self.metrics.record_enqueued(epoch)
        except asyncio.QueueFull:
            self.metrics.record_queue_full_drop(epoch)
            logger.warning(
                "Syslog UDP queue is full (%d items); dropped packet from %s",
                self.queue.maxsize,
                event.source_ip,
            )

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:  # type: ignore[override]
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        epoch: Optional[int] = None
        try:
            epoch = self.metrics.begin_datagram()

            # TC-ING-002: Kiểm tra biên dưới 0-byte (BVA-01)
            # Datagram rỗng bị drop, không crash, không đẩy vào queue
            if not data:
                self.metrics.record_empty_drop(epoch)
                return

            source_ip = _extract_source_ip(addr)
            if self.device_cache is not None:
                before_disabled = getattr(self.device_cache, "rejected_disabled_device", None)
                if not self.device_cache.authorize_udp(source_ip):
                    if before_disabled is not None:
                        is_disabled = getattr(self.device_cache, "rejected_disabled_device", 0) > before_disabled
                    else:
                        snapshot = getattr(self.device_cache, "snapshot", None)
                        disabled_ips = getattr(snapshot, "disabled_or_non_udp_ips", ()) if snapshot is not None else ()
                        is_disabled = source_ip in disabled_ips
                    if is_disabled:
                        self.metrics.record_rejected_disabled_device(epoch)
                    else:
                        self.metrics.record_rejected_unregistered_ip(epoch)
                    return
            received_at = datetime.now(timezone.utc)

            # TC-ING-004/005 & UC-03 (E2): Giữ trọn gói <= B; gói > B cắt về đúng B
            # kèm payload_truncated=True và original_payload_size để tầng sau không parse nhầm.
            original_size = len(data)
            if original_size > self.max_payload_bytes:
                payload = data[: self.max_payload_bytes]
                payload_truncated = True
                original_payload_size: Optional[int] = original_size
                self.metrics.record_truncated(epoch)
                logger.warning(
                    "Truncated oversized UDP payload from %s: original_bytes=%d, max_bytes=%d",
                    source_ip,
                    original_size,
                    self.max_payload_bytes,
                )
            else:
                payload = data
                payload_truncated = False
                original_payload_size = None

            event = RawEvent(
                payload=payload,
                source_ip=source_ip,
                received_at=received_at,
                channel="udp",
                payload_truncated=payload_truncated,
                original_payload_size=original_payload_size,
            )

            # Đẩy vào queue không nghẽn (non-blocking)
            if self._enqueue_callback is not None:
                self._enqueue_callback(event, epoch)
            else:
                self.enqueue_event(event, epoch=epoch)
        except Exception as exc:
            self.metrics.record_error(epoch)
            logger.error("Unexpected error in datagram_received: %s", exc, exc_info=True)

    def error_received(self, exc: Exception) -> None:
        self.metrics.record_socket_error()
        logger.error("UDP socket error received: %s", exc)

    def connection_lost(self, exc: Optional[Exception]) -> None:
        if exc:
            self.metrics.record_socket_error()
            logger.error("UDP connection lost with error: %s", exc)
