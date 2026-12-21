#!/usr/bin/env python3
"""
quant_view.py — the numbers a quantitative reviewer asks for first
══════════════════════════════════════════════════════════════════

Scores the live signals of the record with the same scorer as
backtest_signals.py (src/backtest.py), on the fixed hourly price snapshot,
and adds:

  1. trades.csv: every live signal and what became of it (fill, exit, R,
     costs, best and worst point while open, the trend before the signal).
  2. A portfolio view in %: every trade risks the same share of the starting
     capital, trades that overlap in time count together, and a trade's
     result is booked on the UTC day it closed.
  3. Simple rules on the same signals: always long, always short, and
     "follow the trend" (the price change over the 10 or 30 calendar days
     before the signal). A rule takes every signal in its own direction: the
     real trade when the directions agree, else the signal's mirror image
     (the same distances on the other side of the price, src/baseline.py),
     scored by the same scorer on the same prices.
  4. Buy and hold of each market over the same period.
  5. Statistics: a bootstrap range for the average trade, and how many
     trades an average like this needs before chance becomes unlikely.

Offline and deterministic: no downloads, no model calls, a fixed seed. The
same record, snapshot and code always give the same output.

Usage:
  .venv/bin/python quant_view.py [--history DIR] [--snapshot DIR] [--out DIR] [--check JSON]
Defaults: the dated copy in handoff/2026-12-18 (record/_history and
data_snapshot), output to results/quant_view_2026-12-18, and a cross-check
against handoff/2026-12-18/tools/final/final_numbers.json (exit 2 if the
system's totals differ from it).
"""

import argparse
import copy
import csv
import hashlib
import json
import math
import statistics
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from src.backtest import load_signals, score_signals  # noqa: E402
from src.baseline import mirror_rows  # noqa: E402
from src.config import (  # noqa: E402
    BACKTEST_COSTS, BACKTEST_DEFAULT_MANAGEMENT, BACKTEST_DEFAULT_VALIDITY, BACKTEST_MAX_HOLD_HOURS,
)
from src.scoring_data import canonical_sha256, load_snapshot, snapshot_as_of  # noqa: E402

MARKETS = ("BTCUSD", "SPXUSD", "XAUUSD")
MARKET_NAMES = {"BTCUSD": "Bitcoin", "SPXUSD": "S&P 500", "XAUUSD": "Gold"}
RISK_PCT = 1.0                  # % of the starting capital every trade risks
TREND_DAYS = (10, 30)           # look-backs of the trend rules, calendar days
SEED = 20261218
BOOT_DRAWS = 100_000
Z_ALPHA, Z_POWER = 1.6449, 0.8416   # one-sided 5 %, 80 % power
HOUR = pd.Timedelta(hours=1)
HANDOFF = ROOT / "handoff" / "2026-12-18"


def utc(ts) -> pd.Timestamp:
    t = pd.Timestamp(ts)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


# ═══════════════════════════════════════════════════════════════
# BUILDING BLOCKS (tested in test_quant_view.py)
# ═══════════════════════════════════════════════════════════════

def trend_at(bars: pd.DataFrame, when, days: int) -> str | None:
    """LONG if the last close known at `when` is above the last close known
    `days` calendar days earlier, SHORT if below; None if either is missing
    or they are equal. A bar (indexed by its start) is known once it has
    finished, one hour after its start."""
    when = utc(when)
    done = bars.index + HOUR
    now = bars.loc[done <= when, "Close"]
    then = bars.loc[done <= when - pd.Timedelta(days=days), "Close"]
    if now.empty or then.empty:
        return None
    a, b = float(then.iloc[-1]), float(now.iloc[-1])
    return "LONG" if b > a else "SHORT" if b < a else None


def pick(results: list[dict], twin_results: list[dict], usable: list[bool], want) -> tuple[list[dict], int]:
    """A rule's result for every issued signal that has a mirror image: the
    real trade when the rule's direction want(i) agrees with the signal's, or
    the rule has none (None), else the mirror image. Returns (results, how
    many signals the rule had no direction for)."""
    out, no_view = [], 0
    for i, (r, w) in enumerate(zip(results, twin_results)):
        if not r.get("issued") or not usable[i]:
            continue
        d = want(i)
        if d is None:
            no_view += 1
        out.append(r if d is None or d == r.get("direction") else w)
    return out, no_view


