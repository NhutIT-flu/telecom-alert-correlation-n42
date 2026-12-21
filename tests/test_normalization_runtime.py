import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import psycopg2
import pytest

from app.models.raw_event import RawEvent
from app.pipeline.contracts import EventReceipt
from app.pipeline.source_context import SourceInventory
from app.pipeline.runtime import NormalizationRuntime


class MemoryStore:
    def __init__(self):
        self.raws, self.events, self.operations = {}, {}, []
        self.failures = 0

    def acquire_owner(self, scope):
        self.operations.append("owner")

    def append_raw(self, raw, *, raw_id, scope):
        self.operations.append("append")
        if self.failures:
            self.failures -= 1
            raise psycopg2.OperationalError("simulated database outage")
        self.raws.setdefault(raw_id, EventReceipt(raw_id, raw.received_at, scope, raw))
        return self.raws[raw_id]

    def load_pending(self, scope, limit):
        return [r for key, r in self.raws.items() if key not in self.events][:limit]

    def finalize(self, receipt, mapped):
        self.operations.append("finalize")
        self.events[receipt.raw_id] = mapped

    def publish_coverage(self, scope, proof, now):
        self.proof = proof
        return False

    def close(self):
        pass

    def mark_clock_gap(self, scope):
        self.clock_gap = True


def raw(payload=b"<134>Dec 14 12:00:00 lab kernel: hello", channel="api"):
    return RawEvent(payload, "127.0.0.1", datetime.now(timezone.utc), channel)


@pytest.mark.asyncio
async def test_raw_is_committed_before_parser_and_retry_keeps_receipt():
    store = MemoryStore()
    store.failures = 1
    runtime = NormalizationRuntime(store, inventory=SourceInventory(), retry_base=0.001)
    from app.receiver.consumer import normalize_raw_event

    def checked_normalizer(value, **kwargs):
        assert len(store.raws) == 1
        store.operations.append("parse")
        return normalize_raw_event(value, **kwargs)

    runtime.normalizer = checked_normalizer
    await runtime.start()
    try:
        runtime.queue.put_nowait(raw())
        await asyncio.wait_for(runtime.queue.join(), 2)
        assert len(store.raws) == len(store.events) == 1
        assert store.operations.index("append") < store.operations.index("parse") < store.operations.index("finalize")
        assert runtime.snapshot()["db_retries"] == 1
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_restart_recovers_pending_raw_without_new_receipt():
    store = MemoryStore()
    value = raw()
    receipt = store.append_raw(value, raw_id=uuid4(), scope="live")
    runtime = NormalizationRuntime(store)
    await runtime.start()
    try:
        for _ in range(200):
            if receipt.raw_id in store.events:
                break
            await asyncio.sleep(0.005)
        assert set(store.events) == {receipt.raw_id}
        assert len(store.raws) == 1
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_fallback_is_terminal_and_next_event_is_processed():
    store = MemoryStore()
    runtime = NormalizationRuntime(store)
    await runtime.start()
    try:
        runtime.queue.put_nowait(raw(b"bad\xfflog"))
        runtime.queue.put_nowait(raw())
        await asyncio.wait_for(runtime.queue.join(), 2)
        assert sorted(m.status for m in store.events.values()) == ["failed", "partial"]
        assert runtime.snapshot()["normalized_failed"] == 1
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_parser_failure_keeps_raw_pending_and_marks_unavailable():
    store = MemoryStore()
    runtime = NormalizationRuntime(store)

    def broken(*args, **kwargs):
        raise RuntimeError("programming failure")

    runtime.normalizer = broken
    await runtime.start()
    runtime.queue.put_nowait(raw())
    runtime.queue.put_nowait(raw())
    for _ in range(200):
        if runtime.snapshot()["state"] == "failed":
            break
        await asyncio.sleep(0.005)
    assert runtime.snapshot()["state"] == "failed"
    assert len(store.raws) == 1 and not store.events
    assert runtime.queue._unfinished_tasks == 2
    await runtime.stop()
    assert runtime.snapshot()["shutdown_uncommitted"] == 1


@pytest.mark.asyncio
async def test_shutdown_during_database_outage_reports_uncommitted_ram():
    store = MemoryStore()
    store.failures = 1000
    runtime = NormalizationRuntime(store, retry_base=0.001)
    await runtime.start()
    runtime.queue.put_nowait(raw())
    runtime.queue.put_nowait(raw())
    for _ in range(100):
        if runtime.snapshot()["db_retries"]:
            break
        await asyncio.sleep(0.001)
    await runtime.stop(timeout=0.01)
    assert runtime.snapshot()["shutdown_uncommitted"] == 2
    assert not store.raws


@pytest.mark.asyncio
async def test_worker_failure_exposes_safe_diagnostic_without_exception_text():
    class BrokenPublisher(MemoryStore):
        calls = 0

        def publish_coverage(self, *args):
            self.calls += 1
            if self.calls > 1:
                raise ValueError("do-not-expose-test-secret")
            return False

    runtime = NormalizationRuntime(BrokenPublisher())
    await runtime.start()
    runtime._last_publish = 0
    try:
        for _ in range(100):
            if runtime.state == "failed":
                break
            await asyncio.sleep(0.005)
        snapshot = runtime.snapshot()
        assert snapshot["last_error"]["type"] == "ValueError"
        assert snapshot["last_error"]["stage"] == "publish_coverage"
        assert "do-not-expose-test-secret" not in str(snapshot)
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_coverage_clock_regression_keeps_ingestion_alive_and_marks_gap():
    from app.workers.coverage_publisher import CoverageClockRegression

    class RegressingPublisher(MemoryStore):
        regress = False

        def publish_coverage(self, *args):
            if self.regress:
                raise CoverageClockRegression("coverage heartbeat cannot move backwards")
            return False

    store = RegressingPublisher()
    runtime = NormalizationRuntime(store)
    await runtime.start()
    try:
        store.regress = True
        runtime._last_publish = 0
        runtime.queue.put_nowait(raw())
        await asyncio.wait_for(runtime.queue.join(), 2)
        assert len(store.events) == 1
        assert runtime.state == "running"
        assert runtime.snapshot()["coverage_state"] == "clock_wait"
        assert runtime.snapshot()["coverage_gap"] is True
        assert store.clock_gap is True
        store.regress = False
        await runtime._publish(force=True)
        assert runtime.snapshot()["coverage_state"] == "unsafe"
        assert runtime.snapshot()["coverage_gap"] is True
    finally:
        await runtime.stop()
