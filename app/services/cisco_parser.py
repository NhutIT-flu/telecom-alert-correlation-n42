"""Module Cisco Parser: Giải mã và chuẩn hóa cảnh báo Syslog Cisco IOS XR, IOS và Nexus.

Căn cứ:
- Jira N42-23 & Confluence 7602179 (mẫu mentor Cisco IOS XR & IOS/Nexus)
- docs/N42-23_DESIGN.md
- docs/TEST_CASE_SPECIFICATION.md (TC-PAR-001..003)
- n42-ai-kit/docs/INTERFACES.md
"""

from __future__ import annotations

import ipaddress
import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Optional

from app.models.event import (
    CiscoAlertEvent,
    NormalizedSeverityType,
    PortStateType,
    SeveritySourceType,
    TimestampMarkerType,
    TimestampOriginType,
)
from app.models.raw_event import RawEvent

# Phiên bản bảng ánh xạ mức độ nghiêm trọng (đồng bộ N42-26)
CISCO_SEVERITY_MAP_VERSION = "0.9-n42-23"

# Giới hạn dung lượng tối đa cho một bản tin Cisco Syslog (UTF-8 bytes)
MAX_CISCO_PAYLOAD_BYTES = 2048

MONTH_MAP = {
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

# Bảng ánh xạ chuẩn 0..7 -> mức nghiệp vụ (đồng bộ D-01 & kiến trúc 5 mức + UNKNOWN)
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

# Regex kiểm tra PRI hợp lệ (0 hoặc 1-191, không leading zero)
RE_PRI_PREFIX = re.compile(r"^<(?P<pri_str>[^>]*)>(?P<rest>.*)$", re.DOTALL)
RE_VALID_PRI = re.compile(r"^(?:0|[1-9][0-9]{0,2})$")
RE_CISCO_SEQ_PREFIX = re.compile(r"^\d+:\s*(?P<rest>.*)$", re.DOTALL)

# Regex nhận diện định dạng ngoài phạm vi Cisco (ví dụ Fortinet KV hoặc chữ ký Juniper Junos)
RE_FORTINET_KV = re.compile(r"^date=\d{4}-\d{2}-\d{2}\s+time=\d{2}:\d{2}:\d{2}\b")
RE_JUNIPER_PROC_MARKER = re.compile(
    r"\b(?:mib2d|rpd|chassisd|dcd|l2ald|ppmd|mgd)\[\d+\]:",
    re.IGNORECASE,
)
RE_JUNIPER_STRUCTURED_MARKER = re.compile(
    r"(?:\b(?:mib2d|rpd|chassisd|dcd|l2ald|ppmd|mgd)\[\d+\]:"
    r"|\bSNMP_TRAP_LINK_(?:DOWN|UP)\b"
    r"|\bif(?:Admin|Oper)Status\s+(?:up|down|testing|unknown|dormant|notPresent|lowerLayerDown)(?:\(\d+\))?\b"
    r"|\bifName\s+[A-Za-z]{2,4}-\d+/\d+)",
    re.IGNORECASE,
)
RE_JUNIPER_MARKER = re.compile(
    r"(?:\b(?:mib2d|rpd|chassisd|dcd|l2ald|ppmd|mgd)\[\d+\]:"
    r"|\bifAdminStatus\b|\bifOperStatus\b|\bSNMP_TRAP_LINK_(?:DOWN|UP)\b|\bBGP_PEER_DOWN\b)",
    re.IGNORECASE,
)
NON_CISCO_SYSLOG_FACILITIES = frozenset(
    {"DAEMON", "KERN", "USER", "AUTH", "AUTHPRIV", "CRON", "LPR", "MAIL", "NEWS", "UUCP"}
)

_IPV6_HOST_PATTERN = (
    r"\[?(?:(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}" r"|(?:[0-9A-Fa-f]{0,4}:){2,6}\d{1,3}(?:\.\d{1,3}){3})\]?"
)
_HOST_PATTERN = rf"(?:[A-Za-z0-9_.-]+|{_IPV6_HOST_PATTERN})"

# Regex Cisco IOS XR header: [hostname] <LC|RP|SP|RSP|DRP>/r/s/CPUx:<timestamp> <rest>
RE_IOS_XR_CARD = re.compile(
    rf"^(?:(?P<host>{_HOST_PATTERN})\s+)?"
    r"(?P<card>(?:LC|RP|SP|RSP|DRP)/\d+/[A-Za-z0-9]+/CPU\d+):"
    r"(?P<after_card>.*)$",
    re.DOTALL,
)

# Regex Cisco IOS XR process tag trước phần thân %FACILITY-N-MNEMONIC
RE_IOS_XR_PROC = re.compile(
    rf"^(?:(?P<host>{_HOST_PATTERN})\s+)?" r"(?P<proc>[A-Za-z0-9_.-]+)(?:\[(?P<pid>\d+)\])?\s*:\s*(?P<body>%.*)$",
    re.DOTALL,
)

# Regex thời gian dạng Syslog (hỗ trợ */., thiếu/có năm, tối đa 9 số thập phân giây, offset +07/+07:00/UTC/Z)
RE_SYSLOG_TS = re.compile(
    r"^(?P<clock_marker>[*.])?(?P<month>[A-Za-z]{3})\s+(?P<day>\d{1,2})\s+"
    r"(?:(?P<year>\d{4})\s+)?"
    r"(?P<hour>\d{2}):(?P<min>\d{2}):(?P<sec>\d{2})"
    r"(?:\.(?P<frac>\d{1,9}))?"
    r"(?:\s+(?P<tz>[+-]\d{2}(?::?\d{2})?|UTC|GMT|Z))?"
    r"(?:\s*:(?=\s))?\s*(?P<rest>.*)$",
    re.DOTALL,
)

# Regex thời gian ISO-8601 (dùng trong FIXTURE-01/05 Cisco IOS/Nexus)
RE_ISO_TS = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})T"
    r"(?P<hour>\d{2}):(?P<min>\d{2}):(?P<sec>\d{2})"
    r"(?:\.(?P<frac>\d{1,9}))?"
    r"(?P<tz>Z|[+-]\d{2}(?::?\d{2})?)?"
    r"(?:\s*:(?=\s))?\s+(?P<rest>.*)$",
    re.DOTALL,
)

