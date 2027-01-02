"""N42-110: Multi-vendor (Cisco IOS XR + Juniper vMX/vJunos) source runner & reconciler.

Supports two reproducible modes:
1. ``fixture``: Registers/syncs Cisco + Juniper sources on a running N42 server,
   replays deterministic seeded UP/DOWN + same-port + missing-metadata + malformed +
   unregistered-source batches concurrently over UDP, waits for queue/DB drain,
   reconciles Storage v2 ``raw_syslogs`` and ``events`` by locator ``(id, received_at)``,
   and exits non-zero if any verification check fails.
2. ``pnetlab``: Syncs real PNETLab router sources (default timezone ``UTC``), queries
   Storage v2 using ``--since-utc`` or ``--lookback-seconds`` (default 300s), verifies
   raw/event locators and drill-down API, and exits non-zero if zero records are found
   or any verification check fails.
"""

from __future__ import annotations

import argparse
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import http.cookiejar
import inspect
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import psycopg2
from psycopg2.extras import RealDictCursor

DEFAULT_SEED = "n42-110-seed-20261223"
SHARED_INTERFACE = "GigabitEthernet0/0/0/0"

FIXTURE_CORPUS_DIR = Path(__file__).resolve().parents[1] / "tests" / "parsers" / "fixtures"
_ISO_TIME_COMPONENT_RE = re.compile(r"[T ]\d{2}:\d{2}")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _compute_raw_sha256(raw_payload: str, raw_encoding: str | None = None) -> str:
    """Hash original datagram bytes, decoding base64 when raw_encoding == 'base64'."""
    if raw_encoding == "base64":
        try:
            return hashlib.sha256(base64.b64decode(raw_payload, validate=True)).hexdigest()
        except ValueError:
            pass
    return hashlib.sha256(raw_payload.encode("utf-8")).hexdigest()


def _count_nonempty_lines(path: Path) -> int:
    return sum(1 for line in path.read_bytes().splitlines() if line.strip())


def _parse_iso_utc(raw: str) -> datetime:
    if not isinstance(raw, str):
        raise ValueError("timestamp must be a string")
    text = raw.strip()
    if not _ISO_TIME_COMPONENT_RE.search(text):
        raise ValueError(f"ISO-8601 timestamp must include a time component (got {raw!r})")
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class ApiClient:
    """Thin HTTP JSON client supporting both prototype-admin and PR #66 local auth."""

    def __init__(self, api_base: str, *, origin: str | None = None) -> None:
        self.api_base = api_base.rstrip("/")
        self.origin = origin
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))
        self.csrf_token: str | None = None

    def login_local(self, username: str, password: str) -> None:
        if not self.origin:
            raise RuntimeError("--auth-origin is required when using --auth-username (PR #66 local auth)")
        status, body = self.request("POST", "/api/auth/login", {"username": username, "password": password})
        if status != 200:
            raise RuntimeError(f"Local auth login failed: HTTP {status} {body}")
        for cookie in self.cookies:
            if cookie.name == "n42_csrf":
                self.csrf_token = cookie.value
                break
        if not self.csrf_token:
            raise RuntimeError("Local auth login succeeded (HTTP 200) without setting n42_csrf cookie")

    def request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        timeout: float = 10.0,
    ) -> tuple[int, dict]:
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout):
            raise ValueError(f"timeout must be a finite positive number (got {timeout!r})")
        if timeout <= 0.0:
            raise TimeoutError(f"HTTP request timeout budget exhausted ({timeout}s)")
        url = f"{self.api_base}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"}
        if self.origin:
            headers["Origin"] = self.origin
        if self.csrf_token and method in ("POST", "PATCH", "PUT", "DELETE"):
            headers["X-CSRF-Token"] = self.csrf_token
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=float(timeout)) as resp:
                raw_text = resp.read().decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(raw_text)
                except json.JSONDecodeError:
                    return resp.status, {"detail": raw_text, "_non_json": True}
                if not isinstance(parsed, dict):
                    return resp.status, {"data": parsed}
                return resp.status, parsed
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(body)
            except json.JSONDecodeError:
                return exc.code, {"detail": body}


def _send_udp(source_ip: str, target_host: str, target_port: int, payload: bytes) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((source_ip, 0))
        sock.sendto(payload, (target_host, target_port))


def _parse_ip_list(raw: str) -> list[str]:
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts:
        raise ValueError("at least one IP address is required")
    validated: list[str] = []
    for part in parts:
        try:
            validated.append(str(ipaddress.ip_address(part)))
        except ValueError as exc:
            raise ValueError(f"invalid IP address {part!r}") from exc
    return list(dict.fromkeys(validated))


def _device_diff_patch(existing: dict, spec: dict) -> dict:
    """Return PATCH fields required so an existing device matches ``spec`` without dropping existing IPs."""
    patch: dict = {}
    if existing.get("status") != spec.get("status", "active"):
        patch["status"] = spec.get("status", "active")
    if existing.get("vendor") != spec.get("vendor"):
        patch["vendor"] = spec.get("vendor")
    existing_ips = list(dict.fromkeys(existing.get("allowed_ips") or []))
    merged_ips = list(dict.fromkeys([*existing_ips, *(spec.get("allowed_ips") or [])]))
    if merged_ips != existing_ips:
        patch["allowed_ips"] = merged_ips
    existing_channels = list(dict.fromkeys(existing.get("channels") or []))
    merged_channels = list(dict.fromkeys([*existing_channels, *(spec.get("channels") or [])]))
    if merged_channels != existing_channels:
        patch["channels"] = merged_channels
    if existing.get("interface_layer") != spec.get("interface_layer"):
        patch["interface_layer"] = spec.get("interface_layer")
    existing_tp = existing.get("time_policy") or {}
    for key in ("timezone_name", "reference_year", "clock_verified"):
        if key in spec and existing_tp.get(key) != spec[key]:
            patch[key] = spec[key]
    return patch


def _ensure_device(client: ApiClient, spec: dict) -> dict:
    status, body = client.request("POST", "/api/v1/devices", spec)
    if status == 201:
        body.pop("device_token", None)
        return body
    if status == 409:
        q = urllib.parse.quote(spec["hostname"])
        list_status, listed = client.request("GET", f"/api/v1/devices?q={q}")
        if list_status != 200:
            raise RuntimeError(f"Failed to query existing device {spec['hostname']}: HTTP {list_status} {listed}")
        for item in listed.get("items", []):
            if item["hostname"] == spec["hostname"]:
                patch = _device_diff_patch(item, spec)
                if not patch:
                    return item
                p_status, updated = client.request("PATCH", f"/api/v1/devices/{item['device_id']}", patch)
                if p_status != 200:
                    raise RuntimeError(
                        f"Existing device {spec['hostname']} drifted ({patch}) and PATCH failed: "
                        f"HTTP {p_status} {updated}"
                    )
                return updated
        raise RuntimeError(
            f"POST /api/v1/devices returned 409 Conflict for {spec['hostname']!r}, "
            f"but GET /api/v1/devices?q={q} found no matching hostname"
        )
    raise RuntimeError(f"Failed to register device {spec['hostname']}: HTTP {status} {body}")


