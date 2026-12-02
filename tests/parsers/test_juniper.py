"""Bộ kiểm thử toàn diện cho Juniper vMX/vJunos Syslog Parser (N42-68).

Bao phủ:
- TC-JNP-01..03: Smoke test 2 mẫu mentor Juniper (Confluence 7602179) & parity AlertEvent
- TC-JNP-04..08: Tách ifAdminStatus, đảo thứ tự trường, xuống dòng logic, PRI/timezone, giao năm/nhuận
- TC-JNP-09..11: Thiếu ifName/ifOperStatus, mâu thuẫn mnemonic vs ifOperStatus, fallback không bịa PRI
- TC-JNP-12..15: JuniperNormalizer.can_parse() chặt chẽ, cô lập lỗi, UDP Receiver -> Normalizer, ReDoS
- TC-JNP-16: Corpus >= 200 mẫu có nhãn (AC-02) & kiểm chứng SHA-256 manifest
- TC-JNP-17..24: Mở rộng ISO-8601, ký tự điều khiển, biên validation, N42-26, N42-70, N42-44, N42-71 (Q13b)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.models.alert_event import AlertEvent, JuniperAlertEvent
from app.models.raw_event import RawEvent
from app.receiver.server import SyslogReceiverServer
from app.services.cisco_parser import CiscoNormalizer
from app.services.juniper_parser import JuniperNormalizer, map_juniper_severity, parse_juniper_syslog

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
TZ_PLUS_7 = timezone(timedelta(hours=7))


def _parse_iso_z(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def _parse_tz(offset_str: str) -> timezone:
    if offset_str in ("UTC", "Z"):
        return timezone.utc
    sign = 1 if offset_str.startswith("+") else -1
    hh, mm = offset_str[1:].split(":")
    return timezone(sign * timedelta(hours=int(hh), minutes=int(mm)))


# ---------------------------------------------------------------------------
# 1. Smoke test mẫu mentor Juniper & Parity DDL AlertEvent (TC-JNP-01..03)
# ---------------------------------------------------------------------------


def test_tc_jnp_01_02_03_mentor_samples_and_ddl_parity():
    rec_down = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    rec_up = datetime(2026, 11, 9, 22, 0, 0, tzinfo=timezone.utc)

    raw_down = (
        "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
    )
    raw_up = (
        "Nov 10 04:40:54.213 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 568, ifAdminStatus up(1), ifOperStatus up(1), ifName ge-2/2/5"
    )

    ev_down = parse_juniper_syslog(raw_down, "192.0.2.20", received_at=rec_down, source_timezone=TZ_PLUS_7)
    ev_up = parse_juniper_syslog(raw_up, "192.0.2.20", received_at=rec_up, source_timezone=TZ_PLUS_7)

    # TC-JNP-03: Kế thừa AlertEvent và rút gọn đúng 17 trường cho bảng events
    assert isinstance(ev_down, JuniperAlertEvent)
    assert isinstance(ev_down, AlertEvent)
    base_event = ev_down.to_alert_event()
    assert type(base_event) is AlertEvent
    assert base_event.facility is None
    assert base_event.severity is None
    assert base_event.vendor == "juniper"
    assert base_event.mnemonic == "DAEMON-4-SNMP_TRAP_LINK_DOWN"
    assert base_event.raw_payload == raw_down

    # TC-JNP-01: Mẫu DOWN ge-3/2/4
    assert ev_down.parse_status == "parsed"
    assert ev_down.parse_error is None
    assert ev_down.vendor == "juniper"
    assert ev_down.hostname == "MX2010_RE0"
    assert ev_down.source_ip == "192.0.2.20"
    assert ev_down.program == "mib2d"
    assert ev_down.mnemonic == "DAEMON-4-SNMP_TRAP_LINK_DOWN"
    assert ev_down.category == "link_status"
    assert ev_down.interface == "ge-3/2/4"
    assert ev_down.state == "DOWN"
    assert ev_down.if_admin_status == "UP"
    assert ev_down.if_index == 1646
    assert ev_down.facility is None
    assert ev_down.severity is None
    assert ev_down.vendor_severity == 4
    assert ev_down.normalized_severity == "WARNING"
    assert ev_down.severity_conflict is False
    assert ev_down.severity_source == "VENDOR"
    assert ev_down.timestamp_inferred is True
    assert ev_down.timestamp_origin == "INFERRED"
    assert ev_down.event_timestamp == datetime(2026, 11, 4, 16, 55, 38, 522000, tzinfo=timezone.utc)
    assert ev_down.received_at == rec_down
    assert ev_down.raw_payload == raw_down

    # TC-JNP-02: Mẫu UP ge-2/2/5 (hai cổng khác nhau trên cùng MX2010_RE0)
    assert ev_up.parse_status == "parsed"
    assert ev_up.hostname == "MX2010_RE0"
    assert ev_up.program == "mib2d"
    assert ev_up.mnemonic == "DAEMON-5-SNMP_TRAP_LINK_UP"
    assert ev_up.interface == "ge-2/2/5"
    assert ev_up.state == "UP"
    assert ev_up.if_admin_status == "UP"
    assert ev_up.if_index == 568
    assert ev_up.facility is None
    assert ev_up.severity is None
    assert ev_up.vendor_severity == 5
    assert ev_up.normalized_severity == "INFO"
    assert ev_up.severity_source == "VENDOR"
    assert ev_up.timestamp_inferred is True
    assert ev_up.event_timestamp == datetime(2026, 11, 9, 21, 40, 54, 213000, tzinfo=timezone.utc)
    assert ev_up.raw_payload == raw_up
    assert ev_down.interface != ev_up.interface


# ---------------------------------------------------------------------------
# 2. Tách ifAdminStatus, đảo thứ tự, xuống dòng logic, PRI & thời gian (TC-JNP-04..08)
# ---------------------------------------------------------------------------


def test_tc_jnp_04_admin_status_isolated_from_oper_status():
    rec = datetime(2026, 11, 11, 1, 20, 0, tzinfo=timezone.utc)

    raw_admin_down_oper_up = (
        "Nov 11 08:15:00.100 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 568, ifAdminStatus down(2), ifOperStatus up(1), ifName ge-2/2/5"
    )
    ev1 = parse_juniper_syslog(raw_admin_down_oper_up, "192.0.2.20", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev1.parse_status == "parsed"
    assert ev1.state == "UP"
    assert ev1.if_admin_status == "DOWN"

    raw_testing = (
        "Nov 11 08:15:05.200 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 569, ifAdminStatus testing(3), ifOperStatus down(2), ifName ge-2/2/6"
    )
    ev2 = parse_juniper_syslog(raw_testing, "192.0.2.20", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev2.parse_status == "parsed"
    assert ev2.state == "DOWN"
    assert ev2.if_admin_status == "TESTING"


def test_tc_jnp_05_reordered_fields_and_interface_variants():
    rec = datetime(2026, 11, 11, 1, 20, 0, tzinfo=timezone.utc)
    variants = [
        ("xe-0/0/1", "down(2)", "DOWN", "DAEMON-4-SNMP_TRAP_LINK_DOWN"),
        ("et-0/0/0", "up(1)", "UP", "DAEMON-5-SNMP_TRAP_LINK_UP"),
        ("ae0", "down(2)", "DOWN", "DAEMON-4-SNMP_TRAP_LINK_DOWN"),
        ("ge-0/0/0.0", "up(1)", "UP", "DAEMON-5-SNMP_TRAP_LINK_UP"),
    ]
    for iface, oper_raw, exp_state, mnem in variants:
        raw = (
            f"Nov 11 08:15:00.100 2026 vmx-core-01 mib2d[2100]: "
            f"%{mnem}: ifName {iface}, ifOperStatus {oper_raw}, ifAdminStatus up(1), ifIndex 701"
        )
        ev = parse_juniper_syslog(raw, "198.51.100.20", received_at=rec, source_timezone=TZ_PLUS_7)
        assert ev.parse_status == "parsed"
        assert ev.interface == iface
        assert ev.state == exp_state
        assert ev.if_admin_status == "UP"
        assert ev.if_index == 701


def test_tc_jnp_06_logical_wrap_and_arbitrary_newline_rejected():
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    raw_wrapped = (
        "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]:\n"
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
    )
    ev = parse_juniper_syslog(raw_wrapped, "192.0.2.20", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev.parse_status == "parsed"
    assert ev.interface == "ge-3/2/4"
    assert ev.state == "DOWN"
    assert ev.raw_payload == raw_wrapped

    bad_newline = (
        "Nov 4 23:55:38.522 2026\nMX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
    )
    ev_bad = parse_juniper_syslog(bad_newline, "192.0.2.20", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_bad.parse_status == "fallback"
    assert ev_bad.parse_error == "malformed_header"

    # Bảo toàn CRLF cuối bản tin và chấp nhận padding 2 khoảng trắng cho ngày 1 chữ số (Nov  4)
    raw_crlf = (
        "Nov  4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4\r\n"
    )
    ev_crlf = parse_juniper_syslog(raw_crlf, "192.0.2.20", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_crlf.parse_status == "parsed"
    assert ev_crlf.interface == "ge-3/2/4"
    assert ev_crlf.raw_payload == raw_crlf

    # Hostname bắt đầu bằng 4 chữ số (2026-core-01) hoặc tiền tố UTC-/Z- không bị nuốt thành năm/múi giờ
    for tricky_host in ("2026-core-01", "UTC-rtr-01", "Z-pe-01"):
        raw_tricky = (
            f"Nov 4 23:55:38.522 {tricky_host} mib2d[11256]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
        )
        ev_tricky = parse_juniper_syslog(raw_tricky, "192.0.2.20", received_at=rec, source_timezone=TZ_PLUS_7)
        assert ev_tricky.parse_status == "parsed", tricky_host
        assert ev_tricky.hostname == tricky_host, tricky_host
        assert ev_tricky.interface == "ge-3/2/4", tricky_host


def test_tc_jnp_07_08_pri_conflict_explicit_tz_and_year_boundaries():
    rec = datetime(2026, 11, 11, 1, 20, 0, tzinfo=timezone.utc)
    raw = (
        "<134>Nov 11 08:15:30.500 2026 +07:00 vjunos-pe-01 mib2d[3200]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 803, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-0/0/3"
    )
    ev = parse_juniper_syslog(raw, "10.10.2.20", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev.parse_status == "parsed"
    assert ev.facility == 16
    assert ev.severity == 6
    assert ev.vendor_severity == 4
    assert ev.severity_conflict is True
    assert ev.severity_source == "PRI"
    assert ev.normalized_severity == "INFO"
    assert ev.timestamp_inferred is False
    assert ev.timestamp_origin == "PARSED"
    assert ev.event_timestamp == datetime(2026, 11, 11, 1, 15, 30, 500000, tzinfo=timezone.utc)

    # Giao năm Dec 31 khi thiếu năm -> nhận ngày Jan 01 năm kế
    raw_dec = (
        "Dec 31 23:59:59.500 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
    )
    rec_jan = datetime(2027, 1, 1, 0, 0, 5, tzinfo=timezone.utc)
    ev_dec = parse_juniper_syslog(raw_dec, "192.0.2.20", received_at=rec_jan, source_timezone=TZ_PLUS_7)
    assert ev_dec.parse_status == "parsed"
    assert ev_dec.event_timestamp == datetime(2026, 12, 31, 16, 59, 59, 500000, tzinfo=timezone.utc)

    # Năm nhuận Feb 29 hợp lệ (2024) và không hợp lệ (2026)
    raw_leap = (
        "Feb 29 00:10:00.000 2024 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 568, ifAdminStatus up(1), ifOperStatus up(1), ifName ge-2/2/5"
    )
    ev_leap = parse_juniper_syslog(
        raw_leap,
        "192.0.2.20",
        received_at=datetime(2024, 3, 1, 0, 0, 0, tzinfo=timezone.utc),
        source_timezone=TZ_PLUS_7,
    )
    assert ev_leap.parse_status == "parsed"
    assert ev_leap.event_timestamp == datetime(2024, 2, 28, 17, 10, 0, tzinfo=timezone.utc)

    raw_non_leap = raw_leap.replace("2024", "2026")
    ev_non_leap = parse_juniper_syslog(
        raw_non_leap,
        "192.0.2.20",
        received_at=datetime(2026, 3, 1, 0, 0, 0, tzinfo=timezone.utc),
        source_timezone=TZ_PLUS_7,
    )
    assert ev_non_leap.parse_status == "fallback"
    assert ev_non_leap.parse_error == "invalid_timestamp"


# ---------------------------------------------------------------------------
# 3. Thiếu trường, mâu thuẫn mnemonic vs ifOperStatus & fallback (TC-JNP-09..11)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_partial",
    [
        (
            "Nov 11 08:15:20.000 2026 vjunos-pe-01 mib2d[3200]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 801, ifAdminStatus up(1), ifOperStatus down(2)"
        ),
        (
            "Nov 11 08:15:20.000 2026 vjunos-pe-01 mib2d[3200]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 801, ifAdminStatus up(1), ifOperStatus down(2), ifName "
        ),
        (
            "Nov 11 08:15:25.000 2026 vjunos-pe-01 mib2d[3200]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 802, ifAdminStatus up(1), ifName et-0/0/0"
        ),
        (
            "Nov 11 08:15:25.000 2026 vjunos-pe-01 mib2d[3200]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 802, ifAdminStatus up(1), ifOperStatus dormant(5), ifName et-0/0/0"
        ),
        (
            "Nov 11 08:15:25.000 2026 vjunos-pe-01 mib2d[3200]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 802, ifAdminStatus up(1), "
            "ifOperStatus up(1), ifOperStatus down(2), ifName et-0/0/0"
        ),
        (
            "Nov 11 08:15:25.000 2026 vjunos-pe-01 mib2d[3200]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 802, ifAdminStatus up(1), "
            "ifOperStatus down(2), ifName et-0/0/0, ifName et-0/0/1"
        ),
    ],
)
def test_tc_jnp_09_missing_or_invalid_interface_or_oper_status(raw_partial: str):
    rec = datetime(2026, 11, 11, 1, 20, 0, tzinfo=timezone.utc)
    ev = parse_juniper_syslog(raw_partial, "10.10.2.20", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev.parse_status == "partial"
    assert ev.parse_error == "missing_interface_or_state"
    assert ev.interface is None
    assert ev.state is None
    assert ev.if_admin_status == "UP"
    assert ev.vendor == "juniper"
    assert ev.raw_payload == raw_partial


def test_tc_jnp_10_mnemonic_and_oper_status_contradiction_returns_partial():
    rec = datetime(2026, 11, 11, 1, 20, 0, tzinfo=timezone.utc)

    raw_down_but_oper_up = (
        "Nov 11 08:15:10.000 2026 vmx-core-01 mib2d[2100]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 701, ifAdminStatus up(1), ifOperStatus up(1), ifName xe-0/0/1"
    )
    ev1 = parse_juniper_syslog(raw_down_but_oper_up, "198.51.100.20", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev1.parse_status == "partial"
    assert ev1.parse_error == "state_mnemonic_mismatch"
    assert ev1.interface == "xe-0/0/1"
    assert ev1.state is None
    assert ev1.if_admin_status == "UP"

    raw_up_but_oper_down = (
        "Nov 11 08:15:15.000 2026 vmx-core-01 mib2d[2100]: "
        "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 701, ifAdminStatus up(1), ifOperStatus down(2), ifName xe-0/0/1"
    )
    ev2 = parse_juniper_syslog(raw_up_but_oper_down, "198.51.100.20", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev2.parse_status == "partial"
    assert ev2.parse_error == "state_mnemonic_mismatch"
    assert ev2.interface == "xe-0/0/1"
    assert ev2.state is None


def test_tc_jnp_11_fallback_cases_do_not_invent_pri_fields():
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    bad_inputs = [
        ("", "empty_input"),
        ("Nov 4 23:55:38.522 2026 MX2010_RE0 " + ("A" * 2100), "payload_too_large"),
        ("<192>Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: x", "invalid_pri"),
        ("<-1>Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: x", "invalid_pri"),
        ("<01>Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: x", "invalid_pri"),
        (
            "<134>Nov 31 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: x",
            "invalid_timestamp",
        ),
        ("Nov 4 25:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: x", "invalid_timestamp"),
        ("Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]:\x00bad", "malformed_header"),
        ("<134>Nov 4 23:55:38.522 2026 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: x", "malformed_header"),
        ("MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: ifName ge-3/2/4", "malformed_header"),
        (
            "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-UNSUPPORTED_EVENT: detail",
            "unsupported_format",
        ),
        (
            "<133>Nov 06 15:25:00 mx960-pe-01 rpd[1234]: BGP_PEER_DOWN: peer 10.10.0.2 state Idle",
            "unsupported_format",
        ),
        (
            "<134>LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: %PKT_INFRA-LINK-3-UPDOWN : x",
            "unsupported_format",
        ),
        (
            "<133>Nov 06 15:20:00 sw-core-uth %LINK-3-UPDOWN: Interface Gi0/1, changed state to down",
            "unsupported_format",
        ),
        ("<131>Nov 06 15:22:00 ne40e %%01DEVM/2/POWER_SUPPLY_FAILED: Power failed", "unsupported_format"),
    ]

    for bad_raw, expected_err in bad_inputs:
        ev = parse_juniper_syslog(bad_raw, "192.0.2.20", received_at=rec, source_timezone=TZ_PLUS_7)
        assert ev.parse_status == "fallback", bad_raw
        assert ev.parse_error == expected_err, bad_raw
        assert ev.vendor == "unknown"
        assert ev.hostname == "192.0.2.20"
        assert ev.facility is None
        assert ev.severity is None
        assert ev.vendor_severity is None
        assert ev.normalized_severity == "UNKNOWN"
        assert ev.severity_source == "UNKNOWN"
        assert ev.severity_conflict is False
        assert ev.timestamp_origin == "RECEIVED_FALLBACK"
        assert ev.raw_payload == bad_raw


# ---------------------------------------------------------------------------
# 4. JuniperNormalizer, cô lập lỗi, tích hợp UDP & ReDoS (TC-JNP-12..15)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "non_juniper_payload",
    [
        b"",
        b"A" * 2100,
        b"\xff\xfe\xfd invalid utf8",
        b"<192>Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: x",
        b"Jan 01 0001 00:00:00.000 +07:00 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: x",
        b"Dec 31 9999 23:00:00.000 -05:00 MX2010_RE0 mib2d[11256]: %DAEMON-5-SNMP_TRAP_LINK_UP: x",
        (
            b"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
            b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
        ),
        b"<133>Nov 06 15:20:00 sw-core-uth %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down",
        b"<131>Nov 06 15:22:00 ne40e-bras-01 %%01DEVM/2/POWER_SUPPLY_FAILED: Power supply module 2 failed",
        b"<34>Nov  3 22:00:00 host-01 sshd[123]: Login failed",
        b"Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-UNSUPPORTED_EVENT: detail",
        b"<133>Nov 06 15:25:00 mx960-pe-01 rpd[1234]: BGP_PEER_DOWN: peer 10.10.0.2 state Idle",
    ],
)
def test_tc_jnp_12_can_parse_rejects_non_juniper_and_invalid_logs(non_juniper_payload: bytes):
    normalizer = JuniperNormalizer(source_timezone=TZ_PLUS_7)
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    raw_ev = RawEvent(
        payload=non_juniper_payload,
        source_ip="192.0.2.20",
        received_at=rec,
        channel="udp",
    )
    assert normalizer.can_parse(raw_ev) is False


def test_tc_jnp_13_normalizer_error_isolation_and_utc_overflow():
    normalizer = JuniperNormalizer(source_timezone=TZ_PLUS_7)
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)

    error_payloads = [
        (
            b"Jan 01 0001 00:00:00.000 +07:00 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: x",
            "invalid_timestamp",
        ),
        (
            b"Dec 31 9999 23:00:00.000 -05:00 MX2010_RE0 mib2d[11256]: %DAEMON-5-SNMP_TRAP_LINK_UP: x",
            "invalid_timestamp",
        ),
        (b"\xff\xfe\xfd", "invalid_encoding"),
        (b"", "empty_input"),
        (b"<199>Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: x", "invalid_pri"),
    ]
    valid_down = RawEvent(
        payload=(
            b"Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
            b"%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
        ),
        source_ip="192.0.2.20",
        received_at=rec,
        channel="udp",
    )

    for bad_payload, exp_err in error_payloads:
        bad_raw = RawEvent(payload=bad_payload, source_ip="192.0.2.20", received_at=rec, channel="udp")
        assert normalizer.can_parse(bad_raw) is False
        ev_bad = normalizer.parse(bad_raw)
        assert ev_bad.parse_status == "fallback"
        assert ev_bad.parse_error == exp_err
        assert ev_bad.facility is None
        assert ev_bad.severity is None

        # Ngay sau mẫu lỗi -> bản tin Juniper hợp lệ vẫn chạy sạch
        assert normalizer.can_parse(valid_down) is True
        ev_ok = normalizer.parse(valid_down)
        assert ev_ok.parse_status == "parsed"
        assert ev_ok.interface == "ge-3/2/4"
        assert ev_ok.state == "DOWN"


def test_tc_jnp_14_contract_boundaries_and_redos_resistance():
    with pytest.raises(TypeError, match="raw must be str"):
        parse_juniper_syslog(b"bytes")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid source_ip"):
        parse_juniper_syslog("Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[1]: %DAEMON-4-X: ok", source_ip="bad-ip")
    with pytest.raises(ValueError, match="timezone-aware"):
        parse_juniper_syslog(
            "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[1]: %DAEMON-4-X: ok",
            received_at=datetime(2026, 11, 4, 17, 0, 0),
        )
    with pytest.raises(TypeError, match="source_timezone must be a tzinfo"):
        parse_juniper_syslog(
            "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[1]: %DAEMON-4-X: ok",
            source_timezone="UTC",  # type: ignore[arg-type]
        )

    adversarial = "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: " + ("A" * 1800)
    start = time.perf_counter()
    ev = parse_juniper_syslog(adversarial, "192.0.2.20", source_timezone=TZ_PLUS_7)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    assert ev.parse_status == "fallback"
    assert elapsed_ms < 100.0, f"Thời gian xử lý bất thường: {elapsed_ms:.2f}ms"


async def test_tc_jnp_15_udp_receiver_to_juniper_normalizer_integration():
    server = SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=100)
    await server.start()
    cisco_norm = CiscoNormalizer(source_timezone=TZ_PLUS_7)
    juniper_norm = JuniperNormalizer(source_timezone=TZ_PLUS_7)

    try:
        payloads = [
            (
                b"Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
                b"%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, "
                b"ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
            ),
            b"bad datagram before valid sample",
            (
                b"Nov 10 04:40:54.213 2026 MX2010_RE0 mib2d[11256]: "
                b"%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 568, ifAdminStatus up(1), ifOperStatus up(1), ifName ge-2/2/5"
            ),
        ]
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for p in payloads:
                sock.sendto(p, ("127.0.0.1", server.bound_port))
        finally:
            sock.close()

        raw_1 = await asyncio.wait_for(server.queue.get(), timeout=2.0)
        raw_bad = await asyncio.wait_for(server.queue.get(), timeout=2.0)
        raw_2 = await asyncio.wait_for(server.queue.get(), timeout=2.0)

        assert cisco_norm.can_parse(raw_1) is False
        assert juniper_norm.can_parse(raw_1) is True
        ev_1 = juniper_norm.parse(raw_1)
        assert ev_1.parse_status == "parsed"
        assert ev_1.interface == "ge-3/2/4"
        assert ev_1.state == "DOWN"

        assert juniper_norm.can_parse(raw_bad) is False
        ev_bad = juniper_norm.parse(raw_bad)
        assert ev_bad.parse_status == "fallback"

        assert cisco_norm.can_parse(raw_2) is False
        assert juniper_norm.can_parse(raw_2) is True
        ev_2 = juniper_norm.parse(raw_2)
        assert ev_2.parse_status == "parsed"
        assert ev_2.interface == "ge-2/2/5"
        assert ev_2.state == "UP"
    finally:
        await server.stop()


# ---------------------------------------------------------------------------
# 5. Kiểm chứng Corpus >= 200 mẫu theo AC-02 & SHA-256 manifest (TC-JNP-16)
# ---------------------------------------------------------------------------


def test_tc_jnp_16_juniper_corpus_manifest_sha256_and_all_fields():
    manifest_path = FIXTURES_DIR / "juniper_corpus_manifest.json"
    assert manifest_path.exists(), "Thiếu manifest corpus Juniper"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["minimum_per_format_ac02"] >= 200
    assert len(manifest["datasets"]) == 1

    ds = manifest["datasets"][0]
    fpath = FIXTURES_DIR / ds["file"]
    assert fpath.exists()
    canonical_bytes = fpath.read_bytes().replace(b"\r\n", b"\n")
    actual_sha = hashlib.sha256(canonical_bytes).hexdigest()
    assert actual_sha == ds["sha256"], f"Sai lệch SHA-256 cho {ds['file']}"
    assert ds["count"] >= 200

    normalizer = JuniperNormalizer(source_timezone=TZ_PLUS_7)
    lines = [line for line in fpath.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) >= 200

    for line in lines:
        item = json.loads(line)
        exp = item["expected"]
        ev = parse_juniper_syslog(
            item["raw"],
            item["source_ip"],
            received_at=_parse_iso_z(item["received_at"]),
            source_timezone=_parse_tz(item["source_timezone"]),
        )

        assert ev.parse_status == exp["parse_status"], item["case_id"]
        assert ev.parse_error == exp["parse_error"], item["case_id"]
        assert ev.vendor == exp["vendor"], item["case_id"]
        assert ev.hostname == exp["hostname"], item["case_id"]
        assert ev.program == exp["program"], item["case_id"]
        assert ev.mnemonic == exp["mnemonic"], item["case_id"]
        assert ev.interface == exp["interface"], item["case_id"]
        assert ev.state == exp["state"], item["case_id"]
        assert ev.if_admin_status == exp["if_admin_status"], item["case_id"]
        assert ev.if_index == exp["if_index"], item["case_id"]
        assert ev.facility == exp["facility"], item["case_id"]
        assert ev.severity == exp["severity"], item["case_id"]
        assert ev.vendor_severity == exp["vendor_severity"], item["case_id"]
        assert ev.normalized_severity == exp["normalized_severity"], item["case_id"]
        assert ev.severity_conflict == exp["severity_conflict"], item["case_id"]
        assert ev.severity_source == exp["severity_source"], item["case_id"]
        assert ev.timestamp_inferred == exp["timestamp_inferred"], item["case_id"]
        assert ev.timestamp_origin == exp["timestamp_origin"], item["case_id"]
        assert ev.event_timestamp == _parse_iso_z(exp["event_timestamp"]), item["case_id"]
        assert ev.category == exp["category"], item["case_id"]
        assert ev.raw_payload == item["raw"], item["case_id"]

        raw_ev = RawEvent(
            payload=item["raw"].encode("utf-8"),
            source_ip=item["source_ip"],
            received_at=_parse_iso_z(item["received_at"]),
            channel="udp",
        )
        assert normalizer.can_parse(raw_ev) is True, item["case_id"]


# ---------------------------------------------------------------------------
# 6. Mở rộng biên thời gian ISO-8601, ký tự điều khiển & payload (TC-JNP-17..19)
# ---------------------------------------------------------------------------


def test_tc_jnp_17_iso_timestamps_tz_tokens_and_invalid_dates():
    rec = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)

    # ISO-8601 có offset tường minh (+07:00) và Z
    raw_iso_plus7 = (
        "2026-11-04T23:55:38.522+07:00 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
    )
    ev_iso = parse_juniper_syslog(raw_iso_plus7, "192.0.2.10", received_at=rec, source_timezone=timezone.utc)
    assert ev_iso.parse_status == "parsed"
    assert ev_iso.timestamp_origin == "PARSED"
    assert ev_iso.timestamp_inferred is False
    assert ev_iso.event_timestamp == datetime(2026, 11, 4, 16, 55, 38, 522000, tzinfo=timezone.utc)

    raw_iso_z = (
        "2026-11-04T23:55:38Z MX2010_RE0 mib2d[11256]: "
        "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 1646, ifAdminStatus up(1), ifOperStatus up(1), ifName ge-3/2/4"
    )
    ev_z = parse_juniper_syslog(raw_iso_z, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_z.parse_status == "parsed"
    assert ev_z.timestamp_origin == "PARSED"
    assert ev_z.timestamp_inferred is False
    assert ev_z.event_timestamp == datetime(2026, 11, 4, 23, 55, 38, tzinfo=timezone.utc)

    # ISO-8601 thiếu offset -> suy theo source_timezone (INFERRED)
    raw_iso_naive = (
        "2026-11-04T23:55:38 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
    )
    ev_naive = parse_juniper_syslog(raw_iso_naive, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_naive.parse_status == "parsed"
    assert ev_naive.timestamp_origin == "INFERRED"
    assert ev_naive.timestamp_inferred is True
    assert ev_naive.event_timestamp == datetime(2026, 11, 4, 16, 55, 38, tzinfo=timezone.utc)

    # ISO-8601 ngày/múi giờ không hợp lệ -> fallback invalid_timestamp
    for bad_iso in (
        "2026-02-29T10:00:00+07:00 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
        "2026-11-04T10:00:00+25:00 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
    ):
        ev_bad = parse_juniper_syslog(bad_iso, "192.0.2.10", received_at=rec)
        assert ev_bad.parse_status == "fallback"
        assert ev_bad.parse_error == "invalid_timestamp"
        assert ev_bad.timestamp_origin == "RECEIVED_FALLBACK"

    # Các token TZ dạng chữ và số hợp lệ trên BSD syslog
    tz_cases = [
        ("UTC", datetime(2026, 11, 4, 23, 55, 38, tzinfo=timezone.utc)),
        ("GMT", datetime(2026, 11, 4, 23, 55, 38, tzinfo=timezone.utc)),
        ("Z", datetime(2026, 11, 4, 23, 55, 38, tzinfo=timezone.utc)),
        ("+07", datetime(2026, 11, 4, 16, 55, 38, tzinfo=timezone.utc)),
        ("+0700", datetime(2026, 11, 4, 16, 55, 38, tzinfo=timezone.utc)),
        ("-05:00", datetime(2026, 11, 5, 4, 55, 38, tzinfo=timezone.utc)),
    ]
    for tok, expected_utc in tz_cases:
        raw_tz = (
            f"Nov  4 23:55:38 2026 {tok} MX2010_RE0 mib2d[11256]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-0/0/1"
        )
        ev_tz = parse_juniper_syslog(raw_tz, "192.0.2.10", received_at=rec)
        assert ev_tz.parse_status == "parsed", tok
        assert ev_tz.timestamp_origin == "PARSED", tok
        assert ev_tz.event_timestamp == expected_utc, tok

    # Trùng năm trước-sau, TZ sai biên (+07:99), ngày 31/11, và 29/02 quanh các năm không nhuận (2025/2026/2027)
    invalid_ts_logs = [
        "Nov 4 23:55:38 2026 +07:99 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
        "Nov 4 2026 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
        "Nov 31 10:00:00 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
        "Feb 29 10:00:00 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
    ]
    for bad_log in invalid_ts_logs:
        ev_bad = parse_juniper_syslog(bad_log, "192.0.2.10", received_at=rec)
        assert ev_bad.parse_status == "fallback"
        assert ev_bad.parse_error == "invalid_timestamp"

    # Tháng không hợp lệ (Foo) nhưng có chữ ký %DAEMON- -> malformed_header
    raw_bad_month = (
        "Foo 4 23:55:38 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1"
    )
    ev_month = parse_juniper_syslog(raw_bad_month, "192.0.2.10", received_at=rec)
    assert ev_month.parse_status == "fallback"
    assert ev_month.parse_error == "malformed_header"


def test_tc_jnp_18_control_chars_trailing_newline_and_unclosed_pri():
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    base = (
        "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
    )

    # Một ký tự '\n' ở cuối vẫn parse bình thường và giữ nguyên raw_payload
    ev_lf = parse_juniper_syslog(base + "\n", "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_lf.parse_status == "parsed"
    assert ev_lf.raw_payload == base + "\n"
    assert ev_lf.interface == "ge-3/2/4"

    # Hai dòng '\n\n' hoặc chứa ký tự điều khiển (< 32) -> fallback malformed_header
    for bad_ctrl in (base + "\n\n", base.replace("ifName", "ifName\t"), base + "\x07", base + "\x1b"):
        ev_ctrl = parse_juniper_syslog(bad_ctrl, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
        assert ev_ctrl.parse_status == "fallback"
        assert ev_ctrl.parse_error == "malformed_header"

    # PRI mở '<' nhưng thiếu '>' -> fallback invalid_pri
    for bad_pri in ("<134" + base, "<134"):
        ev_pri = parse_juniper_syslog(bad_pri, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
        assert ev_pri.parse_status == "fallback"
        assert ev_pri.parse_error == "invalid_pri"

    # Header hợp lệ host proc: nhưng body không theo định dạng %DAEMON-... -> unsupported_format
    raw_non_daemon = "Nov 4 23:55:38 2026 MX2010_RE0 mib2d[11256]: interface flap detected without tag"
    ev_non = parse_juniper_syslog(raw_non_daemon, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_non.parse_status == "fallback"
    assert ev_non.parse_error == "unsupported_format"


def test_tc_jnp_19_payload_ifadmin_ifindex_duplicate_and_whitespace_edges():
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    prefix = "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "

    # ifAdminStatus rỗng, ifIndex không phải số, dấu phẩy rỗng, trường lạ và khoảng trắng bất thường
    raw_weird = (
        prefix + "%DAEMON-4-SNMP_TRAP_LINK_DOWN :  ifIndex abc , ifAdminStatus  , , "
        "ifAlias core-uplink , ifOperStatus  down(2) , ifName  xe-0/0/0  "
    )
    ev_w = parse_juniper_syslog(raw_weird, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_w.parse_status == "parsed"
    assert ev_w.interface == "xe-0/0/0"
    assert ev_w.state == "DOWN"
    assert ev_w.if_admin_status is None
    assert ev_w.if_index is None

    # ifAdminStatus trạng thái không chuẩn (notPresent(6)) và ifIndex âm -> chuẩn hóa hoa, if_index None
    raw_np = (
        prefix + "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex -5, ifAdminStatus notPresent(6), "
        "ifOperStatus down(2), ifName et-0/0/1"
    )
    ev_np = parse_juniper_syslog(raw_np, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_np.parse_status == "parsed"
    assert ev_np.if_admin_status == "NOTPRESENT(6)"
    assert ev_np.if_index is None
    assert ev_np.interface == "et-0/0/1"

    # Lặp khóa ifName hoặc lặp ifOperStatus -> không chọn bừa, hạ partial missing_interface_or_state
    dup_logs = [
        prefix + "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1, ifName ge-0/0/2",
        prefix + "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1, ifName ge-0/0/1",
        prefix + "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifOperStatus up(1), ifName ge-0/0/1",
    ]
    for dup_raw in dup_logs:
        ev_dup = parse_juniper_syslog(dup_raw, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
        assert ev_dup.parse_status == "partial"
        assert ev_dup.parse_error == "missing_interface_or_state"
        assert ev_dup.interface is None
        assert ev_dup.state is None


# ---------------------------------------------------------------------------
# 7. Validation model, biên received_at, can_parse() & N42-26 / N42-62 (TC-JNP-20..22)
# ---------------------------------------------------------------------------


def test_tc_jnp_20_model_validation_received_at_guards_and_severity_fallback():
    assert map_juniper_severity(None, None) == ("UNKNOWN", False, "UNKNOWN")

    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    raw = (
        "<132>Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
    )

    # Mặc định received_at=None dùng UTC hiện tại
    ev_now = parse_juniper_syslog(raw, "192.0.2.10")
    assert ev_now.parse_status == "parsed"
    assert ev_now.received_at.tzinfo == timezone.utc

    # Chuyển về AlertEvent gốc giữ đúng 17 cột DDL; JuniperAlertEvent giữ các trường khớp EventView (N42-62)
    base_ev = ev_now.to_alert_event()
    assert isinstance(base_ev, AlertEvent)
    assert not isinstance(base_ev, JuniperAlertEvent)
    assert set(base_ev.model_dump().keys()) == set(AlertEvent.model_fields.keys())
    assert len(AlertEvent.model_fields) == 17
    for field_name in ("vendor_severity", "timestamp_origin", "interface", "state"):
        assert getattr(ev_now, field_name) is not None

    # Kiểm tra strict int & range validation trên JuniperAlertEvent
    valid_kwargs = ev_now.model_dump()
    for bad_kw in (
        {"if_index": True},
        {"vendor_severity": False},
        {"if_index": "1"},
        {"if_index": -1},
        {"vendor_severity": 8},
        {"unknown_extra_field": "x"},
    ):
        candidate = dict(valid_kwargs)
        candidate.update(bad_kw)
        with pytest.raises((ValidationError, ValueError)):
            JuniperAlertEvent(**candidate)

    # Guards cho received_at và source_timezone trong parse_juniper_syslog
    with pytest.raises(TypeError):
        parse_juniper_syslog(raw, "192.0.2.10", received_at="2026-11-04T17:00:00Z")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        parse_juniper_syslog(raw, "192.0.2.10", received_at=datetime(2026, 11, 4, 17, 0, 0))
    with pytest.raises(ValueError):
        parse_juniper_syslog(raw, "192.0.2.10", received_at=datetime(1, 1, 1, 0, 0, tzinfo=TZ_PLUS_7))
    with pytest.raises(TypeError):
        parse_juniper_syslog(raw, "192.0.2.10", received_at=rec, source_timezone="UTC")  # type: ignore[arg-type]


def test_tc_jnp_21_normalizer_can_parse_rejections_multichannel_and_ipv6():
    rec = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
    normalizer = JuniperNormalizer(source_timezone=TZ_PLUS_7)

    rejected_payloads = [
        "Nov 4 23:55:38 2026 MX2010_RE0 mib2d[11256]: plain message without percent tag",
        (
            "Nov 4 23:55:38 2026 mib2d[11256]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1"
        ),
        "Nov 31 23:55:38 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
        "Feb 29 10:00:00 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
        "<189>Nov 4 23:55:38.522 2026 cisco-sw mib2d[1]: %SYS-5-CONFIG_I: Configured from console",
        "<189>Nov 4 23:55:38 2026 cisco-sw ospfd[1]: %OSPF-5-ADJCHG: Process 1, Nbr 10.10.0.1 FULL to DOWN",
        "<189>Nov 4 23:55:38 2026 cisco-sw bgpd[1]: %BGP-5-ADJCHANGE: neighbor 10.10.0.2 Down",
        "Nov 4 23:55:38 2026 huawei-sw %%01IFNET/4/LINK_STATE(l): Line protocol on interface GE0/0/1 turned down",
        "Nov 4 23:55:38 2026 MX2010_RE0 chassisd[1111]: CHASSISD_SNMP_TRAP10: SNMP trap generated: Fan failed",
        "Nov 4 23:55:38 2026 MX2010_RE0 rpd[2222]: RPD_BGP_NEIGHBOR_STATE_CHANGED: peer 10.10.0.2 state Idle",
        "Nov 4 23:55:38 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMPD_AUTH_FAILURE: bad community",
    ]
    for msg in rejected_payloads:
        raw_ev = RawEvent(payload=msg.encode("utf-8"), source_ip="192.0.2.10", received_at=rec, channel="udp")
        assert normalizer.can_parse(raw_ev) is False, msg

    # Multi-channel (udp, api, file) với IPv6 loopback và ULA riêng tư
    valid_msg = (
        "<132>Nov 4 23:55:38.522 2026 vmx-core-01 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 501, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-0/0/3"
    )
    for ch, ip_addr in (("udp", "::1"), ("api", "fd00:10:10::20"), ("file", "192.0.2.10")):
        raw_ev = RawEvent(payload=valid_msg.encode("utf-8"), source_ip=ip_addr, received_at=rec, channel=ch)
        assert normalizer.can_parse(raw_ev) is True
        ev = normalizer.parse(raw_ev)
        assert ev.parse_status == "parsed"
        assert ev.source_ip == ip_addr
        assert ev.interface == "ge-0/0/3"
        assert ev.state == "DOWN"


def test_tc_jnp_22_n42_26_severity_boundaries_and_f07_a():
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    down_tpl = (
        "<{pri}>Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-{vsev}-{mnem}: ifIndex 1646, ifAdminStatus up(1), ifOperStatus {oper}, ifName ge-3/2/4"
    )

    # Biên dưới <128> (facility=16, severity=0 -> CRITICAL) xung đột vendor=4
    ev_128 = parse_juniper_syslog(
        down_tpl.format(pri=128, vsev=4, mnem="SNMP_TRAP_LINK_DOWN", oper="down(2)"),
        "192.0.2.10",
        received_at=rec,
    )
    assert (ev_128.facility, ev_128.severity, ev_128.vendor_severity) == (16, 0, 4)
    assert (ev_128.normalized_severity, ev_128.severity_conflict, ev_128.severity_source) == (
        "CRITICAL",
        True,
        "PRI",
    )

    # Biên trên <135> (facility=16, severity=7 -> DEBUG) xung đột vendor=5
    ev_135 = parse_juniper_syslog(
        down_tpl.format(pri=135, vsev=5, mnem="SNMP_TRAP_LINK_UP", oper="up(1)"),
        "192.0.2.10",
        received_at=rec,
    )
    assert (ev_135.facility, ev_135.severity, ev_135.vendor_severity) == (16, 7, 5)
    assert (ev_135.normalized_severity, ev_135.severity_conflict, ev_135.severity_source) == ("DEBUG", True, "PRI")

    # Khớp PRI & vendor: <132>/4 và <133>/5 -> severity_conflict False
    ev_132 = parse_juniper_syslog(
        down_tpl.format(pri=132, vsev=4, mnem="SNMP_TRAP_LINK_DOWN", oper="down(2)"),
        "192.0.2.10",
        received_at=rec,
    )
    assert (ev_132.normalized_severity, ev_132.severity_conflict, ev_132.severity_source) == ("WARNING", False, "PRI")

    ev_133 = parse_juniper_syslog(
        down_tpl.format(pri=133, vsev=5, mnem="SNMP_TRAP_LINK_UP", oper="up(1)"),
        "192.0.2.10",
        received_at=rec,
    )
    assert (ev_133.normalized_severity, ev_133.severity_conflict, ev_133.severity_source) == ("INFO", False, "PRI")

    # F07-A: PRI > 191 (<192>) -> fallback invalid_pri, không giữ giá trị từ PRI
    ev_192 = parse_juniper_syslog(
        down_tpl.format(pri=192, vsev=4, mnem="SNMP_TRAP_LINK_DOWN", oper="down(2)"),
        "192.0.2.10",
        received_at=rec,
    )
    assert ev_192.parse_status == "fallback"
    assert ev_192.parse_error == "invalid_pri"
    assert ev_192.facility is None
    assert ev_192.severity is None
    assert ev_192.normalized_severity == "UNKNOWN"
    assert ev_192.severity_source == "UNKNOWN"


# ---------------------------------------------------------------------------
# 8. Kịch bản E2E UDP liên kết N42-70, N42-44 & N42-71 Q13b (TC-JNP-23..24)
# ---------------------------------------------------------------------------


def test_tc_jnp_23_n42_70_duplicate_datagram_and_multi_router_same_port_udp():
    async def _run() -> list[JuniperAlertEvent]:
        normalizer = JuniperNormalizer(source_timezone=TZ_PLUS_7)
        server = SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=100)
        await server.start()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                datagram_r1 = (
                    b"<132>Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
                    b"%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 501, ifAdminStatus up(1), "
                    b"ifOperStatus down(2), ifName ge-0/0/1"
                )
                datagram_r2 = (
                    b"<132>Nov 4 23:55:39.100 2026 vmx-core-02 mib2d[11257]: "
                    b"%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 501, ifAdminStatus up(1), "
                    b"ifOperStatus down(2), ifName ge-0/0/1"
                )
                # Gửi lặp y hệt bản tin datagram_r1 hai lần, sau đó gửi datagram_r2 cùng tên cổng ge-0/0/1
                sock.sendto(datagram_r1, ("127.0.0.1", server.bound_port))
                sock.sendto(datagram_r1, ("127.0.0.1", server.bound_port))
                sock.sendto(datagram_r2, ("127.0.0.1", server.bound_port))
            finally:
                sock.close()

            raws = [await asyncio.wait_for(server.queue.get(), timeout=2.0) for _ in range(3)]
            events: list[JuniperAlertEvent] = []
            for r in raws:
                assert normalizer.can_parse(r) is True
                events.append(normalizer.parse(r))
            return events
        finally:
            await server.stop()

    ev1, ev2, ev3 = asyncio.run(_run())
    # Hai datagram lặp tạo 2 JuniperAlertEvent độc lập (UUID riêng) với metadata chuẩn hóa trùng khớp
    assert ev1.id != ev2.id
    assert (ev1.hostname, ev1.interface, ev1.state, ev1.event_timestamp) == (
        ev2.hostname,
        ev2.interface,
        ev2.state,
        ev2.event_timestamp,
    )
    # Hai router khác nhau dùng cùng tên cổng ge-0/0/1 phân biệt được qua hostname/source_ip
    assert ev1.interface == ev3.interface == "ge-0/0/1"
    assert ev1.hostname == "MX2010_RE0"
    assert ev3.hostname == "vmx-core-02"
    assert ev1.hostname != ev3.hostname

    # Kiểm tra thêm phân biệt nguồn khác IP khi qua normalizer (N42-70 / N42-44 key (hostname, interface))
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    norm = JuniperNormalizer(source_timezone=TZ_PLUS_7)
    r_a = norm.parse(
        RawEvent(payload=ev1.raw_payload.encode("utf-8"), source_ip="192.0.2.20", received_at=rec, channel="udp")
    )
    r_b = norm.parse(
        RawEvent(payload=ev3.raw_payload.encode("utf-8"), source_ip="198.51.100.21", received_at=rec, channel="udp")
    )
    assert (r_a.hostname, r_a.source_ip, r_a.interface) != (r_b.hostname, r_b.source_ip, r_b.interface)


def test_tc_jnp_24_n42_44_and_n42_71_q13b_flap_sequences_over_udp():
    async def _send_sequence(payloads: list[bytes]) -> list[JuniperAlertEvent]:
        normalizer = JuniperNormalizer(source_timezone=TZ_PLUS_7)
        server = SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=100)
        await server.start()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                for p in payloads:
                    sock.sendto(p, ("127.0.0.1", server.bound_port))
            finally:
                sock.close()

            events: list[JuniperAlertEvent] = []
            for _ in range(len(payloads)):
                r = await asyncio.wait_for(server.queue.get(), timeout=2.0)
                assert normalizer.can_parse(r) is True
                events.append(normalizer.parse(r))
            return events
        finally:
            await server.stop()

    # Chuỗi flap D,U,D,U,D,U xen giữa bởi 1 log thiếu ifName (Q13b)
    flap_seq: list[bytes] = []
    for idx, (sec, mnem, oper) in enumerate(
        [
            ("01.100", "SNMP_TRAP_LINK_DOWN", "down(2)"),
            ("02.100", "SNMP_TRAP_LINK_UP", "up(1)"),
            ("03.100", "SNMP_TRAP_LINK_DOWN", "down(2)"),
            ("04.100", "SNMP_TRAP_LINK_UP", "up(1)"),
            ("05.100", "SNMP_TRAP_LINK_DOWN", "down(2)"),
            ("06.100", "SNMP_TRAP_LINK_UP", "up(1)"),
        ]
    ):
        if idx == 3:
            flap_seq.append(
                b"<132>Nov 4 23:55:03.500 2026 MX2010_RE0 mib2d[11256]: "
                b"%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2)"
            )
        vsev = 4 if oper == "down(2)" else 5
        flap_seq.append(
            (
                f"<132>Nov 4 23:55:{sec} 2026 MX2010_RE0 mib2d[11256]: "
                f"%DAEMON-{vsev}-{mnem}: ifIndex 1646, ifAdminStatus up(1), ifOperStatus {oper}, ifName ge-0/0/1"
            ).encode("utf-8")
        )

    events_flap = asyncio.run(_send_sequence(flap_seq))
    assert len(events_flap) == 7

    # Log thiếu ifName (ở vị trí 3) trả partial & interface/state=None theo Q13b
    missing_ev = events_flap[3]
    assert missing_ev.parse_status == "partial"
    assert missing_ev.parse_error == "missing_interface_or_state"
    assert missing_ev.interface is None
    assert missing_ev.state is None

    valid_flaps = [e for e in events_flap if e.parse_status == "parsed"]
    assert len(valid_flaps) == 6
    assert [e.state for e in valid_flaps] == ["DOWN", "UP", "DOWN", "UP", "DOWN", "UP"]
    assert all(e.interface == "ge-0/0/1" for e in valid_flaps)
    assert all(valid_flaps[i].event_timestamp <= valid_flaps[i + 1].event_timestamp for i in range(5))

    # Chuỗi âm tính D,D,D,D,D,D giữ nguyên trạng thái DOWN, không sinh chuyển tiếp UP giả
    steady_seq = [
        (
            f"<132>Nov 4 23:56:0{i}.000 2026 MX2010_RE0 mib2d[11256]: "
            "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1647, ifAdminStatus up(1), ifOperStatus down(2), ifName xe-0/0/2"
        ).encode("utf-8")
        for i in range(6)
    ]
    events_steady = asyncio.run(_send_sequence(steady_seq))
    assert len(events_steady) == 6
    assert all(e.parse_status == "parsed" and e.interface == "xe-0/0/2" and e.state == "DOWN" for e in events_steady)


# ---------------------------------------------------------------------------
# 9. Kiểm thử hồi quy 7 lỗi "test phá" (TC-JNP-25..26)
# ---------------------------------------------------------------------------


def test_tc_jnp_25_adversarial_unicode_ts_wrap_and_duplicate_keys():
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    normalizer = JuniperNormalizer(source_timezone=TZ_PLUS_7)

    # 1) ifIndex chứa ký tự số Unicode ('²', '³', '٢') không được làm crash parse()
    for bad_idx in ("²", "³", "٢"):
        raw_uni = (
            "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
            f"%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex {bad_idx}, ifAdminStatus up(1), "
            "ifOperStatus down(2), ifName ge-3/2/4"
        )
        raw_ev = RawEvent(payload=raw_uni.encode("utf-8"), source_ip="192.0.2.10", received_at=rec, channel="udp")
        assert normalizer.can_parse(raw_ev) is True
        ev_uni = normalizer.parse(raw_ev)
        assert ev_uni.parse_status == "parsed"
        assert ev_uni.if_index is None
        assert ev_uni.interface == "ge-3/2/4"
        assert ev_uni.state == "DOWN"

    # 2) Cắt dở phần thập phân > 6 chữ số hoặc timestamp dính liền hostname -> fail invalid_timestamp
    for bad_frac_or_glued in (
        "Nov 4 23:55:38.5221234 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
        "Nov 4 23:55:38.5221234 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
        "Nov 4 23:55:38.522MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
        "Nov 4 23:55:38MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifOperStatus down(2), ifName ge-0/0/1",
    ):
        ev_frac = parse_juniper_syslog(bad_frac_or_glued, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
        assert ev_frac.parse_status == "fallback", bad_frac_or_glued
        assert ev_frac.parse_error == "invalid_timestamp", bad_frac_or_glued
        assert ev_frac.hostname == "192.0.2.10"

    # 3) Năm đứng sau giờ ngoài 1900-2099: tràn UTC -> invalid_timestamp; thiếu host -> không cướp năm làm host
    ev_0001 = parse_juniper_syslog(
        "Jan 01 00:00:00.000 0001 +07:00 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifName ge-0/0/1, ifOperStatus down(2)",
        "192.0.2.10",
        received_at=rec,
    )
    assert ev_0001.parse_status == "fallback"
    assert ev_0001.parse_error == "invalid_timestamp"

    ev_2100_no_host = parse_juniper_syslog(
        "Nov 4 23:55:38 2100 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: ifName ge-0/0/1, ifOperStatus down(2)",
        "192.0.2.10",
        received_at=rec,
    )
    assert ev_2100_no_host.parse_status == "fallback"
    assert ev_2100_no_host.parse_error == "malformed_header"
    assert ev_2100_no_host.hostname == "192.0.2.10"

    ev_1899 = parse_juniper_syslog(
        "Nov 4 23:55:38 1899 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifName ge-0/0/1, ifOperStatus down(2)",
        "192.0.2.10",
        received_at=rec,
        source_timezone=TZ_PLUS_7,
    )
    assert ev_1899.parse_status == "parsed"
    assert ev_1899.hostname == "MX2010_RE0"
    assert ev_1899.event_timestamp.year == 1899

    # 4) Xuống dòng logic có khoảng trắng trước dấu ':' sau mnemonic
    raw_wrap_space = (
        "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]:\n"
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN : ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
    )
    raw_wrap_ev = RawEvent(
        payload=raw_wrap_space.encode("utf-8"), source_ip="192.0.2.10", received_at=rec, channel="udp"
    )
    assert normalizer.can_parse(raw_wrap_ev) is True
    ev_wrap = normalizer.parse(raw_wrap_ev)
    assert ev_wrap.parse_status == "parsed"
    assert ev_wrap.interface == "ge-3/2/4"
    assert ev_wrap.state == "DOWN"

    # 5) Lặp khóa ifIndex / ifAdminStatus không âm thầm ghi đè giá trị trước
    raw_dup_meta = (
        "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 10, ifIndex 20, "
        "ifAdminStatus up(1), ifAdminStatus down(2), ifOperStatus down(2), ifName ge-0/0/1"
    )
    ev_dup = parse_juniper_syslog(raw_dup_meta, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_dup.parse_status == "parsed"
    assert ev_dup.if_index is None
    assert ev_dup.if_admin_status is None

    raw_dup_empty_admin = (
        "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 10, ifAdminStatus up(1), ifAdminStatus , "
        "ifOperStatus down(2), ifName ge-0/0/1"
    )
    ev_dup_empty = parse_juniper_syslog(raw_dup_empty_admin, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
    assert ev_dup_empty.if_admin_status is None


def test_tc_jnp_26_oversize_bad_utf8_non_juniper_markers_and_iface_boundaries():
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    normalizer = JuniperNormalizer(source_timezone=TZ_PLUS_7)

    # 6) Payload lỗi UTF-8 vượt 2048 byte phải bị chặn thành payload_too_large trước khi decode toàn bộ
    oversized_bad_utf8 = RawEvent(payload=b"\xff" * 4096, source_ip="192.0.2.10", received_at=rec, channel="udp")
    assert normalizer.can_parse(oversized_bad_utf8) is False
    ev_over = normalizer.parse(oversized_bad_utf8)
    assert ev_over.parse_status == "fallback"
    assert ev_over.parse_error == "payload_too_large"
    assert len(ev_over.raw_payload) <= 2048

    # 7a) Huawei có timestamp phía trước & IOS XR node-id vẫn bị nhận diện là non-Juniper -> unsupported_format
    for non_jnp in (
        "<131>Nov 31 15:22:00 ne40e-bras-01 %%01IFNET/4/LINK_STATE(l): interface GE0/0/1 turned down",
        "<189>Nov 4 23:55:38 2026 RP/0/RP0/CPU0: %LINK-3-UPDOWN: interface GigabitEthernet0/0/0/1, down",
    ):
        raw_non = RawEvent(payload=non_jnp.encode("utf-8"), source_ip="192.0.2.10", received_at=rec, channel="udp")
        assert normalizer.can_parse(raw_non) is False
        ev_non = normalizer.parse(raw_non)
        assert ev_non.parse_status == "fallback"
        assert ev_non.parse_error == "unsupported_format"

    # 7b) Juniper hợp lệ có chuỗi giống %IP-4-DUPADDR bên trong mô tả ifAlias -> không bị chặn nhầm
    raw_ifalias_trap = (
        "<132>Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1646, ifAlias peer-%IP-4-DUPADDR-warn, "
        "ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
    )
    raw_ifalias_ev = RawEvent(
        payload=raw_ifalias_trap.encode("utf-8"), source_ip="192.0.2.10", received_at=rec, channel="udp"
    )
    assert normalizer.can_parse(raw_ifalias_ev) is True
    ev_alias = normalizer.parse(raw_ifalias_ev)
    assert ev_alias.parse_status == "parsed"
    assert ev_alias.interface == "ge-3/2/4"
    assert ev_alias.state == "DOWN"

    # 7c) RE_IFACE_NAME chặn dấu chấm/gạch/slash lặp hoặc ở cuối tên cổng, vẫn nhận tên hợp lệ (xe-0/0/0:0)
    for bad_iface in ("ge-3/2/4..///", "ge-0/0/1.", "et-0/0/0-", "ge--0/0/1", "a/"):
        raw_bad_if = (
            "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
            f"%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 1, ifAdminStatus up(1), ifOperStatus down(2), ifName {bad_iface}"
        )
        ev_bad_if = parse_juniper_syslog(raw_bad_if, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
        assert ev_bad_if.parse_status == "partial", bad_iface
        assert ev_bad_if.parse_error == "missing_interface_or_state", bad_iface
        assert ev_bad_if.interface is None
        assert ev_bad_if.state is None

    ev_chan = parse_juniper_syslog(
        "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
        "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 10, ifAdminStatus up(1), ifOperStatus up(1), ifName xe-0/0/0:0",
        "192.0.2.10",
        received_at=rec,
        source_timezone=TZ_PLUS_7,
    )
    assert ev_chan.parse_status == "parsed"
    assert ev_chan.interface == "xe-0/0/0:0"
    assert ev_chan.state == "UP"


def test_tc_jnp_27_repeated_mandatory_fields_with_invalid_syntax():
    rec = datetime(2026, 11, 4, 17, 0, 0, tzinfo=timezone.utc)
    prefix = "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: "

    # Lặp trường bắt buộc (ifName hoặc ifOperStatus) trong đó có giá trị sai cú pháp / chứa khoảng trắng / sai dấu tách
    repeated_malformed_cases = [
        prefix + "ifIndex 1646, ifOperStatus down(2), ifName ge-3/2/4, ifName bad port",
        prefix + "ifIndex 1646, ifOperStatus down(2), ifName bad port, ifName ge-3/2/4",
        prefix + "ifIndex 1646, ifOperStatus down(2), ifName ge-3/2/4, ifName=ge-2/2/5",
        prefix + "ifIndex 1646, ifOperStatus down(2), ifName ge-3/2/4, ifName:bad",
        prefix + "ifIndex 1646, ifOperStatus down(2), ifName ge-3/2/4, ifName",
        prefix + "ifIndex 1646, ifOperStatus down(2), ifName ge-3/2/4, ifName xe-0/0/1; extra",
        prefix + "ifIndex 1646, ifOperStatus down(2), ifOperStatus up (1), ifName ge-3/2/4",
        prefix + "ifIndex 1646, ifOperStatus down (2), ifOperStatus down(2), ifName ge-3/2/4",
        prefix + "ifIndex 1646, ifOperStatus down(2), ifOperStatus=up(1), ifName ge-3/2/4",
        prefix + "ifIndex 1646, ifOperStatus down(2), ifOperStatus, ifName ge-3/2/4",
    ]
    for raw_bad in repeated_malformed_cases:
        ev = parse_juniper_syslog(raw_bad, "192.0.2.10", received_at=rec, source_timezone=TZ_PLUS_7)
        assert ev.parse_status == "partial", raw_bad
        assert ev.parse_error == "missing_interface_or_state", raw_bad
        assert ev.interface is None, raw_bad
        assert ev.state is None, raw_bad

    # Khóa lạ có tiền tố giống (ifName_backup) không bị nhầm là lặp ifName
    ev_other_key = parse_juniper_syslog(
        prefix + "ifIndex 1646, ifName_backup xe-0/0/1, ifOperStatus down(2), ifName ge-3/2/4",
        "192.0.2.10",
        received_at=rec,
        source_timezone=TZ_PLUS_7,
    )
    assert ev_other_key.parse_status == "parsed"
    assert ev_other_key.interface == "ge-3/2/4"
    assert ev_other_key.state == "DOWN"

    # Lặp ifIndex / ifAdminStatus với giá trị thứ hai có khoảng trắng hoặc sai dấu '=' -> hạ về None
    ev_meta_dup = parse_juniper_syslog(
        prefix + "ifIndex 10, ifIndex 20 extra, ifAdminStatus up(1), ifAdminStatus=down(2), "
        "ifOperStatus down(2), ifName ge-3/2/4",
        "192.0.2.10",
        received_at=rec,
        source_timezone=TZ_PLUS_7,
    )
    assert ev_meta_dup.parse_status == "parsed"
    assert ev_meta_dup.if_index is None
    assert ev_meta_dup.if_admin_status is None
