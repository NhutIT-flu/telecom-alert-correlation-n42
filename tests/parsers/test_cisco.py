"""Bộ kiểm thử toàn diện cho Cisco Syslog Parser (N42-23).

Bao phủ:
- Smoke test mẫu mentor Cisco IOS XR (Confluence 7602179)
- TC-PAR-001 (Cisco Catalyst LINK-3-UPDOWN), TC-PAR-002 (LINEPROTO-5-UPDOWN), TC-PAR-003 (Nexus IP-4-DUPADDR)
- Các ca biên: thiếu hostname, thiếu năm/múi giờ, xung đột PRI vs mức hãng, thiếu interface/state (partial)
- Cô lập lỗi sau bản tin hỏng, chống ReDoS, xử lý RawEvent bytes lỗi qua CiscoNormalizer
- Kiểm chứng corpus >= 200 mẫu có nhãn cho mỗi định dạng Cisco được duyệt (AC-02)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.models import (
    AlertEvent as PackageAlertEvent,
    CiscoAlertEvent as PackageCiscoAlertEvent,
    Event as PackageEvent,
)
from app.models.alert_event import (
    AlertEvent as LegacyAlertEvent,
    CiscoAlertEvent as LegacyCiscoAlertEvent,
    Event as LegacyEvent,
    JuniperAlertEvent as LegacyJuniperAlertEvent,
)
from app.models.event import CiscoAlertEvent, Event, JuniperAlertEvent
from app.models.raw_event import RawEvent
from app.receiver.consumer import RawEventQueueConsumer, normalize_raw_event
from app.services.cisco_parser import CiscoNormalizer, parse_cisco_syslog
from app.store.batch_writer import map_alert_event_to_storage_v2

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
TZ_PLUS_7 = timezone(timedelta(hours=7))


def _parse_iso_z(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def _parse_tz(offset_str: str) -> timezone:
    sign = 1 if offset_str.startswith("+") else -1
    hh, mm = offset_str[1:].split(":")
    return timezone(sign * timedelta(hours=int(hh), minutes=int(mm)))


# ---------------------------------------------------------------------------
# 1. Smoke test mẫu mentor Cisco IOS XR (Confluence 7602179)
# ---------------------------------------------------------------------------


def test_mentor_ios_xr_down_and_up_samples():
    received = datetime(2026, 11, 13, 2, 10, 0, tzinfo=timezone.utc)
    raw_down = (
        "LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
    )
    raw_up = (
        "LC/0/1/CPU0:Nov 13 09:06:45.832 +07: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Up"
    )

    ev_down = parse_cisco_syslog(raw_down, "192.0.2.10", received_at=received, source_timezone=TZ_PLUS_7)
    ev_up = parse_cisco_syslog(raw_up, "192.0.2.10", received_at=received, source_timezone=TZ_PLUS_7)

    assert isinstance(ev_down, CiscoAlertEvent)
    assert isinstance(ev_down, Event)
    assert PackageAlertEvent is PackageEvent and LegacyAlertEvent is Event
    assert PackageCiscoAlertEvent is CiscoAlertEvent
    base_event = ev_down.to_alert_event()
    assert type(base_event) is Event
    assert base_event.facility is None
    assert base_event.severity is None
    assert base_event.mnemonic == "PKT_INFRA-LINK-3-UPDOWN"

    assert ev_down.parse_status == "parsed"
    assert ev_down.parse_error is None
    assert ev_down.vendor == "cisco"
    assert ev_down.source_ip == "192.0.2.10"
    # Không nhận nhầm vị trí card LC/0/1/CPU0 làm hostname
    assert ev_down.hostname == "192.0.2.10"
    assert ev_down.card_location == "LC/0/1/CPU0"
    assert ev_down.program == "ifmgr"
    assert ev_down.mnemonic == "PKT_INFRA-LINK-3-UPDOWN"
    assert ev_down.interface == "TenGigE0/1/0/4"
    assert ev_down.state == "DOWN"
    # Mẫu không có PRI -> không tự sinh facility / PRI severity
    assert ev_down.facility is None
    assert ev_down.severity is None
    assert ev_down.vendor_severity == 3
    assert ev_down.normalized_severity == "MAJOR"
    assert ev_down.severity_conflict is False
    assert ev_down.severity_source == "VENDOR"
    assert ev_down.timestamp_inferred is True
    assert ev_down.timestamp_origin == "INFERRED"
    assert ev_down.event_timestamp == datetime(2026, 11, 13, 2, 6, 45, 781000, tzinfo=timezone.utc)
    assert ev_down.received_at == received
    assert ev_down.raw_payload == raw_down

    assert ev_up.parse_status == "parsed"
    assert ev_up.hostname == "192.0.2.10"
    assert ev_up.card_location == "LC/0/1/CPU0"
    assert ev_up.interface == "TenGigE0/1/0/4"
    assert ev_up.state == "UP"
    assert ev_up.event_timestamp == datetime(2026, 11, 13, 2, 6, 45, 832000, tzinfo=timezone.utc)
    assert ev_up.event_timestamp > ev_down.event_timestamp
    assert ev_up.raw_payload == raw_up


# ---------------------------------------------------------------------------
# 2. Ca chuẩn theo TEST_CASE_SPECIFICATION (TC-PAR-001..003)
# ---------------------------------------------------------------------------


def test_tc_par_001_cisco_catalyst_link_down():
    raw = "<133>Nov 06 15:20:00 sw-core-uth %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down"
    received = datetime(2026, 11, 6, 8, 25, 0, tzinfo=timezone.utc)
    ev = parse_cisco_syslog(raw, "192.0.2.20", received_at=received, source_timezone=TZ_PLUS_7)

    assert ev.parse_status == "parsed"
    assert ev.vendor == "cisco"
    assert ev.hostname == "sw-core-uth"
    assert ev.program == "LINK"
    assert ev.mnemonic == "LINK-3-UPDOWN"
    assert ev.interface == "GigabitEthernet0/1"
    assert ev.state == "DOWN"
    assert ev.facility == 16
    assert ev.severity == 5
    assert ev.vendor_severity == 3
    assert ev.severity_conflict is True
    assert ev.severity_source == "PRI"
    assert ev.normalized_severity == "INFO"
    assert ev.event_timestamp == datetime(2026, 11, 6, 8, 20, 0, tzinfo=timezone.utc)


def test_tc_par_002_cisco_lineproto_up():
    raw = (
        "<133>Nov 06 15:20:01 sw-core-uth %LINEPROTO-5-UPDOWN: "
        "Line protocol on Interface GigabitEthernet0/1, changed state to up"
    )
    received = datetime(2026, 11, 6, 8, 25, 0, tzinfo=timezone.utc)
    ev = parse_cisco_syslog(raw, "192.0.2.20", received_at=received, source_timezone=TZ_PLUS_7)

    assert ev.parse_status == "parsed"
    assert ev.vendor == "cisco"
    assert ev.hostname == "sw-core-uth"
    assert ev.program == "LINEPROTO"
    assert ev.mnemonic == "LINEPROTO-5-UPDOWN"
    assert ev.interface == "GigabitEthernet0/1"
    assert ev.state == "UP"
    assert ev.facility == 16
    assert ev.severity == 5
    assert ev.vendor_severity == 5
    assert ev.severity_conflict is False
    assert ev.normalized_severity == "INFO"


def test_tc_par_003_cisco_nexus_ip_dupaddr():
    raw = (
        "<132>Nov 06 15:21:00 nexus-dc-01 %IP-4-DUPADDR: "
        "Duplicate address 10.10.5.100 on Vlan100, sourced by aabb.ccdd.1234"
    )
    received = datetime(2026, 11, 6, 8, 25, 0, tzinfo=timezone.utc)
    ev = parse_cisco_syslog(raw, "192.0.2.30", received_at=received, source_timezone=TZ_PLUS_7)

    assert ev.parse_status == "parsed"
    assert ev.vendor == "cisco"
    assert ev.hostname == "nexus-dc-01"
    assert ev.program == "IP"
    assert ev.mnemonic == "IP-4-DUPADDR"
    assert ev.category == "ip_conflict"
    assert ev.interface == "Vlan100"
    assert ev.duplicate_ip == "10.10.5.100"
    assert ev.mac_address == "aabb.ccdd.1234"
    assert ev.facility == 16
    assert ev.severity == 4
    assert ev.vendor_severity == 4
    assert ev.severity_conflict is False
    assert ev.normalized_severity == "WARNING"


# ---------------------------------------------------------------------------
# 3. Ca biên, xung đột, thiếu trường và cô lập lỗi
# ---------------------------------------------------------------------------


def test_edge_cases_year_boundary_timezone_and_pri_conflict():
    # Giao năm Dec 31 -> nhận vào Jan 01
    raw_dec = (
        "<189>LC/0/1/CPU0:Dec 31 23:59:59.500 +07: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
    )
    rec = datetime(2027, 1, 1, 0, 0, 5, tzinfo=timezone.utc)
    ev = parse_cisco_syslog(raw_dec, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev.parse_status == "parsed"
    assert ev.event_timestamp == datetime(2026, 12, 31, 16, 59, 59, 500000, tzinfo=timezone.utc)
    assert ev.facility == 23
    assert ev.severity == 5
    assert ev.vendor_severity == 3
    assert ev.severity_conflict is True
    assert ev.severity_source == "PRI"
    assert ev.normalized_severity == "INFO"

    # IOS XR có năm + có offset -> timestamp_inferred = False
    raw_full_ts = (
        "RP/0/RP0/CPU0:Nov 13 2026 09:06:45.100 +07:00: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Up"
    )
    ev_full = parse_cisco_syslog(raw_full_ts, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_full.timestamp_inferred is False
    assert ev_full.timestamp_origin == "PARSED"
    assert ev_full.event_timestamp == datetime(2026, 11, 13, 2, 6, 45, 100000, tzinfo=timezone.utc)


def test_missing_interface_or_state_returns_partial_without_empty_key():
    raw_no_iface = (
        "LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface , changed state to Down"
    )
    ev = parse_cisco_syslog(raw_no_iface, "192.0.2.10", source_timezone=TZ_PLUS_7)
    assert ev.parse_status == "partial"
    assert ev.parse_error == "missing_interface_or_state"
    assert ev.interface is None
    assert ev.state is None
    assert ev.vendor == "cisco"
    assert ev.raw_payload == raw_no_iface

    raw_bad_state = (
        "<133>Nov 06 15:20:00 sw-core-uth %LINK-3-UPDOWN: " "Interface GigabitEthernet0/1, changed state to unknown"
    )
    ev2 = parse_cisco_syslog(raw_bad_state, "192.0.2.20", source_timezone=TZ_PLUS_7)
    assert ev2.parse_status == "partial"
    assert ev2.parse_error == "missing_interface_or_state"
    assert ev2.interface is None
    assert ev2.state is None


def test_malformed_logs_and_error_isolation_before_valid_log():
    received = datetime(2026, 11, 13, 2, 10, 0, tzinfo=timezone.utc)
    bad_inputs = [
        ("", "empty_input"),
        ("<192>Nov 06 15:20:00 sw-01 %LINK-3-UPDOWN: Interface Gi0/1, changed state to down", "invalid_pri"),
        ("<133>Nov 31 15:20:00 sw-01 %LINK-3-UPDOWN: Interface Gi0/1, changed state to down", "invalid_timestamp"),
        ("<133>Nov 06 15:20:00 sw-01\x00bad", "malformed_header"),
        ("Nov 06 15:20:00 host-01 unrecognized log message", "missing_pri"),
        ("date=2026-11-06 time=15:20:00 devname=fg-01 action=deny", "unsupported_format"),
    ]
    valid_xr = (
        "LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
        "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
    )

    for bad_raw, expected_err in bad_inputs:
        bad_ev = parse_cisco_syslog(bad_raw, "192.0.2.10", received_at=received, source_timezone=TZ_PLUS_7)
        assert bad_ev.parse_status == "fallback"
        assert bad_ev.parse_error == expected_err
        assert bad_ev.facility is None
        assert bad_ev.severity is None
        assert bad_ev.vendor_severity is None
        assert bad_ev.normalized_severity == "UNKNOWN"
        assert bad_ev.severity_source == "UNKNOWN"
        assert bad_ev.severity_conflict is False
        assert bad_ev.raw_payload == bad_raw

        # Bản tin hợp lệ ngay sau mẫu lỗi phải xử lý sạch, không bị rò trạng thái lỗi
        good_ev = parse_cisco_syslog(valid_xr, "192.0.2.10", received_at=received, source_timezone=TZ_PLUS_7)
        assert good_ev.parse_status == "parsed"
        assert good_ev.parse_error is None
        assert good_ev.interface == "TenGigE0/1/0/4"
        assert good_ev.state == "DOWN"


def test_ios_xr_fallback_with_pri_does_not_infer_pri_fields():
    """Fallback khi IOS XR có <PRI> nhưng lỗi header/timestamp không được tự điền facility/severity từ PRI."""
    received = datetime(2026, 11, 13, 2, 10, 0, tzinfo=timezone.utc)
    bad_xr_cases = [
        (
            "<189>LC/0/1/CPU0:Nov 31 09:06:45.781 +07: ifmgr[193]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down",
            "invalid_timestamp",
        ),
        (
            "<189>LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: unparsed body",
            "malformed_header",
        ),
        (
            "<189>LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: %NOT_CISCO_BODY",
            "unsupported_format",
        ),
    ]

    for raw, exp_err in bad_xr_cases:
        ev = parse_cisco_syslog(raw, "192.0.2.10", received_at=received, source_timezone=TZ_PLUS_7)
        assert ev.parse_status == "fallback"
        assert ev.parse_error == exp_err
        assert ev.facility is None
        assert ev.severity is None
        assert ev.vendor_severity is None
        assert ev.normalized_severity == "UNKNOWN"
        assert ev.severity_source == "UNKNOWN"
        assert ev.severity_conflict is False
        assert ev.raw_payload == raw


def test_normalizer_raw_event_and_invalid_utf8_bytes():
    normalizer = CiscoNormalizer(source_timezone=TZ_PLUS_7)
    received = datetime(2026, 11, 13, 2, 10, 0, tzinfo=timezone.utc)

    valid_raw = RawEvent(
        payload=(
            b"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
            b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
        ),
        source_ip="192.0.2.10",
        received_at=received,
        channel="udp",
    )
    assert normalizer.can_parse(valid_raw) is True
    ev = normalizer.parse(valid_raw)
    assert ev.parse_status == "parsed"
    assert ev.interface == "TenGigE0/1/0/4"

    bad_bytes = RawEvent(
        payload=b"\xff\xfe\xfd invalid utf8 bytes",
        source_ip="192.0.2.10",
        received_at=received,
        channel="udp",
    )
    assert normalizer.can_parse(bad_bytes) is False
    ev_bad = normalizer.parse(bad_bytes)
    assert ev_bad.parse_status == "fallback"
    assert ev_bad.parse_error == "invalid_encoding"


def test_normalizer_utc_overflow_and_error_to_valid_ios_xr_isolation():
    """Timestamp tràn miền UTC (năm 0001 / 9999) không làm sập can_parse()/parse(),

    và luồng lỗi -> bản tin IOS XR hợp lệ qua cùng một CiscoNormalizer phải cô lập sạch lỗi.
    """
    normalizer = CiscoNormalizer(source_timezone=TZ_PLUS_7)
    received = datetime(2026, 11, 13, 2, 10, 0, tzinfo=timezone.utc)

    error_payloads = [
        # Tràn cận dưới UTC (0001-01-01 00:00 +07 -> năm 0000 UTC)
        (
            b"LC/0/1/CPU0:Jan 01 0001 00:00:00.000 +07: ifmgr[193]: "
            b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down",
            "invalid_timestamp",
        ),
        (
            b"<133>0001-01-01T00:00:00+07:00 sw-core-uth %LINK-3-UPDOWN: "
            b"Interface GigabitEthernet0/1, changed state to down",
            "invalid_timestamp",
        ),
        # Tràn cận trên UTC (9999-12-31 23:00 -05 -> năm 10000 UTC)
        (
            b"LC/0/1/CPU0:Dec 31 9999 23:00:00.000 -05: ifmgr[193]: "
            b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Up",
            "invalid_timestamp",
        ),
        (
            b"<133>9999-12-31T23:00:00-05:00 sw-core-uth %LINK-3-UPDOWN: "
            b"Interface GigabitEthernet0/1, changed state to up",
            "invalid_timestamp",
        ),
        # Các ca lỗi khác đi qua cùng CiscoNormalizer
        (b"\xff\xfe\xfd", "invalid_encoding"),
        (b"", "empty_input"),
        (b"<199>LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: %PKT_INFRA-LINK-3-UPDOWN : bad", "invalid_pri"),
    ]

    valid_xr_down = RawEvent(
        payload=(
            b"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
            b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
        ),
        source_ip="192.0.2.10",
        received_at=received,
        channel="udp",
    )
    valid_xr_up = RawEvent(
        payload=(
            b"LC/0/1/CPU0:Nov 13 09:06:45.832 +07: ifmgr[193]: "
            b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Up"
        ),
        source_ip="192.0.2.10",
        received_at=received,
        channel="udp",
    )

    for bad_payload, exp_err in error_payloads:
        bad_raw = RawEvent(
            payload=bad_payload,
            source_ip="192.0.2.10",
            received_at=received,
            channel="udp",
        )
        assert normalizer.can_parse(bad_raw) is False
        ev_bad = normalizer.parse(bad_raw)
        assert ev_bad.parse_status == "fallback"
        assert ev_bad.parse_error == exp_err
        assert ev_bad.facility is None
        assert ev_bad.severity is None

        # Ngay sau mẫu lỗi: bản tin IOS XR hợp lệ vẫn chạy thông qua cùng normalizer
        assert normalizer.can_parse(valid_xr_down) is True
        ev_ok = normalizer.parse(valid_xr_down)
        assert ev_ok.parse_status == "parsed"
        assert ev_ok.parse_error is None
        assert ev_ok.hostname == "192.0.2.10"
        assert ev_ok.card_location == "LC/0/1/CPU0"
        assert ev_ok.interface == "TenGigE0/1/0/4"
        assert ev_ok.state == "DOWN"
        assert ev_ok.event_timestamp == datetime(2026, 11, 13, 2, 6, 45, 781000, tzinfo=timezone.utc)

        assert normalizer.can_parse(valid_xr_up) is True
        ev_up = normalizer.parse(valid_xr_up)
        assert ev_up.parse_status == "parsed"
        assert ev_up.state == "UP"
        assert ev_up.event_timestamp == datetime(2026, 11, 13, 2, 6, 45, 832000, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "non_cisco_payload",
    [
        # Mẫu Juniper mentor (có %DAEMON-4-SNMP_TRAP_LINK_DOWN / %DAEMON-5-SNMP_TRAP_LINK_UP)
        (
            b"Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: "
            b"ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
        ),
        (
            b"Nov 10 04:40:54.213 2026 MX2010_RE0 mib2d[11256]: %DAEMON-5-SNMP_TRAP_LINK_UP: "
            b"ifIndex 568, ifAdminStatus up(1), ifOperStatus up(1), ifName ge-2/2/5"
        ),
        # Juniper có thêm PRI hoặc thiếu hostname hoặc không có mib2d
        (
            b"<132>Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: "
            b"ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
        ),
        (
            b"<132>Nov 4 23:55:38.522 2026 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: "
            b"ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
        ),
        b"<132>Nov 4 23:55:38.522 2026 MX2010_RE0 %DAEMON-4-SNMP_TRAP_LINK_DOWN: ifName ge-3/2/4",
        # Juniper TC-PAR-007
        (
            b"<133>Nov 06 15:25:00 mx960-pe-01 rpd[1234]: BGP_PEER_DOWN: "
            b"peer 10.10.0.2 (AS 65002) state changed from Established to Idle"
        ),
        # Juniper cấu hình local/custom facility (thiếu %DAEMON- và proc[pid]:)
        b"<132>Nov 4 23:55:38 MX2010 %LOCAL7-4-LINK_DOWN: ifAdminStatus down",
        b"<132>Nov 4 23:55:38 MX2010 %CUSTOM-4-PORT_DOWN: ifName ge-0/0/0 ifOperStatus down",
        b"<132>Nov 4 23:55:38 MX2010 %CUSTOM-4-PORT_DOWN: ifName gr-0/0/0 ifOperStatus lowerLayerDown",
        # Huawei / Fortinet / Linux
        b"<131>Nov 06 15:22:00 ne40e-bras-01 %%01DEVM/2/POWER_SUPPLY_FAILED: Power supply module 2 failed",
        b'date=2026-11-06 time=15:20:00 devname="fg-01" action="deny"',
        b"<34>Nov  3 22:00:00 host-01 sshd[123]: Login failed",
        # Chuỗi chứa %FAKE-4-MSG: ở giữa nội dung không phải header Cisco
        b"<34>Nov  3 22:00:00 host-01 sshd[123]: received text %LINK-3-UPDOWN: ignored",
    ],
)
def test_can_parse_rejects_juniper_and_non_cisco_logs(non_cisco_payload: bytes):
    normalizer = CiscoNormalizer(source_timezone=TZ_PLUS_7)
    received = datetime(2026, 11, 13, 2, 10, 0, tzinfo=timezone.utc)
    raw_ev = RawEvent(
        payload=non_cisco_payload,
        source_ip="192.0.2.20",
        received_at=received,
        channel="udp",
    )
    assert normalizer.can_parse(raw_ev) is False

    # Gọi trực tiếp parse_cisco_syslog trên mẫu ngoài profile Cisco phải rơi vào fallback an toàn
    ev = parse_cisco_syslog(
        non_cisco_payload.decode("utf-8"),
        "192.0.2.20",
        received_at=received,
        source_timezone=TZ_PLUS_7,
    )
    assert ev.parse_status == "fallback"
    assert ev.vendor == "unknown"


@pytest.mark.parametrize(
    "fixture_file",
    [
        "cisco_ios_xr.jsonl",
        "cisco_ios.jsonl",
        "cisco_nexus.jsonl",
    ],
)
def test_can_parse_accepts_all_cisco_corpus_samples(fixture_file: str):
    normalizer = CiscoNormalizer(source_timezone=TZ_PLUS_7)
    fpath = FIXTURES_DIR / fixture_file
    for line in fpath.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        raw_ev = RawEvent(
            payload=item["raw"].encode("utf-8"),
            source_ip=item["source_ip"],
            received_at=_parse_iso_z(item["received_at"]),
            channel="udp",
        )
        assert normalizer.can_parse(raw_ev) is True, item["case_id"]


def test_redos_resistance_long_adversarial_line():
    # Payload dài gần trần, không tạo catastrophic backtracking
    adversarial = "LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: " + ("A" * 1800)
    start = time.perf_counter()
    ev = parse_cisco_syslog(adversarial, "192.0.2.10", source_timezone=TZ_PLUS_7)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    assert ev.parse_status == "fallback"
    assert elapsed_ms < 100.0, f"Thời gian xử lý bất thường: {elapsed_ms:.2f}ms"


# ---------------------------------------------------------------------------
# 4. Kiểm chứng Corpus >= 200 mẫu/định dạng theo AC-02 & SHA-256 manifest
# ---------------------------------------------------------------------------


def test_cisco_corpus_manifest_and_sha256():
    manifest_path = FIXTURES_DIR / "cisco_corpus_manifest.json"
    assert manifest_path.exists(), "Thiếu manifest corpus Cisco"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["minimum_per_format_ac02"] >= 200
    assert len(manifest["datasets"]) == 3

    for ds in manifest["datasets"]:
        fpath = FIXTURES_DIR / ds["file"]
        assert fpath.exists()
        # Chuẩn hóa CRLF -> LF khi tính SHA-256 để khớp giữa Windows (autocrlf) và Linux CI
        canonical_bytes = fpath.read_bytes().replace(b"\r\n", b"\n")
        actual_sha = hashlib.sha256(canonical_bytes).hexdigest()
        assert actual_sha == ds["sha256"], f"Sai lệch SHA-256 cho {ds['file']}"
        assert ds["count"] >= 200, f"Corpus {ds['file']} chưa đạt 200 mẫu"


@pytest.mark.parametrize(
    "fixture_file",
    [
        "cisco_ios_xr.jsonl",
        "cisco_ios.jsonl",
        "cisco_nexus.jsonl",
    ],
)
def test_cisco_labeled_corpus_all_fields_match(fixture_file: str):
    fpath = FIXTURES_DIR / fixture_file
    lines = [line for line in fpath.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) >= 200

    for line in lines:
        item = json.loads(line)
        exp = item["expected"]
        ev = parse_cisco_syslog(
            item["raw"],
            item["source_ip"],
            received_at=_parse_iso_z(item["received_at"]),
            source_timezone=_parse_tz(item["source_timezone"]),
        )

        assert ev.parse_status == exp["parse_status"], item["case_id"]
        assert ev.parse_error == exp["parse_error"], item["case_id"]
        assert ev.vendor == exp["vendor"], item["case_id"]
        assert ev.hostname == exp["hostname"], item["case_id"]
        assert ev.card_location == exp["card_location"], item["case_id"]
        assert ev.program == exp["program"], item["case_id"]
        assert ev.mnemonic == exp["mnemonic"], item["case_id"]
        assert ev.interface == exp["interface"], item["case_id"]
        assert ev.state == exp["state"], item["case_id"]
        assert ev.facility == exp["facility"], item["case_id"]
        assert ev.severity == exp["severity"], item["case_id"]
        assert ev.vendor_severity == exp["vendor_severity"], item["case_id"]
        assert ev.normalized_severity == exp["normalized_severity"], item["case_id"]
        assert ev.severity_conflict == exp["severity_conflict"], item["case_id"]
        assert ev.severity_source == exp["severity_source"], item["case_id"]
        assert ev.timestamp_inferred == exp["timestamp_inferred"], item["case_id"]
        assert ev.event_timestamp == _parse_iso_z(exp["event_timestamp"]), item["case_id"]
        assert ev.category == exp["category"], item["case_id"]
        assert ev.raw_payload == item["raw"], item["case_id"]
        if "duplicate_ip" in exp:
            assert ev.duplicate_ip == exp["duplicate_ip"], item["case_id"]
        if "mac_address" in exp:
            assert ev.mac_address == exp["mac_address"], item["case_id"]


# ---------------------------------------------------------------------------
# 5. Mẫu XRv PNETLab có số thứ tự sau PRI, LINK-5-CHANGED và hồi quy N42-32
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    (
        "sample_id",
        "raw",
        "expected_mnemonic",
        "expected_state",
        "expected_facility",
        "expected_severity",
        "expected_norm_sev",
        "expected_event_ts",
    ),
    [
        (
            "CXR-LAB-DOWN-01",
            (
                "<189>35: n42-11-xrv RP/0/0/CPU0:Dec 14 03:59:37.519 : ifmgr[228]: "
                "%PKT_INFRA-LINK-5-CHANGED : Interface GigabitEthernet0/0/0/0, "
                "changed state to Administratively Down \n"
            ),
            "PKT_INFRA-LINK-5-CHANGED",
            "DOWN",
            23,
            5,
            "INFO",
            datetime(2026, 12, 13, 20, 59, 37, 519000, tzinfo=timezone.utc),
        ),
        (
            "CXR-LAB-UP-01",
            (
                "<187>40: n42-11-xrv RP/0/0/CPU0:Dec 14 04:01:42.900 : ifmgr[228]: "
                "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Down \n"
            ),
            "PKT_INFRA-LINK-3-UPDOWN",
            "DOWN",
            23,
            3,
            "MAJOR",
            datetime(2026, 12, 13, 21, 1, 42, 900000, tzinfo=timezone.utc),
        ),
        (
            "CXR-LAB-UP-02",
            (
                "<189>41: n42-11-xrv RP/0/0/CPU0:Dec 14 04:01:42.900 : ifmgr[228]: "
                "%PKT_INFRA-LINEPROTO-5-UPDOWN : Line protocol on Interface GigabitEthernet0/0/0/0, "
                "changed state to Down \n"
            ),
            "PKT_INFRA-LINEPROTO-5-UPDOWN",
            "DOWN",
            23,
            5,
            "INFO",
            datetime(2026, 12, 13, 21, 1, 42, 900000, tzinfo=timezone.utc),
        ),
        (
            "CXR-LAB-UP-03",
            (
                "<187>42: n42-11-xrv RP/0/0/CPU0:Dec 14 04:01:42.930 : ifmgr[228]: "
                "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Up \n"
            ),
            "PKT_INFRA-LINK-3-UPDOWN",
            "UP",
            23,
            3,
            "MAJOR",
            datetime(2026, 12, 13, 21, 1, 42, 930000, tzinfo=timezone.utc),
        ),
        (
            "CXR-LAB-UP-04",
            (
                "<189>43: n42-11-xrv RP/0/0/CPU0:Dec 14 04:01:42.930 : ifmgr[228]: "
                "%PKT_INFRA-LINEPROTO-5-UPDOWN : Line protocol on Interface GigabitEthernet0/0/0/0, "
                "changed state to Up \n"
            ),
            "PKT_INFRA-LINEPROTO-5-UPDOWN",
            "UP",
            23,
            5,
            "INFO",
            datetime(2026, 12, 13, 21, 1, 42, 930000, tzinfo=timezone.utc),
        ),
    ],
)
def test_xrv_pnetlab_sequence_and_link_changed_samples(
    sample_id: str,
    raw: str,
    expected_mnemonic: str,
    expected_state: str,
    expected_facility: int,
    expected_severity: int,
    expected_norm_sev: str,
    expected_event_ts: datetime,
):
    received = datetime(2026, 12, 14, 4, 5, 2, tzinfo=timezone.utc)
    normalizer = CiscoNormalizer(source_timezone=TZ_PLUS_7)
    raw_ev = RawEvent(
        payload=raw.encode("utf-8"),
        source_ip="192.168.79.130",
        received_at=received,
        channel="udp",
    )

    assert normalizer.can_parse(raw_ev) is True, sample_id
    ev = normalize_raw_event(raw_ev, source_timezone=TZ_PLUS_7)
    assert isinstance(ev, CiscoAlertEvent), sample_id
    assert ev.parse_status == "parsed", sample_id
    assert ev.parse_error is None, sample_id
    assert ev.vendor == "cisco", sample_id
    assert ev.hostname == "n42-11-xrv", sample_id
    assert ev.card_location == "RP/0/0/CPU0", sample_id
    assert ev.program == "ifmgr", sample_id
    assert ev.mnemonic == expected_mnemonic, sample_id
    assert ev.category == "link_status", sample_id
    assert ev.interface == "GigabitEthernet0/0/0/0", sample_id
    assert ev.state == expected_state, sample_id
    assert ev.facility == expected_facility, sample_id
    assert ev.severity == expected_severity, sample_id
    assert ev.vendor_severity == expected_severity, sample_id
    assert ev.normalized_severity == expected_norm_sev, sample_id
    assert ev.severity_conflict is False, sample_id
    assert ev.severity_source == "PRI", sample_id
    assert ev.timestamp_inferred is True, sample_id
    assert ev.timestamp_origin == "INFERRED", sample_id
    assert ev.event_timestamp == expected_event_ts, sample_id
    assert ev.raw_payload == raw, sample_id


@pytest.mark.parametrize(
    ("raw", "expected_state", "expected_event_ts"),
    [
        (
            "<187>3: qa-xr-01 RP/0/0/CPU0:Nov 16 00:00:00.400 : ifmgr[100]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Up",
            "UP",
            datetime(2026, 11, 15, 17, 0, 0, 400000, tzinfo=timezone.utc),
        ),
        (
            "<187>5: qa-xr-01 RP/0/0/CPU0:Nov 16 00:00:00.800 : ifmgr[100]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Down",
            "DOWN",
            datetime(2026, 11, 15, 17, 0, 0, 800000, tzinfo=timezone.utc),
        ),
        (
            "<187>6: qa-xr-01 RP/0/0/CPU0:Nov 16 00:00:01.000 : ifmgr[100]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Up",
            "UP",
            datetime(2026, 11, 15, 17, 0, 1, 0, tzinfo=timezone.utc),
        ),
    ],
)
def test_n42_32_regression_samples_with_sequence_after_pri(
    raw: str,
    expected_state: str,
    expected_event_ts: datetime,
):
    received = datetime(2026, 12, 8, 8, 49, 26, tzinfo=timezone.utc)
    normalizer = CiscoNormalizer(source_timezone=TZ_PLUS_7)
    raw_ev = RawEvent(payload=raw.encode("utf-8"), source_ip="127.0.0.1", received_at=received, channel="udp")

    assert normalizer.can_parse(raw_ev) is True
    ev = normalize_raw_event(raw_ev, source_timezone=TZ_PLUS_7)
    assert isinstance(ev, CiscoAlertEvent)
    assert ev.parse_status == "parsed"
    assert ev.parse_error is None
    assert ev.vendor == "cisco"
    assert ev.hostname == "qa-xr-01"
    assert ev.card_location == "RP/0/0/CPU0"
    assert ev.program == "ifmgr"
    assert ev.mnemonic == "PKT_INFRA-LINK-3-UPDOWN"
    assert ev.interface == "GigabitEthernet0/0/0/0"
    assert ev.state == expected_state
    assert ev.facility == 23
    assert ev.severity == 3
    assert ev.vendor_severity == 3
    assert ev.normalized_severity == "MAJOR"
    assert ev.event_timestamp == expected_event_ts
    assert ev.raw_payload == raw


def test_sequence_after_pri_edge_cases_and_link_changed_partial():
    received = datetime(2026, 12, 14, 4, 5, 2, tzinfo=timezone.utc)

    # Có số thứ tự sau PRI nhưng không có hostname -> fallback hostname về source_ip
    raw_no_host = (
        "<189>35: RP/0/0/CPU0:Dec 14 03:59:37.519 : ifmgr[228]: "
        "%PKT_INFRA-LINK-5-CHANGED : Interface GigabitEthernet0/0/0/0, "
        "changed state to Administratively Down"
    )
    ev_no_host = parse_cisco_syslog(raw_no_host, "192.168.79.130", received_at=received, source_timezone=TZ_PLUS_7)
    assert ev_no_host.parse_status == "parsed"
    assert ev_no_host.hostname == "192.168.79.130"
    assert ev_no_host.card_location == "RP/0/0/CPU0"
    assert ev_no_host.interface == "GigabitEthernet0/0/0/0"
    assert ev_no_host.state == "DOWN"
    assert ev_no_host.raw_payload == raw_no_host

    # LINK-5-CHANGED nhưng thiếu interface -> partial / missing_interface_or_state
    raw_missing_iface = (
        "<189>36: n42-11-xrv RP/0/0/CPU0:Dec 14 03:59:38.000 : ifmgr[228]: "
        "%PKT_INFRA-LINK-5-CHANGED : Interface , changed state to Administratively Down"
    )
    ev_partial = parse_cisco_syslog(
        raw_missing_iface,
        "192.168.79.130",
        received_at=received,
        source_timezone=TZ_PLUS_7,
    )
    assert ev_partial.parse_status == "partial"
    assert ev_partial.parse_error == "missing_interface_or_state"
    assert ev_partial.interface is None
    assert ev_partial.state is None

    # Mnemonic -CHANGED không phải nhóm LINK không bị ép thành missing_interface_or_state
    raw_other_changed = "<189>37: Dec 14 03:59:39 sw-core %SYS-5-CHANGED: Configuration register changed"
    ev_other = parse_cisco_syslog(
        raw_other_changed,
        "192.0.2.20",
        received_at=received,
        source_timezone=TZ_PLUS_7,
    )
    assert ev_other.parse_status == "parsed"
    assert ev_other.category == "unknown"
    assert ev_other.interface is None
    assert ev_other.state is None


# ---------------------------------------------------------------------------
# 6. Biến thể thực tế & chống định tuyến nhầm (5 nhóm lỗi phá)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected_cat", "expected_iface", "expected_state", "expected_dup"),
    [
        # Lỗi 1: >= 2 dấu cách sau ':', nhiều khoảng trắng ở Administratively Down, thiếu dấu ','
        (
            "<187>Dec 14 10:00:00 sw1 %LINK-3-UPDOWN:  Interface GigabitEthernet0/1, changed state to down",
            "link_status",
            "GigabitEthernet0/1",
            "DOWN",
            None,
        ),
        (
            "<188>Dec 14 10:00:00 nx1 %IP-4-DUPADDR:  Duplicate address 10.0.0.5 on Vlan10, "
            "sourced by aabb.ccdd.eeff",
            "ip_conflict",
            "Vlan10",
            None,
            "10.0.0.5",
        ),
        (
            "<189>35: n42-11-xrv RP/0/0/CPU0:Dec 14 03:59:37.519 : ifmgr[228]: "
            "%PKT_INFRA-LINK-5-CHANGED : Interface GigabitEthernet0/0/0/0, changed state to Administratively  Down",
            "link_status",
            "GigabitEthernet0/0/0/0",
            "DOWN",
            None,
        ),
        (
            "<189>Dec 14 10:00:00 sw1 %LINEPROTO-5-UPDOWN: Line protocol on Interface Vlan10 changed state to down",
            "link_status",
            "Vlan10",
            "DOWN",
            None,
        ),
        # Lỗi 2: Message Cisco nhắc từ khóa Juniper không bị đẩy nhầm sang JuniperAlertEvent
        (
            "<189>Dec 14 10:00:00 sw1 %SYS-5-CONFIG_I: Configured interface description mentioning ifOperStatus check",
            "unknown",
            None,
            None,
            None,
        ),
        (
            "<189>Dec 14 10:00:00 rtr1 %BGP-5-ADJCHANGE: neighbor 10.0.0.2 Down BGP_PEER_DOWN notification",
            "routing",
            None,
            None,
            None,
        ),
        # Lỗi 3: Sequence number không có PRI hoặc viết liền không khoảng trắng sau ':'
        (
            "35: qa-xr-01 RP/0/0/CPU0:Dec 14 03:59:37.519 : ifmgr[228]: "
            "%PKT_INFRA-LINK-5-CHANGED : Interface GigabitEthernet0/0/0/0, changed state to Administratively Down",
            "link_status",
            "GigabitEthernet0/0/0/0",
            "DOWN",
            None,
        ),
        (
            "<189>35:qa-xr-01 RP/0/0/CPU0:Dec 14 03:59:37.519 : ifmgr[228]: "
            "%PKT_INFRA-LINK-5-CHANGED : Interface GigabitEthernet0/0/0/0, changed state to Up",
            "link_status",
            "GigabitEthernet0/0/0/0",
            "UP",
            None,
        ),
        # Lỗi 4: NTP '*', tháng viết hoa, phần thập phân giây >6 chữ số, space trước ':', cổng breakout ':'
        (
            "<189>29: *Dec 14 03:59:37.519: %LINK-5-CHANGED: Interface GigabitEthernet0/1, changed state to down",
            "link_status",
            "GigabitEthernet0/1",
            "DOWN",
            None,
        ),
        (
            "<187>DEC 14 10:00:00 sw1 %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down",
            "link_status",
            "GigabitEthernet0/1",
            "DOWN",
            None,
        ),
        (
            "<187>Dec 14 10:00:00.1234567 sw1 %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down",
            "link_status",
            "GigabitEthernet0/1",
            "DOWN",
            None,
        ),
        (
            "<187>3: qa-xr-01 RP/0/0/CPU0:Nov 16 00:00:00.400 : ifmgr[100] : "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Up",
            "link_status",
            "GigabitEthernet0/0/0/0",
            "UP",
            None,
        ),
        (
            "<187>xr1 RP/0/0/CPU0:Dec 14 10:00:00.100 : ifmgr[100]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface HundredGigE0/0/0/0:0, changed state to Down",
            "link_status",
            "HundredGigE0/0/0/0:0",
            "DOWN",
            None,
        ),
        # Lỗi 5: Nexus %ETHPORT-5-IF_ADMIN_UP
        (
            "<189>Dec 14 10:00:00 nx1 %ETHPORT-5-IF_ADMIN_UP: Interface Ethernet1/1 is admin up",
            "link_status",
            "Ethernet1/1",
            "UP",
            None,
        ),
        # Ca biên bổ sung: NTP marker '.' và hostname IPv6
        (
            "<189>29: .Dec 14 03:59:37.519: %LINK-5-CHANGED: Interface GigabitEthernet0/1, changed state to down",
            "link_status",
            "GigabitEthernet0/1",
            "DOWN",
            None,
        ),
        (
            "<187>Dec 14 10:00:00 2001:db8::1 %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down",
            "link_status",
            "GigabitEthernet0/1",
            "DOWN",
            None,
        ),
        (
            "<187>2001:db8::1 RP/0/0/CPU0:Dec 14 10:00:00.100 : ifmgr[100]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface Gi0/0/0/0, changed state to Up",
            "link_status",
            "Gi0/0/0/0",
            "UP",
            None,
        ),
        (
            "2001:db8::1 RP/0/0/CPU0:Dec 14 10:00:00.100 : ifmgr[100]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface Gi0/0/0/0, changed state to Up",
            "link_status",
            "Gi0/0/0/0",
            "UP",
            None,
        ),
        (
            "<187>2001::1 RP/0/0/CPU0:Dec 14 10:00:00.100 : ifmgr[100]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface Gi0/0/0/0, changed state to Up",
            "link_status",
            "Gi0/0/0/0",
            "UP",
            None,
        ),
        (
            "<187>Dec 14 10:00:00 ::ffff:192.0.2.1 %LINK-3-UPDOWN: Interface Gi0/1, changed state to down",
            "link_status",
            "Gi0/1",
            "DOWN",
            None,
        ),
        (
            "<187>2026-12-14T10:00:00Z: sw1 %LINK-3-UPDOWN: Interface Gi0/1, changed state to down",
            "link_status",
            "Gi0/1",
            "DOWN",
            None,
        ),
        (
            "RP/0/0/CPU0:2026-12-14T10:00:00+07:00: ifmgr[100]: "
            "%PKT_INFRA-LINK-3-UPDOWN : Interface Gi0/0/0/0, changed state to Up",
            "link_status",
            "Gi0/0/0/0",
            "UP",
            None,
        ),
    ],
)
def test_adversarial_cisco_variants_and_routing_isolation(
    raw: str,
    expected_cat: str,
    expected_iface: str | None,
    expected_state: str | None,
    expected_dup: str | None,
):
    received = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    normalizer = CiscoNormalizer(source_timezone=TZ_PLUS_7)
    raw_ev = RawEvent(payload=raw.encode("utf-8"), source_ip="192.0.2.10", received_at=received, channel="udp")

    assert normalizer.can_parse(raw_ev) is True
    ev = normalize_raw_event(raw_ev, source_timezone=TZ_PLUS_7)
    assert isinstance(ev, CiscoAlertEvent)
    assert ev.parse_status == "parsed"
    assert ev.parse_error is None
    assert ev.vendor == "cisco"
    assert ev.category == expected_cat
    assert ev.interface == expected_iface
    assert ev.state == expected_state
    assert ev.duplicate_ip == expected_dup
    assert ev.raw_payload == raw
    if "2001:db8::1" in raw:
        assert ev.hostname == "2001:db8::1"
    elif "2001::1" in raw:
        assert ev.hostname == "2001::1"
    elif "::ffff:192.0.2.1" in raw:
        assert ev.hostname == "::ffff:192.0.2.1"


# ---------------------------------------------------------------------------
# 7. Blocker fixes: whitespace fallback qua Consumer & dấu đồng hồ (*, .)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ws_raw", ["   ", "<189>   ", "<189>35:   ", "   \n"])
def test_whitespace_only_payload_returns_fallback_without_index_error(ws_raw: str):
    received = datetime(2026, 12, 14, 14, 0, 0, tzinfo=timezone.utc)
    normalizer = CiscoNormalizer(source_timezone=TZ_PLUS_7)
    raw_ev = RawEvent(
        payload=ws_raw.encode("utf-8"),
        source_ip="192.0.2.10",
        received_at=received,
        channel="udp",
    )

    assert normalizer.can_parse(raw_ev) is False
    ev = parse_cisco_syslog(ws_raw, "192.0.2.10", received_at=received, source_timezone=TZ_PLUS_7)
    assert ev.parse_status == "fallback"
    assert ev.parse_error == "malformed_header"
    assert ev.raw_payload == ws_raw


async def test_udp_consumer_handles_whitespace_then_valid_ios_xr_event():
    received = datetime(2026, 12, 14, 14, 0, 0, tzinfo=timezone.utc)
    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    delivered: list[Event] = []
    done = asyncio.Event()

    async def on_event(_raw: RawEvent, event: Event) -> None:
        delivered.append(event)
        if len(delivered) >= 3:
            done.set()

    consumer = RawEventQueueConsumer(queue=queue, handler=on_event, source_timezone=TZ_PLUS_7)
    await consumer.start()

    valid_raw = (
        "<189>35: n42-11-xrv RP/0/0/CPU0:Dec 14 03:59:37.519 : ifmgr[228]: "
        "%PKT_INFRA-LINK-5-CHANGED : Interface GigabitEthernet0/0/0/0, changed state to Administratively Down"
    )
    try:
        await queue.put(RawEvent(payload=b"   ", source_ip="192.0.2.10", received_at=received, channel="udp"))
        await queue.put(RawEvent(payload=b"<189>   ", source_ip="192.0.2.10", received_at=received, channel="udp"))
        await queue.put(
            RawEvent(
                payload=valid_raw.encode("utf-8"),
                source_ip="192.168.79.130",
                received_at=received,
                channel="udp",
            )
        )
        await asyncio.wait_for(done.wait(), timeout=2.0)
    finally:
        await consumer.stop()

    assert consumer.metrics.handler_errors == 0
    assert consumer.metrics.consumed_total == 3
    assert consumer.metrics.fallback_total == 2
    assert consumer.metrics.parsed_total == 1

    assert delivered[0].parse_status == "fallback"
    assert delivered[0].raw_payload == "   "
    assert delivered[1].parse_status == "fallback"
    assert delivered[1].raw_payload == "<189>   "

    assert isinstance(delivered[2], CiscoAlertEvent)
    assert delivered[2].parse_status == "parsed"
    assert delivered[2].interface == "GigabitEthernet0/0/0/0"
    assert delivered[2].state == "DOWN"
    assert delivered[2].raw_payload == valid_raw


def test_cisco_clock_markers_synced_ntp_lost_and_unsynchronized():
    received = datetime(2026, 12, 14, 14, 0, 0, tzinfo=timezone.utc)
    expected_device_utc = datetime(2026, 12, 13, 20, 59, 37, 519000, tzinfo=timezone.utc)

    # 1. Không có dấu đồng hồ (đồng bộ NTP tin cậy), có đủ năm và offset
    raw_synced = (
        "<189>29: Dec 14 2026 03:59:37.519 +07:00: "
        "%LINK-5-CHANGED: Interface GigabitEthernet0/1, changed state to down"
    )
    ev_synced = parse_cisco_syslog(raw_synced, "192.0.2.20", received_at=received, source_timezone=TZ_PLUS_7)
    assert ev_synced.parse_status == "parsed"
    assert ev_synced.interface == "GigabitEthernet0/1"
    assert ev_synced.state == "DOWN"
    assert ev_synced.timestamp_marker is None
    assert ev_synced.timestamp_inferred is False
    assert ev_synced.timestamp_origin == "PARSED"
    assert ev_synced.event_timestamp == expected_device_utc
    batch_synced = map_alert_event_to_storage_v2(ev_synced)
    assert batch_synced.event_row is not None
    assert batch_synced.event_row["time_status"] == "parsed"
    assert batch_synced.event_row["event_time"] == expected_device_utc
    assert "timestamp_marker" not in batch_synced.event_row["attributes"]

    # 2. Dấu '.' (từng đồng bộ NTP nhưng mất kết nối hiện tại), có đủ năm và offset
    raw_ntp_lost = (
        "<189>29: .Dec 14 2026 03:59:37.519 +07:00: "
        "%LINK-5-CHANGED: Interface GigabitEthernet0/1, changed state to down"
    )
    ev_lost = parse_cisco_syslog(raw_ntp_lost, "192.0.2.20", received_at=received, source_timezone=TZ_PLUS_7)
    assert ev_lost.parse_status == "parsed"
    assert ev_lost.interface == "GigabitEthernet0/1"
    assert ev_lost.state == "DOWN"
    assert ev_lost.raw_payload == raw_ntp_lost
    assert ev_lost.timestamp_marker == "."
    assert ev_lost.timestamp_inferred is True
    assert ev_lost.timestamp_origin == "INFERRED"
    assert ev_lost.event_timestamp == expected_device_utc
    batch_lost = map_alert_event_to_storage_v2(ev_lost)
    assert batch_lost.event_row is not None
    assert batch_lost.event_row["time_status"] == "inferred"
    assert batch_lost.event_row["event_time"] == expected_device_utc
    assert batch_lost.event_row["attributes"]["timestamp_marker"] == "."

    # 3. Dấu '*' (đồng hồ chưa đồng bộ / giờ nguồn không đáng tin), có đủ năm và offset
    raw_unsync = (
        "<189>29: *Dec 14 2026 03:59:37.519 +07:00: "
        "%LINK-5-CHANGED: Interface GigabitEthernet0/1, changed state to down"
    )
    ev_unsync = parse_cisco_syslog(raw_unsync, "192.0.2.20", received_at=received, source_timezone=TZ_PLUS_7)
    assert ev_unsync.parse_status == "parsed"
    assert ev_unsync.interface == "GigabitEthernet0/1"
    assert ev_unsync.state == "DOWN"
    assert ev_unsync.raw_payload == raw_unsync
    assert ev_unsync.timestamp_marker == "*"
    assert ev_unsync.timestamp_inferred is True
    assert ev_unsync.timestamp_origin == "RECEIVED_FALLBACK"
    assert ev_unsync.event_timestamp == received
    batch_unsync = map_alert_event_to_storage_v2(ev_unsync)
    assert batch_unsync.event_row is not None
    assert batch_unsync.event_row["time_status"] == "unknown"
    assert batch_unsync.event_row["event_time"] is None
    assert batch_unsync.event_row["attributes"]["timestamp_marker"] == "*"


def test_event_model_imports_and_deprecated_aliases_parity():
    from app.models.event import AlertEvent as DirectAliasEvent

    # 1. Alias và shim trỏ đúng cùng class, không tạo subclass hoặc bản sao riêng
    assert DirectAliasEvent is Event
    assert PackageEvent is Event
    assert PackageAlertEvent is Event
    assert LegacyEvent is Event
    assert LegacyAlertEvent is Event
    assert PackageCiscoAlertEvent is CiscoAlertEvent
    assert LegacyCiscoAlertEvent is CiscoAlertEvent
    assert LegacyJuniperAlertEvent is JuniperAlertEvent
    assert issubclass(CiscoAlertEvent, Event)
    assert issubclass(JuniperAlertEvent, Event)

    # 2. Parser Cisco trả CiscoAlertEvent (kế thừa Event) và .to_alert_event() giữ parity đủ 17 trường
    received = datetime(2026, 12, 14, 14, 0, 0, tzinfo=timezone.utc)
    raw = (
        "<189>35: n42-11-xrv RP/0/0/CPU0:Dec 14 03:59:37.519 : ifmgr[228]: "
        "%PKT_INFRA-LINK-5-CHANGED : Interface GigabitEthernet0/0/0/0, "
        "changed state to Administratively Down"
    )
    ev = parse_cisco_syslog(raw, "192.0.2.11", received_at=received, source_timezone=TZ_PLUS_7)
    assert isinstance(ev, CiscoAlertEvent)
    assert isinstance(ev, Event)

    base = ev.to_alert_event()
    assert type(base) is Event
    for field_name in Event.model_fields:
        assert getattr(base, field_name) == getattr(ev, field_name)