def build_fixture_cases(cisco_host: str, juniper_host: str, unverified_host: str) -> list[dict]:
    """Deterministic seeded cases covering all N42-110 Acceptance Criteria."""
    return [
        {
            "case_id": "N42-110-CISCO-01",
            "group": "valid_concurrent_shared_port",
            "source_type": "fixture",
            "vendor": "cisco",
            "source_key": "cisco_primary",
            "expected_status": "success",
            "expected_hostname": cisco_host,
            "expected_vendor": "cisco",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": SHARED_INTERFACE,
            "expected_interface_state": "DOWN",
            "expected_interface_layer": "physical",
            "expected_event_time_present": True,
            "expected_event_time": "2026-12-23T07:00:01.100000+00:00",
            "expected_time_status": "inferred",
            "expected_diagnostics": [],
            "payload": (
                f"<187>{cisco_host} LC/0/0/CPU0:Dec 23 14:00:01.100 +07: ifmgr[193]: "
                f"%PKT_INFRA-LINK-3-UPDOWN : Interface {SHARED_INTERFACE}, changed state to Down"
            ),
        },
        {
            "case_id": "N42-110-CISCO-02",
            "group": "valid_concurrent_shared_port",
            "source_type": "fixture",
            "vendor": "cisco",
            "source_key": "cisco_primary",
            "expected_status": "success",
            "expected_hostname": cisco_host,
            "expected_vendor": "cisco",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": SHARED_INTERFACE,
            "expected_interface_state": "UP",
            "expected_interface_layer": "physical",
            "expected_event_time_present": True,
            "expected_event_time": "2026-12-23T07:00:05.200000+00:00",
            "expected_time_status": "inferred",
            "expected_diagnostics": [],
            "payload": (
                f"<187>{cisco_host} LC/0/0/CPU0:Dec 23 14:00:05.200 +07: ifmgr[193]: "
                f"%PKT_INFRA-LINK-3-UPDOWN : Interface {SHARED_INTERFACE}, changed state to Up"
            ),
        },
        {
            "case_id": "N42-110-JUNIPER-01",
            "group": "valid_concurrent_jvrr_em1",
            "source_type": "fixture",
            "vendor": "juniper",
            "source_key": "juniper_primary",
            "expected_status": "success",
            "expected_hostname": juniper_host,
            "expected_vendor": "juniper",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": "em1",
            "expected_interface_state": "DOWN",
            "expected_if_admin_status": "UP",
            "expected_interface_layer": "physical",
            "expected_event_time_present": True,
            "expected_event_time": "2026-12-23T07:00:02.150000+00:00",
            "expected_time_status": "parsed",
            "expected_diagnostics": [],
            "payload": (
                f"<132>Dec 23 14:00:02.150 2026 +07:00 {juniper_host} mib2d[11256]: "
                "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 501, ifAdminStatus up(1), ifOperStatus down(2), ifName em1"
            ),
        },
        {
            "case_id": "N42-110-JUNIPER-02",
            "group": "valid_concurrent_jvrr_em1",
            "source_type": "fixture",
            "vendor": "juniper",
            "source_key": "juniper_primary",
            "expected_status": "success",
            "expected_hostname": juniper_host,
            "expected_vendor": "juniper",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": "em1",
            "expected_interface_state": "UP",
            "expected_if_admin_status": "UP",
            "expected_interface_layer": "physical",
            "expected_event_time_present": True,
            "expected_event_time": "2026-12-23T07:00:06.250000+00:00",
            "expected_time_status": "parsed",
            "expected_diagnostics": [],
            "payload": (
                f"<133>Dec 23 14:00:06.250 2026 +07:00 {juniper_host} mib2d[11256]: "
                "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 501, ifAdminStatus up(1), ifOperStatus up(1), ifName em1"
            ),
        },
        {
            "case_id": "N42-110-JUNIPER-03",
            "group": "valid_concurrent_shared_port",
            "source_type": "fixture",
            "vendor": "juniper",
            "source_key": "juniper_primary",
            "expected_status": "success",
            "expected_hostname": juniper_host,
            "expected_vendor": "juniper",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": SHARED_INTERFACE,
            "expected_interface_state": "DOWN",
            "expected_if_admin_status": "DOWN",
            "expected_interface_layer": "physical",
            "expected_event_time_present": True,
            "expected_event_time": "2026-12-23T07:00:03.300000+00:00",
            "expected_time_status": "parsed",
            "expected_diagnostics": [],
            "payload": (
                f"<132>Dec 23 14:00:03.300 2026 +07:00 {juniper_host} mib2d[11256]: "
                "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 502, ifAdminStatus down(2), ifOperStatus down(2), "
                f"ifName {SHARED_INTERFACE}"
            ),
        },
        {
            "case_id": "N42-110-JUNIPER-04",
            "group": "valid_concurrent_shared_port",
            "source_type": "fixture",
            "vendor": "juniper",
            "source_key": "juniper_primary",
            "expected_status": "success",
            "expected_hostname": juniper_host,
            "expected_vendor": "juniper",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": SHARED_INTERFACE,
            "expected_interface_state": "UP",
            "expected_if_admin_status": "UP",
            "expected_interface_layer": "physical",
            "expected_event_time_present": True,
            "expected_event_time": "2026-12-23T07:00:07.400000+00:00",
            "expected_time_status": "parsed",
            "expected_diagnostics": [],
            "payload": (
                f"<133>Dec 23 14:00:07.400 2026 +07:00 {juniper_host} mib2d[11256]: "
                "%DAEMON-5-SNMP_TRAP_LINK_UP: ifIndex 502, ifAdminStatus up(1), ifOperStatus up(1), "
                f"ifName {SHARED_INTERFACE}"
            ),
        },
        {
            "case_id": "N42-110-META-01",
            "group": "missing_metadata",
            "source_type": "fixture",
            "vendor": "juniper",
            "source_key": "juniper_primary",
            "expected_status": "partial",
            "expected_hostname": juniper_host,
            "expected_vendor": "juniper",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": None,
            "expected_interface_state": None,
            "expected_interface_layer": "physical",
            "expected_event_time_present": True,
            "expected_event_time": "2026-12-23T07:01:00+00:00",
            "expected_time_status": "parsed",
            "expected_diagnostics": ["MISSING_GROUP_FIELD", "missing_interface_or_state"],
            "payload": (
                f"<132>Dec 23 14:01:00.000 2026 +07:00 {juniper_host} mib2d[11256]: "
                "%DAEMON-4-SNMP_TRAP_LINK_DOWN: ifIndex 503, ifAdminStatus up(1), ifOperStatus down(2)"
            ),
        },
        {
            "case_id": "N42-110-META-02",
            "group": "missing_metadata",
            "source_type": "fixture",
            "vendor": "cisco",
            "source_key": "cisco_unverified",
            "expected_status": "partial",
            "expected_hostname": unverified_host,
            "expected_vendor": "cisco",
            "expected_event_type": "interface_state_change",
            "expected_interface_name": "GigabitEthernet0/0/0/1",
            "expected_interface_state": "DOWN",
            "expected_interface_layer": "physical",
            "expected_event_time_present": False,
            "expected_event_time": None,
            "expected_time_status": "unknown",
            "expected_diagnostics": ["UNVERIFIED_DEVICE_CLOCK", "UNKNOWN_EVENT_TIME"],
            "payload": (
                f"{unverified_host} LC/0/0/CPU0:Dec 23 14:01:05.000 : ifmgr[193]: "
                "%PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/1, changed state to Down"
            ),
        },
        {
            "case_id": "N42-110-ERR-01",
            "group": "malformed_log",
            "source_type": "fixture",
            "vendor": "cisco",
            "source_key": "cisco_primary",
            "expected_status": "failed",
            "expected_parse_error": "invalid_pri",
            "payload": (
                f"<199>{cisco_host} LC/0/0/CPU0:Dec 23 14:02:00.000 +07: ifmgr[193]: "
                f"%PKT_INFRA-LINK-3-UPDOWN : Interface {SHARED_INTERFACE}, changed state to Down"
            ),
        },
        {
            "case_id": "N42-110-ERR-02",
            "group": "malformed_log",
            "source_type": "fixture",
            "vendor": "unknown",
            "source_key": "cisco_primary",
            "expected_status": "failed",
            "expected_parse_error": "invalid_pri",
            "payload": "<<<not-a-valid-syslog-payload>>>",
        },
        {
            "case_id": "N42-110-UNREG-01",
            "group": "unregistered_source",
            "source_type": "fixture",
            "vendor": "cisco",
            "source_key": "unregistered",
            "expected_status": "rejected_unregistered_ip",
            "payload": (
                f"<187>{cisco_host} LC/0/0/CPU0:Dec 23 14:03:00.000 +07: ifmgr[193]: "
                f"%PKT_INFRA-LINK-3-UPDOWN : Interface {SHARED_INTERFACE}, changed state to Down"
            ),
        },
    ]


def _callable_accepts_kwarg(fn, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD
        or (p.name == name and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY))
        for p in params
    )


