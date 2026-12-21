#!/usr/bin/env python3
"""
backtest_signals.py — score recorded signals as paper trades
═════════════════════════════════════════════════════════════

Loads signals from trades.jsonl and plays each one on hourly prices from the
time it was issued (rules: src/backtest.py). The totals come three ways: all
signals that were issued as trades; the issued ones that pass today's checks
(src/engine/validation.py, final_check); and the ones that fail them, scored
as shadow trades, including signals the checks rejected when they were made.

--baseline adds the coin-flip test (src/baseline.py): every signal is also
scored as its mirror image, the same trade in the other direction, and the
real total is compared with what random directions would have given.

Supports two stores:
  _history/            — signals from live runs (default)
  _backtest_history/   — signals from historical_analysis.py

Prices come from a fixed snapshot (--prices-snapshot, reproducible) or are
downloaded from Yahoo Finance, starting before the earliest signal.

Usage:
    # Live signals, prices downloaded (what deploy/accumulate.sh runs)
    python backtest_signals.py SPXUSD
    python backtest_signals.py SPXUSD --store _backtest_history

    # Reproducible: the fixed snapshot, all three markets, results to a file
    python backtest_signals.py BTCUSD SPXUSD XAUUSD \\
        --prices-snapshot ../data_snapshot --out results.json

    # The coin-flip test as well (default 100,000 draws, seed 20261218)
    python backtest_signals.py BTCUSD SPXUSD XAUUSD \\
        --prices-snapshot ../data_snapshot --baseline --out results.json

    # Options
    python backtest_signals.py SPXUSD -v --limit 20
    python backtest_signals.py SPXUSD --signal abc123
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

import pandas as pd

from src.config import resolve_symbol, HISTORY_DIR, PROJECT_ROOT
from src.backtest import score_signals, summarize, load_signals, CHECK_GROUPS
from src.baseline import coin_flip_baseline, DEFAULT_DRAWS, DEFAULT_SEED
from src.scoring_data import (
    load_snapshot, snapshot_as_of, download_hourly, download_start_for, canonical_sha256,
)

SEP = "─" * 100
SEP2 = "═" * 100


def load_signals_from_store(symbol: str, store_dir: Path) -> list[dict]:
    """Load signals from a trades.jsonl in any store directory."""
    return load_signals(store_dir, symbol)


def main():
    parser = argparse.ArgumentParser(description="Score recorded signals as paper trades")
    parser.add_argument("symbols", nargs="+", metavar="SYMBOL",
                        help="One or more symbols (SPXUSD, BTCUSD, ...)")
    parser.add_argument("--limit", "-l", type=int, default=None,
                        help="Score only the last N rows of each symbol (default: all)")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--signal", "-s", default=None, help="Signal ID prefix")
    parser.add_argument("--store", default=None,
                        help="Store directory holding <SYMBOL>/trades.jsonl. Default _history "
                             "(live runs). Use _backtest_history for historical_analysis.py runs "
                             "— NOT _backtest_store, which holds run snapshots, not trades.")
    parser.add_argument("--prices-snapshot", default=None, metavar="DIR",
                        help="Score on a fixed hourly price snapshot (<SYMBOL>_1h.parquet + "
                             "snapshot.json) instead of downloading prices")
    parser.add_argument("--as-of", default=None, metavar="UTC",
                        help="Scoring cut-off (ISO time). Default: the snapshot's time, "
                             "or now when prices are downloaded")
    parser.add_argument("--out", "--export", "-e", dest="out", default=None, metavar="PATH",
                        help="Write every result and the summary to this JSON file")
    parser.add_argument("--baseline", action="store_true",
                        help="Also run the coin-flip test (src/baseline.py): every signal scored "
                             "as its mirror image, the real total against random directions")
    parser.add_argument("--draws", type=int, default=DEFAULT_DRAWS, metavar="N",
                        help=f"Random draws of the coin-flip test (default {DEFAULT_DRAWS:,}); "
                             "the exact numbers do not depend on it")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, metavar="S",
                        help=f"Seed of the draws (default {DEFAULT_SEED})")
    args = parser.parse_args()
    if args.draws < 0:
        parser.error("--draws must be 0 or more")

    store_path = PROJECT_ROOT / args.store if args.store else HISTORY_DIR
    store_label = args.store or "_history"

    symbols, signals = [], []
    for name in args.symbols:
        symbol = resolve_symbol(name)["symbol"]
        rows = load_signals(store_path, symbol)
        if args.limit:
            rows = rows[-args.limit:]
        if args.signal:
            rows = [s for s in rows if (s.get("signal_id") or "").startswith(args.signal)]
        symbols.append(symbol)
        signals.extend(rows)

    print(f"\n{SEP2}")
    print(f"  SIGNAL BACKTEST — {', '.join(symbols)}")
    print(f"  Store: {store_label}  |  Prices: {args.prices_snapshot or 'Yahoo Finance download'}")
    print(SEP2)

    if not signals:
        print(f"\n  No signals found in {store_path} for {', '.join(symbols)}")
        sys.exit(1 if args.signal else 0)

    prices, as_of, price_info = _load_prices(symbols, signals, args.prices_snapshot)
    if args.as_of:
        as_of = pd.Timestamp(args.as_of).tz_convert("UTC") if pd.Timestamp(args.as_of).tzinfo \
            else pd.Timestamp(args.as_of).tz_localize("UTC")
    print(f"  Scored as of {as_of.isoformat()}  |  {len(signals)} row(s)")

    results = score_signals(signals, prices, as_of_utc=as_of)
    summary = summarize(results)

    _print_results(results, args.verbose)
    _print_summary(results, summary)

    baseline = None
    if args.baseline:
        baseline = coin_flip_baseline(signals, results, prices, as_of_utc=as_of,
                                      draws=args.draws, seed=args.seed)
        _print_baseline(baseline)

    if args.out:
        payload = {
            "scored_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "as_of_utc": as_of.isoformat(),
            "store": store_label,
            "prices": price_info,
            "summary": summary,
            "results": results,
        }
        if baseline is not None:
            payload["baseline"] = baseline
        Path(args.out).write_text(json.dumps(payload, indent=1, default=str))
        print(f"  📁 Results written to {args.out}")


def _load_prices(symbols: list[str], signals: list[dict], snapshot_dir: str | None):
    """Hourly bars per market: the snapshot when given, else one download per
    market starting before its earliest signal (not the last 60 days)."""
    if snapshot_dir:
        prices = load_snapshot(snapshot_dir, symbols)
        as_of = snapshot_as_of(snapshot_dir)
        source = f"snapshot {Path(snapshot_dir).resolve()}"
    else:
        prices = {}
        for sym in symbols:
            times = [s.get("timestamp") for s in signals if s["market"] == sym]
            prices[sym] = download_hourly(resolve_symbol(sym)["ticker"], download_start_for(times))
        as_of = pd.Timestamp.now(tz="UTC")
        source = "Yahoo Finance via yfinance"
    info = {sym: {"source": source, "rows": len(df),
                  "first_bar_utc": df.index[0].isoformat(),
                  "last_bar_utc": df.index[-1].isoformat(),
                  "sha256_canonical_csv": canonical_sha256(df)}
            for sym, df in prices.items()}
    return prices, as_of, info


def _fmt_r(x) -> str:
    return f"{x:+.2f}R" if isinstance(x, (int, float)) else "—"


_CHECK_NAMES = {"trade_geometry": "geometry", "reward_to_risk": "R:R",
                "wave_invalidation": "invalidation"}


def _checks_cell(r: dict) -> str:
    """'pass'; 'fail R:R 2.33' or 'fail geometry' for an issued signal that
    today's checks reject; 'rejected …' for one rejected when it was made."""
    if r.get("passes_checks"):
        return "pass"
    what = _CHECK_NAMES.get(r.get("failed_check"), str(r.get("failed_check")))
    if r.get("failed_check") == "reward_to_risk" and r.get("rr_zone_middle") is not None:
        what += f" {r['rr_zone_middle']:.2f}"
    return ("fail " if r.get("issued") else "rejected ") + what


