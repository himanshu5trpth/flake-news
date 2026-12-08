# Flake News Taxonomy and Statistical Boundaries

## 1. Five-State Trial Taxonomy

Every trial in the Flake News ledger receives one of five deterministic states:

| State | Meaning | When assigned |
| --- | --- | --- |
| `PASS` | Executed cleanly | Subprocess exited `0` with zero failed or errored tests |
| `FAIL` | Deterministic test failure | Subprocess failed assertions or raised uncaught test errors |
| `WARNING` | Partial or non-differential warning | Subset of planned trials skipped at budget cap, or non-zero failure without differential |
| `NOT_RUN` | Intentionally unexecuted | Skipped because `--max-runs`, `--budget-sec`, or optional `pytest` adapter was unavailable |
| `UNKNOWN` | Unresolved execution error | Per-trial timeout expired, import crashed, or runner output lacked valid markers |

## 2. Diagnostic Verdicts

- `ORDER_DEPENDENT_STATE_POLLUTION`: A test passes solo or in an alternate order, yet fails when preceded by another test in the same process.
- `SEED_SENSITIVE`: Changing `PYTHONHASHSEED` or repeating an unseeded RNG trial flips pass/fail outcomes.
- `TEMP_STATE_LEAK`: Fresh isolated `TMPDIR` runs pass while shared consecutive `TMPDIR` runs collide or fail.
- `TIME_OR_TZ_SENSITIVE`: Varying `TZ` offsets flips pass/fail behavior across otherwise identical trials.
- `INCONCLUSIVE_WITHIN_BUDGET`: Trial or time budget ran out before ruling out flakiness, or trials ended `UNKNOWN`.
- `CONSISTENT_PASS`: All executed trials passed across every probed factor within the finite budget.
- `CONSISTENT_FAIL`: Every executed trial failed identically; treat as a real deterministic bug, not a flake.

## 3. Root-Cause Confidence Rules

- Unproven AST static matches (such as `list({...})`, `random.choice()`, `tempfile.gettempdir()`, or `datetime.now()`) are explicitly labeled `HYPOTHESIS`.
- Every proposed repair rejects `@retry`, `pytest-rerunfailures`, and `flaky` decorators.
- Wilson 95% score intervals bound empirical failure rates from `executed` trials (`PASS + FAIL`), accompanied by the finite-rerun disclaimer.
