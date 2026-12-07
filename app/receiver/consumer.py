import asyncio
from dataclasses import dataclass
import inspect
import logging
from typing import Awaitable, Callable, Dict, Optional, Union

from app.models.alert_event import AlertEvent
from app.models.raw_event import RawEvent
from app.services.cisco_parser import CiscoNormalizer
from app.services.juniper_parser import JuniperNormalizer
from app.services.parser import MAX_PAYLOAD_BYTES, parse_syslog_rfc3164

logger = logging.getLogger(__name__)

EventHandler = Callable[[RawEvent, AlertEvent], Union[None, Awaitable[None]]]

_CISCO_NORMALIZER = CiscoNormalizer()
_JUNIPER_NORMALIZER = JuniperNormalizer()


@dataclass
class ConsumerMetrics:
    """Bộ đếm cho đầu nối rút sự kiện từ queue (Module M1 -> M2)."""

    consumed_total: int = 0
    parsed_total: int = 0
    fallback_total: int = 0
    handler_errors: int = 0

    def snapshot(self) -> Dict[str, int]:
        """Trả về bản sao bộ đếm hiện tại."""
        return {
            "consumed_total": self.consumed_total,
            "parsed_total": self.parsed_total,
            "fallback_total": self.fallback_total,
            "handler_errors": self.handler_errors,
        }


def _make_raw_fallback(raw: RawEvent, safe_text: str, parse_error: str) -> AlertEvent:
    """Tạo AlertEvent fallback an toàn cho đầu nối queue khi payload bị cắt hoặc lỗi encoding."""
    return AlertEvent(
        received_at=raw.received_at,
        event_timestamp=raw.received_at,
        timestamp_inferred=True,
        source_ip=raw.source_ip,
        hostname=raw.source_ip,
        facility=None,
        severity=None,
        vendor="unknown",
        program=None,
        mnemonic=None,
        category="unknown",
        message=safe_text,
        raw_payload=safe_text,
        parse_status="fallback",
        parse_error=parse_error,
    )


def normalize_raw_event(raw: RawEvent) -> AlertEvent:
    """Chuyển RawEvent từ queue qua bộ chuẩn hóa phù hợp (Cisco -> Juniper -> RFC3164)."""
    if raw.payload_truncated:
        safe_text = raw.payload[:MAX_PAYLOAD_BYTES].decode("utf-8", errors="replace")
        return _make_raw_fallback(raw, safe_text, "payload_truncated")

    if _CISCO_NORMALIZER.can_parse(raw):
        return _CISCO_NORMALIZER.parse(raw)

    if _JUNIPER_NORMALIZER.can_parse(raw):
        return _JUNIPER_NORMALIZER.parse(raw)

    try:
        text = raw.payload.decode("utf-8")
    except UnicodeDecodeError:
        safe_text = raw.payload[:MAX_PAYLOAD_BYTES].decode("utf-8", errors="replace")
        return _make_raw_fallback(raw, safe_text, "invalid_encoding")

    return parse_syslog_rfc3164(text, raw.source_ip, received_at=raw.received_at)


class RawEventQueueConsumer:
    """Đầu nối nền rút RawEvent khỏi queue để chuẩn hóa/ghi log hoặc chuyển tiếp worker (M1 -> M2).

    Giữ đúng ranh giới với N42-31 (BE2): không thực hiện ghi DB tại đây; chỉ chuẩn hóa
    và gọi handler tùy chọn (mặc định log có cấu trúc phục vụ kiểm chứng lab/N42-72).
    """

    def __init__(
        self,
        queue: asyncio.Queue[RawEvent],
        handler: Optional[EventHandler] = None,
        metrics: Optional[ConsumerMetrics] = None,
    ) -> None:
        self.queue = queue
        self.handler = handler
        self.metrics = metrics or ConsumerMetrics()
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        """Khởi động task nền tiêu thụ queue."""
        if self.is_running:
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self, drain_timeout: float = 1.0) -> None:
        """Dừng consumer an toàn, cố gắng xử lý nốt phần còn lại trong queue trước khi thoát."""
        if not self._task:
            return
        self._stop_event.set()
        try:
            await asyncio.wait_for(self._task, timeout=drain_timeout)
        except asyncio.TimeoutError:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def _run_loop(self) -> None:
        while not (self._stop_event.is_set() and self.queue.empty()):
            try:
                raw = await asyncio.wait_for(self.queue.get(), timeout=0.05)
            except asyncio.TimeoutError:
                continue

            try:
                event = normalize_raw_event(raw)
                self.metrics.consumed_total += 1
                if event.parse_status == "fallback":
                    self.metrics.fallback_total += 1
                else:
                    self.metrics.parsed_total += 1

                if self.handler is not None:
                    result = self.handler(raw, event)
                    if inspect.isawaitable(result):
                        await result
                else:
                    self._log_event(raw, event)
            except Exception as exc:
                self.metrics.handler_errors += 1
                logger.error("UDP queue consumer failed: %s", exc, exc_info=True)
            finally:
                self.queue.task_done()

    @staticmethod
    def _log_event(raw: RawEvent, event: AlertEvent) -> None:
        logger.info(
            "UDP event consumed: channel=%s source_ip=%s hostname=%s vendor=%s "
            "interface=%s state=%s parse_status=%s parse_error=%s "
            "received_at=%s event_timestamp=%s payload_truncated=%s original_size=%s raw=%s",
            raw.channel,
            event.source_ip,
            event.hostname,
            event.vendor,
            getattr(event, "interface", None),
            getattr(event, "state", None),
            event.parse_status,
            event.parse_error,
            event.received_at.isoformat(),
            event.event_timestamp.isoformat(),
            raw.payload_truncated,
            raw.original_payload_size,
            event.raw_payload,
        )
