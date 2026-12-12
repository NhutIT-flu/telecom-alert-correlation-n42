"""The control page can emit QA fixtures without opening a router console."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.services.juniper_parser import parse_juniper_syslog
from tools.qa_generator.web import Jobs, handler_for


class SimulationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.jobs = Jobs(self.root)
        self.base = self.serve(handler_for(self.jobs))

    def serve(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def request(self, path, body=None):
        headers = {"Content-Type": "application/json", "X-N42-Console": "none"}
        data = json.dumps(body).encode() if body is not None else None
        with urlopen(Request(self.base + path, data=data, headers=headers), timeout=5) as response:
            payload = response.read()
            return json.loads(payload) if response.headers.get_content_type() == "application/json" else payload

    def start(self, scenario, channel, **options):
        return self.request("/api/simulations/runs", {"scenario": scenario, "channel": channel, **options})

    def finish(self, run):
        self.jobs.worker.join(5)
        self.assertFalse(self.jobs.worker.is_alive())
        return self.request(f"/api/runs/{run['run_id']}")

    def test_binary_udp_and_file_without_router(self):
        self.assertFalse(self.request("/api/control/catalog")["ready"])
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
            receiver.bind(("127.0.0.1", 0))
            receiver.settimeout(3)
            port = receiver.getsockname()[1]
            with patch.dict("os.environ", {"QA_CONTROL_UDP_ALLOWED_ENDPOINTS": f"127.0.0.1:{port}"}):
                run = self.start("kb07", "udp", case="empty", udp_host="127.0.0.1", udp_port=port)
                self.assertEqual(receiver.recvfrom(65535)[0], b"")
                self.assertIn(b"%LINK-3-UPDOWN", receiver.recvfrom(65535)[0])
                self.assertEqual(self.finish(run)["sent"], 2)

        run = self.finish(self.start("kb07", "file", case="encoding"))
        self.assertEqual(run["status"], "completed")
        base = f"/api/runs/{run['run_id']}/files"
        self.assertTrue(self.request(f"{base}/payload.bin").endswith(b"\xff"))
        self.assertIn(b"%LINK-3-UPDOWN", self.request(f"{base}/generated.log"))
        self.assertEqual(self.request("/api/control/runs"), [])
        with self.assertRaises(HTTPError) as rejected:
            self.start("kb07", "rest", case="encoding")
        self.assertEqual(rejected.exception.code, 422)

    def test_rest_replay_and_grouped_file(self):
        received = []

        class BE1(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(201)
                self.end_headers()

        self.assertFalse(self.request("/api/simulations/catalog")["scenarios"]["kb02"]["ready"])
        inputs = self.root / "inputs"
        inputs.mkdir()
        sample = "<132>Nov 13 09:06:45 lab-xr simulated-power-fixture"
        (inputs / "kb02-ios-xr.log").write_text(sample + "\n", encoding="utf-8")
        url = self.serve(BE1) + "/api/v1/events/ingest"
        with patch.dict("os.environ", {"QA_CONTROL_REST_URL": url}):
            run = self.finish(self.start("kb02", "rest"))
        self.assertEqual(run["accepted"], 1)
        self.assertEqual(received[0]["raw_message"], sample)
        self.assertEqual(run["source"], "replay")

        first = self.finish(self.start("kb02", "file", file_group="new"))
        group = first["file_group"]
        self.finish(self.start("kb07", "file", case="missing_pri", file_group=group))
        combined = self.request(f"/api/simulations/file-groups/{group}/syslog.log")
        self.assertTrue(combined.startswith(sample.encode() + b"\n"))
        self.assertEqual(len(combined.splitlines()), 3)

    def test_rest_counts_only_created_and_does_not_retry_lost_response(self):
        statuses = [201, 200, 202, 422, 503, None, 201]
        messages = [f"<132>Nov 13 09:06:45 lab-xr simulated-power-fixture {n}" for n in range(len(statuses))]
        received = []

        class BE1(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                status = statuses[len(received)]
                received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["raw_message"])
                if status is None:
                    self.close_connection = True
                    return
                self.send_response(status)
                self.end_headers()

        inputs = self.root / "inputs"
        inputs.mkdir()
        (inputs / "kb02-ios-xr.log").write_text("\n".join(messages) + "\n", encoding="utf-8")
        url = self.serve(BE1) + "/api/v1/events/ingest"
        with patch.dict("os.environ", {"QA_CONTROL_REST_URL": url}):
            run = self.finish(self.start("kb02", "rest"))

        self.assertEqual(received, messages)
        self.assertEqual(run["attempted"], len(messages))
        self.assertEqual((run["sent"], run["accepted"], run["errors"], run["unknown_outcomes"]), (2, 2, 4, 1))
        self.assertEqual(run["status"], "completed_with_errors")

    def test_load_corpus_and_stop_stays_in_generator(self):
        inputs = self.root / "inputs"
        inputs.mkdir()
        cisco = b"<134>Nov 13 09:06:45 lab-cisco fixture"
        juniper = (
            b"Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: "
            b"ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
        )
        for vendor, payload in (("cisco", cisco), ("juniper", juniper)):
            (inputs / f"kb08-{vendor}.log").write_bytes(payload + b"\n")
        run = self.finish(self.start("kb08", "file", rate=200, duration=1))
        base = f"/api/runs/{run['run_id']}/files"
        data = self.request(f"{base}/generated.log").splitlines()
        self.assertEqual(data, [cisco, juniper] * 100)
        event = parse_juniper_syslog(data[1].decode("utf-8"))
        self.assertEqual((event.parse_status, event.interface, event.state), ("parsed", "ge-3/2/4", "DOWN"))
        self.assertTrue(run["payload_counts_ready"])
        evidence = [json.loads(line) for line in self.request(f"{base}/expected.jsonl").splitlines()]
        self.assertEqual(
            evidence,
            [
                {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw), "outcomes": {"file": 100}}
                for raw in (cisco, juniper)
            ],
        )

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
            receiver.bind(("127.0.0.1", 0))
            receiver.settimeout(3)
            port = receiver.getsockname()[1]
            with patch.dict("os.environ", {"QA_CONTROL_UDP_ALLOWED_ENDPOINTS": f"127.0.0.1:{port}"}):
                run = self.start("kb08", "udp", rate=200, duration=600, udp_host="127.0.0.1", udp_port=port)
                self.assertEqual(receiver.recvfrom(65535)[0], cisco)
                self.assertEqual(receiver.recvfrom(65535)[0], juniper)
                self.request(f"/api/runs/{run['run_id']}/stop", {})
                self.assertEqual(self.finish(run)["status"], "stopped")
        self.assertFalse(self.jobs.control.stop.is_set())
