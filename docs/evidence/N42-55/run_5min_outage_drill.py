"""Kịch bản thực nghiệm gián đoạn TimescaleDB 5 phút cho ticket N42-55.

Chạy độc lập ngoài CI (không đưa vào pytest mặc định) với container TimescaleDB
và hỗ trợ cả hai đường ghi Storage v2 của BE2:
- `normalization` (mặc định, đúng pipeline tích hợp hiện tại): `NormalizationRuntime` + `NormalizationStore`
- `batch`: `BatchInsertWorker` + `TimescaleBatchEventStore`

An toàn vòng đời container & đối soát toàn vẹn:
- Chỉ `docker rm -f -v` container do chính lần chạy này tạo thành công.
- Nếu dừng container DB bên ngoài và bài đo lỗi giữa chừng, `finally` luôn `docker start` lại.
- Đối soát từng bản tin theo manifest ID cố định (`raw_id`, `creator_raw_id`,
  locator `(id, received_at)`, `correlation_scope`, `raw_payload`); trả exit code 1 nếu FAIL.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from typing import Any, Callable, Optional
import uuid

import psycopg2
from psycopg2.extras import RealDictCursor, register_uuid

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.models.raw_event import RawEvent  # noqa: E402
from app.pipeline.contracts import IngressEnvelope  # noqa: E402
from app.pipeline.runtime import NormalizationRuntime  # noqa: E402
from app.store.normalization import NormalizationStore  # noqa: E402
from app.workers.batch_insert import BatchInsertWorker, BatchWriterConfig  # noqa: E402


def _load_dotenv_dsn() -> str:
    env_path = ROOT / ".env"
    env_vars: dict[str, str] = {}
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            env_vars[key.strip()] = val.strip().strip('"').strip("'")

    user = os.environ.get("POSTGRES_USER") or env_vars.get("POSTGRES_USER", "n42")
    password = os.environ.get("POSTGRES_PASSWORD") or env_vars.get("POSTGRES_PASSWORD", "")
    db_name = os.environ.get("POSTGRES_DB") or env_vars.get("POSTGRES_DB", "n42")
    if not password:
        raise RuntimeError("Thiếu POSTGRES_PASSWORD trong môi trường hoặc .env")
    return f"postgresql://{user}:{password}@127.0.0.1:5432/{db_name}"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _docker_cmd(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True)


def _wait_db_healthy(container: str, timeout_seconds: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        res = subprocess.run(
            ["docker", "exec", container, "pg_isready", "-U", "n42", "-d", "n42"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            return
        time.sleep(1.0)
    raise TimeoutError(f"Container {container} không healthy sau {timeout_seconds}s")


class ManagedContainerLease:
    """Theo dõi quyền sở hữu container thử nghiệm để dọn dẹp an toàn ngay cả khi khởi tạo lỗi giữa chừng."""

    def __init__(self) -> None:
        self.container_ref: Optional[str] = None

    def register(self, container_ref: str) -> None:
        self.container_ref = container_ref

    def cleanup(self) -> bool:
        if self.container_ref is None:
            return False
        ref = self.container_ref
        self.container_ref = None
        subprocess.run(["docker", "rm", "-f", "-v", ref], check=False, capture_output=True)
        return True


def _start_managed_container(
    name: str,
    port: int,
    *,
    lease: Optional[ManagedContainerLease] = None,
    health_timeout_seconds: float = 60.0,
    migration_container_path: str = "/opt/n42/migrations/20261201_n42_storage_v2_fresh.sql",
    tcp_timeout_seconds: float = 30.0,
    tcp_connect_fn: Callable[..., Any] = psycopg2.connect,
) -> tuple[str, str]:
    active_lease = lease if lease is not None else ManagedContainerLease()
    image = (
        "timescale/timescaledb:latest-pg16" "@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731"
    )
    migrations_dir = ROOT / "docker" / "migrations"
    drill_secret = secrets.token_urlsafe(16)
    run_proc = _docker_cmd(
        "run",
        "-d",
        "--name",
        name,
        "-p",
        f"127.0.0.1:{port}:5432",
        "-e",
        "POSTGRES_DB=n42",
        "-e",
        "POSTGRES_USER=n42",
        "-e",
        f"POSTGRES_PASSWORD={drill_secret}",
        "--mount",
        f"type=bind,source={migrations_dir},target=/opt/n42/migrations,readonly",
        image,
    )
    # Ghi nhận quyền sở hữu container ngay sau khi `docker run` thành công (dùng container ID hoặc name).
    created_ref = run_proc.stdout.strip() or name
    active_lease.register(created_ref)

    try:
        _wait_db_healthy(name, timeout_seconds=health_timeout_seconds)
        _docker_cmd(
            "exec",
            name,
            "psql",
            "-X",
            "-U",
            "n42",
            "-d",
            "n42",
            "-v",
            "ON_ERROR_STOP=1",
            "-f",
            migration_container_path,
        )
        dsn = f"postgresql://n42:{drill_secret}@127.0.0.1:{port}/n42"
        tcp_deadline = time.monotonic() + tcp_timeout_seconds
        while time.monotonic() < tcp_deadline:
            try:
                with tcp_connect_fn(dsn, connect_timeout=2) as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1;")
                return created_ref, dsn
            except psycopg2.OperationalError:
                time.sleep(0.2)
        raise TimeoutError(f"Container {name} chưa nhận kết nối TCP sau {tcp_timeout_seconds}s")
    except BaseException:
        active_lease.cleanup()
        raise


def _build_manifest(
    base_ts: datetime,
    *,
    pre_count: int,
    outage_count: int,
    run_id: str,
) -> list[dict[str, Any]]:
    manifest: list[dict[str, Any]] = []
    total = pre_count + outage_count
    for idx in range(total):
        ts = base_ts + timedelta(milliseconds=idx * 10)
        state = "Down" if idx % 2 == 0 else "Up"
        raw_id = uuid.uuid4()
        payload_text = (
            f"LC/0/1/CPU0:Dec 22 10:00:{idx % 60:02d}.100 +00: ifmgr[193]: "
            f"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/{idx % 16}, "
            f"changed state to {state} [n42_55={run_id}:{idx:04d}]"
        )
        source_ip = f"192.0.2.{10 + (idx % 200)}"
        raw = RawEvent(
            payload=payload_text.encode("utf-8"),
            source_ip=source_ip,
            received_at=ts,
            channel="udp",
        )
        manifest.append(
            {
                "index": idx,
                "phase": "pre_outage" if idx < pre_count else "during_outage",
                "raw_id": raw_id,
                "received_at": ts,
                "source_ip": source_ip,
                "payload_text": payload_text,
                "raw_event": raw,
                "envelope": IngressEnvelope(raw=raw, receipt_id=raw_id),
            }
        )
    return manifest


def _reconcile_manifest(
    dsn: str,
    *,
    scope: str,
    manifest: list[dict[str, Any]],
    enforce_exact_raw_id: bool,
) -> dict[str, Any]:
    with psycopg2.connect(dsn) as conn:
        register_uuid(conn_or_curs=conn)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT raw_id, received_at, raw_payload, parse_status,
                       event_id, event_received_at, correlation_scope
                FROM public.raw_syslogs
                WHERE correlation_scope = %s;
                """,
                (scope,),
            )
            raw_rows = list(cur.fetchall())

            cur.execute(
                """
                SELECT id, received_at, creator_raw_id, correlation_scope
                FROM public.events
                WHERE correlation_scope = %s;
                """,
                (scope,),
            )
            event_rows = list(cur.fetchall())

    raw_by_payload: dict[str, list[dict[str, Any]]] = {}
    raw_by_id: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for row in raw_rows:
        raw_by_payload.setdefault(row["raw_payload"], []).append(row)
        raw_by_id.setdefault(row["raw_id"], []).append(row)

    events_by_creator: dict[uuid.UUID, list[dict[str, Any]]] = {}
    events_by_locator: dict[tuple[uuid.UUID, datetime], list[dict[str, Any]]] = {}
    for row in event_rows:
        events_by_creator.setdefault(row["creator_raw_id"], []).append(row)
        events_by_locator.setdefault((row["id"], row["received_at"]), []).append(row)

    missing_ids: list[str] = []
    duplicate_ids: list[str] = []
    locator_mismatch_ids: list[str] = []
    scope_mismatch_ids: list[str] = []
    payload_mismatch_ids: list[str] = []
    status_invalid_ids: list[str] = []
    matched_raw_ids: set[uuid.UUID] = set()
    matched_event_locators: set[tuple[uuid.UUID, datetime]] = set()

    for item in manifest:
        expected_id_str = str(item["raw_id"])
        if enforce_exact_raw_id:
            candidates = raw_by_id.get(item["raw_id"], [])
        else:
            candidates = raw_by_payload.get(item["payload_text"], [])

        if not candidates:
            missing_ids.append(expected_id_str)
            continue
        if len(candidates) > 1:
            duplicate_ids.append(expected_id_str)
            continue

        raw_row = candidates[0]
        actual_raw_id = raw_row["raw_id"]
        matched_raw_ids.add(actual_raw_id)

        if enforce_exact_raw_id and actual_raw_id != item["raw_id"]:
            locator_mismatch_ids.append(expected_id_str)
        if raw_row["received_at"] != item["received_at"]:
            locator_mismatch_ids.append(expected_id_str)
        if raw_row["raw_payload"] != item["payload_text"]:
            payload_mismatch_ids.append(expected_id_str)
        if raw_row["correlation_scope"] != scope:
            scope_mismatch_ids.append(expected_id_str)
        if raw_row["parse_status"] not in ("success", "partial"):
            status_invalid_ids.append(expected_id_str)

        ev_candidates = events_by_creator.get(actual_raw_id, [])
        if len(ev_candidates) != 1:
            if len(ev_candidates) == 0:
                missing_ids.append(expected_id_str)
            else:
                duplicate_ids.append(expected_id_str)
            continue

        ev_row = ev_candidates[0]
        ev_locator = (ev_row["id"], ev_row["received_at"])
        matched_event_locators.add(ev_locator)

        if len(events_by_locator.get(ev_locator, [])) != 1:
            duplicate_ids.append(expected_id_str)
        if (
            raw_row["event_id"] != ev_row["id"]
            or raw_row["event_received_at"] != ev_row["received_at"]
            or ev_row["creator_raw_id"] != actual_raw_id
        ):
            locator_mismatch_ids.append(expected_id_str)
        if enforce_exact_raw_id and ev_row["id"] != item["raw_id"]:
            locator_mismatch_ids.append(expected_id_str)
        if ev_row["correlation_scope"] != scope:
            scope_mismatch_ids.append(expected_id_str)

    unexpected_raw_ids = [str(r["raw_id"]) for r in raw_rows if r["raw_id"] not in matched_raw_ids]
    unexpected_event_ids = [
        str(e["id"]) for e in event_rows if (e["id"], e["received_at"]) not in matched_event_locators
    ]

    raw_status_counts: dict[str, int] = {}
    for row in raw_rows:
        st = row["parse_status"]
        raw_status_counts[st] = raw_status_counts.get(st, 0) + 1

    integrity_passed = (
        len(missing_ids) == 0
        and len(duplicate_ids) == 0
        and len(unexpected_raw_ids) == 0
        and len(unexpected_event_ids) == 0
        and len(locator_mismatch_ids) == 0
        and len(scope_mismatch_ids) == 0
        and len(payload_mismatch_ids) == 0
        and len(status_invalid_ids) == 0
        and len(raw_rows) == len(manifest)
        and len(event_rows) == len(manifest)
    )

    return {
        "sent_total": len(manifest),
        "db_raw_syslogs_total": len(raw_rows),
        "db_raw_status_counts": raw_status_counts,
        "db_events_total": len(event_rows),
        "missing_count": len(set(missing_ids)),
        "duplicate_count": len(set(duplicate_ids)),
        "unexpected_count": len(set(unexpected_raw_ids + unexpected_event_ids)),
        "missing_ids": sorted(set(missing_ids)),
        "duplicate_ids": sorted(set(duplicate_ids)),
        "unexpected_raw_ids": sorted(set(unexpected_raw_ids)),
        "unexpected_event_ids": sorted(set(unexpected_event_ids)),
        "locator_mismatch_ids": sorted(set(locator_mismatch_ids)),
        "scope_mismatch_ids": sorted(set(scope_mismatch_ids)),
        "payload_mismatch_ids": sorted(set(payload_mismatch_ids)),
        "status_invalid_ids": sorted(set(status_invalid_ids)),
        "locator_match": len(locator_mismatch_ids) == 0 and len(missing_ids) == 0 and len(duplicate_ids) == 0,
        "integrity_passed": integrity_passed,
    }


