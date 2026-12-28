from datetime import datetime, timezone

import pytest

from app.services.cisco_parser import parse_cisco_syslog


@pytest.mark.parametrize("stamp", ["Dec 27 00:00:00", "2026-12-27T00:00:00Z"])
@pytest.mark.parametrize("suffix,error", [("", "missing_mac"), (", sourced by invalid", "invalid_mac")])
def test_missing_mac_keeps_ip_and_vlan(stamp, suffix, error):
    raw = f"<132>{stamp} nx %IP-4-DUPADDR: Duplicate address 10.10.5.100 on Vlan100{suffix}"
    event = parse_cisco_syslog(raw, received_at=datetime(2026, 12, 27, tzinfo=timezone.utc))
    assert event.duplicate_ip == "10.10.5.100"
    assert event.interface == "Vlan100"
    assert event.mac_address is None
    assert event.parse_status == "partial"
    assert event.parse_error == error
    assert event.raw_payload == raw
    assert event.severity == 4


@pytest.mark.parametrize("mac", ["aabb.ccdd.1234", "aa:bb:cc:dd:12:34", "aa-bb-cc-dd-12-34"])
def test_mac_variants(mac):
    event = parse_cisco_syslog(
        f"<132>2026-12-27T00:00:00Z nx %IP-4-DUPADDR: " f"Duplicate address 10.10.5.100 on Vlan100, sourced by {mac}"
    )
    assert event.parse_status == "parsed"
    assert event.mac_address == mac


def test_malformed_mac_suffix_not_partially_accepted():
    event = parse_cisco_syslog(
        "<132>2026-12-27T00:00:00Z nx %IP-4-DUPADDR: "
        "Duplicate address 10.10.5.100 on Vlan100, sourced by aabb.ccdd.1234.extra"
    )
    assert event.parse_status == "partial"
    assert event.mac_address is None


def test_contradictory_duplicate_address_clauses_do_not_expose_a_group():
    event = parse_cisco_syslog(
        "<132>2026-12-27T00:00:00Z nx %IP-4-DUPADDR: "
        "Duplicate address 10.10.5.100 on Vlan100, sourced by aabb.ccdd.1234; "
        "Duplicate address 10.10.5.200 on Vlan200, sourced by aabb.ccdd.5678"
    )
    assert event.parse_status == "partial"
    assert event.parse_error == "ambiguous_conflict_fields"
    assert event.duplicate_ip is None
    assert event.interface is None
