"""Unit and CLI tests for Flake News (`flakehunt`)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT_DIR = TESTS_DIR.parent

# Support running from either flake-news/flake-news/ or gh/
SRC_CANDIDATES = [
    ROOT_DIR / "src",
    ROOT_DIR / "flake-news" / "scripts",
    ROOT_DIR / "skills" / "flakehunt" / "scripts",
]
for _cand in SRC_CANDIDATES:
    if (_cand / "flakehunt.py").is_file():
        sys.path.insert(0, str(_cand))
        break

import flakehunt  # noqa: E402
from engine.models import (  # noqa: E402
    STATUS_FAIL,
    STATUS_NOT_RUN,
    STATUS_PASS,
    VERDICT_CONSISTENT_PASS,
    VERDICT_INCONCLUSIVE,
    VERDICT_ORDER_POLLUTION,
    VERDICT_SEED_SENSITIVE,
    VERDICT_TEMP_LEAK,
)
from engine.order_minimizer import find_and_isolate, replay_from_receipt  # noqa: E402
from engine.trial_runner import TrialRunner, discover_tests  # noqa: E402

HAUNTED_DIR = ROOT_DIR / "examples" / "haunted-test-suite"
FLAKY_SUITE = HAUNTED_DIR / "test_suite_flaky.py"
REPAIRED_SUITE = HAUNTED_DIR / "test_suite_repaired.py"


class TestFlakeHuntCore(unittest.TestCase):
    def test_forward_vs_reversed_order_reproduction(self) -> None:
        rel_flaky = Path(os.path.relpath(FLAKY_SUITE, Path.cwd()))
        discovered, err = discover_tests(rel_flaky, runner="unittest")
        self.assertEqual(err, "")
        self.assertEqual(len(discovered), 4)

        runner = TrialRunner(FLAKY_SUITE, runner="unittest", max_runs=6, budget_sec=20.0)
        try:
            fwd = runner.run_trial(
                probe_name="test_fwd",
                factor_name="execution_order",
                factor_value="forward",
                test_order=discovered,
                env_overrides={"PYTHONHASHSEED": "0", "TZ": "UTC"},
            )
            rev = runner.run_trial(
                probe_name="test_rev",
                factor_name="execution_order",
                factor_value="reversed",
                test_order=list(reversed(discovered)),
                env_overrides={"PYTHONHASHSEED": "0", "TZ": "UTC"},
            )
        finally:
            runner.close()

        self.assertEqual(fwd.status, STATUS_FAIL)
        self.assertIn("test_03_guest_checkout_expects_clean_cache", fwd.first_failure_node)
        self.assertEqual(rev.status, STATUS_PASS)

    def test_ddmin_isolates_minimal_polluter_victim_and_sanitized_receipt(self) -> None:
        old_secret = os.environ.get("FLAKEHUNT_FAKE_API_SECRET")
        os.environ["FLAKEHUNT_FAKE_API_SECRET"] = "top-secret-token-should-never-leak"
        try:
            with tempfile.TemporaryDirectory(prefix="flakehunt-iso-test-") as tmp:
                receipt_path = Path(tmp) / "replay_receipt.json"
                iso, trials, discovered, runner_name = find_and_isolate(
                    FLAKY_SUITE,
                    runner_name="unittest",
                    max_runs=20,
                    budget_sec=25.0,
                    seed=0,
                    receipt_path=receipt_path,
                    dry_run=False,
                )
                self.assertEqual(runner_name, "unittest")
                self.assertEqual(len(discovered), 4)
                self.assertEqual(iso.status, STATUS_PASS)
                self.assertTrue(iso.baseline_fail_confirmed)
                self.assertTrue(iso.victim_solo_pass_confirmed)
                self.assertEqual(len(iso.minimal_sequence), 2)
                self.assertTrue(iso.polluter.endswith("test_01_warm_promo_cache_leak"))
                self.assertTrue(iso.victim.endswith("test_03_guest_checkout_expects_clean_cache"))
                self.assertTrue(receipt_path.is_file())
                self.assertGreater(len(trials), 2)

                raw_receipt = receipt_path.read_text(encoding="utf-8")
                self.assertNotIn("top-secret-token-should-never-leak", raw_receipt)
                self.assertNotIn("FLAKEHUNT_FAKE_API_SECRET", raw_receipt)

                replayed = replay_from_receipt(receipt_path)
                self.assertTrue(replayed["reproduced"])
                self.assertTrue(replayed["solo_passed"])
        finally:
            if old_secret is None:
                os.environ.pop("FLAKEHUNT_FAKE_API_SECRET", None)
            else:
                os.environ["FLAKEHUNT_FAKE_API_SECRET"] = old_secret

    def test_ddmin_shrinks_six_test_suite_to_two(self) -> None:
        with tempfile.TemporaryDirectory(prefix="flakehunt-6test-") as tmp:
            suite_file = Path(tmp) / "test_six.py"
            suite_file.write_text(
                "\n".join(
                    [
                        "import unittest",
                        "STATE = {'clean': True}",
                        "class TestSix(unittest.TestCase):",
                        "    def test_a_ok(self): self.assertTrue(True)",
                        "    def test_b_polluter(self): STATE['clean'] = False",
                        "    def test_c_ok(self): self.assertEqual(1 + 1, 2)",
                        "    def test_d_ok(self): self.assertEqual(2 + 2, 4)",
                        "    def test_e_ok(self): self.assertEqual(3 + 3, 6)",
                        "    def test_f_victim(self): self.assertTrue(STATE['clean'])",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            iso, _, _, _ = find_and_isolate(suite_file, max_runs=20, budget_sec=20.0)
            self.assertEqual(iso.status, STATUS_PASS)
            self.assertEqual(len(iso.minimal_sequence), 2)
            self.assertTrue(iso.polluter.endswith("test_b_polluter"))
            self.assertTrue(iso.victim.endswith("test_f_victim"))

    def test_seed_variation_probe_and_no_retry_policy(self) -> None:
        report = flakehunt._run_investigation(
            FLAKY_SUITE,
            runner_req="unittest",
            max_runs=24,
            budget_sec=30.0,
            seed=0,
            run_ddmin=True,
            receipt_path=None,
            dry_run=True,
        )
        self.assertEqual(report.verdict, VERDICT_ORDER_POLLUTION)
        by_factor = {e.factor_name: e for e in report.experiments}
        self.assertIn("pythonhashseed", by_factor)
        self.assertTrue(by_factor["pythonhashseed"].differential_observed)
        self.assertEqual(by_factor["pythonhashseed"].status, STATUS_FAIL)
        self.assertTrue(report.hypotheses)
        for hyp in report.hypotheses:
            self.assertIn("@retry", hyp.rejected_bandaid)

    def test_clean_repaired_suite_passes_all_trials_without_false_positives(self) -> None:
        report = flakehunt._run_investigation(
            REPAIRED_SUITE,
            runner_req="unittest",
            max_runs=24,
            budget_sec=30.0,
            seed=0,
            run_ddmin=True,
            receipt_path=None,
            dry_run=True,
        )
        self.assertEqual(report.verdict, VERDICT_CONSISTENT_PASS)
        self.assertEqual(report.fail_count, 0)
        self.assertGreater(report.pass_count, 10)
        self.assertEqual(report.wilson_fail_rate_lower, 0.0)
        self.assertLess(report.wilson_fail_rate_upper, 0.30)
        self.assertIn("cannot prove the absence of flakiness", report.disclaimer)

    def test_temp_state_leak_probe_detects_shared_tmpdir_pollution(self) -> None:
        with tempfile.TemporaryDirectory(prefix="flakehunt-tmp-probe-") as tmp:
            suite_file = Path(tmp) / "test_temp_leak.py"
            suite_file.write_text(
                "\n".join(
                    [
                        "import os, tempfile, unittest",
                        "from pathlib import Path",
                        "class TestTempLeak(unittest.TestCase):",
                        "    def test_writes_marker_to_tmpdir(self):",
                        "        marker = Path(tempfile.gettempdir()) / 'flakehunt_leak_marker.txt'",
                        "        self.assertFalse(marker.exists(), 'shared TMPDIR leaked!')",
                        "        marker.write_text('dirty', encoding='utf-8')",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            report = flakehunt._run_investigation(
                suite_file,
                runner_req="unittest",
                max_runs=16,
                budget_sec=20.0,
                seed=0,
                run_ddmin=False,
                receipt_path=None,
                dry_run=True,
                include_repeats=False,
            )
            self.assertEqual(report.verdict, VERDICT_TEMP_LEAK)

    def test_finite_budget_exhaustion_yields_inconclusive_and_not_run(self) -> None:
        report = flakehunt._run_investigation(
            REPAIRED_SUITE,
            runner_req="unittest",
            max_runs=2,
            budget_sec=15.0,
            seed=0,
            run_ddmin=False,
            receipt_path=None,
            dry_run=True,
        )
        self.assertTrue(report.budget_exhausted)
        self.assertEqual(report.verdict, VERDICT_INCONCLUSIVE)
        self.assertGreater(report.not_run_count, 0)
        statuses = {t.status for t in report.trial_ledger}
        self.assertIn(STATUS_NOT_RUN, statuses)


class TestFlakeHuntCLI(unittest.TestCase):
    def test_cli_flags_doctor_demo_fix_verify_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory(prefix="flakehunt-cli-") as tmp:
            tmp_path = Path(tmp)
            dry_out = tmp_path / "should_not_exist.html"
            dry_receipt = tmp_path / "should_not_exist_receipt.json"

            # --dry-run must not write receipt or output files
            rc_iso = flakehunt.main(
                ["isolate", str(FLAKY_SUITE), "--receipt", str(dry_receipt), "--dry-run", "--quiet"]
            )
            self.assertEqual(rc_iso, 0)
            self.assertFalse(dry_receipt.exists())

            rc_html_dry = flakehunt.main(
                ["demo", "--format", "html", "--output", str(dry_out), "--dry-run", "--max-runs", "14"]
            )
            self.assertEqual(rc_html_dry, 0)
            self.assertFalse(dry_out.exists())

            # Real HTML output + JSON report re-render
            real_html = tmp_path / "gazette.html"
            real_json = tmp_path / "report.json"
            rc_json = flakehunt.main(
                ["hunt", "--target", str(FLAKY_SUITE), "--format", "json", "--output", str(real_json), "--max-runs", "18"]
            )
            self.assertEqual(rc_json, 0)
            self.assertTrue(real_json.is_file())
            parsed = json.loads(real_json.read_text(encoding="utf-8"))
            self.assertEqual(parsed["verdict"], VERDICT_ORDER_POLLUTION)

            rc_rep = flakehunt.main(["report", str(real_json), "--format", "html", "--output", str(real_html)])
            self.assertEqual(rc_rep, 0)
            html_txt = real_html.read_text(encoding="utf-8")
            self.assertIn("The Investigative Flake Gazette", html_txt)
            self.assertIn("Wilson", html_txt)

            # --fail-on-flake exits 1 on flaky suite and 0 on repaired suite
            self.assertEqual(
                flakehunt.main(["hunt", str(FLAKY_SUITE), "--fail-on-flake", "--quiet", "--max-runs", "10"]),
                1,
            )
            self.assertEqual(
                flakehunt.main(
                    [
                        "verify",
                        str(REPAIRED_SUITE),
                        "--baseline",
                        str(FLAKY_SUITE),
                        "--fail-on-flake",
                        "--quiet",
                        "--max-runs",
                        "18",
                    ]
                ),
                0,
            )

            # fix --dry-run shows deterministic repair without @retry
            rc_fix = flakehunt.main(["fix", str(FLAKY_SUITE), "--dry-run"])
            self.assertEqual(rc_fix, 0)

            # install-host copies SKILL.md cleanly
            ws = tmp_path / "workspace"
            rc_host = flakehunt.main(["install-host", "antigravity", "--workspace", str(ws)])
            self.assertEqual(rc_host, 0)
            self.assertTrue((ws / ".agents" / "skills" / "flakehunt" / "SKILL.md").is_file())

            # doctor JSON
            doc_out = tmp_path / "doctor.json"
            rc_doc = flakehunt.main(["doctor", "--format", "json", "--output", str(doc_out)])
            self.assertEqual(rc_doc, 0)
            doc_data = json.loads(doc_out.read_text(encoding="utf-8"))
            self.assertTrue(doc_data["zero_dependency_core"])


if __name__ == "__main__":
    unittest.main()
