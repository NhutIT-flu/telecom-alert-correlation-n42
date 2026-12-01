"""Bộ kiểm thử toàn diện cho Juniper vMX/vJunos Syslog Parser (N42-68).

Bao phủ:
- TC-JNP-01..03: Smoke test 2 mẫu mentor Juniper (Confluence 7602179) & parity AlertEvent
- TC-JNP-04..08: Tách ifAdminStatus, đảo thứ tự trường, xuống dòng logic, PRI/timezone, giao năm/nhuận
- TC-JNP-09..11: Thiếu ifName/ifOperStatus, mâu thuẫn mnemonic vs ifOperStatus, fallback không bịa PRI
- TC-JNP-12..15: JuniperNormalizer.can_parse() chặt chẽ, cô lập lỗi, UDP Receiver -> Normalizer, ReDoS
- TC-JNP-16: Corpus >= 200 mẫu có nhãn (AC-02) & kiểm chứng SHA-256 manifest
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

from app.models.alert_event import AlertEvent, JuniperAlertEvent
from app.models.raw_event import RawEvent
from app.receiver.server import SyslogReceiverServer
from app.services.cisco_parser import CiscoNormalizer
from app.services.juniper_parser import JuniperNormalizer, parse_juniper_syslog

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
