"""Kiểm thử và đối chiếu dữ liệu Cisco IOS XR UP/DOWN trên TimescaleDB Storage v2 (N42-24).

Căn cứ:
- Jira N42-24: Đối chiếu dữ liệu Cisco IOS XR UP/DOWN trên TimescaleDB
- app/services/cisco_parser.py (N42-23)
- docker/migrations/20261201_n42_storage_v2_fresh.sql (Storage v2)
- tests/fixtures/contract_v1/event_view_ios_xr.json (N42-62)
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
import pytest

from app.services.cisco_parser import parse_cisco_syslog
from app.store.cisco_xr_validation import (
    CISCO_XR_VALIDATION_SAMPLES,
    TZ_PLUS_7,
    map_cisco_event_to_storage_v2,
    persist_cisco_event_v2,
    validate_cisco_xr_samples_on_db,
)

ROOT = Path(__file__).resolve().parents[1]
DDL_DIR = ROOT / "docker" / "migrations"
IMAGE = re.search(
    r"^\s+image: (timescale/timescaledb:\S+)$",
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8"),
    re.MULTILINE,
)[1]


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def _docker_available() -> bool:
    try:
        return _docker("info", "--format", "{{.ServerVersion}}", check=False).returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_postgres(container: str) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        ready = _docker("exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "n42", "-d", "n42", check=False)
        if ready.returncode == 0:
            return
        if _docker("inspect", "-f", "{{.State.Status}}", container).stdout.strip() == "exited":
            break
        time.sleep(0.5)
    logs = _docker("logs", container, check=False)
    pytest.fail(logs.stdout + logs.stderr)


def test_map_cisco_xr_up_down_to_storage_v2_unit() -> None:
    """Kiểm tra ánh xạ CiscoAlertEvent -> Storage v2 (raw_syslogs + events) không cần DB."""
    received_at = datetime(2026, 11, 13, 2, 6, 46, tzinfo=timezone.utc)

    for sample in CISCO_XR_VALIDATION_SAMPLES:
        parsed = parse_cisco_syslog(
            sample["raw_message"],
            sample["source_ip"],
            received_at=received_at,
            source_timezone=TZ_PLUS_7,
        )
        mapped = map_cisco_event_to_storage_v2(parsed)
        raw_row = mapped.raw_row
        ev_row = mapped.event_row

        # Đối chiếu IP nguồn khi thiếu hostname
        assert ev_row["source_ip"] == "192.0.2.10"
        assert ev_row["hostname"] == "192.0.2.10"

        # Giữ nguyên facility/severity là None khi thiếu PRI (không tự điền vendor_severity=3)
        assert ev_row["facility"] is None
        assert ev_row["severity"] is None
        assert ev_row["attributes"]["vendor_severity"] == 3
        assert ev_row["attributes"]["normalized_severity"] == "MAJOR"
        assert ev_row["attributes"]["severity_source"] == "VENDOR"
        assert ev_row["attributes"]["severity_label"] == "UNKNOWN"

        # Đối chiếu cổng, trạng thái UP/DOWN và card_location
        assert ev_row["attributes"]["interface"] == "TenGigE0/1/0/4"
        assert ev_row["attributes"]["state"] == sample["expected_state"]
        assert ev_row["attributes"]["card_location"] == "LC/0/1/CPU0"

        # Đối chiếu thời điểm sự kiện và tiếp nhận
        assert ev_row["event_time"] == datetime.fromisoformat(sample["expected_event_time"])
        assert ev_row["time_status"] == "inferred"
        assert ev_row["received_at"] == received_at

        # Đối chiếu vị trí lưu raw_payload trong raw_syslogs (không nằm trong events)
        assert "raw_payload" not in ev_row
        assert raw_row["raw_payload"] == sample["raw_message"]
        assert raw_row["ingest_source"] == "udp"
        assert raw_row["parse_status"] == "success"


def test_map_cisco_fallback_to_storage_v2_unit() -> None:
    """Bản tin fallback không tạo event_row và được ghi nhận failed ở raw_syslogs."""
    received_at = datetime(2026, 11, 13, 2, 6, 46, tzinfo=timezone.utc)
    raw_bad = "<199>LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: %PKT_INFRA-LINK-3-UPDOWN : bad"
    fallback_ev = parse_cisco_syslog(raw_bad, "192.0.2.10", received_at=received_at, source_timezone=TZ_PLUS_7)

    assert fallback_ev.parse_status == "fallback"
    assert fallback_ev.parse_error == "invalid_pri"

    mapped = map_cisco_event_to_storage_v2(fallback_ev)
    assert mapped.event_row is None
    assert mapped.raw_row["raw_payload"] == raw_bad
    assert mapped.raw_row["parse_status"] == "failed"
    assert mapped.raw_row["parse_error"] == "invalid_pri"


@pytest.mark.skipif(not _docker_available(), reason="Requires Docker Engine")
def test_cisco_xr_up_down_storage_v2_timescaledb_validation() -> None:
    """Ghi 2 mẫu Cisco IOS XR UP/DOWN vào TimescaleDB Storage v2 và đối soát qua locator."""
    container = f"n42-24-val-{uuid.uuid4().hex[:10]}"
    host_port = _find_free_port()
    mounts = {
        ROOT / "docker" / "init-db.sql": "/docker-entrypoint-initdb.d/10-init-n42.sql",
        ROOT / "docker" / "init-sonar-db.sql": "/docker-entrypoint-initdb.d/20-init-sonar.sql",
        DDL_DIR: "/opt/n42/migrations",
        ROOT / "docker" / "default-rules.sql": "/opt/n42/default-rules.sql",
    }
    mount_args: list[str] = []
    for src, dst in mounts.items():
        mount_args.extend(["--mount", f"type=bind,source={src},target={dst},readonly"])

    try:
        _docker(
            "run",
            "-d",
            "--name",
            container,
            "-p",
            f"127.0.0.1:{host_port}:5432",
            "-e",
            "POSTGRES_DB=n42",
            "-e",
            "POSTGRES_USER=n42",
            "-e",
            "POSTGRES_PASSWORD=n42_local_dev",
            *mount_args,
            IMAGE,
        )
        _wait_for_postgres(container)

        conn = psycopg2.connect(
            host="127.0.0.1",
            port=host_port,
            dbname=os.environ.get("PGDATABASE", "n42"),
            user=os.environ.get("PGUSER", "n42"),
            password=os.environ.get("PGPASSWORD", "n42_local_dev"),
        )
        try:
            received_at = datetime(2026, 11, 13, 2, 6, 46, tzinfo=timezone.utc)
            results = validate_cisco_xr_samples_on_db(conn, received_at=received_at)
            assert len(results) == 2

            for sample, res in zip(CISCO_XR_VALIDATION_SAMPLES, results):
                actual = res["actual"]
                attrs = actual["attributes"]

                assert actual["source_ip"] == "192.0.2.10"
                assert actual["hostname"] == "192.0.2.10"
                assert actual["facility"] is None
                assert actual["severity"] is None
                assert actual["vendor"] == "cisco"
                assert actual["program"] == "ifmgr"
                assert actual["mnemonic"] == "PKT_INFRA-LINK-3-UPDOWN"
                assert actual["category"] == "link_status"
                assert actual["normalization_status"] == "success"
                assert actual["time_status"] == "inferred"
                assert actual["event_time"] == datetime.fromisoformat(sample["expected_event_time"])
                assert actual["received_at"] == received_at

                assert attrs["interface"] == "TenGigE0/1/0/4"
                assert attrs["state"] == sample["expected_state"]
                assert attrs["card_location"] == "LC/0/1/CPU0"
                assert attrs["vendor_severity"] == 3
                assert attrs["severity_label"] == "UNKNOWN"

                # Đối chiếu bản tin gốc tại raw_syslogs qua creator_raw_id và locator
                assert actual["raw_payload"] == sample["raw_message"]
                assert actual["ingest_source"] == "udp"
                assert actual["raw_parse_status"] == "success"
                assert actual["raw_event_id"] == actual["event_id"]
                assert actual["raw_event_received_at"] == actual["received_at"]

                # Xác nhận bản ghi đã nằm trong chunk của hypertable events
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT c.chunk_name
                        FROM public.events e
                        JOIN timescaledb_information.chunks c
                          ON e.tableoid = to_regclass(format('%%I.%%I', c.chunk_schema, c.chunk_name))
                        WHERE e.id = %s::uuid
                          AND e.received_at = %s
                          AND c.hypertable_name = 'events';
                        """,
                        (actual["event_id"], actual["received_at"]),
                    )
                    chunk_row = cur.fetchone()
                    assert chunk_row is not None and chunk_row[0]

            # Kiểm chứng 1 (Fallback): bản tin fallback chỉ cập nhật raw_syslogs='failed', không vào bảng events
            raw_bad = "<199>LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: %PKT_INFRA-LINK-3-UPDOWN : bad"
            fallback_ev = parse_cisco_syslog(raw_bad, "192.0.2.10", received_at=received_at, source_timezone=TZ_PLUS_7)
            fb_event_id, fb_recv_at, fb_raw_id = persist_cisco_event_v2(conn, fallback_ev)
            assert fb_event_id is None
            assert fb_recv_at == received_at

            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT raw_payload, parse_status, parse_error, event_id, event_received_at
                    FROM public.raw_syslogs
                    WHERE raw_id = %s::uuid;
                    """,
                    (str(fb_raw_id),),
                )
                fb_raw_row = cur.fetchone()
                assert fb_raw_row == (raw_bad, "failed", "invalid_pri", None, None)

                cur.execute(
                    "SELECT count(*) FROM public.events WHERE creator_raw_id = %s::uuid;",
                    (str(fb_raw_id),),
                )
                assert cur.fetchone()[0] == 0

            # Kiểm chứng 2 (Event insert failure): ghi events lỗi vẫn giữ nguyên raw_syslogs đã commit
            valid_ev = parse_cisco_syslog(
                CISCO_XR_VALIDATION_SAMPLES[0]["raw_message"],
                "192.0.2.10",
                received_at=received_at,
                source_timezone=TZ_PLUS_7,
            )
            broken_ev = valid_ev.model_copy(update={"program": "x" * 101})

            with pytest.raises(psycopg2.Error):
                persist_cisco_event_v2(conn, broken_ev)

            with conn.cursor() as cur:
                cur.execute(
                    "SELECT count(*) FROM public.events WHERE id = %s::uuid;",
                    (str(broken_ev.id),),
                )
                assert cur.fetchone()[0] == 0

                cur.execute(
                    """
                    SELECT raw_payload, parse_status, event_id, event_received_at
                    FROM public.raw_syslogs
                    WHERE raw_payload = %s AND parse_status = 'pending'
                    ORDER BY received_at DESC
                    LIMIT 1;
                    """,
                    (broken_ev.raw_payload,),
                )
                preserved_raw = cur.fetchone()
                assert preserved_raw == (broken_ev.raw_payload, "pending", None, None)
        finally:
            conn.close()
    finally:
        _docker("rm", "-f", "-v", container, check=False)
