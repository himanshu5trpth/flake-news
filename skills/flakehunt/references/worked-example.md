# Worked Example: Investigating `examples/haunted-test-suite`

This walkthrough shows how `flakehunt` exposes both hidden order pollution and hash-seed sensitivity in `examples/haunted-test-suite/test_suite_flaky.py`, isolates `[polluter, victim]`, and verifies `test_suite_repaired.py`.

## Step 1: Run the Full Investigation (`demo` or `hunt`)

```shell
flakehunt hunt examples/haunted-test-suite/test_suite_flaky.py --verbose --receipt replay_receipt.json
```

Observed behavior:
- `execution_order`: `forward` fails on `test_03_guest_checkout_expects_clean_cache`, while `reversed` and `solo:test_03_guest_checkout_expects_clean_cache` pass cleanly.
- `pythonhashseed`: holding the clean `reversed` order, `PYTHONHASHSEED=0` passes while `PYTHONHASHSEED=2` fails on `test_04_set_iteration_shard_order`.
- `ddmin_isolation`: shrinks the 4-test suite down to the 2-test failing sequence:
  `test_01_warm_promo_cache_leak -> test_03_guest_checkout_expects_clean_cache`.

## Step 2: Replay the Minimal Receipt

```shell
flakehunt replay replay_receipt.json
```

`replay` reads only sanitized keys (`PYTHONHASHSEED`, `TZ`) and re-executes the exact `[polluter, victim]` command, confirming reproduction (`Reproduced : YES`) and `Solo Pass : True`.

## Step 3: Preview Deterministic Repair (No `@retry`)

```shell
flakehunt fix examples/haunted-test-suite/test_suite_flaky.py --dry-run
```

Proposed changes:
- Add `setUp()` and `tearDown()` calling `app_cache.reset_cache()`.
- Replace `list({"alpha", "amber", "lotus", "nexus"})` with deterministic `sorted(...)`.
- Explicitly reject `@retry` or `pytest-rerunfailures`.

## Step 4: Pre/Post Verification Matrix

```shell
flakehunt verify examples/haunted-test-suite/test_suite_repaired.py --baseline examples/haunted-test-suite/test_suite_flaky.py --fail-on-flake
```

`test_suite_repaired.py` passes every trial across all varied orders, `PYTHONHASHSEED` values, shared vs isolated `TMPDIR`, and `TZ` offsets with `CONSISTENT_PASS`.
