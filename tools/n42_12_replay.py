"""Export synthetic KB-01/02 logs and record observations from the local parsers."""

import argparse
import json
import platform
import subprocess
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from app.services.cisco_parser import parse_cisco_syslog
from app.services.parser import MONTH_MAP, parse_syslog_rfc3164

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "n42_12" / "replay_cases.json"
SOURCE_TZ = timezone(timedelta(hours=7))
BASE_TIME = datetime(2026, 11, 6, 15, 1, tzinfo=SOURCE_TZ)
RECEIVED_AT = BASE_TIME + timedelta(minutes=2)


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def syslog_inputs(case):
    if case["parser"] == "rfc3164":
        yield case["source_ip"], case["raw"]
        return

    for seconds, state, *group in sorted(case["observations"], key=lambda row: row[0]):
        device = group[0] if group else 1
        port = group[1] if len(group) > 1 else 0
        event_time = BASE_TIME + timedelta(seconds=seconds)
        month = tuple(MONTH_MAP)[event_time.month - 1]
        timestamp = f"{month} {event_time.day:02} {event_time:%H:%M:%S}.000 +07"
        raw = (
            f"RP/0/RSP0/CPU0:{timestamp}: ifmgr[193]: %PKT_INFRA-LINK-3-UPDOWN : "
            f"Interface GigabitEthernet0/0/0/{port}, changed state to {state.title()}"
        )
        yield f"10.10.1.{device}", raw


def parser_observation(parser, raw, source_ip, received_at):
    parse = parse_cisco_syslog if parser == "cisco" else parse_syslog_rfc3164
    event = parse(raw, source_ip, received_at=received_at, source_timezone=SOURCE_TZ)
    actual = {
        "parse_status": event.parse_status,
        "parse_error": event.parse_error,
        "event_id": str(event.id),
        "timestamp": event.event_timestamp.isoformat(),
        "timestamp_inferred": event.timestamp_inferred,
        "raw": event.raw_payload,
        "raw_preserved": event.raw_payload == raw,
        "source_ip": event.source_ip,
        "hostname": event.hostname,
        "vendor": event.vendor,
        "mnemonic": event.mnemonic,
        "message": event.message,
        "syslog_severity": event.severity,
    }
    if parser == "cisco":
        actual.update(interface=event.interface, state=event.state)
    return actual


def parse_rows(case):
    rows = []
    for line, (source_ip, raw) in enumerate(syslog_inputs(case), start=1):
        actual = parser_observation(case["parser"], raw, source_ip, RECEIVED_AT)
        rows.append({"line": line, "sent": {"source_ip": source_ip, "raw": raw}, "parser_actual": actual})
    return rows


def syslog_bytes(rows):
    return "".join(f"{row['sent']['raw']}\n" for row in rows).encode("utf-8")


def replay_signature(rows):
    observations = [
        {
            "input": row["sent"],
            "actual": {name: value for name, value in row["parser_actual"].items() if name != "event_id"},
        }
        for row in rows
    ]
    canonical = json.dumps(observations, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return {
        "syslog_sha256": sha256(syslog_bytes(rows)).hexdigest(),
        "ordered_input_and_parser_sha256": sha256(canonical).hexdigest(),
    }


def main():
    fixture = load_fixture()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=fixture["cases"])
    parser.add_argument("--syslog-file", type=Path, help="Write the selected case as UTF-8 syslog")
    parser.add_argument("--report", type=Path, help="Write JSON evidence to this file instead of stdout")
    parser.add_argument("--verify-replay", action="store_true", help="Run the selected case twice and compare outputs")
    args = parser.parse_args()
    if args.syslog_file and args.report and args.syslog_file.resolve() == args.report.resolve():
        parser.error("--syslog-file and --report must point to different files")

    case = fixture["cases"][args.case]
    rows = parse_rows(case)
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    report = {
        "case": args.case,
        "scope": case.get("scope", "current"),
        "fixture_version": fixture["version"],
        "fixture_seed": fixture["seed"],
        "fixture_sha256": sha256(FIXTURE.read_bytes()).hexdigest(),
        "base_commit": revision,
        "environment": {"python": platform.python_version(), "os": platform.system()},
        "mode": "local_parser",
        "source_timezone": "+07:00",
        "parser_received_at": RECEIVED_AT.isoformat(),
        "counts": {
            "parser_inputs": len(rows),
            "parsed": sum(row["parser_actual"]["parse_status"] == "parsed" for row in rows),
        },
        "receiver": {"status": "NOT RUN", "received_count": None, "evidence": None},
        "incident": {"status": "NOT RUN", "incident_ids": None, "evidence_event_ids": None},
        "expected_transitions_at_last_event": case.get("expected_transitions_at_last_event"),
        "parser_expected": case.get("parser_expected"),
        "incident_expected": case.get("incident_expected"),
        "rows": rows,
    }
    if args.verify_replay:
        second_rows = parse_rows(case)
        first_signature = replay_signature(rows)
        second_signature = replay_signature(second_rows)
        report["replay_check"] = {
            "status": "PASS" if first_signature == second_signature else "FAIL",
            "first_run": first_signature,
            "second_run": second_signature,
            "second_run_event_ids": [row["parser_actual"]["event_id"] for row in second_rows],
        }
    if args.syslog_file:
        args.syslog_file.write_bytes(syslog_bytes(rows))
    output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.report:
        args.report.write_text(output, encoding="utf-8")
    else:
        print(output, end="")
    if args.verify_replay and report["replay_check"]["status"] == "FAIL":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
