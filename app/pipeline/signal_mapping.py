"""Exact operator-approved parser outputs. No inferred vendor mnemonics."""

import os
from functools import lru_cache
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.models.signal_window_rule import valid_subject


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    device_id: UUID
    vendor: str = Field(min_length=1)
    mnemonic: str | None
    message: str = Field(min_length=1, pattern=r"\S")
    scenario: str
    subject: str
    profile: str


@lru_cache(maxsize=1)
def approved_samples(payload):
    index = {}
    for sample in TypeAdapter(list[Sample]).validate_json(payload):
        key = sample.device_id, sample.vendor, sample.mnemonic, sample.message
        fields = sample.model_dump(include={"scenario", "subject", "profile"})
        if key in index or not valid_subject(fields):
            raise ValueError("invalid or ambiguous signal profile")
        if sample.scenario == "power_input_loss" and (sample.vendor != "cisco" or not (sample.mnemonic or "").strip()):
            raise ValueError("power profile requires a Cisco mnemonic")
        index[key] = fields
    return index


def configured_samples():
    return approved_samples(os.getenv("N42_SIGNAL_SAMPLES", "[]"))


def map_signal(event, device_id, channel):
    samples = configured_samples()
    match = samples.get((device_id, event.vendor, event.mnemonic, event.message))
    if match and match["scenario"] == "syn_flood" and channel != "file":
        return None
    return match
