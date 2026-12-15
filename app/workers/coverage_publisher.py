"""Publish upstream coverage without treating correlation work as ingress backlog."""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.services.source_coverage import upstream_receipt_blocks, utc_instant


class CoverageClockRegression(ValueError):
    """A time barrier cannot advance until the wall clock catches up."""


@dataclass(frozen=True)
class CoverageProof:
    safe_received_through: datetime
    ingress_drained: bool
    unresolved_gap: bool
    clock_verified: bool
    clock_margin_ms: int
    safe_since: datetime | None = None


class PostgresCoveragePublisher:
    def __init__(self, connection: Any, *, scope: str, component: str = "normalizer") -> None:
        if component == "correlation":
            raise ValueError("coverage publisher cannot own correlation receipts or health")
        self.connection = connection
        self.scope = scope
        self.component = component

    def publish(self, proof: CoverageProof, *, now_utc: datetime) -> bool:
        """Persist a fresh heartbeat and verified cutoff; return whether recovery is safe."""
        for value in (proof.safe_received_through, proof.safe_since, now_utc):
            if value is None:
                continue
            if value.tzinfo is None or value.utcoffset() != timezone.utc.utcoffset(value):
                raise ValueError("coverage timestamps must be UTC")
        if type(proof.clock_margin_ms) is not int or proof.clock_margin_ms < 0:
            raise ValueError("clock margin must be a nonnegative integer")
        if any(type(flag) is not bool for flag in (proof.ingress_drained, proof.unresolved_gap, proof.clock_verified)):
            raise ValueError("coverage proof flags must be boolean")
        if proof.safe_received_through > now_utc:
            raise ValueError("coverage cannot extend into the future")
        if proof.safe_since is not None and proof.safe_since > proof.safe_received_through:
            raise CoverageClockRegression("safe_since cannot exceed coverage")
        with self.connection:
            with self.connection.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO pipeline_runtime_status(component,correlation_scope,status,heartbeat_at)
                       VALUES (%s,%s,'unsafe',%s) ON CONFLICT DO NOTHING""",
                    (self.component, self.scope, now_utc),
                )
                cursor.execute(
                    """SELECT heartbeat_at,details FROM pipeline_runtime_status
                       WHERE component=%s AND correlation_scope=%s FOR UPDATE""",
                    (self.component, self.scope),
                )
                heartbeat, prior = cursor.fetchone()
                if heartbeat > now_utc:
                    raise CoverageClockRegression(
                        "coverage heartbeat cannot move backwards: "
                        f"stored={heartbeat.isoformat()} proposed={now_utc.isoformat()}"
                    )
                previous = utc_instant(prior.get("safe_received_through"))
                if previous is not None and proof.safe_received_through < previous:
                    raise CoverageClockRegression("coverage cannot move backwards")
                cursor.execute(
                    """SELECT EXISTS(SELECT 1 FROM raw_syslogs
                         WHERE correlation_scope=%s AND received_at<=%s
                           AND parse_status IN ('pending','failed'))""",
                    (self.scope, proof.safe_received_through),
                )
                raw_backlog = cursor.fetchone()[0]
                prior_floor = utc_instant(prior.get("safe_since_floor")) or utc_instant(prior.get("safe_since"))
                epoch = prior.get("gap_epoch", 0)
                if type(epoch) is not int or epoch < 0:
                    raise ValueError("invalid stored gap epoch")
                gap_at = utc_instant(prior.get("gap_observed_at"))
                gap_pending = prior.get("gap_pending") is True
                if "gap_pending" not in prior and (
                    prior.get("unresolved_gap") is True or prior.get("clock_verified") is False
                ):
                    # An older publisher did not write epochs. Keep its latest
                    # explicit loss when migrating the row on first publish.
                    epoch += 1
                    gap_at, gap_pending = heartbeat, True
                if proof.unresolved_gap or not proof.clock_verified:
                    epoch += not gap_pending
                    gap_at, gap_pending = now_utc, True
                proposed_since = proof.safe_since
                valid_interval = (
                    proposed_since is not None
                    and (prior_floor is None or proposed_since >= prior_floor)
                    and (gap_at is None or proposed_since >= gap_at)
                )
                if not proof.unresolved_gap and proof.clock_verified and valid_interval:
                    if not gap_pending and prior_floor is not None and proposed_since > prior_floor:
                        epoch += 1
                    prior_floor, gap_pending = proposed_since, False
                unsafe_gap = gap_pending or not valid_interval
                backlog = raw_backlog or not proof.ingress_drained
                receipt = upstream_receipt_blocks(prior.get("inflight"), proof.safe_received_through)
                safe = not (unsafe_gap or backlog or receipt)
                certified = proof.safe_received_through if safe else previous
                details = {
                    "safe_received_through": certified.isoformat() if certified else None,
                    "backlog_at_or_before_cutoff": backlog,
                    "unresolved_gap": unsafe_gap,
                    "clock_verified": proof.clock_verified,
                    "clock_margin_ms": proof.clock_margin_ms,
                    "safe_since": proposed_since.isoformat() if not unsafe_gap else None,
                    "safe_since_floor": prior_floor.isoformat() if prior_floor else None,
                    "gap_epoch": epoch,
                    "gap_pending": gap_pending,
                    "gap_observed_at": gap_at.isoformat() if gap_at else None,
                }
                cursor.execute(
                    """UPDATE pipeline_runtime_status SET status=%s,heartbeat_at=%s,
                       coverage_started_at=COALESCE(%s,coverage_started_at),
                       details=details || %s::jsonb,row_version=row_version+1
                       WHERE component=%s AND correlation_scope=%s""",
                    (
                        "running" if safe else "unsafe",
                        now_utc,
                        proposed_since if not unsafe_gap else None,
                        json.dumps(details),
                        self.component,
                        self.scope,
                    ),
                )
        return safe