async def _run_normalization_drill(
    *,
    dsn: str,
    scope: str,
    container: str,
    outage_seconds: float,
    manifest: list[dict[str, Any]],
    pre_count: int,
    on_before_stop: Any,
    on_after_start: Any,
) -> dict[str, Any]:
    store = NormalizationStore(dsn=dsn)
    runtime = NormalizationRuntime(store, scope=scope, queue_size=1000, retry_base=0.5)
    timeline: list[dict[str, Any]] = []

    await runtime.start()
    try:
        for item in manifest[:pre_count]:
            runtime.queue.put_nowait(item["envelope"])

        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and (
            runtime.metrics["normalized_success"] + runtime.metrics["normalized_partial"] < pre_count
        ):
            await asyncio.sleep(0.05)

        pre_done = runtime.metrics["normalized_success"] + runtime.metrics["normalized_partial"]
        if pre_done != pre_count:
            raise RuntimeError(f"Pre-outage normalized={pre_done} != {pre_count}")

        timeline.append(
            {
                "phase": "pre_outage_committed",
                "utc": datetime.now(timezone.utc).isoformat(),
                "runtime_state": runtime.state,
                "raw_committed": runtime.metrics["raw_committed"],
                "normalized_total": pre_done,
            }
        )

        # Ngắt DB
        outage_start_utc = datetime.now(timezone.utc)
        outage_start_mono = time.monotonic()
        on_before_stop()
        _docker_cmd("stop", container)
        timeline.append(
            {
                "phase": "db_stopped",
                "utc": outage_start_utc.isoformat(),
                "container": container,
            }
        )

        rejected_ids: list[str] = []
        for item in manifest[pre_count:]:
            try:
                runtime.queue.put_nowait(item["envelope"])
            except asyncio.QueueFull:
                rejected_ids.append(str(item["raw_id"]))

        observed_degraded = False
        sample_interval = min(30.0, max(1.0, outage_seconds / 10.0))
        while (time.monotonic() - outage_start_mono) < outage_seconds:
            remaining = outage_seconds - (time.monotonic() - outage_start_mono)
            await asyncio.sleep(min(sample_interval, max(0.1, remaining)))
            snap = runtime.snapshot()
            if snap["state"] == "degraded":
                observed_degraded = True
            timeline.append(
                {
                    "phase": "during_outage_sample",
                    "utc": datetime.now(timezone.utc).isoformat(),
                    "elapsed_seconds": round(time.monotonic() - outage_start_mono, 2),
                    "runtime_state": snap["state"],
                    "queue_depth": snap["queue_depth"],
                    "raw_committed": snap["raw_committed"],
                    "normalized_success": snap["normalized_success"],
                    "coverage_state": snap["coverage_state"],
                }
            )

        # Phục hồi DB
        _docker_cmd("start", container)
        _wait_db_healthy(container, timeout_seconds=60.0)
        on_after_start()
        db_recovered_utc = datetime.now(timezone.utc)
        outage_actual_seconds = round(time.monotonic() - outage_start_mono, 2)
        recovery_start_mono = time.monotonic()
        timeline.append(
            {
                "phase": "db_recovered",
                "utc": db_recovered_utc.isoformat(),
                "outage_duration_seconds": outage_actual_seconds,
            }
        )

        total_expected = len(manifest)
        recovery_deadline = time.monotonic() + 60.0
        while time.monotonic() < recovery_deadline and (
            runtime.metrics["normalized_success"] + runtime.metrics["normalized_partial"] < total_expected
            or runtime.state == "degraded"
        ):
            await asyncio.sleep(0.05)

        worker_recovery_seconds = round(time.monotonic() - recovery_start_mono, 3)
        post_recovery_state = runtime.state
    finally:
        await runtime.stop(timeout=10.0)

    reconcile = _reconcile_manifest(dsn, scope=scope, manifest=manifest, enforce_exact_raw_id=True)
    reconcile["integrity_passed"] = (
        reconcile["integrity_passed"]
        and runtime.metrics["shutdown_uncommitted"] == 0
        and len(rejected_ids) == 0
        and observed_degraded
        and post_recovery_state == "running"
    )

    return {
        "pipeline_mode": "normalization_runtime",
        "config": {
            "queue_size": 1000,
            "retry_base": 0.5,
            "scope": scope,
        },
        "timing": {
            "outage_start_utc": outage_start_utc.isoformat(),
            "db_recovered_utc": db_recovered_utc.isoformat(),
            "outage_duration_seconds": outage_actual_seconds,
            "worker_recovery_seconds": worker_recovery_seconds,
        },
        "runtime": {
            "observed_degraded": observed_degraded,
            "post_recovery_state": post_recovery_state,
            "final_state": runtime.state,
            "rejected_count": len(rejected_ids),
            "rejected_ids": rejected_ids,
            "shutdown_uncommitted": runtime.metrics["shutdown_uncommitted"],
            "raw_committed": runtime.metrics["raw_committed"],
            "normalized_success": runtime.metrics["normalized_success"],
            "normalized_partial": runtime.metrics["normalized_partial"],
            "normalized_failed": runtime.metrics["normalized_failed"],
        },
        "counts": reconcile,
        "timeline": timeline,
    }


