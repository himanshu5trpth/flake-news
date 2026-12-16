"""Ordinary local JUnit inputs as hints for bounded test scheduling."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "flake-news" / "scripts" / "flakehunt.py"
sys.path.insert(0, str(CLI.parent))

from engine import junit_input  # noqa: E402
from engine.models import VERDICT_ORDER_POLLUTION  # noqa: E402


class TestJUnitInput(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.xml = self.tmp / "ci-results.xml"

    def write_report(self, text: str) -> None:
        self.xml.write_text(text, encoding="utf-8")

    def test_reads_only_failed_and_errored_cases(self) -> None:
        self.write_report(
            """
            <testsuites xmlns="urn:example:junit">
              <testsuite name="arithmetic">
                <testcase classname="test_math.Arithmetic" name="test_add"><failure /></testcase>
                <testcase classname="test_math.Arithmetic" name="test_add"><failure /></testcase>
                <testcase classname="test_math.Arithmetic" name="test_sub"><error /></testcase>
                <testcase classname="test_math.Arithmetic" name="test_mul" />
                <testcase classname="test_math.Arithmetic" name="test_div"><skipped /></testcase>
              </testsuite>
            </testsuites>
            """
        )
        failures = junit_input.read_junit_failures(self.xml)
        self.assertEqual(failures, {("test_math.Arithmetic", "test_add"), ("test_math.Arithmetic", "test_sub")})
        self.assertEqual(
            junit_input.match_junit_victims(
                ["test_math.Arithmetic.test_mul", "test_math.Arithmetic.test_sub", "test_math.Arithmetic.test_add"],
                failures,
                runner="unittest",
            ),
            ["test_math.Arithmetic.test_sub", "test_math.Arithmetic.test_add"],
        )

    def test_matches_pytest_class_and_parameter_names_without_guessing(self) -> None:
        discovered = [
            "checks/test_math.py::test_fraction[one::half]",
            "checks/test_math.py::TestMath::test_near",
            "checks.test_math.py::TestMath::test_near",
            "checks/test_other.py::TestMath::test_near",
        ]
        self.assertEqual(
            junit_input.match_junit_victims(
                discovered,
                {("checks.test_math", "test_fraction[one::half]"), ("checks.test_math.TestMath", "test_near")},
                runner="pytest",
            ),
            [discovered[0]],
        )

    def test_rejects_non_report_and_over_limit_files(self) -> None:
        self.write_report("<notes>Arithmetic checks</notes>")
        with self.assertRaisesRegex(ValueError, "testsuite or testsuites"):
            junit_input.read_junit_failures(self.xml)
        self.write_report('<testsuite name="Arithmetic checks" />')
        with patch.object(junit_input, "_MAX_REPORT_BYTES", 24):
            with self.assertRaisesRegex(ValueError, "exceeds"):
                junit_input.read_junit_failures(self.xml)

    def run_hunt(self, *, max_runs: int, junit: bool = True) -> subprocess.CompletedProcess[str]:
        suite = ROOT / "examples" / "haunted-test-suite" / "test_suite_flaky.py"
        command = [
            sys.executable, str(CLI), "hunt", str(suite),
            "--runner", "unittest", "--max-runs", str(max_runs), "--format", "json",
        ]
        if junit:
            command.extend(["--junit-xml", str(self.xml)])
        return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=15)

    def test_one_run_spent_on_known_victim_not_unknown_test(self) -> None:
        self.write_report(
            """
            <testsuite>
              <testcase classname="other_suite.Example" name="test_not_selected"><failure /></testcase>
              <testcase classname="test_suite_flaky.TestHauntedCheckoutSuite"
                        name="test_03_guest_checkout_expects_clean_cache"><error /></testcase>
            </testsuite>
            """
        )
        proc = self.run_hunt(max_runs=1)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["executed_trials"], 1)
        first = report["trial_ledger"][0]
        self.assertEqual(first["probe_name"], "order_solo_check")
        victim = "test_suite_flaky.TestHauntedCheckoutSuite.test_03_guest_checkout_expects_clean_cache"
        self.assertEqual(first["factor_value"], f"junit-solo:{victim}")
        self.assertEqual(first["test_order"], [victim])
        self.assertNotIn("test_not_selected", proc.stdout)

    def test_two_runs_compare_known_victim_alone_and_in_discovery_order(self) -> None:
        self.write_report(
            """
            <testsuite>
              <testcase classname="test_suite_flaky.TestHauntedCheckoutSuite"
                        name="test_03_guest_checkout_expects_clean_cache"><failure /></testcase>
            </testsuite>
            """
        )
        proc = self.run_hunt(max_runs=2)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["executed_trials"], 2)
        victim, forward = report["trial_ledger"][:2]
        self.assertEqual(victim["status"], "PASS")
        self.assertEqual(forward["status"], "FAIL")
        self.assertEqual(forward["factor_value"], "forward")
        self.assertEqual(forward["test_order"], report["discovered_tests"])
        self.assertEqual(victim["test_order"], [forward["first_failure_node"]])
        self.assertEqual(report["verdict"], VERDICT_ORDER_POLLUTION)

    def test_multiple_known_victims_share_the_forward_trial(self) -> None:
        self.write_report(
            """
            <testsuite>
              <testcase classname="test_suite_flaky.TestHauntedCheckoutSuite"
                        name="test_03_guest_checkout_expects_clean_cache"><failure /></testcase>
              <testcase classname="test_suite_flaky.TestHauntedCheckoutSuite"
                        name="test_02_tax_rounding_deterministic"><failure /></testcase>
              <testcase classname="test_suite_flaky.TestHauntedCheckoutSuite"
                        name="test_02_tax_rounding_deterministic"><failure /></testcase>
            </testsuite>
            """
        )
        proc = self.run_hunt(max_runs=3)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["executed_trials"], 3)
        first, forward, second = report["trial_ledger"][:3]
        self.assertTrue(first["factor_value"].startswith("junit-solo:"))
        self.assertTrue(first["test_order"][0].endswith("test_02_tax_rounding_deterministic"))
        self.assertEqual(forward["factor_value"], "forward")
        self.assertTrue(second["factor_value"].startswith("junit-solo:"))
        self.assertTrue(second["test_order"][0].endswith("test_03_guest_checkout_expects_clean_cache"))

    def test_unmatched_report_uses_the_same_order_as_no_report(self) -> None:
        self.write_report('<testsuite><testcase classname="other" name="test_absent"><failure /></testcase></testsuite>')
        with_hint = self.run_hunt(max_runs=2)
        no_hint = self.run_hunt(max_runs=2, junit=False)
        self.assertEqual(with_hint.returncode, 0, with_hint.stderr)
        self.assertEqual(no_hint.returncode, 0, no_hint.stderr)
        with_ledger = json.loads(with_hint.stdout)["trial_ledger"]
        plain_ledger = json.loads(no_hint.stdout)["trial_ledger"]
        for label in ("probe_name", "factor_value", "test_order", "status"):
            self.assertEqual([t[label] for t in with_ledger], [t[label] for t in plain_ledger])

    def test_malformed_report_is_a_cli_input_error(self) -> None:
        self.write_report("<testsuite>")
        proc = self.run_hunt(max_runs=2)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("JUnit XML error: expected well-formed JUnit XML", proc.stderr)
        self.assertEqual(proc.stdout, "")