def _print_results(results: list[dict], verbose: bool):
    print(f"\n{SEP}")
    print(f"  INDIVIDUAL RESULTS ({len(results)})")
    print(SEP)
    print(f"\n  {'Market':<7} {'Signal time':<17} {'Hz':<8} {'Dir':<5} {'Status':<18} {'Checks':<17} "
          f"{'Fill time':<17} {'Fill':>10} {'Exit':>10} {'Exit reason':<14} {'R gross':>8} {'R net':>8}")
    for r in results:
        status = r["status"]
        if status == "open":
            status = f"open ({_fmt_r(r.get('unrealized_r_gross'))})"
        fill = f"{r['fill_price']:,.2f}" if r.get("fill_price") else "—"
        exit_p = f"{r['exit_price']:,.2f}" if r.get("exit_price") else "—"
        print(f"  {r['market']:<7} {str(r['signal_time_utc'])[:16]:<17} {str(r['horizon'])[:8]:<8} "
              f"{str(r['direction'])[:5]:<5} {status:<18} {_checks_cell(r):<17} "
              f"{str(r.get('fill_time_utc') or '—')[:16]:<17} "
              f"{fill:>10} {exit_p:>10} {str(r.get('exit_reason') or '—'):<14} "
              f"{_fmt_r(r.get('r_gross')):>8} {_fmt_r(r.get('r_net')):>8}")
        if verbose and r.get("status_detail"):
            print(f"  {'':<7} {r['ref']}: {r['status_detail']}")
        if verbose and not r.get("passes_checks"):
            print(f"  {'':<7} checks ({r.get('check_source')}): {'; '.join(r.get('check_reasons') or [])}")


