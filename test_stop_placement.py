#!/usr/bin/env python3
"""
test_stop_placement.py — does the wave count earn its stop?
═══════════════════════════════════════════════════════════

The signal-layer result that motivated this: 8 completed BTCUSD trades returned
+50.84R, and every winner exited on TRAILING_STOP rather than at an Elliott Wave
target. Average win +10.77R against average loss -1.00R. So the money came from
the payoff ratio — a tight stop plus a trailing exit — not from the count
predicting where price would go.

That suggests the wave count's real contribution may be *stop placement*: a
structurally-justified invalidation is tighter than an arbitrary percentage
without being hit more often, and a tighter stop mechanically raises every
R-multiple. This script tests that claim directly.

Method — PAIRED, which is the whole point:

  Take each recorded signal. Re-simulate it with the identical entry, targets and
  exit rules, changing ONLY the stop: the model's structural stop versus a fixed
  percentage from entry. Same signal, same bars, same everything else, so the
  difference is attributable to the stop and nothing else.

  A paired test needs a fraction of the samples an unpaired one does, because the
  trade-to-trade variance — which is enormous here — cancels. This is answerable
  at n≈20-30 rather than n≈300.

What "wins" means: mean R. R already normalises by risk, so a wider stop is not
penalised for risking more, and a tighter stop is not rewarded for it. If the
structural stop is merely tighter, R stays flat and the count adds nothing. If
it is tighter AND survives, R rises and the count is doing real work.

Usage:
    python test_stop_placement.py BTCUSD
    python test_stop_placement.py BTCUSD --pcts 0.5,1,2,3
    python test_stop_placement.py BTCUSD --store _backtest_history
"""
import argparse
import copy
import json
import math
import statistics
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

from src.backtest import backtest_signal, find_repeats, is_issued, signal_time, _STATUS
from src.config import PROJECT_ROOT, HISTORY_DIR, resolve_symbol
from src.scoring_data import download_hourly, download_start_for
from backtest_signals import load_signals_from_store

# Outcomes of a closed trade, taken from the engine itself. The old
# hand-written list said "ALL_TARGETS_HIT" (the engine says "ALL_TARGETS"), so
# every trade that reached all its targets was dropped, and its "EXPIRED"
# matched signals that never filled, which have no R.
CLOSED = frozenset(o for o, status in _STATUS.items() if status == "filled")


def _entry_ref(sig: dict) -> float | None:
    ez = sig.get("entry_zone") or []
    vals = [float(v) for v in ez if isinstance(v, (int, float))]
    return sum(vals) / len(vals) if vals else None


def _fixed_stop(sig: dict, pct: float) -> float | None:
    """A stop `pct` away from the entry, on the losing side."""
    entry = _entry_ref(sig)
    if entry is None:
        return None
    d = sig.get("direction")
    if d == "LONG":
        return entry * (1 - pct / 100)
    if d == "SHORT":
        return entry * (1 + pct / 100)
    return None


def _run(sig: dict, ticker: str, prices, stop: float | None = None) -> dict | None:
    s = copy.deepcopy(sig)
    if stop is not None:
        s["stop_loss"] = stop
    ts = signal_time(s)
    if ts is None:
        return None
    try:
        return backtest_signal(s, ticker, ts.isoformat(), prices=prices)
    except Exception:
        return None


