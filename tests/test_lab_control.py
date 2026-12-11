"""Controller regression tests use fake devices only, never the PNETLab server."""

import json
import os
import tempfile
import socket
import socketserver
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tools.qa_generator.control import Console, ControlJobs, DeviceError, ERROR, INTERFACE, PROMPT
from tools.qa_generator.control_output import HELLO_ACK, matching_state
from tools.qa_generator.web import Jobs, handler_for
from tools.lab_control import main as launch_lab_control
from tools.lab_control import start_docker


class Device:
    def __init__(self):
        self.commands = []
        self.down = False
        self.fail_down = False
        self.fail_restore = False
        self.signal = threading.Event()

    def __call__(self, _):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def state(self):
        value = "administratively down" if self.down else "up"
        return {"admin": value, "protocol": value}

    def configure(self, down):
        self.commands.append(down)
        if not down and self.fail_restore:
            raise OSError("test secret must not appear")
        self.down = down
        if down:
            self.signal.set()
            if self.fail_down:
                raise TimeoutError("unknown commit result")

    def verify(self, down=False):
        return self.state()


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(
            os.environ,
            {
                "QA_CONTROL_HOST": "127.0.0.1",
                "QA_CONTROL_PORT": "30009",
                "QA_CONTROL_USERNAME": "fake",
                "QA_CONTROL_PASSWORD": "test-only",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.device = Device()
        self.jobs = ControlJobs(self.temp.name, self.device)

    def start(self, action="cycle", hold=1):
        return self.jobs.start({"action": action, "hold_seconds": hold, "acknowledged": True})

    def finish(self):
        self.jobs.worker.join(10)
        self.assertFalse(self.jobs.worker.is_alive())
        return self.jobs.history()[0]

    def test_check_never_changes_device(self):
        self.start("check")
        self.assertEqual(self.finish()["status"], "completed")
        self.assertEqual(self.device.commands, [])

    def test_history_keeps_current_run_first_when_wall_clock_stalls_or_moves_back(self):
        for latest in ("2026-12-10T08:00:00+00:00", "2026-12-10T07:59:59+00:00"):
            with self.subTest(latest=latest):
                with patch("tools.qa_generator.control.now", return_value="2026-12-10T08:00:00+00:00"):
                    previous = self.start("check")
                    self.finish()
                with patch("tools.qa_generator.control.now", return_value=latest):
                    current = self.start("check")
                    self.jobs.worker.join(10)
                    self.assertFalse(self.jobs.worker.is_alive())
                paths = [self.jobs.root / (run["run_id"] + ".json") for run in (previous, current)]
                with patch("pathlib.Path.glob", return_value=paths):
                    self.assertEqual(self.jobs.history()[0]["run_id"], current["run_id"])

    def test_connection_timeout_reports_network_failure_without_secrets(self):
        self.jobs.factory = lambda _: (_ for _ in ()).throw(TimeoutError("secret-device-data"))
        self.start("check")
        record = self.finish()
        self.assertEqual(record["error_code"], "TCP_TIMEOUT")
        self.assertIn("Tailscale", record["phase"])
        self.assertNotIn("secret-device-data", json.dumps(record))
        self.assertFalse(record["touched"])

    def test_cycle_and_restore(self):
        self.start()
        run = self.finish()
        self.assertEqual(run["status"], "completed")
        self.assertEqual(self.device.commands, [True, False])
        self.assertEqual(run["after"]["admin"], "up")
        self.assertEqual(run["be1"], "Chưa đối soát")

    def test_down_precondition(self):
        self.device.down = True
        self.start()
        self.assertEqual(self.finish()["status"], "failed")
        self.assertEqual(self.device.commands, [])

    def test_manual_port_actions_keep_the_result_and_skip_duplicate_commands(self):
        for action, down, commands in (
            ("port_down", True, [True]),
            ("port_down", True, [True]),
            ("port_up", False, [True, False]),
            ("port_up", False, [True, False]),
        ):
            with self.subTest(action=action, commands=commands):
                self.start(action)
                run = self.finish()
                self.assertEqual(run["status"], "completed")
                self.assertEqual(self.device.down, down)
                self.assertEqual(self.device.commands, commands)

    def setup_output_relay(self, runs=1):
        relay = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        relay.bind(("127.0.0.1", 0))
        relay.settimeout(0.2)
        stop = threading.Event()
        subscribers = []

        def handshake():
            while not stop.is_set() and len(subscribers) < runs:
                try:
                    data, client = relay.recvfrom(65535)
                except TimeoutError:
                    continue
                if data == b"HELLO":
                    subscribers.append(client)
                    relay.sendto(HELLO_ACK, client)

        thread = threading.Thread(target=handshake, daemon=True)
        thread.start()

        def cleanup():
            stop.set()
            thread.join(timeout=2)
            relay.close()

        self.addCleanup(cleanup)
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "QA_CONTROL_RELAY_HOST": "127.0.0.1",
                    "QA_CONTROL_RELAY_PORT": str(relay.getsockname()[1]),
                    "QA_CONTROL_SYSLOG_TAG": "xr-test",
                },
            )
        )
        configure = self.device.configure
        expected = []

        def emit(down, peer=None):
            configure(down)
            header = f"<189>{len(expected) + 1}: xr-test RP/0/0/CPU0:Dec  2 14:00:00 : "
            if peer:
                state = "Down - Admin. shutdown" if down else "Up"
                line = header + f"bgp[1]: %ROUTING-BGP-5-ADJCHANGE : neighbor {peer} {state} "
            else:
                state = "Administratively Down" if down else "Up"
                line = (
                    header + f"ifmgr[1]: %PKT_INFRA-LINK-5-CHANGED : Interface {INTERFACE}, changed state to {state} "
                )
            expected.append(line)
            for message in (line.replace("xr-test", "other-router"), line, line):
                relay.sendto((message + "\n").encode(), subscribers[-1])

        self.device.configure = emit
        self.device.configure_bgp = lambda target, down: emit(down, target["peer"])
        self.device.bgp_state = lambda _: {"session": "idle" if self.device.down else "established"}
        self.device.verify_bgp = lambda target, down=False: self.device.bgp_state(target)
        return expected

    @patch("tools.qa_generator.control.TAIL_SECONDS", 0.35)
    def test_file_download_uses_only_matching_router_and_keeps_original_text(self):
        expected = self.setup_output_relay()
        with patch("tools.qa_generator.web.ControlJobs", return_value=self.jobs):
            handler = handler_for(Jobs(self.temp.name))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        run = self.jobs.start({"action": "cycle", "channel": "file", "hold_seconds": 1, "acknowledged": True})
        result = self.finish()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["output"]["captured"], 2)
        url = f"http://127.0.0.1:{server.server_port}/api/control/runs/{run['run_id']}/syslog.log"
        with urlopen(url, timeout=2) as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertEqual(response.read(), ("\n".join(expected) + "\n").encode())

    @patch("tools.qa_generator.control.TAIL_SECONDS", 0.35)
    @patch.dict(os.environ, {"QA_CONTROL_BGP_PEER": "10.10.0.2", "QA_CONTROL_BGP_AS": "65001"})
    def test_file_group_download_combines_scenarios_and_devices_without_changing_single_run_files(self):
        expected = self.setup_output_relay(runs=3)
        body = {"action": "cycle", "channel": "file", "hold_seconds": 1, "acknowledged": True}
        first = self.jobs.start({**body, "file_group": "new"})
        first_id = first["run_id"]
        self.assertEqual(first["file_group"], first_id)
        self.assertEqual(self.finish()["status"], "completed")
        with patch.dict(os.environ, {"QA_CONTROL_PORT": "30010"}):
            second = self.jobs.start({**body, "action": "bgp_cycle", "file_group": first_id})
            self.assertNotEqual(second["device"], first["device"])
            self.assertEqual(self.finish()["status"], "completed")
        third = self.jobs.start({**body, "file_group": "new"})
        self.assertEqual(self.finish()["status"], "completed")
        separate = self.jobs.start({"action": "check"})
        self.assertEqual(self.finish()["status"], "completed")
        with self.assertRaisesRegex(ValueError, "Nhóm file log không hợp lệ"):
            self.jobs.start({**body, "file_group": separate["run_id"]})

        with patch("tools.qa_generator.web.ControlJobs", return_value=ControlJobs(self.temp.name)):
            handler = handler_for(Jobs(self.temp.name))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}/api/control"
        with urlopen(f"{base}/file-groups/{first_id}/syslog.log", timeout=2) as response:
            self.assertIn(f"n42-xrv-group-{first_id}.log", response.headers["Content-Disposition"])
            self.assertEqual(response.read().decode().splitlines(), expected[:4])
        with urlopen(f"{base}/file-groups/{third['run_id']}/syslog.log", timeout=2) as response:
            self.assertEqual(response.read().decode().splitlines(), expected[4:])
        with urlopen(f"{base}/runs/{second['run_id']}/syslog.log", timeout=2) as response:
            self.assertEqual(response.read().decode().splitlines(), expected[2:4])

    @patch("tools.qa_generator.control.TAIL_SECONDS", 0.35)
    @patch.dict(os.environ, {"QA_CONTROL_BGP_PEER": "10.10.0.2", "QA_CONTROL_BGP_AS": "65001"})
    def test_manual_actions_capture_one_direction_and_append_to_file_group(self):
        expected = self.setup_output_relay(runs=4)
        group = "new"
        for action, down in (("port_down", True), ("port_up", False), ("bgp_down", True), ("bgp_up", False)):
            with self.subTest(action=action):
                run = self.jobs.start({"action": action, "channel": "file", "file_group": group, "acknowledged": True})
                group = run["file_group"]
                result = self.finish()
                self.assertEqual(result["status"], "completed")
                self.assertTrue(result["output"]["complete"])
                self.assertEqual(result["output"]["captured"], 1)
                self.assertEqual(self.device.down, down)
                self.assertEqual(self.jobs.log_file(run["run_id"]).decode().splitlines(), expected[-1:])
        self.assertEqual(self.device.commands, [True, False, True, False])
        self.assertEqual(self.jobs.grouped_log(group).decode().splitlines(), expected)

    def test_stopping_manual_down_during_capture_restores_port(self):
        self.setup_output_relay()
        run = self.jobs.start({"action": "port_down", "channel": "file", "acknowledged": True})
        self.assertTrue(self.device.signal.wait(5))
        self.jobs.cancel(run["run_id"])
        result = self.finish()
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(self.device.commands, [True, False])
        self.assertEqual(result["after"], {"admin": "up", "protocol": "up"})

    @patch("tools.qa_generator.control.TAIL_SECONDS", 0.35)
    def test_rest_posts_original_lines_to_be1_after_restoring_device(self):
        expected = self.setup_output_relay(runs=2)
        posts = []
        device = self.device

        class BE1(BaseHTTPRequestHandler):
            def do_POST(self):
                posts.append((self.path, device.down, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(201)
                self.send_header("Content-Length", "0")
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), BE1)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/api/v1/events/ingest"
        body = {"action": "cycle", "channel": "rest", "hold_seconds": 1, "acknowledged": True}
        with patch.dict(os.environ, {"QA_CONTROL_REST_URL": url}):
            self.jobs.start(body)
            result = self.finish()
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["output"]["accepted"], 2)
        with patch.dict(os.environ, {"QA_CONTROL_REST_URL": "", "QA_CONTROL_REST_ALLOWED_URLS": url}):
            with self.assertRaisesRegex(ValueError, "URL BE1 chưa được phép"):
                self.jobs.start({**body, "rest_url": url.replace("127.0.0.1", "localhost")})
            self.jobs.start({**body, "rest_url": url})
            result = self.finish()
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["output"]["accepted"], 2)
        self.assertEqual([body["raw_message"] for _, _, body in posts], expected)
        self.assertTrue(all(path == "/api/v1/events/ingest" and not down for path, down, _ in posts))

    @patch("tools.qa_generator.control.TAIL_SECONDS", 0.35)
    def test_udp_destination_relays_original_datagrams_without_claiming_receipt(self):
        expected = self.setup_output_relay()
        receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(receiver.close)
        receiver.bind(("127.0.0.1", 0))
        receiver.settimeout(5)
        port = receiver.getsockname()[1]
        body = {"action": "cycle", "channel": "udp", "hold_seconds": 1, "acknowledged": True}
        with patch.dict(os.environ, {"QA_CONTROL_UDP_ALLOWED_ENDPOINTS": f"127.0.0.1:{port}"}):
            with self.assertRaisesRegex(ValueError, "Đích BE1 không phù hợp"):
                self.jobs.start({**body, "udp_host": "127.0.0.1"})
            with self.assertRaisesRegex(ValueError, "Đích UDP chưa được phép"):
                self.jobs.start({**body, "udp_host": "127.0.0.2", "udp_port": port})
            self.assertEqual(self.device.commands, [])
            self.jobs.start({**body, "udp_host": "127.0.0.1", "udp_port": port})
            result = self.finish()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["output"]["sent"], 2)
        self.assertEqual(result["output"]["accepted"], 0)
        self.assertIn("chưa xác nhận BE1 nhận", result["be1"])
        self.assertEqual([receiver.recv(4096) for _ in expected], [(line + "\n").encode() for line in expected])

    def test_bgp_capture_matches_exact_peer_and_header_tag(self):
        head = "<189>49: xr-test: RP/0/0/CPU0:Dec 2 14:00:00 : bgp[1]: %ROUTING-BGP-5-ADJCHANGE : "
        self.assertEqual(
            matching_state(head + "neighbor 10.10.0.2 Down - Admin. shutdown", "xr-test", "10.10.0.2", True), "down"
        )
        self.assertIsNone(matching_state(head + "neighbor 10.10.0.20 Up", "xr-test", "10.10.0.2", True))
        self.assertIsNone(
            matching_state(head.replace("xr-test", "xr-test-2") + "neighbor 10.10.0.2 Up", "xr-test", "10.10.0.2", True)
        )

    @patch.dict(os.environ, {"QA_CONTROL_BGP_PEER": "10.10.0.2", "QA_CONTROL_BGP_AS": "65001"})
    def test_bgp_cycle_and_recovery_use_only_configured_peer(self):
        target = {"peer": "10.10.0.2", "asn": 65001}

        def bgp_state(peer):
            self.assertEqual(peer, target)
            return {"session": "idle" if self.device.down else "established"}

        def configure_bgp(peer, down):
            self.assertEqual(peer, target)
            self.device.configure(down)

        self.device.bgp_state = bgp_state
        self.device.configure_bgp = configure_bgp
        self.device.verify_bgp = lambda peer, down=False: bgp_state(peer)
        self.start("bgp_cycle")
        run = self.finish()
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["down"], {"session": "idle"})
        self.assertEqual(run["after"], {"session": "established"})
        self.assertEqual(self.device.commands, [True, False])
        with self.assertRaisesRegex(ValueError, "Không có lần chạy KB-05 cần khôi phục"):
            self.start("bgp_recover")

        self.device.commands.clear()
        self.device.fail_down = self.device.fail_restore = True
        self.start("bgp_cycle")
        self.assertEqual(self.finish()["status"], "restore_required")
        with self.assertRaises(ValueError):
            self.start("cycle")
        self.device.fail_restore = False
        self.start("bgp_recover")
        self.assertEqual(self.finish()["after"], {"session": "established"})
        self.assertFalse(any(record["status"] == "restore_required" for record in self.jobs.history()))

    @patch.dict(os.environ, {"QA_CONTROL_BGP_PEER": "10.10.0.2", "QA_CONTROL_BGP_AS": "65001"})
    def test_bgp_cycle_requires_established_peer(self):
        self.device.bgp_state = lambda _: {"session": "idle"}
        self.start("bgp_cycle")
        self.assertFalse(self.finish()["touched"])
        self.assertEqual(self.device.commands, [])

    def test_bgp_parses_peer_and_refuses_shutdown_outside_neighbor_mode(self):
        console = Console({})
        target = {"peer": "10.10.0.2", "asn": 65001}
        with patch.object(console, "command") as command:
            command.return_value = (
                "BGP neighbor is 10.10.0.2\r\n Remote AS 65002, local AS 65001, external link\r\n"
                " BGP state = Established, up for 00:01:30\r\n"
            )
            self.assertEqual(console.bgp_state(target), {"session": "established"})
            with self.assertRaises(DeviceError):
                console.bgp_state(dict(target, asn=65003))
            command.reset_mock()
            command.side_effect = [
                "RP/0/0/CPU0:ios(config)#",
                "RP/0/0/CPU0:ios(config-bgp)#",
                "RP/0/0/CPU0:ios(config-bgp)#",
                "RP/0/0/CPU0:ios#",
            ]
            with self.assertRaises(DeviceError):
                console.configure_bgp(target, True)
            self.assertNotIn("shutdown", [call.args[0] for call in command.call_args_list])

    def test_stop_restores_and_rejects_overlap(self):
        run = self.start(hold=30)
        self.assertTrue(self.device.signal.wait(5))
        with self.assertRaises(ValueError):
            self.start()
        self.jobs.cancel(run["run_id"])
        self.assertEqual(self.finish()["status"], "stopped")
        self.assertFalse(self.device.down)

    def test_unknown_commit_always_attempts_restore(self):
        self.device.fail_down = True
        self.start()
        run = self.finish()
        self.assertEqual(run["status"], "failed")
        self.assertEqual(self.device.commands, [True, False])
        self.assertEqual(run["after"]["admin"], "up")

    def test_recovery_failure_fences_next_run_until_recovered(self):
        self.device.fail_down = self.device.fail_restore = True
        self.start()
        run = self.finish()
        self.assertEqual(run["status"], "restore_required")
        self.assertNotIn("test secret", json.dumps(run))
        with self.assertRaises(ValueError):
            self.start()
        self.device.fail_restore = False
        self.start("recover")
        self.assertEqual(self.finish()["status"], "completed")
        self.assertFalse(any(r["status"] == "restore_required" for r in self.jobs.history()))

    def test_restart_requires_recovery(self):
        self.jobs.write(
            {
                "run_id": "a" * 32,
                "started_at": "2026-11-30",
                "status": "running",
                "touched": True,
                "device": "127.0.0.1:30009",
            }
        )
        with self.assertRaises(ValueError):
            self.start()

    def test_reject_command_injection_and_unbounded_holds(self):
        for body in (
            {"action": "raw", "command": "reload"},
            {"action": "cycle", "hold_seconds": True},
            {"action": "cycle", "hold_seconds": 31},
            {"action": "cycle", "hold_seconds": 1, "acknowledged": False},
        ):
            with self.assertRaises(ValueError):
                self.jobs.start(body)
        self.assertEqual(self.device.commands, [])

    def test_prompt_and_errors(self):
        self.assertIsNotNone(PROMPT.search(b"\r\nRP/0/0/CPU0:ios(config-if)#"))
        self.assertIsNone(PROMPT.search(b"RP/0/0/CPU0:Nov 30: syslog # blah"))
        self.assertTrue(ERROR.search("% Failed to commit one or more configuration items"))
        self.assertTrue(ERROR.search("% Invalid input detected at '^' marker."))
        console = Console({})
        console.command = lambda _: INTERFACE + " is up, line protocol is up\r\n"
        self.assertEqual(console.state()["protocol"], "up")
        console.command = (
            lambda _: INTERFACE + " is administratively down, line protocol is administratively\r\ndown\r\n"
        )
        self.assertEqual(console.state()["protocol"], "administratively down")
        console.command = lambda _: INTERFACE + " is not ready, line protocol is not ready\r\n"
        self.assertEqual(console.state(), {"admin": "not ready", "protocol": "not ready"})

    def test_interface_read_skips_idle_prompt_without_resending_command(self):
        console = Console({})
        idle_prompt = b"\r\nRP/0/0/CPU0:ios#"
        reply = (
            b"Tue Dec  1 09:12:44.168 UTC\r\n"
            b"GigabitEthernet0/0/0/0 is up, line protocol is up\r\n"
            b"RP/0/0/CPU0:ios#"
        )
        with patch.object(console, "conn") as conn:
            conn.expect.side_effect = [(0, None, idle_prompt), (0, None, reply)]
            self.assertEqual(console.state(), {"admin": "up", "protocol": "up"})
            conn.write.assert_called_once_with(b"show interfaces GigabitEthernet0/0/0/0\r")

    def test_launcher_help_without_device_connection(self):
        result = subprocess.run([sys.executable, "tools/lab_control.py", "--help"], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertIn(b"--console-port", result.stdout)

    def test_launcher_prompts_for_the_lab_host_when_unset(self):
        with (
            patch.object(sys, "argv", ["lab_control.py", "--docker"]),
            patch.dict(os.environ, {"QA_CONTROL_HOST": ""}),
            patch("builtins.input", return_value="192.168.79.128") as prompt,
            patch("tools.lab_control.getpass", return_value="test-only"),
            patch("tools.lab_control.start_docker") as launch,
        ):
            launch_lab_control()
        prompt.assert_called_once()
        self.assertEqual(launch.call_args.args[0]["HOST"], "192.168.79.128")

    def test_docker_launcher_passes_credentials_only_in_environment(self):
        values = {
            "HOST": "127.0.0.1",
            "PORT": "30009",
            "USERNAME": "fake",
            "PASSWORD": "test-only",
        }
        with patch("tools.lab_control.subprocess.run") as run:
            start_docker(values)
        args, kwargs = run.call_args
        self.assertNotIn("test-only", " ".join(args[0]))
        self.assertEqual(kwargs["env"]["QA_CONTROL_PASSWORD"], "test-only")
        self.assertEqual(args[0][-1], "qa-generator")
        self.assertIn("--no-deps", args[0])

    def test_http_without_token_and_origin_guard(self):
        with patch("tools.qa_generator.web.ControlJobs", return_value=self.jobs):
            handler = handler_for(Jobs(self.temp.name))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        with urlopen(base) as response:
            page = response.read().decode()
            self.assertIn("Điều khiển lab", page)
            self.assertNotIn('id="token"', page)
            self.assertIn("Chạy không cần kết nối thiết bị", page)
        with self.assertRaises(HTTPError) as removed:
            urlopen(base + "/generator")
        self.assertEqual(removed.exception.code, 404)
        body = json.dumps({"action": "check"}).encode()
        request = Request(base + "/api/control/runs", data=body, headers={"Content-Type": "application/json"})
        with urlopen(request) as response:
            self.assertEqual(response.status, 202)
        self.assertEqual(self.finish()["status"], "completed")
        request.add_header("Origin", "http://untrusted.invalid")
        with self.assertRaises(HTTPError) as result:
            urlopen(request)
        self.assertEqual(result.exception.code, 403)

    @patch.dict(
        os.environ,
        {
            "QA_CONTROL_ALLOWED_ENDPOINTS": "127.0.0.1:30010=xr-test,127.0.0.1:30011",
            "QA_CONTROL_RELAY_HOST": "127.0.0.1",
            "QA_CONTROL_SYSLOG_TAG": "legacy-xr",
        },
    )
    def test_browser_console_connection_is_checked_and_scoped_to_selected_session(self):
        configs = []

        def factory(config):
            configs.append(config)
            if config["password"] == "incorrect":
                raise DeviceError("Không đăng nhập được")
            return self.device

        self.jobs.factory = factory
        with patch("tools.qa_generator.web.ControlJobs", return_value=self.jobs):
            handler = handler_for(Jobs(self.temp.name))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}/api/control"

        def call(path, body=None, connection_id=None, headers=None):
            headers = {"Content-Type": "application/json", **(headers or {})}
            if connection_id:
                headers["X-N42-Console"] = connection_id
            content = json.dumps(body).encode() if body is not None else None
            with urlopen(Request(base + path, data=content, headers=headers), timeout=2) as response:
                return json.load(response)

        credentials = {
            "vendor": "cisco",
            "host": "127.0.0.1",
            "port": 30010,
            "username": "fake",
            "password": "web-only-test",
        }
        for headers, expected in (({"Host": "untrusted.invalid"}, 403), ({"Origin": "http://untrusted.invalid"}, 403)):
            with self.assertRaises(HTTPError) as rejected:
                call("/connect", credentials, headers=headers)
            self.assertEqual(rejected.exception.code, expected)
        with self.assertRaises(HTTPError) as rejected:
            call("/connect", {**credentials, "port": 30012})
        self.assertEqual(rejected.exception.code, 422)
        self.assertEqual(configs, [])

        first = call("/connect", credentials)
        first_id = first["connection_id"]
        self.addCleanup(self.jobs.disconnect, first_id)
        self.assertEqual(first["device"], "127.0.0.1:30010")
        self.assertEqual(self.device.commands, [])
        with self.assertRaises(HTTPError):
            call("/connect", {**credentials, "port": 30011, "password": "incorrect"}, first_id)
        first_catalog = call("/catalog", connection_id=first_id)
        self.assertEqual(first_catalog["device"], first["device"])
        self.assertTrue(first_catalog["outputs"]["file"]["ready"])

        second = call("/connect", {**credentials, "port": 30011})
        second_id = second["connection_id"]
        self.addCleanup(self.jobs.disconnect, second_id)
        second_catalog = call("/catalog", connection_id=second_id)
        self.assertEqual(second_catalog["device"], second["device"])
        self.assertFalse(second_catalog["outputs"]["file"]["ready"])
        self.assertEqual(call("/catalog")["device"], "127.0.0.1:30009")
        run = call("/runs", {"action": "check"}, first_id)
        self.assertEqual(self.finish()["status"], "completed")
        self.assertEqual(run["device"], first["device"])
        self.assertEqual(configs[-1]["password"], credentials["password"])
        self.assertNotIn(credentials["password"], json.dumps([first, second, call("/runs")]))

        call("/disconnect", {}, first_id)
        self.assertFalse(call("/catalog", connection_id=first_id)["ready"])
        self.assertFalse(call("/catalog", connection_id="none")["ready"])
        self.assertTrue(call("/catalog", connection_id=second_id)["ready"])
        with self.assertRaises(HTTPError) as expired:
            call("/runs", {"action": "check"}, first_id)
        self.assertEqual(expired.exception.code, 422)

    def test_console_adapter_against_local_tcp_device(self):
        commands = []

        class Router(socketserver.StreamRequestHandler):
            def handle(self):
                self.request.settimeout(3)

                def read_command():
                    data = bytearray()
                    while not data.endswith(b"\r"):
                        byte = self.rfile.read(1)
                        if not byte:
                            raise EOFError()
                        data.extend(byte)
                    return data.decode().strip()

                def send(text):
                    self.wfile.write(text.encode())
                    self.wfile.flush()

                try:
                    if self.server.login_start == "quiet":
                        read_command()
                    elif self.server.login_start == "return":
                        send("ios con0/0/CPU0 is now available\r\nPress RETURN to get started.\r\n")
                        if read_command():
                            return
                    nexus = self.server.login_start == "nexus"
                    send("switch login: " if nexus else "Username: ")
                    if read_command() != "fake":
                        return
                    send("Password: ")
                    if read_command() != "test-only":
                        return
                    prompt = "\r\n\x1b[0mswitch# \x1b[?2004h" if nexus else "\r\nRP/0/0/CPU0:ios#"
                    send(prompt)
                    down = False
                    paging_disabled = False
                    while True:
                        cmd = read_command()
                        commands.append(cmd)
                        output = ""
                        if cmd == "terminal length 0":
                            paging_disabled = True
                        elif cmd == "show version":
                            if nexus:
                                send("Cisco Nexus Operating System (NX-OS) Software\r\n\x1b[7m--More--\x1b[0m")
                                if self.rfile.read(1) != b" ":
                                    return
                                output = "\r\nNXOS: version 10.5(2)"
                            elif paging_disabled:
                                output = "Cisco IOS XR Software, Version 6.1.3"
                                if self.server.login_start == "cold-start":
                                    send(output + "\r\n")
                                    if read_command():
                                        return
                                    send(prompt)
                                    continue
                            else:
                                return
                        elif cmd == "show interfaces " + INTERFACE:
                            state = "administratively down" if down else "up"
                            output = f"{INTERFACE} is {state}, line protocol is {state}"
                        elif cmd == "configure":
                            prompt = "\r\nRP/0/0/CPU0:ios(config)#"
                        elif cmd.startswith("interface "):
                            prompt = "\r\nRP/0/0/CPU0:ios(config-if)#"
                        elif cmd == "shutdown":
                            down = True
                        elif cmd == "no shutdown":
                            down = False
                        elif cmd == "end":
                            prompt = "\r\nRP/0/0/CPU0:ios#"
                        send(output + prompt)
                except (EOFError, OSError):
                    return

        for start in ("quiet", "return", "username", "nexus", "cold-start"):
            with self.subTest(start=start):
                server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Router)
                server.login_start = start
                threading.Thread(target=server.serve_forever, daemon=True).start()
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
                config = {
                    "host": "127.0.0.1",
                    "port": server.server_address[1],
                    "username": "fake",
                    "password": "test-only",
                }
                if start == "nexus":
                    self.jobs.factory = Console
                    body = {"vendor": "cisco", **config, "device_type": "nexus"}
                    command_start = len(commands)
                    with patch.dict(os.environ, {"QA_CONTROL_PORT": str(config["port"])}):
                        with self.assertRaisesRegex(ValueError, "Cisco Nexus.*Cisco XRv"):
                            self.jobs.connect({**body, "device_type": "xrv"})
                        self.assertEqual(self.jobs.connections, {})
                        connection_id = self.jobs.connect(body)["connection_id"]
                        self.addCleanup(self.jobs.disconnect, connection_id)
                        catalog = self.jobs.catalog(connection_id)
                        self.assertTrue(catalog["ready"])
                        self.assertEqual(catalog["profile"]["model"], "Nexus")
                        self.assertEqual(catalog["actions"], [])
                        with self.assertRaisesRegex(ValueError, "chỉ hỗ trợ Cisco XRv"):
                            self.jobs.start({"action": "check"}, connection_id)
                    self.assertEqual(commands[command_start:], ["show version", "show version"])
                    continue
                if start == "username":
                    with self.assertRaisesRegex(DeviceError, "Cisco XRv.*Cisco Nexus"):
                        with Console({**config, "device_type": "nexus"}):
                            self.fail("Connected to the wrong platform")
                with (
                    patch("tools.qa_generator.control.VERSION_RESPONSE_TIMEOUT", 0.5 if start == "cold-start" else 20),
                    Console(config) as console,
                ):
                    self.assertEqual(console.state()["admin"], "up")
                    console.configure(True)
                    self.assertEqual(console.verify(True)["admin"], "administratively down")
                    console.configure(False)
                    self.assertEqual(console.verify()["admin"], "up")
        self.assertEqual(commands.count("commit"), 8)


if __name__ == "__main__":
    unittest.main()
