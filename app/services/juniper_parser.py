"""Module Juniper Parser: Giải mã và chuẩn hóa cảnh báo trạng thái cổng Juniper vMX và vJunos.

Căn cứ:
- Jira N42-68 & Confluence 7602179 (mẫu mentor Juniper vMX/vJunos)
- Jira N42-26 (quy tắc ưu tiên PRI và giữ riêng vendor_severity)
- docs/N42-68_DESIGN.md
- n42-ai-kit/docs/INTERFACES.md
"""

from __future__ import annotations

import ipaddress
import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Optional

from app.models.alert_event import (
    JuniperAlertEvent,
    NormalizedSeverityType,
    PortStateType,
    SeveritySourceType,
    TimestampOriginType,
)
from app.models.raw_event import RawEvent

JUNIPER_PARSER_VERSION = "0.1.0-n42-68"
JUNIPER_SEVERITY_MAP_VERSION = "0.9-n42-68"

# Giới hạn dung lượng tối đa cho một bản tin Juniper Syslog (UTF-8 bytes)
MAX_JUNIPER_PAYLOAD_BYTES = 2048

MONTH_MAP: dict[str, int] = {
    "Jan": 1,
    "Feb": 2,
    "Mar": 3,
    "Apr": 4,
    "May": 5,
    "Jun": 6,
    "Jul": 7,
    "Aug": 8,
    "Sep": 9,
    "Oct": 10,
    "Nov": 11,
    "Dec": 12,
}

# Ánh xạ mức 0..7 về thang chuẩn 5 mức + UNKNOWN (đồng bộ D-01, N42-23, N42-26)
SEVERITY_NUMBER_TO_NORMALIZED: dict[int, NormalizedSeverityType] = {
    0: "CRITICAL",
    1: "CRITICAL",
    2: "CRITICAL",
    3: "MAJOR",
    4: "WARNING",
    5: "INFO",
    6: "INFO",
    7: "DEBUG",
}

RE_PRI_PREFIX = re.compile(r"^<(?P<pri_str>[^>]*)>(?P<rest>.*)$", re.DOTALL)
RE_VALID_PRI = re.compile(r"^(?:0|[1-9][0-9]{0,2})$")

# Chặn nhận nhầm định dạng của các hãng khác (Cisco IOS XR/IOS/Nexus, Huawei VRP, Linux...)
RE_NON_JUNIPER_MARKER = re.compile(
    r"(?:(?:^|\s)(?:LC|RP|SP|RSP|DRP)/[0-9]+/[A-Za-z0-9]+/CPU[0-9]+:"
    r"|(?:^|\s)%%01[A-Za-z0-9_-]+/[0-7]/"
    r"|(?:^|\s)%(?:PKT_INFRA-)?(?:LINK|LINEPROTO|ETHPORT|IP|OSPF|BGP|SYS)-[0-7]-)",
    re.IGNORECASE,
)
RE_DAEMON_TAG_BOUNDARY = re.compile(r"%DAEMON-[0-7]-[A-Za-z0-9_.-]+[ \t]*:")

# Cho phép tối đa 1 xuống dòng logic giữa process[pid]: và %DAEMON-... (Confluence 7602179)
RE_LOGICAL_WRAP = re.compile(
    r"^(?P<head>[^\r\n]+:)[ \t]*\r?\n[ \t]*(?P<body>%DAEMON-[0-7]-[A-Za-z0-9_.-]+[ \t]*:[^\r\n]*)$",
    re.DOTALL,
)

# Nhận diện chuỗi bắt đầu giống ngày tháng để phân biệt invalid_timestamp với unsupported_format
RE_STARTS_WITH_MONTH_DAY = re.compile(r"^(?P<month>[A-Za-z]{3})\s+[0-9]{1,2}\b")
RE_STARTS_WITH_ISO_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T")

