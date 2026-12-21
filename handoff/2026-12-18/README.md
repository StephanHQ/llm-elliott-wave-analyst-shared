# Handoff copy, 18 Dec 2026

A dated copy of everything needed to continue the Elliott wave work on another computer. Before this copy, these
files existed only on Stephan's Mac (its internal disk) and on his external SSD. Nothing in here is read by the
program: it is an archive to restore from.

## What is here

- `PLAN.md`: the plan for the public repo for hedge-fund traders, and the state of the work. Read its Status at
  the top first.
- `record/`: the live record as of 18 Dec 2026, copied from `~/dev/LLM_Stock_Analyst`:
  - `_history`: every live run, its cascade file, its call records and each market's `trades.jsonl` since August;
  - `_store`, `_backtest_history`, `_backtest_store`, `_cache`, `charts` and `1w_raw_output.json`.

  Git ignores these folders at the top of the repo, which is why they were never on GitHub.
- `tools/`: the scripts and results used to fix and re-score the system:
  - `run_tests.sh` (tests with no network and a guard that blocks Claude calls) and `score_snapshot.sh`;
  - `final/` with the final numbers (`final_numbers.json`, `.md`, `.log`);
  - `waterfall/`, the `testruns/` logs and the commit texts.

  The proof copies are packed in `tools/proof.tar.xz` (unpack with `tar -xJf proof.tar.xz`). Each one is the code
  before a fix plus the new test, to show the test fails there.
- `data_snapshot/`: the hourly prices (1 Jul to 17 Dec 2026) every score is computed on. `make_price_snapshot.py`
  made it.
- `test1_results/`: the results of Test 1, the runs on past data.
- `testrun-20261218/`: the test runs of the fixed code on 18 Dec, made in a separate copy so the live record was
  not touched:
  - the logs, with `summary.log` first;
  - `new_outputs/`: the files those runs wrote.

  Bitcoin and S&P 500 finished. Gold was stopped on purpose in its first calls, at Stephan's word.
- `agent-scripts/`: small scripts from the earlier agent work.

## State on 18 Dec 2026

- **GitHub's main has the fixes.** It has all the bug fixes (the former branch `release-fixes`) and this copy.
- **The Mac's live folder still has the old code.** `~/dev/LLM_Stock_Analyst` is still on the old main (609fa37)
  with the old Monday job. Installing the fixes there is item 6 in PLAN.md, and it waits for Stephan's word.
- **No analysis is running.** No Claude analysis runs until Stephan says so ("dont analyze now").

## To continue on a new computer

1. Clone the repo, then create the Python environment:
   `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
2. Restore the record into the top of the repo: `cp -Rp handoff/2026-12-18/record/. .`
3. Log in to the Claude command-line tool (`claude`). The runs call it on Stephan's subscription.
4. The tools expect to live in `/Volumes/ATM_project/claude-scratch/elliott-public-repo/`, next to the price
   snapshot and PLAN.md. Copy this folder there, or change the paths in the scripts.
5. Install the weekly Monday job (see `deploy/SCHEDULING.md`) only on the computer that should run it, and switch
   it off on the old Mac. Otherwise both run, and the usage is spent twice.