def _wait_for_drain(
    dsn: str,
    client: ApiClient,
    since_utc: datetime,
    *,
    target_ips: list[str],
    timeout_s: float,
    min_finalized: int = 0,
    expected_scope: str | None = "live",
) -> tuple[int, dict, dict]:
    """Poll pipeline health and DB until queue is drained within timeout_s."""
    if not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool) or not math.isfinite(timeout_s):
        raise ValueError(f"timeout_s must be a finite non-negative number (got {timeout_s!r})")
    if timeout_s < 0.0:
        raise ValueError(f"timeout_s must be >= 0 (got {timeout_s!r})")

    effective_timeout = float(timeout_s)
    start = time.monotonic()
    deadline = start + effective_timeout
    health_status, health = 0, {}
    pending_cnt, finalized_cnt = 0, 0
    last_poll_error: str | None = None
    health_accepts_timeout = _callable_accepts_kwarg(client.request, "timeout")
    db_accepts_connect_timeout = _callable_accepts_kwarg(psycopg2.connect, "connect_timeout")
    db_accepts_options = _callable_accepts_kwarg(psycopg2.connect, "options")

    while True:
        poll_error: str | None = None
        remaining_http = deadline - time.monotonic()
        if remaining_http <= 0.0:
            poll_error = last_poll_error or f"deadline exceeded before health poll (timeout={effective_timeout}s)"
        else:
            try:
                if health_accepts_timeout:
                    health_status, health = client.request("GET", "/api/pipeline/health", timeout=remaining_http)
                else:
                    health_status, health = client.request("GET", "/api/pipeline/health")
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
                health_status, health = 0, {}
                poll_error = f"health_poll_error={exc}"

        if poll_error is None:
            remaining_db = deadline - time.monotonic()
            if remaining_db <= 0.0:
                poll_error = f"deadline exceeded after health poll (timeout={effective_timeout}s)"
            else:
                conn = None
                try:
                    connect_kwargs: dict = {}
                    if db_accepts_connect_timeout:
                        connect_kwargs["connect_timeout"] = max(1, math.ceil(remaining_db))
                    if db_accepts_options:
                        stmt_timeout_ms = max(1, int(remaining_db * 1000))
                        connect_kwargs["options"] = f"-c statement_timeout={stmt_timeout_ms}"
                    conn = psycopg2.connect(dsn, **connect_kwargs)
                    remaining_query = deadline - time.monotonic()
                    if remaining_query <= 0.0:
                        poll_error = f"deadline exceeded after DB connect (timeout={effective_timeout}s)"
                    else:
                        with conn, conn.cursor() as cur:
                            stmt_ms = max(1, int(remaining_query * 1000))
                            cur.execute("SELECT set_config('statement_timeout', %s, true)", (f"{stmt_ms}ms",))
                            if expected_scope is not None:
                                cur.execute(
                                    """
                                    SELECT count(*) FILTER (WHERE parse_status = 'pending'),
                                           count(*) FILTER (WHERE parse_status <> 'pending')
                                    FROM public.raw_syslogs
                                    WHERE received_at >= %s
                                      AND correlation_scope = %s
                                      AND source_metadata->>'source_ip' = ANY(%s)
                                    """,
                                    (since_utc, expected_scope, target_ips),
                                )
                            else:
                                cur.execute(
                                    """
                                    SELECT count(*) FILTER (WHERE parse_status = 'pending'),
                                           count(*) FILTER (WHERE parse_status <> 'pending')
                                    FROM public.raw_syslogs
                                    WHERE received_at >= %s
                                      AND source_metadata->>'source_ip' = ANY(%s)
                                    """,
                                    (since_utc, target_ips),
                                )
                            pending_cnt, finalized_cnt = cur.fetchone()
                except psycopg2.Error as exc:
                    poll_error = f"db_poll_error={exc}"
                finally:
                    if conn is not None:
                        conn.close()

        last_poll_error = poll_error
        queue_depth = health.get("queue_depth") if isinstance(health, dict) else None
        in_flight = health.get("in_flight") if isinstance(health, dict) else None
        health_state = health.get("state") if isinstance(health, dict) else None
        health_ready = health.get("ready") if isinstance(health, dict) and "ready" in health else True
        health_ok = poll_error is None and health_status == 200 and health_state == "running" and health_ready is True
        queue_empty = isinstance(queue_depth, int) and not isinstance(queue_depth, bool) and queue_depth == 0
        not_in_flight = in_flight is False
        now = time.monotonic()
        elapsed_raw = now - start
        deadline_exceeded = now > deadline
        conditions_met = (
            health_ok and queue_empty and not_in_flight and pending_cnt == 0 and finalized_cnt >= min_finalized
        )
        drained = conditions_met and not deadline_exceeded
        if drained or now >= deadline:
            elapsed_out = round(elapsed_raw, 3)
            if deadline_exceeded and elapsed_out <= effective_timeout:
                elapsed_out = round(elapsed_raw, 6)
            if deadline_exceeded and elapsed_out <= effective_timeout:
                elapsed_out = elapsed_raw
            if deadline_exceeded and elapsed_out <= effective_timeout:
                elapsed_out = math.nextafter(effective_timeout, math.inf)
            reasons: list[str] = []
            if not drained:
                if deadline_exceeded:
                    reasons.append(f"deadline exceeded (elapsed={elapsed_out}s > timeout={effective_timeout}s)")
                if last_poll_error:
                    reasons.append(last_poll_error)
                if not health_ok and not last_poll_error:
                    if health_status != 200:
                        reasons.append(f"health_status={health_status}")
                    if health_state != "running":
                        reasons.append(f"health_state={health_state!r}")
                    if health_ready is not True:
                        reasons.append(f"health_ready={health_ready!r}")
                if not queue_empty:
                    reasons.append(f"queue_depth={queue_depth!r}")
                if not not_in_flight:
                    reasons.append(f"in_flight={in_flight!r}")
                if pending_cnt > 0:
                    reasons.append(f"pending_rows={pending_cnt}")
                if finalized_cnt < min_finalized:
                    reasons.append(f"finalized_rows={finalized_cnt}<min_finalized={min_finalized}")
            drain_status = {
                "drained": drained,
                "timed_out": not drained,
                "deadline_exceeded": deadline_exceeded,
                "timeout_seconds": effective_timeout,
                "elapsed_seconds": elapsed_out,
                "health_status": health_status,
                "queue_depth": queue_depth,
                "in_flight": in_flight,
                "pending_rows": int(pending_cnt),
                "finalized_rows": int(finalized_cnt),
                "min_finalized": int(min_finalized),
                "reason": None if drained else (f"drain timeout after {effective_timeout}s: " + ", ".join(reasons)),
            }
            return health_status, health, drain_status
        remaining_sleep = deadline - now
        time.sleep(min(0.1, remaining_sleep))


