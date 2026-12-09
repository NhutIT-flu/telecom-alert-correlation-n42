import pytest

from tests.performance.correlation_workload import expected_alerts, schedule


@pytest.mark.parametrize("pattern", ["steady", "burst"])
def test_nominal_hour_workload_contains_every_interface_and_transition(pattern):
    groups, transitions = 1000, 900_000
    stream = schedule(groups, transitions, 250, pattern)
    for index in range(groups):
        assert next(stream) == (index + 1, index + 1, 0, "UP")
    for index, (event_id, group, instant, signal) in enumerate(stream):
        cycle, slot = divmod(index, groups)
        assert event_id == groups + index + 1 and group == slot + 1
        assert instant == ((cycle + 1) * 4 if pattern == "burst" else (index + 1) / 250)
        assert signal == ("DOWN" if cycle % 2 == 0 else "UP")
    assert index + 1 == transitions
    assert instant == 3600
    assert expected_alerts(groups, transitions, 5, 250) == 5000