def issued_signals(symbol: str, store: Path) -> list[dict]:
    """The issued trades of a store. A signal the checks rejected is recorded
    too (issued false, src/engine/history.py), but no trader ever saw its stop."""
    return [s for s in load_signals_from_store(symbol, store) if is_issued(s)]


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("symbol")
    ap.add_argument("--store", default=None,
                    help="Store holding <SYMBOL>/trades.jsonl (default _history)")
    ap.add_argument("--pcts", default="0.5,1,2,3",
                    help="Fixed stop distances to compare against, in %% from entry")
    args = ap.parse_args()

    info = resolve_symbol(args.symbol)
    symbol, ticker = info["symbol"], info["ticker"]
    store = (PROJECT_ROOT / args.store) if args.store else HISTORY_DIR
    pcts = [float(x) for x in args.pcts.split(",") if x.strip()]

    signals = issued_signals(symbol, store)
    if not signals:
        print(f"No signals in {store}/{symbol}/trades.jsonl")
        return
    # One download for every run below, reaching back past the earliest signal.
    prices = download_hourly(ticker, download_start_for([s.get("timestamp") for s in signals]))

    print(f"\n{'═' * 84}")
    print(f"  STOP PLACEMENT — {symbol}: does the structural stop beat a fixed one?")
    print(f"  {len(signals)} recorded signal(s) from {store.name}")
    print(f"{'═' * 84}\n")

    # Each signal once: a re-issued one (find_repeats) is the same trade. Keyed
    # by row, because a signal_id repeats across UPDATEs.
    repeats = find_repeats(signals)
    keyed = {f"{s.get('run_id')}/{s.get('signal_id')}#{s.get('row', i)}": s
             for i, s in enumerate(signals) if i not in repeats}

    # ── baseline: the model's own stop ──
    base = {}
    for sid, sig in keyed.items():
        r = _run(sig, ticker, prices)
        if r and r.get("outcome") in CLOSED:
            base[sid] = r

    if not base:
        print("  No signals completed — nothing to compare yet.")
        return

    entry_dists = []
    for sid in base:
        sig = keyed[sid]
        e, st = _entry_ref(sig), sig.get("stop_loss")
        if e and isinstance(st, (int, float)) and e > 0:
            entry_dists.append(abs(e - st) / e * 100)
    med_dist = statistics.median(entry_dists)
    print(f"  structural stop distance: median {med_dist:.2f}% "
          f"(range {min(entry_dists):.2f}–{max(entry_dists):.2f}%)\n")

    # THE comparison that matters. R divides by risk, so a wider fixed stop
    # mechanically scores lower R for the same price move whether or not the
    # structural stop is skilful — which makes "structural beats fixed 3%" a
    # statement about stop WIDTH, not about the wave count. Matching the fixed
    # stop to the structural median removes that advantage: same risk budget,
    # so any remaining difference is placement, which is the actual claim.
    if med_dist not in pcts:
        pcts = sorted(pcts + [round(med_dist, 2)])
    matched = round(med_dist, 2)

    b_rs = [base[s]["r_captured"] for s in base]
    print(f"{'stop':>14} {'n':>4} {'stopped out':>12} {'mean R':>9} {'total R':>9} "
          f"{'paired Δ':>10} {'t':>7}")
    print("  " + "─" * 80)
    print(f"{'structural':>14} {len(b_rs):>4} "
          f"{sum(1 for s in base if base[s]['outcome'] == 'STOP_LOSS'):>12} "
          f"{statistics.mean(b_rs):>+8.2f}R {sum(b_rs):>+8.2f}R {'—':>10} {'—':>7}")

    for pct in pcts:
        alt, deltas = {}, []
        for sid, sig in keyed.items():
            if sid not in base:
                continue
            st = _fixed_stop(sig, pct)
            if st is None:
                continue
            r = _run(sig, ticker, prices, st)
            if r and r.get("outcome") in CLOSED:
                alt[sid] = r
                deltas.append(base[sid]["r_captured"] - r["r_captured"])
        if not alt:
            continue
        a_rs = [alt[s]["r_captured"] for s in alt]
        # Paired t on the per-signal difference: the trade-to-trade variance that
        # swamps an unpaired comparison cancels here, because both arms are the
        # same trade.
        t = ""
        if len(deltas) > 1:
            sd = statistics.stdev(deltas)
            t = f"{statistics.mean(deltas) / (sd / math.sqrt(len(deltas))):+.2f}" \
                if sd > 1e-9 else "inf"
        tag = f"fixed {pct}%" + (" ←matched" if pct == matched else "")
        print(f"{tag:>14} {len(a_rs):>4} "
              f"{sum(1 for s in alt if alt[s]['outcome'] == 'STOP_LOSS'):>12} "
              f"{statistics.mean(a_rs):>+8.2f}R {sum(a_rs):>+8.2f}R "
              f"{statistics.mean(deltas):>+9.2f}R {t:>7}")

    n = len(b_rs)
    print(f"\n  Paired Δ is (structural − fixed) per signal; positive favours the "
          f"wave count.")
    print(f"  Read the ←matched row ({matched}%) and ignore the rest: it is distance-matched "
          f"to the\n    structural median, so it isolates PLACEMENT. The wider rows flatter "
          f"the wave count\n    mechanically — R divides by risk, so a wider stop scores "
          f"lower R for the same move.")
    if n < 20:
        print(f"  ⚠ n={n}. A paired test needs ~20-30 to be worth reading; below that "
              f"this is a\n    pipeline check, not a result.")
    print(f"  ⚠ Same-regime caveat applies: these trades share one market period, so "
          f"they are\n    not {n} independent tests of stop placement.")


if __name__ == "__main__":
    main()