# Thời gian dạng Syslog: hỗ trợ năm đứng sau giờ (Juniper: Mmm d HH:MM:SS.fff YYYY [TZ]) hoặc trước giờ
RE_SYSLOG_TS = re.compile(
    r"^(?P<month>[A-Za-z]{3})\s+(?P<day>[0-9]{1,2})\s+"
    r"(?:(?P<year_pre>[0-9]{4})\s+)?"
    r"(?P<hour>[0-9]{2}):(?P<min>[0-9]{2}):(?P<sec>[0-9]{2})"
    r"(?:\.(?P<frac>[0-9]{1,6}))?"
    r"(?=\s|:|$)"
    r"(?:\s+(?P<year_post>[0-9]{4})(?=\s|:|$))?"
    r"(?:\s+(?P<tz>[+-][0-9]{2}(?::?[0-9]{2})?|UTC|GMT|Z)(?=\s|:|$))?"
    r"(?:(?:[ \t]+(?::[ \t]*)?|:[ \t]*)(?P<rest>.*)|$)$",
    re.DOTALL,
)

# Thời gian ISO-8601
RE_ISO_TS = re.compile(
    r"^(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})T"
    r"(?P<hour>[0-9]{2}):(?P<min>[0-9]{2}):(?P<sec>[0-9]{2})"
    r"(?:\.(?P<frac>[0-9]{1,6}))?"
    r"(?P<tz>Z|[+-][0-9]{2}(?::?[0-9]{2})?)?"
    r"\s+(?P<rest>.*)$",
    re.DOTALL,
)

# Tách hostname + process[pid]: + body Juniper sau dấu thời gian
RE_JUNIPER_HOST_PROC = re.compile(
    r"^(?P<host>[A-Za-z0-9_.-]+)\s+(?P<proc>[A-Za-z0-9_.-]+)(?:\[(?P<pid>[0-9]+)\])?:\s*(?P<body>%.*)$",
    re.DOTALL,
)

# Thân thông báo Juniper DAEMON: %DAEMON-<sev>-<MNEMONIC>: <msg>
RE_JUNIPER_DAEMON_BODY = re.compile(
    r"^%(?P<mnemonic>DAEMON-(?P<vsev>[0-7])-(?P<code>[A-Za-z0-9_.-]+))\s*:\s?(?P<msg>.*)$",
    re.DOTALL,
)

# Bóc từng cặp khóa-giá trị trong thân cảnh báo cổng Juniper (kể cả giá trị lặp sai cú pháp/chứa khoảng trắng)
RE_KV_FIELD = re.compile(
    r"^(?P<key>ifIndex|ifAdminStatus|ifOperStatus|ifName)(?:$|\s+(?P<val>.*)|(?P<bad>[^\w\s].*))$",
    re.DOTALL,
)
RE_IFACE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?:[./:_-][A-Za-z0-9]+)*$")


def _has_non_juniper_marker(work_raw: str) -> bool:
    """Chỉ quét marker hãng khác ở phần header/tag (tránh quét nhầm mô tả ifAlias sau %DAEMON-...:)."""
    daemon_tag = RE_DAEMON_TAG_BOUNDARY.search(work_raw)
    scan_prefix = work_raw[: daemon_tag.end()] if daemon_tag else work_raw
    return bool(RE_NON_JUNIPER_MARKER.search(scan_prefix))


LINK_STATUS_MNEMONICS: dict[str, PortStateType] = {
    "SNMP_TRAP_LINK_DOWN": "DOWN",
    "SNMP_TRAP_LINK_UP": "UP",
}


