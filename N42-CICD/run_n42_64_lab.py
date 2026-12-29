"""Run the committed N42-64 code against a dedicated Docker lab and real UDP.

Configuration and synthetic inputs live under N42-CICD/lab-n42-64-<UTC>.
Credentials are written only to Git-ignored *.env files, never the report.
Successful runs leave their own lab containers available for inspection.
"""

import argparse
import json
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import psycopg2
from psycopg2.extras import Json, RealDictCursor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DB_NAME = "n42_64_lab"
NAMES = {"db": "n42-64-live-db", "api": "n42-64-live-api", "worker": "n42-64-live-worker"}
NETWORK = "n42-64-live-net"
DB_PORT, API_PORT, UDP_PORT = 65464, 18064, 15564
DEVICE = UUID("00000000-0000-4000-8000-000000000064")


def now():
    return datetime.now(timezone.utc)


def docker(*args):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise RuntimeError(f"Docker {args[0]} failed: {result.stderr.strip()}")
    return (result.stdout + result.stderr if args[0] == "logs" else result.stdout).strip()


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def read_http(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{API_PORT}{path}", timeout=5) as response:
        return json.load(response)


def wait_for(check, timeout=45):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = check()
            if last:
                return last
        except (OSError, psycopg2.Error, urllib.error.URLError):
            pass
        time.sleep(0.5)
    raise RuntimeError(f"Condition did not become ready within {timeout}s; last={last}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    run_id = args.run_id
    if not run_id.replace("-", "").isalnum():
        raise ValueError("invalid run id")
    lab = ROOT / "N42-CICD" / f"lab-n42-64-{run_id}"
    lab.mkdir(exist_ok=False)
    report = {"run_id": run_id, "started_at_utc": now().isoformat(), "status": "PREPARING", "checks": []}
    password = secrets.token_urlsafe(30)
    conn = None

    def checkpoint(name, **details):
        report["phase"] = name
        report["updated_at_utc"] = now().isoformat()
        report.update(details)
        dump(lab / "result.json", report)
        print(json.dumps({"phase": name, **details}, ensure_ascii=False, default=str), flush=True)

    def query(statement, params=()):
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(statement, params)
            return [dict(row) for row in cursor.fetchall()]

    def snapshot(name):
        result = {
            "at_utc": now().isoformat(),
            "rules": query(
                "SELECT id,rule_key,version,handler_key,handler_revision,enabled,activated_at,"
                "alert_severity,definition FROM rules"
            ),
            "events": query(
                "SELECT id,received_at,event_time,time_status,source_ip,hostname,device_id,event_type,mnemonic,"
                "normalization_status,correlation_status,attributes,source_metadata,correlation_details "
                "FROM events ORDER BY received_at"
            ),
            "alerts": query("SELECT * FROM alerts ORDER BY first_seen"),
            "evidence": query("SELECT * FROM alert_events ORDER BY alert_id,event_received_at"),
            "history": query("SELECT * FROM alert_state_history ORDER BY alert_id,state_version"),
            "checkpoints": query("SELECT * FROM rule_group_states"),
            "pipeline": query("SELECT * FROM pipeline_runtime_status"),
            "http_health": read_http("/api/pipeline/health"),
            "http_alerts": read_http("/api/v1/alerts?rule_key=ip_conflict"),
        }
        dump(lab / f"{name}.json", result)
        return result

    def send(payload):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(payload.encode("utf-8"), ("127.0.0.1", UDP_PORT))

    try:
        report["commit"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        if report["commit"] != "c768c21ef826cc18c17b4e1f712870b7c079bb1c":
            raise RuntimeError("lab expected the reviewed c768c21 code")
        inventory = docker("ps", "-a", "--format", "{{.Names}}|{{.Image}}|{{.Status}}|{{.Ports}}")
        dump(lab / "existing-containers.json", {"inventory_before": inventory.splitlines()})
        existing_names = {line.split("|")[0] for line in inventory.splitlines()}
        if existing_names & set(NAMES.values()):
            raise RuntimeError("lab container name already exists; refusing to replace it")
        if NETWORK in docker("network", "ls", "--format", "{{.Name}}").splitlines():
            raise RuntimeError("lab network already exists; refusing to reuse it")
        for port, kind in (
            (DB_PORT, socket.SOCK_STREAM),
            (API_PORT, socket.SOCK_STREAM),
            (UDP_PORT, socket.SOCK_DGRAM),
        ):
            with socket.socket(socket.AF_INET, kind) as probe:
                probe.bind(("127.0.0.1", port))
        db_image = docker("image", "inspect", "322ae364eca3", "--format", "{{.Id}}")
        app_image = docker("image", "inspect", "n42-bgp-lab:local", "--format", "{{.Id}}")
        report["runtime_images"] = {"db": db_image, "app": app_image}
        report["containers"] = NAMES
        report["network"] = NETWORK
        report["endpoints"] = {
            "db": f"127.0.0.1:{DB_PORT}/{DB_NAME}",
            "http": f"http://127.0.0.1:{API_PORT}",
            "udp": f"127.0.0.1:{UDP_PORT}",
        }
        (lab / "db.env").write_text(
            f"POSTGRES_DB={DB_NAME}\nPOSTGRES_USER=postgres\nPOSTGRES_PASSWORD={password}\n", encoding="utf-8"
        )
        docker("network", "create", "--label", "task=N42-64", "--label", f"run={run_id}", NETWORK)
        docker(
            "run",
            "-d",
            "--name",
            NAMES["db"],
            "--network",
            NETWORK,
            "--network-alias",
            "db",
            "--label",
            "task=N42-64",
            "--label",
            f"run={run_id}",
            "--env-file",
            str(lab / "db.env"),
            "-p",
            f"127.0.0.1:{DB_PORT}:5432",
            db_image,
        )
        checkpoint("DB_STARTING")

        def connect_db():
            return psycopg2.connect(
                host="127.0.0.1", port=DB_PORT, user="postgres", password=password, dbname=DB_NAME, connect_timeout=2
            )

        conn = wait_for(connect_db, timeout=60)
        clock_before = now()
        db_clock = query("SELECT clock_timestamp() AS stamp")[0]["stamp"]
        clock_after = now()
        clock_bound_ms = (
            max(abs((db_clock - clock_before).total_seconds()), abs((db_clock - clock_after).total_seconds())) * 1000
        )
        if clock_bound_ms > 1000:
            raise RuntimeError("host and database clocks differ by more than the lab margin")
        report["clock_probe"] = {
            "host_before": clock_before.isoformat(),
            "db": db_clock.isoformat(),
            "host_after": clock_after.isoformat(),
            "observed_bound_ms": clock_bound_ms,
            "configured_margin_ms": 1000,
            "scope": "same-host synthetic lab only",
        }
        with conn, conn.cursor() as cursor:
            for file in (
                "20261201_n42_storage_v2_fresh.sql",
                "20261210_n42_38_activation_guard.sql",
                "20261210_n42_65_evidence_roles.sql",
                "20261227_n42_64_ip_conflict_draft.sql",
            ):
                cursor.execute((ROOT / "docker" / "migrations" / file).read_text(encoding="utf-8-sig"))
        from app.schemas.device_registry import DeviceCreateRequest

        gateway = json.loads(docker("network", "inspect", NETWORK))[0]["IPAM"]["Config"][0]["Gateway"]
        device = DeviceCreateRequest(
            hostname="nexus-n42-64-lab",
            vendor="cisco",
            allowed_ips=[gateway],
            channels=["udp"],
            timezone_name="UTC",
            reference_year=now().year,
            clock_verified=True,
            clock_margin_ms=1000,
            verified_until=now() + timedelta(days=1),
        )
        metadata = device.to_metadata(actor="N42-64-isolated-lab")
        metadata["reference"] = f"synthetic-loopback-wire-{run_id}"
        with conn, conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO devices(id,hostname,source_metadata) VALUES (%s,%s,%s)",
                (str(DEVICE), device.hostname, Json(metadata)),
            )
        network_context = {
            "version": f"n42-64-lab-{run_id}",
            "reference": "synthetic-isolated-lab-topology",
            "entries": [
                {"device_id": str(DEVICE), "vlan_id": 100, "vrf": "default"},
                {"device_id": str(DEVICE), "vlan_id": 200, "vrf": "tenant-B"},
            ],
        }
        dump(lab / "network-context.json", network_context)
        app_env = {
            "N42_DATABASE_DSN": f"host=db port=5432 user=postgres password={password} dbname={DB_NAME}",
            "N42_ENABLE_NORMALIZATION": "true",
            "N42_ENABLE_BATCH_WRITER": "false",
            "N42_ENABLE_FILE_TAILER": "false",
            "N42_ENABLE_UDP_RECEIVER": "true",
            "N42_ENABLE_UDP_CONSUMER": "false",
            "N42_UDP_HOST": "0.0.0.0",
            "N42_UDP_PORT": "5514",
            "N42_UDP_ALLOWLIST_ENABLED": "true",
            "N42_ENABLE_ALERT_API": "true",
            "N42_ENABLE_RULE_READ_API": "true",
            "N42_USER_AUTH_MODE": "prototype",
            "N42_CORRELATION_SCOPE": "live",
            "N42_COVERAGE_COMPONENT": "normalizer",
            "N42_CORRELATION_POLL_SECONDS": "0.2",
            "N42_RULE_HEARTBEAT_SECONDS": "2",
            "N42_IP_CONFLICT_NETWORK_CONTEXT_FILE": "/lab/network-context.json",
            "PYTHONDONTWRITEBYTECODE": "1",
            "N42_DEVICE_CACHE_REFRESH_SECONDS": "1",
            "PYTHONUNBUFFERED": "1",
        }
        (lab / "app.env").write_text("".join(f"{k}={v}\n" for k, v in app_env.items()), encoding="utf-8")
        common = [
            "--network",
            NETWORK,
            "--label",
            "task=N42-64",
            "--label",
            f"run={run_id}",
            "--env-file",
            str(lab / "app.env"),
            "--mount",
            f"type=bind,source={ROOT},target=/app,readonly",
            "--mount",
            f"type=bind,source={lab},target=/lab,readonly",
            "--workdir",
            "/app",
        ]
        docker(
            "run",
            "-d",
            "--name",
            NAMES["api"],
            *common,
            "-p",
            f"127.0.0.1:{API_PORT}:8080",
            "-p",
            f"127.0.0.1:{UDP_PORT}:5514/udp",
            app_image,
            "python",
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "0.0.0.0",
            "--port",
            "8080",
            "--no-proxy-headers",
        )
        wait_for(lambda: read_http("/api/pipeline/health").get("state") == "running")
        send(
            f"<134>{now().isoformat()} nexus-n42-64-lab %LINK-3-UPDOWN: "
            "Interface GigabitEthernet0/1, changed state to up"
        )
        time.sleep(2)
        health = read_http("/api/pipeline/health")
        dump(lab / "source-probe-health.json", health)
        if health.get("raw_committed", 0) == 0:
            # The Docker Desktop UDP forwarder's actual source is learned from
            # rejection telemetry, never from an assumed production network.
            rejected = health.get("udp_auth", {})
            report["probe_telemetry"] = rejected
            dump(lab / "result.json", report)
            candidates = []

            def find_sources(value):
                if isinstance(value, dict):
                    if value.get("source_ip"):
                        candidates.append(value["source_ip"])
                    for item in value.values():
                        find_sources(item)
                elif isinstance(value, list):
                    for item in value:
                        find_sources(item)

            find_sources(rejected)
            if len(set(candidates)) != 1:
                raise RuntimeError("cannot identify a unique local UDP forwarder source from telemetry")
            device.allowed_ips = [candidates[0]]
            metadata = device.to_metadata(actor="N42-64-observed-loopback-source")
            metadata["reference"] = f"synthetic-loopback-wire-{run_id}"
            with conn, conn.cursor() as cursor:
                cursor.execute("UPDATE devices SET source_metadata=%s WHERE id=%s", (Json(metadata), str(DEVICE)))
            time.sleep(2)
            send(
                f"<134>{now().isoformat()} nexus-n42-64-lab %LINK-3-UPDOWN: "
                "Interface GigabitEthernet0/1, changed state to up"
            )
        wait_for(lambda: query("SELECT count(*) AS n FROM raw_syslogs")[0]["n"] >= 1)
        dump(
            lab / "device-config.json",
            {"device_id": str(DEVICE), "hostname": device.hostname, "source_metadata": metadata},
        )
        wait_for(
            lambda: query(
                "SELECT status FROM pipeline_runtime_status WHERE component='normalizer' AND correlation_scope='live'"
            )[0]["status"]
            == "running"
        )
        with conn, conn.cursor() as cursor:
            cursor.execute(
                "UPDATE rules SET enabled=true,activated_at=clock_timestamp() "
                "WHERE rule_key='ip_conflict' AND version='1' AND NOT enabled AND activated_at IS NULL "
                "RETURNING id,activated_at"
            )
            publication = cursor.fetchone()
            if publication is None:
                raise RuntimeError("expected one fresh lab-only rule publication")
        report["rule_id"] = str(publication[0])
        report["activated_at"] = publication[1].isoformat()
        docker(
            "run", "-d", "--name", NAMES["worker"], *common, app_image, "python", "-m", "app.workers.correlation_poller"
        )
        wait_for(
            lambda: query(
                "SELECT status FROM pipeline_runtime_status WHERE component='correlation' AND correlation_scope='live'"
            )
            and query(
                "SELECT status FROM pipeline_runtime_status WHERE component='correlation' AND correlation_scope='live'"
            )[0]["status"]
            == "running"
        )
        report["status"] = "RUNNING"
        checkpoint("READY", allowed_udp_sources=device.allowed_ips, api=f"http://127.0.0.1:{API_PORT}")
        payloads = []
        for vlan, mac in ((100, "aabb.ccdd.1234"), (100, None), (100, "aabb.ccdd.5678"), (200, "aabb.ccdd.9999")):
            payload = (
                f"<132>{now().isoformat()} nexus-n42-64-lab %IP-4-DUPADDR: Duplicate address 10.10.5.100 on Vlan{vlan}"
            )
            if mac:
                payload += f", sourced by {mac}"
            payloads.append({"sent_at": now().isoformat(), "payload": payload})
            send(payload)
            time.sleep(0.3)
        dump(lab / "sent-inputs.json", payloads)
        wait_for(
            lambda: query(
                "SELECT count(*) AS n FROM events WHERE event_type='ip_conflict_observation' "
                "AND correlation_status='processed'"
            )[0]["n"]
            == 4
        )
        first = snapshot("01-active")
        assert len(first["alerts"]) == 2, "expected VLAN/VRF-isolated alerts"
        assert sorted(a["event_count"] for a in first["alerts"]) == [1, 3]
        assert all(a["signal_status"] == "active" and a["severity"] == 4 for a in first["alerts"])
        assert len(first["evidence"]) == 4
        partial = [
            e
            for e in first["events"]
            if e["event_type"] == "ip_conflict_observation" and e["attributes"].get("mac_address") is None
        ]
        assert len(partial) == 1 and "MISSING_MAC" in partial[0]["source_metadata"]["diagnostics"]
        assert len(first["http_alerts"]["items"]) == 2
        report["checks"].append(
            {"case": "real_udp_grouping_and_missing_mac", "result": "PASS", "alerts": 2, "evidence": 4}
        )
        checkpoints = query("SELECT max(next_check_at) AS deadline FROM rule_group_states")
        deadline = checkpoints[0]["deadline"]
        report["expected_quiet_deadline"] = deadline.isoformat()
        checkpoint("WAITING_REAL_QUIET_300S", deadline=deadline.isoformat())
        next_output = time.monotonic()
        while now() < deadline + timedelta(seconds=6):
            if time.monotonic() >= next_output:
                checkpoint(
                    "WAITING_REAL_QUIET_300S",
                    remaining_seconds=max(0, round((deadline - now()).total_seconds())),
                    health=read_http("/api/pipeline/health")["state"],
                )
                next_output = time.monotonic() + 30
            if now() < deadline - timedelta(seconds=1):
                assert (
                    query("SELECT count(*) AS n FROM alerts WHERE signal_status='recovered'")[0]["n"] == 0
                ), "premature recovery"
            time.sleep(1)
        wait_for(
            lambda: query("SELECT count(*) AS n FROM alerts WHERE signal_status='recovered'")[0]["n"] == 2, timeout=20
        )
        recovered = snapshot("02-recovered")
        assert all(a["workflow_status"] == "new" for a in recovered["alerts"])
        assert len(recovered["evidence"]) == 4
        histories = [h for h in recovered["history"] if h["reason_code"] == "IP_CONFLICT_REPORTS_QUIET"]
        assert len(histories) == 2
        report["checks"].append(
            {
                "case": "wall_clock_quiet_300s_no_auto_close",
                "result": "PASS",
                "recovery_effective_at": [str(h["effective_at"]) for h in histories],
            }
        )
        checkpoint("QUIET_RECOVERY_PASSED")

        # A new wire report must reuse the unclosed alert, then a missing-domain
        # report must yield a diagnostic rather than a third incorrect group.
        before_ids = {str(a["id"]) for a in recovered["alerts"]}
        send(f"<132>{now().isoformat()} nexus-n42-64-lab %IP-4-DUPADDR: Duplicate address 10.10.5.100 on Vlan100")
        wait_for(lambda: query("SELECT count(*) AS n FROM alerts WHERE signal_status='active'")[0]["n"] == 1)
        send(
            f"<132>{now().isoformat()} nexus-n42-64-lab %IP-4-DUPADDR: "
            "Duplicate address 10.10.5.100 on Vlan300, sourced by aabb.ccdd.1111"
        )
        wait_for(
            lambda: query(
                "SELECT count(*) AS n FROM events WHERE event_type='ip_conflict_observation' "
                "AND correlation_status='processed'"
            )[0]["n"]
            == 6
        )
        final = snapshot("03-recurrence-and-unknown-domain")
        assert {str(a["id"]) for a in final["alerts"]} == before_ids
        assert len(final["evidence"]) == 5
        unknown = [e for e in final["events"] if e["attributes"].get("vlan_id") == 300]
        assert len(unknown) == 1 and "MISSING_NETWORK_DOMAIN" in unknown[0]["source_metadata"]["diagnostics"]
        assert unknown[0]["correlation_details"]["rule_dispositions"][0]["kind"] == "INVALID_FOR_RULE"
        report["checks"].append(
            {"case": "recurrence_same_id_and_unknown_vlan_rejected", "result": "PASS", "alerts": 2, "evidence": 5}
        )
        for alert in final["http_alerts"]["items"]:
            refs = read_http(f"/api/v1/alerts/{alert['id']}/events")
            dump(lab / f"api-evidence-{alert['id']}.json", refs)
        report["finished_at_utc"] = now().isoformat()
        report["status"] = "PASS"
        report["note"] = (
            "Synthetic localhost UDP only; lab containers left running. "
            "VLAN300 intentionally creates an unresolved diagnostic guard. "
            "No shared container/DB was modified."
        )
        checkpoint("COMPLETE", result="PASS")
    except Exception as error:
        report["status"] = "FAIL"
        checkpoint("FAILED", error=str(error).replace(password, "<redacted>"))
        raise
    finally:
        for kind, name in NAMES.items():
            try:
                (lab / f"{kind}.log").write_text(docker("logs", name).replace(password, "<redacted>"), encoding="utf-8")
            except Exception:
                pass
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    main()
