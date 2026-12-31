"""CI metadata and bounded API smoke check; no database readiness claim."""

import argparse
from datetime import datetime, timezone
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]


def check_results(results):
    """Fail closed for missing, skipped, cancelled or failed prerequisite jobs."""
    expected = {"quality", "security", "tests", "smoke", "rule-db"}
    if not isinstance(results, dict) or set(results) != expected:
        raise RuntimeError("Missing or unexpected CI job results")
    lines = []
    failed = False
    for name in sorted(expected):
        info = results[name]
        result = info.get("result") if isinstance(info, dict) else None
        lines.append(f"{name}: {result}")
        if result != "success":
            failed = True
    summary = "\n".join(lines) + "\n"
    print(summary, end="")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as output:
            output.write(summary)
    if failed:
        raise RuntimeError("All prerequisite jobs must succeed")


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def record_metadata(reports):
    reports.mkdir(parents=True, exist_ok=True)
    # Preserve empty values, such as GIT_CONFIG_VALUE_n, even when Windows'
    # inherited native environment differs after a temporary environment patch.
    # This is passed to Git only; arbitrary environment values are never exported.
    git_environment = os.environ.copy()
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, env=git_environment, capture_output=True, text=True, timeout=10
    )
    worktree = subprocess.run(
        ["git", "status", "--porcelain"], cwd=ROOT, env=git_environment, capture_output=True, text=True, timeout=10
    )
    write_json(
        reports / "environment.json",
        {
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "checkout_sha": revision.stdout.strip() if revision.returncode == 0 else "unknown",
            "worktree_dirty": bool(worktree.stdout.strip()) if worktree.returncode == 0 else None,
            "github_sha": os.environ.get("GITHUB_SHA"),
            "run_id": os.environ.get("GITHUB_RUN_ID"),
            "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
            "job": os.environ.get("GITHUB_JOB"),
            "jenkins_job": os.environ.get("JOB_NAME"),
            "jenkins_build": os.environ.get("BUILD_NUMBER"),
            "jenkins_git_commit": os.environ.get("GIT_COMMIT"),
            "jenkins_branch": os.environ.get("CI_BRANCH"),
            "jenkins_build_url": os.environ.get("BUILD_URL"),
            "sonar_project": os.environ.get("CI_SONAR_PROJECT"),
            "python": sys.version,
            "platform": platform.platform(),
            "packages": {
                dist.metadata["Name"]: dist.version for dist in metadata.distributions() if dist.metadata["Name"]
            },
        },
    )


def check_health(reports, app="app.main:app", timeout=30):
    """Start on an ephemeral loopback port, validate JSON, always reap the child."""
    reports.mkdir(parents=True, exist_ok=True)
    log_path = reports / "uvicorn.log"
    # A failed rerun must not leave a success artifact from an earlier local run.
    (reports / "health-check.json").unlink(missing_ok=True)
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-X",
                "utf8",
                "-m",
                "uvicorn",
                app,
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--no-use-colors",
            ],
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(
                        f"API exited before health verification (exit {process.returncode}); see {log_path}"
                    )
                # Read the actual port from this child's startup log, never probe another service on port 8000.
                match = re.search(r"Uvicorn running on http://127\.0\.0\.1:(\d+)", log_path.read_text(encoding="utf-8"))
                if match:
                    try:
                        remaining = max(0.01, min(1, deadline - time.monotonic()))
                        with urlopen(f"http://127.0.0.1:{match[1]}/api/health", timeout=remaining) as response:
                            body = json.loads(response.read(65536))
                        expected = {"status": "UP", "service": "n42-api", "version": "0.1.0"}
                        if body != expected:
                            raise RuntimeError(f"Unexpected health response: {body!r}")
                        write_json(reports / "health-check.json", body)
                        return body
                    except (URLError, TimeoutError):
                        pass
                time.sleep(0.1)
            raise RuntimeError(f"Health verification timed out after {timeout}s; see {log_path}")
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def _md_escape_text(value):
    """Collapse newlines/tabs and escape Markdown table/inline metacharacters."""
    single_line = re.sub(r"[\r\n\t]+", " ", str(value)).strip()
    return single_line.replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`")


def _md_code_span(value, fallback="(empty)"):
    """Render arbitrary text as a single-line inline code span safe inside GFM tables."""
    single_line = re.sub(r"[\r\n\t]+", " ", str(value)).strip().replace("|", "\\|")
    if not single_line:
        single_line = fallback
    runs = re.findall(r"`+", single_line)
    fence = "`" * (max((len(r) for r in runs), default=0) + 1)
    if single_line.startswith("`") or single_line.endswith("`") or single_line.startswith(" "):
        return f"{fence} {single_line} {fence}"
    return f"{fence}{single_line}{fence}"


