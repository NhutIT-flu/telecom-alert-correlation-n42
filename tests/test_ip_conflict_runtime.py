from datetime import timedelta
from uuid import UUID

import pytest

from app.models.correlation_batch import group_for, input_guard
from app.services.correlation_input import classify_rule_input
from app.services.rule_dispatcher import RuleCandidate
from app.services.rule_registry import RuleRegistry, default_registrations
from app.services.revision_owner import RevisionOwner
from tests.test_ip_conflict_core import T0, event
from tests.test_ip_conflict_definition import definition


def rule():
    row = dict(
        id=UUID(int=64),
        rule_key="ip_conflict",
        version="1",
        name="IP Conflict",
        handler_key="ip_conflict",
        handler_revision="1",
        enabled=True,
        activated_at=T0 - timedelta(seconds=1),
        alert_severity=4,
        definition=definition(),
    )
    return RuleRegistry(default_registrations()).load([row], scope="live").rules[0]


def classify(row):
    return classify_rule_input(
        row, rule(), scope="live", source_cutoff=T0 + timedelta(seconds=1000), time_verified=True
    )


def test_registry_and_classifier_accept_missing_mac():
    assert classify(event()).kind == "APPLY"


@pytest.mark.parametrize(
    "name,value,reason",
    [
        ("vrf", None, "MISSING_NETWORK_DOMAIN"),
        ("vlan_id", True, "INVALID_VLAN"),
        ("duplicate_ip", "2001:db8::1", "UNSUPPORTED_IP_VERSION"),
    ],
)
def test_reject_missing_or_invalid_identity(name, value, reason):
    result = classify(event(**{name: value}))
    assert result.kind == "INVALID_FOR_RULE"
    assert result.reason_code == reason


def test_group_identity_and_owner_values_agree():
    accepted = rule()
    group = group_for(RuleCandidate(accepted, True), event())
    import json

    assert dict(group.values) == json.loads(RevisionOwner.group_values(accepted, event()))
    assert dict(group.values)["vlan_id"] == "100"


def test_guard_uses_full_network_identity():
    guard = input_guard(event(), UUID(int=64), "LATE_IP_CONFLICT")
    assert guard["scope_kind"] == "group"
    assert guard["vrf"] == "default"
    assert guard["vlan_id"] == "100"
    assert guard["duplicate_ip"] == "10.10.5.100"
