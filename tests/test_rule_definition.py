from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.models.rule_config import LinkFlapDefinition
from tests.test_rule_registry import rule_row


@pytest.mark.parametrize("field,maximum", [("window_seconds", 86400), ("min_transitions", 10000)])
@pytest.mark.parametrize("value", [0, -1, True, "60", None])
def test_db_definition_rejects_invalid_parameter_types_and_bounds(field, maximum, value):
    definition = deepcopy(rule_row()["definition"])
    definition["parameters"][field] = value
    with pytest.raises(ValidationError):
        LinkFlapDefinition.model_validate(definition)


@pytest.mark.parametrize("field,maximum", [("window_seconds", 86400), ("min_transitions", 10000)])
def test_db_definition_accepts_boundary_and_rejects_excess(field, maximum):
    definition = deepcopy(rule_row()["definition"])
    definition["parameters"][field] = maximum
    assert getattr(LinkFlapDefinition.model_validate(definition).parameters, field) == maximum
    definition["parameters"][field] = maximum + 1
    with pytest.raises(ValidationError):
        LinkFlapDefinition.model_validate(definition)
