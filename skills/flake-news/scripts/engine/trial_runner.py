"""Bounded subprocess test runner supporting unittest (stdlib) and optional pytest."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .models import (
    STATUS_FAIL,
    STATUS_NOT_RUN,
    STATUS_PASS,
    STATUS_UNKNOWN,
    TrialResult,
)

HARNESS_PATH = Path(__file__).resolve().parent / "_ut_harness.py"
JSON_MARKER = "__FLAKEHUNT_JSON__:"

# Explicitly allow-listed safe environment keys for sanitized replay receipts
SAFE_RECEIPT_ENV_KEYS = ("PYTHONHASHSEED", "TZ")


def detect_adapters() -> dict[str, bool]:
    """Detect optional pytest ecosystem adapters without importing heavy modules."""
    return {
        "unittest": True,
        "pytest": importlib.util.find_spec("pytest") is not None,
        "pytest_randomly": importlib.util.find_spec("pytest_randomly") is not None,
        "pytest_replay": importlib.util.find_spec("pytest_replay") is not None,
    }


def resolve_runner(target: Path, requested: str = "auto") -> str:
    """Resolve test runner ('unittest' or 'pytest') cleanly and deterministically."""
    req = (requested or "auto").lower()
    if req in ("unittest", "pytest"):
        return req

    # Auto-detect: prefer unittest whenever TestCase is present (zero-dependency core)
    if target.is_file() and target.suffix == ".py":
        try:
            tree = ast.parse(target.read_text(encoding="utf-8"))
            has_testcase = False
            has_test_func = False
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    for base in node.bases:
                        base_src = ast.unparse(base) if hasattr(ast, "unparse") else ""
                        if "TestCase" in base_src:
                            has_testcase = True
                elif isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                    has_test_func = True
            if has_testcase:
                return "unittest"
            if has_test_func and importlib.util.find_spec("pytest") is not None:
                return "pytest"
        except (OSError, SyntaxError):
            pass
    return "unittest"


def _sanitized_base_env(extra_env: dict[str, str], tmp_dir: str) -> dict[str, str]:
    """Build subprocess environment with bounded temp dir and controlled probe vars."""
    env = dict(os.environ)
    env["TMPDIR"] = tmp_dir
    env["TEMP"] = tmp_dir
    env["TMP"] = tmp_dir
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for k, v in extra_env.items():
        env[k] = str(v)
    return env


def discover_tests(target: Path, runner: str = "unittest", timeout_sec: float = 10.0) -> tuple[list[str], str]:
    """Discover ordered test node IDs in a bounded subprocess."""
    target = target.resolve()
    if not target.exists():
        return [], f"Target path does not exist: {target}"

    if runner == "pytest":
        if importlib.util.find_spec("pytest") is None:
            return [], "pytest is not installed in this Python environment."
        cmd = [sys.executable, "-m", "pytest", "--collect-only", "-q", str(target)]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                cwd=str(target.parent if target.is_file() else target),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return [], f"pytest discovery timed out after {timeout_sec:.1f}s"
        nodes = [
            line.strip()
            for line in (proc.stdout or "").splitlines()
            if "::" in line and not line.strip().startswith("=")
        ]
        if not nodes and proc.returncode not in (0, 5):
            return [], (proc.stderr or proc.stdout or "pytest discovery failed").strip()
        return nodes, ""

    cmd = [sys.executable, str(HARNESS_PATH), "--target", str(target), "--discover"]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            cwd=str(target.parent if target.is_file() else target),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return [], f"unittest discovery timed out after {timeout_sec:.1f}s"

    for line in (proc.stdout or "").splitlines():
        if line.startswith(JSON_MARKER):
            payload = json.loads(line[len(JSON_MARKER) :])
            if payload.get("error"):
                return [], str(payload["error"])
            return list(payload.get("discovered", [])), ""
    return [], (proc.stderr or proc.stdout or "Failed to discover tests").strip()


class TrialRunner:
    """Bounded subprocess runner tracking execution counts and wall-clock budget."""

    def __init__(
        self,
        target: Path,
        *,
        runner: str = "auto",
        max_runs: int = 24,
        budget_sec: float = 30.0,
        per_trial_timeout: float = 12.0,
    ) -> None:
        self.target = target.resolve()
        self.runner = resolve_runner(self.target, runner)
        self.max_runs = max(1, int(max_runs))
        self.budget_sec = max(0.5, float(budget_sec))
        self.per_trial_timeout = max(1.0, float(per_trial_timeout))
        self.start_monotonic = time.monotonic()
        self.executed_runs = 0
        self.budget_exhausted = False
        self._trial_seq = 0
        self._shared_tmp_obj: tempfile.TemporaryDirectory[str] | None = None

    def close(self) -> None:
        if self._shared_tmp_obj is not None:
            try:
                self._shared_tmp_obj.cleanup()
            except OSError:
                pass
            self._shared_tmp_obj = None

    def remaining_budget(self) -> float:
        return max(0.0, self.budget_sec - (time.monotonic() - self.start_monotonic))

    def has_budget(self) -> bool:
        if self.executed_runs >= self.max_runs:
            return False
        if self.remaining_budget() <= 0.05:
            return False
        return True

    def _get_shared_tmp(self) -> str:
        if self._shared_tmp_obj is None:
            self._shared_tmp_obj = tempfile.TemporaryDirectory(prefix="flakehunt-shared-")
        return self._shared_tmp_obj.name

    def _next_trial_id(self) -> str:
        self._trial_seq += 1
        return f"T{self._trial_seq:03d}"

    def make_not_run(
        self,
        *,
        probe_name: str,
        factor_name: str,
        factor_value: str,
        test_order: list[str],
        env_overrides: dict[str, str],
        reason: str,
    ) -> TrialResult:
        return TrialResult(
            trial_id=self._next_trial_id(),
            probe_name=probe_name,
            factor_name=factor_name,
            factor_value=factor_value,
            runner=self.runner,
            command=[],
            test_order=list(test_order),
            env_overrides=dict(env_overrides),
            cwd=str(self.target.parent if self.target.is_file() else self.target),
            status=STATUS_NOT_RUN,
            exit_code=None,
            duration_sec=0.0,
            notes=reason,
        )

    def run_trial(
        self,
        *,
        probe_name: str,
        factor_name: str,
        factor_value: str,
        test_order: list[str],
        env_overrides: dict[str, str] | None = None,
        temp_mode: str = "isolated",
    ) -> TrialResult:
        env_ov = dict(env_overrides or {})
        if not self.has_budget():
            self.budget_exhausted = True
            return self.make_not_run(
                probe_name=probe_name,
                factor_name=factor_name,
                factor_value=factor_value,
                test_order=test_order,
                env_overrides=env_ov,
                reason=f"Budget exhausted (executed={self.executed_runs}/{self.max_runs}, remaining={self.remaining_budget():.2f}s).",
            )

        if self.runner == "pytest" and importlib.util.find_spec("pytest") is None:
            return self.make_not_run(
                probe_name=probe_name,
                factor_name=factor_name,
                factor_value=factor_value,
                test_order=test_order,
                env_overrides=env_ov,
                reason="pytest adapter requested but pytest is not installed.",
            )

        isolated_tmp: tempfile.TemporaryDirectory[str] | None = None
        if temp_mode == "shared":
            tmp_dir = self._get_shared_tmp()
        else:
            isolated_tmp = tempfile.TemporaryDirectory(prefix="flakehunt-iso-")
            tmp_dir = isolated_tmp.name

        work_cwd = str(self.target.parent if self.target.is_file() else self.target)
        trial_id = self._next_trial_id()
        timeout = min(self.per_trial_timeout, max(0.5, self.remaining_budget()))
        env = _sanitized_base_env(env_ov, tmp_dir)

        try:
            if self.runner == "pytest":
                junit_path = Path(tmp_dir) / f"junit_{trial_id}.xml"
                cmd = [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "--tb=short",
                    f"--junitxml={junit_path}",
                    *test_order,
                ]
                return self._exec_pytest(
                    trial_id=trial_id,
                    probe_name=probe_name,
                    factor_name=factor_name,
                    factor_value=factor_value,
                    cmd=cmd,
                    test_order=test_order,
                    env_overrides=env_ov,
                    env=env,
                    cwd=work_cwd,
                    junit_path=junit_path,
                    timeout=timeout,
                )

            cmd = [
                sys.executable,
                str(HARNESS_PATH),
                "--target",
                str(self.target),
                "--nodes",
                *test_order,
            ]
            return self._exec_unittest(
                trial_id=trial_id,
                probe_name=probe_name,
                factor_name=factor_name,
                factor_value=factor_value,
                cmd=cmd,
                test_order=test_order,
                env_overrides=env_ov,
                env=env,
                cwd=work_cwd,
                timeout=timeout,
            )
        finally:
            if isolated_tmp is not None:
                try:
                    isolated_tmp.cleanup()
                except OSError:
                    pass

    def _exec_unittest(
        self,
        *,
        trial_id: str,
        probe_name: str,
        factor_name: str,
        factor_value: str,
        cmd: list[str],
        test_order: list[str],
        env_overrides: dict[str, str],
        env: dict[str, str],
        cwd: str,
        timeout: float,
    ) -> TrialResult:
        t0 = time.monotonic()
        self.executed_runs += 1
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                cwd=cwd,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            dur = round(time.monotonic() - t0, 4)
            return TrialResult(
                trial_id=trial_id,
                probe_name=probe_name,
                factor_name=factor_name,
                factor_value=factor_value,
                runner="unittest",
                command=cmd,
                test_order=list(test_order),
                env_overrides=dict(env_overrides),
                cwd=cwd,
                status=STATUS_UNKNOWN,
                exit_code=None,
                duration_sec=dur,
                first_failure_traceback=f"Subprocess timed out after {timeout:.2f}s",
                notes="Trial exceeded bounded per-run timeout.",
            )

        dur = round(time.monotonic() - t0, 4)
        payload: dict[str, Any] = {}
        clean_lines: list[str] = []
        for line in (proc.stdout or "").splitlines():
            if line.startswith(JSON_MARKER):
                try:
                    payload = json.loads(line[len(JSON_MARKER) :])
                except json.JSONDecodeError:
                    pass
            else:
                clean_lines.append(line)

        stdout_excerpt = "\n".join(clean_lines[-20:])[:1200]
        stderr_excerpt = (proc.stderr or "").strip()[:800]

        if not payload:
            status = STATUS_PASS if proc.returncode == 0 else STATUS_UNKNOWN
            return TrialResult(
                trial_id=trial_id,
                probe_name=probe_name,
                factor_name=factor_name,
                factor_value=factor_value,
                runner="unittest",
                command=cmd,
                test_order=list(test_order),
                env_overrides=dict(env_overrides),
                cwd=cwd,
                status=status,
                exit_code=proc.returncode,
                duration_sec=dur,
                stdout_excerpt=stdout_excerpt,
                stderr_excerpt=stderr_excerpt,
                notes="Harness JSON marker missing from output." if status == STATUS_UNKNOWN else "",
            )

        if payload.get("error"):
            return TrialResult(
                trial_id=trial_id,
                probe_name=probe_name,
                factor_name=factor_name,
                factor_value=factor_value,
                runner="unittest",
                command=cmd,
                test_order=list(test_order),
                env_overrides=dict(env_overrides),
                cwd=cwd,
                status=STATUS_UNKNOWN,
                exit_code=proc.returncode,
                duration_sec=dur,
                first_failure_node=str(payload.get("first_failure_node", "")),
                first_failure_traceback=str(payload.get("first_failure_traceback", ""))[:1800],
                stdout_excerpt=stdout_excerpt,
                stderr_excerpt=stderr_excerpt,
                notes=str(payload["error"]),
            )

        failed_count = int(payload.get("failed_count", 0))
        passed_count = int(payload.get("passed_count", 0))
        status = STATUS_PASS if (proc.returncode == 0 and failed_count == 0) else STATUS_FAIL
        return TrialResult(
            trial_id=trial_id,
            probe_name=probe_name,
            factor_name=factor_name,
            factor_value=factor_value,
            runner="unittest",
            command=cmd,
            test_order=list(test_order),
            env_overrides=dict(env_overrides),
            cwd=cwd,
            status=status,
            exit_code=proc.returncode,
            duration_sec=dur,
            passed_count=passed_count,
            failed_count=failed_count,
            failing_nodes=list(payload.get("failing_nodes", [])),
            first_failure_node=str(payload.get("first_failure_node", "")),
            first_failure_traceback=str(payload.get("first_failure_traceback", ""))[:2200],
            stdout_excerpt=stdout_excerpt,
            stderr_excerpt=stderr_excerpt,
        )

    def _exec_pytest(
        self,
        *,
        trial_id: str,
        probe_name: str,
        factor_name: str,
        factor_value: str,
        cmd: list[str],
        test_order: list[str],
        env_overrides: dict[str, str],
        env: dict[str, str],
        cwd: str,
        junit_path: Path,
        timeout: float,
    ) -> TrialResult:
        t0 = time.monotonic()
        self.executed_runs += 1
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                cwd=cwd,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            dur = round(time.monotonic() - t0, 4)
            return TrialResult(
                trial_id=trial_id,
                probe_name=probe_name,
                factor_name=factor_name,
                factor_value=factor_value,
                runner="pytest",
                command=cmd,
                test_order=list(test_order),
                env_overrides=dict(env_overrides),
                cwd=cwd,
                status=STATUS_UNKNOWN,
                exit_code=None,
                duration_sec=dur,
                first_failure_traceback=f"Subprocess timed out after {timeout:.2f}s",
                notes="Trial exceeded bounded per-run timeout.",
            )

        dur = round(time.monotonic() - t0, 4)
        failing_nodes: list[str] = []
        first_node = ""
        first_tb = ""
        passed_count = 0
        failed_count = 0

        if junit_path.is_file():
            try:
                root = ET.fromstring(junit_path.read_text(encoding="utf-8"))
                for tc in root.iter("testcase"):
                    fail_el = tc.find("failure")
                    err_el = tc.find("error")
                    if fail_el is not None or err_el is not None:
                        failed_count += 1
                        cls = tc.attrib.get("classname", "")
                        name = tc.attrib.get("name", "")
                        node = f"{cls}::{name}" if cls else name
                        failing_nodes.append(node)
                        if not first_node:
                            first_node = node
                            el = fail_el if fail_el is not None else err_el
                            first_tb = (el.text or el.attrib.get("message", "")) if el is not None else ""
                    else:
                        if tc.find("skipped") is None:
                            passed_count += 1
            except ET.ParseError:
                pass

        if proc.returncode == 0:
            status = STATUS_PASS
        elif proc.returncode == 1 or failed_count > 0:
            status = STATUS_FAIL
        else:
            status = STATUS_UNKNOWN

        return TrialResult(
            trial_id=trial_id,
            probe_name=probe_name,
            factor_name=factor_name,
            factor_value=factor_value,
            runner="pytest",
            command=cmd,
            test_order=list(test_order),
            env_overrides=dict(env_overrides),
            cwd=cwd,
            status=status,
            exit_code=proc.returncode,
            duration_sec=dur,
            passed_count=passed_count,
            failed_count=failed_count,
            failing_nodes=failing_nodes,
            first_failure_node=first_node,
            first_failure_traceback=first_tb[:2200],
            stdout_excerpt=(proc.stdout or "").strip()[-1200:],
            stderr_excerpt=(proc.stderr or "").strip()[:800],
        )


def sanitize_env_for_receipt(env_overrides: dict[str, str]) -> dict[str, str]:
    """Keep only explicit non-secret probe keys in saved replay receipts."""
    return {k: str(v) for k, v in env_overrides.items() if k in SAFE_RECEIPT_ENV_KEYS}