def summary(rows: list[dict]) -> dict:
    """Closed trades (status filled) of a group, net R."""
    net = [r["r_net"] for r in rows if r.get("status") == "filled"]
    out = {"signals": len(rows), "trades": len(net)}
    if not net:
        return out
    out.update({
        "won": sum(1 for x in net if x > 0),
        "total_r": round(sum(net), 2),
        "without_largest_r": round(sum(net) - max(net), 2),
        "mean_r": round(statistics.mean(net), 3),
        "sd_r": round(statistics.stdev(net), 3) if len(net) > 1 else None,
    })
    return out


def portfolio(closed: list[dict], start, end, risk_pct: float = RISK_PCT) -> dict:
    """Every trade risks risk_pct % of the starting capital (not compounded);
    its net R is booked on the UTC day it closed. Daily series over the UTC
    days from start to end, both included. Trades that are open on the same
    day count together for the open risk."""
    days = pd.date_range(utc(start).normalize(), utc(end).normalize(), freq="D")
    pnl = pd.Series(0.0, index=days)
    open_count = pd.Series(0, index=days)
    open_risk = pd.Series(0.0, index=days)
    for r in closed:
        exit_day = utc(r["exit_time_utc"]).normalize()
        pnl[exit_day] += r["r_net"] * risk_pct
        on = (days >= utc(r["fill_time_utc"]).normalize()) & (days <= exit_day)
        open_count[on] += 1
        open_risk[on] += (r.get("filled_fraction") or 1.0) * risk_pct
    equity = 100.0 + pnl.cumsum()
    peak = pd.concat([pd.Series([100.0]), equity.reset_index(drop=True)]).cummax().iloc[1:]
    peak.index = days
    drawdown = (peak - equity) / peak * 100
    worst = drawdown.idxmax() if drawdown.max() > 0 else None
    sd = pnl.std()
    return {
        "risk_per_trade_pct": risk_pct,
        "days": len(days),
        "trades": len(closed),
        "total_pct": round(float(pnl.sum()), 2),
        "per_year_pct": round(float(pnl.sum()) * 365 / len(days), 1),
        "max_drawdown_pct": round(float(drawdown.max()), 2),
        "max_drawdown_until": worst.date().isoformat() if worst is not None else None,
        "sharpe_per_year": round(float(pnl.mean() / sd * math.sqrt(365)), 2) if sd > 0 else None,
        "best_day_pct": round(float(pnl.max()), 2),
        "worst_day_pct": round(float(pnl.min()), 2),
        "days_with_open_trade_pct": round(float((open_count > 0).mean() * 100), 1),
        "max_trades_open": int(open_count.max()),
        "max_open_risk_pct": round(float(open_risk.max()), 2),
    }


def daily_closes(bars: pd.DataFrame, start, end) -> pd.Series:
    """The last close of each UTC day from start to end, carried over days
    without trading (weekends, holidays)."""
    days = pd.date_range(utc(start).normalize(), utc(end).normalize(), freq="D")
    last = bars["Close"].groupby(bars.index.normalize()).last()
    return last.reindex(last.index.union(days)).ffill().reindex(days)


def hold_stats(closes: pd.Series) -> dict:
    """Buy and hold over a daily close series: change, worst drop, Sharpe on
    calendar days (like the portfolio view)."""
    ret = closes.pct_change().dropna()
    drop = (1 - closes / closes.cummax()) * 100
    return {
        "change_pct": round(float((closes.iloc[-1] / closes.iloc[0] - 1) * 100), 2),
        "max_drawdown_pct": round(float(drop.max()), 2),
        "sharpe_per_year": round(float(ret.mean() / ret.std() * math.sqrt(365)), 2) if ret.std() > 0 else None,
    }


