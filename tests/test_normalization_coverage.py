from datetime import timedelta

from app.pipeline.coverage import NormalizationCoverage
from app.pipeline.source_context import SourceInventory
from tests.test_normalization_mapping import NOW, trusted_context


def test_queue_empty_is_not_enough_when_in_flight():
    coverage = NormalizationCoverage(SourceInventory({("udp", "127.0.0.1"): trusted_context()}))
    coverage.safe_since = NOW
    coverage.safe_received_through = NOW
    proof = coverage.snapshot(NOW + timedelta(seconds=5), drained=False)
    assert proof.ingress_drained is False
    assert proof.safe_received_through == NOW


def test_gap_dead_producer_and_expired_clock_are_unsafe():
    coverage = NormalizationCoverage(SourceInventory({("udp", "127.0.0.1"): trusted_context()}))
    coverage.safe_since = coverage.safe_received_through = NOW
    assert coverage.snapshot(NOW + timedelta(seconds=1), drained=True).clock_verified
    coverage.gap = True
    assert coverage.snapshot(NOW + timedelta(seconds=2), drained=True).unresolved_gap
    coverage.gap = False
    coverage.producers_alive = False
    proof = coverage.snapshot(NOW + timedelta(seconds=3), drained=True)
    assert proof.unresolved_gap and not proof.ingress_drained
    coverage.producers_alive = True
    assert not coverage.snapshot(NOW + timedelta(hours=2), drained=True).clock_verified


def test_no_inventory_never_claims_verified_clock():
    coverage = NormalizationCoverage(SourceInventory())
    assert not coverage.snapshot(coverage.safe_since + timedelta(seconds=1), drained=True).clock_verified


def test_recent_pending_stream_advances_committed_prefix_without_empty_queue():
    coverage = NormalizationCoverage(SourceInventory({("udp", "127.0.0.1"): trusted_context()}))
    coverage.safe_since = coverage.safe_received_through = NOW
    for seconds in (4, 5, 6):
        now = NOW + timedelta(seconds=seconds)
        proof = coverage.snapshot(now, drained=False, pending_received_at=now - timedelta(seconds=1))
        assert proof.ingress_drained  # No outstanding raw at or before the shared 3-second cutoff.
        assert proof.safe_received_through > now - timedelta(seconds=3)