def map_juniper_severity(
    pri_severity: Optional[int],
    vendor_severity: Optional[int],
) -> tuple[NormalizedSeverityType, bool, SeveritySourceType]:
    """Ánh xạ mức độ nghiêm trọng từ PRI và mã hãng theo quy tắc N42-26 & N42-23.

    - Có PRI hợp lệ: ưu tiên dùng mức từ PRI (kể cả khi xung đột mức hãng), giữ mức hãng riêng.
    - Không có PRI: dùng mức từ mã hãng Juniper (%DAEMON-<N>-...).
    """
    conflict = pri_severity is not None and vendor_severity is not None and pri_severity != vendor_severity
    if pri_severity is not None:
        return SEVERITY_NUMBER_TO_NORMALIZED.get(pri_severity, "UNKNOWN"), conflict, "PRI"
    if vendor_severity is not None:
        return SEVERITY_NUMBER_TO_NORMALIZED.get(vendor_severity, "UNKNOWN"), conflict, "VENDOR"
    return "UNKNOWN", conflict, "UNKNOWN"


def _parse_tz_token(tz_str: str) -> Optional[timezone]:
    """Chuyển chuỗi múi giờ (+07, +0700, +07:00, -05:00, UTC, GMT, Z) thành timezone cố định."""
    if tz_str in ("Z", "UTC", "GMT"):
        return timezone.utc
    m = re.fullmatch(r"([+-])(\d{2})(?::?(\d{2}))?", tz_str)
    if not m:
        return None
    sign = 1 if m.group(1) == "+" else -1
    hours = int(m.group(2))
    minutes = int(m.group(3) or "0")
    if hours > 23 or minutes > 59:
        return None
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def _frac_to_microseconds(frac: Optional[str]) -> int:
    if not frac:
        return 0
    return int(frac.ljust(6, "0"))


def _build_utc_datetime(
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
    second: int,
    microsecond: int,
    tz: tzinfo,
) -> Optional[datetime]:
    """Khởi tạo datetime và quy đổi UTC an toàn; trả None khi sai ngày giờ hoặc tràn miền UTC."""
    try:
        dt = datetime(year, month, day, hour, minute, second, microsecond, tzinfo=tz)
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _infer_year_timestamp(
    month_num: int,
    day: int,
    hour: int,
    minute: int,
    second: int,
    microsecond: int,
    tz: tzinfo,
    received_at: datetime,
) -> Optional[datetime]:
    """Suy diễn năm gần received_at nhất trong múi giờ nguồn và quy về UTC."""
    try:
        rec_in_tz = received_at.astimezone(tz)
    except (ValueError, OverflowError):
        return None
    candidates: list[tuple[timedelta, datetime]] = []
    for y in (rec_in_tz.year - 1, rec_in_tz.year, rec_in_tz.year + 1):
        cand_utc = _build_utc_datetime(y, month_num, day, hour, minute, second, microsecond, tz)
        if cand_utc is None:
            continue
        candidates.append((abs(cand_utc - received_at), cand_utc))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][1]


def _parse_juniper_timestamp(
    ts_text: str,
    received_at: datetime,
    source_timezone: tzinfo,
) -> Optional[tuple[datetime, bool, TimestampOriginType, str]]:
    """Phân tích timestamp Juniper Syslog hoặc ISO-8601; trả (utc_dt, inferred, origin, remaining_text)."""
    iso_match = RE_ISO_TS.match(ts_text)
    if iso_match:
        year = int(iso_match.group("year"))
        month = int(iso_match.group("month"))
        day = int(iso_match.group("day"))
        hour = int(iso_match.group("hour"))
        minute = int(iso_match.group("min"))
        second = int(iso_match.group("sec"))
        microsecond = _frac_to_microseconds(iso_match.group("frac"))
        tz_str = iso_match.group("tz")
        if tz_str is not None:
            parsed_tz = _parse_tz_token(tz_str)
            if parsed_tz is None:
                return None
            tz: tzinfo = parsed_tz
            inferred = False
            origin: TimestampOriginType = "PARSED"
        else:
            tz = source_timezone
            inferred = True
            origin = "INFERRED"
        utc_dt = _build_utc_datetime(year, month, day, hour, minute, second, microsecond, tz)
        if utc_dt is None:
            return None
        return utc_dt, inferred, origin, iso_match.group("rest")

    sys_match = RE_SYSLOG_TS.match(ts_text)
    if not sys_match:
        return None

    month_num = MONTH_MAP.get(sys_match.group("month"))
    if month_num is None:
        return None

    day = int(sys_match.group("day"))
    hour = int(sys_match.group("hour"))
    minute = int(sys_match.group("min"))
    second = int(sys_match.group("sec"))
    if hour > 23 or minute > 59 or second > 59:
        return None

    microsecond = _frac_to_microseconds(sys_match.group("frac"))
    year_pre = sys_match.group("year_pre")
    year_post = sys_match.group("year_post")
    if year_pre is not None and year_post is not None:
        return None
    year_str = year_pre or year_post
    tz_str = sys_match.group("tz")

    if tz_str is not None:
        parsed_tz = _parse_tz_token(tz_str)
        if parsed_tz is None:
            return None
        tz = parsed_tz
        tz_missing = False
    else:
        tz = source_timezone
        tz_missing = True

    rest = sys_match.group("rest") or ""
    if year_str is not None:
        utc_dt = _build_utc_datetime(int(year_str), month_num, day, hour, minute, second, microsecond, tz)
        if utc_dt is None:
            return None
        inferred = tz_missing
        origin = "INFERRED" if inferred else "PARSED"
        return utc_dt, inferred, origin, rest

    utc_dt_inferred = _infer_year_timestamp(month_num, day, hour, minute, second, microsecond, tz, received_at)
    if utc_dt_inferred is None:
        return None
    return utc_dt_inferred, True, "INFERRED", rest


