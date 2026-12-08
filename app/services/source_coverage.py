"""Conservative source cutoff from the verified upstream coverage snapshot."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

REORDER_DELAY = timedelta(seconds=3)


@dataclass(frozen=True)
class CoverageStamp:
    scope: str
    component: str
    signature: str


def utc_instant(value):
    if not isinstance(value, str):
        return None
    try:
        instant = datetime.fromisoformat(value)
    except ValueError:
        return None
    return instant if instant.utcoffset() == timedelta(0) else None


def upstream_receipt_blocks(receipt, cutoff):
    """Fail closed unless every in-flight locator is proven newer than cutoff."""
    if receipt is None:
        return False
    locators = receipt.get("event_locators") if isinstance(receipt, dict) else None
    if not isinstance(locators, list) or not locators:
        return True
    for locator in locators:
        if not isinstance(locator, dict):
            return True
        try:
            UUID(locator.get("event_id"))
        except (ValueError, TypeError, AttributeError):
            return True
        stamp = utc_instant(locator.get("received_at"))
        if stamp is None or stamp <= cutoff:
            return True
    return False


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
    gap_epoch: int = 0
    upstream_inflight: bool = False
    stamp: CoverageStamp | None = None


@dataclass(frozen=True)
class CutoffDecision:
    source_cutoff: datetime | None
    timer_allowed: bool
    reason_code: str | None = None
    safe_since: datetime | None = None
    gap_epoch: int = 0
    stamp: CoverageStamp | None = None


def advance_source_cutoff(snapshot: CoverageSnapshot, previous_cutoff: datetime | None = None) -> CutoffDecision:
    """Apply the prototype's one shared 3-second reorder delay.

    The caller must obtain the snapshot for one scope atomically. A retained cutoff
    never grants timer permission while current coverage is unsafe.
    """
    for value in (snapshot.now_utc, snapshot.safe_received_through, snapshot.safe_since, previous_cutoff):
        if value is not None and (value.tzinfo is None or value.utcoffset() != timezone.utc.utcoffset(value)):
            raise ValueError("coverage timestamps must be timezone-aware UTC")
    cutoff_received = snapshot.now_utc - REORDER_DELAY

    def unsafe(reason="COVERAGE_UNSAFE"):
        return CutoffDecision(previous_cutoff, False, reason, snapshot.safe_since, snapshot.gap_epoch)

    if snapshot.upstream_inflight:
        return unsafe("UPSTREAM_RECEIPT_PENDING")
    if (
        not snapshot.heartbeat_fresh
        or snapshot.safe_received_through is None
        or snapshot.safe_received_through < cutoff_received
        or snapshot.safe_received_through > snapshot.now_utc
        or snapshot.backlog_at_or_before_cutoff
        or snapshot.unresolved_gap
        or not snapshot.clock_verified
        or snapshot.clock_margin_ms is None
        or type(snapshot.clock_margin_ms) is not int
        or snapshot.clock_margin_ms < 0
        or type(snapshot.gap_epoch) is not int
        or snapshot.gap_epoch < 0
        or ((snapshot.stamp is not None or snapshot.gap_epoch > 0) and snapshot.safe_since is None)
    ):
        return unsafe()
    try:
        candidate = cutoff_received - timedelta(milliseconds=snapshot.clock_margin_ms)
    except OverflowError:
        return unsafe()
    if (previous_cutoff is not None and candidate < previous_cutoff) or (
        snapshot.safe_since is not None and candidate < snapshot.safe_since
    ):
        return unsafe()
    return CutoffDecision(
        candidate, True, safe_since=snapshot.safe_since, gap_epoch=snapshot.gap_epoch, stamp=snapshot.stamp
    )
