"""AST root-cause correlator, deterministic repair generator, and Investigative Flake Gazette reporters."""

from __future__ import annotations

import ast
import difflib
import html
import json
import re
from pathlib import Path
from typing import Any

from .models import (
    ALIAS,
    FINITE_BUDGET_DISCLAIMER,
    FlakeReport,
    IsolationResult,
    PROJECT_NAME,
    RootCauseHypothesis,
    STATUS_FAIL,
    STATUS_NOT_RUN,
    STATUS_PASS,
    STATUS_UNKNOWN,
    STATUS_WARNING,
    TrialResult,
    VERDICT_CONSISTENT_FAIL,
    VERDICT_CONSISTENT_PASS,
    VERDICT_INCONCLUSIVE,
    VERDICT_ORDER_POLLUTION,
    VERDICT_SEED_SENSITIVE,
    VERDICT_TEMP_LEAK,
    VERDICT_TIME_TZ_SENSITIVE,
    VERSION,
)

VERDICT_HEADLINES = {
    VERDICT_ORDER_POLLUTION: "Extra! Shared state leaked between tests; execution order altered the verdict.",
    VERDICT_SEED_SENSITIVE: "Hash or RNG seed changed the outcome; test relies on unseeded nondeterminism.",
    VERDICT_TEMP_LEAK: "Leftover temporary files or working-directory artifacts polluted later runs.",
    VERDICT_TIME_TZ_SENSITIVE: "Clock or timezone offset boundary tripped an assertion across TZ runs.",
    VERDICT_INCONCLUSIVE: "Investigation hit the trial or time budget before ruling out flakiness.",
    VERDICT_CONSISTENT_PASS: "All executed trials passed across varied factors within the finite budget.",
    VERDICT_CONSISTENT_FAIL: "Every executed trial failed identically; this looks like a deterministic bug, not a flake.",
}

REPORTER_QUIPS = {
    VERDICT_ORDER_POLLUTION: "No fake news: retries just paint over the crime scene. Isolate the polluter and scrub the shared state.",
    VERDICT_SEED_SENSITIVE: "If your test only passes when PYTHONHASHSEED feels generous, it is a coin flip in disguise.",
    VERDICT_TEMP_LEAK: "Somebody left dirty footprints in TMPDIR and blamed the next test in line.",
    VERDICT_TIME_TZ_SENSITIVE: "Passing at UTC noon and breaking in Tokyo is not bad luck; it is an unanchored clock.",
    VERDICT_INCONCLUSIVE: "Deadline called before all leads were checked. Raise --max-runs or --budget-sec to finish the beat.",
    VERDICT_CONSISTENT_PASS: "Clean sheet across today's factor matrix, though finite reruns never sign a lifetime pardon.",
    VERDICT_CONSISTENT_FAIL: "Not a flake, chief. It failed every single time we knocked on the door.",
}