def _normalize_control_chars(raw: str) -> Optional[str]:
    """Chuẩn hóa newline cuối bản tin và kiểm tra ký tự điều khiển / xuống dòng bất hợp lệ."""
    if raw.endswith("\r\n"):
        work_raw = raw[:-2]
    elif raw.endswith("\n"):
        work_raw = raw[:-1]
    else:
        work_raw = raw

    if "\x00" in work_raw:
        return None

    if "\r" in work_raw or "\n" in work_raw:
        wrap_match = RE_LOGICAL_WRAP.match(work_raw)
        if not wrap_match:
            return None
        work_raw = f"{wrap_match.group('head')} {wrap_match.group('body')}"

    for ch in work_raw:
        if ord(ch) < 32 or ord(ch) == 127:
            return None

    return work_raw


def _extract_optional_pri(work_raw: str) -> tuple[Optional[int], Optional[int], str, Optional[str]]:
    """Tách tiền tố <PRI> tùy chọn; trả (facility, pri_severity, remainder, error_code)."""
    if not work_raw.startswith("<"):
        return None, None, work_raw, None

    pri_match = RE_PRI_PREFIX.match(work_raw)
    if not pri_match:
        return None, None, work_raw, "invalid_pri"

    pri_str = pri_match.group("pri_str")
    if not RE_VALID_PRI.match(pri_str):
        return None, None, work_raw, "invalid_pri"

    pri_val = int(pri_str)
    if pri_val > 191:
        return None, None, work_raw, "invalid_pri"

    return pri_val // 8, pri_val % 8, pri_match.group("rest"), None


def _normalize_admin_status(val: str) -> Optional[str]:
    """Chuẩn hóa ifAdminStatus về dạng đọc thống nhất (UP, DOWN, TESTING...), giữ riêng khỏi state."""
    cleaned = val.strip().lower()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return None
    if cleaned in ("up(1)", "up"):
        return "UP"
    if cleaned in ("down(2)", "down"):
        return "DOWN"
    if cleaned in ("testing(3)", "testing"):
        return "TESTING"
    return val.strip().upper()


def _normalize_oper_status(val: str) -> Optional[PortStateType]:
    """Chuẩn hóa ifOperStatus sang trạng thái vận hành UP hoặc DOWN."""
    cleaned = val.strip().lower()
    if cleaned in ("up(1)", "up"):
        return "UP"
    if cleaned in ("down(2)", "down"):
        return "DOWN"
    return None