async def _run_batch_drill(
    *,
    dsn: str,
    scope: str,
    container: str,
    outage_seconds: float,
    manifest: list[dict[str, Any]],
    pre_count: int,
    on_before_stop: Any,
    on_after_start: Any,
) -> dict[str, Any]:
    config = BatchWriterConfig(dsn=dsn, correlation_scope=scope)
    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(queue=queue, config=config)
    timeline: list[dict[str, Any]] = []

    await worker.start()
    try:
        for item in manifest[:pre_count]:
            await queue.put(item["raw_event"])

        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and worker.metrics.persisted_total < pre_count:
            await asyncio.sleep(0.1)
        if worker.metrics.persisted_total != pre_count:
            raise RuntimeError(f"Pre-outage persisted {worker.metrics.persisted_total} != {pre_count}")

        pre_snap = worker.metrics.snapshot()
        timeline.append(
            {
                "phase": "pre_outage_committed",
                "utc": datetime.now(timezone.utc).isoformat(),
                "persisted_total": pre_snap["persisted_total"],
                "batches_committed_total": pre_snap["batches_committed_total"],
            }
        )

        outage_start_utc = datetime.now(timezone.utc)
        outage_start_mono = time.monotonic()
        on_before_stop()
        _docker_cmd("stop", container)
        timeline.append(
            {
                "phase": "db_stopped",
                "utc": outage_start_utc.isoformat(),
                "container": container,
            }
        )

        for item in manifest[pre_count:]:
            await queue.put(item["raw_event"])

        sample_interval = min(30.0, max(1.0, outage_seconds / 10.0))
        while (time.monotonic() - outage_start_mono) < outage_seconds:
            remaining = outage_seconds - (time.monotonic() - outage_start_mono)
            await asyncio.sleep(min(sample_interval, max(0.1, remaining)))
            snap = worker.metrics.snapshot()
            timeline.append(
                {
                    "phase": "during_outage_sample",
                    "utc": datetime.now(timezone.utc).isoformat(),
                    "elapsed_seconds": round(time.monotonic() - outage_start_mono, 2),
                    "queue_size": queue.qsize(),
                    "persisted_total": snap["persisted_total"],
                    "batches_failed_total": snap["batches_failed_total"],
                    "retried_batches_total": snap["retried_batches_total"],
                    "dead_letter_events_total": snap["dead_letter_events_total"],
                }
            )

        _docker_cmd("start", container)
        _wait_db_healthy(container, timeout_seconds=60.0)
        on_after_start()
        db_recovered_utc = datetime.now(timezone.utc)
        outage_actual_seconds = round(time.monotonic() - outage_start_mono, 2)
        recovery_start_mono = time.monotonic()
        timeline.append(
            {
                "phase": "db_recovered",
                "utc": db_recovered_utc.isoformat(),
                "outage_duration_seconds": outage_actual_seconds,
            }
        )

        total_expected = len(manifest)
        recovery_deadline = time.monotonic() + 60.0
        while time.monotonic() < recovery_deadline and worker.metrics.persisted_total < total_expected:
            await asyncio.sleep(0.1)

        worker_recovery_seconds = round(time.monotonic() - recovery_start_mono, 3)
    finally:
        report = await worker.stop()

    reconcile = _reconcile_manifest(dsn, scope=scope, manifest=manifest, enforce_exact_raw_id=False)
    reconcile["integrity_passed"] = reconcile["integrity_passed"] and report.unpersisted_count == 0

    return {
        "pipeline_mode": "batch_insert_worker",
        "config": {
            "batch_size": config.batch_size,
            "flush_interval_seconds": config.flush_interval_seconds,
            "max_retries": config.max_retries,
            "retry_backoff_seconds": config.retry_backoff_seconds,
            "effective_max_buffer_size": config.effective_max_buffer_size,
            "shutdown_timeout_seconds": config.shutdown_timeout_seconds,
        },
        "timing": {
            "outage_start_utc": outage_start_utc.isoformat(),
            "db_recovered_utc": db_recovered_utc.isoformat(),
            "outage_duration_seconds": outage_actual_seconds,
            "worker_recovery_seconds": worker_recovery_seconds,
        },
        "worker": {
            "worker_persisted_total": worker.metrics.persisted_total,
            "worker_failed_events_total": worker.metrics.failed_events_total,
            "worker_dead_letter_events_total": worker.metrics.dead_letter_events_total,
            "worker_reconciled_duplicates_total": worker.metrics.reconciled_duplicates_total,
            "shutdown_unpersisted_count": report.unpersisted_count,
        },
        "counts": reconcile,
        "timeline": timeline,
    }


