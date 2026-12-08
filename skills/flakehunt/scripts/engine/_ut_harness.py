#!/usr/bin/env python3
"""Zero-dependency unittest discovery and ordered execution harness for Flake News."""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import sys
import time
import unittest
from pathlib import Path

JSON_MARKER = "__FLAKEHUNT_JSON__:"


def _iter_test_cases(suite: unittest.TestSuite) -> list[unittest.TestCase]:
    cases: list[unittest.TestCase] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            cases.extend(_iter_test_cases(item))
        else:
            cases.append(item)
    return cases


def _load_target_cases(target: Path) -> list[unittest.TestCase]:
    loader = unittest.TestLoader()
    resolved = target.resolve()
    if resolved.is_file():
        parent_str = str(resolved.parent)
        if parent_str not in sys.path:
            sys.path.insert(0, parent_str)
        mod_name = resolved.stem
        spec = importlib.util.spec_from_file_location(mod_name, resolved)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to import test module from {resolved}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
        suite = loader.loadTestsFromModule(module)
        return _iter_test_cases(suite)
    if resolved.is_dir():
        parent_str = str(resolved)
        if parent_str not in sys.path:
            sys.path.insert(0, parent_str)
        suite = loader.discover(start_dir=str(resolved))
        return _iter_test_cases(suite)
    raise FileNotFoundError(f"Target not found: {target}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Flake News unittest ordered runner harness")
    parser.add_argument("--target", required=True, help="Path to test file or directory")
    parser.add_argument("--discover", action="store_true", help="Discover test node IDs and exit")
    parser.add_argument("--nodes", nargs="*", default=None, help="Ordered list of test node IDs to execute")
    parser.add_argument("--nodes-json", default=None, help="JSON-encoded ordered list of test node IDs")
    args = parser.parse_args(argv)

    if hasattr(time, "tzset"):
        try:
            time.tzset()
        except OSError:
            pass

    target = Path(args.target)
    try:
        cases = _load_target_cases(target)
    except Exception as err:
        payload = {
            "error": str(err),
            "discovered": [],
            "passed_count": 0,
            "failed_count": 0,
            "failing_nodes": [],
            "first_failure_node": "",
            "first_failure_traceback": str(err),
        }
        print(JSON_MARKER + json.dumps(payload))
        return 2

    id_to_case = {case.id(): case for case in cases}
    discovered_ids = [case.id() for case in cases]

    if args.discover:
        print(JSON_MARKER + json.dumps({"discovered": discovered_ids}))
        return 0

    requested_nodes: list[str]
    if args.nodes_json:
        requested_nodes = list(json.loads(args.nodes_json))
    elif args.nodes:
        requested_nodes = list(args.nodes)
    else:
        requested_nodes = discovered_ids

    suite = unittest.TestSuite()
    missing: list[str] = []
    for node_id in requested_nodes:
        case = id_to_case.get(node_id)
        if case is None:
            missing.append(node_id)
        else:
            suite.addTest(case)

    if missing:
        payload = {
            "error": f"Unknown test node IDs: {missing}",
            "discovered": discovered_ids,
            "passed_count": 0,
            "failed_count": len(missing),
            "failing_nodes": missing,
            "first_failure_node": missing[0],
            "first_failure_traceback": f"Missing test nodes: {missing}",
        }
        print(JSON_MARKER + json.dumps(payload))
        return 2

    buf = io.StringIO()
    runner = unittest.TextTestRunner(stream=buf, verbosity=2)
    result = runner.run(suite)

    failing_nodes: list[str] = []
    first_node = ""
    first_tb = ""
    for test_obj, tb_text in list(result.failures) + list(result.errors):
        tid = test_obj.id()
        if tid not in failing_nodes:
            failing_nodes.append(tid)
        if not first_node:
            first_node = tid
            first_tb = tb_text

    total_run = result.testsRun
    failed_count = len(result.failures) + len(result.errors)
    passed_count = max(0, total_run - failed_count - len(result.skipped))

    payload = {
        "discovered": discovered_ids,
        "tests_run": total_run,
        "passed_count": passed_count,
        "failed_count": failed_count,
        "skipped_count": len(result.skipped),
        "failing_nodes": failing_nodes,
        "first_failure_node": first_node,
        "first_failure_traceback": first_tb,
        "runner_output": buf.getvalue(),
    }
    print(buf.getvalue(), end="")
    print(JSON_MARKER + json.dumps(payload))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