def _extract_juniper_link_fields(
    code: str,
    msg: str,
) -> tuple[
    str,
    Optional[str],
    Optional[PortStateType],
    Optional[str],
    Optional[int],
    str,
    Optional[str],
]:
    """Trích xuất (category, interface, state, if_admin_status, if_index, parse_status, parse_error)."""
    if code not in LINK_STATUS_MNEMONICS:
        return "unknown", None, None, None, None, "parsed", None

    expected_state = LINK_STATUS_MNEMONICS[code]
    if_indices: list[Optional[int]] = []
    admin_statuses: list[Optional[str]] = []
    oper_states: list[Optional[PortStateType]] = []
    ifaces: list[Optional[str]] = []

    for token in msg.split(","):
        part = token.strip()
        if not part:
            continue
        kv_match = RE_KV_FIELD.match(part)
        if not kv_match:
            continue
        key = kv_match.group("key")
        val = "" if kv_match.group("bad") is not None else (kv_match.group("val") or "").strip()

        if key == "ifIndex":
            if_indices.append(int(val) if (val.isascii() and val.isdecimal()) else None)
        elif key == "ifAdminStatus":
            admin_statuses.append(_normalize_admin_status(val))
        elif key == "ifOperStatus":
            oper_states.append(_normalize_oper_status(val))
        elif key == "ifName":
            ifaces.append(val if (val and RE_IFACE_NAME.match(val)) else None)

    if_index = if_indices[0] if len(if_indices) == 1 else None
    if_admin_status = admin_statuses[0] if len(admin_statuses) == 1 else None
    iface = ifaces[0] if len(ifaces) == 1 else None
    oper_state: Optional[PortStateType] = oper_states[0] if len(oper_states) == 1 else None

    # Thiếu ifName hoặc thiếu/không hợp lệ ifOperStatus -> không sinh khóa rỗng cho Link Flap
    if iface is None or oper_state is None:
        return (
            "link_status",
            None,
            None,
            if_admin_status,
            if_index,
            "partial",
            "missing_interface_or_state",
        )

    # Mâu thuẫn giữa mnemonic và ifOperStatus -> không âm thầm chọn phía thuận tiện
    if oper_state != expected_state:
        return (
            "link_status",
            iface,
            None,
            if_admin_status,
            if_index,
            "partial",
            "state_mnemonic_mismatch",
        )

    return "link_status", iface, oper_state, if_admin_status, if_index, "parsed", None


def _make_juniper_fallback(
    raw: str,
    source_ip: str,
    received_at: datetime,
    parse_error: str,
) -> JuniperAlertEvent:
    """Tạo bản ghi chẩn đoán fallback an toàn, không giữ giá trị suy từ PRI và giữ nguyên raw_payload."""
    return JuniperAlertEvent(
        received_at=received_at,
        event_timestamp=received_at,
        timestamp_inferred=True,
        timestamp_origin="RECEIVED_FALLBACK",
        source_ip=source_ip,
        hostname=source_ip,
        facility=None,
        severity=None,
        vendor_severity=None,
        normalized_severity="UNKNOWN",
        severity_conflict=False,
        severity_source="UNKNOWN",
        vendor="unknown",
        program=None,
        mnemonic=None,
        category="unknown",
        interface=None,
        state=None,
        if_admin_status=None,
        if_index=None,
        message=raw,
        raw_payload=raw,
        parse_status="fallback",
        parse_error=parse_error,
    )


