#!/bin/bash
# Item 5 of "up to 7" (18 Dec 2026): one live run per market with the release-fixes code, in an isolated
# copy of the project (code from git archive, data copied from ~/dev/LLM_Stock_Analyst), so the live record is
# not touched. The command is the Monday gate's (deploy/live_schedule.py): main.py run <SYM> --profile swing under
# caffeinate, in launchd's plain environment (no --telegram, so nothing is sent), then import_live_runs.py.
# Usage: run3.sh <test copy dir> <results dir>
set -u
TR="$1"; OUT="$2"; mkdir -p "$OUT"
PY=/Users/alisa/dev/LLM_Stock_Analyst/.venv/bin/python
ENVV=(HOME="$HOME" USER="$USER" LOGNAME="$USER" SHELL=/bin/zsh TMPDIR="$(getconf DARWIN_USER_TEMP_DIR)"
      LANG=en_US.UTF-8 PATH=/Users/alisa/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin)
cd "$TR" || exit 1
for SYM in BTCUSD SPXUSD XAUUSD; do
  start=$(date +%s); echo "$(date '+%F %T') start $SYM" >> "$OUT/summary.log"
  env -i "${ENVV[@]}" /usr/bin/caffeinate -i -s "$PY" main.py run "$SYM" --profile swing > "$OUT/$SYM.log" 2>&1
  rc=$?
  echo "$(date '+%F %T') end $SYM exit=$rc ($(( $(date +%s) - start ))s)" >> "$OUT/summary.log"
done
env -i "${ENVV[@]}" "$PY" import_live_runs.py > "$OUT/import.log" 2>&1
echo "$(date '+%F %T') import exit=$?" >> "$OUT/summary.log"
mkdir -p "$OUT/data"
rsync -a "$TR/_history" "$TR/_store" "$TR/_backtest_store" "$TR/_backtest_history" "$OUT/data/"
echo "$(date '+%F %T') results copied to $OUT/data" >> "$OUT/summary.log"
cat "$OUT/summary.log"
