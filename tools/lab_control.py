"""Launch the local lab web UI with console credentials kept in process memory."""

import argparse
from getpass import getpass
import ipaddress
import os
from pathlib import Path
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def start_docker(values):
    """Pass secrets through the child environment, never command arguments or files."""
    environment = dict(os.environ)
    environment.update({"QA_CONTROL_" + key: value for key, value in values.items()})
    subprocess.run(
        ["docker", "compose", "-p", "n42-qa", "up", "-d", "--build", "--no-deps", "--force-recreate", "qa-generator"],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        check=True,
    )


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="N42 local Cisco lab controller (Python 3.12)")
    parser.add_argument("--console-host", default=os.getenv("QA_CONTROL_HOST"), help="IP PNETLab của phiên lab")
    parser.add_argument(
        "--console-port", default=30009, type=int, help="Cổng Telnet của node Cisco (mặc định: %(default)s)"
    )
    parser.add_argument("--username", default="cisco")
    parser.add_argument("--bgp-peer", help="IPv4 của peer thử nghiệm KB-05, ví dụ 10.10.0.2")
    parser.add_argument("--bgp-as", help="AS cục bộ của XRv cho peer thử nghiệm KB-05")
    parser.add_argument("--relay-host", help="IPv4 của relay HELLO cho REST và File")
    parser.add_argument("--relay-port", type=int, help="Cổng UDP relay HELLO, mặc định 5514")
    parser.add_argument("--syslog-tag", help="Dấu nhận diện riêng xuất hiện trong header syslog XRv")
    parser.add_argument("--rest-url", help="URL nội bộ BE1 cho POST /api/v1/events/ingest")
    parser.add_argument("--docker", action="store_true", help="Build và chạy service QA bằng Docker Compose")
    args = parser.parse_args()
    from tools.qa_generator.transport import shared_ipv4_address

    try:
        host = args.console_host or input("IP PNETLab cua phien lab: ").strip()
        address = ipaddress.ip_address(host)
    except (EOFError, ValueError):
        parser.error("Cần địa chỉ IP PNETLab hợp lệ qua --console-host hoặc QA_CONTROL_HOST")
    if not (address.is_private or shared_ipv4_address(address)):
        parser.error("Chỉ dùng địa chỉ console lab hoặc Tailscale")
    if not 1 <= args.console_port <= 65535:
        parser.error("Cổng phải từ 1 đến 65535")
    if not args.docker and sys.version_info[:2] != (3, 12):
        parser.error("Bản thử này cần Python 3.12 (telnetlib)")
    bgp = None
    if args.bgp_peer is not None or args.bgp_as is not None:
        from tools.qa_generator.control import bgp_target

        try:
            bgp = bgp_target(args.bgp_peer, args.bgp_as)
        except ValueError as exc:
            parser.error(str(exc))
    password = getpass("Mat khau console Cisco (an ky tu): ")
    if not password:
        parser.error("Cần mật khẩu console Cisco")
    values = {
        "HOST": str(address),
        "PORT": str(args.console_port),
        "USERNAME": args.username,
        "PASSWORD": password,
    }
    if bgp:
        values.update(BGP_PEER=bgp["peer"], BGP_AS=str(bgp["asn"]))
    values.update(
        (key.upper(), str(value))
        for key in ("relay_host", "relay_port", "syslog_tag", "rest_url")
        if (value := getattr(args, key)) is not None
    )
    if args.docker:
        try:
            start_docker(values)
        except (OSError, subprocess.CalledProcessError):
            print(
                "Khong khoi dong duoc Docker QA. Kiem tra Docker Engine, quyen truy cap va cong 8091.", file=sys.stderr
            )
            raise SystemExit(1) from None
        print("Docker QA: http://127.0.0.1:8091 — chon Kiem tra trang thai truoc.")
        return
    from tools.qa_generator.web import main as web_main

    for key, value in values.items():
        os.environ["QA_CONTROL_" + key] = value
    output = Path(__file__).resolve().parents[1] / "logs" / "generator"
    sys.argv = [sys.argv[0], "--host", "127.0.0.1", "--port", "8091", "--output-dir", str(output)]
    try:
        web_main()
    finally:
        for key in values:
            os.environ.pop("QA_CONTROL_" + key, None)


if __name__ == "__main__":
    main()
