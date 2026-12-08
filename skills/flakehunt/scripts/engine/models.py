"""Data models, 5-state taxonomy, and verdict constants for Flake News (`flakehunt`)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

PROJECT_NAME = "Flake News"
SLUG = "flake-news"
ALIAS = "flakehunt"
VERSION = "0.1.0"

# 5-state deterministic check/trial taxonomy
STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_WARNING = "WARNING"
STATUS_NOT_RUN = "NOT_RUN"
STATUS_UNKNOWN = "UNKNOWN"

VALID_STATUSES = (
    STATUS_PASS,
    STATUS_FAIL,
    STATUS_WARNING,
    STATUS_NOT_RUN,
    STATUS_UNKNOWN,
)

# Diagnostic verdict taxonomy
VERDICT_ORDER_POLLUTION = "ORDER_DEPENDENT_STATE_POLLUTION"
VERDICT_SEED_SENSITIVE = "SEED_SENSITIVE"
VERDICT_TEMP_LEAK = "TEMP_STATE_LEAK"
VERDICT_TIME_TZ_SENSITIVE = "TIME_OR_TZ_SENSITIVE"
VERDICT_INCONCLUSIVE = "INCONCLUSIVE_WITHIN_BUDGET"
VERDICT_CONSISTENT_PASS = "CONSISTENT_PASS"
VERDICT_CONSISTENT_FAIL = "CONSISTENT_FAIL"

FINITE_BUDGET_DISCLAIMER = (
    "Finite reruns within --max-runs and --budget-sec cannot prove the absence of "
    "flakiness; a clean run only bounds failure probability within observed trials "
    "and varied factors."
)


@dataclass
class TrialResult:
    """Single bounded subprocess test execution recorded in the trial ledger."""

    trial_id: str
    probe_name: str
    factor_name: str
    factor_value: str
    runner: str
    command: list[str]
    test_order: list[str]
    env_overrides: dict[str, str]
    cwd: str
    status: str
    exit_code: int | None
    duration_sec: float
    passed_count: int = 0
    failed_count: int = 0
    failing_nodes: list[str] = field(default_factory=list)
    first_failure_node: str = ""
    first_failure_traceback: str = ""
    stdout_excerpt: str = ""
    stderr_excerpt: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FactorExperiment:
    """Aggregated outcome for one controlled factor-variation experiment."""

    factor_name: str
    status: str
    summary: str
    trials: list[TrialResult] = field(default_factory=list)
    pass_count: int = 0
    fail_count: int = 0
    warning_count: int = 0
    not_run_count: int = 0
    unknown_count: int = 0
    wilson_lower: float = 0.0
    wilson_upper: float = 1.0
    differential_observed: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["trials"] = [t.to_dict() for t in self.trials]
        return data


@dataclass
class IsolationResult:
    """Deterministic delta-debugging (`ddmin`) isolation of [polluter, victim]."""

    status: str
    minimal_sequence: list[str] = field(default_factory=list)
    polluter: str = ""
    victim: str = ""
    steps_evaluated: int = 0
    baseline_fail_confirmed: bool = False
    victim_solo_pass_confirmed: bool = False
    receipt_path: str = ""
    repro_command: list[str] = field(default_factory=list)
    repro_env: dict[str, str] = field(default_factory=dict)
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RootCauseHypothesis:
    """Ranked root-cause finding with explicit HYPOTHESIS tagging and repair plan."""

    rank: int
    category: str
    confidence: str
    is_hypothesis: bool
    file_path: str
    line_number: int
    symbol: str
    evidence: str
    repair_suggestion: str
    rejected_bandaid: str = (
        "REJECTED: Adding @retry / rerunfailures only paints over the crime scene "
        "and hides deterministic state leaks or seed sensitivity."
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FlakeReport:
    """Complete investigative report produced by Flake News (`flakehunt`)."""

    target: str
    runner: str
    verdict: str
    verdict_headline: str
    reporter_note: str
    total_trials: int
    executed_trials: int
    pass_count: int
    fail_count: int
    warning_count: int
    not_run_count: int
    unknown_count: int
    wilson_fail_rate_lower: float
    wilson_fail_rate_upper: float
    budget_sec: float
    max_runs: int
    budget_exhausted: bool
    discovered_tests: list[str] = field(default_factory=list)
    experiments: list[FactorExperiment] = field(default_factory=list)
    trial_ledger: list[TrialResult] = field(default_factory=list)
    isolation: IsolationResult | None = None
    hypotheses: list[RootCauseHypothesis] = field(default_factory=list)
    verification_summary: dict[str, Any] = field(default_factory=dict)
    disclaimer: str = FINITE_BUDGET_DISCLAIMER
    timestamp: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": PROJECT_NAME,
            "alias": ALIAS,
            "version": VERSION,
            "target": self.target,
            "runner": self.runner,
            "verdict": self.verdict,
            "verdict_headline": self.verdict_headline,
            "reporter_note": self.reporter_note,
            "total_trials": self.total_trials,
            "executed_trials": self.executed_trials,
            "pass_count": self.pass_count,
            "fail_count": self.fail_count,
            "warning_count": self.warning_count,
            "not_run_count": self.not_run_count,
            "unknown_count": self.unknown_count,
            "wilson_fail_rate_lower": self.wilson_fail_rate_lower,
            "wilson_fail_rate_upper": self.wilson_fail_rate_upper,
            "budget_sec": self.budget_sec,
            "max_runs": self.max_runs,
            "budget_exhausted": self.budget_exhausted,
            "discovered_tests": list(self.discovered_tests),
            "experiments": [e.to_dict() for e in self.experiments],
            "trial_ledger": [t.to_dict() for t in self.trial_ledger],
            "isolation": self.isolation.to_dict() if self.isolation else None,
            "hypotheses": [h.to_dict() for h in self.hypotheses],
            "verification_summary": self.verification_summary,
            "disclaimer": self.disclaimer,
            "timestamp": self.timestamp,
        }