def bootstrap_mean(values: list[float], draws: int = BOOT_DRAWS, seed: int = SEED) -> dict:
    """The average trade with a 95 % bootstrap range (trades drawn with
    replacement), the share of draws at or below zero, and the t-statistic."""
    x = np.asarray(values, dtype=float)
    n = len(x)
    rng = np.random.default_rng(seed)
    means = x[rng.integers(0, n, size=(draws, n))].mean(axis=1)
    sd = float(x.std(ddof=1)) if n > 1 else float("nan")
    return {
        "trades": n,
        "mean_r": round(float(x.mean()), 3),
        "sd_r": round(sd, 3),
        "range_low_r": round(float(np.percentile(means, 2.5)), 3),
        "range_high_r": round(float(np.percentile(means, 97.5)), 3),
        "share_at_or_below_zero": round(float((means <= 0).mean()), 4),
        "t_stat": round(float(x.mean() / (sd / math.sqrt(n))), 2) if n > 1 and sd > 0 else None,
    }


def trades_needed(mean: float, sd: float) -> int | None:
    """Trades needed to tell an average this big from zero, one-sided 5 %
    with 80 % power, if the average and spread stay as they are; None when
    the average is not above zero."""
    if mean is None or sd is None or mean <= 0 or not math.isfinite(sd):
        return None
    return math.ceil(((Z_ALPHA + Z_POWER) * sd / mean) ** 2)


# ═══════════════════════════════════════════════════════════════
# THE REPORT
# ═══════════════════════════════════════════════════════════════

def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def num_list(values) -> str:
    return ";".join(f"{float(v):g}" for v in values or [])


CSV_FIELDS = [
    "ref", "market", "signal_time_utc", "horizon", "direction", "entry_type", "order_basis",
    "entry_zone", "stop", "targets", "issued", "passes_checks", "failed_check", "status",
    "status_detail", "duplicate_of", "fill_time_utc", "fill_price", "filled_fraction",
    "exit_time_utc", "exit_price", "exit_reason", "r_gross", "cost_r", "r_net", "mfe_r", "mae_r",
    "trend_10d", "trend_30d", "mirror_status", "mirror_r_net",
]


