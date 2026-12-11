"""Buildless, same-origin local QA UI. No changes to the product FastAPI app."""

import argparse
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import signal
import threading
from urllib.parse import urlsplit
from uuid import uuid4

from .engine import RunConfig, catalog, execute, prepare, preview
from .control import ControlJobs
from . import simulation

STATIC = Path(__file__).parent / "static"
FILES = {"generated.log", "expected.jsonl", "run.json", "payload.bin"}


class Jobs:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.Lock()
        self.active = None
        self.stop = threading.Event()
        self.worker = None

    def start(self, config):
        specs = prepare(config)
        # Rendering the preview catches faulty template registrations before starting a job.
        preview(config)
        return self._start(config, len(specs), execute)

    def start_simulation(self, body):
        config = simulation.prepare(self.root, body)
        return self._start(config, config.planned, simulation.execute, evidence=config.evidence)

    def _start(self, config, planned, runner, evidence=None):
        with self.lock:
            if self.worker and self.worker.is_alive():
                raise ValueError("Đang có một lần chạy; hãy dừng hoặc chờ hoàn tất")
            run_id = uuid4().hex
            self.stop = threading.Event()
            self.active = {
                "run_id": run_id,
                "status": "queued",
                "planned": planned,
                "generated": 0,
                "attempted": 0,
                "sent": 0,
                "errors": 0,
                "unknown_outcomes": 0,
                **(evidence(run_id) if evidence else {}),
            }
            self.worker = threading.Thread(target=self._run, args=(config, run_id, runner), daemon=True)
            self.worker.start()
            return dict(self.active)

    def _run(self, config, run_id, runner):
        try:
            runner(config, self.root, self.stop, self.update, run_id)
        except Exception as exc:
            self.update({**self.get(run_id), "status": "failed", "last_error": str(exc)})

    def update(self, stats):
        with self.lock:
            self.active = stats

    def get(self, run_id):
        if not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise ValueError("run_id không hợp lệ")
        with self.lock:
            if self.active and self.active["run_id"] == run_id:
                return dict(self.active)
        result = json.loads((self.root / run_id / "run.json").read_text(encoding="utf-8"))
        if result["status"] in ("running", "queued"):
            result["status"] = "interrupted"
        return result

    def history(self):
        if not self.root.exists():
            return []
        folders = sorted(
            (p for p in self.root.iterdir() if re.fullmatch(r"[a-f0-9]{32}", p.name)),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:30]
        records = []
        for folder in folders:
            try:
                records.append(self.get(folder.name))
            except (ValueError, OSError):
                continue
        with self.lock:
            active = dict(self.active) if self.active else None
        if active and not any(r["run_id"] == active["run_id"] for r in records):
            records.insert(0, active)
        return records

    def cancel(self, run_id):
        with self.lock:
            if not self.active or self.active["run_id"] != run_id:
                raise ValueError("Không có lần chạy đang hoạt động tương ứng")
            self.stop.set()


