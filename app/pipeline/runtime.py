"""One bounded queue, one raw-first worker, one serialized database executor."""

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
import logging
from uuid import uuid4

import psycopg2

from app.pipeline.coverage import NormalizationCoverage
from app.pipeline.source_context import SourceInventory
from app.pipeline.storage_mapping import map_normalized_event
from app.pipeline.contracts import IngressEnvelope, ingress_raw, ingress_route
from app.receiver.consumer import normalize_raw_event
from app.workers.coverage_publisher import CoverageClockRegression

logger = logging.getLogger(__name__)


class ReceiptQueue(asyncio.Queue):
    """Track uncommitted receives, including the item removed by the worker."""

    def __init__(self, maxsize):
        super().__init__(maxsize=maxsize)
        self.pending = deque()
        self.pending_by_channel = {"udp": 0, "api": 0, "file": 0}
        self.pending_by_route = {"udp": 0, "rest": 0, "file_import": 0, "file_tailer": 0}

    def put_nowait(self, item):
        if not isinstance(item, IngressEnvelope):
            item = IngressEnvelope(item)
        super().put_nowait(item)
        self.pending.append(item)
        channel = ingress_raw(item).channel
        self.pending_by_channel[channel] = self.pending_by_channel.get(channel, 0) + 1
        route = ingress_route(item)
        self.pending_by_route[route] = self.pending_by_route.get(route, 0) + 1

    def task_done(self):
        super().task_done()
        done = self.pending.popleft()
        channel = ingress_raw(done).channel
        self.pending_by_channel[channel] = max(0, self.pending_by_channel.get(channel, 0) - 1)
        route = ingress_route(done)
        self.pending_by_route[route] = max(0, self.pending_by_route.get(route, 0) - 1)

    def earliest_received_at(self):
        return min((ingress_raw(item).received_at for item in self.pending), default=None)


