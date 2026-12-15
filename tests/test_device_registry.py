from datetime import datetime, timezone
import hashlib
from uuid import uuid4
from types import SimpleNamespace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest
from pydantic import ValidationError

from app.schemas.device_registry import DeviceCreateRequest
from app.pipeline.device_cache import build_snapshot, RejectedUdpTracker


@pytest.mark.parametrize(
    "patch",
    [
        {"hostname": " "},
        {"hostname": "bad host"},
        {"hostname": "127.0.0.1"},
        {"allowed_ips": ["bad-ip"]},
        {"reference_year": True},
        {"clock_margin_ms": True},
        {"clock_margin_ms": 300001},
        {"timezone_name": " "},
        {"channels": ["udp"], "allowed_ips": []},
        {"verified_until": "2026-12-14T00:00:00"},
    ],
)
def test_invalid_device_registration_is_rejected(patch):
    with pytest.raises(ValidationError):
        DeviceCreateRequest.model_validate({"hostname": "lab-sw", "channels": ["api"], **patch})


def registration_row(hostname="lab-sw", **changes):
    device = DeviceCreateRequest(hostname=hostname, allowed_ips=["127.0.0.1"])
    data = device.to_metadata(actor="prototype-admin")
    data.update(changes)
    return {"id": uuid4(), "hostname": hostname, "source_metadata": data, "created_at": datetime.now(timezone.utc)}


def test_normalized_ips_and_nonexpiring_lab_clock():
    device = DeviceCreateRequest(hostname=" lab-sw ", allowed_ips=["127.0.0.1", "127.0.0.1"])
    assert device.hostname == "lab-sw"
    assert device.allowed_ips == ["127.0.0.1"]
    snap = build_snapshot([registration_row()])
    assert snap.clock_proof(datetime.now(timezone.utc)) == (True, 500)
    with pytest.raises(TypeError):
        snap.by_id[uuid4()] = None


def test_disabled_token_stays_indexed_but_not_udp_allowed():
    digest = hashlib.sha256(b"test-token").hexdigest()
    row = registration_row(status="disabled", auth={"token_sha256": digest, "token_prefix": "n42_dev_test"})
    snap = build_snapshot([row])
    assert digest in snap.by_token_hash
    assert not snap.by_active_udp_ip
    assert "127.0.0.1" in snap.disabled_or_non_udp_ips


def test_rejected_udp_tracker_is_bounded_and_has_no_payload():
    tracker = RejectedUdpTracker()
    for i in range(100):
        tracker.record(f"10.10.0.{i}", "unregistered_ip")
    records = tracker.snapshot()
    assert len(records) == 50
    assert all("payload" not in str(record) for record in records)


def test_clock_proof_accepts_valid_leap_day_and_single_digit_day():
    device = next(iter(build_snapshot([registration_row()]).by_id.values()))
    for stamp, instant in [
        ("Feb 29 12:00:00", "2028-02-29T12:00:00+00:00"),
        ("Dec 1 12:00:00", "2026-12-01T12:00:00+00:00"),
    ]:
        assert device.unique_utc_for(
            SimpleNamespace(event_timestamp=datetime.fromisoformat(instant), raw_payload=f"<134>{stamp} lab-sw test")
        )


def test_iana_clock_proof_rejects_nonexistent_and_ambiguous_wall_times():
    try:
        ZoneInfo("America/New_York")
    except ZoneInfoNotFoundError:
        pytest.skip("IANA timezone database is not installed on this Windows host")
    row = registration_row()
    row["source_metadata"]["time_policy"]["timezone_name"] = "America/New_York"
    device = next(iter(build_snapshot([row]).by_id.values()))
    assert (
        device.unique_utc_for(
            SimpleNamespace(
                event_timestamp=datetime.fromisoformat("2026-03-08T07:30:00+00:00"),
                raw_payload="<134>Mar 08 02:30:00 lab-sw test",
            )
        )
        is False
    )
    assert (
        device.unique_utc_for(
            SimpleNamespace(
                event_timestamp=datetime.fromisoformat("2026-11-01T05:30:00+00:00"),
                raw_payload="<134>Nov 01 01:30:00 lab-sw test",
            )
        )
        is False
    )
    assert (
        device.unique_utc_for(
            SimpleNamespace(
                event_timestamp=datetime.fromisoformat("2026-03-08T08:30:00+00:00"),
                raw_payload="<134>Mar 08 04:30:00 lab-sw test",
            )
        )
        is True
    )
