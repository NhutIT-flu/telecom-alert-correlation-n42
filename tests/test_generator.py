# -*- coding: utf-8 -*-
"""N42-11 engine, CLI, outputs and local QA API regressions using test-only templates."""

from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
from typing import Iterator
import unittest
from unittest.mock import MagicMock, patch

from app.models.raw_event import RawEvent
from app.services.cisco_parser import CiscoNormalizer
from tools.generator import SyslogGenerator, main
from tools.qa_generator import profiles
from tools.qa_generator.engine import RunConfig, catalog, execute, prepare, preview
from tools.qa_generator.profiles import Template
from tools.qa_generator.transport import Output, lab_address, resolve_lab
from tools.qa_generator.web import Jobs, handler_for


class _IngestHandler(BaseHTTPRequestHandler):
    """Giả lập endpoint POST /api/v1/events/ingest của N42-14 (HTTP/1.1 keep-alive)."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802 - tên hàm do http.server quy định
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.requests.append(  # type: ignore[attr-defined]
            {"path": self.path, "client_port": self.client_address[1], "body": body}
        )
        if self.server.drop_response_once and len(self.server.requests) == 1:  # type: ignore[attr-defined]
            # Đã tiếp nhận payload nhưng response bị mất: retry sẽ tạo bản tin trùng.
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            self.connection.close()
            return
        data = b'{"status":"SUCCESS"}'
        reply_status = self.server.reply_status  # type: ignore[attr-defined]
        if isinstance(reply_status, list):
            reply_status = reply_status[len(self.server.requests) - 1]  # type: ignore[attr-defined]
        self.send_response(reply_status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if self.server.close_each:  # type: ignore[attr-defined]
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Tắt log truy cập để output test gọn."""


