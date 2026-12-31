"""Health smoke failures must fail CI and never leave a child API running."""

from pathlib import Path
from contextlib import redirect_stdout
import io
import json
import itertools
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tools.ci_checks import ROOT, check_health, check_results, record_metadata, summarize_junit
import sys


class CISmokeTests(unittest.TestCase):
    def test_metadata_preserves_empty_environment_values_for_git_children(self):
        # Windows patch.dict can leave Python's mapping and the native inherited
        # environment different for empty values (including GIT_CONFIG_VALUE_n).
        run_command = subprocess.run

        def git(args, **kwargs):
            if args[0] != "git":
                return run_command(args, **kwargs)
            environment = kwargs.get("env")
            self.assertIsNotNone(environment)
            self.assertIn("N42_TEST_EMPTY_ENV", environment)
            self.assertEqual(environment["N42_TEST_EMPTY_ENV"], "")
            output = "a" * 40 if args[1] == "rev-parse" else ""
            return subprocess.CompletedProcess(args, 0, output, "")

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict("os.environ", {"N42_TEST_EMPTY_ENV": ""}),
            patch("tools.ci_checks.subprocess.run", side_effect=git),
            # Linux platform.platform() may call uname via subprocess. Force an
            # actual non-Git probe on every OS so cached platform data cannot
            # conceal an overly broad Git mock again.
            patch(
                "tools.ci_checks.platform.platform",
                side_effect=lambda: subprocess.check_output(
                    [sys.executable, "-c", "print('test-platform')"], text=True
                ).strip(),
            ),
        ):
            record_metadata(Path(directory))
            data = json.loads((Path(directory) / "environment.json").read_text(encoding="utf-8"))
            self.assertEqual(data["platform"], "test-platform")

    def test_metadata_records_revision_and_build_without_arbitrary_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            with patch.dict(
                "os.environ", {"BUILD_URL": "http://jenkins/job/review/1/", "SECRET_PROBE": "not-exported"}
            ):
                record_metadata(reports)
            data = json.loads((reports / "environment.json").read_text(encoding="utf-8"))
            self.assertRegex(data["checkout_sha"], r"^[0-9a-f]{40}$")
            self.assertEqual(data["jenkins_build_url"], "http://jenkins/job/review/1/")
            self.assertNotIn("not-exported", json.dumps(data))

    def test_aggregate_gate_requires_every_job_to_succeed(self):
        names = ("quality", "security", "tests", "smoke", "rule-db")
        for statuses in itertools.product(("success", "failure", "skipped", "cancelled", None), repeat=len(names)):
            results = {name: {"result": status} for name, status in zip(names, statuses)}
            with (
                self.subTest(statuses=statuses),
                redirect_stdout(io.StringIO()),
                patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": ""}),
            ):
                if all(status == "success" for status in statuses):
                    check_results(results)
                else:
                    with self.assertRaises(RuntimeError):
                        check_results(results)
        with self.assertRaisesRegex(RuntimeError, "Missing"):
            check_results({})

    def test_scanner_process_fails_for_synthetic_finding(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "fixture.py"
            fixture.write_text("pass" + "word = 'synthetic-ci-probe'\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-X", "utf8", str(ROOT / "tools/check_sensitive.py"), directory],
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 1)
            fixture.write_text("value = 1\n", encoding="utf-8")
            clean = subprocess.run(
                [sys.executable, "-X", "utf8", str(ROOT / "tools/check_sensitive.py"), directory],
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(clean.returncode, 0)

    def test_pytest_process_fails_for_a_failing_test(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "test_ci_probe.py"
            fixture.write_text("def test_probe():\n    assert False\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-m", "pytest", "-q", "-p", "no:cacheprovider", str(fixture)],
                cwd=directory,
                capture_output=True,
                timeout=20,
            )
        self.assertEqual(result.returncode, 1)

    def test_startup_failure_is_not_reported_as_healthy(self):
        process = MagicMock()
        process.poll.return_value = 1
        process.returncode = 1
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("tools.ci_checks.subprocess.Popen", return_value=process),
        ):
            reports = Path(directory)
            (reports / "health-check.json").write_text('{"status":"UP"}', encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "exited before"):
                check_health(reports)
            self.assertFalse((reports / "health-check.json").exists())
        process.wait.assert_called_once()

    def test_timeout_terminates_then_kills_unresponsive_child(self):
        process = MagicMock()
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("uvicorn", 5), 0]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("tools.ci_checks.subprocess.Popen", return_value=process),
        ):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                check_health(Path(directory), timeout=0)
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_count, 2)

    def test_wrong_health_payload_fails_and_cleans_up(self):
        process = MagicMock()
        process.poll.return_value = None
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"status":"DOWN"}'
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("tools.ci_checks.subprocess.Popen", return_value=process),
                patch("tools.ci_checks.Path.read_text", return_value="Uvicorn running on http://127.0.0.1:32123"),
                patch("tools.ci_checks.urlopen", return_value=response),
            ):
                with self.assertRaisesRegex(RuntimeError, "Unexpected health"):
                    check_health(Path(directory))
        process.terminate.assert_called_once()
        process.wait.assert_called_once()

    def test_summarize_junit_records_sha_group_and_skipped_reasons(self):
        xml_body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<testsuite name="pytest" tests="3" errors="0" failures="0" skipped="1">'
            '<testcase classname="tests.test_a" name="test_ok"/>'
            '<testcase classname="tests.test_a" name="test_ok_2"/>'
            '<testcase classname="tests.test_b" name="test_lab_only">'
            '<skipped message="Requires N42_35_WRITER_DSN"/>'
            "</testcase>"
            "</testsuite>"
        )
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory) / "reports"
            junit = Path(directory) / "junit.xml"
            summary_md = Path(directory) / "step-summary.md"
            junit.write_text(xml_body, encoding="utf-8")
            with (
                redirect_stdout(io.StringIO()),
                patch.dict(
                    "os.environ",
                    {
                        "GITHUB_SHA": "0123456789abcdef0123456789abcdef01234567",
                        "GITHUB_STEP_SUMMARY": str(summary_md),
                    },
                ),
            ):
                payload = summarize_junit(reports, "unit-tests", [junit])
            self.assertEqual(payload["commit_sha"], "0123456789abcdef0123456789abcdef01234567")
            self.assertEqual(
                payload["totals"],
                {"testcases": 3, "total": 3, "passed": 2, "failed": 0, "errors": 0, "skipped": 1, "xfail": 0},
            )
            self.assertEqual(
                payload["skipped_cases"],
                [{"classname": "tests.test_b", "name": "test_lab_only", "reason": "Requires N42_35_WRITER_DSN"}],
            )
            saved = json.loads((reports / "unit-tests-summary.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["group"], "unit-tests")
            self.assertIn("Requires N42_35_WRITER_DSN", summary_md.read_text(encoding="utf-8"))

    def test_summarize_junit_counts_subtest_failures_and_combined_failure_error(self):
        xml_body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<testsuite name="pytest" tests="3" errors="1" failures="4" skipped="0">'
            '<testcase classname="tests.test_sub" name="test_subtests">'
            '<failure message="subtest 1 failed"/>'
            '<failure message="subtest 2 failed"/>'
            '<failure message="subtest 3 failed"/>'
            "</testcase>"
            '<testcase classname="tests.test_combo" name="test_body_and_teardown">'
            '<failure message="body assertion failed"/>'
            '<error message="teardown error"/>'
            "</testcase>"
            '<testcase classname="tests.test_ok" name="test_clean"/>'
            "</testsuite>"
        )
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory) / "reports"
            junit = Path(directory) / "combo.xml"
            junit.write_text(xml_body, encoding="utf-8")
            with (
                redirect_stdout(io.StringIO()),
                patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": ""}),
            ):
                with self.assertRaisesRegex(RuntimeError, "4 failed and 1 errored"):
                    summarize_junit(reports, "combo", [junit])
            saved = json.loads((reports / "combo-summary.json").read_text(encoding="utf-8"))
            self.assertEqual(
                saved["totals"],
                {"testcases": 3, "total": 6, "passed": 1, "failed": 4, "errors": 1, "skipped": 0, "xfail": 0},
            )
            self.assertEqual(len(saved["failed_cases"]), 4)
            self.assertEqual(len(saved["error_cases"]), 1)

    def test_summarize_junit_allows_pytest_xfail_under_forbid_skipped(self):
        xml_body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<testsuite name="pytest" tests="2" errors="0" failures="0" skipped="1">'
            '<testcase classname="tests.test_x" name="test_pass"/>'
            '<testcase classname="tests.test_x" name="test_known_bug">'
            '<skipped type="pytest.xfail" message="known upstream issue"/>'
            "</testcase>"
            "</testsuite>"
        )
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory) / "reports"
            junit = Path(directory) / "xfail.xml"
            summary_md = Path(directory) / "step-summary.md"
            junit.write_text(xml_body, encoding="utf-8")
            with (
                redirect_stdout(io.StringIO()),
                patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(summary_md)}),
            ):
                payload = summarize_junit(reports, "correlation-unit", [junit], forbid_skipped=True)
            self.assertEqual(
                payload["totals"],
                {"testcases": 2, "total": 2, "passed": 1, "failed": 0, "errors": 0, "skipped": 0, "xfail": 1},
            )
            self.assertEqual(payload["skipped_cases"], [])
            self.assertEqual(len(payload["xfail_cases"]), 1)
            self.assertIn("known upstream issue", summary_md.read_text(encoding="utf-8"))

    def test_summarize_junit_sanitizes_markdown_injection(self):
        xml_body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<testsuite name="pytest" tests="2" skipped="2">'
            '<testcase classname="tests.test_md" name="test_pipe|name">'
            '<skipped message="line1&#10;| fake | col |&#10;line2`code`"/>'
            "</testcase>"
            '<testcase classname="" name="">'
            '<skipped message="unnamed case"/>'
            "</testcase>"
            "</testsuite>"
        )
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory) / "reports"
            junit = Path(directory) / "md.xml"
            summary_md = Path(directory) / "step-summary.md"
            junit.write_text(xml_body, encoding="utf-8")
            with (
                redirect_stdout(io.StringIO()),
                patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(summary_md)}),
            ):
                summarize_junit(reports, "grp|inject\n|evil|", [junit])
            md_lines = summary_md.read_text(encoding="utf-8").splitlines()
            table_rows = [line for line in md_lines if line.startswith("| ")]
            self.assertEqual(len(table_rows), 3)
            self.assertIn(r"grp\|inject \|evil\|", table_rows[2])
            bullet_lines = [line for line in md_lines if line.startswith("- ")]
            self.assertEqual(len(bullet_lines), 2)
            self.assertNotIn("\n", bullet_lines[0])
            self.assertIn(r"line1 \| fake \| col \| line2\`code\`", bullet_lines[0])
            self.assertIn("`(unnamed)`", bullet_lines[1])
            self.assertNotIn("``", bullet_lines[1])

    def test_summarize_cli_preserves_pytest_exit_and_writes_summary_on_missing_xml(self):
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory) / "reports"
            summary_md = Path(directory) / "step-summary.md"
            missing_xml = Path(directory) / "missing.xml"
            env = {
                **dict(__import__("os").environ),
                "GITHUB_SHA": "abcdef0123456789abcdef0123456789abcdef01",
                "GITHUB_STEP_SUMMARY": str(summary_md),
            }
            result = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(ROOT / "tools/ci_checks.py"),
                    "summarize",
                    "--reports",
                    str(reports),
                    "--group",
                    "unit-tests",
                    "--junit",
                    str(missing_xml),
                    "--pytest-exit",
                    "2",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(result.returncode, 2)
            saved = json.loads((reports / "unit-tests-summary.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "pytest_error_without_junit")
            self.assertEqual(saved["pytest_exit"], 2)
            md_text = summary_md.read_text(encoding="utf-8")
            self.assertIn("exited with code `2`", md_text)
            self.assertIn("abcdef012345", md_text)

    def test_summarize_junit_fails_closed_on_failures_and_forbidden_skips(self):
        skip_xml = (
            '<testsuite name="pytest" tests="1" skipped="1">'
            '<testcase classname="tests.test_db" name="test_pg">'
            '<skipped message="N42_TEST_DB_DSN missing"/>'
            "</testcase>"
            "</testsuite>"
        )
        fail_xml = (
            '<testsuite name="pytest" tests="1" failures="1">'
            '<testcase classname="tests.test_x" name="test_bad">'
            '<failure message="assert False"/>'
            "</testcase>"
            "</testsuite>"
        )
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory) / "reports"
            skip_path = Path(directory) / "skip.xml"
            fail_path = Path(directory) / "fail.xml"
            skip_path.write_text(skip_xml, encoding="utf-8")
            fail_path.write_text(fail_xml, encoding="utf-8")
            with (
                redirect_stdout(io.StringIO()),
                patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": ""}),
            ):
                with self.assertRaisesRegex(RuntimeError, "must not skip"):
                    summarize_junit(reports, "postgres-core", [skip_path], forbid_skipped=True)
                with self.assertRaisesRegex(RuntimeError, "1 failed"):
                    summarize_junit(reports, "unit-tests", [fail_path])
                with self.assertRaisesRegex(RuntimeError, "not found"):
                    summarize_junit(reports, "unit-tests", [Path(directory) / "missing.xml"])