# Regex tách hostname (tùy chọn) + thông báo %FACILITY-N-MNEMONIC cho Cisco IOS/Nexus
RE_IOS_HOST_AND_MSG = re.compile(
    rf"^(?:(?P<host>{_HOST_PATTERN})\s+)?(?P<body>%.*)$",
    re.DOTALL,
)

# Regex thông báo chuẩn Cisco: %FACILITY-N-MNEMONIC : message
RE_CISCO_BODY = re.compile(
    r"^%(?P<mnemonic>(?P<fac>[A-Za-z0-9_-]+)-(?P<vsev>[0-7])-(?P<code>[A-Za-z0-9_-]+))\s*:\s*(?P<msg>.*)$",
    re.DOTALL,
)

_IFACE_PATTERN = r"[A-Za-z](?:[A-Za-z0-9./_-]|:[A-Za-z0-9./_-])*"

# Regex bóc cổng & trạng thái chuẩn IOS / IOS XR (LINK-3-UPDOWN, LINK-5-CHANGED, LINEPROTO-5-UPDOWN)
RE_PORT_CHANGED_STATE = re.compile(
    rf"^(?:Line\s+protocol\s+on\s+)?Interface\s+(?P<iface>{_IFACE_PATTERN})\s*,?\s*"
    r"changed\s+state\s+to\s+(?P<state>administratively\s+down|down|up)\b",
    re.IGNORECASE,
)

# Regex bóc cổng & trạng thái Nexus NX-OS (%ETHPORT-5-IF_UP / %ETHPORT-5-IF_ADMIN_UP / %ETHPORT-5-IF_DOWN_*)
RE_NEXUS_ETHPORT = re.compile(
    rf"^Interface\s+(?P<iface>{_IFACE_PATTERN})\s+is\s+(?P<state>(?:admin\s+)?(?:down|up))\b",
    re.IGNORECASE,
)

