"""Replay approved lab inputs and generate the fixed QA cases used on the control page."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
from itertools import cycle, islice
import json
import re
from types import SimpleNamespace
import time

from .control_output import configured_rest_urls, rest_target, udp_target
from .engine import source_identity, write_json
from .transport import HTTPOutcomeUnknown, Output

INPUTS = {"kb02": ("kb02-ios-xr.log",), "kb08": ("kb08-cisco.log", "kb08-juniper.log")}
MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_DATAGRAM_BYTES = 65507
MALFORMED = {
    "empty": "Datagram rỗng",
    "one_byte": "Datagram 1 byte",
    "encoding": "Encoding lỗi",
    "missing_pri": "Thiếu PRI",
    "below_limit": "Dưới giới hạn 1 byte",
    "at_limit": "Đúng giới hạn",
    "above_limit": "Trên giới hạn 1 byte",
}
BINARY_CASES = {"empty", "encoding"}
UDP_SIZE_CASES = {"below_limit": -1, "at_limit": 0, "above_limit": 1}


def catalog(root):
    scenarios = {}
    for scenario, filenames in INPUTS.items():
        missing = [name for name in filenames if not (root / "inputs" / name).is_file()]
        scenarios[scenario] = {"ready": not missing, "missing": missing}
    scenarios["kb07"] = {"ready": True, "cases": MALFORMED}
    urls = configured_rest_urls()
    return {"scenarios": scenarios, "rest_url": next(iter(urls), "")}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def read_inputs(root, scenario):
    corpora = []
    hashes = {}
    for name in INPUTS[scenario]:
        path = root / "inputs" / name
        try:
            with path.open("rb") as file:
                data = file.read(MAX_INPUT_BYTES + 1)
        except FileNotFoundError:
            raise ValueError(f"Thiếu mẫu hoặc corpus đã duyệt: inputs/{name}") from None
        if len(data) > MAX_INPUT_BYTES:
            raise ValueError(f"inputs/{name} vượt giới hạn 8 MiB của bộ dữ liệu nguồn")
        try:
            lines = data.decode("utf-8").removesuffix("\n").split("\n")
            lines = [line.removesuffix("\r") for line in lines]
        except UnicodeDecodeError:
            raise ValueError(f"inputs/{name} phải là tệp UTF-8") from None
        if not lines or any(not line.strip() or "\x00" in line or "\r" in line for line in lines):
            raise ValueError(f"inputs/{name} phải có một bản tin syslog hợp lệ trên mỗi dòng")
        if any(len(line.encode("utf-8")) > MAX_DATAGRAM_BYTES for line in lines):
            raise ValueError(f"inputs/{name} có bản tin vượt giới hạn kích thước dữ liệu phát")
        hashes[name] = hashlib.sha256(data).hexdigest()
        corpora.append(tuple(lines))
    return tuple(corpora), hashes


def control_message(run_id):
    now = datetime.now(timezone.utc)
    month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[now.month - 1]
    stamp = f"{month} {now.day:2} {now:%H:%M:%S}"
    return f"<134>{stamp} qa-cisco-lab %LINK-3-UPDOWN: Interface Ethernet0/1, changed state to up qa_run={run_id}"


def malformed_message(case, packet_size, control):
    if case in UDP_SIZE_CASES:
        return (control + " ").encode("ascii").ljust(packet_size, b"x")
    return {
        "empty": b"",
        "one_byte": b"x",
        "encoding": control.encode("ascii") + b" \xff",
        "missing_pri": re.sub(r"^<\d+>", "", control),
    }[case]


@dataclass(frozen=True)
class Simulation:
    scenario: str
    channel: str
    transport: SimpleNamespace
    planned: int
    case: str | None = None
    packet_size: int | None = None
    rate: int = 0
    duration: int = 0
    corpora: tuple = ()
    hashes: dict | None = None
    file_group: str | None = None

    def evidence(self, run_id):
        return {
            "scenario": self.scenario,
            "source": "replay" if self.scenario == "kb02" else "simulator",
            "mode": self.channel,
            "case": self.case,
            "packet_size": self.packet_size,
            "rate": self.rate,
            "duration": self.duration,
            "input_sha256": self.hashes or {},
            "file_group": run_id if self.file_group == "new" else self.file_group,
            "started_at": utc_now(),
        }

    def messages(self, run_id):
        if self.scenario == "kb07":
            control = control_message(run_id)
            return iter((malformed_message(self.case, self.packet_size, control), control))
        if self.scenario == "kb02":
            return iter(self.corpora[0])
        paired = zip(cycle(self.corpora[0]), cycle(self.corpora[1]))
        interleaved = (line for pair in paired for line in pair)
        return islice(interleaved, self.planned)


def prepare(root, body):
    scenario, channel = body.get("scenario"), body.get("channel")
    if not isinstance(scenario, str) or scenario not in ("kb02", "kb07", "kb08"):
        raise ValueError("Kịch bản giả lập không hợp lệ")
    if channel not in ("udp", "rest", "file"):
        raise ValueError("Chọn kênh UDP, REST hoặc File")

    case = body.get("case") if scenario == "kb07" else None
    packet_size = None
    if scenario == "kb07":
        if not isinstance(case, str) or case not in MALFORMED:
            raise ValueError("Chọn ca kiểm thử KB-07")
        if channel == "rest" and (case in BINARY_CASES or case in UDP_SIZE_CASES):
            raise ValueError("Ca này cần dữ liệu byte gốc. Chọn UDP hoặc File.")
        if case in UDP_SIZE_CASES:
            limit = body.get("byte_limit")
            if type(limit) is not int or not 1 <= limit + UDP_SIZE_CASES[case] <= MAX_DATAGRAM_BYTES:
                raise ValueError("Nhập giới hạn byte của build sao cho mẫu dài từ 1 đến 65507 byte")
            packet_size = limit + UDP_SIZE_CASES[case]
            if packet_size <= len(control_message("0" * 32).encode("ascii")):
                raise ValueError("Kích thước mẫu phải đủ chỗ cho header syslog và mã lượt chạy")

    group = body.get("file_group")
    if group is not None:
        if channel != "file" or case in BINARY_CASES or not isinstance(group, str):
            raise ValueError("Chỉ gộp được các tệp log văn bản")
        if group != "new":
            if not re.fullmatch(r"[a-f0-9]{32}", group):
                raise ValueError("Nhóm file giả lập không hợp lệ")
            try:
                anchor = json.loads((root / group / "run.json").read_text(encoding="utf-8"))
            except FileNotFoundError:
                raise ValueError("Không tìm thấy nhóm file giả lập") from None
            if anchor.get("file_group") != group or not anchor.get("file_ready"):
                raise ValueError("Nhóm file giả lập chưa sẵn sàng")

    transport = SimpleNamespace(mode="file")
    if channel == "udp":
        transport = udp_target(body.get("udp_host"), body.get("udp_port", 5514))
    elif channel == "rest":
        urls = configured_rest_urls()
        url = body.get("rest_url") or next(iter(urls), "")
        if rest_target(url) not in urls:
            raise ValueError("URL BE1 chưa được phép trong QA_CONTROL_REST_ALLOWED_URLS")
        transport = SimpleNamespace(mode="http", api_url=url)

    rate = duration = 0
    corpora, hashes = (), {}
    planned = 2
    if scenario in INPUTS:
        corpora, hashes = read_inputs(root, scenario)
        planned = len(corpora[0])
    if scenario == "kb08":
        rate, duration = body.get("rate"), body.get("duration")
        if type(rate) is not int or rate not in (200, 500, 1000):
            raise ValueError("Chọn tốc độ 200, 500 hoặc 1000 bản tin/giây")
        if type(duration) is not int or not 1 <= duration <= 3600:
            raise ValueError("Thời lượng phải từ 1 đến 3600 giây")
        planned = rate * duration
    return Simulation(scenario, channel, transport, planned, case, packet_size, rate, duration, corpora, hashes, group)


def execute(config, root, stop, progress, run_id):
    folder = root / run_id
    folder.mkdir(parents=True, exist_ok=False)
    stats = {
        **source_identity(),
        **config.evidence(run_id),
        "run_id": run_id,
        "status": "running",
        "planned": config.planned,
        "generated": 0,
        "attempted": 0,
        "sent": 0,
        "accepted": 0 if config.channel == "rest" else None,
        "errors": 0,
        "unknown_outcomes": 0,
        "last_error": None,
        "file_ready": False,
        "binary_ready": False,
        "payload_counts_ready": False,
    }
    write_json(folder / "run.json", stats)
    output = None
    digest = hashlib.sha256()
    payload_counts = defaultdict(Counter)
    start = time.monotonic()
    try:
        output = Output(config.transport, allow_shared=True)
        start = time.monotonic()
        with (folder / "generated.log").open("wb") as logs, (folder / "expected.jsonl").open("wb") as evidence:
            for index, message in enumerate(config.messages(run_id)):
                if config.channel != "file" and (config.rate or (config.scenario == "kb07" and index)):
                    offset = index / config.rate if config.rate else 0.25
                    if stop.wait(max(0, start + offset - time.monotonic())):
                        break
                if stop.is_set():
                    break
                if config.rate and config.channel != "file" and time.monotonic() >= start + config.duration:
                    break
                raw = message if isinstance(message, bytes) else message.encode("utf-8")
                if index == 0 and config.case in BINARY_CASES:
                    (folder / "payload.bin").write_bytes(raw)
                    stats["binary_ready"] = True
                else:
                    logs.write(raw + b"\n")
                    digest.update(raw + b"\n")
                    stats["file_ready"] = True
                stats["generated"] += 1
                outcome = "file"
                if config.channel != "file":
                    stats["attempted"] += 1
                    try:
                        code = output.send(raw if config.channel == "udp" else raw.decode("utf-8"))
                        if config.channel == "rest" and code != 201:
                            raise RuntimeError(f"BE1 trả HTTP {code}, mong đợi HTTP 201")
                        stats["sent"] += 1
                        if config.channel == "rest":
                            stats["accepted"] += 1
                        outcome = "sent"
                    except (HTTPOutcomeUnknown, OSError, RuntimeError, HTTPException) as exc:
                        stats["last_error"] = str(exc)
                        outcome = "unknown" if isinstance(exc, HTTPOutcomeUnknown) else "failed"
                        stats["unknown_outcomes" if outcome == "unknown" else "errors"] += 1
                if config.scenario == "kb08":
                    payload_counts[raw][outcome] += 1
                elif config.scenario == "kb07" or outcome in ("failed", "unknown"):
                    row = {
                        "sequence": index + 1,
                        "outcome": outcome,
                        "size": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest(),
                    }
                    evidence.write((json.dumps(row) + "\n").encode("utf-8"))
                if index % 200 == 0:
                    progress(dict(stats))
            for raw, outcomes in payload_counts.items():
                row = {
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "size": len(raw),
                    "outcomes": dict(outcomes),
                }
                evidence.write((json.dumps(row) + "\n").encode("utf-8"))
        stats["payload_counts_ready"] = bool(payload_counts)
        if stop.is_set():
            stats["status"] = "stopped"
        elif stats["generated"] != config.planned or stats["errors"] or stats["unknown_outcomes"]:
            stats["status"] = "completed_with_errors"
        else:
            stats["status"] = "completed"
    except Exception as exc:
        stats.update(status="failed", last_error=str(exc))
    finally:
        if output:
            output.close()
        stats["elapsed_seconds"] = round(time.monotonic() - start, 6)
        stats["actual_rate"] = round(stats["sent"] / max(stats["elapsed_seconds"], 1e-6), 2)
        stats["log_sha256"] = digest.hexdigest()
        write_json(folder / "run.json", stats)
        progress(dict(stats))


def grouped_files(root, group_id):
    files = []
    for path in root.glob("*/run.json"):
        record = json.loads(path.read_text(encoding="utf-8"))
        if (
            record.get("source") in ("replay", "simulator")
            and record.get("file_group") == group_id
            and record.get("file_ready")
            and record["status"] not in ("queued", "running")
        ):
            files.append((record["started_at"], path.with_name("generated.log")))
    if not files:
        raise FileNotFoundError()
    return [path for _, path in sorted(files)]
