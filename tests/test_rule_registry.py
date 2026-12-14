"""Registry validates whole snapshots before publication to the worker."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from uuid import UUID

import pytest

from app.services.rule_registry import RegistryError, RuleRegistry, default_registrations

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)


def rule_row(number=1, **changes):
    row = {
        "id": UUID(int=number),
        "rule_key": f"link_flap_{number}",
        "version": "1",
        "name": "synthetic rule",
        "handler_key": "link_flap",
        "handler_revision": "1",
        "enabled": True,
        "activated_at": NOW,
        "alert_severity": 4,
        "definition": {
            "subscribed_event_types": ["interface_state_change"],
            "group_by": ["device_id", "interface_name"],
            "parameters": {"window_seconds": 60, "min_transitions": 5, "interface_layer": "physical"},
            "recovery": {"mode": "quiet_period", "quiet_seconds": 60},
        },
    }
    row.update(changes)
    return row


def registry():
    return RuleRegistry(default_registrations())


def test_candidate_can_be_rejected_by_owner_without_mutating_live_registry():
    live = registry()
    old = live.load([rule_row()], scope="live")
    candidate = live.stage([rule_row(), rule_row(2)], scope="live")
    assert len(candidate.snapshot.rules) == 2
    assert live.snapshot is old
    assert len(live._seen) == 1
    assert len(live._activated) == 1
    # The owner check can reject candidate without a rollback of live internals.
    bad = rule_row(2)
    bad["definition"]["parameters"]["min_transitions"] = 0
    with pytest.raises(RegistryError):
        live.stage([rule_row(), bad], scope="live")
    assert live.snapshot is old


def test_two_definitions_share_algorithm_but_have_independent_configuration():
    first, second = rule_row(1), rule_row(2)
    second["definition"]["parameters"]["min_transitions"] = 2
    snapshot = registry().load([first, second], scope="live")
    assert len(snapshot.rules) == 2
    assert snapshot.rules[0].handler.min_transitions == 5
    assert snapshot.rules[1].handler.min_transitions == 2
    assert type(snapshot.rules[0].handler) is type(snapshot.rules[1].handler)
    first["definition"]["parameters"]["min_transitions"] = 99
    assert snapshot.rules[0].definition["parameters"]["min_transitions"] == 5
    copy = snapshot.rules[0].definition
    copy["parameters"]["min_transitions"] = 88
    assert snapshot.rules[0].handler.min_transitions == 5
    with pytest.raises(FrozenInstanceError):
        snapshot.rules[0].enabled = False


BAD_CASES = [
    ("parameters.window_seconds", 0),
    ("parameters.window_seconds", True),
    ("parameters.window_seconds", "60"),
    ("parameters.window_seconds", 86401),
    ("parameters.min_transitions", 0),
    ("parameters.min_transitions", False),
    ("parameters.min_transitions", "5"),
    ("parameters.min_transitions", 10001),
    ("parameters.interface_layer", "unknown"),
    ("recovery.mode", "immediate"),
    ("recovery.quiet_seconds", 0),
    ("recovery.quiet_seconds", True),
    ("recovery", None),
    ("subscribed_event_types", ["unknown"]),
    ("subscribed_event_types", []),
    ("group_by", ["hostname", "interface_name"]),
    ("group_by", ["device_id", "device_id"]),
    ("parameters.unexpected", 1),
    ("unexpected", "arbitrary"),
    ("parameters", {}),
]


@pytest.mark.parametrize("path,value", BAD_CASES)
def test_invalid_definition_cannot_publish_part_of_a_snapshot(path, value):
    compiler = registry()
    original = compiler.load([rule_row()], scope="live")
    bad = rule_row(2)
    target = bad["definition"]
    keys = path.split(".")
    for key in keys[:-1]:
        target = target[key]
    target[keys[-1]] = value
    with pytest.raises(RegistryError):
        compiler.load([rule_row(), bad], scope="live")
    assert compiler.snapshot is original


@pytest.mark.parametrize(
    "changes",
    [
        {"handler_key": "os.system"},
        {"handler_revision": "missing"},
        {"version": ""},
        {"activated_at": None},
        {"activated_at": NOW.replace(tzinfo=None)},
        {"alert_severity": True},
        {"alert_severity": 8},
        {"enabled": "true"},
    ],
)
def test_rejects_invalid_publication_envelope(changes):
    with pytest.raises(RegistryError):
        registry().load([rule_row(**changes)], scope="live")


def test_rejects_content_change_without_new_version_and_retains_old_revision():
    compiler = registry()
    first = rule_row()
    compiler.load([first], scope="live")
    changed = deepcopy(first)
    changed["definition"]["parameters"]["min_transitions"] = 2
    with pytest.raises(RegistryError, match="immutable"):
        compiler.load([changed], scope="live")
    old = rule_row(enabled=False)
    new = rule_row(2, rule_key=old["rule_key"], version="2")
    snapshot = compiler.load([old, new], scope="live")
    assert len(snapshot.rules) == 2
    assert snapshot.by_id(old["id"]).handler.min_transitions == 5


def test_unknown_disabled_draft_is_not_executable_or_substituted_for_required_revision():
    draft = rule_row(enabled=False, activated_at=None, handler_key="unassigned", definition={})
    compiler = registry()
    snapshot = compiler.load([draft], scope="live")
    assert not snapshot.rules and len(snapshot.drafts) == 1
    with pytest.raises(RegistryError):
        compiler.load([draft], scope="live", required_rule_ids=(draft["id"],))


def test_missing_required_revision_and_multiple_enabled_revisions_fail_closed():
    with pytest.raises(RegistryError, match="required"):
        registry().load([rule_row()], scope="live", required_rule_ids=(UUID(int=99),))
    with pytest.raises(RegistryError):
        registry().load([rule_row(), rule_row(2, rule_key="link_flap_1", version="2")], scope="live")


def test_duplicate_identical_rows_deduplicate_but_conflicting_ids_do_not():
    row = rule_row()
    assert len(registry().load([row, deepcopy(row)], scope="live").rules) == 1
    with pytest.raises(RegistryError):
        registry().load([row, rule_row(2, rule_key=row["rule_key"])], scope="live")


def test_metadata_registration_cannot_be_shadowed():
    binding = default_registrations()[0]
    with pytest.raises(RegistryError):
        RuleRegistry((binding, binding))


def test_published_revision_cannot_lose_activation_or_reappear_as_draft():
    compiler = registry()
    original = compiler.load([rule_row()], scope="live")
    with pytest.raises(RegistryError):
        compiler.load([rule_row(enabled=False, activated_at=None)], scope="live")
    assert compiler.snapshot is original


def test_published_id_cannot_be_reassigned_to_another_logical_rule():
    compiler = registry()
    original = compiler.load([rule_row()], scope="live")
    with pytest.raises(RegistryError, match="immutable"):
        compiler.load([rule_row(rule_key="renamed_rule")], scope="live")
    assert compiler.snapshot is original


def test_stage_initializes_new_mutable_attributes_independently():
    class ExtendedRegistry(RuleRegistry):
        def __init__(self, registrations):
            super().__init__(registrations)
            self.validation_notes = []

        def load(self, rows, **kwargs):
            self.validation_notes.append("validated")
            return super().load(rows, **kwargs)

    live = ExtendedRegistry(default_registrations())
    original = live.load([rule_row()], scope="live")
    candidate = live.stage([rule_row(), rule_row(2)], scope="live")
    assert live.validation_notes == ["validated"]
    assert candidate.validation_notes == ["validated"]
    assert live.snapshot is original
    candidate._seen.clear()
    candidate._activated.clear()
    candidate._contents.clear()
    assert len(live._seen) == len(live._activated) == len(live._contents) == 1
