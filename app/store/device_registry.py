"""Transactional device registry; only SELECT/INSERT/UPDATE on Storage v2."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import secrets
from uuid import uuid4

import psycopg2
from psycopg2.extras import Json, RealDictCursor

from app.pipeline.device_cache import metadata_for_row
from app.schemas.device_registry import DeviceCreateRequest


class DeviceConflictError(ValueError):
    def __init__(self, field, value):
        self.field, self.value = field, value
        super().__init__("device conflict: " + field)


class DeviceNotFoundError(LookupError):
    pass


class UdpSourceOnlyError(ValueError):
    pass


class DeviceRegistryStore:
    def __init__(self, dsn=None, *, connection=None):
        self.dsn, self.connection = dsn, connection

    @contextmanager
    def transaction(self):
        conn = self.connection or psycopg2.connect(self.dsn, connect_timeout=5, options="-c statement_timeout=5000")
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    yield cursor
        finally:
            if self.connection is None:
                conn.close()

    def load_all(self):
        with self.transaction() as cursor:
            cursor.execute("SELECT id,hostname,source_metadata,created_at FROM devices ORDER BY hostname")
            return [dict(row) for row in cursor.fetchall()]

    def get(self, device_id):
        with self.transaction() as cursor:
            cursor.execute("SELECT * FROM devices WHERE id=%s", (str(device_id),))
            row = cursor.fetchone()
            if row is None:
                raise DeviceNotFoundError()
            return dict(row)

    @staticmethod
    def _token():
        token = "n42_dev_" + secrets.token_urlsafe(32)
        return token, dict(
            token_sha256=hashlib.sha256(token.encode("ascii")).hexdigest(),
            token_prefix=token[:12],
            rotated_at=datetime.now(timezone.utc).isoformat(),
        )

    @staticmethod
    def _check(rows, *, device_id, hostname, metadata):
        for row in rows:
            if str(row["id"]) == str(device_id):
                continue
            if row["hostname"] == hostname:
                raise DeviceConflictError("hostname", hostname)
            other = metadata_for_row(row)
            if (
                metadata["status"] == "active"
                and "udp" in metadata["channels"]
                and other.status == "active"
                and "udp" in other.channels
            ):
                overlap = set(metadata["allowed_ips"]) & set(other.allowed_ips)
                if overlap:
                    raise DeviceConflictError("ip", sorted(overlap)[0])
            digest = metadata.get("auth", {}).get("token_sha256")
            if digest and digest == other.auth.token_sha256:
                raise DeviceConflictError("token", "digest collision")

    def _mutate(self, request, actor, *, device_id=None, rotate=False, create_id=None, udp_only=False):
        new_token = None
        with self.transaction() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(7215)")
            cursor.execute("SELECT * FROM devices ORDER BY hostname")
            rows = [dict(row) for row in cursor.fetchall()]
            if device_id is None:
                device_id = create_id or uuid4()
                hostname, metadata = request.hostname, request.to_metadata(actor=actor)
                if not udp_only:
                    new_token, metadata["auth"] = self._token()
                create = True
            else:
                current = next((r for r in rows if str(r["id"]) == str(device_id)), None)
                if current is None:
                    raise DeviceNotFoundError()
                meta = metadata_for_row(current)
                if udp_only and meta.channels != ["udp"]:
                    raise UdpSourceOnlyError()
                data = dict(
                    hostname=current["hostname"],
                    status=meta.status,
                    vendor=meta.vendor,
                    description=meta.description,
                    allowed_ips=meta.allowed_ips,
                    channels=meta.channels,
                    interface_layer=meta.interface_layer,
                    **meta.time_policy.model_dump(),
                )
                if request is not None:
                    data.update(request.model_dump(exclude_unset=True))
                merged = DeviceCreateRequest.model_validate(data)
                hostname, metadata = merged.hostname, merged.to_metadata(actor=actor)
                metadata["auth"] = meta.auth.model_dump(mode="json")
                if rotate:
                    new_token, metadata["auth"] = self._token()
                create = False
            self._check(rows, device_id=device_id, hostname=hostname, metadata=metadata)
            if create:
                cursor.execute(
                    "INSERT INTO devices(id,hostname,source_metadata) VALUES (%s,%s,%s) RETURNING *",
                    (str(device_id), hostname, Json(metadata)),
                )
            else:
                cursor.execute(
                    "UPDATE devices SET hostname=%s,source_metadata=%s WHERE id=%s RETURNING *",
                    (hostname, Json(metadata), str(device_id)),
                )
            result = dict(cursor.fetchone())
        return result, new_token

    def create(self, request, actor):
        return self._mutate(request, actor)

    def update(self, device_id, request, actor):
        return self._mutate(request, actor, device_id=device_id)[0]

    def create_udp_source(self, request, actor):
        return self._mutate(request, actor, udp_only=True)[0]

    def update_udp_source(self, device_id, request, actor):
        return self._mutate(request, actor, device_id=device_id, udp_only=True)[0]

    def rotate(self, device_id, actor):
        return self._mutate(None, actor, device_id=device_id, rotate=True)

    def seed_legacy(self, path):
        if not path:
            return
        entries = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        grouped = {}
        for entry in entries:
            hostname = entry["hostname"]
            candidate = grouped.setdefault(
                hostname,
                dict(
                    hostname=hostname,
                    channels=[],
                    allowed_ips=[],
                    timezone_name=entry.get("timezone_name", "UTC"),
                    reference_year=entry.get("reference_year"),
                    clock_margin_ms=entry.get("clock_margin_ms", 500),
                    clock_verified=entry.get("clock_margin_ms") is not None,
                    verified_until=entry.get("verified_until"),
                    interface_layer=entry.get("interface_layer"),
                ),
            )
            candidate["channels"].append(entry["channel"])
            candidate["allowed_ips"].append(entry["source_ip"])
        for hostname, data in grouped.items():
            # Same mutation lock as CRUD; commit before cache hydration. Repeated seed never overwrites changes.
            with self.transaction() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(7215)")
                cursor.execute("SELECT * FROM devices")
                rows = [dict(row) for row in cursor.fetchall()]
                if any(row["hostname"] == hostname for row in rows):
                    continue
                request = DeviceCreateRequest.model_validate(data)
                metadata = request.to_metadata(actor="legacy-inventory-seed")
                device_id = (
                    next((entry.get("device_id") for entry in entries if entry["hostname"] == hostname), None)
                    or uuid4()
                )
                self._check(rows, device_id=device_id, hostname=hostname, metadata=metadata)
                cursor.execute(
                    """INSERT INTO devices(id,hostname,source_metadata) VALUES (%s,%s,%s)
                       ON CONFLICT(hostname) DO NOTHING""",
                    (str(device_id), hostname, Json(metadata)),
                )
