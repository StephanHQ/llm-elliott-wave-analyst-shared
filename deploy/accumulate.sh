#!/usr/bin/env bash
# deploy/accumulate.sh — grow the blind backtest sample, and keep the cache alive
# ──────────────────────────────────────────────────────────────────────────────
# The backtest is sample-limited, not engineering-limited. Genuinely blind and
# sentiment-complete cutoffs begin 2026-02-28 (the exchange 180-day cache floor)
# and grow ~1 per symbol per month, so reaching a decidable n is a matter of
# running this on a schedule for months. See docs/backtest_findings.md §6.
#
# Two jobs, one script:
#   --cache-only   refresh _cache/sentiment_history (run WEEKLY)
#   (no flag)      refresh the cache, then record one as-of run per symbol
#                  into _backtest_store/ (run MONTHLY)
#
# Scoring is deliberately NOT run here: a run needs ~90 days of forward bars
# before it can be resolved. Score on demand with
#     python backtest_scenarios.py BTCUSD
#
# Usage:
#   ./deploy/accumulate.sh                # monthly: cache + one run per symbol
#   ./deploy/accumulate.sh --cache-only   # weekly: cache only
#   ./deploy/accumulate.sh --dry-run      # show what would run
set -uo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PY="$PROJECT_DIR/.venv/bin/python"
LOG_DIR="$PROJECT_DIR/_backtest_history/_accumulate_logs"
TODAY="$(date +%F)"

# ── Which symbols are safe to accumulate ──────────────────────────────────────
# ONLY symbols whose sentiment the cache can genuinely answer for. The cache
# holds one venue symbol's derivatives (BTCUSDT) and one COT market (GOLD);
# src/sentiment_history.py now withholds rather than substitutes, so an ETHUSD
# run would be recorded with its derivatives ABSENT — a weaker sample entry, not
# a comparable one. Adding a symbol here means extending the cache first.
SYMBOLS=(BTCUSD SPXUSD XAUUSD)

# ── Frozen analysis configuration (see tag analysis-v1) ───────────────────────
# Runs only pool into one sample if they were produced the same way. `swing` is
# the profile the live pipeline uses, so this measures what actually ships
# rather than the weaker 4-timeframe sweep described in §5. Do not change these
# while accumulating; changing them starts a new sample.
PROFILE="swing"
SENTIMENT="as_of"

CACHE_ONLY=false
DRY_RUN=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        --cache-only) CACHE_ONLY=true; shift ;;
        --dry-run)    DRY_RUN=true; shift ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done

mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/${TODAY}$([ "$CACHE_ONLY" = true ] && echo '-cache' || echo '-accumulate').log"

log() { echo "[$(date +%FT%T)] $*" | tee -a "$LOG"; }

if [ ! -x "$PY" ]; then
    echo "❌ No venv python at $PY" >&2
    exit 1
fi

cd "$PROJECT_DIR" || exit 1

log "═══ accumulate.sh  $TODAY  (cache_only=$CACHE_ONLY dry_run=$DRY_RUN) ═══"

# ── 1. Sentiment cache ────────────────────────────────────────────────────────
# Rebuilds MERGE (build_sentiment_history.py), so this can only add data — the
# 180-day floor already captured is preserved. That is exactly why it must run
# often: dates never captured before they age past the cap are unrecoverable.
if [ "$DRY_RUN" = true ]; then
    log "would run: $PY build_sentiment_history.py"
else
    log "→ refreshing sentiment cache"
    if "$PY" build_sentiment_history.py >>"$LOG" 2>&1; then
        log "  ✓ cache refreshed"
    else
        log "  ⚠ cache refresh FAILED (exit $?) — continuing; the merge means the"
        log "    existing cache is intact, but today's readings may be missing"
    fi
fi

if [ "$CACHE_ONLY" = true ]; then
    log "═══ done (cache only) ═══"
    exit 0
fi

# ── 2. One as-of run per symbol ───────────────────────────────────────────────
# --date TODAY is genuinely blind: the outcome window is entirely in the future,
# which no amount of training data can leak. This is the property the 14-date
# 2024/25 sweep could not have (§5).
failed=0
for sym in "${SYMBOLS[@]}"; do
    if [ "$DRY_RUN" = true ]; then
        log "would run: $PY historical_analysis.py $sym --date $TODAY --profile $PROFILE --sentiment $SENTIMENT"
        continue
    fi
    log "→ $sym  (as-of $TODAY, profile=$PROFILE, sentiment=$SENTIMENT)"
    if "$PY" historical_analysis.py "$sym" --date "$TODAY" \
            --profile "$PROFILE" --sentiment "$SENTIMENT" >>"$LOG" 2>&1; then
        log "  ✓ $sym recorded"
    else
        log "  ✗ $sym FAILED (exit $?) — see $LOG"
        failed=$((failed + 1))
    fi
done

# ── 3. Fold live runs into the scored sample ─────────────────────────────────
# A live run is as-of NOW with its outcome entirely in the future — the cleanest
# blind observation the project produces, and stronger than a reconstructed one
# because the sentiment it saw was real. They land in _history/ while the scorer
# reads _backtest_store/, so without this they are simply never counted.
# Idempotent, so it is safe on every invocation.
log "→ importing live runs into the scored sample"
if "$PY" import_live_runs.py >>"$LOG" 2>&1; then
    log "  ✓ live runs imported"
else
    log "  ⚠ live-run import FAILED (exit $?) — see $LOG"
    failed=$((failed + 1))
fi

# ── 4. Score the SIGNAL layer ────────────────────────────────────────────────
# Signals are measured in R-multiples, which are continuous, where scenarios are
# scored on a binary hit/miss. That difference is worth an order of magnitude in
# statistical power: establishing a +3R mean needs ~30-70 completed trades
# (months at ~3/week), against 81-760 binary observations accruing at ~19/yr
# (years to decades). This is the layer that can actually answer the edge
# question, so it is scored every run rather than on demand.
# Two stores, deliberately: _history holds LIVE signals, _backtest_history holds
# the ones historical_analysis.py just produced. (_backtest_store holds run
# snapshots, not trades — the old docs pointed at it and silently found nothing.)
log "→ scoring the signal layer"
for sym in "${SYMBOLS[@]}"; do
    "$PY" backtest_signals.py "$sym" --store _backtest_history >>"$LOG" 2>&1 || true
    "$PY" test_stop_placement.py "$sym" >>"$LOG" 2>&1 || true
    if "$PY" backtest_signals.py "$sym" >>"$LOG" 2>&1; then
        summary=$(grep -E "Completed trades:|Total R:|contradicts_lead" "$LOG" | tail -3)
        log "  ✓ $sym scored"
        [ -n "$summary" ] && echo "$summary" | while read -r l; do log "      $l"; done
    else
        log "  ⚠ $sym signal scoring failed (exit $?) — see $LOG"
    fi
done

if [ "$failed" -gt 0 ]; then
    log "═══ done with $failed failure(s) ═══"
    exit 1
fi
log "═══ done — $TODAY added to the sample for: ${SYMBOLS[*]} ═══"
log "    score once ~90d of forward bars exist:  $PY backtest_scenarios.py <SYMBOL>"
