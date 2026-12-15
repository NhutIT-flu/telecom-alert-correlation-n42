"""Post-validate recorded full resource runs and the scoped handoff ledger."""

import json
import xml.etree.ElementTree as ET
from pathlib import Path


def run():
    base = Path("docs/evidence/N42-65")
    probes = {
        name: json.loads((base / f"resource-{name}-py312.json").read_text(encoding="utf-8"))
        for name in ("link-steady", "link-burst", "bgp")
    }
    for name, probe in probes.items():
        assert probe["python"].startswith("3.12.")
        for sample in probe["result"]["snapshots"]:
            # Default json.dumps adds at most one separator space per compact
            # character. Validate every recorded sample conservatively, separately
            # from the actual default-writer formatting measurements.
            assert 2 * sample["checkpoint_json_bytes_max"] <= 262144
            assert sample["process_peak_working_set_bytes"] <= probe["whole_probe_peak_working_set_bytes"]
        if name.startswith("link-"):
            result = probe["result"]
            assert result["maximum_threshold_markers"] == 5000
            assert result["maximum_retained_observations"] == 32000
            assert result["transitions"] == 900000
            assert result["activated_groups"] == result["recovered_groups"] == 1000
            hot = result["snapshots"][1:3]
            assert hot[0]["state_graph_bytes"] == hot[1]["state_graph_bytes"]
            assert result["snapshots"][-1]["threshold_markers"] == 0
        else:
            assert probe["result"]["sessions"] == 1000 and probe["result"]["reports_per_session"] == 512
            assert all(
                row["budget_20001_rejected"] == "HISTORY_OBSERVATION_LIMIT" for row in probe["result"]["rebuilds"]
            )
    ledger = json.loads((base / "rule-handover-checklist.json").read_text(encoding="utf-8"))
    assert len(ledger["tasks"]) == 85
    assert not any(row["rule_scope_applicable"] and not row["rule_portion_complete"] for row in ledger["tasks"])
    lab = json.loads((base / "resource-lab-final-check.json").read_text(encoding="utf-8"))
    assert lab["bgp_enabled"] is False and lab["registry_activation_supported"] is False
    suite = next(ET.parse(base / "resource-rule-regression-py312.xml").getroot().iter("testsuite"))
    assert int(suite.get("tests")) == 524
    assert all(int(suite.get(key, 0)) == 0 for key in ("errors", "failures", "skipped"))
    print("PASS: archived combined numerical evidence verified; use SPLIT_STATUS for current checkout tests")


if __name__ == "__main__":
    run()
