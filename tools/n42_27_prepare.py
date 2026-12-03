"""Export N42-27 synthetic fixtures and blank execution records; no network IO."""

import argparse
import csv
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs/scenarios/N42-27/fixtures.json"


def prepare(output: Path, case_id: str | None = None) -> None:
    source_bytes = SOURCE.read_bytes()
    bundle = json.loads(source_bytes)
    cases = bundle["cases"]
    if case_id:
        cases = [case for case in cases if case["id"] == case_id]
        if not cases:
            raise ValueError(f"Unknown case: {case_id}")
    # Refuse reuse so a preparation command cannot erase execution evidence.
    output.mkdir(parents=True, exist_ok=False)
    manifest = {
        "fixture_version": bundle["version"],
        "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "assumptions": bundle["assumptions"],
        "execution_status": "NOT_RUN",
        "files": [],
    }
    fields = [
        "case_id",
        "layer",
        "status",
        "reason",
        "expected",
        "actual",
        "fixture_sha256",
        "event_ids",
        "incident_ids",
        "alert_ids",
        "evidence_paths",
        "rule_version",
        "parser_version",
        "commit",
        "environment",
        "executed_at",
        "reviewer",
        "tp",
        "fp",
        "fn",
    ]
    with (output / "execution.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for case in cases:
            payload = "".join(event["raw"] + "\n" for event in case["events"]).encode(
                "utf-8"
            )
            name = case["id"] + ".log"
            (output / name).write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            manifest["files"].append(
                {
                    "case_id": case["id"],
                    "path": name,
                    "sha256": digest,
                    "count": len(case["events"]),
                    "ordered_fixture_ids": [event["id"] for event in case["events"]],
                }
            )
            for layer in ("parser", "correlation"):
                writer.writerow(
                    {
                        "case_id": case["id"],
                        "layer": layer,
                        "status": "NOT_RUN",
                        "reason": "Chưa chạy; cần xác nhận contract và dependency "
                        + case["dependencies"],
                        "expected": case["expected_" + layer],
                        "fixture_sha256": digest,
                    }
                )
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Prepared {len(cases)} cases in {output}; system tests NOT_RUN.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="New output directory"
    )
    parser.add_argument("--case", help="Export one case ID; default: all cases")
    args = parser.parse_args()
    try:
        prepare(args.output, args.case)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Preparation failed: {exc}\n")


if __name__ == "__main__":
    main()