def _print_group(group: dict, title: str):
    """One line per market and one for all markets, for a group of rows."""
    acc = group["accounting"]
    rows = ", ".join(f"{k} {v}" for k, v in acc.items()
                     if k not in ("rows", "by_check", "not_issued"))
    print(f"\n{SEP}")
    print(f"  {title}")
    print(SEP)
    print(f"  {acc['rows']} row(s)" + (f": {rows}" if rows else ""))
    if acc.get("by_check"):
        print("  Failed check: " + ", ".join(f"{_CHECK_NAMES.get(k, k)} {v}"
                                             for k, v in acc["by_check"].items())
              + (f"; {acc['not_issued']} of them rejected when made, never issued"
                 if acc.get("not_issued") else ""))
    for key in [k for k in group if k not in ("accounting", "total")] + ["total"]:
        s = group[key]
        label = "ALL" if key == "total" else key
        if not s["trades"]:
            print(f"    {label:<8} 0 trades")
            continue
        g, n = s["gross"], s["net"]
        print(f"    {label:<8} {s['trades']:>3} trades {g['won']:>3} won  "
              f"total {g['total_r']:+.2f}R gross {n['total_r']:+.2f}R net  "
              f"mean {n['mean_r']:+.2f}R  median {n['median_r']:+.2f}R net")


def _print_summary(results: list[dict], summary: dict):
    acc = summary["accounting"]
    statuses = ", ".join(f"{k} {v}" for k, v in acc.items()
                         if k not in ("rows", "issued", "not_issued"))
    print(f"\n{SEP}")
    print("  WHERE EVERY ROW WENT")
    print(SEP)
    print(f"  {acc['rows']} row(s): {acc['issued']} issued as trades ({statuses}); "
          f"{acc['not_issued']} rejected by the checks when made, never issued")
    print(f"  Today's checks: {summary['pass_checks']['accounting']['rows']} issued row(s) pass, "
          f"{summary['fail_checks']['accounting']['rows']} row(s) fail")

    for key in [k for k in summary if k not in ("accounting", "total", *CHECK_GROUPS)] + ["total"]:
        s = summary[key]
        label = "ALL MARKETS" if key == "total" else key
        print(f"\n{SEP}")
        print(f"  AGGREGATE PERFORMANCE, ALL ISSUED SIGNALS — {label}")
        print(SEP)
        if not s["trades"]:
            print("\n  Completed trades:  0")
            continue
        g, n = s["gross"], s["net"]
        pf = lambda x: f"{x:.2f}" if x is not None else "—"
        print(f"""
  Completed trades:  {s['trades']}
  Won:               {g['won']} ({g['win_rate_pct']}%) gross, {n['won']} net
  Mean R:            {g['mean_r']:+.2f}R gross, {n['mean_r']:+.2f}R net
  Median R:          {g['median_r']:+.2f}R gross, {n['median_r']:+.2f}R net
  Total R:           {g['total_r']:+.2f}R gross, {n['total_r']:+.2f}R net
  Profit factor:     {pf(g['profit_factor'])} gross, {pf(n['profit_factor'])} net""")

    closed = [r for r in results if r["status"] == "filled" and r["issued"]]
    for label, key in [("By horizon", "horizon"),
                       ("By entry model", "entry_model"),
                       ("By context", "trade_context"),
                       # Keeps SUPPRESS_SIGNALS_CONTRADICTING_LEAD falsifiable:
                       # suppressed signals are still recorded and scored, so
                       # this row is the evidence that either supports the
                       # filter or overturns it.
                       ("By lead alignment", "lead_alignment")]:
        groups: dict[str, list] = {}
        for r in closed:
            groups.setdefault(r.get(key) or "unknown", []).append(r["r_net"])
        if len(groups) > 1:
            print(f"\n  {label} (net R):")
            for cat, vals in sorted(groups.items()):
                won = sum(1 for v in vals if v > 0)
                print(f"    {cat:<26} {len(vals):>3} trades  {won:>3} won  "
                      f"mean {sum(vals) / len(vals):+.2f}R  total {sum(vals):+.2f}R")

    _print_group(summary["pass_checks"], "ISSUED SIGNALS THAT PASS TODAY'S CHECKS")
    _print_group(summary["fail_checks"],
                 "SIGNALS THAT FAIL THE CHECKS: shadow trades, what the checks remove")

    ct = summary["total"]["trades"]
    if ct >= 10:
        total_r = summary["total"]["net"]["total_r"]
        pf_net = summary["total"]["net"]["profit_factor"]
        verdict = ("PROFITABLE" if total_r > 0 and (pf_net or 0) > 1.5 else
                   "MARGINALLY PROFITABLE" if total_r > 0 else "NOT PROFITABLE")
        print(f"\n  ASSESSMENT (net of costs): {verdict} — {total_r:+.2f}R over {ct} trades")
    else:
        print(f"\n  ℹ Need ≥10 completed trades for assessment (have {ct})")
    print(f"\n{SEP2}\n")