async def run_drill(
    *,
    pipeline: str,
    outage_seconds: float,
    container: str,
    output_path: Path,
    managed_container: bool = False,
) -> dict[str, Any]:
    run_uuid = uuid.uuid4()
    run_id = run_uuid.hex[:8]
    scope = f"replay:{run_uuid}"
    base_ts = datetime.now(timezone.utc)
    pre_count = 100
    outage_count = 50
    manifest = _build_manifest(base_ts, pre_count=pre_count, outage_count=outage_count, run_id=run_id)

    container_lease = ManagedContainerLease()
    stopped_external_container: Optional[str] = None

    try:
        if managed_container:
            target_container = f"n42-55-drill-{run_id}" if container == "n42-db" else container
            port = _free_port()
            _created_ref, dsn = _start_managed_container(target_container, port, lease=container_lease)
        else:
            target_container = container
            dsn = _load_dotenv_dsn()
            _wait_db_healthy(target_container, timeout_seconds=30.0)

        def on_before_stop() -> None:
            nonlocal stopped_external_container
            if not managed_container:
                stopped_external_container = target_container

        def on_after_start() -> None:
            nonlocal stopped_external_container
            stopped_external_container = None

        if pipeline == "normalization":
            drill_result = await _run_normalization_drill(
                dsn=dsn,
                scope=scope,
                container=target_container,
                outage_seconds=outage_seconds,
                manifest=manifest,
                pre_count=pre_count,
                on_before_stop=on_before_stop,
                on_after_start=on_after_start,
            )
        else:
            drill_result = await _run_batch_drill(
                dsn=dsn,
                scope=scope,
                container=target_container,
                outage_seconds=outage_seconds,
                manifest=manifest,
                pre_count=pre_count,
                on_before_stop=on_before_stop,
                on_after_start=on_after_start,
            )

        result = {
            "ticket": "N42-55",
            "correlation_scope": scope,
            "container": target_container,
            "managed_container": managed_container,
            "manifest_summary": {
                "total": len(manifest),
                "pre_outage": pre_count,
                "during_outage": outage_count,
                "sample_raw_ids": [str(item["raw_id"]) for item in manifest[:3]],
            },
            **drill_result,
        }

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        return result
    finally:
        # Đảm bảo khôi phục DB ngoài nếu bài đo thất bại giữa lúc DB đang bị dừng.
        if stopped_external_container is not None:
            subprocess.run(["docker", "start", stopped_external_container], check=False, capture_output=True)
            try:
                _wait_db_healthy(stopped_external_container, timeout_seconds=60.0)
            except Exception:
                pass
        # Chỉ xóa container được tạo thành công bởi chính lần kiểm thử này.
        container_lease.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description="Chạy bài đo gián đoạn TimescaleDB 5 phút cho N42-55")
    parser.add_argument("--pipeline", choices=("normalization", "batch"), default="normalization")
    parser.add_argument("--outage-seconds", type=float, default=300.0)
    parser.add_argument("--container", type=str, default="n42-db")
    parser.add_argument("--managed-container", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("docs/evidence/N42-55/outage_5min_result.json"),
    )
    args = parser.parse_args()

    result = asyncio.run(
        run_drill(
            pipeline=args.pipeline,
            outage_seconds=args.outage_seconds,
            container=args.container,
            output_path=args.output,
            managed_container=args.managed_container,
        )
    )
    print(json.dumps(result["counts"], indent=2, ensure_ascii=False))
    print(json.dumps(result["timing"], indent=2, ensure_ascii=False))
    if not result["counts"]["integrity_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