def reconcile_storage_v2(
    dsn: str,
    client: ApiClient,
    since_utc: datetime,
    *,
    target_ips: list[str],
    target_device_ids: list[str],
    unregistered_ips: list[str] | None = None,
    source_type: str = "fixture",
    expected_scope: str | None = "live",
) -> dict:
    """Query Storage v2 raw_syslogs + events scoped to target devices and verify locator drill-down API."""
    unreg_ips = list(dict.fromkeys(unregistered_ips or []))
    unregistered_raw_rows = 0
    unregistered_event_rows = 0
    conn = psycopg2.connect(dsn)
    try:
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT r.raw_id::text AS raw_id,
                       r.raw_payload,
                       r.parse_status,
                       r.parse_error,
                       r.ingest_source,
                       r.source_metadata->>'source_ip' AS raw_source_ip,
                       COALESCE(
                           r.source_metadata->>'payload_encoding',
                           r.source_metadata->>'raw_encoding'
                       ) AS raw_encoding,
                       r.received_at AS raw_received_at,
                       r.correlation_scope AS raw_scope,
                       r.event_id::text AS event_id,
                       r.event_received_at,
                       e.id::text AS ev_id,
                       e.received_at AS ev_received_at,
                       e.creator_raw_id::text AS creator_raw_id,
                       e.event_time,
                       e.time_status,
                       e.device_id::text AS device_id,
                       e.source_ip AS ev_source_ip,
                       e.hostname,
                       e.vendor,
                       e.event_type,
                       e.correlation_scope AS ev_scope,
                       e.normalization_status,
                       e.attributes,
                       e.source_metadata->'diagnostics' AS diagnostics,
                       e.source_metadata->'parser_details'->>'if_admin_status' AS if_admin_status
                FROM public.raw_syslogs r
                LEFT JOIN public.events e
                  ON e.id = r.event_id
                 AND e.received_at = r.event_received_at
                WHERE r.received_at >= %s
                  AND (%s::text IS NULL OR r.correlation_scope = %s::text)
                  AND (
                      (e.device_id IS NOT NULL AND e.device_id::text = ANY(%s))
                      OR r.source_metadata->>'source_ip' = ANY(%s)
                  )
                ORDER BY r.received_at ASC
                """,
                (since_utc, expected_scope, expected_scope, target_device_ids, target_ips),
            )
            rows = cur.fetchall()
            if unreg_ips:
                cur.execute(
                    """
                    SELECT count(*) AS cnt
                    FROM public.raw_syslogs
                    WHERE received_at >= %s
                      AND (%s::text IS NULL OR correlation_scope = %s::text)
                      AND source_metadata->>'source_ip' = ANY(%s)
                    """,
                    (since_utc, expected_scope, expected_scope, unreg_ips),
                )
                unregistered_raw_rows = int(cur.fetchone()["cnt"])
                cur.execute(
                    """
                    SELECT count(*) AS cnt
                    FROM public.events
                    WHERE received_at >= %s
                      AND (%s::text IS NULL OR correlation_scope = %s::text)
                      AND source_ip = ANY(%s)
                    """,
                    (since_utc, expected_scope, expected_scope, unreg_ips),
                )
                unregistered_event_rows = int(cur.fetchone()["cnt"])
    finally:
        conn.close()

    records = []
    counts = {
        "raw_total": len(rows),
        "pending": 0,
        "success": 0,
        "partial": 0,
        "failed": 0,
        "events_total": 0,
        "raw_api_verified": 0,
        "unregistered_raw_rows": unregistered_raw_rows,
        "unregistered_event_rows": unregistered_event_rows,
    }
    for row in rows:
        if row["parse_status"] == "pending":
            counts["pending"] += 1
        else:
            status = row["normalization_status"] or row["parse_status"]
            if status in counts:
                counts[status] += 1
        drill_ok = None
        if row["ev_id"] and row["ev_received_at"]:
            counts["events_total"] += 1
            q = urllib.parse.urlencode({"received_at": row["ev_received_at"].isoformat()})
            try:
                code, body = client.request("GET", f"/api/v1/events/{row['ev_id']}/raws?{q}")
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
                code, body = 0, {}
            drill_ok = (
                code == 200
                and body.get("total", 0) >= 1
                and any(item["raw_id"] == row["raw_id"] and item["is_creator"] for item in body.get("items", []))
            )
            if drill_ok:
                counts["raw_api_verified"] += 1
        records.append(
            {
                "source_type": source_type,
                "raw_id": row["raw_id"],
                "raw_encoding": row.get("raw_encoding"),
                "raw_sha256": _compute_raw_sha256(row["raw_payload"], row.get("raw_encoding")),
                "raw_source_ip": row["raw_source_ip"],
                "parse_status": row["parse_status"],
                "parse_error": row["parse_error"],
                "event_locator": (
                    {"id": row["ev_id"], "received_at": row["ev_received_at"].isoformat()} if row["ev_id"] else None
                ),
                "creator_raw_id_matches": (row["creator_raw_id"] == row["raw_id"]) if row["ev_id"] else None,
                "event_time": row["event_time"].isoformat() if row["event_time"] else None,
                "time_status": row["time_status"],
                "device_id": row["device_id"],
                "hostname": row["hostname"],
                "vendor": row["vendor"],
                "event_type": row["event_type"],
                "correlation_scope": row["ev_scope"] or row["raw_scope"],
                "normalization_status": row["normalization_status"],
                "interface_name": (row["attributes"] or {}).get("interface_name"),
                "interface_state": (row["attributes"] or {}).get("interface_state"),
                "if_admin_status": row.get("if_admin_status"),
                "interface_layer": (row["attributes"] or {}).get("interface_layer"),
                "diagnostics": row["diagnostics"],
                "raw_api_drilldown_ok": drill_ok,
            }
        )
    return {"counts": counts, "records": records}


def _is_valid_iso_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        _parse_iso_utc(value)
    except ValueError:
        return False
    return True


def _reconcile_fixture_cases(sent_cases: list[dict], records: list[dict]) -> tuple[list[dict], list[str]]:
    """Match each sent_case 1-to-1 against DB records including normalized fields, event_time, and diagnostics."""
    errors: list[str] = []
    case_results: list[dict] = []
    consumed_indices: set[int] = set()

    for case in sent_cases:
        case_id = case.get("case_id", "<unknown>")
        expected_status = case.get("expected_status")
        expected_sha = case.get("payload_sha256")
        expected_ip = case.get("source_ip")
        expected_device_id = case.get("expected_device_id")
        expected_scope = case.get("expected_scope", "live")

        if expected_status == "rejected_unregistered_ip":
            leaked = [rec for rec in records if rec.get("raw_source_ip") == expected_ip]
            if leaked:
                errors.append(
                    f"fixture case {case_id}: unregistered source {expected_ip} leaked {len(leaked)} row(s) into DB"
                )
            case_results.append(
                {
                    "case_id": case_id,
                    "source_type": case.get("source_type", "fixture"),
                    "source_ip": expected_ip,
                    "expected_status": expected_status,
                    "actual_status": "leaked_to_db" if leaked else "rejected_unregistered_ip",
                    "matched": len(leaked) == 0,
                    "raw_id": None,
                    "event_locator": None,
                    "device_id": None,
                    "correlation_scope": None,
                }
            )
            continue

        match_idx: int | None = None
        for idx, rec in enumerate(records):
            if idx in consumed_indices:
                continue
            if rec.get("raw_sha256") == expected_sha and rec.get("raw_source_ip") == expected_ip:
                match_idx = idx
                break

        if match_idx is None:
            errors.append(f"fixture case {case_id}: missing DB record for sha={expected_sha} source_ip={expected_ip}")
            case_results.append(
                {
                    "case_id": case_id,
                    "source_type": case.get("source_type", "fixture"),
                    "source_ip": expected_ip,
                    "expected_status": expected_status,
                    "actual_status": "missing",
                    "matched": False,
                    "raw_id": None,
                    "event_locator": None,
                    "device_id": None,
                    "correlation_scope": None,
                }
            )
            continue

        consumed_indices.add(match_idx)
        rec = records[match_idx]
        case_errors: list[str] = []

        if expected_status == "failed":
            actual_status = rec.get("parse_status")
            if actual_status != "failed":
                case_errors.append(f"expected parse_status='failed', got {actual_status!r}")
            if rec.get("event_locator") is not None:
                case_errors.append(f"expected no event_locator for failed case, got {rec.get('event_locator')}")
            if rec.get("device_id") is not None:
                case_errors.append(f"expected device_id=None for failed case, got {rec.get('device_id')!r}")
            if rec.get("normalization_status") is not None:
                case_errors.append(
                    f"expected normalization_status=None for failed case, got {rec.get('normalization_status')!r}"
                )
            if rec.get("raw_api_drilldown_ok") is not None:
                case_errors.append(
                    f"expected raw_api_drilldown_ok=None for failed case, got {rec.get('raw_api_drilldown_ok')!r}"
                )
            if expected_scope is not None and rec.get("correlation_scope") != expected_scope:
                case_errors.append(
                    f"expected correlation_scope={expected_scope!r} for failed case, "
                    f"got {rec.get('correlation_scope')!r}"
                )
            if "expected_parse_error" in case and case["expected_parse_error"] is not None:
                if rec.get("parse_error") != case["expected_parse_error"]:
                    case_errors.append(
                        f"expected parse_error={case['expected_parse_error']!r}, got {rec.get('parse_error')!r}"
                    )
        else:
            actual_status = rec.get("normalization_status") or rec.get("parse_status")
            if actual_status != expected_status:
                case_errors.append(f"expected status={expected_status!r}, got {actual_status!r}")
            loc = rec.get("event_locator")
            if not (isinstance(loc, dict) and loc.get("id") and loc.get("received_at")):
                case_errors.append(f"missing or invalid event_locator ({loc!r})")
            if rec.get("creator_raw_id_matches") is not True:
                case_errors.append("creator_raw_id does not match raw_id")
            if rec.get("raw_api_drilldown_ok") is not True:
                case_errors.append("raw drill-down API verification failed")
            if expected_device_id is not None and rec.get("device_id") != expected_device_id:
                case_errors.append(f"expected device_id={expected_device_id!r}, got {rec.get('device_id')!r}")
            if "expected_hostname" in case and case["expected_hostname"] is not None:
                if rec.get("hostname") != case["expected_hostname"]:
                    case_errors.append(f"expected hostname={case['expected_hostname']!r}, got {rec.get('hostname')!r}")
            if expected_scope is not None and rec.get("correlation_scope") != expected_scope:
                case_errors.append(
                    f"expected correlation_scope={expected_scope!r}, got {rec.get('correlation_scope')!r}"
                )

            expected_vendor = case.get("expected_vendor") or case.get("vendor")
            if expected_vendor is not None and rec.get("vendor") != expected_vendor:
                case_errors.append(f"expected vendor={expected_vendor!r}, got {rec.get('vendor')!r}")

            if "expected_event_type" in case:
                if rec.get("event_type") != case["expected_event_type"]:
                    case_errors.append(
                        f"expected event_type={case['expected_event_type']!r}, got {rec.get('event_type')!r}"
                    )
            elif expected_status == "success" and not rec.get("event_type"):
                case_errors.append("missing event_type on success case")

            if "expected_interface_name" in case:
                if rec.get("interface_name") != case["expected_interface_name"]:
                    case_errors.append(
                        f"expected interface_name={case['expected_interface_name']!r}, "
                        f"got {rec.get('interface_name')!r}"
                    )
            elif expected_status == "success" and not rec.get("interface_name"):
                case_errors.append("missing interface_name on success case")

            if "expected_interface_state" in case:
                if rec.get("interface_state") != case["expected_interface_state"]:
                    case_errors.append(
                        f"expected interface_state={case['expected_interface_state']!r}, "
                        f"got {rec.get('interface_state')!r}"
                    )
            elif expected_status == "success" and not rec.get("interface_state"):
                case_errors.append("missing interface_state on success case")

            if "expected_if_admin_status" in case and case["expected_if_admin_status"] is not None:
                if rec.get("if_admin_status") != case["expected_if_admin_status"]:
                    case_errors.append(
                        f"expected if_admin_status={case['expected_if_admin_status']!r}, "
                        f"got {rec.get('if_admin_status')!r}"
                    )

            if "expected_interface_layer" in case and case["expected_interface_layer"] is not None:
                if rec.get("interface_layer") != case["expected_interface_layer"]:
                    case_errors.append(
                        f"expected interface_layer={case['expected_interface_layer']!r}, "
                        f"got {rec.get('interface_layer')!r}"
                    )

            expect_event_time = case.get("expected_event_time_present", expected_status == "success")
            actual_event_time = rec.get("event_time")
            if expect_event_time:
                if not _is_valid_iso_timestamp(actual_event_time):
                    case_errors.append(f"missing or invalid event_time ({actual_event_time!r})")
                elif case.get("expected_event_time"):
                    if _parse_iso_utc(actual_event_time) != _parse_iso_utc(case["expected_event_time"]):
                        case_errors.append(
                            f"expected event_time={case['expected_event_time']!r}, got {actual_event_time!r}"
                        )
            else:
                if actual_event_time is not None:
                    case_errors.append(f"expected event_time=None, got {actual_event_time!r}")

            if "expected_time_status" in case and case["expected_time_status"] is not None:
                if rec.get("time_status") != case["expected_time_status"]:
                    case_errors.append(
                        f"expected time_status={case['expected_time_status']!r}, got {rec.get('time_status')!r}"
                    )

            actual_diags = rec.get("diagnostics")
            if expected_status == "partial":
                if not isinstance(actual_diags, list) or len(actual_diags) == 0:
                    case_errors.append(f"partial case missing required diagnostics, got {actual_diags!r}")
                elif "expected_diagnostics" in case:
                    expected_diags = case.get("expected_diagnostics") or []
                    missing_diags = [code for code in expected_diags if code not in actual_diags]
                    extra_diags = [code for code in actual_diags if code not in expected_diags]
                    if missing_diags:
                        case_errors.append(
                            f"partial case missing expected diagnostics {missing_diags} in {actual_diags}"
                        )
                    if extra_diags:
                        case_errors.append(
                            f"partial case has unexpected extra diagnostics {extra_diags} in {actual_diags}"
                        )
                    if not missing_diags and not extra_diags and Counter(actual_diags) != Counter(expected_diags):
                        case_errors.append(
                            f"partial case has duplicate diagnostics {actual_diags!r} (expected {expected_diags!r})"
                        )
            elif "expected_diagnostics" in case:
                expected_diags = case.get("expected_diagnostics") or []
                if not isinstance(actual_diags, list):
                    case_errors.append(f"expected diagnostics list {expected_diags!r}, got {actual_diags!r}")
                elif Counter(actual_diags) != Counter(expected_diags):
                    case_errors.append(f"expected diagnostics={expected_diags!r}, got {actual_diags!r}")

        if case_errors:
            errors.append(f"fixture case {case_id} (raw_id={rec.get('raw_id')}): " + "; ".join(case_errors))

        case_results.append(
            {
                "case_id": case_id,
                "source_type": case.get("source_type", "fixture"),
                "source_ip": expected_ip,
                "expected_status": expected_status,
                "actual_status": actual_status,
                "matched": len(case_errors) == 0,
                "raw_id": rec.get("raw_id"),
                "event_locator": rec.get("event_locator"),
                "device_id": rec.get("device_id"),
                "vendor": rec.get("vendor"),
                "event_type": rec.get("event_type"),
                "interface_name": rec.get("interface_name"),
                "interface_state": rec.get("interface_state"),
                "interface_layer": rec.get("interface_layer"),
                "event_time": rec.get("event_time"),
                "time_status": rec.get("time_status"),
                "diagnostics": rec.get("diagnostics"),
                "parse_error": rec.get("parse_error"),
                "correlation_scope": rec.get("correlation_scope"),
            }
        )

    extra_records = [rec for idx, rec in enumerate(records) if idx not in consumed_indices]
    if extra_records:
        extra_ids = [rec.get("raw_id") for rec in extra_records]
        errors.append(
            f"fixture mode found {len(extra_records)} unexpected extra DB record(s) not in sent_cases: {extra_ids}"
        )

    return case_results, errors


def build_pnetlab_summary(
    devices: dict[str, dict],
    records: list[dict],
    *,
    seed: str = DEFAULT_SEED,
    fixture_manifest_path: str | None = None,
) -> dict:
    """Build explicit separation of Cisco real UP/DOWN, Juniper real raw, and Juniper fixture UP/DOWN."""
    ip_to_key: dict[str, str] = {}
    by_source: dict[str, dict] = {}
    for key, dev in devices.items():
        allowed_ips = list(dev.get("allowed_ips") or [])
        for ip in allowed_ips:
            ip_to_key[ip] = key
        by_source[key] = {
            "source_type": "real_pnetlab",
            "device_id": dev.get("device_id"),
            "hostname": dev.get("hostname"),
            "vendor": dev.get("vendor"),
            "expected_ips": allowed_ips,
            "observed_ips": [],
            "raw_total": 0,
            "success": 0,
            "partial": 0,
            "failed": 0,
            "events_total": 0,
            "interface_state_change_events": 0,
            "device_mapping_mismatches": 0,
        }

    cisco_real_link_events: list[dict] = []
    for rec in records:
        src_ip = rec.get("raw_source_ip")
        src_key = ip_to_key.get(src_ip)
        if src_key is None:
            continue
        entry = by_source[src_key]
        if src_ip and src_ip not in entry["observed_ips"]:
            entry["observed_ips"].append(src_ip)
        entry["raw_total"] += 1
        status = rec.get("normalization_status") or rec.get("parse_status")
        if status in ("success", "partial", "failed"):
            entry[status] += 1
        if rec.get("event_locator"):
            entry["events_total"] += 1
        if rec.get("device_id") and rec.get("device_id") != entry["device_id"]:
            entry["device_mapping_mismatches"] += 1
        if rec.get("event_type") == "interface_state_change":
            entry["interface_state_change_events"] += 1
            if entry["vendor"] == "cisco":
                cisco_real_link_events.append(
                    {
                        "source_type": "real_pnetlab",
                        "raw_id": rec.get("raw_id"),
                        "event_locator": rec.get("event_locator"),
                        "device_id": rec.get("device_id"),
                        "hostname": rec.get("hostname"),
                        "source_ip": src_ip,
                        "correlation_scope": rec.get("correlation_scope"),
                        "event_time": rec.get("event_time"),
                        "interface_name": rec.get("interface_name"),
                        "interface_state": rec.get("interface_state"),
                        "interface_layer": rec.get("interface_layer"),
                        "raw_api_drilldown_ok": rec.get("raw_api_drilldown_ok"),
                    }
                )

    juniper_entry = by_source.get("juniper_primary", {})
    juniper_fixture_ref: dict = {
        "source_type": "fixture",
        "seed": seed,
        "manifest_path": fixture_manifest_path or "N42-CICD/N42-110_SOURCE_MANIFEST_STAGE1.json",
        "covered_case_ids": [
            "N42-110-JUNIPER-01",
            "N42-110-JUNIPER-02",
            "N42-110-JUNIPER-03",
            "N42-110-JUNIPER-04",
        ],
        "note": (
            "Juniper Link UP/DOWN (em1 and shared GigabitEthernet0/0/0/0) is verified via fixture mode "
            "because PNETLab JVRR (Junos vRR) lacks a PFE and emits 0 real SNMP_TRAP_LINK_UP/DOWN events."
        ),
    }
    if fixture_manifest_path and Path(fixture_manifest_path).exists():
        try:
            loaded = json.loads(Path(fixture_manifest_path).read_text(encoding="utf-8"))
            juniper_fixture_ref["fixture_verification_passed"] = loaded.get("verification_passed")
            juniper_fixture_ref["fixture_executed_at_utc"] = loaded.get("executed_at_utc")
        except (OSError, json.JSONDecodeError):
            pass

    return {
        "by_source": by_source,
        "cisco_real_link_up_down": {
            "source_type": "real_pnetlab",
            "count": len(cisco_real_link_events),
            "events": cisco_real_link_events,
        },
        "juniper_real_raw": {
            "source_type": "real_pnetlab",
            "device_id": juniper_entry.get("device_id"),
            "hostname": juniper_entry.get("hostname"),
            "observed_ips": juniper_entry.get("observed_ips", []),
            "raw_total": juniper_entry.get("raw_total", 0),
            "success": juniper_entry.get("success", 0),
            "partial": juniper_entry.get("partial", 0),
            "failed": juniper_entry.get("failed", 0),
            "interface_state_change_events": juniper_entry.get("interface_state_change_events", 0),
        },
        "juniper_fixture_link_up_down": juniper_fixture_ref,
    }


def _validate_drain_status(drain_status: object, prefix: str) -> list[str]:
    """Validate drain_status structure, numeric finiteness/bounds, and completion flags."""
    errs: list[str] = []
    if not isinstance(drain_status, dict):
        return [f"{prefix}: drain_status must be a JSON object (got {type(drain_status).__name__})"]
    elapsed_val = drain_status.get("elapsed_seconds")
    timeout_val = drain_status.get("timeout_seconds")
    elapsed_valid = (
        isinstance(elapsed_val, (int, float))
        and not isinstance(elapsed_val, bool)
        and math.isfinite(elapsed_val)
        and elapsed_val >= 0.0
    )
    timeout_valid = (
        isinstance(timeout_val, (int, float))
        and not isinstance(timeout_val, bool)
        and math.isfinite(timeout_val)
        and timeout_val >= 0.0
    )
    if not elapsed_valid:
        errs.append(f"{prefix}: invalid elapsed_seconds={elapsed_val!r} (expected finite number >= 0)")
    if not timeout_valid:
        errs.append(f"{prefix}: invalid timeout_seconds={timeout_val!r} (expected finite number >= 0)")
    elapsed_over_timeout = elapsed_valid and timeout_valid and elapsed_val > timeout_val
    if (
        drain_status.get("timed_out") is True
        or drain_status.get("drained") is not True
        or drain_status.get("deadline_exceeded") is True
        or elapsed_over_timeout
    ):
        reason = (
            drain_status.get("reason")
            or f"drained={drain_status.get('drained')!r}, timed_out={drain_status.get('timed_out')!r}, "
            f"elapsed={elapsed_val!r}s, timeout={timeout_val!r}s"
        )
        errs.append(f"{prefix}: {reason}")
    return errs


def verify_reconciliation(
    mode: str,
    health_status: int,
    health: dict,
    reconciled: dict,
    *,
    sent_cases: list[dict] | None = None,
    health_before: dict | None = None,
    devices: dict[str, dict] | None = None,
    expected_cisco_interface: str = SHARED_INTERFACE,
    expected_scope: str = "live",
    fixture_manifest_path: str | None = None,
    drain_status: dict | None = None,
) -> list[str]:
    """Return a list of verification error messages; empty list means PASS."""
    errors: list[str] = []
    counts = reconciled["counts"]
    records = reconciled.get("records") or []
    if health_status != 200:
        errors.append(f"pipeline health returned HTTP {health_status} (expected 200)")
    else:
        state = health.get("state") if isinstance(health, dict) else None
        if state != "running":
            errors.append(f"pipeline health state={state!r} (expected 'running')")
        if isinstance(health, dict) and "ready" in health and health.get("ready") is not True:
            errors.append(f"pipeline health ready={health.get('ready')!r} (expected True)")
        queue_depth = health.get("queue_depth") if isinstance(health, dict) else None
        in_flight = health.get("in_flight") if isinstance(health, dict) else None
        if not (isinstance(queue_depth, int) and not isinstance(queue_depth, bool) and queue_depth == 0):
            errors.append(f"pipeline queue is not drained: queue_depth={queue_depth!r} (expected 0)")
        if in_flight is not False:
            errors.append(f"pipeline still has in-flight work: in_flight={in_flight!r} (expected False)")
    if drain_status is not None:
        errors.extend(_validate_drain_status(drain_status, "pipeline drain did not complete before timeout"))
    if counts["pending"] > 0:
        errors.append(f"{counts['pending']} raw_syslogs rows are still pending")
    if counts["raw_api_verified"] != counts["events_total"]:
        errors.append(
            f"raw drill-down API verified {counts['raw_api_verified']}/{counts['events_total']} events "
            "(ensure N42_ENABLE_RAW_READ_API=true)"
        )
    bad_creators = [r["raw_id"] for r in records if r.get("creator_raw_id_matches") is False]
    if bad_creators:
        errors.append(f"creator_raw_id mismatch on {len(bad_creators)} events")

    if mode == "fixture":
        if not sent_cases:
            errors.append("fixture mode requires sent_cases for per-message reconciliation")
        else:
            _, case_errors = _reconcile_fixture_cases(sent_cases, records)
            errors.extend(case_errors)

        expected_rejected = sum(1 for c in (sent_cases or []) if c.get("expected_status") == "rejected_unregistered_ip")
        if health_before is None:
            errors.append(
                "fixture mode requires pre-run pipeline_health snapshot to verify rejected_unregistered_ip delta"
            )
        else:
            rejected_before = (health_before.get("udp_auth") or {}).get("rejected_unregistered_ip", 0)
            rejected_after = (health.get("udp_auth") or {}).get("rejected_unregistered_ip", 0)
            rejected_delta = rejected_after - rejected_before
            if rejected_delta < expected_rejected:
                errors.append(
                    f"fixture mode expected rejected_unregistered_ip delta>={expected_rejected}, "
                    f"got {rejected_delta} (before={rejected_before}, after={rejected_after})"
                )

        unreg_raws = counts.get("unregistered_raw_rows", 0)
        unreg_events = counts.get("unregistered_event_rows", 0)
        if unreg_raws > 0 or unreg_events > 0:
            errors.append(
                f"unregistered source created DB rows (raw_syslogs={unreg_raws}, events={unreg_events}; expected 0)"
            )
    elif mode == "pnetlab":
        if counts["raw_total"] == 0:
            errors.append(
                "pnetlab mode found 0 raw_syslogs rows in query window (check --since-utc / --lookback-seconds)"
            )
        if not devices:
            errors.append("pnetlab mode requires expected devices map for per-source reconciliation")
        else:
            ip_to_source: dict[str, tuple[str, dict]] = {}
            source_counts: dict[str, int] = {key: 0 for key in devices}
            for key, dev in devices.items():
                for ip in dev.get("allowed_ips") or []:
                    if ip in ip_to_source and ip_to_source[ip][0] != key:
                        errors.append(
                            f"pnetlab duplicate allowed_ip {ip!r} shared between "
                            f"{ip_to_source[ip][0]!r} and {key!r}"
                        )
                    else:
                        ip_to_source[ip] = (key, dev)

            verified_cisco_link_states: set[str] = set()
            cisco_device = devices.get("cisco_primary")

            for rec in records:
                src_ip = rec.get("raw_source_ip")
                if src_ip not in ip_to_source:
                    errors.append(f"pnetlab record raw_id={rec.get('raw_id')} has unexpected source_ip={src_ip!r}")
                    continue
                src_key, expected_dev = ip_to_source[src_ip]
                source_counts[src_key] += 1
                expected_device_id = expected_dev.get("device_id")
                actual_device_id = rec.get("device_id")
                loc = rec.get("event_locator")
                parse_status = rec.get("parse_status")
                expects_event = parse_status in ("success", "partial")
                has_event = (
                    expects_event
                    or loc is not None
                    or actual_device_id is not None
                    or rec.get("normalization_status") is not None
                )

                if actual_device_id is not None and actual_device_id != expected_device_id:
                    errors.append(
                        f"pnetlab device mapping mismatch on raw_id={rec.get('raw_id')}: "
                        f"source_ip={src_ip} mapped to device_id={actual_device_id!r}, "
                        f"expected {expected_device_id!r} ({src_key})"
                    )

                if has_event:
                    loc_ok = isinstance(loc, dict) and bool(loc.get("id")) and bool(loc.get("received_at"))
                    if not loc_ok:
                        errors.append(
                            f"pnetlab event raw_id={rec.get('raw_id')} (parse_status={parse_status!r}) "
                            f"has missing or invalid event_locator ({loc!r})"
                        )
                    if actual_device_id != expected_device_id:
                        if actual_device_id is None:
                            errors.append(
                                f"pnetlab event raw_id={rec.get('raw_id')} is missing device_id "
                                f"(expected {expected_device_id!r} for {src_key})"
                            )
                    if rec.get("correlation_scope") != expected_scope:
                        errors.append(
                            f"pnetlab event raw_id={rec.get('raw_id')} has correlation_scope="
                            f"{rec.get('correlation_scope')!r} (expected {expected_scope!r})"
                        )
                    if rec.get("creator_raw_id_matches") is not True:
                        errors.append(f"pnetlab event raw_id={rec.get('raw_id')} failed creator_raw_id check")
                    if rec.get("raw_api_drilldown_ok") is not True:
                        errors.append(
                            f"pnetlab event raw_id={rec.get('raw_id')} failed raw drill-down API check by locator"
                        )

                    if (
                        src_key == "cisco_primary"
                        and cisco_device is not None
                        and actual_device_id == expected_device_id
                        and rec.get("vendor") == "cisco"
                        and rec.get("event_type") == "interface_state_change"
                        and rec.get("interface_name") == expected_cisco_interface
                        and rec.get("correlation_scope") == expected_scope
                        and _is_valid_iso_timestamp(rec.get("event_time"))
                        and loc_ok
                        and rec.get("creator_raw_id_matches") is True
                        and rec.get("raw_api_drilldown_ok") is True
                        and rec.get("interface_state") in ("UP", "DOWN")
                    ):
                        verified_cisco_link_states.add(rec["interface_state"])

            for key, dev in devices.items():
                if source_counts.get(key, 0) == 0:
                    errors.append(
                        f"pnetlab mode missing required source '{key}' "
                        f"(hostname={dev.get('hostname')}, expected_ips={dev.get('allowed_ips')}, "
                        f"expected_device_id={dev.get('device_id')})"
                    )

            if cisco_device is None:
                errors.append("pnetlab mode requires 'cisco_primary' device definition")
            else:
                for required_state in ("DOWN", "UP"):
                    if required_state not in verified_cisco_link_states:
                        errors.append(
                            f"pnetlab mode missing verified Cisco {required_state} event "
                            f"(expected device_id={cisco_device.get('device_id')}, "
                            f"interface={expected_cisco_interface}, scope={expected_scope}, "
                            f"valid event_time and raw drill-down locator)"
                        )

        if fixture_manifest_path:
            manifest_file = Path(fixture_manifest_path)
            if not manifest_file.exists():
                errors.append(f"pnetlab mode referenced fixture manifest not found: {fixture_manifest_path}")
            else:
                try:
                    loaded_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f"pnetlab mode failed to read/parse fixture manifest {fixture_manifest_path}: {exc}")
                else:
                    if not isinstance(loaded_manifest, dict):
                        errors.append(
                            f"pnetlab mode referenced fixture manifest {fixture_manifest_path} is not a JSON object"
                        )
                    else:
                        if loaded_manifest.get("mode") != "fixture":
                            errors.append(
                                f"pnetlab mode referenced fixture manifest has mode={loaded_manifest.get('mode')!r} "
                                "(expected 'fixture')"
                            )
                        if loaded_manifest.get("verification_passed") is not True:
                            errors.append(
                                f"pnetlab mode referenced fixture manifest has "
                                f"verification_passed={loaded_manifest.get('verification_passed')!r} (expected True)"
                            )
                        if "verification_errors" not in loaded_manifest or not isinstance(
                            loaded_manifest.get("verification_errors"), list
                        ):
                            errors.append(
                                "pnetlab mode referenced fixture manifest missing required list 'verification_errors'"
                            )
                        elif loaded_manifest["verification_errors"]:
                            errors.append(
                                f"pnetlab mode referenced fixture manifest has non-empty "
                                f"verification_errors ({len(loaded_manifest['verification_errors'])} error(s))"
                            )
                        exit_code_val = loaded_manifest.get("exit_code")
                        if isinstance(exit_code_val, bool) or exit_code_val != 0:
                            errors.append(
                                f"pnetlab mode referenced fixture manifest has "
                                f"exit_code={exit_code_val!r} (expected 0)"
                            )
                        errors.extend(
                            _validate_drain_status(
                                loaded_manifest.get("drain_status"),
                                "pnetlab mode referenced fixture manifest drain_status invalid",
                            )
                        )
                        manifest_reconciled = loaded_manifest.get("reconciliation")
                        if not isinstance(manifest_reconciled, dict) or not isinstance(
                            manifest_reconciled.get("counts"), dict
                        ):
                            errors.append(
                                "pnetlab mode referenced fixture manifest missing required 'reconciliation.counts'"
                            )
                        else:
                            raw_total = manifest_reconciled["counts"].get("raw_total", 0)
                            if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total <= 0:
                                errors.append(
                                    f"pnetlab mode referenced fixture manifest has invalid raw_total={raw_total!r}"
                                )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="N42-110 Multi-vendor Syslog runner & Storage v2 reconciler")
    parser.add_argument("--mode", choices=("fixture", "pnetlab"), default="fixture")
    parser.add_argument("--api-base", default="http://127.0.0.1:8000")
    parser.add_argument("--db-dsn", required=True, help="PostgreSQL/TimescaleDB Storage v2 DSN")
    parser.add_argument("--udp-host", default="127.0.0.1")
    parser.add_argument("--udp-port", type=int, default=5514)
    parser.add_argument("--cisco-host", default="xrv")
    parser.add_argument("--cisco-ip", default="127.0.0.1")
    parser.add_argument("--cisco-interface", default=SHARED_INTERFACE)
    parser.add_argument("--juniper-host", default="JVRR")
    parser.add_argument("--juniper-ip", default="127.0.0.2")
    parser.add_argument("--unverified-ip", default="127.0.0.4")
    parser.add_argument("--unregistered-ip", default="127.0.0.3")
    parser.add_argument(
        "--timezone", default=None, help="Device timezone (default: +07:00 for fixture, UTC for pnetlab)"
    )
    parser.add_argument("--since-utc", default=None, help="Explicit ISO-8601 UTC start window for DB reconciliation")
    parser.add_argument(
        "--lookback-seconds",
        type=float,
        default=None,
        help="Lookback window in seconds when --since-utc is omitted (default: 0 for fixture, 300 for pnetlab)",
    )
    parser.add_argument("--wait-seconds", type=float, default=10.0, help="Max wait time for queue/DB drain")
    parser.add_argument("--auth-username", default=None, help="Optional local admin username (PR #66 auth mode)")
    parser.add_argument(
        "--auth-password-env",
        default="N42_ADMIN_PASSWORD",
        help="Env var holding local admin password when --auth-username is set",
    )
    parser.add_argument("--auth-origin", default=None, help="Origin header required for PR #66 local auth")
    parser.add_argument("--seed", default=DEFAULT_SEED)
    parser.add_argument(
        "--fixture-manifest",
        default=None,
        help="Optional fixture manifest path referenced in pnetlab summary for Juniper UP/DOWN fixture evidence",
    )
    parser.add_argument("--output", required=True, help="Path to write JSON manifest & reconciliation report")
    args = parser.parse_args()

    tz_name = args.timezone or ("UTC" if args.mode == "pnetlab" else "+07:00")
    now_utc = datetime.now(timezone.utc)

    if not math.isfinite(args.wait_seconds) or args.wait_seconds < 0.0:
        parser.error(f"--wait-seconds must be a finite number >= 0 (got {args.wait_seconds!r})")
    if args.lookback_seconds is not None and (not math.isfinite(args.lookback_seconds) or args.lookback_seconds < 0.0):
        parser.error(f"--lookback-seconds must be a finite number >= 0 (got {args.lookback_seconds!r})")
    if args.since_utc:
        try:
            query_since = _parse_iso_utc(args.since_utc)
        except ValueError as exc:
            parser.error(f"invalid --since-utc value: {exc}")
    else:
        lookback = (
            args.lookback_seconds if args.lookback_seconds is not None else (300.0 if args.mode == "pnetlab" else 0.0)
        )
        query_since = now_utc - timedelta(seconds=lookback)

    try:
        cisco_ips = _parse_ip_list(args.cisco_ip)
        juniper_ips = _parse_ip_list(args.juniper_ip)
        unverified_ip = _parse_ip_list(args.unverified_ip)[0] if args.mode == "fixture" else args.unverified_ip
        unregistered_ip = _parse_ip_list(args.unregistered_ip)[0] if args.mode == "fixture" else args.unregistered_ip
    except ValueError as exc:
        parser.error(str(exc))

    ip_overlap = set(cisco_ips) & set(juniper_ips)
    if ip_overlap:
        parser.error(f"--cisco-ip and --juniper-ip must not overlap: {sorted(ip_overlap)}")
    if args.mode == "fixture":
        used_registered = set(cisco_ips) | set(juniper_ips)
        if unverified_ip in used_registered:
            parser.error(f"--unverified-ip ({unverified_ip}) overlaps with primary device IPs")
        if unregistered_ip in (used_registered | {unverified_ip}):
            parser.error(f"--unregistered-ip ({unregistered_ip}) overlaps with registered device IPs")

    password: str | None = None
    if args.auth_username:
        if not args.auth_origin:
            parser.error("--auth-origin is required when using --auth-username")
        password = os.environ.get(args.auth_password_env)
        if not password:
            parser.error(f"environment variable {args.auth_password_env} is empty or unset")

    client = ApiClient(args.api_base, origin=args.auth_origin)
    if args.auth_username and password is not None:
        client.login_local(args.auth_username, password)

    devices = {
        "cisco_primary": _ensure_device(
            client,
            {
                "hostname": args.cisco_host,
                "vendor": "cisco",
                "allowed_ips": cisco_ips,
                "channels": ["udp"],
                "timezone_name": tz_name,
                "reference_year": 2026,
                "clock_verified": True,
                "interface_layer": "physical",
            },
        ),
        "juniper_primary": _ensure_device(
            client,
            {
                "hostname": args.juniper_host,
                "vendor": "juniper",
                "allowed_ips": juniper_ips,
                "channels": ["udp"],
                "timezone_name": tz_name,
                "reference_year": 2026,
                "clock_verified": True,
                "interface_layer": "physical",
            },
        ),
    }

    sent_cases = []
    min_finalized = 0
    health_before_status: int | None = None
    health_before: dict | None = None
    unregistered_ips: list[str] = []
    if args.mode == "fixture":
        unverified_host = f"{args.cisco_host}-unverified"
        devices["cisco_unverified"] = _ensure_device(
            client,
            {
                "hostname": unverified_host,
                "vendor": "cisco",
                "allowed_ips": [unverified_ip],
                "channels": ["udp"],
                "timezone_name": tz_name,
                "reference_year": 2026,
                "clock_verified": False,
                "interface_layer": "physical",
            },
        )
        ip_map = {
            "cisco_primary": cisco_ips[0],
            "juniper_primary": juniper_ips[0],
            "cisco_unverified": unverified_ip,
            "unregistered": unregistered_ip,
        }
        unregistered_ips = [unregistered_ip]
        health_before_status, health_before = client.request("GET", "/api/pipeline/health")
        cases = build_fixture_cases(args.cisco_host, args.juniper_host, unverified_host)
        cisco_cases = [c for c in cases if c["source_key"] in ("cisco_primary", "cisco_unverified", "unregistered")]
        juniper_cases = [c for c in cases if c["source_key"] == "juniper_primary"]

        def send_group(group_cases: list[dict]) -> None:
            for item in group_cases:
                _send_udp(ip_map[item["source_key"]], args.udp_host, args.udp_port, item["payload"].encode("utf-8"))
                time.sleep(0.02)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(send_group, cisco_cases)
            f2 = pool.submit(send_group, juniper_cases)
            f1.result()
            f2.result()

        min_finalized = 10
        expected_fields = (
            "expected_hostname",
            "expected_vendor",
            "expected_event_type",
            "expected_interface_name",
            "expected_interface_state",
            "expected_if_admin_status",
            "expected_interface_layer",
            "expected_event_time_present",
            "expected_event_time",
            "expected_time_status",
            "expected_diagnostics",
            "expected_parse_error",
        )
        sent_cases = [
            {
                "case_id": c["case_id"],
                "group": c["group"],
                "source_type": c["source_type"],
                "vendor": c["vendor"],
                "source_key": c["source_key"],
                "source_ip": ip_map[c["source_key"]],
                "expected_status": c["expected_status"],
                "expected_device_id": devices[c["source_key"]]["device_id"] if c["source_key"] in devices else None,
                "expected_scope": "live" if c["expected_status"] != "rejected_unregistered_ip" else None,
                **{k: c[k] for k in expected_fields if k in c},
                "payload_sha256": hashlib.sha256(c["payload"].encode("utf-8")).hexdigest(),
            }
            for c in cases
        ]

    target_ips = list(dict.fromkeys(ip for dev in devices.values() for ip in (dev.get("allowed_ips") or [])))
    target_device_ids = [dev["device_id"] for dev in devices.values()]

    health_status, health, drain_status = _wait_for_drain(
        args.db_dsn,
        client,
        query_since,
        target_ips=target_ips,
        timeout_s=args.wait_seconds,
        min_finalized=min_finalized,
    )
    reconciled = reconcile_storage_v2(
        args.db_dsn,
        client,
        query_since,
        target_ips=target_ips,
        target_device_ids=target_device_ids,
        unregistered_ips=unregistered_ips,
        source_type="real_pnetlab" if args.mode == "pnetlab" else "fixture",
    )
    verification_errors = verify_reconciliation(
        args.mode,
        health_status,
        health,
        reconciled,
        sent_cases=sent_cases if args.mode == "fixture" else None,
        health_before=health_before if health_before_status == 200 else None,
        devices=devices,
        expected_cisco_interface=args.cisco_interface,
        fixture_manifest_path=args.fixture_manifest if args.mode == "pnetlab" else None,
        drain_status=drain_status,
    )
    case_reconciliation = (
        _reconcile_fixture_cases(sent_cases, reconciled["records"])[0] if args.mode == "fixture" else []
    )
    pnetlab_summary = (
        build_pnetlab_summary(
            devices,
            reconciled["records"],
            seed=args.seed,
            fixture_manifest_path=args.fixture_manifest,
        )
        if args.mode == "pnetlab"
        else None
    )
    rejected_before = (
        (health_before.get("udp_auth") or {}).get("rejected_unregistered_ip", 0) if health_before else None
    )
    rejected_after = (health.get("udp_auth") or {}).get("rejected_unregistered_ip", 0)
    rejected_delta = (rejected_after - rejected_before) if rejected_before is not None else None

    cisco_corpus = FIXTURE_CORPUS_DIR / "cisco_ios_xr.jsonl"
    juniper_corpus = FIXTURE_CORPUS_DIR / "juniper_vmx_vjunos.jsonl"

    exit_code = 0 if len(verification_errors) == 0 else 1
    report = {
        "ticket": "N42-110",
        "mode": args.mode,
        "seed": args.seed,
        "executed_at_utc": now_utc.isoformat(),
        "query_since_utc": query_since.isoformat(),
        "device_timezone": tz_name,
        "correlation_scope": "live",
        "verification_passed": len(verification_errors) == 0,
        "exit_code": exit_code,
        "verification_errors": verification_errors,
        "drain_status": drain_status,
        "devices": {
            key: {
                "device_id": dev["device_id"],
                "hostname": dev["hostname"],
                "vendor": dev["vendor"],
                "allowed_ips": dev["allowed_ips"],
                "channels": dev["channels"],
                "interface_layer": dev["interface_layer"],
                "time_policy": dev["time_policy"],
            }
            for key, dev in devices.items()
        },
        "corpus_references_for_n42_88": {
            "cisco_ios_xr": {
                "path": "tests/parsers/fixtures/cisco_ios_xr.jsonl",
                "count": _count_nonempty_lines(cisco_corpus) if cisco_corpus.exists() else 0,
                "sha256": _sha256_file(cisco_corpus) if cisco_corpus.exists() else None,
            },
            "juniper_vmx_vjunos": {
                "path": "tests/parsers/fixtures/juniper_vmx_vjunos.jsonl",
                "count": _count_nonempty_lines(juniper_corpus) if juniper_corpus.exists() else 0,
                "sha256": _sha256_file(juniper_corpus) if juniper_corpus.exists() else None,
            },
        },
        "pipeline_health_before_status": health_before_status,
        "pipeline_health_before": health_before,
        "pipeline_health_status": health_status,
        "pipeline_health": health,
        "rejected_unregistered_delta": rejected_delta,
        "sent_cases": sent_cases,
        "case_reconciliation": case_reconciliation,
        "pnetlab_summary": pnetlab_summary,
        "reconciliation": reconciled,
    }
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    summary = {
        "output": str(out_path),
        "verification_passed": report["verification_passed"],
        "exit_code": exit_code,
        "pipeline_health_status": health_status,
        "drain_status": drain_status,
        "counts": reconciled["counts"],
        "errors": verification_errors,
    }
    print(json.dumps(summary, ensure_ascii=False))
    if verification_errors:
        print(f"VERIFICATION FAILED: {verification_errors}", file=sys.stderr)
        return exit_code
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
