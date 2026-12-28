import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from app.models.raw_event import RawEvent
from app.pipeline.ip_conflict_mapping import load_network_domains
from app.pipeline.source_context import SourceContext
from app.pipeline.storage_mapping import map_normalized_event
from app.receiver.consumer import normalize_raw_event

DEVICE = UUID(int=1)
NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)


def domains(tmp_path, entries=None):
    path = tmp_path / "network.json"
    path.write_text(
        json.dumps(
            {
                "version": "lab-1",
                "reference": "synthetic-review",
                "entries": entries or [{"device_id": str(DEVICE), "vlan_id": 100, "vrf": "default"}],
            }
        ),
        encoding="utf-8",
    )
    return load_network_domains(str(path))


def mapped(tmp_path, suffix=", sourced by aabb.ccdd.1234", *, vlan="Vlan100", with_domains=True):
    message = f"<132>{NOW.isoformat()} nexus-dc-01 %IP-4-DUPADDR: Duplicate address 10.10.5.100 on {vlan}{suffix}"
    raw = RawEvent(message.encode(), "192.0.2.30", NOW, "udp")
    event = normalize_raw_event(raw)
    context = SourceContext(
        device_id=DEVICE,
        hostname="nexus-dc-01",
        reference="fixture",
        clock_margin_ms=0,
        verified_until=NOW + timedelta(hours=1),
    )
    result = map_normalized_event(
        raw, event, context=context, network_domains=domains(tmp_path) if with_domains else load_network_domains(None)
    )
    return event, result


def test_kb04_projection(tmp_path):
    _, result = mapped(tmp_path)
    assert result.event_row["event_type"] == "ip_conflict_observation"
    assert result.event_row["attributes"] == {
        "duplicate_ip": "10.10.5.100",
        "vlan_id": 100,
        "vrf": "default",
        "mac_address": "aabbccdd1234",
    }
    assert result.event_row["source_metadata"]["network_domain_version"] == "lab-1"


def test_no_implicit_default_vrf(tmp_path):
    _, result = mapped(tmp_path, with_domains=False)
    assert "vrf" not in result.event_row["attributes"]
    assert "MISSING_NETWORK_DOMAIN" in result.diagnostics


def test_other_vlan_does_not_reuse_mapping(tmp_path):
    _, result = mapped(tmp_path, vlan="Vlan200")
    assert result.event_row["attributes"]["vlan_id"] == 200
    assert "vrf" not in result.event_row["attributes"]


def test_ambiguous_and_untyped_inventory_rejected(tmp_path):
    with pytest.raises(ValueError):
        domains(tmp_path, [{"device_id": str(DEVICE), "vlan_id": 100, "vrf": name} for name in ("A", "B")])
    with pytest.raises(ValueError):
        domains(tmp_path, [{"device_id": str(DEVICE), "vlan_id": True, "vrf": "default"}])


def test_snapshot_is_immutable(tmp_path):
    snapshot = domains(tmp_path)
    with pytest.raises(TypeError):
        snapshot.entries[(DEVICE, 100)] = "wrong"
