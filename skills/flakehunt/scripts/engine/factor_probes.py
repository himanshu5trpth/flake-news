"""One-factor-at-a-time test variation probes and Wilson confidence bounds."""

from __future__ import annotations

import math
import random
from typing import Any

from .junit_input import junit_case_key
from .models import (
    FactorExperiment,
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
)
from .trial_runner import TrialRunner

SEED_PROBE_VALUES = ("0", "1", "2", "7", "42", "1337")
TZ_PROBE_VALUES = ("UTC", "America/New_York", "Asia/Tokyo", "Pacific/Kiritimati")


def wilson_interval(failures: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Compute 95% Wilson score confidence interval for failure rate in [0.0, 1.0]."""
    if total <= 0:
        return (0.0, 1.0)
    f = max(0, min(failures, total))
    n = float(total)
    p = f / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)) / denom
    lo = max(0.0, round(center - margin, 4))
    hi = min(1.0, round(center + margin, 4))
    return (lo, hi)


def _summarize_trials(
    factor_name: str,
    trials: list[TrialResult],
    *,
    differential_observed: bool,
    summary_pass: str,
    summary_fail: str,
    summary_warning: str = "",
) -> FactorExperiment:
    pass_c = sum(1 for t in trials if t.status == STATUS_PASS)
    fail_c = sum(1 for t in trials if t.status == STATUS_FAIL)
    warn_c = sum(1 for t in trials if t.status == STATUS_WARNING)
    not_run_c = sum(1 for t in trials if t.status == STATUS_NOT_RUN)
    unk_c = sum(1 for t in trials if t.status == STATUS_UNKNOWN)
    executed = pass_c + fail_c + warn_c
    lo, hi = wilson_interval(fail_c, executed)

    if differential_observed or (fail_c > 0 and pass_c > 0):
        status = STATUS_FAIL
        summary = summary_fail
    elif unk_c > 0 and executed == 0:
        status = STATUS_UNKNOWN
        summary = f"All {unk_c} probe trial(s) ended UNKNOWN (timeout or runner error)."
    elif executed == 0 and not_run_c > 0:
        status = STATUS_NOT_RUN
        summary = f"No trials executed within remaining budget ({not_run_c} NOT_RUN)."
    elif fail_c > 0 and pass_c == 0:
        status = STATUS_WARNING if summary_warning else STATUS_FAIL
        summary = summary_warning or summary_fail
    elif not_run_c > 0:
        status = STATUS_WARNING
        summary = f"{summary_pass} ({not_run_c} planned trial(s) skipped at budget cap)."
    else:
        status = STATUS_PASS
        summary = summary_pass

    return FactorExperiment(
        factor_name=factor_name,
        status=status,
        summary=summary,
        trials=trials,
        pass_count=pass_c,
        fail_count=fail_c,
        warning_count=warn_c,
        not_run_count=not_run_c,
        unknown_count=unk_c,
        wilson_lower=lo,
        wilson_upper=hi,
        differential_observed=differential_observed,
    )


def run_factor_matrix(
    runner: TrialRunner,
    discovered_tests: list[str],
    *,
    base_seed: int = 0,
    include_repeats: bool = True,
    priority_victims: list[str] | None = None,
) -> dict[str, Any]:
    """Run controlled one-factor-at-a-time variation matrix and collect every trial."""
    ledger: list[TrialResult] = []
    experiments: list[FactorExperiment] = []
    detected_factors: list[str] = []

    base_seed_str = str(base_seed)
    forward_order = list(discovered_tests)
    reversed_order = list(reversed(discovered_tests))
    rng1 = random.Random(base_seed + 11)
    shuf1 = list(discovered_tests)
    rng1.shuffle(shuf1)
    if shuf1 == forward_order and len(shuf1) > 1:
        shuf1 = forward_order[1:] + forward_order[:1]

    rng2 = random.Random(base_seed + 29)
    shuf2 = list(discovered_tests)
    rng2.shuffle(shuf2)
    if (shuf2 == forward_order or shuf2 == shuf1) and len(shuf2) > 2:
        shuf2 = [forward_order[-1], *forward_order[:-1]]

    # ------------------------------------------------------------------
    # Factor 1: Execution Order (seed=base_seed, temp=isolated, TZ=UTC)
    # ------------------------------------------------------------------
    order_variants: list[tuple[str, list[str]]] = [("forward", forward_order)]
    if len(discovered_tests) > 1:
        order_variants.append(("reversed", reversed_order))
        order_variants.append((f"shuffled-seed-{base_seed + 11}", shuf1))
        if len(discovered_tests) > 2:
            order_variants.append((f"shuffled-seed-{base_seed + 29}", shuf2))

    order_trials: list[TrialResult] = []
    solo_checks_done: set[str] = set()
    base_env = {"PYTHONHASHSEED": base_seed_str, "TZ": "UTC"}

    def run_order(label: str, order: list[str], *, probe_name: str = "order_probe") -> TrialResult:
        tr = runner.run_trial(
            probe_name=probe_name,
            factor_name="execution_order",
            factor_value=label,
            test_order=order,
            env_overrides=base_env,
            temp_mode="isolated",
        )
        order_trials.append(tr)
        ledger.append(tr)
        return tr

    def check_solo(victim: str, label: str) -> None:
        solo_checks_done.add(victim)
        run_order(f"{label}:{victim}", [victim], probe_name="order_solo_check")

    # Intersect again at the scheduling boundary. Run the first hint solo before
    # the normal forward trial, then use that same forward trial for every hint.
    priority_set = set(priority_victims or ())
    priority = [node for node in dict.fromkeys(discovered_tests) if node in priority_set]
    if len(discovered_tests) < 2:
        priority = []
    if priority:
        check_solo(priority[0], "junit-solo")

    multi_trials: list[TrialResult] = []
    for label, order in order_variants:
        multi_trials.append(run_order(label, order))
        if label == "forward":
            for victim in priority[1:]:
                if not runner.has_budget():
                    break
                check_solo(victim, "junit-solo")

    # For a JUnit-guided investigation, use the discovered ID even if the
    # local pytest adapter reports a classname/name pair for this trial.
    def observed_victim(trial: TrialResult) -> str:
        node = trial.first_failure_node
        if not priority or node in trial.test_order:
            return node
        if trial.runner == "pytest":
            matches = [n for n in trial.test_order if "::".join(junit_case_key(n, "pytest")) == node]
            if len(matches) == 1:
                return matches[0]
        return ""

    # If a multi-test sequence failed on a victim, run that victim solo to prove order-dependence.
    failing_multi = [
        (t, observed_victim(t)) for t in multi_trials if t.status == STATUS_FAIL and t.first_failure_node
    ]
    passing_multi = [t for t in multi_trials if t.status == STATUS_PASS]
    for ft, victim in failing_multi:
        if victim and victim not in solo_checks_done and len(ft.test_order) > 1:
            check_solo(victim, "solo")

    order_diff = False
    order_victim = ""
    failing_sequence: list[str] = []
    # Differential if some multi-test order passed while another failed, OR victim passed solo while failing in sequence
    solo_passed_nodes = {
        t.test_order[0]
        for t in order_trials
        if t.probe_name == "order_solo_check" and t.status == STATUS_PASS and t.test_order
    }
    failing_order_label = ""
    for ft, victim in failing_multi:
        if victim and (passing_multi or victim in solo_passed_nodes):
            order_diff = True
            order_victim = victim
            failing_sequence = list(ft.test_order)
            failing_order_label = ft.factor_value
            break

    if order_diff:
        detected_factors.append(VERDICT_ORDER_POLLUTION)

    # Pick cleanest baseline order for downstream single-factor probes so order pollution
    # does not mask seed/temp/TZ sensitivities in the same file.
    clean_order = list(passing_multi[0].test_order) if passing_multi else list(reversed_order if len(discovered_tests) > 1 else forward_order)
    clean_order_label = passing_multi[0].factor_value if passing_multi else ("reversed" if len(discovered_tests) > 1 else "forward")

    experiments.append(
        _summarize_trials(
            "execution_order",
            order_trials,
            differential_observed=order_diff,
            summary_pass=f"All executed orders passed cleanly ({len(order_trials)} order trials).",
            summary_fail=(
                f"Order-dependent differential observed: `{order_victim}` failed in "
                f"`{failing_order_label}` order but passed in isolation/alternate order."
                if order_diff
                else "All executed orders failed (consistent failure, not order-differential)."
            ),
            summary_warning=(
                "Every tested execution order failed; check baseline failure before order differential."
                if not order_diff and failing_multi and not passing_multi
                else ""
            ),
        )
    )

    # ------------------------------------------------------------------
    # Factor 2: PYTHONHASHSEED / RNG Seed (holding order=clean_order)
    # ------------------------------------------------------------------
    seed_values = [base_seed_str] + [s for s in SEED_PROBE_VALUES if s != base_seed_str]
    seed_trials: list[TrialResult] = []
    for sval in seed_values:
        tr = runner.run_trial(
            probe_name="seed_probe",
            factor_name="pythonhashseed",
            factor_value=f"PYTHONHASHSEED={sval} (order={clean_order_label})",
            test_order=clean_order,
            env_overrides={"PYTHONHASHSEED": sval, "TZ": "UTC"},
            temp_mode="isolated",
        )
        seed_trials.append(tr)
        ledger.append(tr)

    seed_fail_sets = {tuple(sorted(t.failing_nodes)) for t in seed_trials if t.status in (STATUS_PASS, STATUS_FAIL)}
    seed_statuses = {t.status for t in seed_trials if t.status in (STATUS_PASS, STATUS_FAIL)}
    seed_diff = len(seed_statuses) > 1 or len(seed_fail_sets) > 1
    if seed_diff:
        detected_factors.append(VERDICT_SEED_SENSITIVE)

    experiments.append(
        _summarize_trials(
            "pythonhashseed",
            seed_trials,
            differential_observed=seed_diff,
            summary_pass=f"Consistent results across {len(seed_trials)} PYTHONHASHSEED values.",
            summary_fail="Seed/hash-order differential observed across PYTHONHASHSEED values.",
        )
    )

    # ------------------------------------------------------------------
    # Factor 3: Temp / Workspace Isolation (isolated vs shared TMPDIR)
    # ------------------------------------------------------------------
    temp_trials: list[TrialResult] = []
    for t_label, t_mode in (("isolated-fresh", "isolated"), ("shared-run-1", "shared"), ("shared-run-2", "shared")):
        tr = runner.run_trial(
            probe_name="temp_probe",
            factor_name="temp_isolation",
            factor_value=f"{t_label} (order={clean_order_label})",
            test_order=clean_order,
            env_overrides={"PYTHONHASHSEED": base_seed_str, "TZ": "UTC"},
            temp_mode=t_mode,
        )
        temp_trials.append(tr)
        ledger.append(tr)

    temp_statuses = {t.status for t in temp_trials if t.status in (STATUS_PASS, STATUS_FAIL)}
    temp_fail_sets = {tuple(sorted(t.failing_nodes)) for t in temp_trials if t.status in (STATUS_PASS, STATUS_FAIL)}
    temp_diff = len(temp_statuses) > 1 or len(temp_fail_sets) > 1
    if temp_diff:
        detected_factors.append(VERDICT_TEMP_LEAK)

    experiments.append(
        _summarize_trials(
            "temp_isolation",
            temp_trials,
            differential_observed=temp_diff,
            summary_pass="Isolated and shared TMPDIR trials produced identical outcomes.",
            summary_fail="Shared TMPDIR/state leak detected between consecutive trials.",
        )
    )

    # ------------------------------------------------------------------
    # Factor 4: Timezone Offset (TZ variation)
    # ------------------------------------------------------------------
    tz_trials: list[TrialResult] = []
    for tz_val in TZ_PROBE_VALUES:
        tr = runner.run_trial(
            probe_name="tz_probe",
            factor_name="tz_offset",
            factor_value=f"TZ={tz_val} (order={clean_order_label})",
            test_order=clean_order,
            env_overrides={"PYTHONHASHSEED": base_seed_str, "TZ": tz_val},
            temp_mode="isolated",
        )
        tz_trials.append(tr)
        ledger.append(tr)

    tz_statuses = {t.status for t in tz_trials if t.status in (STATUS_PASS, STATUS_FAIL)}
    tz_fail_sets = {tuple(sorted(t.failing_nodes)) for t in tz_trials if t.status in (STATUS_PASS, STATUS_FAIL)}
    tz_diff = len(tz_statuses) > 1 or len(tz_fail_sets) > 1
    if tz_diff:
        detected_factors.append(VERDICT_TIME_TZ_SENSITIVE)

    experiments.append(
        _summarize_trials(
            "tz_offset",
            tz_trials,
            differential_observed=tz_diff,
            summary_pass="All tested TZ offsets produced consistent outcomes.",
            summary_fail="Timezone-sensitive failure observed across TZ offsets.",
        )
    )

    # ------------------------------------------------------------------
    # Optional Repeat Probe (only when no deterministic factor explained a flake)
    # ------------------------------------------------------------------
    if include_repeats and not detected_factors and runner.has_budget():
        repeat_trials: list[TrialResult] = []
        for idx in range(1, 5):
            if not runner.has_budget():
                break
            tr = runner.run_trial(
                probe_name="repeat_probe",
                factor_name="repeat_baseline",
                factor_value=f"repeat-{idx} (order={clean_order_label})",
                test_order=clean_order,
                env_overrides={"PYTHONHASHSEED": base_seed_str, "TZ": "UTC"},
                temp_mode="isolated",
            )
            repeat_trials.append(tr)
            ledger.append(tr)
        if repeat_trials:
            rep_statuses = {t.status for t in repeat_trials if t.status in (STATUS_PASS, STATUS_FAIL)}
            rep_diff = len(rep_statuses) > 1
            if rep_diff and VERDICT_SEED_SENSITIVE not in detected_factors:
                detected_factors.append(VERDICT_SEED_SENSITIVE)
            experiments.append(
                _summarize_trials(
                    "repeat_baseline",
                    repeat_trials,
                    differential_observed=rep_diff,
                    summary_pass=f"Baseline order passed {len(repeat_trials)}/{len(repeat_trials)} repeated runs.",
                    summary_fail="Intermittent non-deterministic failure occurred across identical baseline repeats.",
                )
            )

    # ------------------------------------------------------------------
    # Determine Primary Verdict
    # ------------------------------------------------------------------
    executed = [t for t in ledger if t.status in (STATUS_PASS, STATUS_FAIL, STATUS_WARNING)]
    pass_count = sum(1 for t in ledger if t.status == STATUS_PASS)
    fail_count = sum(1 for t in ledger if t.status == STATUS_FAIL)
    not_run_count = sum(1 for t in ledger if t.status == STATUS_NOT_RUN)
    unknown_count = sum(1 for t in ledger if t.status == STATUS_UNKNOWN)

    if detected_factors:
        primary_verdict = detected_factors[0]
    elif runner.budget_exhausted and (not executed or unknown_count > 0 or not_run_count >= len(ledger) // 2):
        primary_verdict = VERDICT_INCONCLUSIVE
    elif executed and fail_count == len(executed):
        primary_verdict = VERDICT_CONSISTENT_FAIL
    elif executed and fail_count == 0 and unknown_count == 0 and not runner.budget_exhausted:
        primary_verdict = VERDICT_CONSISTENT_PASS
    elif executed and fail_count == 0 and runner.budget_exhausted:
        primary_verdict = VERDICT_INCONCLUSIVE
    else:
        primary_verdict = VERDICT_INCONCLUSIVE

    return {
        "experiments": experiments,
        "ledger": ledger,
        "detected_verdicts": detected_factors,
        "primary_verdict": primary_verdict,
        "order_flake_info": {
            "detected": order_diff,
            "victim": order_victim,
            "failing_sequence": failing_sequence,
            "passing_order": clean_order,
            "env_overrides": base_env,
        },
        "counts": {
            "total": len(ledger),
            "executed": len(executed),
            "pass": pass_count,
            "fail": fail_count,
            "warning": sum(1 for t in ledger if t.status == STATUS_WARNING),
            "not_run": not_run_count,
            "unknown": unknown_count,
        },
    }