@contextmanager
def _run_ingest_server(
    reply_status=201, close_each: bool = False, drop_response_once: bool = False
) -> Iterator[ThreadingHTTPServer]:
    """Chạy server ingest giả lập trên cổng loopback ngẫu nhiên, tự dọn dẹp khi thoát."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _IngestHandler)
    server.daemon_threads = True
    server.requests = []  # type: ignore[attr-defined]
    server.reply_status = reply_status  # type: ignore[attr-defined]
    server.close_each = close_each  # type: ignore[attr-defined]
    server.drop_response_once = drop_response_once  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _server_url(server: ThreadingHTTPServer) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}/api/v1/events/ingest"


def _render_fixture(context):
    """Generic test data only; this is not a Cisco/Juniper format sample."""
    return (
        f"<134>{context['timestamp'].isoformat()} {context['hostname']} "
        f"LAB event={context['event']} interface={context['interface']} seq={context['sequence']}"
    )


def _expected_fixture(context):
    return {"hostname": context["hostname"], "interface": context["interface"]}


@contextmanager
def fixture_templates(*events):
    entries = {("ios-xr", event): Template("test-only-v1", _render_fixture, _expected_fixture) for event in events}
    with patch.dict(profiles.TEMPLATES, entries, clear=True):
        yield


@contextmanager
def qa_server(root):
    jobs = Jobs(root)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(jobs))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, jobs
    finally:
        jobs.stop.set()
        if jobs.worker:
            jobs.worker.join(timeout=4)
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class GeneratorTests(unittest.TestCase):
    """FR-13 + N42-11: no fake readiness, complete scenarios and exact output accounting."""

    def run_config(self, config, stop=None):
        with tempfile.TemporaryDirectory() as directory:
            stats = execute(config, Path(directory), stop)
            folder = Path(directory) / stats["run_id"]
            raw = (folder / "generated.log").read_text(encoding="utf-8") if (folder / "generated.log").exists() else ""
            labels = (
                (folder / "expected.jsonl").read_text(encoding="utf-8") if (folder / "expected.jsonl").exists() else ""
            )
            manifest = json.loads((folder / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(stats, manifest)
            return stats, raw, labels

    def test_catalog_has_no_fortinet_or_fabricated_readiness(self):
        data = catalog()
        self.assertEqual([v["id"] for v in data["vendors"]], ["cisco", "juniper", "huawei"])
        self.assertFalse(any(p["ready"] for p in data["platforms"]))
        self.assertEqual(next(p for p in data["platforms"] if p["id"] == "nexus")["device"], "switch")
        with self.assertRaisesRegex(ValueError, "Chờ mẫu"):
            prepare(RunConfig())

    def test_new_template_enables_only_compatible_scenarios(self):
        with fixture_templates("power_failed"):
            data = catalog()
            xr = next(p for p in data["platforms"] if p["id"] == "ios-xr")
            enabled = [s["id"] for s in xr["scenarios"] if s["ready"]]
            self.assertEqual(enabled, ["kb02", "kb08"])
            self.assertFalse(next(p for p in data["platforms"] if p["id"] == "vmx")["ready"])

    def test_model_selection_is_scoped_and_saved_with_output(self):
        with patch.dict(profiles.MODELS, {"ios-xr": [{"id": "lab-model-a", "label": "Lab model A"}]}):
            xr = next(p for p in catalog()["platforms"] if p["id"] == "ios-xr")
            self.assertEqual(xr["models"][0]["id"], "lab-model-a")
            with self.assertRaisesRegex(ValueError, "Model"):
                RunConfig(vendor="juniper", platform="vmx", model="lab-model-a")
            with fixture_templates("power_failed"):
                stats, _, labels = self.run_config(RunConfig(model="lab-model-a", scenario="kb02"))
                self.assertEqual(stats["config"]["model"], "lab-model-a")
                self.assertEqual(json.loads(labels)["model"], "lab-model-a")

    def test_invalid_configs_fail_before_output(self):
        for values in (
            {"count": 0},
            {"count": True},
            {"repeat": 1001},
            {"rate": float("nan")},
            {"rate": 0},
            {"rate": "500"},
            {"port": 65536},
            {"threshold": 1},
            {"hostname": "injected\nline"},
            {"device_ip": "127.0.0.1"},
            {"vendor": "juniper"},
            {"device": "firewall"},
            {"model": "unregistered-model"},
            {"model": None},
            {"start_time": "2026-11-16"},
        ):
            with self.subTest(values=values), self.assertRaises((ValueError, TypeError)):
                RunConfig(**values)

    def test_link_flap_boundaries_and_grouping_specs(self):
        with fixture_templates("link_down", "link_up"):
            standard = prepare(RunConfig(scenario="kb01"))
            self.assertEqual([s["offset"] for s in standard], [0, 10, 20, 30, 40])
            self.assertEqual(
                [s["event"] for s in standard], ["link_down", "link_up", "link_down", "link_up", "link_down"]
            )
            for variant, count, last in (("below", 4, 30), ("boundary", 5, 60), ("outside", 5, 61), ("storm", 20, 38)):
                specs = prepare(RunConfig(scenario="kb01", variant=variant))
                self.assertEqual((len(specs), specs[-1]["offset"]), (count, last))
            for variant, field in (("other_interface", "interface"), ("other_device", "hostname")):
                specs = prepare(RunConfig(scenario="kb01", variant=variant))
                self.assertEqual(len(specs), 6)
                self.assertEqual(sum(field in spec for spec in specs), 3)

    def test_repeat_keeps_complete_sequences_separate(self):
        with fixture_templates("link_down", "link_up"):
            specs = prepare(RunConfig(scenario="kb01", repeat=2))
            self.assertEqual(len(specs), 10)
            self.assertGreater(specs[5]["offset"] - specs[4]["offset"], 60)

    def test_random_replay_is_deterministic_and_never_truncates_chain(self):
        with fixture_templates("link_down", "link_up", "power_failed"):
            cfg = RunConfig(count=23)
            first = prepare(cfg)
            self.assertEqual(first, prepare(cfg))
            self.assertEqual(len(first), 23)
            link_events = [spec for spec in first if spec["scenario"] == "kb01"]
            self.assertEqual(len(link_events) % 5, 0)
            self.assertEqual(preview(cfg), preview(cfg))
        with fixture_templates("link_down", "link_up"), self.assertRaisesRegex(ValueError, "chuỗi đầy đủ"):
            prepare(RunConfig(count=4))

    def test_scenario_variants_use_trial_threshold(self):
        with fixture_templates("bgp_down", "temperature_high", "ip_conflict"):
            self.assertEqual(len(prepare(RunConfig(scenario="kb05", threshold=4, variant="below"))), 3)
            self.assertEqual(len(prepare(RunConfig(scenario="kb05", threshold=4, variant="above"))), 5)
            self.assertEqual(prepare(RunConfig(scenario="kb06", variant="boundary"))[0]["temperature"], 80)
            self.assertEqual(len(prepare(RunConfig(scenario="kb04", variant="other_interface"))), 2)
            with self.assertRaises(ValueError):
                prepare(RunConfig(scenario="kb06", variant="storm"))

    def test_file_artifacts_replay_and_hash(self):
        with fixture_templates("power_failed"):
            first, raw, labels = self.run_config(RunConfig(count=450, rate=10000))
            second, raw2, labels2 = self.run_config(RunConfig(count=450, rate=10000))
        self.assertEqual(first["status"], "completed")
        self.assertEqual((first["generated"], first["attempted"], first["sent"], first["errors"]), (450, 450, 450, 0))
        self.assertEqual(len(raw.splitlines()), 450)
        self.assertEqual(len(labels.splitlines()), 450)
        self.assertEqual((raw, labels, first["log_sha256"]), (raw2, labels2, second["log_sha256"]))
        self.assertIsNone(first["persisted"])
        self.assertIsNone(first["receiver_accepted"])
        self.assertNotIn("template_version", raw)

    def test_template_cannot_inject_multiple_lines(self):
        template = Template("bad", lambda _: "first\nsecond", lambda _: {})
        with patch.dict(profiles.TEMPLATES, {("ios-xr", "power_failed"): template}, clear=True):
            with self.assertRaisesRegex(ValueError, "một dòng"):
                preview(RunConfig(scenario="kb02"))

    def test_udp_loopback_exact_bytes_and_counts(self):
        receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        receiver.bind(("127.0.0.1", 0))
        receiver.settimeout(2)
        try:
            with fixture_templates("power_failed"):
                config = RunConfig(mode="udp", port=receiver.getsockname()[1], scenario="kb08", count=3, rate=1000)
                stats, raw, _ = self.run_config(config)
            received = [receiver.recvfrom(65535)[0].decode("utf-8") for _ in range(3)]
            self.assertEqual(received, raw.splitlines())
            self.assertEqual((stats["attempted"], stats["sent"], stats["errors"]), (3, 3, 0))
        finally:
            receiver.close()

    def test_network_scenario_keeps_event_timing_and_stop_interrupts_wait(self):
        stop = threading.Event()
        updates = []
        with fixture_templates("link_down", "link_up"), tempfile.TemporaryDirectory() as directory:

            def progress(stats):
                updates.append(stats)
                if stats["generated"] == 1:
                    stop.set()

            stats = execute(RunConfig(mode="udp", scenario="kb01"), Path(directory), stop, progress)
        self.assertEqual(stats["status"], "stopped")
        self.assertEqual(stats["generated"], 1)
        self.assertLess(stats["elapsed_seconds"], 2)

    def test_pre_cancelled_run_does_not_send(self):
        stop = threading.Event()
        stop.set()
        with fixture_templates("power_failed"):
            stats, raw, _ = self.run_config(RunConfig(scenario="kb02"), stop)
        self.assertEqual((stats["status"], stats["attempted"], raw), ("stopped", 0, ""))

    def test_http_profile_keepalive_does_not_hint_vendor(self):
        with fixture_templates("power_failed"), _run_ingest_server() as server:
            stats, raw, _ = self.run_config(
                RunConfig(mode="http", api_url=_server_url(server), scenario="kb08", count=5, rate=1000)
            )
        self.assertEqual(stats["sent"], 5)
        self.assertEqual(len({r["client_port"] for r in server.requests}), 1)
        self.assertEqual(server.requests[0]["body"], {"raw_message": raw.splitlines()[0], "source": "REST_CLIENT"})
        self.assertEqual(server.requests[0]["path"], "/api/v1/events/ingest")

    def test_http_only_counts_created_and_does_not_replace_rejected_attempts(self):
        statuses = [201, 200, 202, 422, 503, 201]
        for cli in ("profile", "baseline"):
            with self.subTest(cli=cli), fixture_templates("power_failed"), _run_ingest_server(statuses) as server:
                url = _server_url(server)
                if cli == "profile":
                    stats, _, _ = self.run_config(
                        RunConfig(mode="http", api_url=url, scenario="kb08", count=len(statuses), rate=1000)
                    )
                    self.assertEqual(stats["status"], "completed_with_errors")
                else:
                    stats = SyslogGenerator(api_url=url).emit_http_batch(rate_per_sec=1000, count=len(statuses))
                self.assertEqual(len(server.requests), len(statuses))
                self.assertEqual(stats["attempted"], len(statuses))
                self.assertEqual((stats["sent"], stats["errors"], stats["unknown_outcomes"]), (2, 4, 0))

    def test_lost_http_response_never_retries_accepted_payload(self):
        with fixture_templates("power_failed"), _run_ingest_server(drop_response_once=True) as server:
            stats, _, _ = self.run_config(
                RunConfig(mode="http", api_url=_server_url(server), scenario="kb08", count=2, rate=1000)
            )
        self.assertEqual(len(server.requests), 2)
        self.assertNotEqual(server.requests[0]["body"], server.requests[1]["body"])
        self.assertNotEqual(server.requests[0]["client_port"], server.requests[1]["client_port"])
        self.assertEqual((stats["sent"], stats["errors"], stats["unknown_outcomes"]), (1, 1, 1))

    def test_timeout_partial_body_and_connect_failure(self):
        import http.client

        for failure in (TimeoutError(), http.client.IncompleteRead(b"partial", 20)):
            connection = MagicMock()
            connection.getresponse.return_value.read.side_effect = failure
            with (
                fixture_templates("power_failed"),
                patch("tools.qa_generator.transport.http.client.HTTPConnection", return_value=connection),
            ):
                stats, _, _ = self.run_config(RunConfig(mode="http", scenario="kb02"))
            self.assertEqual(connection.request.call_count, 1)
            self.assertEqual(stats["unknown_outcomes"], 1)
        connection = MagicMock()
        connection.sock = None
        connection.connect.side_effect = ConnectionRefusedError()
        with (
            fixture_templates("power_failed"),
            patch("tools.qa_generator.transport.http.client.HTTPConnection", return_value=connection),
        ):
            stats, _, _ = self.run_config(RunConfig(mode="http", scenario="kb02"))
        connection.request.assert_not_called()
        self.assertEqual((stats["errors"], stats["unknown_outcomes"]), (1, 0))

    def test_destination_validation_is_fail_closed(self):
        self.assertTrue(lab_address("10.10.1.10"))
        self.assertFalse(lab_address("203.0.113.1"))
        with self.assertRaises(ValueError):
            resolve_lab("203.0.113.1", 5514)
        for url in ("file:///results", "http://user:pass@localhost/", "http://localhost/#fragment"):
            with self.assertRaises(ValueError):
                Output(RunConfig(mode="http", api_url=url))

    def test_cli_success_failure_catalog_and_sigint_restore(self):
        import signal

        previous = signal.getsignal(signal.SIGINT)
        with fixture_templates("power_failed"), tempfile.TemporaryDirectory() as directory:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--scenario", "kb02", "--output-dir", directory]), 0)
            with _run_ingest_server(reply_status=503) as server, redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(
                        [
                            "--scenario",
                            "kb02",
                            "--mode",
                            "http",
                            "--api-url",
                            _server_url(server),
                            "--output-dir",
                            directory,
                        ]
                    ),
                    1,
                )
        self.assertEqual(signal.getsignal(signal.SIGINT), previous)
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "tools/generator.py", "--catalog"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        cli_catalog = json.loads(result.stdout)
        self.assertEqual(cli_catalog["version"], "N42-11-v2")
        self.assertEqual(cli_catalog["baseline_vendors"], ["cisco", "huawei", "mixed"])
        xr = next(profile for profile in cli_catalog["platforms"] if profile["id"] == "ios-xr")
        self.assertEqual({case["id"] for case in xr["scenarios"] if case["ready"]}, {"kb01", "kb05", "kb08"})

    def test_cli_default_sends_one_datagram_to_udp_receiver(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
            receiver.bind(("127.0.0.1", 0))
            receiver.settimeout(2)
            result = subprocess.run(
                [sys.executable, "tools/generator.py", "--count", "1", "--port", str(receiver.getsockname()[1])],
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(receiver.recv(4096).startswith(b"<"))

    def test_cli_mixed_produces_the_baseline_vendors_with_a_repeatable_seed(self):
        with tempfile.TemporaryDirectory() as directory:
            first, second = (Path(directory) / fname for fname in ("run-a.log", "run-b.log"))
            args = ["--mode", "file", "--vendor", "mixed", "--count", "24", "--seed", "42"]
            for path in (first, second):
                result = subprocess.run(
                    [sys.executable, "tools/generator.py", *args, "--file-path", str(path)],
                    capture_output=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
            payload = first.read_text(encoding="utf-8")
            self.assertEqual(payload, second.read_text(encoding="utf-8"))
            self.assertEqual(len(payload.splitlines()), 24)
            hostnames = [line.split()[3] for line in payload.splitlines()]
            self.assertTrue(any(host.startswith(("RTR-", "SW-")) for host in hostnames))
            self.assertTrue(any(host.startswith("HW-") for host in hostnames))
            self.assertTrue(all(host.startswith(("RTR-", "SW-", "HW-")) for host in hostnames))

    def test_cli_rejects_fortinet(self):
        result = subprocess.run(
            [sys.executable, "tools/generator.py", "--vendor", "fortinet", "--count", "1"],
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2)

    def test_cli_xr_samples_parse_without_enabling_shared_web_templates(self):
        normalizer = CiscoNormalizer(source_timezone=timezone.utc)
        received_at = datetime(2026, 11, 16, 0, 1, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            for scenario, variant, markers in (
                ("kb01", "standard", ["Up", "Down", "Up", "Down", "Up", "Down", "Up"]),
                ("kb05", "below", ["00:00:00.000", "00:00:29.000"]),
                ("kb05", "standard", ["00:00:00.000", "00:00:31.000"]),
            ):
                path = Path(directory) / f"{scenario}-{variant}.log"
                command = [
                    sys.executable,
                    "tools/generator.py",
                    "--vendor",
                    "cisco",
                    "--platform",
                    "ios-xr",
                    "--scenario",
                    scenario,
                    "--variant",
                    variant,
                    "--file-path",
                    str(path),
                ]
                result = subprocess.run(command, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                lines = path.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(lines), len(markers))
                for index, (line, marker) in enumerate(zip(lines, markers)):
                    with self.subTest(scenario=scenario, variant=variant, index=index):
                        raw = RawEvent(line.encode("utf-8"), "192.0.2.10", received_at, "file")
                        self.assertTrue(normalizer.can_parse(raw), line)
                        event = normalizer.parse(raw)
                        self.assertEqual(event.parse_status, "parsed")
                        self.assertEqual(event.hostname, "qa-xr-01")
                        self.assertEqual(event.card_location, "RP/0/0/CPU0")
                        if scenario == "kb01":
                            self.assertEqual(event.mnemonic, "PKT_INFRA-LINK-3-UPDOWN")
                            self.assertEqual(event.interface, "GigabitEthernet0/0/0/0")
                            self.assertEqual(event.state, marker.upper())
                        else:
                            self.assertEqual(event.mnemonic, "ROUTING-BGP-5-ADJCHANGE")
                            self.assertEqual(event.event_timestamp.strftime("%H:%M:%S.%f")[:-3], marker)
                            peer_state = "Down" if index == 0 else "Up"
                            self.assertIn(f"neighbor 203.0.113.10 {peer_state}", event.message)
        self.assertFalse(next(profile for profile in catalog()["platforms"] if profile["id"] == "ios-xr")["ready"])

    def test_cli_help_works_in_windows_non_utf8_terminal(self):
        result = subprocess.run(
            [sys.executable, "tools/generator.py", "--help"],
            capture_output=True,
            env={**os.environ, "PYTHONIOENCODING": "cp1252"},
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("giả lập", result.stdout.decode("utf-8"))


class WebTests(unittest.TestCase):
    def request(self, server, path, body=None, headers=None):
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            conn.request(
                "POST" if body is not None else "GET",
                path,
                json.dumps(body) if body is not None else None,
                headers or ({"Content-Type": "application/json"} if body is not None else {}),
            )
            response = conn.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            conn.close()

    def test_static_catalog_health_and_missing_sample_validation(self):
        with tempfile.TemporaryDirectory() as directory, qa_server(directory) as (server, _):
            for path in ("/", "/control.js", "/style.css", "/health", "/api/catalog"):
                code, body, headers = self.request(server, path)
                self.assertEqual(code, 200)
                self.assertTrue(body)
                self.assertIn("Content-Security-Policy", headers)
            self.assertEqual(self.request(server, "/app.js")[0], 404)
            for path in ("/api/preview", "/api/runs"):
                code, body, _ = self.request(server, path, {})
                self.assertEqual(code, 422)
                self.assertIn("Chờ mẫu", json.loads(body)["error"])
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_web_preview_run_stop_and_download_with_separate_expected(self):
        with (
            fixture_templates("power_failed"),
            tempfile.TemporaryDirectory() as directory,
            qa_server(directory) as (server, jobs),
        ):
            code, body, _ = self.request(server, "/api/preview", {"scenario": "kb02"})
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["planned"], 1)
            code, body, _ = self.request(server, "/api/runs", {"scenario": "kb02"})
            self.assertEqual(code, 202)
            run_id = json.loads(body)["run_id"]
            jobs.worker.join(timeout=3)
            code, body, _ = self.request(server, f"/api/runs/{run_id}")
            self.assertEqual(json.loads(body)["status"], "completed")
            for filename in ("generated.log", "expected.jsonl", "run.json"):
                code, body, headers = self.request(server, f"/api/runs/{run_id}/files/{filename}")
                self.assertEqual(code, 200)
                self.assertIn("attachment", headers["Content-Disposition"])
            self.assertEqual(len(json.loads(self.request(server, "/api/runs")[1])), 1)
            self.assertEqual(self.request(server, "/api/runs/../../AGENTS.md")[0], 404)

    def test_csrf_and_json_validation(self):
        with tempfile.TemporaryDirectory() as directory, qa_server(directory) as (server, _):
            self.assertEqual(
                self.request(
                    server, "/api/runs", {}, {"Origin": "http://other.test", "Content-Type": "application/json"}
                )[0],
                403,
            )
            self.assertEqual(self.request(server, "/api/runs", {}, {"Content-Type": "text/plain"})[0], 415)
            self.assertEqual(self.request(server, "/api/runs", {"unexpected": 1})[0], 422)

    def test_one_active_job_and_cancellation(self):
        with fixture_templates("link_down", "link_up"), tempfile.TemporaryDirectory() as directory:
            jobs = Jobs(directory)
            run = jobs.start(RunConfig(mode="udp", scenario="kb01"))
            with self.assertRaisesRegex(ValueError, "Đang có"):
                jobs.start(RunConfig(mode="udp", scenario="kb01"))
            jobs.cancel(run["run_id"])
            jobs.worker.join(timeout=3)
            self.assertEqual(jobs.get(run["run_id"])["status"], "stopped")


if __name__ == "__main__":
    unittest.main()
