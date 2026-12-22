"""Kịch bản thực nghiệm gián đoạn TimescaleDB 5 phút cho ticket N42-55.

Chạy độc lập ngoài CI (không đưa vào pytest mặc định) với container `n42-db`
và `BatchInsertWorker` dùng cấu hình mặc định:
- batch_size = 100
- flush_interval_seconds = 1.0
- max_retries = 3
- retry_backoff_seconds = 0.5
- effective_max_buffer_size = 1000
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
from typing import Any
import uuid

import psycopg2
from psycopg2.extras import RealDictCursor, register_uuid

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.models.raw_event import RawEvent  # noqa: E402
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


def _start_managed_container(name: str, port: int) -> str:
    image = (
        "timescale/timescaledb:latest-pg16" "@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731"
    )
    migrations_dir = ROOT / "docker" / "migrations"
    drill_secret = secrets.token_urlsafe(16)
    _docker_cmd(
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
    _wait_db_healthy(name, timeout_seconds=60.0)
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
        "/opt/n42/migrations/20261201_n42_storage_v2_fresh.sql",
    )
    return f"postgresql://n42:{drill_secret}@127.0.0.1:{port}/n42"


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


def _make_event(base_ts: datetime, index: int) -> RawEvent:
    ts = base_ts + timedelta(milliseconds=index * 10)
    state = "Down" if index % 2 == 0 else "Up"
    payload = (
        f"LC/0/1/CPU0:Dec 22 10:00:{index % 60:02d}.100 +00: ifmgr[193]: "
        f"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/{index % 16}, changed state to {state}"
    ).encode("utf-8")
    return RawEvent(
        payload=payload,
        source_ip=f"192.0.2.{10 + (index % 200)}",
        received_at=ts,
        channel="udp",
    )


async def run_drill(
    *, outage_seconds: float, container: str, output_path: Path, managed_container: bool = False
) -> dict[str, Any]:
    if managed_container:
        port = _free_port()
        dsn = _start_managed_container(container, port)
    else:
        dsn = _load_dotenv_dsn()
        _wait_db_healthy(container, timeout_seconds=30.0)

    run_id = uuid.uuid4().hex[:8]
    scope = f"replay:n42-55-drill-{run_id}"
    base_ts = datetime.now(timezone.utc)

    config = BatchWriterConfig(
        dsn=dsn,
        correlation_scope=scope,
    )
    queue: asyncio.Queue[RawEvent] = asyncio.Queue()
    worker = BatchInsertWorker(queue=queue, config=config)

    pre_count = 100
    outage_count = 50
    total_expected = pre_count + outage_count

    timeline: list[dict[str, Any]] = []
    await worker.start()

    # Phase 1: Pre-outage baseline
    for idx in range(pre_count):
        await queue.put(_make_event(base_ts, idx))

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline and worker.metrics.persisted_total < pre_count:
        await asyncio.sleep(0.1)
    assert (
        worker.metrics.persisted_total == pre_count
    ), f"Pre-outage persisted {worker.metrics.persisted_total} != {pre_count}"
    pre_snap = worker.metrics.snapshot()
    timeline.append(
        {
            "phase": "pre_outage_committed",
            "utc": datetime.now(timezone.utc).isoformat(),
            "persisted_total": pre_snap["persisted_total"],
            "batches_committed_total": pre_snap["batches_committed_total"],
        }
    )

    # Phase 2: Stop DB for outage_seconds
    outage_start_utc = datetime.now(timezone.utc)
    outage_start_mono = time.monotonic()
    _docker_cmd("stop", container)
    timeline.append(
        {
            "phase": "db_stopped",
            "utc": outage_start_utc.isoformat(),
            "container": container,
        }
    )

    for idx in range(pre_count, total_expected):
        await queue.put(_make_event(base_ts, idx))

    # Monitor queue & worker state during the outage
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

    # Phase 3: Start DB and measure recovery
    _docker_cmd("start", container)
    _wait_db_healthy(container, timeout_seconds=60.0)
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

    recovery_deadline = time.monotonic() + 60.0
    while time.monotonic() < recovery_deadline and worker.metrics.persisted_total < total_expected:
        await asyncio.sleep(0.1)

    worker_recovery_seconds = round(time.monotonic() - recovery_start_mono, 3)
    report = await worker.stop()

    # Phase 4: Reconcile DB records
    with psycopg2.connect(dsn) as conn:
        register_uuid(conn_or_curs=conn)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT parse_status, COUNT(*) AS cnt
                FROM public.raw_syslogs
                WHERE correlation_scope = %s
                GROUP BY parse_status;
                """,
                (scope,),
            )
            raw_status_counts = {row["parse_status"]: int(row["cnt"]) for row in cur.fetchall()}

            cur.execute(
                """
                SELECT raw_id, received_at, event_id, event_received_at
                FROM public.raw_syslogs
                WHERE correlation_scope = %s;
                """,
                (scope,),
            )
            raw_rows = list(cur.fetchall())

            cur.execute(
                """
                SELECT id, received_at, creator_raw_id
                FROM public.events
                WHERE correlation_scope = %s;
                """,
                (scope,),
            )
            event_rows = list(cur.fetchall())

    raw_ids = {row["raw_id"] for row in raw_rows}
    creator_ids = {row["creator_raw_id"] for row in event_rows}
    event_locators = {(row["id"], row["received_at"]) for row in event_rows}
    raw_locators = {(row["event_id"], row["event_received_at"]) for row in raw_rows}

    result = {
        "ticket": "N42-55",
        "correlation_scope": scope,
        "container": container,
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
        "counts": {
            "sent_total": total_expected,
            "pre_outage_sent": pre_count,
            "during_outage_sent": outage_count,
            "worker_persisted_total": worker.metrics.persisted_total,
            "worker_failed_events_total": worker.metrics.failed_events_total,
            "worker_dead_letter_events_total": worker.metrics.dead_letter_events_total,
            "worker_reconciled_duplicates_total": worker.metrics.reconciled_duplicates_total,
            "shutdown_unpersisted_count": report.unpersisted_count,
            "db_raw_syslogs_total": len(raw_rows),
            "db_raw_status_counts": raw_status_counts,
            "db_events_total": len(event_rows),
            "missing_count": max(0, total_expected - len(event_rows)),
            "duplicate_count": max(0, len(event_rows) - len(event_locators)),
            "locator_match": raw_locators == event_locators and raw_ids == creator_ids,
        },
        "timeline": timeline,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Chạy bài đo gián đoạn TimescaleDB 5 phút cho N42-55")
    parser.add_argument("--outage-seconds", type=float, default=300.0)
    parser.add_argument("--container", type=str, default="n42-db")
    parser.add_argument("--managed-container", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("docs/evidence/N42-55/outage_5min_result.json"),
    )
    args = parser.parse_args()

    try:
        result = asyncio.run(
            run_drill(
                outage_seconds=args.outage_seconds,
                container=args.container,
                output_path=args.output,
                managed_container=args.managed_container,
            )
        )
    finally:
        if args.managed_container:
            subprocess.run(["docker", "rm", "-f", "-v", args.container], check=False, capture_output=True)
    print(json.dumps(result["counts"], indent=2, ensure_ascii=False))
    print(json.dumps(result["timing"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
