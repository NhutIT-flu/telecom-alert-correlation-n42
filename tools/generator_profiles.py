"""Compatibility entry point for the profile-based generator options."""

import argparse
import json
from pathlib import Path
import signal
import sys
import threading

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.qa_generator.engine import RunConfig, catalog, execute, prepare  # noqa: E402


def cli_catalog():
    data = catalog()
    data["baseline_vendors"] = ["cisco", "huawei", "mixed"]
    xr = next(profile for profile in data["platforms"] if profile["id"] == "ios-xr")
    xr["ready"] = True
    for scenario in xr["scenarios"]:
        if scenario["id"] == "kb01":
            scenario.update(variants=["standard", "below", "boundary", "outside"], ready=True, status="ready")
        elif scenario["id"] == "kb05":
            scenario.update(
                events=["bgp_down", "bgp_up"],
                variants=["standard", "below", "above", "boundary"],
                ready=True,
                status="ready",
                note="CLI tạo Down/Up quanh ngưỡng 30 giây để kiểm thử rule.",
            )
        elif scenario["id"] == "kb08":
            scenario.update(ready=True, status="ready")
    return data


def main(argv=None):
    # Windows redirected terminals can default to cp1252; help and errors are Vietnamese.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="N42 QA — sinh log giả lập (UDP / REST / file)")
    parser.add_argument("--catalog", action="store_true", help="Xem nền tảng và tình huống đã sẵn sàng")
    parser.add_argument("--vendor", choices=["cisco", "juniper", "huawei"], default="cisco")
    parser.add_argument("--device", choices=["router", "switch", "firewall"], default="router")
    parser.add_argument("--platform", default="ios-xr")
    parser.add_argument("--model", default="", help="Model trong danh mục của nền tảng; để trống nếu chưa xác định")
    parser.add_argument("--scenario", default="random")
    parser.add_argument("--variant", default="standard")
    parser.add_argument("--count", type=int, default=100, help="Số bản tin cho ngẫu nhiên / phát tải")
    parser.add_argument("--repeat", type=int, default=1, help="Số lần lặp trọn kịch bản đặc biệt")
    parser.add_argument("--threshold", type=int, default=3, help="Ngưỡng cấu hình thử KB-03/05; chưa là acceptance")
    parser.add_argument("--window", type=float, default=300, help="Cửa sổ cấu hình thử KB-03/05 (giây)")
    parser.add_argument("--rate", type=float, default=500)
    parser.add_argument("--seed", default="N42-11-v1")
    parser.add_argument("--hostname", default="lab-device-01")
    parser.add_argument("--device-ip", default="10.10.1.10")
    parser.add_argument("--interface", default="lab-port-01")
    parser.add_argument("--peer-ip", default="10.10.0.2")
    parser.add_argument("--start-time", default="2026-11-16T00:00:00+00:00")
    parser.add_argument("--mode", choices=["file", "udp", "http", "api", "rest"], default="file")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5514)
    parser.add_argument("--api-url", default="http://127.0.0.1:8080/api/v1/events/ingest")
    parser.add_argument("--output-dir", default="logs/generator")
    args = vars(parser.parse_args(argv))
    if args.pop("catalog"):
        print(json.dumps(catalog(), ensure_ascii=False, indent=2))
        return 0
    output = args.pop("output_dir")
    stop = threading.Event()
    previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        config = RunConfig(**args)
        prepare(config)
        result = execute(config, Path(output), stop)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 130 if result["status"] == "stopped" else (0 if result["status"] == "completed" else 1)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        signal.signal(signal.SIGINT, previous)


if __name__ == "__main__":
    sys.exit(main())