def handler_for(jobs):
    control = ControlJobs(jobs.root)
    jobs.control = control

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def console_connection_id(self):
            connection_id = self.headers.get("X-N42-Console")
            if connection_id is not None and not re.fullmatch(r"none|[a-f0-9]{32}", connection_id):
                raise ValueError("Mã kết nối console không hợp lệ")
            return connection_id

        def reply(self, status, value, content_type="application/json; charset=utf-8", attachment=None):
            payload = (
                json.dumps(value, ensure_ascii=False).encode("utf-8") if isinstance(value, (dict, list)) else value
            )
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'")
            if attachment:
                self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
            self.end_headers()
            self.wfile.write(payload)

        def download(self, files, filename):
            size = sum(path.stat().st_size for path in files)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            try:
                for path in files:
                    with path.open("rb") as source:
                        shutil.copyfileobj(source, self.wfile)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):  # noqa: N802
            path = urlsplit(self.path).path
            try:
                if path == "/health":
                    self.reply(200, {"status": "ok"})
                elif path == "/api/control/catalog":
                    self.reply(200, control.catalog(self.console_connection_id()))
                elif path == "/api/control/runs":
                    self.reply(200, control.history())
                elif match := re.fullmatch(r"/api/control/runs/([a-f0-9]{32})/syslog\.log", path):
                    self.reply(200, control.log_file(match[1]), "text/plain; charset=utf-8", f"n42-xrv-{match[1]}.log")
                elif match := re.fullmatch(r"/api/control/file-groups/([a-f0-9]{32})/syslog\.log", path):
                    self.reply(
                        200, control.grouped_log(match[1]), "text/plain; charset=utf-8", f"n42-xrv-group-{match[1]}.log"
                    )
                elif path == "/api/catalog":
                    self.reply(
                        200,
                        {
                            **catalog(),
                            "defaults": {
                                **asdict(RunConfig()),
                                "host": os.getenv("QA_UDP_HOST", "app"),
                                "api_url": os.getenv("QA_API_URL", "http://app:8080/api/v1/events/ingest"),
                            },
                        },
                    )
                elif path == "/api/runs":
                    self.reply(200, jobs.history())
                elif path == "/api/simulations/catalog":
                    self.reply(200, simulation.catalog(jobs.root))
                elif match := re.fullmatch(r"/api/simulations/file-groups/([a-f0-9]{32})/syslog\.log", path):
                    self.download(simulation.grouped_files(jobs.root, match[1]), f"n42-qa-group-{match[1]}.log")
                elif match := re.fullmatch(r"/api/runs/([a-f0-9]{32})", path):
                    self.reply(200, jobs.get(match[1]))
                elif match := re.fullmatch(r"/api/runs/([a-f0-9]{32})/files/([a-z.]+)", path):
                    if match[2] not in FILES:
                        raise FileNotFoundError()
                    # Only finished runs may be downloaded: never read a partially written artifact.
                    if jobs.get(match[1])["status"] in ("queued", "running"):
                        self.reply(409, {"error": "Chờ lần chạy hoàn tất trước khi tải"})
                        return
                    self.download([jobs.root / match[1] / match[2]], match[2])
                elif path in ("/", "/style.css", "/control.js"):
                    filename = "control.html" if path == "/" else path[1:]
                    mime = {
                        "control.html": "text/html",
                        "control.js": "text/javascript",
                        "style.css": "text/css",
                    }[filename]
                    self.reply(200, (STATIC / filename).read_bytes(), mime + "; charset=utf-8")
                else:
                    self.reply(404, {"error": "Không tìm thấy"})
            except (ValueError, TypeError) as exc:
                self.reply(422, {"error": str(exc)})
            except FileNotFoundError:
                self.reply(404, {"error": "Không tìm thấy kết quả"})

        def do_POST(self):  # noqa: N802
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            if origin and urlsplit(origin).netloc != host:
                self.reply(403, {"error": "Chỉ nhận thao tác cùng nguồn"})
                return
            if self.path in ("/api/control/connect", "/api/control/disconnect") and not re.fullmatch(
                r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", host, re.IGNORECASE
            ):
                self.reply(403, {"error": "Mở web bằng địa chỉ localhost hoặc qua SSH tunnel"})
                return
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                self.reply(415, {"error": "Cần application/json"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192:
                    raise ValueError("Request cần từ 1 đến 8192 bytes")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("Request phải là JSON object")
                if self.path == "/api/control/connect":
                    self.reply(200, control.connect(body, self.console_connection_id()))
                elif self.path == "/api/control/disconnect":
                    control.disconnect(self.console_connection_id())
                    self.reply(200, {"status": "disconnected"})
                elif self.path == "/api/control/runs":
                    self.reply(202, control.start(body, self.console_connection_id()))
                elif match := re.fullmatch(r"/api/control/runs/([a-f0-9]{32})/stop", self.path):
                    control.cancel(match[1])
                    self.reply(200, {"status": "stopping"})
                elif self.path == "/api/preview":
                    self.reply(200, preview(RunConfig(**body)))
                elif self.path == "/api/runs":
                    self.reply(202, jobs.start(RunConfig(**body)))
                elif self.path == "/api/simulations/runs":
                    self.reply(202, jobs.start_simulation(body))
                elif match := re.fullmatch(r"/api/runs/([a-f0-9]{32})/stop", self.path):
                    jobs.cancel(match[1])
                    self.reply(200, {"status": "stopping"})
                else:
                    self.reply(404, {"error": "Không tìm thấy"})
            except (ValueError, TypeError, OSError) as exc:
                self.reply(422, {"error": str(exc)})

    return Handler


def main():
    parser = argparse.ArgumentParser(description="N42 QA local web tool")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--output-dir", default="logs/generator")
    args = parser.parse_args()
    jobs = Jobs(args.output_dir)
    server = ThreadingHTTPServer((args.host, args.port), handler_for(jobs))

    def shutdown(*_):
        jobs.stop.set()
        jobs.control.stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print(f"N42 QA: http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    finally:
        jobs.stop.set()
        jobs.control.stop.set()
        if jobs.worker:
            jobs.worker.join(timeout=5)
        if jobs.control.worker:
            jobs.control.worker.join(timeout=5)
        server.server_close()


if __name__ == "__main__":
    main()