# Regex bóc cổng & trạng thái dạng rút gọn (ví dụ: Gi0/1 down)
RE_PORT_SHORT = re.compile(
    r"^(?P<iface>(?:GigabitEthernet|TenGigabitEthernet|TenGigE|FastEthernet|Ethernet|"
    r"HundredGigE|FortyGigE|Port-channel|Bundle-Ether|MgmtEth|Loopback|Vlan|"
    r"Gi|Te|Fa|Eth|Po|BE|Lo|Hu|Fo)(?:[A-Za-z0-9./_-]|:[A-Za-z0-9./_-])*)\s+(?P<state>down|up)\b",
    re.IGNORECASE,
)

# Regex bóc cảnh báo xung đột IP Cisco Nexus (%IP-4-DUPADDR)
RE_IP_DUPADDR = re.compile(
    rf"^Duplicate\s+address\s+(?P<dup_ip>\S+)\s+on\s+(?P<iface>{_IFACE_PATTERN})" r"(?=\s*(?:,|$))\s*(?P<tail>.*)$",
    re.IGNORECASE,
)


def map_cisco_severity(
    pri_severity: Optional[int],
    vendor_severity: Optional[int],
) -> tuple[NormalizedSeverityType, bool, SeveritySourceType]:
    """Ánh xạ mức độ nghiêm trọng từ PRI và mã hãng sang thang chuẩn N42-26.

    Quy tắc theo N42-26 & N42-15:
    - Có PRI hợp lệ: dùng mức từ PRI (kể cả khi xung đột mức hãng), giữ mức hãng riêng để truy vết.
    - Không có PRI: dùng mức hãng (ví dụ Cisco IOS XR không có PRI).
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
    return int(frac[:6].ljust(6, "0"))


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


def _parse_cisco_timestamp(
    ts_text: str,
    received_at: datetime,
    source_timezone: tzinfo,
) -> Optional[tuple[datetime, bool, TimestampOriginType, Optional[TimestampMarkerType], str]]:
    """Phân tích timestamp Syslog hoặc ISO-8601; trả (utc_dt, inferred, origin, clock_marker, remaining_text)."""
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
        return utc_dt, inferred, origin, None, iso_match.group("rest")

    sys_match = RE_SYSLOG_TS.match(ts_text)
    if not sys_match:
        return None

    clock_marker_raw = sys_match.group("clock_marker")
    clock_marker: Optional[TimestampMarkerType] = (
        clock_marker_raw if clock_marker_raw in ("*", ".") else None  # type: ignore[assignment]
    )

    month_num = MONTH_MAP.get(sys_match.group("month").title())
    if month_num is None:
        return None

    day = int(sys_match.group("day"))
    hour = int(sys_match.group("hour"))
    minute = int(sys_match.group("min"))
    second = int(sys_match.group("sec"))
    if hour > 23 or minute > 59 or second > 59:
        return None

    microsecond = _frac_to_microseconds(sys_match.group("frac"))
    year_str = sys_match.group("year")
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

    if year_str is not None:
        utc_dt: Optional[datetime] = _build_utc_datetime(
            int(year_str), month_num, day, hour, minute, second, microsecond, tz
        )
        if utc_dt is None:
            return None
        inferred = tz_missing
        origin = "INFERRED" if inferred else "PARSED"
    else:
        utc_dt = _infer_year_timestamp(month_num, day, hour, minute, second, microsecond, tz, received_at)
        if utc_dt is None:
            return None
        inferred = True
        origin = "INFERRED"

    # Theo Cisco IOS, '*' là đồng hồ chưa từng đồng bộ (không đáng tin); '.' là mất NTP tạm thời.
    if clock_marker == "*":
        return received_at, True, "RECEIVED_FALLBACK", clock_marker, sys_match.group("rest")
    if clock_marker == ".":
        return utc_dt, True, "INFERRED", clock_marker, sys_match.group("rest")
    return utc_dt, inferred, origin, None, sys_match.group("rest")


def _make_cisco_fallback(
    raw: str,
    source_ip: str,
    received_at: datetime,
    parse_error: str,
) -> CiscoAlertEvent:
    """Tạo bản ghi chẩn đoán fallback an toàn, không giữ giá trị suy từ PRI và giữ nguyên raw_payload."""
    return CiscoAlertEvent(
        received_at=received_at,
        event_timestamp=received_at,
        timestamp_inferred=True,
        timestamp_origin="RECEIVED_FALLBACK",
        source_ip=source_ip,
        hostname=source_ip,
        card_location=None,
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
        duplicate_ip=None,
        mac_address=None,
        message=raw,
        raw_payload=raw,
        parse_status="fallback",
        parse_error=parse_error,
    )


def _normalize_port_state(raw_state: str) -> PortStateType:
    tokens = raw_state.strip().lower().split()
    if tokens and tokens[-1] == "up":
        return "UP"
    return "DOWN"


def _extract_cisco_details(
    fac: str,
    code: str,
    msg: str,
) -> tuple[str, Optional[str], Optional[PortStateType], Optional[str], Optional[str], str, Optional[str]]:
    """Trích xuất thông tin nghiệp vụ (category, interface, state, dup_ip, mac, parse_status, parse_error)."""
    clean_msg = msg.lstrip()
    # 1. Nhóm cảnh báo trạng thái cổng (UPDOWN, Nexus IF_UP/IF_DOWN/IF_ADMIN_*, và LINK-5-CHANGED)
    fac_upper = fac.upper()
    is_link_changed = code == "CHANGED" and (fac_upper == "LINK" or fac_upper.endswith("-LINK"))
    is_port_event = (
        code == "UPDOWN"
        or code in ("IF_UP", "IF_ADMIN_UP")
        or code.startswith("IF_DOWN")
        or code.startswith("IF_ADMIN_DOWN")
        or is_link_changed
    )
    if is_port_event:
        m = (
            RE_PORT_CHANGED_STATE.match(clean_msg)
            or RE_NEXUS_ETHPORT.match(clean_msg)
            or RE_PORT_SHORT.match(clean_msg)
        )
        if m:
            iface = m.group("iface").strip()
            state = _normalize_port_state(m.group("state"))
            if iface:
                return "link_status", iface, state, None, None, "parsed", None
        return "link_status", None, None, None, None, "partial", "missing_interface_or_state"

    # 2. Nhóm cảnh báo xung đột IP (%IP-4-DUPADDR)
    if fac == "IP" and code == "DUPADDR":
        if len(re.findall(r"\bDuplicate\s+address\b", clean_msg, re.IGNORECASE)) != 1:
            return "ip_conflict", None, None, None, None, "partial", "ambiguous_conflict_fields"
        m_dup = RE_IP_DUPADDR.match(clean_msg)
        if m_dup:
            dup_ip_str = m_dup.group("dup_ip").strip()
            iface = m_dup.group("iface").strip()
            tail = m_dup.group("tail").strip()
            mac_match = re.fullmatch(r",\s*sourced\s+by\s+(\S+)", tail, re.IGNORECASE)
            mac = mac_match[1].lower() if mac_match else None
            from app.pipeline.ip_conflict_mapping import canonical_mac

            mac_valid = canonical_mac(mac) is not None
            try:
                dup_ip_norm = str(ipaddress.ip_address(dup_ip_str))
            except ValueError:
                return "ip_conflict", None, None, None, None, "partial", "missing_conflict_fields"
            if iface:
                if not mac_valid:
                    return (
                        "ip_conflict",
                        iface,
                        None,
                        dup_ip_norm,
                        None,
                        "partial",
                        "invalid_mac" if tail else "missing_mac",
                    )
                return "ip_conflict", iface, None, dup_ip_norm, mac, "parsed", None
        return "ip_conflict", None, None, None, None, "partial", "missing_conflict_fields"

    # 3. Các sự kiện Cisco hợp lệ khác (ví dụ OSPF, BGP)
    if fac in ("OSPF", "BGP") or "BGP" in fac or "OSPF" in fac:
        return "routing", None, None, None, None, "parsed", None
    return "unknown", None, None, None, None, "parsed", None


def _build_cisco_event(
    *,
    raw: str,
    source_ip: str,
    received_at: datetime,
    event_timestamp: datetime,
    timestamp_inferred: bool,
    timestamp_origin: TimestampOriginType,
    timestamp_marker: Optional[TimestampMarkerType],
    hostname: str,
    card_location: Optional[str],
    facility: Optional[int],
    pri_severity: Optional[int],
    program: str,
    mnemonic: str,
    vendor_severity: int,
    fac: str,
    code: str,
    msg: str,
) -> CiscoAlertEvent:
    normalized_sev, conflict, sev_source = map_cisco_severity(pri_severity, vendor_severity)
    category, interface, state, dup_ip, mac, parse_status, parse_error = _extract_cisco_details(fac, code, msg)
    return CiscoAlertEvent(
        received_at=received_at,
        event_timestamp=event_timestamp,
        timestamp_inferred=timestamp_inferred,
        timestamp_origin=timestamp_origin,
        timestamp_marker=timestamp_marker,
        source_ip=source_ip,
        hostname=hostname,
        card_location=card_location,
        facility=facility,
        severity=pri_severity,
        vendor_severity=vendor_severity,
        normalized_severity=normalized_sev,
        severity_conflict=conflict,
        severity_source=sev_source,
        vendor="cisco",
        program=program,
        mnemonic=mnemonic,
        category=category,
        interface=interface,
        state=state,
        duplicate_ip=dup_ip,
        mac_address=mac,
        message=msg,
        raw_payload=raw,
        parse_status=parse_status,  # type: ignore[arg-type]
        parse_error=parse_error,
    )


def _parse_ios_xr(
    *,
    raw: str,
    after_pri: str,
    source_ip: str,
    received_at: datetime,
    source_timezone: tzinfo,
    facility: Optional[int],
    pri_severity: Optional[int],
) -> Optional[CiscoAlertEvent]:
    """Phân tích nhánh Cisco IOS XR (ưu tiên mẫu có card location như LC/0/1/CPU0)."""
    xr_match = RE_IOS_XR_CARD.match(after_pri)
    if not xr_match:
        return None

    host_before_card = xr_match.group("host")
    card_location = xr_match.group("card")
    after_card = xr_match.group("after_card").lstrip()

    ts_res = _parse_cisco_timestamp(after_card, received_at, source_timezone)
    if ts_res is None:
        return _make_cisco_fallback(raw, source_ip, received_at, "invalid_timestamp")

    event_timestamp, timestamp_inferred, timestamp_origin, timestamp_marker, after_ts = ts_res

    proc_match = RE_IOS_XR_PROC.match(after_ts)
    if proc_match:
        host_after_ts = proc_match.group("host")
        program = proc_match.group("proc")
        body = proc_match.group("body")
    else:
        host_and_msg = RE_IOS_HOST_AND_MSG.match(after_ts)
        if not host_and_msg:
            return _make_cisco_fallback(raw, source_ip, received_at, "malformed_header")
        host_after_ts = host_and_msg.group("host")
        program = ""
        body = host_and_msg.group("body")

    body_match = RE_CISCO_BODY.match(body)
    if not body_match:
        return _make_cisco_fallback(raw, source_ip, received_at, "unsupported_format")

    fac = body_match.group("fac")
    if fac.upper() in NON_CISCO_SYSLOG_FACILITIES or RE_JUNIPER_STRUCTURED_MARKER.search(after_pri):
        return _make_cisco_fallback(raw, source_ip, received_at, "unsupported_format")
    vsev = int(body_match.group("vsev"))
    code = body_match.group("code")
    mnemonic = body_match.group("mnemonic")
    msg = body_match.group("msg")

    # Tuyệt đối không dùng card_location làm hostname; fallback về source_ip nếu thiếu hostname
    hostname = host_before_card or host_after_ts or source_ip
    effective_program = program or fac

    return _build_cisco_event(
        raw=raw,
        source_ip=source_ip,
        received_at=received_at,
        event_timestamp=event_timestamp,
        timestamp_inferred=timestamp_inferred,
        timestamp_origin=timestamp_origin,
        timestamp_marker=timestamp_marker,
        hostname=hostname,
        card_location=card_location,
        facility=facility,
        pri_severity=pri_severity,
        program=effective_program,
        mnemonic=mnemonic,
        vendor_severity=vsev,
        fac=fac,
        code=code,
        msg=msg,
    )


def _parse_ios_nexus(
    *,
    raw: str,
    after_pri: str,
    has_pri: bool,
    source_ip: str,
    received_at: datetime,
    source_timezone: tzinfo,
    facility: Optional[int],
    pri_severity: Optional[int],
) -> CiscoAlertEvent:
    """Phân tích nhánh Cisco IOS và Cisco Nexus."""
    ts_res = _parse_cisco_timestamp(after_pri, received_at, source_timezone)
    if ts_res is None:
        if not has_pri:
            return _make_cisco_fallback(raw, source_ip, received_at, "missing_pri")
        # Phân biệt tháng sai (malformed_header) với ngày/giờ không tồn tại (invalid_timestamp)
        if re.match(
            r"^(?:[*.]?[A-Za-z]{3}\s+\d{1,2}\s+(?:\d{4}\s+)?\d{2}:\d{2}:\d{2}|\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})",
            after_pri,
        ):
            return _make_cisco_fallback(raw, source_ip, received_at, "invalid_timestamp")
        return _make_cisco_fallback(raw, source_ip, received_at, "malformed_header")

    event_timestamp, timestamp_inferred, timestamp_origin, timestamp_marker, after_ts = ts_res

    host_and_msg = RE_IOS_HOST_AND_MSG.match(after_ts)
    if not host_and_msg:
        if not has_pri:
            return _make_cisco_fallback(raw, source_ip, received_at, "missing_pri")
        return _make_cisco_fallback(raw, source_ip, received_at, "unsupported_format")

    body = host_and_msg.group("body")
    body_match = RE_CISCO_BODY.match(body)
    if not body_match:
        return _make_cisco_fallback(raw, source_ip, received_at, "unsupported_format")

    hostname = host_and_msg.group("host") or source_ip
    fac = body_match.group("fac")
    if fac.upper() in NON_CISCO_SYSLOG_FACILITIES or RE_JUNIPER_STRUCTURED_MARKER.search(after_pri):
        return _make_cisco_fallback(raw, source_ip, received_at, "unsupported_format")
    vsev = int(body_match.group("vsev"))
    code = body_match.group("code")
    mnemonic = body_match.group("mnemonic")
    msg = body_match.group("msg")

    return _build_cisco_event(
        raw=raw,
        source_ip=source_ip,
        received_at=received_at,
        event_timestamp=event_timestamp,
        timestamp_inferred=timestamp_inferred,
        timestamp_origin=timestamp_origin,
        timestamp_marker=timestamp_marker,
        hostname=hostname,
        card_location=None,
        facility=facility,
        pri_severity=pri_severity,
        program=fac,
        mnemonic=mnemonic,
        vendor_severity=vsev,
        fac=fac,
        code=code,
        msg=msg,
    )


def _strip_trailing_newline_and_validate_chars(raw: str) -> Optional[str]:
    """Loại bỏ CR/LF kết thúc gói và từ chối ký tự điều khiển bên trong."""
    if raw.endswith("\r\n"):
        work_raw = raw[:-2]
    elif raw.endswith("\n"):
        work_raw = raw[:-1]
    else:
        work_raw = raw

    if not work_raw or not work_raw.strip() or "\x00" in work_raw or "\r" in work_raw or "\n" in work_raw:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in work_raw):
        return None
    return work_raw


def _is_valid_ip_token(token: str) -> bool:
    """Kiểm tra token đầu dòng có phải IPv4/IPv6 hợp lệ để tránh tách nhầm thành sequence number."""
    candidate = token.strip()
    if candidate.startswith("[") and candidate.endswith("]") and len(candidate) > 2:
        candidate = candidate[1:-1]
    try:
        ipaddress.ip_address(candidate)
        return True
    except ValueError:
        return False


def _strip_sequence_if_not_ip(text: str) -> tuple[bool, str]:
    """Tách tiền tố số thứ tự `<seq>:` nếu token đầu tiên không phải địa chỉ IP."""
    tokens = text.split(None, 1)
    if not tokens:
        return False, text
    first_token = tokens[0]
    if _is_valid_ip_token(first_token):
        return False, text
    seq_match = RE_CISCO_SEQ_PREFIX.match(text)
    if not seq_match:
        return False, text
    return True, seq_match.group("rest").lstrip()


def _extract_pri_and_sequence(work_raw: str) -> Optional[tuple[bool, Optional[int], Optional[int], str]]:
    """Tách <PRI> hợp lệ và số thứ tự bản tin (nếu có); trả None khi PRI sai."""
    if not work_raw.startswith("<"):
        matched_seq, candidate_after_seq = _strip_sequence_if_not_ip(work_raw)
        if matched_seq and RE_IOS_XR_CARD.match(candidate_after_seq):
            return False, None, None, candidate_after_seq
        return False, None, None, work_raw

    pri_match = RE_PRI_PREFIX.match(work_raw)
    if not pri_match:
        return None
    pri_str = pri_match.group("pri_str")
    if not RE_VALID_PRI.match(pri_str):
        return None
    pri_val = int(pri_str)
    if pri_val > 191:
        return None

    after_pri = pri_match.group("rest")
    _, after_pri = _strip_sequence_if_not_ip(after_pri)
    return True, pri_val // 8, pri_val % 8, after_pri


def parse_cisco_syslog(
    raw: str,
    source_ip: str = "127.0.0.1",
    *,
    received_at: Optional[datetime] = None,
    source_timezone: Optional[tzinfo] = None,
) -> CiscoAlertEvent:
    """Giải mã và chuẩn hóa bản tin Syslog Cisco IOS XR, IOS và Nexus thành Event.

    Tham số:
        raw: Chuỗi bản tin syslog thô.
        source_ip: Địa chỉ IP nguồn gửi gói tin (IPv4/IPv6).
        received_at: Thời điểm hệ thống tiếp nhận (timezone-aware; mặc định UTC now).
        source_timezone: Múi giờ mặc định khi log thiếu offset (mặc định UTC).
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

    if len(raw) == 0:
        return _make_cisco_fallback(raw, source_ip, received_at, "empty_input")

    try:
        payload_size = len(raw.encode("utf-8"))
    except UnicodeEncodeError:
        return _make_cisco_fallback(raw, source_ip, received_at, "malformed_header")
    if payload_size > MAX_CISCO_PAYLOAD_BYTES:
        return _make_cisco_fallback(raw, source_ip, received_at, "payload_too_large")

    work_raw = _strip_trailing_newline_and_validate_chars(raw)
    if work_raw is None:
        return _make_cisco_fallback(raw, source_ip, received_at, "malformed_header")

    if RE_FORTINET_KV.match(work_raw):
        return _make_cisco_fallback(raw, source_ip, received_at, "unsupported_format")

    pri_info = _extract_pri_and_sequence(work_raw)
    if pri_info is None:
        return _make_cisco_fallback(raw, source_ip, received_at, "invalid_pri")
    has_pri, facility, pri_severity, after_pri = pri_info

    # Nhánh 1 (ưu tiên): Cisco IOS XR
    xr_result = _parse_ios_xr(
        raw=raw,
        after_pri=after_pri,
        source_ip=source_ip,
        received_at=received_at,
        source_timezone=source_timezone,
        facility=facility,
        pri_severity=pri_severity,
    )
    if xr_result is not None:
        return xr_result

    # Nhánh 2: Cisco IOS / Nexus
    return _parse_ios_nexus(
        raw=raw,
        after_pri=after_pri,
        has_pri=has_pri,
        source_ip=source_ip,
        received_at=received_at,
        source_timezone=source_timezone,
        facility=facility,
        pri_severity=pri_severity,
    )


