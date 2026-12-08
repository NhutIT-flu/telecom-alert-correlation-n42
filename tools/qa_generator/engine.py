"""Versioned scenarios and reproducible, interruptible output shared by CLI/UI."""

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import random
import re
import threading
import time
import subprocess
from uuid import uuid4
from urllib.parse import urlsplit

from .profiles import MODELS, PLATFORMS, SCENARIOS, TEMPLATES
from .transport import HTTPOutcomeUnknown, Output

MAX_EVENTS = 100_000
VARIANTS = {
    "standard": "Tiêu chuẩn",
    "below": "Dưới ngưỡng",
    "above": "Trên ngưỡng",
    "boundary": "Đúng biên",
    "outside": "Ngoài cửa sổ",
    "other_interface": "Khác interface",
    "other_device": "Khác thiết bị",
    "storm": "Bão sự kiện",
}


def ready(platform, scenario):
    events = SCENARIOS[scenario]["events"]
    return bool(events) and all((platform, event) in TEMPLATES for event in events)


def catalog():
    platforms = []
    for profile in PLATFORMS:
        scenarios = []
        for key, value in SCENARIOS.items():
            enabled = ready(profile["id"], key)
            if key == "kb08":
                enabled = any(p == profile["id"] for p, _ in TEMPLATES)
            scenarios.append(
                {
                    "id": key,
                    **value,
                    "ready": enabled,
                    "status": "ready" if enabled else ("developing" if key == "kb07" else "awaiting_sample"),
                }
            )
        platforms.append(
            {
                **profile,
                "models": MODELS.get(profile["id"], []),
                "ready": any(s["ready"] for s in scenarios),
                "scenarios": scenarios,
            }
        )
    return {
        "version": "N42-11-v2",
        "vendors": [
            {"id": "cisco", "label": "Cisco"},
            {"id": "juniper", "label": "Juniper"},
            {"id": "huawei", "label": "Huawei", "status": "developing"},
        ],
        "devices": [
            {"id": "router", "label": "Router"},
            {"id": "switch", "label": "Switch"},
            {"id": "firewall", "label": "Tường lửa"},
        ],
        "platforms": platforms,
        "variants": VARIANTS,
    }


@dataclass(frozen=True)
class RunConfig:
    vendor: str = "cisco"
    device: str = "router"
    platform: str = "ios-xr"
    model: str = ""
    scenario: str = "random"
    variant: str = "standard"
    count: int = 100
    repeat: int = 1
    rate: float = 500
    seed: str = "N42-11-v1"
    hostname: str = "lab-device-01"
    device_ip: str = "10.10.1.10"
    interface: str = "lab-port-01"
    peer_ip: str = "10.10.0.2"
    start_time: str = "2026-11-16T00:00:00+00:00"
    mode: str = "file"
    host: str = "127.0.0.1"
    port: int = 5514
    api_url: str = "http://127.0.0.1:8080/api/v1/events/ingest"
    threshold: int = 3
    window: float = 300

    def __post_init__(self):
        if self.mode in ("api", "rest"):
            object.__setattr__(self, "mode", "http")
        for name, low, high in (
            ("count", 1, MAX_EVENTS),
            ("repeat", 1, 1000),
            ("port", 1, 65535),
            ("threshold", 2, 1000),
        ):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{name}: cần số nguyên từ {low} đến {high}")
        for name, high in (("rate", 10000), ("window", 3600)):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= high:
                raise ValueError(f"{name}: cần số hữu hạn > 0 và ≤ {high}")
        for name in ("hostname", "interface", "host", "seed"):
            value = getattr(self, name)
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_./:-]{1,100}", value):
                raise ValueError(f"{name}: ký tự không hợp lệ")
        for name in ("device_ip", "peer_ip"):
            value = ipaddress.ip_address(getattr(self, name))
            if not any(
                value in ipaddress.ip_network(net)
                for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "203.0.113.0/24")
            ):
                raise ValueError(f"{name}: chỉ dùng địa chỉ giả lập RFC1918/TEST-NET-3")
        start = datetime.fromisoformat(self.start_time)
        if start.tzinfo is None:
            raise ValueError("start_time phải có múi giờ")
        if self.mode not in ("file", "udp", "http"):
            raise ValueError("Đầu ra không hợp lệ")
        if not isinstance(self.api_url, str):
            raise ValueError("api_url phải là chuỗi")
        parts = urlsplit(self.api_url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.fragment
        ):
            raise ValueError("URL HTTP không hợp lệ; không chứa thông tin đăng nhập")
        if parts.port is not None and not 1 <= parts.port <= 65535:
            raise ValueError("Cổng HTTP không hợp lệ")
        if not any(
            p["id"] == self.platform and p["vendor"] == self.vendor and p["device"] == self.device for p in PLATFORMS
        ):
            raise ValueError("Tổ hợp hãng / thiết bị / nền tảng không được hỗ trợ")
        if not isinstance(self.model, str) or (
            self.model and not any(m["id"] == self.model for m in MODELS.get(self.platform, []))
        ):
            raise ValueError("Model không thuộc loại / nền tảng đã chọn")


