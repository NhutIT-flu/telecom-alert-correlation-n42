"""Immutable registry snapshots and bounded, payload-free UDP rejection telemetry."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import logging
import math
import re
import time
from types import MappingProxyType
from uuid import UUID

from app.schemas.device_registry import DeviceSourceMetadata
from app.receiver.consumer import parse_source_timezone

logger = logging.getLogger(__name__)


def metadata_for_row(row):
    data = row["source_metadata"]
    if data.get("registry_schema_version") != 1:
        return DeviceSourceMetadata(
            status="disabled", channels=["file"], time_policy={"clock_verified": False}, reference="legacy-unmanaged"
        )
    return DeviceSourceMetadata.model_validate(data)


@dataclass(frozen=True, slots=True)
class RegisteredDevice:
    device_id: UUID
    hostname: str
    vendor: str | None
    status: str
    channels: frozenset
    allowed_ips: tuple
    token_sha256: str | None = field(repr=False)
    token_prefix: str | None
    timezone_name: str
    reference_year: int | None
    clock_margin_ms: int
    clock_verified: bool
    verified_until: datetime | None
    interface_layer: str | None
    reference: str

    @property
    def source_timezone(self):
        return parse_source_timezone(self.timezone_name)

    def is_clock_valid(self, now):
        return bool(
            self.clock_verified and self.reference and (self.verified_until is None or now < self.verified_until)
        )

    clock_valid = is_clock_valid

    def matches(self, hostname, source_ip):
        return self.status == "active" and hostname in (self.hostname, source_ip)

    def unique_utc_for(self, event):
        local = event.event_timestamp.astimezone(self.source_timezone)
        # Ambiguous DST folds must never be certified as a unique conversion.
        if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
            return False
        # A spring-forward wall time can normalize to a different, valid local time.
        match = re.search(r"[A-Z][a-z]{2}\s+\d{1,2}\s+\d\d:\d\d:\d\d|\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", event.raw_payload)
        if match is None:
            return False
        stamp = match.group()
        if stamp[0].isalpha():
            wall = datetime.strptime("2000 " + stamp, "%Y %b %d %H:%M:%S")
            return (wall.month, wall.day, wall.hour, wall.minute, wall.second) == (
                local.month,
                local.day,
                local.hour,
                local.minute,
                local.second,
            )
        return stamp[:19] == local.isoformat()[:19]


@dataclass(frozen=True, slots=True)
class RegistrySnapshot:
    loaded_at: datetime
    by_id: object
    by_token_hash: object = field(repr=False)
    by_active_udp_ip: object
    disabled_or_non_udp_ips: frozenset
    by_hostname: object

    def clock_proof(self, now):
        verified = [d for d in self.by_id.values() if d.status == "active" and d.is_clock_valid(now)]
        return bool(verified), max((d.clock_margin_ms for d in verified), default=0)


def build_snapshot(rows):
    ids, tokens, udp, hosts, known = {}, {}, {}, {}, set()
    for row in rows:
        meta = metadata_for_row(row)
        policy = meta.time_policy
        device = RegisteredDevice(
            UUID(str(row["id"])),
            row["hostname"],
            meta.vendor,
            meta.status,
            frozenset(meta.channels),
            tuple(meta.allowed_ips),
            meta.auth.token_sha256,
            meta.auth.token_prefix,
            policy.timezone_name,
            policy.reference_year,
            policy.clock_margin_ms,
            policy.clock_verified,
            policy.verified_until,
            meta.interface_layer,
            meta.reference,
        )
        ids[device.device_id] = device
        if device.hostname in hosts:
            raise ValueError("duplicate registry hostname")
        hosts[device.hostname] = device
        if device.token_sha256:
            if device.token_sha256 in tokens:
                raise ValueError("duplicate device credential digest")
            tokens[device.token_sha256] = device
        known.update(device.allowed_ips)
        if device.status == "active" and "udp" in device.channels:
            for ip in device.allowed_ips:
                if ip in udp:
                    raise ValueError("ambiguous active UDP IP")
                udp[ip] = device
    return RegistrySnapshot(
        datetime.now(timezone.utc),
        MappingProxyType(ids),
        MappingProxyType(tokens),
        MappingProxyType(udp),
        frozenset(known - udp.keys()),
        MappingProxyType(hosts),
    )


class RejectedUdpTracker:
    def __init__(self, capacity=50):
        self.capacity = capacity
        self.records = OrderedDict()

    def record(self, ip, reason):
        now, monotonic = datetime.now(timezone.utc), time.monotonic()
        record = self.records.pop(ip, None)
        if record is None:
            record = dict(
                source_ip=ip, reason=reason, first_seen_at=now.isoformat(), rejected_count=0, last_warning=-float("inf")
            )
        record.update(reason=reason, last_seen_at=now.isoformat(), rejected_count=record["rejected_count"] + 1)
        warn = monotonic - record["last_warning"] >= 60
        if warn:
            record["last_warning"] = monotonic
        self.records[ip] = record
        if len(self.records) > self.capacity:
            self.records.popitem(last=False)
        return warn

    def snapshot(self):
        return [{key: value for key, value in row.items() if key != "last_warning"} for row in self.records.values()]


class DeviceRegistryCache:
    def __init__(self, store, refresh_seconds=5.0, max_stale_seconds=30.0):
        if not math.isfinite(refresh_seconds) or refresh_seconds <= 0:
            raise ValueError("device cache refresh interval must be finite and positive")
        if not math.isfinite(max_stale_seconds) or max_stale_seconds <= 0:
            raise ValueError("device cache max stale age must be finite and positive")
        self.store, self.refresh_seconds = store, refresh_seconds
        self.max_stale_seconds = max_stale_seconds
        self._last_success_monotonic = None
        self._last_refresh_error_at = None
        self._snapshot = build_snapshot([])
        self._reload_lock = asyncio.Lock()
        self.refresh_errors = 0
        self.task = None
        self.rejected = RejectedUdpTracker()
        self.rejected_unregistered_ip = 0
        self.rejected_disabled_device = 0
        self.allowlist_enabled = True
        self._last_rejection_warning = -float("inf")
        self.on_reload = None

    @property
    def snapshot(self):
        return self._snapshot

    async def reload_from_db(self):
        async with self._reload_lock:
            rows = await asyncio.to_thread(self.store.load_all)
            before = self._snapshot
            self._snapshot = build_snapshot(rows)
            self._last_success_monotonic = time.monotonic()
            self._last_refresh_error_at = None
            if self.on_reload is not None:
                self.on_reload(before, self._snapshot)

    async def _refresh(self):
        while True:
            await asyncio.sleep(self.refresh_seconds)
            try:
                await self.reload_from_db()
            except Exception:
                self.refresh_errors += 1
                self._last_refresh_error_at = datetime.now(timezone.utc)
                logger.warning("Device registry refresh failed; retaining last good snapshot")

    async def start(self):
        await self.reload_from_db()
        self.task = asyncio.create_task(self._refresh())

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None

    def token_device(self, token):
        if not self._snapshot_is_fresh():
            return None
        try:
            digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        except (UnicodeEncodeError, AttributeError):
            return None
        device = self.snapshot.by_token_hash.get(digest)
        return device if device and hmac.compare_digest(device.token_sha256, digest) else None

    def authorize_udp(self, ip):
        if not self._snapshot_is_fresh():
            self.rejected_unregistered_ip += 1
            self._record_rejection(ip, "registry_snapshot_expired")
            return False
        if not self.allowlist_enabled or ip in self.snapshot.by_active_udp_ip:
            return True
        disabled = ip in self.snapshot.disabled_or_non_udp_ips
        if disabled:
            self.rejected_disabled_device += 1
        else:
            self.rejected_unregistered_ip += 1
        reason = "device_disabled_or_channel_off" if disabled else "unregistered_ip"
        self._record_rejection(ip, reason)
        return False

    def _record_rejection(self, ip, reason):
        if self.rejected.record(ip, reason) and time.monotonic() - self._last_rejection_warning >= 60:
            self._last_rejection_warning = time.monotonic()
            logger.warning("UDP source rejected: source_ip=%s reason=%s", ip, reason)

    def _snapshot_is_fresh(self):
        return (
            self._last_success_monotonic is not None
            and time.monotonic() - self._last_success_monotonic <= self.max_stale_seconds
        )

    def clock_proof(self, now):
        return self.snapshot.clock_proof(now) if self._snapshot_is_fresh() else (False, 0)

    def telemetry(self):
        devices = list(self.snapshot.by_id.values())
        return dict(
            active_devices=sum(d.status == "active" for d in devices),
            disabled_devices=sum(d.status == "disabled" for d in devices),
            active_udp_ips=len(self.snapshot.by_active_udp_ip),
            last_refreshed_at=self.snapshot.loaded_at.isoformat(),
            snapshot_age_seconds=(
                time.monotonic() - self._last_success_monotonic
                if self._last_success_monotonic is not None
                else None
            ),
            max_stale_seconds=self.max_stale_seconds,
            status=(
                "unavailable"
                if self._last_success_monotonic is None
                else "fresh"
                if self._snapshot_is_fresh()
                else "expired"
            ),
            last_refresh_error_at=self._last_refresh_error_at.isoformat() if self._last_refresh_error_at else None,
            refresh_errors=self.refresh_errors,
        )

    def udp_telemetry(self):
        return dict(
            allowlist_enabled=self.allowlist_enabled,
            rejected_unregistered_ip=self.rejected_unregistered_ip,
            rejected_disabled_device=self.rejected_disabled_device,
            recent_rejected_sources=self.rejected.snapshot(),
        )