def parse_juniper_syslog(
    raw: str,
    source_ip: str = "127.0.0.1",
    *,
    received_at: Optional[datetime] = None,
    source_timezone: Optional[tzinfo] = None,
) -> JuniperAlertEvent:
    """Giải mã và chuẩn hóa bản tin Syslog trạng thái cổng Juniper vMX/vJunos thành JuniperAlertEvent.

    Tham số:
        raw: Chuỗi bản tin syslog thô.
        source_ip: Địa chỉ IP nguồn gửi gói tin (IPv4/IPv6).
        received_at: Thời điểm hệ thống tiếp nhận (timezone-aware; mặc định UTC now).
        source_timezone: Múi giờ cấu hình nguồn khi log thiếu offset (mặc định UTC).
    """
    if not isinstance(raw, str):
        raise TypeError(f"raw must be str, got {type(raw).__name__}")

    try:
        source_ip = str(ipaddress.ip_address(source_ip.strip()))
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Invalid source_ip: {source_ip}") from exc

    if received_at is None:
        received_at = datetime.now(timezone.utc)
    else:
        if not isinstance(received_at, datetime):
            raise TypeError("received_at must be a datetime object")
        if received_at.tzinfo is None or received_at.tzinfo.utcoffset(received_at) is None:
            raise ValueError("received_at must be timezone-aware")
        try:
            received_at = received_at.astimezone(timezone.utc)
        except OverflowError as exc:
            raise ValueError("received_at overflows UTC datetime range") from exc

    if source_timezone is None:
        source_timezone = timezone.utc
    elif not isinstance(source_timezone, tzinfo):
        raise TypeError("source_timezone must be a tzinfo object")

    if len(raw) == 0:
        return _make_juniper_fallback(raw, source_ip, received_at, "empty_input")

    try:
        payload_size = len(raw.encode("utf-8"))
    except UnicodeEncodeError:
        return _make_juniper_fallback(raw, source_ip, received_at, "malformed_header")
    if payload_size > MAX_JUNIPER_PAYLOAD_BYTES:
        return _make_juniper_fallback(raw, source_ip, received_at, "payload_too_large")

    work_raw = _normalize_control_chars(raw)
    if work_raw is None:
        return _make_juniper_fallback(raw, source_ip, received_at, "malformed_header")

    if _has_non_juniper_marker(work_raw):
        return _make_juniper_fallback(raw, source_ip, received_at, "unsupported_format")

    facility, pri_severity, after_pri, pri_err = _extract_optional_pri(work_raw)
    if pri_err is not None:
        return _make_juniper_fallback(raw, source_ip, received_at, pri_err)

    ts_res = _parse_juniper_timestamp(after_pri, received_at, source_timezone)
    if ts_res is None:
        month_match = RE_STARTS_WITH_MONTH_DAY.match(after_pri)
        is_valid_month = month_match is not None and month_match.group("month") in MONTH_MAP
        if is_valid_month or RE_STARTS_WITH_ISO_DATE.match(after_pri):
            return _make_juniper_fallback(raw, source_ip, received_at, "invalid_timestamp")
        if "%DAEMON-" in after_pri:
            return _make_juniper_fallback(raw, source_ip, received_at, "malformed_header")
        return _make_juniper_fallback(raw, source_ip, received_at, "unsupported_format")

    event_timestamp, timestamp_inferred, timestamp_origin, after_ts = ts_res

    host_proc_match = RE_JUNIPER_HOST_PROC.match(after_ts)
    if not host_proc_match:
        err_code = "malformed_header" if "%DAEMON-" in after_ts else "unsupported_format"
        return _make_juniper_fallback(raw, source_ip, received_at, err_code)

    hostname = host_proc_match.group("host")
    program = host_proc_match.group("proc")
    body = host_proc_match.group("body")

    daemon_match = RE_JUNIPER_DAEMON_BODY.match(body)
    if not daemon_match:
        return _make_juniper_fallback(raw, source_ip, received_at, "unsupported_format")

    mnemonic = daemon_match.group("mnemonic")
    vendor_severity = int(daemon_match.group("vsev"))
    code = daemon_match.group("code")
    msg = daemon_match.group("msg")

    # Chỉ nhận các định dạng trạng thái cổng Juniper trong phạm vi N42-68 (tránh giả định hỗ trợ mọi Junos)
    if code not in LINK_STATUS_MNEMONICS:
        return _make_juniper_fallback(raw, source_ip, received_at, "unsupported_format")

    normalized_sev, conflict, severity_source = map_juniper_severity(pri_severity, vendor_severity)
    (
        category,
        interface,
        state,
        if_admin_status,
        if_index,
        parse_status,
        parse_error,
    ) = _extract_juniper_link_fields(code, msg)

    return JuniperAlertEvent(
        received_at=received_at,
        event_timestamp=event_timestamp,
        timestamp_inferred=timestamp_inferred,
        timestamp_origin=timestamp_origin,
        source_ip=source_ip,
        hostname=hostname,
        facility=facility,
        severity=pri_severity,
        vendor_severity=vendor_severity,
        normalized_severity=normalized_sev,
        severity_conflict=conflict,
        severity_source=severity_source,
        vendor="juniper",
        program=program,
        mnemonic=mnemonic,
        category=category,
        interface=interface,
        state=state,
        if_admin_status=if_admin_status,
        if_index=if_index,
        message=msg,
        raw_payload=raw,
        parse_status=parse_status,  # type: ignore[arg-type]
        parse_error=parse_error,
    )


