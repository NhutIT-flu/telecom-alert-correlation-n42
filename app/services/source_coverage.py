"""Conservative source cutoff from the verified upstream coverage snapshot."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True)
class CoverageSnapshot:
    now_utc: datetime
    safe_received_through: datetime | None
    heartbeat_fresh: bool
    backlog_at_or_before_cutoff: bool
    unresolved_gap: bool
    clock_verified: bool
    clock_margin_ms: int | None
    safe_since: datetime | None = None


@dataclass(frozen=True)
class CutoffDecision:
    source_cutoff: datetime | None
    timer_allowed: bool
    reason_code: str | None = None
    safe_since: datetime | None = None


def advance_source_cutoff(snapshot: CoverageSnapshot, previous_cutoff: datetime | None = None) -> CutoffDecision:
    """Apply the prototype's one shared 3-second reorder delay.

    The caller must obtain the snapshot for one scope atomically. A retained cutoff
    never grants timer permission while current coverage is unsafe.
    """
    for value in (snapshot.now_utc, snapshot.safe_received_through, snapshot.safe_since, previous_cutoff):
        if value is not None and (value.tzinfo is None or value.utcoffset() != timezone.utc.utcoffset(value)):
            raise ValueError("coverage timestamps must be timezone-aware UTC")
    cutoff_received = snapshot.now_utc - timedelta(seconds=3)
    if (
        not snapshot.heartbeat_fresh
        or snapshot.safe_received_through is None
        or snapshot.safe_received_through < cutoff_received
        or snapshot.backlog_at_or_before_cutoff
        or snapshot.unresolved_gap
        or not snapshot.clock_verified
        or snapshot.clock_margin_ms is None
        or type(snapshot.clock_margin_ms) is not int
        or snapshot.clock_margin_ms < 0
    ):
        return CutoffDecision(previous_cutoff, False, "COVERAGE_UNSAFE", snapshot.safe_since)
    candidate = cutoff_received - timedelta(milliseconds=snapshot.clock_margin_ms)
    if previous_cutoff is not None and candidate < previous_cutoff:
        return CutoffDecision(previous_cutoff, False, "COVERAGE_UNSAFE", snapshot.safe_since)
    return CutoffDecision(candidate, True, safe_since=snapshot.safe_since)
