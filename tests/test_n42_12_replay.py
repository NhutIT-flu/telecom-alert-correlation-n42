from collections import defaultdict
from datetime import datetime, timedelta

import pytest

from tools.n42_12_replay import load_fixture, parse_rows

CASES = load_fixture()["cases"]


@pytest.mark.parametrize("case_id", [key for key in CASES if key.startswith("KB01-")])
def test_kb01_xr_fixture_has_expected_per_group_transitions(case_id):
    case = CASES[case_id]
    groups = defaultdict(list)
    for row in parse_rows(case):
        actual = row["parser_actual"]
        assert actual["parse_status"] == "parsed"
        assert actual["raw_preserved"]
        assert actual["source_ip"] == row["sent"]["source_ip"]
        assert actual["state"] in {"UP", "DOWN"}
        groups[actual["source_ip"], actual["interface"]].append(
            (datetime.fromisoformat(actual["timestamp"]), actual["state"])
        )

    assert len(groups) == (2 if case_id in {"KB01-PORT", "KB01-DEVICE"} else 1)
    exclusive_counts = []
    activation_seconds = []
    for observations in groups.values():
        assert observations == sorted(observations)
        assert observations[0][1] == "UP"
        endpoint = observations[-1][0]
        cutoff = endpoint - timedelta(seconds=60)
        transitions = [at for (_, previous), (at, state) in zip(observations, observations[1:]) if state != previous]
        exclusive_counts.append(sum(at > cutoff for at in transitions))
        if "incident_expected" in case:
            first_qualifying = next(
                (
                    at
                    for at in transitions
                    if sum(at - timedelta(seconds=60) < event <= at for event in transitions) >= 5
                ),
                None,
            )
            if first_qualifying is not None:
                activation_seconds.append(int((first_qualifying - transitions[0]).total_seconds()))
    expected = case["expected_transitions_at_last_event"]
    assert max(exclusive_counts) == expected["exclusive_start"]
    if "incident_expected" in case:
        activation = case["incident_expected"]["create_at_second"]
        assert activation_seconds == ([] if activation is None else [activation])


def test_kb02_scenario_input_is_preserved_when_rfc3164_parser_cannot_parse_it():
    case = CASES["KB02-SCENARIO"]
    (row,) = parse_rows(case)
    actual = row["parser_actual"]
    assert actual["raw"] == row["sent"]["raw"]
    assert {key: actual[key] for key in case["parser_expected"]} == case["parser_expected"]
    assert actual["timestamp_inferred"]


def test_link_flap_continuation_fixture_reaches_threshold_again_after_it_drops_below_five():
    case = CASES["KB01-W60-CONTINUE"]
    times = [datetime.fromisoformat(row["parser_actual"]["timestamp"]) for row in parse_rows(case)]
    transition_times = times[1:]
    first_transition = transition_times[0]
    counts = {
        int((at - first_transition).total_seconds()): sum(
            timedelta(0) <= at - previous < timedelta(seconds=60) for previous in transition_times
        )
        for at in transition_times
    }
    expected = case["incident_expected"]
    assert min(t for t, count in counts.items() if count >= 5) == expected["create_at_second"] == 59
    assert [t for t in counts if t > expected["create_at_second"]] == expected["append_transition_seconds"]
    assert counts[85] == 3
    assert counts[100] == 5


def test_kb02_rfc3164_variant_parses_power_failure():
    case = CASES["KB02-RFC3164"]
    (row,) = parse_rows(case)
    actual = row["parser_actual"]
    assert actual["raw"] == row["sent"]["raw"]
    assert {key: actual[key] for key in case["parser_expected"]} == case["parser_expected"]
