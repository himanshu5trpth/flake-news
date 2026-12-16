<div align="center">

<img src="assets/logo.png" alt="Flake News logo" width="220" />

# Flake News

*Your tests aren't random. They're hiding something.*

[![MIT license](https://img.shields.io/badge/license-MIT-287c65)](LICENSE) [![Version 0.1.0](https://img.shields.io/badge/version-0.1.0-4268b2)](#status) [![Platforms](https://img.shields.io/badge/platforms-ChatGPT%20%7C%20Codex%20%7C%20Claude%20%7C%20Antigravity-6957a0)](#platform-packages) [![CI workflow](https://img.shields.io/badge/CI-unittest-3b82f6)](.github/workflows/ci.yml)

</div>

Flake News (`flakehunt` / `/flakehunt`) diagnoses flaky tests by varying one controlled factor at a time across bounded subprocess runs. It catches execution-order state pollution, `PYTHONHASHSEED` sensitivity, shared `TMPDIR` leaks, and `TZ` boundary bugs, shrinks order-dependent failures down to a minimal `[polluter, victim]` pair via deterministic delta debugging (`ddmin`), writes a sanitized `replay_receipt.json`, ranks AST root-cause leads without `@retry` band-aids, and verifies repairs under identical trials.

## Why it matters and who benefits

Re-running a failing CI job until the check turns green only hides deterministic bugs until the next release. One test mutating a global cache or reading an unseeded set leaves teammates chasing phantom failures that pass locally in isolation.

- **Software and ML engineers** reproduce intermittent CI failures locally in seconds by isolating the exact `[polluter, victim]` pair and exporting a minimal `replay_receipt.json`.
- **Students and lab researchers** catch unseeded `random` calls, set-iteration order bugs under `PYTHONHASHSEED`, and shared temp-directory collisions before submitting code.
- **Maintainers and CI owners** gate test suites with `--fail-on-flake`, inspect every trial in a 5-state ledger with 95% Wilson confidence bounds, and review failures in a dark-mode HTML Investigative Flake Gazette.

## How it works

![Flake News quick overview](assets/overview.png)

## See it run

![Flake News terminal and Gazette walkthrough](assets/demo.gif)

[Read the full recorded command transcript](assets/demo-transcript.txt)

## Platform packages

| Platform | Skill location | Invocation |
| --- | --- | --- |
| Claude | `skills/flakehunt/SKILL.md` with `.claude-plugin/plugin.json` | `/flake-news:flakehunt` where plugin skills are supported |
| Antigravity | `skills/flakehunt/SKILL.md` with `plugin.json` | `/flakehunt` where skill slash commands are supported |
| ChatGPT / Codex | `skills/flake-news/SKILL.md` with `plugin.json` | Mention `Flake News` or `$flakehunt` with the target path |
| GitHub / CLI | `flake-news/SKILL.md` with runtime, launchers, and tests | Run `flakehunt --help` locally or load the skill in a compatible host |

The core runtime needs Python 3.10 or newer and zero third-party packages. Installing optional `pytest`, `pytest-randomly`, or `pytest-replay` enables `pytest` execution alongside the built-in `unittest` harness.

## Install from GitHub or direct download

One repository works for **Claude**, **Antigravity**, **ChatGPT / Codex**, and local CLI use.

```shell
# Claude (run inside Claude)
/plugin marketplace add himanshu5trpth/flake-news
/plugin install flake-news@flake-news-marketplace

# Antigravity (Windows PowerShell)
git clone https://github.com/himanshu5trpth/flake-news.git "$HOME\.gemini\config\plugins\flake-news"

# Antigravity (macOS / Linux)
git clone https://github.com/himanshu5trpth/flake-news.git ~/.gemini/config/plugins/flake-news

# ChatGPT / Codex (Windows PowerShell)
git clone https://github.com/himanshu5trpth/flake-news.git "$HOME\.codex\skills\flake-news"

# Local CLI install via pip (zero-dependency core, or add [pytest] for pytest adapters)
git clone https://github.com/himanshu5trpth/flake-news.git
cd flake-news
python -m pip install .
python -m pip install ".[pytest]"
flakehunt --help

# Direct ZIP download
curl -L -o flake-news.zip https://github.com/himanshu5trpth/flake-news/archive/refs/heads/main.zip
```

After extracting the ZIP archive, run `python flake-news/scripts/flakehunt.py --help` or add the folder to `PATH` to call `flakehunt.cmd` on Windows and `sh ./flakehunt` on macOS or Linux. You can also copy the portable skill into any project workspace with `flakehunt install-host antigravity --workspace /path/to/project` (or `claude`, `codex`, `cursor`).

## Quick start

Run the bundled offline demo against `examples/haunted-test-suite/test_suite_flaky.py` first:

```shell
flakehunt --help
flakehunt --version
flakehunt doctor
flakehunt demo --verbose
flakehunt hunt examples/haunted-test-suite/test_suite_flaky.py --receipt replay_receipt.json --format html --output flake-gazette.html
flakehunt isolate examples/haunted-test-suite/test_suite_flaky.py --receipt replay_receipt.json
flakehunt replay replay_receipt.json
flakehunt fix examples/haunted-test-suite/test_suite_flaky.py --dry-run
flakehunt verify examples/haunted-test-suite/test_suite_repaired.py --baseline examples/haunted-test-suite/test_suite_flaky.py --fail-on-flake
```

## Detailed workflow

![Flake News full component architecture](assets/architecture.png)

1. **Bounded discovery and trial execution (`trial_runner.py` + `_ut_harness.py`)**: Discovers ordered test node IDs using the zero-dependency `unittest` harness or optional `pytest --collect-only`. Executes requested node permutations in isolated subprocesses bounded by `--max-runs` and `--budget-sec`, with zero network or external writes, recording every run under the 5-state taxonomy (`PASS`, `FAIL`, `WARNING`, `NOT_RUN`, `UNKNOWN`).
2. **One-factor-at-a-time variation matrix (`factor_probes.py`)**: Holds baseline settings fixed while varying one factor per experiment: execution order (forward, reversed, deterministic shuffled seeds, and solo victim checks), `PYTHONHASHSEED` values (`0, 1, 2, 7, 42, 1337`), isolated vs shared `TMPDIR`, and `TZ` offsets. Every trial enters the ledger without cherry-picking, accompanied by 95% Wilson score confidence intervals on observed failure rates.
3. **Minimal `[polluter, victim]` isolation (`order_minimizer.py`)**: When execution order flips outcomes and the victim passes solo, deterministic `ddmin` shrinks the candidate prefix down to the minimal failing `[polluter, victim]` sequence and writes a sanitized `replay_receipt.json` containing only the reproducing command and safe environment keys (`PYTHONHASHSEED`, `TZ`).
4. **AST root-cause ranking, deterministic repair, and Gazette reports (`root_cause_and_report.py`)**: Correlates Python AST patterns (mutated module-level caches, unseeded `random` or `list({...})` set order, `tempfile.gettempdir()` leaks, and `datetime.now()` boundaries) with failure tracebacks, tags unproven static links as `HYPOTHESIS`, proposes deterministic repairs while rejecting `@retry` band-aids, verifies pre/post suites under the identical trial matrix, and exports terminal, JSON, Markdown, or the offline dark-mode HTML **Investigative Flake Gazette**.

## Verdicts and statistical honesty

| Verdict | Meaning |
| --- | --- |
| `ORDER_DEPENDENT_STATE_POLLUTION` | Victim test passes solo or in alternate order, yet fails after a polluter in the same process |
| `SEED_SENSITIVE` | Changing `PYTHONHASHSEED` or repeating unseeded runs flips pass/fail outcomes |
| `TEMP_STATE_LEAK` | Fresh isolated `TMPDIR` runs pass while shared consecutive `TMPDIR` runs collide |
| `TIME_OR_TZ_SENSITIVE` | Different `TZ` offsets flip test assertions |
| `INCONCLUSIVE_WITHIN_BUDGET` | Trial or time cap expired before ruling out flakiness (`NOT_RUN` or `UNKNOWN` trials recorded) |
| `CONSISTENT_PASS` | Every executed trial passed within the finite budget |
| `CONSISTENT_FAIL` | Every executed trial failed identically across all varied factors |

Finite reruns cannot prove the absence of flakiness. Every Flake News report prints the exact executed counts, `NOT_RUN` counts, and 95% Wilson confidence bounds so clean runs remain honest about what was actually tested.

## Commands and options

| Command | Purpose |
| --- | --- |
| `flakehunt hunt TARGET` | Run full 4-factor matrix, `ddmin` isolation, and root-cause ranking |
| `flakehunt vary TARGET` | Run one-factor-at-a-time variation matrix and print full trial ledger |
| `flakehunt isolate TARGET` | Minimize failing order via `ddmin` and write `replay_receipt.json` |
| `flakehunt replay RECEIPT` | Re-execute a saved `replay_receipt.json` and check reproduction |
| `flakehunt fix TARGET` | Preview or apply deterministic repairs (rejecting `@retry` band-aids) |
| `flakehunt verify TARGET` | Run identical trial matrix on repaired suite (with optional `--baseline`) |
| `flakehunt report TARGET_OR_JSON` | Export saved JSON or live investigation in `terminal`, `json`, `markdown`, or `html` |
| `flakehunt demo` | Run offline investigation on `examples/haunted-test-suite/test_suite_flaky.py` |
| `flakehunt install-host HOST --workspace DIR` | Copy portable `/flakehunt` skill into `claude`, `antigravity`, `codex`, or `cursor` |
| `flakehunt doctor` | Verify Python runtime, optional `pytest` adapters, and bundled fixtures |

Supported options: `--target`, `--max-runs`, `--budget-sec`, `--seed`, `--runner {auto,unittest,pytest}`, `--fail-on-flake`, `--receipt`, `--baseline`, `--apply`, `--config`, `--output`, `--format {terminal,json,markdown,html}`, `--verbose`, `--quiet`, `--dry-run`, `--help`, `--version`.

### Start with failures from CI

Give `hunt` a local JUnit report from the same test suite:

```shell
flakehunt hunt tests/ --junit-xml ci-results.xml --max-runs 4
```

Matched failures and errors are tried solo early, with the normal discovery-order trial
between the first solo check and any remaining ones. This uses the same trial budget as
the rest of the investigation; with two runs, the first matching test can be tried solo and
in the suite order. The trial ledger labels these solo checks `junit-solo`. A test suite with
only one discovered test has no separate order comparison.

The report is a hint, not evidence of a local failure. Only tests discovered in the
target can run. Duplicate or unmatched results do not add trials, and passing and
skipped results do not affect priority. Use UTF-8 JUnit XML, up to 4 MiB, with no
document type declaration.

## Testing

Run the standard-library test suite from the repository root:

```shell
python -m unittest discover -s tests -v
```

## Status

Version 0.1.0 is verified with `unittest` on Python 3.11 in the `smk` Conda environment with zero third-party dependencies required for the core runner, `ddmin` isolator, AST analyzer, and Gazette HTML exporter. A GitHub Actions CI matrix for Python 3.10, 3.11, and 3.12 lives in `.github/workflows/ci.yml`.

## License

MIT. Copyright (c) 2026 Himanshu Tripathi.
