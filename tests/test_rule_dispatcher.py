"""Candidate selection and fan-out have no database side effects."""

from copy import deepcopy
from uuid import UUID

import pytest

from app.services.rule_dispatcher import RuleDispatcher
from app.services.rule_registry import RegistryError
from tests.test_rule_registry import registry, rule_row
from tests.test_correlation_input import projection


def test_five_rules_receive_each_of_100_events_exactly_once():
    rows = [rule_row(number) for number in range(1, 6)]
    dispatcher = RuleDispatcher(registry().load(rows, scope="live"))
    calls = []
    for number in range(100):
        item = projection(event_id=UUID(int=number + 100))
        dispatcher.dispatch(item, lambda candidate, event: calls.append((candidate.rule_id, event.event_id)))
    assert len(calls) == len(set(calls)) == 500


def test_input_missing_for_one_rule_does_not_prevent_visiting_another():
    dispatcher = RuleDispatcher(registry().load([rule_row(1), rule_row(2)], scope="live"))
    calls = []
    item = projection(fields={"interface_state": "DOWN", "interface_layer": "physical"})

    def visit(candidate, event):
        calls.append(candidate.rule_id)
        return "INVALID_FOR_RULE" if candidate.rule_id == UUID(int=1) else "APPLY"

    results = dispatcher.dispatch(item, visit)
    assert len(calls) == len(results) == 2
    assert results == ("INVALID_FOR_RULE", "APPLY")
    assert item.fields == {"interface_state": "DOWN", "interface_layer": "physical"}


def test_owned_retired_revision_receives_recovery_without_new_revision_duplicate():
    old = rule_row(1, enabled=False)
    new = rule_row(2, rule_key=old["rule_key"], version="2")
    dispatcher = RuleDispatcher(registry().load([old, new], scope="live"))
    item = projection(fields={"interface_name": "Gi0/0", "interface_state": "UP", "interface_layer": "physical"})
    owned = dispatcher.candidates(item, owner_rule_ids={old["rule_key"]: old["id"]})
    assert [entry.rule_id for entry in owned] == [old["id"]]
    assert not owned[0].allow_new_group
    fresh = dispatcher.candidates(item)
    assert [entry.rule_id for entry in fresh] == [new["id"]]
    assert fresh[0].allow_new_group


def test_unrelated_scope_type_or_retired_group_without_owner_has_no_candidate():
    dispatcher = RuleDispatcher(registry().load([rule_row(enabled=False)], scope="live"))
    assert dispatcher.candidates(projection()) == ()
    live = RuleDispatcher(registry().load([rule_row()], scope="live"))
    assert live.candidates(projection(event_type="other")) == ()
    assert live.candidates(projection(correlation_scope="replay:00000000-0000-4000-8000-000000000099")) == ()


def test_unknown_or_mismatched_owner_is_an_error_not_fallback():
    row = rule_row()
    dispatcher = RuleDispatcher(registry().load([row, rule_row(2)], scope="live"))
    for owner in (UUID(int=99), UUID(int=2)):
        with pytest.raises(RegistryError):
            dispatcher.candidates(projection(), owner_rule_ids={row["rule_key"]: owner})


def test_visitor_gets_an_isolated_event_copy_for_each_candidate():
    dispatcher = RuleDispatcher(registry().load([rule_row(1), rule_row(2)], scope="live"))
    item = projection()
    original = deepcopy(item.fields)
    observed = []

    def visit(candidate, event):
        observed.append(deepcopy(event.fields))
        event.fields.clear()

    dispatcher.dispatch(item, visit)
    assert observed == [original, original] and item.fields == original


def test_visitor_failure_propagates_for_atomic_caller_rollback():
    dispatcher = RuleDispatcher(registry().load([rule_row()], scope="live"))

    def fail(candidate, event):
        raise RuntimeError("handler execution failed")

    with pytest.raises(RuntimeError, match="execution failed"):
        dispatcher.dispatch(projection(), fail)


def test_trusted_handler_registration_and_multiple_subscriptions_do_not_duplicate_revision():
    from dataclasses import dataclass, replace
    from pydantic import Field
    from app.handlers.link_flap import LinkFlapHandler
    from app.models.rule_config import LinkFlapDefinition
    from app.services.rule_registry import HandlerRegistration, RuleRegistry
    from app.services.handler_contract import RuleResult

    class SyntheticDefinition(LinkFlapDefinition):
        subscribed_event_types: list[str] = Field(min_length=1)

    @dataclass(frozen=True)
    class SyntheticHandler(LinkFlapHandler):
        @property
        def metadata(self):
            return replace(
                super().metadata,
                handler_key="synthetic_test",
                parameter_schema=SyntheticDefinition,
                supported_event_types=("interface_state_change", "synthetic_recovery"),
            )

        def on_event(self, event, state, context):
            if event.event_type == "synthetic_recovery":
                return RuleResult(new_state=state)
            return super().on_event(event, state, context)

    row = rule_row(handler_key="synthetic_test")
    row["definition"]["subscribed_event_types"] = [
        "interface_state_change",
        "synthetic_recovery",
        "interface_state_change",
    ]
    binding = HandlerRegistration(
        "synthetic_test", "1", SyntheticDefinition, lambda definition: SyntheticHandler(), supports_recovery=True
    )
    compiler = RuleRegistry((binding,))
    snapshot = compiler.load([row], scope="live")
    dispatcher = RuleDispatcher(snapshot)
    assert snapshot.rules[0].subscribed_event_types == ("interface_state_change", "synthetic_recovery")
    for event_type in ("interface_state_change", "synthetic_recovery"):
        assert dispatcher.dispatch(projection(event_type=event_type), lambda candidate, event: candidate.rule_id) == (
            row["id"],
        )
    unsupported = deepcopy(row)
    unsupported["id"] = UUID(int=2)
    unsupported["rule_key"] = "unsupported_subscription"
    unsupported["definition"]["subscribed_event_types"] = ["not_supported"]
    with pytest.raises(RegistryError, match="subscription"):
        compiler.load([unsupported], scope="live")
