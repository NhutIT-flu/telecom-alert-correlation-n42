"""Send N42-12 fixtures to the real UDP receiver on an isolated loopback port."""

import argparse
import asyncio
import json
import platform
import socket
import subprocess
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path

from app.receiver.server import SyslogReceiverServer
from tools.n42_12_replay import FIXTURE, ROOT, load_fixture, parser_observation, syslog_inputs


def evaluate_receiver_metrics(case_id: str, expected_count: int, queue_empty: bool, metrics) -> dict:
    """Kiểm tra chặt điều kiện PASS/FAIL của UDP receiver (tách riêng lỗi socket và lỗi xử lý datagram)."""
    rejected_datagrams = (
        metrics.udp_queue_full_drops
        + metrics.udp_handoff_drops
        + metrics.udp_dropped_empty
        + metrics.udp_rejected_unregistered_ip
        + metrics.udp_rejected_disabled_device
    )
    if (
        metrics.udp_received_total != expected_count
        or metrics.udp_enqueued_total != expected_count
        or not queue_empty
        or metrics.udp_truncated_total
        or rejected_datagrams
        or metrics.udp_errors
        or metrics.udp_socket_errors
    ):
        raise RuntimeError(
            f"{case_id}: receiver check failed "
            f"(received={metrics.udp_received_total}, enqueued={metrics.udp_enqueued_total}, "
            f"expected={expected_count}, queue_empty={queue_empty}, "
            f"truncated={metrics.udp_truncated_total}, rejected_datagrams={rejected_datagrams}, "
            f"datagram_errors={metrics.udp_errors}, socket_errors={metrics.udp_socket_errors})"
        )
    return {
        "status": "PASS",
        "sent_datagrams": expected_count,
        "received_datagrams": metrics.udp_received_total,
        "dequeued_raw_events": expected_count,
        "queue_full_drops": metrics.udp_queue_full_drops,
        "handoff_drops": metrics.udp_handoff_drops,
        "empty_drops": metrics.udp_dropped_empty,
        "rejected_unregistered_ip": metrics.udp_rejected_unregistered_ip,
        "rejected_disabled_device": metrics.udp_rejected_disabled_device,
        "truncated_datagrams": metrics.udp_truncated_total,
        "rejected_datagrams": rejected_datagrams,
        "receiver_errors": metrics.udp_errors,
        "datagram_errors": metrics.udp_errors,
        "socket_errors": metrics.udp_socket_errors,
    }


async def check_case(case_id, case):
    receiver = SyslogReceiverServer(host="127.0.0.1", port=0)
    await receiver.start()
    endpoint = ("127.0.0.1", receiver.bound_port)
    rows = []
    try:
        with ExitStack() as stack:
            senders = {}
            for line, (fixture_ip, raw) in enumerate(syslog_inputs(case), start=1):
                if fixture_ip not in senders:
                    sender = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                    sender.bind((f"127.0.0.{len(senders) + 2}", 0))
                    senders[fixture_ip] = sender
                sender = senders[fixture_ip]
                source_ip = sender.getsockname()[0]
                payload = raw.encode("utf-8")
                sent_bytes = sender.sendto(payload, endpoint)
                try:
                    received = await asyncio.wait_for(receiver.queue.get(), timeout=2)
                except TimeoutError as exc:
                    raise RuntimeError(f"{case_id} line {line}: receiver did not queue the datagram") from exc
                if (
                    sent_bytes != len(payload)
                    or received.payload != payload
                    or received.source_ip != source_ip
                    or received.channel != "udp"
                ):
                    raise RuntimeError(f"{case_id} line {line}: UDP receipt did not match sent payload or source")
                actual = parser_observation(
                    case["parser"], received.payload.decode("utf-8"), received.source_ip, received.received_at
                )
                rows.append(
                    {
                        "line": line,
                        "sent": {
                            "fixture_source_ip": fixture_ip,
                            "socket_source_ip": source_ip,
                            "raw": raw,
                            "bytes": sent_bytes,
                        },
                        "receiver": {
                            "source_ip": received.source_ip,
                            "received_at": received.received_at.isoformat(),
                            "channel": received.channel,
                            "payload_sha256": sha256(received.payload).hexdigest(),
                            "raw_exact_match": received.payload == payload,
                        },
                        "parser_actual": actual,
                    }
                )
        receiver_summary = evaluate_receiver_metrics(case_id, len(rows), receiver.queue.empty(), receiver.metrics)
        receiver_summary["exact_raw_matches"] = sum(row["receiver"]["raw_exact_match"] for row in rows)
        return {
            "case": case_id,
            "scope": case.get("scope", "current"),
            "endpoint": f"{endpoint[0]}:{endpoint[1]}",
            "receiver": receiver_summary,
            "parser": {
                "parsed": sum(row["parser_actual"]["parse_status"] == "parsed" for row in rows),
                "fallback": sum(row["parser_actual"]["parse_status"] == "fallback" for row in rows),
            },
            "incident": {"status": "NOT RUN"},
            "parser_expected": case.get("parser_expected"),
            "incident_expected": case.get("incident_expected"),
            "rows": rows,
        }
    finally:
        await receiver.stop()


async def run_checks():
    fixture = load_fixture()
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    evidence = []
    for case_id, case in fixture["cases"].items():
        result = await check_case(case_id, case)
        result.update(
            fixture_version=fixture["version"],
            fixture_seed=fixture["seed"],
            fixture_sha256=sha256(FIXTURE.read_bytes()).hexdigest(),
            base_commit=revision,
            environment={"python": platform.python_version(), "os": platform.system()},
        )
        evidence.append(result)
    return "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in evidence)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True, help="Write the JSONL evidence to this path")
    args = parser.parse_args()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_bytes(asyncio.run(run_checks()).encode("utf-8"))


if __name__ == "__main__":
    main()
