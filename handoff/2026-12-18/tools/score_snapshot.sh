#!/bin/bash
# Score BTCUSD, SPXUSD, XAUUSD on the fixed price snapshot, offline, and summarise.
# Usage: score_snapshot.sh <worktree dir> <label> [extra backtest_signals.py args]
wt="$1"; label="$2"; shift 2
T=/Volumes/ATM_project/claude-scratch/elliott-public-repo/tools
SNAP=/Volumes/ATM_project/claude-scratch/elliott-public-repo/data_snapshot
cd "$wt" || exit 1
PATH=$T/guardbin:/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
  sandbox-exec -p '(version 1)(allow default)(deny network-outbound (remote ip))' \
  ~/dev/LLM_Stock_Analyst/.venv/bin/python -B backtest_signals.py BTCUSD SPXUSD XAUUSD \
  --prices-snapshot "$SNAP" --out "$T/waterfall/$label.json" "$@" > "$T/waterfall/$label.txt" 2>&1 || { echo "FAILED, see $T/waterfall/$label.txt"; tail -5 "$T/waterfall/$label.txt"; exit 1; }
~/dev/LLM_Stock_Analyst/.venv/bin/python -I -B "$T/summarise.py" "$T/waterfall/$label.json" "$label"
