"""Source-time boundary shared by live scheduling and historical replay."""

from dataclasses import replace
from datetime import timedelta


def strictly_before_event(event_time, decision):
    if event_time is None or not decision.timer_allowed:
        return None
    if event_time > decision.source_cutoff:
        return decision
    cutoff = event_time - timedelta(microseconds=1)
    return replace(decision, source_cutoff=cutoff)


def deadline_precedes_event(deadline, event_time):
    return deadline is not None and deadline < event_time
