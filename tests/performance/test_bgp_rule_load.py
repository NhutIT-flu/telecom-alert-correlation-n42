import pytest

from tests.performance.bgp_rule_load import scenario


@pytest.mark.parametrize("pattern", ["steady", "burst"])
@pytest.mark.parametrize("boundary", [29, 30, 31])
def test_bgp_load_checks_all_sessions_and_delivery_retries(pattern, boundary):
    result = scenario(pattern, boundary, sessions=12, cycles=2)
    assert result["activations"] == (24 if boundary == 31 else 0)
    assert result["pending_candidates"] == 0
    assert result["delivery_retries"] == 24
