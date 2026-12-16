#!/usr/bin/env python3
"""Flake News (`flakehunt`) -- Investigative CLI for deterministic flake hunting."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from engine.factor_probes import run_factor_matrix, wilson_interval
from engine.junit_input import CaseKey, match_junit_victims, read_junit_failures
from engine.models import (
    ALIAS,
    FINITE_BUDGET_DISCLAIMER,
    FactorExperiment,
    FlakeReport,
    IsolationResult,
    PROJECT_NAME,
    RootCauseHypothesis,
    STATUS_FAIL,
    STATUS_NOT_RUN,
    STATUS_PASS,
    STATUS_UNKNOWN,
    TrialResult,
    VERDICT_CONSISTENT_PASS,
    VERDICT_INCONCLUSIVE,
    VERSION,
)
from engine.order_minimizer import (
    find_and_isolate,
    isolate_order_dependency,
    replay_from_receipt,
)
from engine.root_cause_and_report import (
    REPORTER_QUIPS,
    VERDICT_HEADLINES,
    analyze_root_causes,
    generate_deterministic_repair,
    render_html_gazette,
    render_json,
    render_markdown,
    render_terminal,
)
from engine.trial_runner import TrialRunner, detect_adapters, discover_tests, resolve_runner

HOST_TARGETS = {
    "claude": Path(".claude") / "skills" / "flakehunt",
    "antigravity": Path(".agents") / "skills" / "flakehunt",
    "codex": Path(".codex") / "skills" / "flakehunt",
    "cursor": Path(".cursor") / "skills" / "flakehunt",
}


def _find_demo_target() -> Path | None:
    candidates = [
        SCRIPT_DIR.parent.parent / "examples" / "haunted-test-suite" / "test_suite_flaky.py",
        SCRIPT_DIR.parent / "examples" / "haunted-test-suite" / "test_suite_flaky.py",
        SCRIPT_DIR.parent.parent.parent / "examples" / "haunted-test-suite" / "test_suite_flaky.py",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _find_skill_source() -> Path:
    candidates = [
        Path.cwd() / "skills" / "flakehunt",
        SCRIPT_DIR.parent,
        SCRIPT_DIR.parent.parent / "skills" / "flakehunt",
    ]
    for parent in SCRIPT_DIR.parents:
        candidates.append(parent / "skills" / "flakehunt")
        candidates.append(parent / "skill")
    for cand in candidates:
        if (cand / "SKILL.md").is_file():
            return cand
    raise FileNotFoundError("Could not locate bundled SKILL.md directory.")


def _load_config(path_str: str | None) -> dict[str, Any]:
    if not path_str:
        return {}
    p = Path(path_str)
    if not p.is_file():
        raise FileNotFoundError(f"Config file not found: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def _write_or_print(text: str, output_path: str | None, *, dry_run: bool = False) -> None:
    if output_path:
        if dry_run:
            print(f"[dry-run] Would write {len(text)} bytes to {output_path}")
            return
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"Wrote report to {out}")
    else:
        sys.stdout.write(text)


def _add_common_flags(p: argparse.ArgumentParser, *, is_subparser: bool = False) -> None:
    sup = argparse.SUPPRESS
    p.add_argument("--target", dest="target_flag", default=sup if is_subparser else None, help="Target test file or directory.")
    p.add_argument("--max-runs", type=int, default=sup if is_subparser else None, help="Maximum subprocess trials per investigation (default: 24).")
    p.add_argument("--budget-sec", type=float, default=sup if is_subparser else None, help="Total wall-clock budget in seconds (default: 30.0).")
    p.add_argument("--seed", type=int, default=sup if is_subparser else None, help="Baseline PYTHONHASHSEED / permutation seed (default: 0).")
    p.add_argument(
        "--runner",
        choices=["auto", "unittest", "pytest"],
        default=sup if is_subparser else None,
        help="Test runner backend (default: auto).",
    )
    p.add_argument("--fail-on-flake", action="store_true", default=sup if is_subparser else False, help="Exit with code 1 if any flake or non-pass verdict is detected.")
    p.add_argument("--receipt", metavar="FILE", default=sup if is_subparser else None, help="Path to write replay_receipt.json when order flake is isolated.")
    p.add_argument("--baseline", metavar="TARGET", default=sup if is_subparser else None, help="Pre-fix baseline test target for verify comparison.")
    p.add_argument("--apply", action="store_true", default=sup if is_subparser else False, help="Apply deterministic AST fix in place (ignored when --dry-run is set).")
    p.add_argument("--config", metavar="FILE", default=sup if is_subparser else None, help="Load JSON configuration defaults.")
    p.add_argument("--output", "-o", metavar="FILE", default=sup if is_subparser else None, help="Write output to FILE instead of stdout.")
    p.add_argument(
        "--format",
        "-f",
        choices=["terminal", "json", "markdown", "html"],
        default=sup if is_subparser else None,
        help="Report format (default: terminal).",
    )
    p.add_argument("--verbose", "-v", action="store_true", default=sup if is_subparser else False, help="Include full per-trial ledger and repro commands.")
    p.add_argument("--quiet", "-q", action="store_true", default=sup if is_subparser else False, help="Emit compact one-line summary.")
    p.add_argument("--dry-run", action="store_true", default=sup if is_subparser else False, help="Preview planned outputs without writing files.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=ALIAS,
        description=(
            f"{PROJECT_NAME} v{VERSION} -- Noir investigative reporter exposing hidden test "
            "order pollution, seed sensitivity, temp leaks, and TZ boundaries. "
            "No fake news: retries just paint over the crime scene."
        ),
    )
    parser.add_argument("--version", action="version", version=f"{PROJECT_NAME} ({ALIAS}) {VERSION}")
    _add_common_flags(parser, is_subparser=False)

    sub_common = argparse.ArgumentParser(add_help=False)
    _add_common_flags(sub_common, is_subparser=True)

    sub = parser.add_subparsers(dest="command", required=True)

    p_hunt = sub.add_parser("hunt", parents=[sub_common], help="Run full investigation: vary factors, isolate [polluter, victim], rank hypotheses.")
    p_hunt.add_argument("target", nargs="?", default=None, help="Path to test file or directory.")
    p_hunt.add_argument(
        "--junit-xml", type=Path, metavar="FILE",
        help="Prioritize discovered tests that failed in a local JUnit XML report.",
    )

    p_vary = sub.add_parser("vary", parents=[sub_common], help="Run controlled one-factor-at-a-time variation matrix.")
    p_vary.add_argument("target", nargs="?", default=None, help="Path to test file or directory.")

    p_iso = sub.add_parser("isolate", parents=[sub_common], help="Minimize failing order via ddmin and write replay_receipt.json.")
    p_iso.add_argument("target", nargs="?", default=None, help="Path to test file or directory.")

    p_rep = sub.add_parser("replay", parents=[sub_common], help="Replay a saved replay_receipt.json deterministically.")
    p_rep.add_argument("target", nargs="?", default=None, help="Path to replay_receipt.json.")

    p_fix = sub.add_parser("fix", parents=[sub_common], help="Propose deterministic code repairs (explicitly rejecting @retry).")
    p_fix.add_argument("target", nargs="?", default=None, help="Path to test file or directory.")

    p_ver = sub.add_parser("verify", parents=[sub_common], help="Verify target (and optional --baseline) across identical trial matrix.")
    p_ver.add_argument("target", nargs="?", default=None, help="Path to repaired test file or directory.")

    p_rpt = sub.add_parser("report", parents=[sub_common], help="Render a saved JSON FlakeReport or run hunt and export in --format.")
    p_rpt.add_argument("target", nargs="?", default=None, help="Path to saved report JSON or test target.")

    sub.add_parser("demo", parents=[sub_common], help="Run offline investigation on examples/haunted-test-suite/test_suite_flaky.py.")

    p_host = sub.add_parser("install-host", parents=[sub_common], help="Copy portable /flakehunt skill into workspace host.")
    p_host.add_argument("host", choices=sorted(HOST_TARGETS), help="Host target (claude, antigravity, codex, cursor).")
    p_host.add_argument("--workspace", default=".", help="Workspace directory (default: .).")

    sub.add_parser("doctor", parents=[sub_common], help="Verify Python runtime, optional pytest adapters, and demo fixtures.")

    return parser


def _run_investigation(
    target_path: Path,
    *,
    runner_req: str,
    max_runs: int,
    budget_sec: float,
    seed: int,
    run_ddmin: bool,
    receipt_path: Path | None,
    dry_run: bool,
    include_repeats: bool = True,
    junit_failures: set[CaseKey] | None = None,
) -> FlakeReport:
    resolved_runner = resolve_runner(target_path, runner_req)
    discovered, disc_err = discover_tests(target_path, runner=resolved_runner)
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    if disc_err or not discovered:
        return FlakeReport(
            target=str(target_path),
            runner=resolved_runner,
            verdict=VERDICT_INCONCLUSIVE,
            verdict_headline="Discovery failed before trials could start.",
            reporter_note=disc_err or "No tests discovered at target path.",
            total_trials=0,
            executed_trials=0,
            pass_count=0,
            fail_count=0,
            warning_count=0,
            not_run_count=1,
            unknown_count=0,
            wilson_fail_rate_lower=0.0,
            wilson_fail_rate_upper=1.0,
            budget_sec=budget_sec,
            max_runs=max_runs,
            budget_exhausted=False,
            discovered_tests=[],
            timestamp=now_iso,
        )

    priority_victims = (
        match_junit_victims(discovered, junit_failures, runner=resolved_runner) if junit_failures else []
    )

    runner = TrialRunner(
        target_path,
        runner=resolved_runner,
        max_runs=max_runs,
        budget_sec=budget_sec,
    )
    try:
        matrix = run_factor_matrix(
            runner,
            discovered,
            base_seed=seed,
            include_repeats=include_repeats,
            priority_victims=priority_victims,
        )
        experiments: list[FactorExperiment] = matrix["experiments"]
        ledger: list[TrialResult] = matrix["ledger"]
        verdict: str = matrix["primary_verdict"]
        order_info = matrix["order_flake_info"]

        isolation: IsolationResult | None = None
        if run_ddmin and order_info["detected"] and order_info["victim"]:
            isolation, iso_trials = isolate_order_dependency(
                runner,
                order_info["failing_sequence"],
                order_info["victim"],
                env_overrides=order_info["env_overrides"],
                receipt_path=receipt_path,
                dry_run=dry_run,
            )
            ledger.extend(iso_trials)
            if iso_trials:
                iso_pass = sum(1 for t in iso_trials if t.status == STATUS_PASS)
                iso_fail = sum(1 for t in iso_trials if t.status == STATUS_FAIL)
                iso_nr = sum(1 for t in iso_trials if t.status == STATUS_NOT_RUN)
                iso_unk = sum(1 for t in iso_trials if t.status == STATUS_UNKNOWN)
                lo, hi = wilson_interval(iso_fail, iso_pass + iso_fail)
                experiments.append(
                    FactorExperiment(
                        factor_name="ddmin_isolation",
                        status=isolation.status,
                        summary=isolation.notes,
                        trials=iso_trials,
                        pass_count=iso_pass,
                        fail_count=iso_fail,
                        not_run_count=iso_nr,
                        unknown_count=iso_unk,
                        wilson_lower=lo,
                        wilson_upper=hi,
                        differential_observed=isolation.status == STATUS_PASS,
                    )
                )

        hypotheses = analyze_root_causes(target_path, verdict, ledger, isolation=isolation)

        pass_c = sum(1 for t in ledger if t.status == STATUS_PASS)
        fail_c = sum(1 for t in ledger if t.status == STATUS_FAIL)
        not_run_c = sum(1 for t in ledger if t.status == STATUS_NOT_RUN)
        unk_c = sum(1 for t in ledger if t.status == STATUS_UNKNOWN)
        executed_c = pass_c + fail_c
        lo, hi = wilson_interval(fail_c, executed_c)

        return FlakeReport(
            target=str(target_path),
            runner=resolved_runner,
            verdict=verdict,
            verdict_headline=VERDICT_HEADLINES.get(verdict, verdict),
            reporter_note=REPORTER_QUIPS.get(verdict, ""),
            total_trials=len(ledger),
            executed_trials=executed_c,
            pass_count=pass_c,
            fail_count=fail_c,
            warning_count=sum(1 for t in ledger if t.status == "WARNING"),
            not_run_count=not_run_c,
            unknown_count=unk_c,
            wilson_fail_rate_lower=lo,
            wilson_fail_rate_upper=hi,
            budget_sec=budget_sec,
            max_runs=max_runs,
            budget_exhausted=runner.budget_exhausted,
            discovered_tests=discovered,
            experiments=experiments,
            trial_ledger=ledger,
            isolation=isolation,
            hypotheses=hypotheses,
            disclaimer=FINITE_BUDGET_DISCLAIMER,
            timestamp=now_iso,
        )
    finally:
        runner.close()


def _report_from_dict(data: dict[str, Any]) -> FlakeReport:
    exps: list[FactorExperiment] = []
    for e in data.get("experiments", []):
        trials = [TrialResult(**t) for t in e.get("trials", [])]
        ed = dict(e)
        ed["trials"] = trials
        exps.append(FactorExperiment(**ed))
    ledger = [TrialResult(**t) for t in data.get("trial_ledger", [])]
    iso = IsolationResult(**data["isolation"]) if data.get("isolation") else None
    hyps = [RootCauseHypothesis(**h) for h in data.get("hypotheses", [])]
    return FlakeReport(
        target=data.get("target", ""),
        runner=data.get("runner", "unittest"),
        verdict=data.get("verdict", VERDICT_INCONCLUSIVE),
        verdict_headline=data.get("verdict_headline", ""),
        reporter_note=data.get("reporter_note", ""),
        total_trials=int(data.get("total_trials", len(ledger))),
        executed_trials=int(data.get("executed_trials", 0)),
        pass_count=int(data.get("pass_count", 0)),
        fail_count=int(data.get("fail_count", 0)),
        warning_count=int(data.get("warning_count", 0)),
        not_run_count=int(data.get("not_run_count", 0)),
        unknown_count=int(data.get("unknown_count", 0)),
        wilson_fail_rate_lower=float(data.get("wilson_fail_rate_lower", 0.0)),
        wilson_fail_rate_upper=float(data.get("wilson_fail_rate_upper", 1.0)),
        budget_sec=float(data.get("budget_sec", 30.0)),
        max_runs=int(data.get("max_runs", 24)),
        budget_exhausted=bool(data.get("budget_exhausted", False)),
        discovered_tests=list(data.get("discovered_tests", [])),
        experiments=exps,
        trial_ledger=ledger,
        isolation=iso,
        hypotheses=hyps,
        verification_summary=dict(data.get("verification_summary", {})),
        disclaimer=data.get("disclaimer", FINITE_BUDGET_DISCLAIMER),
        timestamp=data.get("timestamp", ""),
    )


def _render_report(report: FlakeReport, fmt: str, *, verbose: bool, quiet: bool) -> str:
    if fmt == "json":
        return render_json(report)
    if fmt == "markdown":
        return render_markdown(report)
    if fmt == "html":
        return render_html_gazette(report)
    return render_terminal(report, verbose=verbose, quiet=quiet)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        cfg = _load_config(args.config)
    except (FileNotFoundError, json.JSONDecodeError) as err:
        sys.stderr.write(f"Configuration error: {err}\n")
        return 2

    max_runs = int(args.max_runs if args.max_runs is not None else cfg.get("max_runs", 24))
    budget_sec = float(args.budget_sec if args.budget_sec is not None else cfg.get("budget_sec", 30.0))
    seed = int(args.seed if args.seed is not None else cfg.get("seed", 0))
    runner_req = str(args.runner or cfg.get("runner", "auto"))
    fail_on_flake = bool(args.fail_on_flake or cfg.get("fail_on_flake", False))
    receipt_arg = args.receipt or cfg.get("receipt")
    baseline_arg = args.baseline or cfg.get("baseline")
    fmt = (args.format or cfg.get("format") or "terminal").lower()
    output_path = args.output or cfg.get("output")
    verbose = bool(args.verbose or cfg.get("verbose", False))
    quiet = bool(args.quiet or cfg.get("quiet", False))
    dry_run = bool(args.dry_run)
    apply_fix = bool(args.apply)

    cmd = args.command

    if cmd == "doctor":
        adapters = detect_adapters()
        demo_target = _find_demo_target()
        info = {
            "tool": PROJECT_NAME,
            "alias": ALIAS,
            "version": VERSION,
            "python": platform.python_version(),
            "platform": platform.platform(),
            "zero_dependency_core": True,
            "adapters": adapters,
            "demo_fixture": str(demo_target) if demo_target else "missing",
        }
        if fmt == "json":
            _write_or_print(json.dumps(info, indent=2) + "\n", output_path, dry_run=dry_run)
        else:
            lines = [
                f"{PROJECT_NAME} ({ALIAS} v{VERSION}) Doctor",
                f"  Python            : {info['python']} ({platform.system()})",
                f"  Zero-Dep Core     : OK (stdlib unittest harness, AST analyzer, ddmin)",
                f"  pytest            : {'installed' if adapters['pytest'] else 'not installed (optional)'}",
                f"  pytest-randomly   : {'installed' if adapters['pytest_randomly'] else 'not installed (optional)'}",
                f"  pytest-replay     : {'installed' if adapters['pytest_replay'] else 'not installed (optional)'}",
                f"  Demo Fixture      : {info['demo_fixture']}",
            ]
            _write_or_print("\n".join(lines) + "\n", output_path, dry_run=dry_run)
        return 0

    if cmd == "install-host":
        src = _find_skill_source()
        dest = Path(args.workspace).resolve() / HOST_TARGETS[args.host]
        if dry_run:
            print(f"[dry-run] Would copy {src} -> {dest}")
            return 0
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        print(f"Installed /flakehunt skill for {args.host} at {dest}")
        return 0

    raw_target = getattr(args, "target", None) or getattr(args, "target_flag", None) or cfg.get("target")

    if cmd == "demo":
        demo_path = _find_demo_target()
        if demo_path is None:
            sys.stderr.write("Demo fixture examples/haunted-test-suite/test_suite_flaky.py not found.\n")
            return 2
        receipt_path = Path(receipt_arg) if receipt_arg else None
        report = _run_investigation(
            demo_path,
            runner_req=runner_req,
            max_runs=max_runs,
            budget_sec=budget_sec,
            seed=seed,
            run_ddmin=True,
            receipt_path=receipt_path,
            dry_run=dry_run,
        )
        _write_or_print(_render_report(report, fmt, verbose=verbose, quiet=quiet), output_path, dry_run=dry_run)
        if fail_on_flake and report.verdict != VERDICT_CONSISTENT_PASS:
            return 1
        return 0

    if not raw_target:
        sys.stderr.write(f"Error: `{cmd}` requires a target path (positional or --target).\n")
        return 2
    target_path = Path(raw_target)

    if cmd == "replay":
        try:
            res = replay_from_receipt(target_path, budget_sec=budget_sec)
        except (FileNotFoundError, json.JSONDecodeError, KeyError) as err:
            sys.stderr.write(f"Replay error: {err}\n")
            return 2
        if fmt == "json":
            payload = dict(res)
            payload["sequence_trial"] = res["sequence_trial"].to_dict()
            if res["solo_trial"]:
                payload["solo_trial"] = res["solo_trial"].to_dict()
            _write_or_print(json.dumps(payload, indent=2) + "\n", output_path, dry_run=dry_run)
        else:
            lines = [
                f"{PROJECT_NAME} ({ALIAS} v{VERSION}) -- Receipt Replay",
                f"Receipt    : {res['receipt_path']}",
                f"Sequence   : {' -> '.join(n.split('.')[-1] for n in res['minimal_sequence'])}",
                f"Env        : {res['repro_env']}",
                f"Reproduced : {'YES (sequence failed as recorded)' if res['reproduced'] else 'NO (sequence did not fail)'}",
                f"Solo Pass  : {res['solo_passed']}",
            ]
            _write_or_print("\n".join(lines) + "\n", output_path, dry_run=dry_run)
        if fail_on_flake and res["reproduced"]:
            return 1
        return 0

    if cmd == "isolate":
        r_path = Path(receipt_arg) if receipt_arg else Path("replay_receipt.json")
        iso, trials, discovered, resolved_runner = find_and_isolate(
            target_path,
            runner_name=runner_req,
            max_runs=max_runs,
            budget_sec=budget_sec,
            seed=seed,
            receipt_path=r_path,
            dry_run=dry_run,
        )
        if fmt == "json":
            _write_or_print(
                json.dumps(
                    {
                        "target": str(target_path),
                        "runner": resolved_runner,
                        "discovered_tests": discovered,
                        "isolation": iso.to_dict(),
                        "trials": [t.to_dict() for t in trials],
                    },
                    indent=2,
                )
                + "\n",
                output_path,
                dry_run=dry_run,
            )
        else:
            lines = [
                f"{PROJECT_NAME} ({ALIAS} v{VERSION}) -- Order Isolation (ddmin)",
                f"Target  : {target_path}",
                f"Status  : [{iso.status}] {iso.notes}",
                f"Minimal : {' -> '.join(n.split('.')[-1] for n in iso.minimal_sequence)}" if iso.minimal_sequence else "Minimal : (none)",
                f"Receipt : {'[dry-run] ' + str(r_path) if dry_run else (iso.receipt_path or '(not written)')}",
            ]
            if verbose and iso.repro_command:
                lines.append(f"Command : {' '.join(iso.repro_command)}")
            _write_or_print("\n".join(lines) + "\n", output_path, dry_run=dry_run)
        if fail_on_flake and iso.polluter:
            return 1
        return 0

    if cmd == "fix":
        hyps = analyze_root_causes(target_path, "", [], isolation=None)
        patch = generate_deterministic_repair(target_path, hyps, apply=apply_fix, dry_run=dry_run)
        if fmt == "json":
            _write_or_print(
                json.dumps({"repair": patch, "hypotheses": [h.to_dict() for h in hyps]}, indent=2) + "\n",
                output_path,
                dry_run=dry_run,
            )
        else:
            lines = [
                f"{PROJECT_NAME} ({ALIAS} v{VERSION}) -- Deterministic Repair Desk",
                f"Target  : {patch['target']}",
                f"Status  : {'APPLIED' if patch['applied'] else ('DRY-RUN PREVIEW' if dry_run else 'SUGGESTED DIFF')}",
                f"Policy  : Explicitly rejects {', '.join(patch['rejected_bandaids'])}",
                f"Notes   : {patch['notes']}",
            ]
            if patch["diff"]:
                lines.extend(["", patch["diff"].rstrip()])
            _write_or_print("\n".join(lines) + "\n", output_path, dry_run=dry_run)
        return 0

    if cmd == "verify":
        after_report = _run_investigation(
            target_path,
            runner_req=runner_req,
            max_runs=max_runs,
            budget_sec=budget_sec,
            seed=seed,
            run_ddmin=False,
            receipt_path=None,
            dry_run=dry_run,
        )
        ver_sum: dict[str, Any] = {
            "after_target": str(target_path),
            "after_verdict": after_report.verdict,
            "after_pass": after_report.pass_count,
            "after_fail": after_report.fail_count,
            "after_wilson_95": [after_report.wilson_fail_rate_lower, after_report.wilson_fail_rate_upper],
        }
        if baseline_arg:
            before_report = _run_investigation(
                Path(baseline_arg),
                runner_req=runner_req,
                max_runs=max_runs,
                budget_sec=budget_sec,
                seed=seed,
                run_ddmin=False,
                receipt_path=None,
                dry_run=dry_run,
            )
            ver_sum.update(
                {
                    "before_target": str(baseline_arg),
                    "before_verdict": before_report.verdict,
                    "before_pass": before_report.pass_count,
                    "before_fail": before_report.fail_count,
                    "before_wilson_95": [before_report.wilson_fail_rate_lower, before_report.wilson_fail_rate_upper],
                    "delta_fail_count": after_report.fail_count - before_report.fail_count,
                }
            )
        after_report.verification_summary = ver_sum
        _write_or_print(_render_report(after_report, fmt, verbose=verbose, quiet=quiet), output_path, dry_run=dry_run)
        if fail_on_flake and after_report.verdict != VERDICT_CONSISTENT_PASS:
            return 1
        return 0

    if cmd == "report":
        if target_path.is_file() and target_path.suffix.lower() == ".json":
            try:
                loaded = json.loads(target_path.read_text(encoding="utf-8"))
                report = _report_from_dict(loaded)
            except (OSError, json.JSONDecodeError, TypeError) as err:
                sys.stderr.write(f"Report parse error: {err}\n")
                return 2
        else:
            report = _run_investigation(
                target_path,
                runner_req=runner_req,
                max_runs=max_runs,
                budget_sec=budget_sec,
                seed=seed,
                run_ddmin=True,
                receipt_path=Path(receipt_arg) if receipt_arg else None,
                dry_run=dry_run,
            )
        _write_or_print(_render_report(report, fmt, verbose=verbose, quiet=quiet), output_path, dry_run=dry_run)
        return 0

    # `hunt` or `vary`
    junit_failures = None
    if cmd == "hunt" and args.junit_xml is not None:
        try:
            junit_failures = read_junit_failures(args.junit_xml)
        except (OSError, ValueError) as err:
            sys.stderr.write(f"JUnit XML error: {err}\n")
            return 2

    run_ddmin = cmd == "hunt"
    receipt_path = Path(receipt_arg) if receipt_arg else None
    report = _run_investigation(
        target_path,
        runner_req=runner_req,
        max_runs=max_runs,
        budget_sec=budget_sec,
        seed=seed,
        run_ddmin=run_ddmin,
        receipt_path=receipt_path,
        dry_run=dry_run,
        junit_failures=junit_failures,
    )
    _write_or_print(_render_report(report, fmt, verbose=verbose, quiet=quiet), output_path, dry_run=dry_run)
    if fail_on_flake and report.verdict != VERDICT_CONSISTENT_PASS:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