def sequence(config, scenario):
    """Semantic events only; vendor message syntax comes exclusively from reviewed templates."""
    v = config.variant
    if scenario == "kb01":
        offsets = [0, 10, 20, 30, 40]
        if v == "below":
            offsets = offsets[:4]
        elif v in ("boundary", "outside"):
            offsets = [0, 15, 30, 45, 60 if v == "boundary" else 61]
        elif v == "storm":
            offsets = list(range(0, 40, 2))
        elif v in ("other_interface", "other_device"):
            offsets = [0, 5, 10, 15, 20, 25]
        return [
            {
                "event": "link_down" if i % 2 == 0 else "link_up",
                "offset": t,
                **({"interface": config.interface + "-2"} if v == "other_interface" and i % 2 else {}),
                **(
                    {
                        "hostname": config.hostname + "-2",
                        "device_ip": "10.10.1.12" if config.device_ip == "10.10.1.11" else "10.10.1.11",
                    }
                    if v == "other_device" and i % 2
                    else {}
                ),
            }
            for i, t in enumerate(offsets)
        ]
    if scenario in ("kb03", "kb05"):
        n = config.threshold + (-1 if v == "below" else 1 if v == "above" else 0)
        event = "bgp_down" if scenario == "kb05" else "firewall_deny"
        return [{"event": event, "offset": i * config.window / (2 * max(n, 1))} for i in range(n)]
    if scenario == "kb04":
        events = [{"event": "ip_conflict", "offset": 0, "vlan": 100, "mac": "0200.0000.0001"}]
        if v == "other_interface":
            events.append(
                {
                    "event": "ip_conflict",
                    "offset": 1,
                    "interface": config.interface + "-2",
                    "vlan": 200,
                    "mac": "0200.0000.0002",
                }
            )
        return events
    if scenario == "kb06":
        temperature = 79 if v == "below" else 80 if v == "boundary" else 85
        return [{"event": "temperature_high", "offset": 0, "temperature": temperature, "temperature_limit": 80}]
    return [{"event": SCENARIOS[scenario]["events"][0], "offset": 0}]


def prepare(config):
    """Validate availability and materialize bounded event specs before any output is opened."""
    if config.scenario not in ("random", "kb08", *SCENARIOS):
        raise ValueError("Trường hợp không hợp lệ")
    rng = random.Random(config.seed)
    specs = []
    offset = 0.0
    if config.scenario == "kb08":
        events = sorted(event for platform, event in TEMPLATES if platform == config.platform)
        if not events:
            raise ValueError("Chờ mẫu log: chưa thể sinh cho nền tảng này")
        return [
            {"event": rng.choice(events), "offset": i / config.rate, "scenario": "kb08"} for i in range(config.count)
        ]
    if config.scenario == "random":
        candidates = [s for s in SCENARIOS if ready(config.platform, s)]
        if not candidates:
            raise ValueError("Chờ mẫu log: chưa thể sinh cho nền tảng này")
        # Random mode uses standard complete sequences, never malformed/load scenarios.
        standard = RunConfig(**{**asdict(config), "variant": "standard"})
        groups = [(s, sequence(standard, s)) for s in candidates]
        reachable = [True] + [False] * config.count
        lengths = sorted({len(group) for _, group in groups})
        for n in range(1, config.count + 1):
            reachable[n] = any(length <= n and reachable[n - length] for length in lengths)
        if not reachable[config.count]:
            raise ValueError("Số lượng không ghép được thành các chuỗi đầy đủ; hãy đổi count hoặc chọn kịch bản")
        while len(specs) < config.count:
            remaining = config.count - len(specs)
            choices = [(s, seq) for s, seq in groups if len(seq) <= remaining and reachable[remaining - len(seq)]]
            scenario, group = rng.choice(choices)
            specs.extend({**e, "offset": offset + e["offset"], "scenario": scenario} for e in group)
            offset += group[-1]["offset"] + max(65, config.window + 1)
        return specs
    if config.variant not in SCENARIOS[config.scenario]["variants"]:
        raise ValueError("Biến thể không hợp lệ cho trường hợp đã chọn")
    if not ready(config.platform, config.scenario):
        raise ValueError("Chờ mẫu log hoặc contract: trường hợp này chưa được hỗ trợ")
    group = sequence(config, config.scenario)
    if len(group) * config.repeat > MAX_EVENTS:
        raise ValueError(f"Mỗi lần chạy tối đa {MAX_EVENTS} bản tin")
    for _ in range(config.repeat):
        specs.extend({**e, "offset": offset + e["offset"], "scenario": config.scenario} for e in group)
        offset += group[-1]["offset"] + max(65, config.window + 1)
    return specs


