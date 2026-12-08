"""Deterministic delta-debugging (ddmin) sequence minimizer and replay receipt handler."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import (
    IsolationResult,
    STATUS_FAIL,
    STATUS_NOT_RUN,
    STATUS_PASS,
    STATUS_UNKNOWN,
    TrialResult,
)
from .trial_runner import (
    HARNESS_PATH,
    TrialRunner,
    discover_tests,
    resolve_runner,
    sanitize_env_for_receipt,
)


def _split_chunks(seq: list[str], n: int) -> list[list[str]]:
    """Split seq into n balanced contiguous non-empty chunks."""
    if n <= 1 or len(seq) <= 1:
        return [list(seq)]
    n = min(n, len(seq))
    k, rem = divmod(len(seq), n)
    chunks: list[list[str]] = []
    idx = 0
    for i in range(n):
        size = k + (1 if i < rem else 0)
        if size > 0:
            chunks.append(seq[idx : idx + size])
            idx += size
    return chunks


def _ddmin_polluters(
    candidates: list[str],
    victim: str,
    oracle,
) -> list[str]:
    """Zeller-Hildebrandt ddmin isolating minimal prefix P such that P + [victim] fails."""
    if not candidates:
        return []
    current = list(candidates)
    n = 2
    while len(current) >= 2:
        chunks = _split_chunks(current, n)
        reduced = False

        # Try individual chunks first (faster convergence to 1 polluter)
        for chunk in chunks:
            if oracle(chunk + [victim]):
                current = list(chunk)
                n = 2
                reduced = True
                break
        if reduced:
            continue

        # Try complements
        if len(chunks) > 2:
            for i in range(len(chunks)):
                complement = [item for j, ch in enumerate(chunks) if j != i for item in ch]
                if complement and oracle(complement + [victim]):
                    current = complement
                    n = max(n - 1, 2)
                    reduced = True
                    break
        if reduced:
            continue

        if n >= len(current):
            break
        n = min(len(current), n * 2)

    return current


def build_repro_command(target: Path, runner_name: str, sequence: list[str]) -> list[str]:
    """Construct exact deterministic CLI command for reproducing a minimal sequence."""
    resolved = target.resolve()
    if runner_name == "pytest":
        return [sys.executable, "-m", "pytest", "-q", "--tb=short", *sequence]
    return [
        sys.executable,
        str(HARNESS_PATH),
        "--target",
        str(resolved),
        "--nodes",
        *sequence,
    ]


def isolate_order_dependency(
    runner: TrialRunner,
    failing_sequence: list[str],
    victim: str,
    *,
    env_overrides: dict[str, str] | None = None,
    receipt_path: Path | None = None,
    dry_run: bool = False,
) -> tuple[IsolationResult, list[TrialResult]]:
    """Isolate minimal [polluter, victim] sequence via ddmin and write replay_receipt.json."""
    env_ov = dict(env_overrides or {"PYTHONHASHSEED": "0", "TZ": "UTC"})
    trials: list[TrialResult] = []
    cache: dict[tuple[str, ...], bool] = {}

    def _run_sequence(seq: list[str], label: str) -> TrialResult:
        tr = runner.run_trial(
            probe_name="ddmin_isolation",
            factor_name="ddmin_step",
            factor_value=label,
            test_order=seq,
            env_overrides=env_ov,
            temp_mode="isolated",
        )
        trials.append(tr)
        return tr

    def _victim_fails(seq: list[str]) -> bool:
        key = tuple(seq)
        if key in cache:
            return cache[key]
        if not runner.has_budget():
            cache[key] = False
            return False
        tr = _run_sequence(seq, f"ddmin-len-{len(seq)}")
        failed = (tr.status == STATUS_FAIL) and (
            victim in tr.failing_nodes or tr.first_failure_node == victim
        )
        cache[key] = failed
        return failed

    # 1. Confirm victim passes solo
    solo_tr = _run_sequence([victim], f"solo-verify:{victim}")
    solo_passes = solo_tr.status == STATUS_PASS

    # 2. Confirm baseline sequence up to victim fails
    if victim in failing_sequence:
        v_idx = failing_sequence.index(victim)
        prefix_and_victim = failing_sequence[: v_idx + 1]
    else:
        prefix_and_victim = [*failing_sequence, victim]

    base_failed = _victim_fails(prefix_and_victim)
    if not base_failed or not solo_passes:
        reason = (
            "Could not confirm both baseline failure and victim solo pass within budget."
            if runner.budget_exhausted
            else f"Order isolation precondition unmet (baseline_fail={base_failed}, solo_pass={solo_passes})."
        )
        return (
            IsolationResult(
                status=STATUS_NOT_RUN if runner.budget_exhausted else STATUS_UNKNOWN,
                minimal_sequence=prefix_and_victim,
                victim=victim,
                steps_evaluated=len(trials),
                baseline_fail_confirmed=base_failed,
                victim_solo_pass_confirmed=solo_passes,
                notes=reason,
            ),
            trials,
        )

    candidates = [node for node in prefix_and_victim if node != victim]
    minimal_polluters = _ddmin_polluters(candidates, victim, _victim_fails)
    minimal_seq = [*minimal_polluters, victim]
    polluter = minimal_polluters[0] if len(minimal_polluters) == 1 else ", ".join(minimal_polluters)

    repro_cmd = build_repro_command(runner.target, runner.runner, minimal_seq)
    sanitized_env = sanitize_env_for_receipt(env_ov)

    receipt_str = ""
    if receipt_path is not None:
        receipt_str = str(receipt_path)
        if not dry_run:
            receipt_data = {
                "schema_version": "1.0",
                "tool": "flakehunt",
                "target": str(runner.target),
                "runner": runner.runner,
                "minimal_sequence": minimal_seq,
                "polluter": polluter,
                "victim": victim,
                "baseline_fail_confirmed": True,
                "victim_solo_pass_confirmed": True,
                "steps_evaluated": len(trials),
                "repro_command": repro_cmd,
                "repro_env": sanitized_env,
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            receipt_path.write_text(json.dumps(receipt_data, indent=2) + "\n", encoding="utf-8")

    return (
        IsolationResult(
            status=STATUS_PASS,
            minimal_sequence=minimal_seq,
            polluter=polluter,
            victim=victim,
            steps_evaluated=len(trials),
            baseline_fail_confirmed=True,
            victim_solo_pass_confirmed=True,
            receipt_path=receipt_str,
            repro_command=repro_cmd,
            repro_env=sanitized_env,
            notes=(
                f"Isolated {len(prefix_and_victim)} tests down to {len(minimal_seq)} "
                f"([{polluter} -> {victim}])."
            ),
        ),
        trials,
    )


def find_and_isolate(
    target: Path,
    *,
    runner_name: str = "auto",
    max_runs: int = 24,
    budget_sec: float = 30.0,
    seed: int = 0,
    receipt_path: Path | None = None,
    dry_run: bool = False,
) -> tuple[IsolationResult, list[TrialResult], list[str], str]:
    """Standalone helper for `flakehunt isolate TARGET`."""
    target = target.resolve()
    resolved_runner = resolve_runner(target, runner_name)
    discovered, err = discover_tests(target, runner=resolved_runner)
    if err or not discovered:
        return (
            IsolationResult(
                status=STATUS_UNKNOWN,
                notes=err or "No tests discovered.",
            ),
            [],
            [],
            resolved_runner,
        )

    runner = TrialRunner(target, runner=resolved_runner, max_runs=max_runs, budget_sec=budget_sec)
    trials: list[TrialResult] = []
    try:
        env = {"PYTHONHASHSEED": str(seed), "TZ": "UTC"}
        orders = [("forward", discovered)]
        if len(discovered) > 1:
            orders.append(("reversed", list(reversed(discovered))))

        failing_tr: TrialResult | None = None
        for label, order in orders:
            tr = runner.run_trial(
                probe_name="isolate_scan",
                factor_name="execution_order",
                factor_value=label,
                test_order=order,
                env_overrides=env,
                temp_mode="isolated",
            )
            trials.append(tr)
            if tr.status == STATUS_FAIL and tr.first_failure_node and failing_tr is None:
                failing_tr = tr

        if failing_tr is None:
            return (
                IsolationResult(
                    status=STATUS_PASS,
                    notes="No failing order observed during isolation scan.",
                ),
                trials,
                discovered,
                resolved_runner,
            )

        iso, iso_trials = isolate_order_dependency(
            runner,
            failing_tr.test_order,
            failing_tr.first_failure_node,
            env_overrides=env,
            receipt_path=receipt_path,
            dry_run=dry_run,
        )
        trials.extend(iso_trials)
        return iso, trials, discovered, resolved_runner
    finally:
        runner.close()


def replay_from_receipt(
    receipt_path: Path,
    *,
    budget_sec: float = 15.0,
) -> dict[str, Any]:
    """Execute a saved replay_receipt.json and verify whether the flake reproduces."""
    if not receipt_path.is_file():
        raise FileNotFoundError(f"Replay receipt not found: {receipt_path}")
    data = json.loads(receipt_path.read_text(encoding="utf-8"))
    target = Path(data["target"])
    runner_name = str(data.get("runner", "unittest"))
    seq = list(data.get("minimal_sequence", []))
    env_ov = sanitize_env_for_receipt(dict(data.get("repro_env", {})))
    victim = str(data.get("victim", ""))

    if not target.exists():
        # Attempt resolution relative to receipt directory
        rel_cand = receipt_path.resolve().parent / target.name
        if rel_cand.exists():
            target = rel_cand

    runner = TrialRunner(target, runner=runner_name, max_runs=3, budget_sec=budget_sec)
    try:
        seq_trial = runner.run_trial(
            probe_name="receipt_replay",
            factor_name="replay_sequence",
            factor_value=" -> ".join(seq),
            test_order=seq,
            env_overrides=env_ov,
            temp_mode="isolated",
        )
        solo_trial = None
        if victim:
            solo_trial = runner.run_trial(
                probe_name="receipt_replay_solo",
                factor_name="replay_solo",
                factor_value=f"solo:{victim}",
                test_order=[victim],
                env_overrides=env_ov,
                temp_mode="isolated",
            )
    finally:
        runner.close()

    reproduced = seq_trial.status == STATUS_FAIL and (
        not victim or victim in seq_trial.failing_nodes or seq_trial.first_failure_node == victim
    )
    solo_passed = solo_trial.status == STATUS_PASS if solo_trial else None

    return {
        "receipt_path": str(receipt_path),
        "target": str(target),
        "runner": runner_name,
        "minimal_sequence": seq,
        "polluter": data.get("polluter", ""),
        "victim": victim,
        "repro_env": env_ov,
        "reproduced": reproduced,
        "solo_passed": solo_passed,
        "sequence_trial": seq_trial,
        "solo_trial": solo_trial,
    }