class CiscoNormalizer:
    """Adapter chuẩn hóa theo giao diện RawEvent -> Event (tương thích INTERFACES.md)."""

    vendor: str = "cisco"

    def __init__(self, source_timezone: Optional[tzinfo] = None) -> None:
        self.source_timezone = source_timezone or timezone.utc

    def can_parse(self, raw: RawEvent) -> bool:
        """Nhận diện chặt chẽ bản tin Cisco IOS XR hoặc IOS/Nexus từ RawEvent.

        Loại trừ các định dạng ngoài phạm vi như Juniper Junos (%DAEMON-*, mib2d[], ifOperStatus),
        Huawei VRP, Fortinet KV và Linux syslog.
        """
        if raw.payload_truncated or not raw.payload or len(raw.payload) > MAX_CISCO_PAYLOAD_BYTES:
            return False
        try:
            text = raw.payload.decode("utf-8")
        except UnicodeDecodeError:
            return False

        work_raw = _strip_trailing_newline_and_validate_chars(text)
        if work_raw is None:
            return False
        if RE_FORTINET_KV.match(work_raw) or RE_JUNIPER_STRUCTURED_MARKER.search(work_raw):
            return False

        pri_info = _extract_pri_and_sequence(work_raw)
        if pri_info is None:
            return False
        after_pri = pri_info[3]

        # Nhánh 1: Cisco IOS XR (phải khớp card location + timestamp hợp lệ + chữ ký %FACILITY-N-MNEMONIC)
        xr_match = RE_IOS_XR_CARD.match(after_pri)
        if xr_match:
            after_card = xr_match.group("after_card").lstrip()
            ts_res = _parse_cisco_timestamp(after_card, raw.received_at, self.source_timezone)
            if ts_res is None:
                return False
            after_ts = ts_res[-1]
            proc_match = RE_IOS_XR_PROC.match(after_ts)
            body_source = proc_match.group("body") if proc_match else None
            if body_source is None:
                host_and_msg = RE_IOS_HOST_AND_MSG.match(after_ts)
                body_source = host_and_msg.group("body") if host_and_msg else None
            if not body_source:
                return False
            body_match = RE_CISCO_BODY.match(body_source)
            return bool(body_match and body_match.group("fac").upper() not in NON_CISCO_SYSLOG_FACILITIES)

        # Nhánh 2: Cisco IOS / Nexus (phải khớp timestamp hợp lệ + [host ]%FACILITY-N-MNEMONIC)
        ts_res = _parse_cisco_timestamp(after_pri, raw.received_at, self.source_timezone)
        if ts_res is None:
            return False
        after_ts = ts_res[-1]
        host_and_msg = RE_IOS_HOST_AND_MSG.match(after_ts)
        if not host_and_msg:
            return False
        body_match = RE_CISCO_BODY.match(host_and_msg.group("body"))
        return bool(body_match and body_match.group("fac").upper() not in NON_CISCO_SYSLOG_FACILITIES)

    def parse(self, raw: RawEvent) -> CiscoAlertEvent:
        """Giải mã RawEvent an toàn; không ném exception khi payload có byte lỗi."""
        if raw.payload_truncated:
            safe_raw = raw.payload[:MAX_CISCO_PAYLOAD_BYTES].decode("utf-8", errors="replace")
            return _make_cisco_fallback(safe_raw, raw.source_ip, raw.received_at, "payload_truncated")
        try:
            text = raw.payload.decode("utf-8")
        except UnicodeDecodeError:
            safe_raw = raw.payload.decode("utf-8", errors="replace")
            return _make_cisco_fallback(safe_raw, raw.source_ip, raw.received_at, "invalid_encoding")
        return parse_cisco_syslog(
            text,
            raw.source_ip,
            received_at=raw.received_at,
            source_timezone=self.source_timezone,
        )