def _resolve_commit_sha():
    github_sha = os.environ.get("GITHUB_SHA")
    if github_sha:
        return github_sha
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, env=os.environ.copy(), capture_output=True, text=True, timeout=10
    )
    return revision.stdout.strip() if revision.returncode == 0 else "unknown"


def _summarize_junit_file(junit_path):
    path = Path(junit_path)
    if not path.is_file():
        raise RuntimeError(f"JUnit XML report not found: {path}")
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise RuntimeError(f"Invalid JUnit XML report {path}: {exc}") from exc

    cases = list(root.findall(".//testcase"))
    if not cases:
        raise RuntimeError(f"JUnit XML report contains no test cases: {path}")

    passed = 0
    failed = 0
    errors = 0
    skipped = 0
    xfail = 0
    skipped_cases = []
    xfail_cases = []
    failed_cases = []
    error_cases = []

    for case in cases:
        classname = case.attrib.get("classname", "")
        name = case.attrib.get("name", "")
        case_errors = case.findall("error")
        case_failures = case.findall("failure")
        case_skips = case.findall("skipped")

        for error in case_errors:
            errors += 1
            error_cases.append(
                {
                    "classname": classname,
                    "name": name,
                    "message": (error.attrib.get("message") or (error.text or "")).strip(),
                }
            )
        for failure in case_failures:
            failed += 1
            failed_cases.append(
                {
                    "classname": classname,
                    "name": name,
                    "message": (failure.attrib.get("message") or (failure.text or "")).strip(),
                }
            )
        for skip in case_skips:
            reason = (skip.attrib.get("message") or (skip.text or "")).strip() or "unspecified"
            skip_type = (skip.attrib.get("type") or "").strip()
            entry = {"classname": classname, "name": name, "reason": reason}
            if skip_type == "pytest.xfail":
                xfail += 1
                xfail_cases.append(entry)
            else:
                skipped += 1
                skipped_cases.append(entry)

        if not case_errors and not case_failures and not case_skips:
            passed += 1

    return {
        "file": str(path),
        "testcases": len(cases),
        "total": passed + failed + errors + skipped + xfail,
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
        "xfail": xfail,
        "skipped_cases": skipped_cases,
        "xfail_cases": xfail_cases,
        "failed_cases": failed_cases,
        "error_cases": error_cases,
    }


def _emit_summary_markdown(markdown):
    print(markdown, end="")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as output:
            output.write(markdown)


