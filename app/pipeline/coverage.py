"""Conservative coverage barrier; the DB publisher additionally checks raw backlog."""

from datetime import datetime, timedelta, timezone

from app.services.source_coverage import REORDER_DELAY

from app.workers.coverage_publisher import CoverageProof


class NormalizationCoverage:
    def __init__(self, inventory):
        self.inventory = inventory
        self.safe_since = datetime.now(timezone.utc)
        self.safe_received_through = self.safe_since
        self.gap = False
        self.producers_alive = True

    def snapshot(self, now, *, drained, pending_received_at=None):
        clock_verified, margin = self.inventory.clock_proof(now)
        if not self.gap and self.producers_alive:
            if drained:
                self.safe_received_through = max(self.safe_received_through, now)
            elif pending_received_at is not None:
                prefix = pending_received_at - timedelta(microseconds=1)
                if prefix < self.safe_received_through:
                    self.gap = True
                else:
                    self.safe_received_through = min(now, prefix)
        prefix_drained = drained or (pending_received_at is not None and pending_received_at > now - REORDER_DELAY)
        return CoverageProof(
            safe_received_through=min(self.safe_received_through, now),
            ingress_drained=prefix_drained and self.producers_alive,
            unresolved_gap=self.gap or not self.producers_alive,
            clock_verified=clock_verified,
            clock_margin_ms=margin,
            safe_since=self.safe_since if self.safe_received_through >= self.safe_since else None,
        )