def render(config, spec, index):
    template = TEMPLATES[(config.platform, spec["event"])]
    context = {**asdict(config), **spec, "sequence": index + 1}
    context["timestamp"] = datetime.fromisoformat(config.start_time) + timedelta(seconds=spec["offset"])
    message = template.render(context)
    if not isinstance(message, str) or not message or "\n" in message or "\r" in message:
        raise ValueError("Mẫu phải sinh đúng một dòng log không rỗng")
    if len(message.encode("utf-8")) > 65507:
        raise ValueError("Bản tin vượt kích thước UDP tối đa")
    expected = {
        "line": index + 1,
        "platform": config.platform,
        "vendor": config.vendor,
        "device": config.device,
        "model": config.model or None,
        "scenario": spec["scenario"],
        "event": spec["event"],
        "offset_seconds": spec["offset"],
        "template_version": template.version,
        "expected_fields": template.expected(context),
    }
    return message, expected


def preview(config):
    specs = prepare(config)
    return {
        "planned": len(specs),
        "duration_seconds": specs[-1]["offset"],
        "lines": [
            {"raw": raw, **expected} for raw, expected in (render(config, spec, i) for i, spec in enumerate(specs[:20]))
        ],
    }


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def source_identity():
    """A source hash also identifies uncommitted work or images built without Git."""
    revision = os.getenv("QA_REVISION")
    source = hashlib.sha256()
    files = [*Path(__file__).parent.glob("*.py"), Path(__file__).parents[1] / "generator.py"]
    for path in sorted(files):
        source.update(path.name.encode("utf-8"))
        source.update(path.read_bytes())
    if not revision:
        try:
            result = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=Path(__file__).parents[2], capture_output=True, text=True, timeout=2
            )
            revision = result.stdout.strip() if result.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            revision = None
    return {"base_commit": revision, "source_sha256": source.hexdigest()}


def execute(config, output_dir: Path, stop=None, progress=None, run_id=None):
    specs = prepare(config)
    stop = stop or threading.Event()
    run_id = run_id or uuid4().hex
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("run_id không hợp lệ")
    folder = output_dir / run_id
    folder.mkdir(parents=True, exist_ok=False)
    stats = {
        **source_identity(),
        "run_id": run_id,
        "status": "running",
        "planned": len(specs),
        "generated": 0,
        "attempted": 0,
        "sent": 0,
        "errors": 0,
        "unknown_outcomes": 0,
        "last_error": None,
        "mode": config.mode,
        "config": asdict(config),
        "scenario_version": "N42-11-v2",
        "receiver_accepted": None,
        "persisted": None,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    start = time.perf_counter()
    digest = hashlib.sha256()
    output = None
    write_json(folder / "run.json", stats)
    try:
        output = Output(config)
        with (
            (folder / "generated.log").open("w", encoding="utf-8", newline="\n") as raw_file,
            (folder / "expected.jsonl").open("w", encoding="utf-8", newline="\n") as labels,
        ):
            for index, spec in enumerate(specs):
                # Files preserve event timestamps, but can be written quickly. Network uses real timing.
                due = index / config.rate if config.mode == "file" else max(spec["offset"], index / config.rate)
                if stop.wait(max(0, due - (time.perf_counter() - start))):
                    break
                message, expected = render(config, spec, index)
                raw_file.write(message + "\n")
                labels.write(json.dumps(expected, ensure_ascii=False) + "\n")
                digest.update((message + "\n").encode("utf-8"))
                stats["generated"] += 1
                stats["attempted"] += 1
                try:
                    output.send(message)
                    stats["sent"] += 1
                except HTTPOutcomeUnknown as exc:
                    stats["errors"] += 1
                    stats["unknown_outcomes"] += 1
                    stats["last_error"] = str(exc)
                except (OSError, RuntimeError) as exc:
                    stats["errors"] += 1
                    stats["last_error"] = str(exc)
                if index % 200 == 0:
                    raw_file.flush()
                    labels.flush()
                    if progress:
                        progress(dict(stats))
        stats["status"] = "stopped" if stop.is_set() else ("completed_with_errors" if stats["errors"] else "completed")
    except Exception as exc:
        stats["status"] = "failed"
        stats["last_error"] = str(exc)
    finally:
        if output:
            output.close()
        stats["elapsed_seconds"] = round(time.perf_counter() - start, 6)
        stats["actual_rate"] = round(stats["sent"] / max(stats["elapsed_seconds"], 1e-6), 2)
        stats["log_sha256"] = digest.hexdigest()
        write_json(folder / "run.json", stats)
        if progress:
            progress(dict(stats))
    return stats