class JuniperNormalizer:
    """Adapter chuẩn hóa theo giao diện RawEvent -> JuniperAlertEvent (tương thích INTERFACES.md)."""

    vendor: str = "juniper"

    def __init__(self, source_timezone: Optional[tzinfo] = None) -> None:
        self.source_timezone = source_timezone or timezone.utc

    def can_parse(self, raw: RawEvent) -> bool:
        """Nhận diện chặt chẽ bản tin Juniper vMX/vJunos (%DAEMON-N-...) từ RawEvent.

        Loại trừ payload lỗi UTF-8, lỗi ký tự điều khiển, timestamp không hợp lệ/tràn UTC
        và mọi định dạng không phải Juniper (Cisco, Huawei, Linux...).
        """
        if raw.payload_truncated or not raw.payload or len(raw.payload) > MAX_JUNIPER_PAYLOAD_BYTES:
            return False
        try:
            text = raw.payload.decode("utf-8")
        except UnicodeDecodeError:
            return False

        work_raw = _normalize_control_chars(text)
        if not work_raw:
            return False
        if _has_non_juniper_marker(work_raw):
            return False

        _, _, after_pri, pri_err = _extract_optional_pri(work_raw)
        if pri_err is not None:
            return False

        ts_res = _parse_juniper_timestamp(after_pri, raw.received_at, self.source_timezone)
        if ts_res is None:
            return False

        after_ts = ts_res[3]
        host_proc_match = RE_JUNIPER_HOST_PROC.match(after_ts)
        if not host_proc_match:
            return False

        body_match = RE_JUNIPER_DAEMON_BODY.match(host_proc_match.group("body"))
        return bool(body_match and body_match.group("code") in LINK_STATUS_MNEMONICS)

    def parse(self, raw: RawEvent) -> JuniperAlertEvent:
        """Giải mã RawEvent an toàn; không ném exception khi payload có byte lỗi hoặc vượt ngưỡng."""
        if raw.payload_truncated:
            safe_raw = raw.payload[:MAX_JUNIPER_PAYLOAD_BYTES].decode("utf-8", errors="replace")
            return _make_juniper_fallback(safe_raw, raw.source_ip, raw.received_at, "payload_truncated")
        if len(raw.payload) > MAX_JUNIPER_PAYLOAD_BYTES:
            safe_raw = raw.payload[:MAX_JUNIPER_PAYLOAD_BYTES].decode("utf-8", errors="replace")
            return _make_juniper_fallback(safe_raw, raw.source_ip, raw.received_at, "payload_too_large")
        try:
            text = raw.payload.decode("utf-8")
        except UnicodeDecodeError:
            safe_raw = raw.payload.decode("utf-8", errors="replace")
            return _make_juniper_fallback(safe_raw, raw.source_ip, raw.received_at, "invalid_encoding")
        return parse_juniper_syslog(
            text,
            raw.source_ip,
            received_at=raw.received_at,
            source_timezone=self.source_timezone,
        )