class NormalizationRuntime:
    def __init__(self, store, *, inventory=None, scope="live", queue_size=10000, retry_base=0.25):
        if scope != "live":
            from uuid import UUID

            if not scope.startswith("replay:"):
                raise ValueError("invalid normalization scope")
            UUID(scope[7:])
        if type(queue_size) is not int or queue_size < 1:
            raise ValueError("queue_size must be positive")
        self.store, self.scope = store, scope
        self.inventory = inventory or SourceInventory()
        self.coverage = NormalizationCoverage(self.inventory)
        self.queue = ReceiptQueue(maxsize=queue_size)
        self.normalizer = normalize_raw_event
        self.retry_base = retry_base
        self.state = "starting"
        self.metrics = dict(
            raw_committed=0,
            normalized_success=0,
            normalized_partial=0,
            normalized_failed=0,
            db_retries=0,
            shutdown_uncommitted=0,
        )
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="n42-normalization")
        self.task = None
        self.current = None
        self.current_committed = False
        self.stopping = False
        self.producer_health = lambda: True
        self.drop_count = lambda: 0
        self._last_publish = 0.0
        self._first_publish = True
        self._recovered = False
        self.last_error = None
        self.stage = "starting"
        self.coverage_state = "starting"
        self.device_cache = self.inventory if hasattr(self.inventory, "snapshot") else None
        if self.device_cache:
            self.device_cache.on_reload = self._registry_changed

    def _registry_changed(self, previous, current):
        now = current.loaded_at
        if not previous.clock_proof(now)[0] and current.clock_proof(now)[0]:
            self.coverage.safe_since = now

    def snapshot(self):
        snapshot = {
            "state": self.state,
            "queue_depth": self.queue.qsize(),
            "queue_maxsize": self.queue.maxsize,
            "pending_uncommitted": len(self.queue.pending),
            "pending_by_channel": dict(self.queue.pending_by_channel),
            "pending_by_route": dict(self.queue.pending_by_route),
            "in_flight": self.current is not None,
            "producers_alive": not self.stopping and bool(self.producer_health()),
            "recovery_complete": self._recovered,
            "coverage_gap": self.coverage.gap,
            "last_error": self.last_error,
            "coverage_state": self.coverage_state,
            **self.metrics,
        }
        if self.device_cache:
            snapshot.update(device_registry=self.device_cache.telemetry(), udp_auth=self.device_cache.udp_telemetry())
        return snapshot

    async def _call(self, method, *args, **kwargs):
        return await asyncio.get_running_loop().run_in_executor(self.executor, partial(method, *args, **kwargs))

    async def _db(self, method, *args, **kwargs):
        self.stage = method.__name__
        failures = 0
        while True:
            try:
                result = await self._call(method, *args, **kwargs)
                if self.state == "degraded":
                    self.state = "running"
                return result
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                failures += 1
                self.metrics["db_retries"] += 1
                self.state = "degraded"
                logger.warning("Normalization database retry (%s)", failures)
                await self._call(self.store.close)
                await asyncio.sleep(min(5.0, self.retry_base * 2 ** min(failures - 1, 5)))

    async def start(self):
        try:
            await self._call(self.store.acquire_owner, self.scope)
            # Persist the startup gap before any producer can enqueue live input.
            await self._publish(force=True)
        except BaseException:
            await self._call(self.store.close)
            self.executor.shutdown(wait=True)
            self.state = "failed"
            raise
        self.state = "running"
        self.task = asyncio.create_task(self._run())

    async def _process(self, receipt):
        raw = receipt.raw
        self.stage = "normalize"
        device = None
        diagnostic = None
        if self.device_cache:
            snapshot = self.device_cache.snapshot
            if raw.channel == "api":
                device = snapshot.by_id.get(receipt.authenticated_device_id)
            elif raw.channel == "udp":
                device = snapshot.by_active_udp_ip.get(raw.source_ip)
            event = self.normalizer(raw)
            if raw.channel == "file":
                device = snapshot.by_hostname.get(event.hostname)
            if device is not None and (device.status != "active" or raw.channel not in device.channels):
                diagnostic = "DEVICE_DISABLED" if device.status != "active" else "DEVICE_CHANNEL_DISABLED"
                device = None
            from app.pipeline.source_context import SourceContext

            context = device or SourceContext(timezone_name="UTC")
            if device is not None:
                event = self.normalizer(raw, source_timezone=device.source_timezone)
        else:
            context = self.inventory.resolve(raw)
            event = self.normalizer(raw, source_timezone=context.source_timezone)
        mapped = map_normalized_event(raw, event, context=context, scope=self.scope)
        if diagnostic and mapped.event_row is not None:
            mapped.event_row["source_metadata"]["diagnostics"].append(diagnostic)
        await self._db(self.store.finalize, receipt, mapped)
        self.metrics["normalized_" + mapped.status] += 1
        if mapped.status == "failed":
            self.coverage.gap = True

    async def _publish(self, *, force=False):
        loop = asyncio.get_running_loop()
        if not force and loop.time() - self._last_publish < 1:
            return
        now = datetime.now(timezone.utc)
        self.coverage.producers_alive = not self.stopping and self.producer_health()
        self.coverage.gap = self.coverage.gap or self.drop_count() > 0
        proof = self.coverage.snapshot(
            now,
            drained=self._recovered and self.current is None and self.queue.empty(),
            pending_received_at=self.queue.earliest_received_at() if self._recovered else None,
        )
        if self._first_publish:
            from dataclasses import replace

            proof = replace(proof, unresolved_gap=True)
        try:
            safe = await self._db(self.store.publish_coverage, self.scope, proof, now)
        except CoverageClockRegression as exc:
            self.coverage.gap = True
            self.coverage_state = "clock_wait"
            await self._db(self.store.mark_clock_gap, self.scope)
            self._last_publish = loop.time()
            logger.warning("Normalization clock regressed (%s); coverage blocked while ingestion continues", exc)
            return
        self.coverage_state = "safe" if safe else "unsafe"
        if self._first_publish:
            self.coverage.safe_since = now
            self._first_publish = False
        self._last_publish = loop.time()

    async def _run(self):
        try:
            # Existing committed receipts are drained before accepting queue work.
            while True:
                pending = await self._db(self.store.load_pending, self.scope, 100)
                if not pending:
                    break
                for receipt in pending:
                    self.current, self.current_committed = receipt.raw, True
                    await self._process(receipt)
                    self.current = None
            self._recovered = True
            while not (self.stopping and self.queue.empty()):
                await self._publish()
                try:
                    raw = await asyncio.wait_for(self.queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    continue
                self.current, self.current_committed = raw, False
                raw_id = raw.receipt_id if isinstance(raw, IngressEnvelope) and raw.receipt_id else uuid4()
                receipt = await self._db(
                    self.store.append_raw,
                    raw if self.device_cache else ingress_raw(raw),
                    raw_id=raw_id,
                    scope=self.scope,
                )
                self.current_committed = True
                self.metrics["raw_committed"] += 1
                await self._process(receipt)
                self.current = None
                self.queue.task_done()  # Only after the durable terminal outcome.
            await self._publish(force=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.state = "failed"
            self.coverage.gap = True
            reasons = {
                "coverage heartbeat cannot move backwards": "CLOCK_REGRESSION",
                "coverage cannot move backwards": "COVERAGE_REGRESSION",
                "safe_since cannot exceed coverage": "INVALID_COVERAGE_INTERVAL",
            }
            self.last_error = {
                "type": type(exc).__name__,
                "stage": self.stage,
                "code": getattr(exc, "pgcode", None) or reasons.get(str(exc), "UNEXPECTED_ERROR"),
            }
            logger.error("Normalization stopped; pending raw retained for recovery: %s", self.last_error)

    async def stop(self, timeout=5.0):
        if self.task is None:
            return
        self.stopping = True
        try:
            await asyncio.wait_for(asyncio.shield(self.task), timeout)
        except asyncio.TimeoutError:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.coverage.gap = True
        finally:
            self.metrics["shutdown_uncommitted"] = self.queue.qsize() + int(
                self.current is not None and not self.current_committed
            )
            if self.metrics["shutdown_uncommitted"]:
                logger.error("Normalization stopped; RAM items at risk: %s", self.metrics["shutdown_uncommitted"])
            await self._call(self.store.close)
            self.executor.shutdown(wait=True)
            if self.state != "failed":
                self.state = "stopped"