def _collect_local_py_files(target: Path) -> list[Path]:
    """Collect target Python file plus local sibling modules imported by it."""
    files: list[Path] = []
    if target.is_file() and target.suffix == ".py":
        files.append(target.resolve())
        parent = target.resolve().parent
        try:
            tree = ast.parse(target.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        cand = parent / f"{alias.name.split('.')[0]}.py"
                        if cand.is_file() and cand.resolve() not in files:
                            files.append(cand.resolve())
                elif isinstance(node, ast.ImportFrom) and node.module:
                    cand = parent / f"{node.module.split('.')[0]}.py"
                    if cand.is_file() and cand.resolve() not in files:
                        files.append(cand.resolve())
        except (OSError, SyntaxError):
            pass
    elif target.is_dir():
        for py in sorted(target.resolve().glob("*.py")):
            files.append(py)
    return files


def _extract_traceback_tokens(ledger: list[TrialResult]) -> tuple[set[str], set[int]]:
    """Extract referenced symbol names and line numbers from failure tracebacks."""
    tokens: set[str] = set()
    lines: set[int] = set()
    for tr in ledger:
        tb = tr.first_failure_traceback or ""
        for m in re.finditer(r"line (\d+)", tb):
            lines.add(int(m.group(1)))
        for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\b", tb):
            tokens.add(m.group(1))
    return tokens, lines


def analyze_root_causes(
    target: Path,
    verdict: str,
    ledger: list[TrialResult],
    isolation: IsolationResult | None = None,
) -> list[RootCauseHypothesis]:
    """Correlate AST static cues with failure tracebacks and rank likely causes."""
    py_files = _collect_local_py_files(target)
    tb_tokens, _ = _extract_traceback_tokens(ledger)
    polluter_short = isolation.polluter.split(".")[-1] if isolation and isolation.polluter else ""
    victim_short = isolation.victim.split(".")[-1] if isolation and isolation.victim else ""

    raw_findings: list[tuple[int, RootCauseHypothesis]] = []

    for py_path in py_files:
        try:
            src = py_path.read_text(encoding="utf-8")
            tree = ast.parse(src)
        except (OSError, SyntaxError):
            continue

        # 1. Detect module-level mutable globals (dict/list/set)
        module_mutables: dict[str, int] = {}
        has_teardown_cleanup = False
        for node in tree.body:
            if isinstance(node, ast.Assign):
                if isinstance(node.value, (ast.Dict, ast.List, ast.Set)):
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name):
                            module_mutables[tgt.id] = node.lineno
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if isinstance(node.value, (ast.Dict, ast.List, ast.Set)):
                    module_mutables[node.target.id] = node.lineno
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name in ("tearDown", "setUp", "tearDownClass"):
                        has_teardown_cleanup = True

        # Check mutations of module_mutables or calls into helper modules
        mutated_globals: dict[str, list[tuple[str, int]]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Subscript) and isinstance(sub.ctx, ast.Store):
                        if isinstance(sub.value, ast.Name) and sub.value.id in module_mutables:
                            mutated_globals.setdefault(sub.value.id, []).append((node.name, sub.lineno))
                    elif isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                        if isinstance(sub.func.value, ast.Name) and sub.func.value.id in module_mutables:
                            if sub.func.attr in ("update", "append", "extend", "add", "setdefault", "pop"):
                                mutated_globals.setdefault(sub.func.value.id, []).append((node.name, sub.lineno))

        for gname, locs in mutated_globals.items():
            fn_names = {fn for fn, _ in locs}
            iso_match = bool(
                isolation
                and isolation.status == STATUS_PASS
                and (verdict == VERDICT_ORDER_POLLUTION or polluter_short or victim_short)
            )
            tb_match = gname in tb_tokens or any(fn in tb_tokens for fn in fn_names)
            score = 80 + (20 if iso_match else 0) + (10 if tb_match else 0)
            is_hyp = not (iso_match and tb_match)
            conf = "CORRELATED_WITH_ISOLATION" if not is_hyp else "HYPOTHESIS"
            raw_findings.append(
                (
                    score,
                    RootCauseHypothesis(
                        rank=0,
                        category="mutated_module_global",
                        confidence=conf,
                        is_hypothesis=is_hyp,
                        file_path=str(py_path),
                        line_number=module_mutables[gname],
                        symbol=gname,
                        evidence=(
                            f"Module-level mutable `{gname}` defined at line {module_mutables[gname]} "
                            f"is mutated in {', '.join(sorted(fn_names))}; "
                            f"tearDown/setUp present={has_teardown_cleanup}."
                        ),
                        repair_suggestion=(
                            f"Reset `{gname}` inside `setUp()`/`tearDown()` (or `addCleanup`), "
                            f"or instantiate a fresh object per test instead of sharing module state."
                        ),
                    ),
                )
            )

        # Also check test functions touching module helpers without setUp/tearDown cleanup
        if py_path.resolve() == target.resolve() and not has_teardown_cleanup and verdict == VERDICT_ORDER_POLLUTION:
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name == polluter_short:
                    raw_findings.append(
                        (
                            92,
                            RootCauseHypothesis(
                                rank=0,
                                category="missing_test_teardown_isolation",
                                confidence="HYPOTHESIS",
                                is_hypothesis=True,
                                file_path=str(py_path),
                                line_number=node.lineno,
                                symbol=node.name,
                                evidence=(
                                    f"Isolated polluter `{node.name}` (line {node.lineno}) runs without "
                                    f"a `setUp`/`tearDown` reset hook in `{py_path.name}`."
                                ),
                                repair_suggestion=(
                                    "Add `setUp()` / `tearDown()` (or `self.addCleanup(...)`) in the TestCase "
                                    "to restore shared state before and after each test."
                                ),
                            ),
                        )
                    )

        # 2. Detect unseeded random or hash-dependent set iteration/ordering
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                call_src = ast.unparse(node.func) if hasattr(ast, "unparse") else ""
                # list({...}) or tuple({...}) or next(iter({...}))
                if call_src in ("list", "tuple") and node.args and isinstance(node.args[0], (ast.Set, ast.SetComp)):
                    tb_hit = "IndexError" in tb_tokens or "AssertionError" in tb_tokens or verdict == VERDICT_SEED_SENSITIVE
                    score = 88 if tb_hit else 62
                    raw_findings.append(
                        (
                            score,
                            RootCauseHypothesis(
                                rank=0,
                                category="hash_order_set_iteration",
                                confidence="HYPOTHESIS",
                                is_hypothesis=True,
                                file_path=str(py_path),
                                line_number=node.lineno,
                                symbol=call_src,
                                evidence=(
                                    f"Converts unordered set literal/comprehension via `{call_src}(...)` "
                                    f"at line {node.lineno}; order varies with PYTHONHASHSEED."
                                ),
                                repair_suggestion=(
                                    "Replace `list({...})` / `tuple({...})` with `sorted({...})` or an explicit list/tuple."
                                ),
                            ),
                        )
                    )
                elif call_src == "hash":
                    raw_findings.append(
                        (
                            78 if verdict == VERDICT_SEED_SENSITIVE else 55,
                            RootCauseHypothesis(
                                rank=0,
                                category="pythonhashseed_dependency",
                                confidence="HYPOTHESIS",
                                is_hypothesis=True,
                                file_path=str(py_path),
                                line_number=node.lineno,
                                symbol="hash",
                                evidence=f"Uses built-in `hash(...)` at line {node.lineno}, which is salted per PYTHONHASHSEED.",
                                repair_suggestion="Use `hashlib.sha256` or deterministic keys instead of built-in `hash()`.",
                            ),
                        )
                    )
                elif call_src in ("random.random", "random.choice", "random.randint", "random.shuffle"):
                    raw_findings.append(
                        (
                            72 if verdict == VERDICT_SEED_SENSITIVE else 52,
                            RootCauseHypothesis(
                                rank=0,
                                category="unseeded_global_random",
                                confidence="HYPOTHESIS",
                                is_hypothesis=True,
                                file_path=str(py_path),
                                line_number=node.lineno,
                                symbol=call_src,
                                evidence=f"Calls global `{call_src}()` at line {node.lineno} without a dedicated seeded `random.Random(seed)`.",
                                repair_suggestion="Inject a local `rng = random.Random(0)` instance instead of mutating global `random` state.",
                            ),
                        )
                    )
                # 3. Temp dir / unclosed resource leaks
                elif call_src in ("tempfile.gettempdir", "tempfile.NamedTemporaryFile", "NamedTemporaryFile"):
                    raw_findings.append(
                        (
                            76 if verdict == VERDICT_TEMP_LEAK else 45,
                            RootCauseHypothesis(
                                rank=0,
                                category="temp_state_leak",
                                confidence="HYPOTHESIS",
                                is_hypothesis=True,
                                file_path=str(py_path),
                                line_number=node.lineno,
                                symbol=call_src,
                                evidence=f"Writes or resolves shared temp path via `{call_src}` at line {node.lineno}.",
                                repair_suggestion="Use `with tempfile.TemporaryDirectory() as tmp:` per test so temp state never leaks.",
                            ),
                        )
                    )
                # 4. datetime.now() / TZ boundary
                elif call_src in ("datetime.now", "datetime.datetime.now", "date.today", "datetime.date.today"):
                    raw_findings.append(
                        (
                            75 if verdict == VERDICT_TIME_TZ_SENSITIVE else 42,
                            RootCauseHypothesis(
                                rank=0,
                                category="time_or_tz_boundary",
                                confidence="HYPOTHESIS",
                                is_hypothesis=True,
                                file_path=str(py_path),
                                line_number=node.lineno,
                                symbol=call_src,
                                evidence=f"Reads wall-clock local time via `{call_src}()` at line {node.lineno}.",
                                repair_suggestion="Pass an explicit `datetime(..., tzinfo=timezone.utc)` clock/fixture instead of `datetime.now()`.",
                            ),
                        )
                    )

    # Deduplicate by (file_path, line_number, category) and rank descending
    seen: set[tuple[str, int, str]] = set()
    unique: list[tuple[int, RootCauseHypothesis]] = []
    for score, hyp in sorted(raw_findings, key=lambda x: (-x[0], x[1].file_path, x[1].line_number)):
        key = (hyp.file_path, hyp.line_number, hyp.category)
        if key not in seen:
            seen.add(key)
            unique.append((score, hyp))

    ranked: list[RootCauseHypothesis] = []
    for idx, (_, hyp) in enumerate(unique[:8], start=1):
        hyp.rank = idx
        ranked.append(hyp)
    return ranked


