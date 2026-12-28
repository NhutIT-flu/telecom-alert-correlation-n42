import pytest
from pydantic import ValidationError

from app.models.ip_conflict_rule import IpConflictDefinition


def definition(**parameters):
    return {
        "subscribed_event_types": ["ip_conflict_observation"],
        "group_by": ["device_id", "vrf", "vlan_id", "duplicate_ip"],
        "parameters": {"window_seconds": 60, "threshold_count": 1, **parameters},
        "recovery": {"mode": "quiet_period", "quiet_seconds": 300},
    }


def test_profile_and_strict_parameters():
    value = IpConflictDefinition.model_validate(definition())
    assert value.parameters.window_seconds == 60
    assert value.parameters.threshold_count == 1
    assert value.recovery.quiet_seconds == 300


@pytest.mark.parametrize("parameters", [{"threshold_count": True}, {"window_seconds": 0}, {"extra": 1}])
def test_invalid_parameters(parameters):
    with pytest.raises(ValidationError):
        IpConflictDefinition.model_validate(definition(**parameters))


def test_mac_cannot_be_group_key():
    data = definition()
    data["group_by"].append("mac_address")
    with pytest.raises(ValidationError):
        IpConflictDefinition.model_validate(data)
