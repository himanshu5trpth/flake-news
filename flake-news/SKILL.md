---
name: flakehunt
description: "Diagnose and repair flaky tests through controlled one-factor-at-a-time variation (execution order, PYTHONHASHSEED/RNG seed, temp isolation, TZ offset), deterministic ddmin [polluter, victim] isolation, sanitized replay receipts, AST root-cause ranking, and pre/post verification without @retry band-aids. Use when investigating intermittent CI failures, order-dependent tests, seed sensitivity, or running /flakehunt."
---

# Flake News (`/flakehunt`)

*Your tests aren't random. They're hiding something.*

Flake News (`flakehunt` / `/flakehunt`) investigates flaky tests like a noir reporter on a crime beat. It refuses `@retry` cover-ups, isolates the exact factor causing a test to flip, shrinks order-dependent suites down to a minimal `[polluter, victim]` pair, and verifies deterministic repairs under identical conditions.

## Short Command and Host Syntax

- **Terminal CLI**: `flakehunt --help` (or `python <skill-dir>/scripts/flakehunt.py --help`)
- **Antigravity**: `/flakehunt`
- **Claude**: `/flake-news:flakehunt`
- **ChatGPT / Codex**: Mention `Flake News` or `$flakehunt` with the target test file or directory

## Four-Stage Investigation Workflow

### 1. Vary One Factor at a Time (`vary` or `hunt`)
Run the bounded zero-dependency factor matrix (execution order, `PYTHONHASHSEED`, isolated vs shared `TMPDIR`, and `TZ` offsets):

```shell
python <skill-dir>/scripts/flakehunt.py hunt <test-target> --max-runs 24 --budget-sec 30 --verbose
```

Consult `references/flake-taxonomy.md` for the 5-state trial taxonomy (`PASS`, `FAIL`, `WARNING`, `NOT_RUN`, `UNKNOWN`) and diagnostic verdicts (`ORDER_DEPENDENT_STATE_POLLUTION`, `SEED_SENSITIVE`, `TEMP_STATE_LEAK`, `TIME_OR_TZ_SENSITIVE`, `INCONCLUSIVE_WITHIN_BUDGET`, `CONSISTENT_PASS`, `CONSISTENT_FAIL`).

### 2. Minimize Order Pollution (`isolate` and `replay`)
When execution order alters the outcome, run deterministic delta debugging (`ddmin`) to isolate the minimal `[polluter, victim]` pair and save a sanitized `replay_receipt.json`:

```shell
python <skill-dir>/scripts/flakehunt.py isolate <test-target> --receipt replay_receipt.json
python <skill-dir>/scripts/flakehunt.py replay replay_receipt.json
```

### 3. Inspect Hypotheses and Deterministic Repairs (`fix`)
Correlate AST static cues (module-level mutable globals, unseeded `random`/set order, leftover temp files, `datetime.now()` boundaries) with failure tracebacks. Preview deterministic code repairs without `@retry` band-aids:

```shell
python <skill-dir>/scripts/flakehunt.py fix <test-target> --dry-run
```

### 4. Verify Under Identical Trials and Publish the Gazette (`verify` / `--format html`)
Re-run the identical factor matrix before and after repair, and export the offline dark-mode HTML **Investigative Flake Gazette**:

```shell
python <skill-dir>/scripts/flakehunt.py verify <repaired-target> --baseline <original-target> --fail-on-flake
python <skill-dir>/scripts/flakehunt.py hunt <test-target> --format html --output flake-gazette.html
```

Remember the finite-rerun honesty rule: clean trials within `--max-runs` and `--budget-sec` bound the observed failure rate via a 95% Wilson confidence interval, never proving absence of flakiness. Consult `references/worked-example.md` for a full investigation walkthrough.

## Offline Demo

Run the bundled `haunted-test-suite` investigation anytime without external setup:

```shell
python <skill-dir>/scripts/flakehunt.py demo --verbose
```