def generate_deterministic_repair(
    target: Path,
    hypotheses: list[RootCauseHypothesis],
    *,
    apply: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Build deterministic code repair suggestions and unified diff (rejecting @retry)."""
    if not target.is_file() or target.suffix != ".py":
        return {
            "target": str(target),
            "applied": False,
            "dry_run": dry_run,
            "diff": "",
            "notes": "Target is not a single Python file; inspect hypotheses for manual edits.",
            "rejected_bandaids": ["@retry", "pytest-rerunfailures", "flaky(max_runs=...)"],
        }

    orig = target.read_text(encoding="utf-8")
    updated = orig

    # 1. Replace list({...}) -> sorted({...}) deterministically
    updated = re.sub(r"\blist\((\{[^}]+\})\)", r"sorted(\1)", updated)

    # 2. If target or imported local module exposes reset_cache()/clear_cache() and TestCase lacks setUp/tearDown, inject clean hooks
    sibling_sources = [p.read_text(encoding="utf-8") for p in _collect_local_py_files(target) if p.is_file()]
    combined_src = "\n".join(sibling_sources)
    if ("reset_cache" in combined_src or "clear_cache" in combined_src) and "def setUp(" not in orig and "class Test" in orig:
        if "import app_cache" in orig:
            reset_call = "app_cache.reset_cache()"
        elif "def clear_cache" in combined_src:
            reset_call = "clear_cache()"
        else:
            reset_call = "reset_cache()"
        lines = updated.splitlines(keepends=True)
        new_lines: list[str] = []
        inserted = False
        for line in lines:
            new_lines.append(line)
            if not inserted and re.match(r"^class\s+\w+\(.*TestCase.*\):", line):
                new_lines.append("    def setUp(self) -> None:\n")
                new_lines.append(f"        {reset_call}\n\n")
                new_lines.append("    def tearDown(self) -> None:\n")
                new_lines.append(f"        {reset_call}\n\n")
                inserted = True
        updated = "".join(new_lines)

    diff_lines = list(
        difflib.unified_diff(
            orig.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=f"a/{target.name}",
            tofile=f"b/{target.name}",
        )
    )
    diff_text = "".join(diff_lines)
    applied = False
    if apply and not dry_run and diff_text:
        target.write_text(updated, encoding="utf-8")
        applied = True

    return {
        "target": str(target),
        "applied": applied,
        "dry_run": dry_run,
        "has_changes": bool(diff_text),
        "diff": diff_text,
        "notes": (
            "Deterministic repair diff generated without @retry band-aids."
            if diff_text
            else "No automatic AST pattern rewrite matched; follow ranked HYPOTHESIS repair steps."
        ),
        "rejected_bandaids": ["@retry", "pytest-rerunfailures", "flaky(max_runs=...)"],
    }


def render_terminal(
    report: FlakeReport,
    *,
    verbose: bool = False,
    quiet: bool = False,
) -> str:
    """Render terminal investigative dispatch."""
    if quiet:
        iso_txt = ""
        if report.isolation and report.isolation.polluter and report.isolation.victim:
            iso_txt = f" | Pair: {report.isolation.polluter.split('.')[-1]} -> {report.isolation.victim.split('.')[-1]}"
        return (
            f"{ALIAS}: {Path(report.target).name} | {report.verdict} | "
            f"{report.pass_count} PASS, {report.fail_count} FAIL, {report.not_run_count} NOT_RUN | "
            f"Wilson 95% fail CI [{report.wilson_fail_rate_lower:.1%}, {report.wilson_fail_rate_upper:.1%}]"
            f"{iso_txt}\n"
        )

    lines: list[str] = [
        f"{PROJECT_NAME} ({ALIAS} v{VERSION}) -- Investigative Desk Dispatch",
        f"Target   : {report.target} [runner={report.runner}, tests={len(report.discovered_tests)}]",
        f"Verdict  : [{report.verdict}]",
        f"Headline : {report.verdict_headline}",
        f'Press Note: "{report.reporter_note}"',
        (
            f"Trials   : {report.executed_trials}/{report.total_trials} executed "
            f"(PASS={report.pass_count}, FAIL={report.fail_count}, WARNING={report.warning_count}, "
            f"NOT_RUN={report.not_run_count}, UNKNOWN={report.unknown_count})"
        ),
        (
            f"Fail Rate: Wilson 95% CI [{report.wilson_fail_rate_lower:.1%}, "
            f"{report.wilson_fail_rate_upper:.1%}] | Budget cap: max_runs={report.max_runs}, {report.budget_sec:.1f}s"
        ),
        "",
        "Factor Variation Matrix:",
    ]

    for exp in report.experiments:
        tag = f"[{exp.status:<7}]"
        lines.append(
            f"  {tag} {exp.factor_name:<18} | pass={exp.pass_count} fail={exp.fail_count} "
            f"not_run={exp.not_run_count} | {exp.summary}"
        )
        if verbose:
            for tr in exp.trials:
                fail_info = f" -> FAIL({tr.first_failure_node.split('.')[-1]})" if tr.first_failure_node else ""
                lines.append(
                    f"            {tr.trial_id} [{tr.status:<7}] {tr.factor_value} ({tr.duration_sec:.3f}s){fail_info}"
                )

    if report.isolation and (report.isolation.polluter or report.isolation.notes):
        lines.extend(["", "Order Isolation (ddmin):"])
        iso = report.isolation
        lines.append(f"  Status  : [{iso.status}] {iso.notes}")
        if iso.minimal_sequence:
            lines.append(f"  Minimal : {' -> '.join(n.split('.')[-1] for n in iso.minimal_sequence)}")
        if iso.receipt_path:
            lines.append(f"  Receipt : {iso.receipt_path}")
        if verbose and iso.repro_command:
            lines.append(f"  Repro   : {' '.join(iso.repro_command)}")

    if report.hypotheses:
        lines.extend(["", "Ranked Root-Cause Leads:"])
        for h in report.hypotheses:
            tag = "HYPOTHESIS" if h.is_hypothesis else h.confidence
            lines.append(
                f"  #{h.rank} [{tag}] {h.category} at {Path(h.file_path).name}:{h.line_number} ({h.symbol})"
            )
            lines.append(f"     Evidence : {h.evidence}")
            lines.append(f"     Fix      : {h.repair_suggestion}")
            lines.append(f"     Policy   : {h.rejected_bandaid}")

    if report.verification_summary:
        vs = report.verification_summary
        lines.extend(["", "Pre/Post Verification Matrix:"])
        lines.append(f"  {json.dumps(vs)}")

    lines.extend(["", f"Disclaimer: {report.disclaimer}"])
    return "\n".join(lines) + "\n"


def render_json(report: FlakeReport) -> str:
    """Render machine-readable JSON investigative report."""
    return json.dumps(report.to_dict(), indent=2) + "\n"


def render_markdown(report: FlakeReport) -> str:
    """Render Markdown investigative report for PRs and lab notes."""
    lines = [
        f"# {PROJECT_NAME} (`{ALIAS}`) Investigative Report",
        "",
        f"- **Target**: `{report.target}` (`{report.runner}`, {len(report.discovered_tests)} tests)",
        f"- **Verdict**: **{report.verdict}**",
        f"- **Headline**: {report.verdict_headline}",
        f"- **Observed Trials**: {report.executed_trials}/{report.total_trials} "
        f"({report.pass_count} PASS, {report.fail_count} FAIL, {report.not_run_count} NOT_RUN, {report.unknown_count} UNKNOWN)",
        f"- **Observed Failure Rate (95% Wilson CI)**: `[{report.wilson_fail_rate_lower:.1%}, {report.wilson_fail_rate_upper:.1%}]`",
        "",
        "## Factor Variation Experiments",
        "",
        "| Factor | Status | Pass | Fail | Not Run | Summary |",
        "| --- | --- | ---: | ---: | ---: | --- |",
    ]
    for exp in report.experiments:
        summary_esc = exp.summary.replace("|", "\\|")
        lines.append(
            f"| `{exp.factor_name}` | **{exp.status}** | {exp.pass_count} | {exp.fail_count} | "
            f"{exp.not_run_count} | {summary_esc} |"
        )

    if report.isolation and report.isolation.minimal_sequence:
        iso = report.isolation
        lines.extend(
            [
                "",
                "## Minimal Order-Dependent Pair (`ddmin`)",
                "",
                f"- **Polluter**: `{iso.polluter}`",
                f"- **Victim**: `{iso.victim}`",
                f"- **Sequence**: `{' -> '.join(iso.minimal_sequence)}`",
                f"- **Receipt**: `{iso.receipt_path or '(not written)'}`",
            ]
        )

    if report.hypotheses:
        lines.extend(["", "## Ranked Root-Cause Hypotheses", ""])
        for h in report.hypotheses:
            badge = "HYPOTHESIS" if h.is_hypothesis else h.confidence
            lines.append(
                f"{h.rank}. **[{badge}] `{h.category}`** (`{Path(h.file_path).name}:{h.line_number}`, `{h.symbol}`): "
                f"{h.evidence} **Deterministic fix**: {h.repair_suggestion} *{h.rejected_bandaid}*"
            )

    lines.extend(["", f"> **Statistical boundary**: {report.disclaimer}"])
    return "\n".join(lines) + "\n"


def render_html_gazette(report: FlakeReport) -> str:
    """Render offline dark-mode HTML Investigative Flake Gazette."""
    v_color = "#10B981" if report.verdict == VERDICT_CONSISTENT_PASS else (
        "#F59E0B" if report.verdict == VERDICT_INCONCLUSIVE else "#EF4444"
    )

    exp_cards: list[str] = []
    for exp in report.experiments:
        st_cls = exp.status.lower().replace("_", "-")
        exp_cards.append(
            f'<div class="card exp {st_cls}">'
            f'<div class="row-top"><span class="badge {st_cls}">{html.escape(exp.status)}</span>'
            f'<strong>{html.escape(exp.factor_name)}</strong>'
            f'<span class="counts">{exp.pass_count}P / {exp.fail_count}F / {exp.not_run_count}NR</span></div>'
            f'<p>{html.escape(exp.summary)}</p>'
            f'<div class="ci">Wilson 95% fail CI: [{exp.wilson_lower:.1%}, {exp.wilson_upper:.1%}]</div>'
            f'</div>'
        )

    iso_html = ""
    if report.isolation and (report.isolation.minimal_sequence or report.isolation.notes):
        iso = report.isolation
        seq_pills = " <span class='arrow'>&rarr;</span> ".join(
            f"<code>{html.escape(n.split('.')[-1])}</code>" for n in iso.minimal_sequence
        )
        cmd_str = " ".join(iso.repro_command)
        iso_html = (
            f'<section class="crime-box">'
            f'<h2>Crime-Scene Isolation (<code>ddmin</code>)</h2>'
            f'<p>{html.escape(iso.notes)}</p>'
            f'<div class="chain">{seq_pills}</div>'
            f'<pre><code>{html.escape(cmd_str)}</code></pre>'
            f'</section>'
        )

    hyp_cards: list[str] = []
    for h in report.hypotheses:
        badge = "HYPOTHESIS" if h.is_hypothesis else h.confidence
        hyp_cards.append(
            f'<div class="card hyp">'
            f'<div class="row-top"><span class="badge warning">#{h.rank} {html.escape(badge)}</span>'
            f'<strong>{html.escape(h.category)}</strong>'
            f'<span class="counts">{html.escape(Path(h.file_path).name)}:{h.line_number}</span></div>'
            f'<p><strong>Evidence:</strong> {html.escape(h.evidence)}</p>'
            f'<p class="fix"><strong>Deterministic Repair:</strong> {html.escape(h.repair_suggestion)}</p>'
            f'<p class="rejected">{html.escape(h.rejected_bandaid)}</p>'
            f'</div>'
        )
    if not hyp_cards:
        hyp_cards.append('<div class="card"><p>No static pollution or nondeterminism cues flagged in target AST.</p></div>')

    ledger_rows: list[str] = []
    for tr in report.trial_ledger:
        st_cls = tr.status.lower().replace("_", "-")
        order_short = " -> ".join(n.split(".")[-1] for n in tr.test_order[:4])
        if len(tr.test_order) > 4:
            order_short += f" (+{len(tr.test_order) - 4})"
        fail_cell = html.escape(tr.first_failure_node.split(".")[-1]) if tr.first_failure_node else "-"
        ledger_rows.append(
            f'<tr class="trow" data-status="{html.escape(tr.status)}">'
            f'<td><code>{html.escape(tr.trial_id)}</code></td>'
            f'<td><span class="badge {st_cls}">{html.escape(tr.status)}</span></td>'
            f'<td>{html.escape(tr.factor_name)}</td>'
            f'<td><code>{html.escape(tr.factor_value)}</code></td>'
            f'<td><code>{html.escape(order_short)}</code></td>'
            f'<td>{tr.duration_sec:.3f}s</td>'
            f'<td><code>{fail_cell}</code></td>'
            f'</tr>'
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{PROJECT_NAME} -- Investigative Flake Gazette</title>
<style>
  :root {{
    --bg: #0b0f17; --paper: #131a26; --card: #1a2333; --border: #2b384e;
    --newsprint: #f3ebd9; --ice: #86c9ed; --press: #e9a26b; --muted: #94a3b8;
    --pass: #10b981; --fail: #ef4444; --warning: #f59e0b; --not-run: #64748b; --unknown: #a855f7;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: #e2e8f0; line-height: 1.5; }}
  header {{ background: #0f1521; border-bottom: 2px solid var(--press); padding: 24px 32px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 18px; }}
  .masthead h1 {{ margin: 0; font-family: Georgia, serif; letter-spacing: 0.04em; color: var(--newsprint); font-size: 1.75rem; text-transform: uppercase; }}
  .masthead .tagline {{ margin: 4px 0 0; color: var(--ice); font-style: italic; font-size: 0.95rem; }}
  .masthead .meta {{ margin: 6px 0 0; color: var(--muted); font-size: 0.84rem; }}
  .verdict-box {{ background: var(--paper); border: 1px solid {v_color}; border-radius: 10px; padding: 12px 20px; max-width: 460px; }}
  .verdict-tag {{ font-family: ui-monospace, monospace; font-weight: 800; color: {v_color}; font-size: 0.96rem; }}
  main {{ max-width: 1240px; margin: 0 auto; padding: 24px 32px 60px; }}
  .stats {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 22px; }}
  .stat {{ background: var(--paper); border: 1px solid var(--border); border-radius: 10px; padding: 12px 16px; }}
  .stat .num {{ font-size: 1.6rem; font-weight: 800; color: var(--newsprint); }}
  .stat .lbl {{ font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em; }}
  h2 {{ font-family: Georgia, serif; color: var(--newsprint); border-bottom: 1px solid var(--border); padding-bottom: 6px; margin-top: 26px; }}
  .grid-2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 14px; }}
  .card {{ background: var(--paper); border: 1px solid var(--border); border-left: 4px solid var(--border); border-radius: 8px; padding: 14px 16px; }}
  .card.fail {{ border-left-color: var(--fail); }} .card.pass {{ border-left-color: var(--pass); }}
  .card.warning {{ border-left-color: var(--warning); }} .card.not-run {{ border-left-color: var(--not-run); }}
  .row-top {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 6px; }}
  .counts {{ margin-left: auto; font-size: 0.8rem; color: var(--muted); font-family: ui-monospace, monospace; }}
  .ci {{ font-size: 0.8rem; color: var(--ice); font-family: ui-monospace, monospace; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 0.72rem; font-weight: 800; background: var(--card); }}
  .badge.pass {{ color: var(--pass); }} .badge.fail {{ color: var(--fail); }}
  .badge.warning {{ color: var(--warning); }} .badge.not-run {{ color: var(--muted); }} .badge.unknown {{ color: var(--unknown); }}
  .crime-box {{ background: #161d2b; border: 1px solid var(--press); border-radius: 10px; padding: 16px 18px; margin: 20px 0; }}
  .chain {{ margin: 10px 0; font-size: 0.95rem; }}
  .chain code {{ background: #0b0f17; padding: 4px 8px; border-radius: 5px; border: 1px solid var(--border); color: var(--newsprint); }}
  .arrow {{ color: var(--press); font-weight: 800; margin: 0 6px; }}
  pre {{ background: #070a10; border: 1px solid var(--border); padding: 10px 12px; border-radius: 8px; overflow-x: auto; font-size: 0.8rem; color: var(--ice); }}
  .fix {{ color: #6ee7b7; font-size: 0.88rem; }}
  .rejected {{ color: #fca5a5; font-size: 0.82rem; font-weight: 600; }}
  .filters {{ display: flex; gap: 8px; flex-wrap: wrap; margin: 12px 0; }}
  .filters button {{ background: var(--card); color: #e2e8f0; border: 1px solid var(--border); padding: 6px 13px; border-radius: 999px; cursor: pointer; font-weight: 600; font-size: 0.82rem; }}
  .filters button.active {{ border-color: var(--ice); color: var(--ice); background: #0f2538; }}
  table {{ width: 100%; border-collapse: collapse; background: var(--paper); border-radius: 8px; overflow: hidden; font-size: 0.85rem; }}
  th, td {{ padding: 9px 11px; border-bottom: 1px solid var(--border); text-align: left; }}
  th {{ background: var(--card); color: var(--newsprint); }}
  .hidden {{ display: none !important; }}
  footer {{ margin-top: 30px; padding: 14px 16px; background: #101622; border: 1px solid var(--border); border-radius: 8px; color: var(--muted); font-size: 0.84rem; }}
</style>
</head>
<body>
<header>
  <div class="masthead">
    <h1>The Investigative Flake Gazette</h1>
    <p class="tagline">Your tests aren't random. They're hiding something.</p>
    <p class="meta">Target: <code>{html.escape(report.target)}</code> | Runner: <strong>{html.escape(report.runner)}</strong> | Edition: {html.escape(report.timestamp)}</p>
  </div>
  <div class="verdict-box">
    <div class="verdict-tag">{html.escape(report.verdict)}</div>
    <div style="font-size:0.9rem;margin-top:4px;">{html.escape(report.verdict_headline)}</div>
    <div style="font-size:0.8rem;color:var(--muted);font-style:italic;margin-top:4px;">"{html.escape(report.reporter_note)}"</div>
  </div>
</header>
<main>
  <section class="stats">
    <div class="stat"><div class="num">{report.executed_trials}/{report.total_trials}</div><div class="lbl">Executed Trials</div></div>
    <div class="stat"><div class="num" style="color:var(--pass)">{report.pass_count}</div><div class="lbl">PASS</div></div>
    <div class="stat"><div class="num" style="color:var(--fail)">{report.fail_count}</div><div class="lbl">FAIL</div></div>
    <div class="stat"><div class="num" style="color:var(--muted)">{report.not_run_count}</div><div class="lbl">NOT_RUN</div></div>
    <div class="stat"><div class="num" style="color:var(--ice)">[{report.wilson_fail_rate_lower:.0%}, {report.wilson_fail_rate_upper:.0%}]</div><div class="lbl">95% Wilson Fail CI</div></div>
  </section>

  <h2>Factor Variation Matrix</h2>
  <div class="grid-2">{''.join(exp_cards)}</div>

  {iso_html}

  <h2>Root-Cause Leads (Hypotheses &amp; Deterministic Repairs)</h2>
  <div class="grid-2">{''.join(hyp_cards)}</div>

  <h2>Complete Trial Ledger</h2>
  <div class="filters">
    <button class="active" onclick="filterTrials('ALL', this)">All ({report.total_trials})</button>
    <button onclick="filterTrials('FAIL', this)">FAIL ({report.fail_count})</button>
    <button onclick="filterTrials('PASS', this)">PASS ({report.pass_count})</button>
    <button onclick="filterTrials('WARNING', this)">WARNING ({report.warning_count})</button>
    <button onclick="filterTrials('NOT_RUN', this)">NOT_RUN ({report.not_run_count})</button>
    <button onclick="filterTrials('UNKNOWN', this)">UNKNOWN ({report.unknown_count})</button>
  </div>
  <table>
    <thead><tr><th>ID</th><th>Status</th><th>Factor</th><th>Variation</th><th>Order</th><th>Duration</th><th>First Failure</th></tr></thead>
    <tbody>{''.join(ledger_rows)}</tbody>
  </table>

  <footer><strong>Statistical Honesty Notice:</strong> {html.escape(report.disclaimer)}</footer>
</main>
<script>
function filterTrials(status, btn) {{
  document.querySelectorAll('.filters button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('tr.trow').forEach(row => {{
    row.classList.toggle('hidden', status !== 'ALL' && row.dataset.status !== status);
  }});
}}
</script>
</body>
</html>
"""
