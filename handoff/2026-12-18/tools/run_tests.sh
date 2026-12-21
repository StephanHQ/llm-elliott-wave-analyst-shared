#!/bin/bash
# Run test scripts offline: outbound network denied by sandbox-exec, a guard `claude` first on PATH.
# Usage: run_tests.sh <worktree dir> <label> test_a.py test_b.py ...
wt="$1"; label="$2"; shift 2
T=/Volumes/ATM_project/claude-scratch/elliott-public-repo/tools
cd "$wt" || exit 1
OUTDIR=$T/testruns/$label; mkdir -p "$OUTDIR"
: > $T/guardbin/invocations.log
for t in "$@"; do
  start=$(date +%s)
  PATH=$T/guardbin:/usr/bin:/bin MPLBACKEND=Agg PYTHONDONTWRITEBYTECODE=1 \
    sandbox-exec -p '(version 1)(allow default)(deny network-outbound (remote ip))' \
    ~/dev/LLM_Stock_Analyst/.venv/bin/python -B "$t" > "$OUTDIR/$t.out" 2>&1
  rc=$?
  echo "$t exit=$rc ($(( $(date +%s) - start ))s) last: $(grep -v '^\s*$' "$OUTDIR/$t.out" | tail -1 | cut -c1-140)"
done
echo "guard invocations: $(wc -l < $T/guardbin/invocations.log | tr -d ' ')"
