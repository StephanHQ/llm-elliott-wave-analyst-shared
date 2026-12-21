#!/usr/bin/env bash
# deploy/live_runs.sh — what launchd starts for the weekly live analysis
# ────────────────────────────────────────────────────────────────────
# The live runs produce the SIGNALS, the layer that can settle the edge
# question: signals are scored in R-multiples (continuous) where scenarios
# are scored hit/miss, which is worth roughly an order of magnitude in
# statistical power. See docs/backtest_findings.md §3.
#
# A live run is also a blind sample in its own right, since its outcome
# window lies entirely in the future. import_live_runs.py folds those in.
#
# launchd starts this at login, every 15 minutes and at Monday 07:30. It hands
# over to deploy/live_schedule.py, which decides what is due: each market once
# from Monday 07:30, with catch-up and hourly retries until Monday 23:59. It
# prints nothing when nothing is due. See deploy/SCHEDULING.md.
#
# Usage:
#   ./deploy/live_runs.sh              # what launchd runs
#   ./deploy/live_runs.sh --status     # this week's state
#   ./deploy/live_runs.sh --dry-run    # what it would do now
# To analyse one market by hand, at any time (the gate then skips it that week):
#   .venv/bin/python main.py run BTCUSD --profile swing
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PY="$PROJECT_DIR/.venv/bin/python"

[ -x "$PY" ] || { echo "❌ No venv python at $PY" >&2; exit 1; }
cd "$PROJECT_DIR"
exec "$PY" deploy/live_schedule.py "$@"