def write_csv(path: Path, results: list[dict], twin_results: list[dict], trends: dict) -> None:
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, lineterminator="\n")
        w.writeheader()
        for i, (r, t) in enumerate(zip(results, twin_results)):
            row = {k: r.get(k) for k in CSV_FIELDS}
            row["entry_zone"] = num_list(r.get("entry_zone"))
            row["targets"] = num_list(r.get("targets"))
            row["trend_10d"], row["trend_30d"] = trends[10][i], trends[30][i]
            row["mirror_status"], row["mirror_r_net"] = t.get("status"), t.get("r_net")
            w.writerow(row)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--history", type=Path, default=HANDOFF / "record" / "_history")
    ap.add_argument("--snapshot", type=Path, default=HANDOFF / "data_snapshot")
    ap.add_argument("--out", type=Path, default=ROOT / "results" / "quant_view_2026-12-18")
    ap.add_argument("--check", type=Path, default=HANDOFF / "tools" / "final" / "final_numbers.json")
    a = ap.parse_args(argv)

    signals = [s for m in MARKETS for s in load_signals(a.history, m)]
    prices = load_snapshot(a.snapshot, list(MARKETS))
    as_of = snapshot_as_of(a.snapshot)
    results = score_signals(copy.deepcopy(signals), prices, as_of_utc=as_of)
    twins = mirror_rows(copy.deepcopy(signals))
    twin_results = score_signals(twins, prices, as_of_utc=as_of)
    usable = [t.get("mirrored_around") is not None for t in twins]

    trends = {d: [trend_at(prices[r["market"]], r["signal_time_utc"], d) for r in results]
              for d in TREND_DAYS}
    issued = [r for r in results if r.get("issued")]
    first = min(utc(r["signal_time_utc"]) for r in issued)
    last = max(utc(r["signal_time_utc"]) for r in issued)

    def by_market(rows):
        return {m: summary([r for r in rows if r.get("market") == m]) for m in MARKETS}

    # The system and the simple rules, on the same signals.
    same_rows = [r for i, r in enumerate(results) if r.get("issued") and usable[i]]
    rules = {"The system, as it ran": (same_rows, 0)}
    rules["Always long"] = pick(results, twin_results, usable, lambda i: "LONG")
    rules["Always short"] = pick(results, twin_results, usable, lambda i: "SHORT")
    for d in TREND_DAYS:
        rules[f"Follow the {d}-day trend"] = pick(results, twin_results, usable,
                                                  lambda i, d=d: trends[d][i])
    rule_table = {name: {"all": summary(rows), "markets": by_market(rows), "no_direction": nv}
                  for name, (rows, nv) in rules.items()}

    # Did the system's trades go with the trend?
    agree = {}
    for d in TREND_DAYS:
        closed = [(r, trends[d][i]) for i, r in enumerate(results)
                  if r.get("issued") and r.get("status") == "filled"]
        withr = [r for r, t in closed if t == r.get("direction")]
        against = [r for r, t in closed if t is not None and t != r.get("direction")]
        agree[d] = {"with_trend": summary(withr), "against_trend": summary(against)}

    # Portfolio view, buy and hold.
    closed_all = [r for r in issued if r.get("status") == "filled"]
    closed_pass = [r for r in closed_all if r.get("passes_checks")]
    largest = max(closed_all, key=lambda r: r["r_net"])
    views = {
        "All signals": portfolio(closed_all, first, as_of),
        "All signals, without the largest trade": portfolio([r for r in closed_all if r is not largest], first, as_of),
        "Signals that pass today's checks": portfolio(closed_pass, first, as_of),
    }
    closes = {m: daily_closes(prices[m], first, as_of) for m in MARKETS}
    hold = {MARKET_NAMES[m]: hold_stats(closes[m]) for m in MARKETS}
    equal = pd.concat([closes[m].pct_change() for m in MARKETS], axis=1).mean(axis=1).fillna(0)
    hold["Equal weight of the three"] = hold_stats((1 + equal).cumprod())

    # Statistics.
    def net(rows):
        return [r["r_net"] for r in rows]
    pass_largest = max(closed_pass, key=lambda r: r["r_net"])
    stat_groups = {
        "All signals": net(closed_all),
        "All signals, without the largest trade": net([r for r in closed_all if r is not largest]),
        "Signals that pass today's checks": net(closed_pass),
        "Same, without the largest trade": net([r for r in closed_pass if r is not pass_largest]),
    }
    weeks = (last - first).days / 7
    stats = {}
    for name, values in stat_groups.items():
        b = bootstrap_mean(values)
        b["trades_needed"] = trades_needed(b["mean_r"], b["sd_r"])
        rate = len(values) / weeks if weeks > 0 else None
        b["trades_per_week_so_far"] = round(rate, 2) if rate else None
        b["weeks_needed_at_that_rate"] = (math.ceil(b["trades_needed"] / rate)
                                          if b["trades_needed"] and rate else None)
        stats[name] = b

    report = {
        "made_with": {
            "record": {m: sha256_file(a.history / m / "trades.jsonl") for m in MARKETS},
            "snapshot_sha256": {m: canonical_sha256(df) for m, df in prices.items()},
            "snapshot_as_of_utc": as_of.isoformat(),
            "first_signal_utc": first.isoformat(), "last_signal_utc": last.isoformat(),
            "seed": SEED, "bootstrap_draws": BOOT_DRAWS, "risk_per_trade_pct": RISK_PCT,
        },
        "scoring_rules": {"costs_round_trip": BACKTEST_COSTS, "exits_at_targets": BACKTEST_DEFAULT_MANAGEMENT,
                          "entry_validity_default": BACKTEST_DEFAULT_VALIDITY,
                          "max_hold_hours": BACKTEST_MAX_HOLD_HOURS},
        "signals": len(results), "issued": len(issued), "mirrorable": sum(usable),
        "portfolio": views, "buy_and_hold": hold, "rules": rule_table, "trend_agreement": agree,
        "statistics": stats, "largest_trade": {"ref": largest["ref"], "r_net": largest["r_net"]},
    }

    problems = []
    if a.check and a.check.exists():
        fin = json.loads(a.check.read_text())["live"]["groups"]
        mine = summary(issued)
        if (mine["trades"], mine["total_r"]) != (fin["all_issued"]["trades"], fin["all_issued"]["total_net_r"]):
            problems.append(f"all signals: {mine['trades']} trades {mine['total_r']}R here, "
                            f"{fin['all_issued']['trades']} trades {fin['all_issued']['total_net_r']}R in {a.check}")
        mp = summary(closed_pass)
        if (mp["trades"], mp["total_r"]) != (fin["pass_checks"]["trades"], fin["pass_checks"]["total_net_r"]):
            problems.append(f"passing checks: {mp['trades']} trades {mp['total_r']}R here, "
                            f"{fin['pass_checks']['trades']} trades {fin['pass_checks']['total_net_r']}R in {a.check}")
        report["cross_check"] = {"against": str(a.check.relative_to(ROOT) if a.check.is_relative_to(ROOT) else a.check),
                                 "problems": problems}

    a.out.mkdir(parents=True, exist_ok=True)
    write_csv(a.out / "trades.csv", results, twin_results, trends)
    (a.out / "quant_view.json").write_text(json.dumps(report, indent=1, default=str) + "\n")
    (a.out / "quant_view.md").write_text(markdown(report))
    print((a.out / "quant_view.md").read_text())
    if problems:
        print("PROBLEMS:", *problems, sep="\n  ")
        return 2
    return 0