def summarize_junit(reports, group, junit_paths, forbid_skipped=False, pytest_exit=None):
    """Aggregate JUnit XML reports with commit SHA, test group and explicit skipped cases."""
    if not junit_paths:
        raise RuntimeError("At least one --junit path is required")
    reports.mkdir(parents=True, exist_ok=True)
    commit_sha = _resolve_commit_sha()
    safe_group = re.sub(r"[^a-zA-Z0-9_.-]+", "-", group).strip("-") or "tests"
    group_md = _md_code_span(group)
    sha_short_md = _md_code_span(commit_sha[:12])
    sha_full_md = _md_code_span(commit_sha)

    try:
        suites = [_summarize_junit_file(path) for path in junit_paths]
    except RuntimeError as exc:
        if pytest_exit is not None and pytest_exit != 0:
            error_payload = {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "status": "pytest_error_without_junit",
                "group": group,
                "commit_sha": commit_sha,
                "github_sha": os.environ.get("GITHUB_SHA"),
                "run_id": os.environ.get("GITHUB_RUN_ID"),
                "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
                "job": os.environ.get("GITHUB_JOB"),
                "pytest_exit": pytest_exit,
                "error": str(exc),
                "totals": {
                    "testcases": 0,
                    "total": 0,
                    "passed": 0,
                    "failed": 0,
                    "errors": 0,
                    "skipped": 0,
                    "xfail": 0,
                },
                "suites": [],
                "skipped_cases": [],
                "xfail_cases": [],
                "failed_cases": [],
                "error_cases": [],
            }
            write_json(reports / f"{safe_group}-summary.json", error_payload)
            markdown = "\n".join(
                [
                    f"### CI Test Summary: {group_md} ({sha_short_md})",
                    "",
                    f"- **Status:** pytest exited with code `{pytest_exit}` before producing a valid JUnit XML report.",
                    f"- **Commit SHA:** {sha_full_md}",
                    f"- **Detail:** {_md_escape_text(str(exc))}",
                    "",
                ]
            )
            _emit_summary_markdown(markdown)
            raise RuntimeError(f"Pytest exited with code {pytest_exit} before producing JUnit XML: {exc}") from exc
        raise

    totals = {
        "testcases": sum(s["testcases"] for s in suites),
        "total": sum(s["total"] for s in suites),
        "passed": sum(s["passed"] for s in suites),
        "failed": sum(s["failed"] for s in suites),
        "errors": sum(s["errors"] for s in suites),
        "skipped": sum(s["skipped"] for s in suites),
        "xfail": sum(s["xfail"] for s in suites),
    }
    skipped_cases = [item for s in suites for item in s["skipped_cases"]]
    xfail_cases = [item for s in suites for item in s["xfail_cases"]]
    failed_cases = [item for s in suites for item in s["failed_cases"]]
    error_cases = [item for s in suites for item in s["error_cases"]]

    payload = {
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "status": "completed",
        "group": group,
        "commit_sha": commit_sha,
        "github_sha": os.environ.get("GITHUB_SHA"),
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "job": os.environ.get("GITHUB_JOB"),
        "pytest_exit": pytest_exit,
        "totals": totals,
        "suites": [
            {k: s[k] for k in ("file", "testcases", "total", "passed", "failed", "errors", "skipped", "xfail")}
            for s in suites
        ],
        "skipped_cases": skipped_cases,
        "xfail_cases": xfail_cases,
        "failed_cases": failed_cases,
        "error_cases": error_cases,
    }
    write_json(reports / f"{safe_group}-summary.json", payload)

    lines = [
        f"### CI Test Summary: {group_md} ({sha_short_md})",
        "",
        "| Group | Commit SHA | Total | Passed | Failed | Errors | Skipped | XFail |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        (
            f"| {group_md} | {sha_full_md} | {totals['total']} | {totals['passed']} "
            f"| {totals['failed']} | {totals['errors']} | {totals['skipped']} | {totals['xfail']} |"
        ),
        "",
    ]
    if skipped_cases:
        lines.append("**Skipped cases:**")
        for item in skipped_cases:
            if item["classname"] and item["name"]:
                label = f"{item['classname']}::{item['name']}"
            else:
                label = item["classname"] or item["name"] or "(unnamed)"
            lines.append(f"- {_md_code_span(label)} — {_md_escape_text(item['reason'])}")
        lines.append("")
    if xfail_cases:
        lines.append("**Expected failures (xfail):**")
        for item in xfail_cases:
            if item["classname"] and item["name"]:
                label = f"{item['classname']}::{item['name']}"
            else:
                label = item["classname"] or item["name"] or "(unnamed)"
            lines.append(f"- {_md_code_span(label)} — {_md_escape_text(item['reason'])}")
        lines.append("")
    _emit_summary_markdown("\n".join(lines))

    if totals["failed"] > 0 or totals["errors"] > 0:
        raise RuntimeError(f"Test group '{group}' has {totals['failed']} failed and {totals['errors']} errored cases")
    if forbid_skipped and totals["skipped"] > 0:
        raise RuntimeError(f"Test group '{group}' must not skip tests ({totals['skipped']} skipped)")
    if pytest_exit is not None and pytest_exit != 0:
        raise RuntimeError(f"Test group '{group}' pytest exited with code {pytest_exit}")
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["metadata", "health", "gate", "summarize"])
    parser.add_argument("--reports", type=Path, default=Path("reports"))
    parser.add_argument("--group", default="tests")
    parser.add_argument("--junit", action="append", default=[])
    parser.add_argument("--forbid-skipped", action="store_true")
    parser.add_argument("--pytest-exit", type=int, default=None)
    args = parser.parse_args()
    try:
        if args.command == "metadata":
            record_metadata(args.reports)
        elif args.command == "gate":
            check_results(json.loads(os.environ.get("CI_JOB_RESULTS", "{}")))
        elif args.command == "summarize":
            summarize_junit(
                args.reports,
                args.group,
                args.junit,
                forbid_skipped=args.forbid_skipped,
                pytest_exit=args.pytest_exit,
            )
        else:
            check_health(args.reports)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"CI check failed: {exc}", file=sys.stderr)
        if args.command == "summarize" and args.pytest_exit is not None and args.pytest_exit != 0:
            return args.pytest_exit
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