_BASELINE_GROUPS = {
    "all_issued": "All issued",
    "all_issued_without_largest": "All issued, without the largest trade",
    "pass_checks": "Passing today's checks",
    "pass_checks_without_largest": "Passing, without the largest trade",
}


def _print_baseline(b: dict):
    """The coin-flip test (src/baseline.py), one block per group."""
    print(f"\n{SEP}")
    print("  COIN-FLIP TEST: does the system pick the direction better than chance?")
    print(SEP)
    print("  Every signal is also scored as its mirror image: the same trade in the other direction,\n"
          "  at the same distances from the price when it was issued. Chance = a fair coin choosing\n"
          "  the signal or its twin: one coin per signal, or one per market and day (stricter: a\n"
          "  day's signals on a market share one view). Exact over all combinations; net R.")
    twins = ", ".join(f"{k} {v}" for k, v in b["twin_accounting"].items())
    print(f"  Twins: {twins}" + (f"; {b['left_out_without_price']} row(s) without a price left out"
                                 if b["left_out_without_price"] else ""))
    print(f"\n  {'Group':<40} {'Sig':>4} {'Trades':>6} {'Real':>9} {'Twins':>9}   "
          f"{'Coin per':<10} {'Mean':>8} {'5%':>8} {'50%':>8} {'95%':>8}  {'Chance >= real':>14}")
    worst = 0.0
    for key, g in b["groups"].items():
        label = _BASELINE_GROUPS.get(key) or f"{key.removeprefix('market_')} (all issued)"
        for n, unit in enumerate(("per_signal", "per_day")):
            e, d = g[unit]["exact"], g[unit]["draws"]
            if "share_at_or_above_real" in d:
                worst = max(worst, abs(d["share_at_or_above_real"] - e["share_at_or_above_real"]))
            head = (f"  {label:<40} {g['signals']:>4} {g['trades']:>6} {_fmt_r(g['real_total_r']):>9} "
                    f"{_fmt_r(g['all_twins_total_r']):>9}" if n == 0 else f"  {'':<40} {'':>4} {'':>6} {'':>9} {'':>9}")
            print(f"{head}   {'signal' if unit == 'per_signal' else 'market-day':<10} "
                  f"{_fmt_r(e['mean_r']):>8} {_fmt_r(e['p5_r']):>8} {_fmt_r(e['p50_r']):>8} "
                  f"{_fmt_r(e['p95_r']):>8}  {e['share_at_or_above_real']:>13.1%}")
        if g.get("left_out"):
            print(f"  {'':<40} left out: {g['left_out']['ref']} ({_fmt_r(g['left_out']['r_net'])})")
    if b["draws"]:
        print(f"\n  {b['draws']:,} random draws (seed {b['seed']}) agree with the exact numbers: "
              f"the share differs by at most {worst:.2%}.")
    print(f"\n{SEP2}\n")


if __name__ == "__main__":
    main()