def r_(x) -> str:
    return "n/a" if x is None else f"{x:+.2f}R"


def pct(x) -> str:
    return "n/a" if x is None else f"{x:+.2f}%"


def markdown(rep: dict) -> str:
    mw = rep["made_with"]
    L = [
        "# The quant view, 18 Dec 2026",
        "",
        "Made by `quant_view.py` from the live record and the fixed hourly price snapshot, with the same "
        "scorer as every other number in this repo. Offline and deterministic: rerun it to get the same "
        "output. Inputs:",
        f"- live signals from {mw['first_signal_utc'][:10]} to {mw['last_signal_utc'][:10]}; prices up to "
        f"{mw['snapshot_as_of_utc'][:16].replace('T', ' ')} UTC;",
        "- the record's trades.jsonl files (SHA-256): " + ", ".join(f"{m} `{h[:12]}`" for m, h in mw["record"].items()) + ";",
        "- the price snapshot (canonical SHA-256): " + ", ".join(f"{m} `{h[:12]}`" for m, h in mw["snapshot_sha256"].items()) + ".",
        "",
        f"{rep['signals']} signals, all issued; every one has a mirror image ({rep['mirrorable']}). "
        "Every trade, signal and mirror image is in `trades.csv`.",
        "",
        f"## 1. Portfolio view: every trade risks {mw['risk_per_trade_pct']:g}% of the starting capital",
        "",
        "A trade's result is booked on the UTC day it closed, so a loss inside a trade that is still open does "
        "not show in the drawdown (each trade's worst point while open, `mae_r`, is in `trades.csv`). "
        "Not compounded. Sharpe on calendar days (daily result, x sqrt(365)).",
        "",
        "| Signals | Trades | Total | Per year | Worst drawdown | Sharpe | Worst day | Most trades open | Most risk open | Days with a trade open |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, v in rep["portfolio"].items():
        L.append(f"| {name} | {v['trades']} | {pct(v['total_pct'])} | {pct(v['per_year_pct'])} | "
                 f"{v['max_drawdown_pct']:.2f}% (to {v['max_drawdown_until']}) | {v['sharpe_per_year']} | "
                 f"{pct(v['worst_day_pct'])} | {v['max_trades_open']} | {v['max_open_risk_pct']:.2f}% | "
                 f"{v['days_with_open_trade_pct']:.0f}% |")
    L += ["", "## 2. Buy and hold over the same days", "",
          "From the last close of the first signal's day to the last close in the snapshot; daily closes (days "
          "without trading carry the last close), Sharpe on calendar days like the portfolio view.",
          "", "| Market | Change | Worst drawdown | Sharpe |", "|---|---|---|---|"]
    for name, v in rep["buy_and_hold"].items():
        L.append(f"| {name} | {pct(v['change_pct'])} | {v['max_drawdown_pct']:.2f}% | {v['sharpe_per_year']} |")
    L += ["", "## 3. Simple rules on the same signals", "",
          "Each rule takes every signal in its own direction: the real trade when it agrees with the signal, else "
          "the signal's mirror image (the same distances on the other side of the price), scored the same way. "
          "So only the choice of direction differs. The trend is the price change over the 10 or 30 calendar days "
          "before the signal, from bars finished by then.", "",
          "| Rule | Trades | Won | Total | Without the largest | Bitcoin | S&P 500 | Gold |",
          "|---|---|---|---|---|---|---|---|"]
    for name, v in rep["rules"].items():
        s, m = v["all"], v["markets"]
        L.append(f"| {name} | {s['trades']} | {s.get('won', 0)} | {r_(s.get('total_r'))} | {r_(s.get('without_largest_r'))} | "
                 + " | ".join(r_(m[k].get("total_r", 0.0)) for k in MARKETS) + " |")
    nv = {k: v["no_direction"] for k, v in rep["rules"].items() if v["no_direction"]}
    if nv:
        L += ["", "Signals a rule had no direction for (kept as the real trade): "
              + ", ".join(f"{k} {n}" for k, n in nv.items()) + "."]
    L += ["", "The system's closed trades with and against the trend:", "",
          "| Trend | With the trend: trades, total | Against it: trades, total |", "|---|---|---|"]
    for d, v in rep["trend_agreement"].items():
        w, x = v["with_trend"], v["against_trend"]
        L.append(f"| {d} days | {w['trades']}, {r_(w.get('total_r'))} | {x['trades']}, {r_(x.get('total_r'))} |")
    L += ["", "## 4. Statistics on the average trade", "",
          "95% range: the middle 95% of averages from trades drawn with replacement "
          f"({mw['bootstrap_draws']:,} draws, seed {mw['seed']}). Trades needed: to tell an average this big from "
          "zero (one-sided 5%, 80% power), if the average and spread stay as they are; a smaller true average "
          "needs more. One very large trade makes these normal-based figures rough.", "",
          "| Signals | Trades | Average | 95% range | Draws at or below 0 | t | Trades needed | Weeks at the rate so far |",
          "|---|---|---|---|---|---|---|---|"]
    for name, v in rep["statistics"].items():
        L.append(f"| {name} | {v['trades']} | {r_(v['mean_r'])} | {r_(v['range_low_r'])} to {r_(v['range_high_r'])} | "
                 f"{v['share_at_or_below_zero'] * 100:.1f}% | {v['t_stat']} | {v['trades_needed'] or 'n/a'} | "
                 f"{v['weeks_needed_at_that_rate'] or 'n/a'} |")
    rules = rep["scoring_rules"]
    costs = "; ".join(f"{m} " + (f"{c['pct_of_price']:g}% of the price" if "pct_of_price" in c else f"{c['points']:g} points")
                      for m, c in rules["costs_round_trip"].items())
    exits = rules["exits_at_targets"]
    validity = ", ".join(f"{v} for {k}" for k, v in rules["entry_validity_default"].items())
    L += ["", "## 5. How a trade is played (src/backtest.py)", "",
          "- Hourly bars in UTC; a signal is played from the first bar that starts at or after the moment it was "
          "issued, on bars finished by the snapshot's end.",
          "- Entry: limit orders at the signal's entry levels (a pullback), a stop order at its break level (a "
          "breakout), or the next bar's open (at market). A limit fills at its price or better and a stop order at "
          "its price or worse; when a bar opens beyond the order, at that open.",
          f"- The entry order is good for the signal's validity (default {validity}; a bar "
          "must end by then), and is cancelled when price touches the stop before it fills. A signal that repeats "
          "an earlier one counts once.",
          "- 1R is the risk of the full plan: every entry order filled at its price, then stopped.",
          "- Stop before target: when one hourly bar reaches both, the stop counts. A bar that opens beyond the "
          "stop exits at that open.",
          f"- Exits at targets 1, 2, 3: {exits['partial_1_pct']:.0%}, {exits['partial_2_pct']:.0%}, "
          f"{exits['partial_3_pct']:.0%} of the position, at the target price. After the first target the stop "
          "trails 1.5 x ATR(14) of the 4-hour bars before the fill behind the best price (0.75 x risk without 15 "
          "such bars), never below the entry.",
          f"- At most {rules['max_hold_hours']} hours after the signal.",
          f"- Costs for a round trip, taken off every trade: {costs}. No other slippage than the gaps above.",
          ""]
    if "cross_check" in rep:
        cc = rep["cross_check"]
        L.append(f"Cross-check against `{cc['against']}`: "
                 + ("the system's totals agree." if not cc["problems"] else "DIFFERS: " + "; ".join(cc["problems"])))
        L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    sys.exit(main())
