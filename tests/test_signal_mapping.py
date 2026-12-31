import json
from dataclasses import replace

import pytest

from app.models.event import Event
from app.pipeline.signal_mapping import approved_samples
from app.pipeline.storage_mapping import map_normalized_event
from tests.test_normalization_mapping import DEVICE, NOW, raw_event, trusted_context


@pytest.mark.parametrize("scenario,subject", [("power_input_loss", "0/PM0"), ("syn_flood", "192.0.2.1")])
def test_exact_profile_required(monkeypatch, scenario, subject):
    raw = replace(raw_event(b"fixture"), channel="file")
    sample = dict(
        device_id=str(DEVICE),
        scenario=scenario,
        subject=subject,
        profile="fixture-v1",
        vendor="cisco",
        mnemonic="fixture",
        message="fixture",
    )
    event = Event(
        received_at=NOW,
        event_timestamp=NOW,
        source_ip=raw.source_ip,
        hostname="lab-sw",
        vendor="cisco",
        mnemonic="fixture",
        message="fixture",
    )

    def mapped(source=raw, parsed=event):
        return map_normalized_event(source, parsed, context=trusted_context()).event_row

    monkeypatch.delenv("N42_SIGNAL_SAMPLES", raising=False)
    assert mapped()["event_type"] is None
    monkeypatch.setenv("N42_SIGNAL_SAMPLES", json.dumps([sample]))
    assert mapped()["event_type"] == "signal_window_observation"
    assert mapped()["attributes"]["subject"] == subject
    assert mapped()["source_metadata"]["signal_profile"] == "fixture-v1"
    assert mapped(replace(raw, payload_truncated=True))["event_type"] is None
    assert mapped(parsed=event.model_copy(update={"message": "control"}))["event_type"] is None
    assert mapped(parsed=event.model_copy(update={"hostname": "other"}))["event_type"] is None
    if scenario == "syn_flood":
        assert mapped(replace(raw, channel="udp"))["event_type"] is None
    with pytest.raises(ValueError):
        approved_samples(json.dumps([sample, sample]))
    for missing in ("", "unknown", "N/A", None):
        with pytest.raises(ValueError):
            approved_samples(json.dumps([dict(sample, subject=missing)]))


@pytest.mark.parametrize("scenario,hits", [("power_input_loss", 2), ("syn_flood", 1), ("syn_flood", 513)])
def test_reject_invalid_thresholds(scenario, hits):
    from app.models.signal_window_rule import SignalDefinition

    with pytest.raises(ValueError, match="threshold|power requires"):
        SignalDefinition.model_validate(
            {
                "subscribed_event_types": ["signal_window_observation"],
                "group_by": ["device_id", "scenario", "profile", "subject"],
                "parameters": {"scenario": scenario, "threshold_count": hits, "window_seconds": 30},
                "recovery": {"mode": "quiet_period", "quiet_seconds": 120},
            }
        )
