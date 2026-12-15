import asyncio
from dataclasses import dataclass, replace
from datetime import timedelta, timezone, tzinfo
import inspect
import ipaddress
import logging
import re
from typing import Any, Awaitable, Callable, Dict, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.models.alert_event import AlertEvent
from app.models.raw_event import RawEvent
from app.services.cisco_parser import (
    NON_CISCO_SYSLOG_FACILITIES,
    RE_IOS_XR_CARD,
    RE_JUNIPER_MARKER,
    RE_JUNIPER_STRUCTURED_MARKER,
    CiscoNormalizer,
    _parse_tz_token,
)
from app.services.juniper_parser import RE_DAEMON_TAG_BOUNDARY, JuniperNormalizer, _has_non_juniper_marker
from app.services.parser import MAX_PAYLOAD_BYTES, parse_syslog_rfc3164

logger = logging.getLogger(__name__)

EventHandler = Callable[[RawEvent, AlertEvent], Union[None, Awaitable[None]]]

RE_CISCO_MNEMONIC_ANYWHERE = re.compile(r"%(?P<fac>[A-Za-z0-9_-]+)-(?P<vsev>[0-7])-(?P<code>[A-Za-z0-9_-]+)\s*:")
RE_HUAWEI_MARKER = re.compile(r"%%01[A-Za-z0-9_-]+/[0-7]/")
_IANA_FALLBACK_UTC_HOURS: Dict[str, int] = {
    "Asia/Ho_Chi_Minh": 7,
    "Asia/Saigon": 7,
    "Asia/Bangkok": 7,
    "Etc/UTC": 0,
    "Etc/GMT": 0,
}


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


def parse_source_timezone(raw_tz: Optional[str]) -> tzinfo:
    """Chuyển chuỗi cấu hình múi giờ ('UTC', '+07:00', '+07', 'Asia/Ho_Chi_Minh') thành tzinfo."""
    if raw_tz is None or not raw_tz.strip():
        return timezone.utc
    token = raw_tz.strip()
    fixed_tz = _parse_tz_token(token)
    if fixed_tz is not None:
        return fixed_tz
    try:
        return ZoneInfo(token)
    except ZoneInfoNotFoundError as err:
        fallback_hours = _IANA_FALLBACK_UTC_HOURS.get(token)
        if fallback_hours is not None:
            return timezone(timedelta(hours=fallback_hours))
        raise ValueError(f"Múi giờ nguồn không hợp lệ: '{raw_tz}'") from err


def _safe_source_ip(source_ip: str) -> str:
    """Đảm bảo source_ip hợp lệ cho các parser; dùng '0.0.0.0' nếu giá trị không phải IP."""
    try:
        return str(ipaddress.ip_address(source_ip.strip()))
    except (AttributeError, ValueError):
        return "0.0.0.0"


def _sanitize_log_value(value: Any) -> str:
    """Escape CR/LF/control chars để chống log injection khi ghi log receiver."""
    if value is None:
        return "None"
    text = str(value)
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 32 or ord(ch) == 127:
            out.append(f"\\x{ord(ch):02x}")
        else:
            out.append(ch)
    return "".join(out)


def _looks_like_juniper(text: str) -> bool:
    """Nhận diện chữ ký Juniper Junos kể cả khi bản tin lỗi timestamp/header hoặc tag bị đột biến."""
    if RE_HUAWEI_MARKER.search(text):
        return False
    if RE_JUNIPER_MARKER.search(text):
        return True
    if _has_non_juniper_marker(text):
        return False
    return bool(RE_DAEMON_TAG_BOUNDARY.search(text))


def _looks_like_cisco(text: str) -> bool:
    """Nhận diện chữ ký Cisco IOS XR / IOS / Nexus kể cả khi bản tin lỗi timestamp/header."""
    if RE_HUAWEI_MARKER.search(text) or RE_JUNIPER_STRUCTURED_MARKER.search(text):
        return False
    if RE_IOS_XR_CARD.search(text):
        return True
    match = RE_CISCO_MNEMONIC_ANYWHERE.search(text)
    return bool(match and match.group("fac").upper() not in NON_CISCO_SYSLOG_FACILITIES)


def _make_raw_fallback(raw: RawEvent, safe_source_ip: str, safe_text: str, parse_error: str) -> AlertEvent:
    """Tạo AlertEvent fallback an toàn cho đầu nối queue khi payload bị cắt hoặc lỗi encoding."""
    return AlertEvent(
        received_at=raw.received_at,
        event_timestamp=raw.received_at,
        timestamp_inferred=True,
        source_ip=safe_source_ip,
        hostname=safe_source_ip,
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


def normalize_raw_event(raw: RawEvent, *, source_timezone: Optional[tzinfo] = None) -> AlertEvent:
    """Chuyển RawEvent từ queue qua bộ chuẩn hóa phù hợp (Cisco -> Juniper -> RFC3164).

    Định tuyến cả bản tin mang chữ ký Cisco/Juniper bị lỗi timestamp/header vào đúng
    normalizer của hãng để không bị parse_syslog_rfc3164 gán nhầm facility=1, severity=6.
    """
    tz = source_timezone or timezone.utc
    safe_ip = _safe_source_ip(raw.source_ip)
    safe_raw = raw if safe_ip == raw.source_ip else replace(raw, source_ip=safe_ip)

    if safe_raw.payload_truncated:
        safe_text = safe_raw.payload[:MAX_PAYLOAD_BYTES].decode("utf-8", errors="replace")
        return _make_raw_fallback(safe_raw, safe_ip, safe_text, "payload_truncated")

    cisco = CiscoNormalizer(source_timezone=tz)
    juniper = JuniperNormalizer(source_timezone=tz)

    if cisco.can_parse(safe_raw):
        return cisco.parse(safe_raw)

    if juniper.can_parse(safe_raw):
        return juniper.parse(safe_raw)

    try:
        text = safe_raw.payload.decode("utf-8")
    except UnicodeDecodeError:
        safe_text = safe_raw.payload[:MAX_PAYLOAD_BYTES].decode("utf-8", errors="replace")
        return _make_raw_fallback(safe_raw, safe_ip, safe_text, "invalid_encoding")

    if _looks_like_cisco(text):
        return cisco.parse(safe_raw)

    if _looks_like_juniper(text):
        return juniper.parse(safe_raw)

    return parse_syslog_rfc3164(text, safe_ip, received_at=safe_raw.received_at, source_timezone=tz)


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
        source_timezone: Optional[tzinfo] = None,
    ) -> None:
        self.queue = queue
        self.handler = handler
        self.metrics = metrics or ConsumerMetrics()
        self.source_timezone = source_timezone or timezone.utc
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
                event = normalize_raw_event(raw, source_timezone=self.source_timezone)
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
            _sanitize_log_value(event.source_ip),
            _sanitize_log_value(event.hostname),
            _sanitize_log_value(event.vendor),
            _sanitize_log_value(getattr(event, "interface", None)),
            _sanitize_log_value(getattr(event, "state", None)),
            event.parse_status,
            _sanitize_log_value(event.parse_error),
            event.received_at.isoformat(),
            event.event_timestamp.isoformat(),
            raw.payload_truncated,
            raw.original_payload_size,
            _sanitize_log_value(event.raw_payload),
        )
