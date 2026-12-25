"""Deployment-owned acceptance policy; wire data cannot authorize a profile."""

import os
from uuid import UUID

LAB_PROFILE = "lab-adjchange-v1"


def lab_devices():
    return frozenset(
        UUID(value.strip()) for value in os.getenv("N42_BGP_LAB_DEVICE_IDS", "").split(",") if value.strip()
    )


def profile_allowed(profile, device_id):
    return profile == LAB_PROFILE and device_id is not None and UUID(str(device_id)) in lab_devices()


def profile_proven(event):
    return (
        profile_allowed(event.source_metadata.get("bgp_profile"), event.device_id)
        and event.source_metadata.get("bgp_profile_verified") is True
    )
