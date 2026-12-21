#!/usr/bin/env python3
"""The final numbers for the checkpoint report (item 3 of "up to 7", 18 Dec 2026).

Scores the live signals (_history) and the monthly as-of signals
(_backtest_history) of BTCUSD, SPXUSD and XAUUSD with the code of the
release-fixes branch on the fixed price snapshot, with the coin-flip test,
under the settings as built and three variants of the entry rules; reads
Test 1 and the blind repeat runs from their exclusive-scoring JSON files.
Offline and deterministic: the same branch, snapshot and files give the same
output. Cross-checks the as-built scoring against the CLI's own output files
(waterfall/fu18_timing.json, waterfall/fu18_asof_new.json) and exits 2 if
they differ.

Usage:
  ~/dev/LLM_Stock_Analyst/.venv/bin/python -B final_numbers.py WORKTREE SNAPSHOT_DIR TOOLS_DIR
Writes TOOLS_DIR/final/final_numbers.json and TOOLS_DIR/final/final_numbers.md.
"""

import copy
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path

WT, SNAP, TOOLS = (Path(p).resolve() for p in sys.argv[1:4])
sys.path.insert(0, str(WT))
os.chdir(WT)

import pandas as pd  # noqa: E402

import src.backtest as bt  # noqa: E402
from src.backtest import load_signals, score_signals, summarize  # noqa: E402
from src.baseline import coin_flip_baseline, DEFAULT_DRAWS, DEFAULT_SEED  # noqa: E402
from src.config import HISTORY_DIR, PROJECT_ROOT  # noqa: E402
from src.scoring_data import load_snapshot, snapshot_as_of, canonical_sha256  # noqa: E402

MARKETS = ["BTCUSD", "SPXUSD", "XAUUSD"]
VARIANTS = [
    ("as_built", "as built: entry levels, break level", "entry_levels", "break_level"),
    ("zone_middle", "pullbacks: one order at the zone middle", "zone_middle", "break_level"),
    ("zone_edge", "breakouts: stop order at the zone edge", "entry_levels", "zone_edge"),
    ("both", "both changes", "zone_middle", "zone_edge"),
]
# Follow-up 8: the model withdrew the 17 Aug BTC swing long in the 18 Aug 10:01
# UTC delta run (signal_type INVALIDATED), at a price of 64134.7 (that run's
# file). The withdrawal was never delivered, so the score keeps the trade.
WITHDRAWN_REF = "BTCUSD-20260817T1817/BTCUSD_SWING_LONG_20260817_A"
WITHDRAWAL_PRICE = 64134.7
WITHDRAWAL_TIME = "2026-08-18T10:01Z"

problems: list[str] = []


def jround(x):
    """JSON round trip, so dicts compare as the files store them."""
    return json.loads(json.dumps(x, default=str))


def git_state() -> dict:
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"],
                           capture_output=True, text=True).stdout.strip()
    return {"commit": head, "tracked_files_changed": bool(dirty)}


def hours(a, b) -> float | None:
    if not a or not b:
        return None
    return (pd.Timestamp(b) - pd.Timestamp(a)).total_seconds() / 3600


def stats(rows: list[dict]) -> dict:
    """Closed trades (status filled) of a group of rows, net of costs unless named gross."""
    closed = [r for r in rows if r["status"] == "filled"]
    out = {"rows": len(rows), "trades": len(closed),
           "open": sum(1 for r in rows if r["status"] == "open")}
    if not closed:
        return out
    net = [r["r_net"] for r in closed]
    gross = [r["r_gross"] for r in closed]
    wins = [x for x in net if x > 0]
    losses = [x for x in net if x <= 0]
    largest = max(net)
    holds = [h for h in (hours(r["fill_time_utc"], r["exit_time_utc"]) for r in closed) if h is not None]
    out.update({
        "won": len(wins),
        "win_rate_pct": round(100 * len(wins) / len(net), 1),
        "total_gross_r": round(sum(gross), 2),
        "total_net_r": round(sum(net), 2),
        "costs_r": round(sum(gross) - sum(net), 2),
        "mean_net_r": round(statistics.mean(net), 2),
        "median_net_r": round(statistics.median(net), 2),
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
        "avg_win_r": round(statistics.mean(wins), 2) if wins else None,
        "avg_loss_r": round(statistics.mean(losses), 2) if losses else None,
        "largest_win_r": largest,
        "largest_loss_r": min(net),
        "total_net_without_largest_r": round(sum(net) - largest, 2),
        "median_hold_hours": round(statistics.median(holds), 1) if holds else None,
    })
    return out


def curve(rows: list[dict]) -> dict:
    """Net R added up in the order trades closed: drawdown and losing streaks.
    Every trade counts one planned risk (1R), whatever overlapped in time."""
    closed = sorted((r for r in rows if r["status"] == "filled"),
                    key=lambda r: (r["exit_time_utc"], r["ref"]))
    cum, peak, peak_at = 0.0, 0.0, "start"
    max_dd, dd_from, dd_to = 0.0, None, None
    streak, streak_r, streak_start = 0, 0.0, None
    best = {"trades": 0, "r": 0.0, "from": None, "to": None}
    by_month: dict[str, dict] = {}
    points = []
    for r in closed:
        x = r["r_net"]
        cum += x
        points.append({"exit_utc": r["exit_time_utc"], "ref": r["ref"], "r_net": x, "total_r": round(cum, 2)})
        if cum > peak:
            peak, peak_at = cum, r["exit_time_utc"]
        if peak - cum > max_dd:
            max_dd, dd_from, dd_to = peak - cum, peak_at, r["exit_time_utc"]
        if x <= 0:
            if streak == 0:
                streak_start = r["exit_time_utc"]
            streak += 1
            streak_r += x
            if streak > best["trades"] or (streak == best["trades"] and streak_r < best["r"]):
                best = {"trades": streak, "r": round(streak_r, 2), "from": streak_start, "to": r["exit_time_utc"]}
        else:
            streak, streak_r = 0, 0.0
        m = str(r["exit_time_utc"])[:7]
        by_month.setdefault(m, {"trades": 0, "net_r": 0.0})
        by_month[m]["trades"] += 1
        by_month[m]["net_r"] = round(by_month[m]["net_r"] + x, 2)
    return {"trades": len(closed), "final_r": round(cum, 2),
            "max_drawdown_r": round(max_dd, 2), "drawdown_from": dd_from, "drawdown_to": dd_to,
            "longest_losing_streak": best, "by_exit_month": by_month, "points": points}


def coin_groups(baseline: dict) -> dict:
    """The coin-flip numbers a reader needs, per group."""
    out = {}
    for name, g in baseline["groups"].items():
        row = {"signals": g["signals"], "market_days": g["market_days"], "trades": g["trades"],
               "real_total_r": g["real_total_r"], "all_twins_total_r": g["all_twins_total_r"]}
        for unit in ("per_signal", "per_day"):
            e = g[unit]["exact"]
            row[unit] = {"coins": g[unit]["coins"], "mean_r": e["mean_r"], "p5_r": e["p5_r"],
                         "p95_r": e["p95_r"], "share_at_or_above_real": e["share_at_or_above_real"]}
        if "left_out" in g:
            row["left_out"] = g["left_out"]
        out[name] = row
    return out


def score(signals, prices, as_of, pullback, breakout, draws):
    bt.BACKTEST_PULLBACK_ENTRY, bt.BACKTEST_BREAKOUT_TRIGGER = pullback, breakout
    try:
        sigs = copy.deepcopy(signals)
        results = score_signals(sigs, prices, as_of_utc=as_of)
        baseline = coin_flip_baseline(copy.deepcopy(signals), results, prices, as_of_utc=as_of,
                                      draws=draws, seed=DEFAULT_SEED)
    finally:
        bt.BACKTEST_PULLBACK_ENTRY, bt.BACKTEST_BREAKOUT_TRIGGER = "entry_levels", "break_level"
    return results, summarize(results), baseline


def groups_of(results: list[dict]) -> dict:
    issued = [r for r in results if r["issued"]]
    g = {"all_issued": stats(issued),
         "pass_checks": stats([r for r in issued if r["passes_checks"]]),
         "fail_checks_shadow": stats([r for r in results if not r["passes_checks"]])}
    for m in MARKETS:
        g[f"market_{m}"] = stats([r for r in issued if r["market"] == m])
        g[f"market_{m}_pass_checks"] = stats([r for r in issued if r["market"] == m and r["passes_checks"]])
    for h in sorted({str(r["horizon"]) for r in issued}):
        g[f"horizon_{h}"] = stats([r for r in issued if str(r["horizon"]) == h])
    for t in sorted({str(r["entry_type"]) for r in issued}):
        g[f"entry_{t}"] = stats([r for r in issued if str(r["entry_type"]) == t])
    return g


def main():
    if bt.BACKTEST_PULLBACK_ENTRY != "entry_levels" or bt.BACKTEST_BREAKOUT_TRIGGER != "break_level":
        sys.exit("the branch's own settings changed; update VARIANTS")
    signals = []
    for m in MARKETS:
        signals += load_signals(HISTORY_DIR, m)
    prices = load_snapshot(SNAP, MARKETS)
    as_of = snapshot_as_of(SNAP)
    report = {
        "made_with": {"worktree": str(WT), **git_state(), "snapshot": str(SNAP),
                      "snapshot_as_of_utc": as_of.isoformat(),
                      "snapshot_sha256": {m: canonical_sha256(df) for m, df in prices.items()},
                      "draws": DEFAULT_DRAWS, "seed": DEFAULT_SEED},
        "live": {}, "sensitivity": {},
    }

    # Live signals, all four settings.
    base_results = None
    for key, label, pullback, breakout in VARIANTS:
        draws = DEFAULT_DRAWS if key == "as_built" else 0
        results, summary, baseline = score(signals, prices, as_of, pullback, breakout, draws)
        entry = {"label": label, "pullback_entry": pullback, "breakout_trigger": breakout,
                 "accounting": summary["accounting"], "groups": groups_of(results),
                 "coin_flip": coin_groups(baseline)}
        if key == "as_built":
            base_results = results
            entry["curve_all_issued"] = curve([r for r in results if r["issued"]])
            entry["curve_pass_checks"] = curve([r for r in results if r["issued"] and r["passes_checks"]])
            entry["open_trades"] = [{"ref": r["ref"], "unrealized_r_gross": r.get("unrealized_r_gross")}
                                    for r in results if r["status"] == "open"]
            cli = json.loads((TOOLS / "waterfall" / "fu18_timing.json").read_text())
            if jround(summary) != cli["summary"]:
                problems.append("live summary differs from waterfall/fu18_timing.json")
            if jround(baseline["groups"]) != cli["baseline"]["groups"]:
                problems.append("live coin flip differs from waterfall/fu18_timing.json")
            report["live"] = entry
        else:
            base = {r["ref"]: r for r in base_results}
            changed = []
            for r in results:
                b = base.get(r["ref"])
                if b is None or (b["status"], b.get("r_net")) != (r["status"], r.get("r_net")):
                    changed.append({"ref": r["ref"], "entry_type": r["entry_type"],
                                    "as_built": [b["status"], b.get("r_net")] if b else None,
                                    "variant": [r["status"], r.get("r_net")]})
            entry["rows_changed"] = changed
            entry["orders_moved"] = [{"ref": r["ref"], "entry_type": r["entry_type"],
                                      "as_built": [base[r["ref"]].get("order_price"), base[r["ref"]]["status"]],
                                      "variant": [r.get("order_price"), r["status"]]}
                                     for r in results if r["ref"] in base
                                     and base[r["ref"]].get("order_price") != r.get("order_price")]
            report["sensitivity"][key] = entry

    # Follow-up 8: the one withdrawn trade.
    w = next(r for r in base_results if r["ref"] == WITHDRAWN_REF)
    # 1R = the full plan's risk: every entry order filled at its price, then
    # stopped (backtest_signal); order_price is the size-weighted entry.
    risk = abs(float(w["order_price"]) - float(w["stop"]))
    first_exit = w["exits"][0]
    implied = (first_exit["target"] - w["fill_price"]) / first_exit["r"]
    if abs(implied - risk) > 0.01 * risk:
        problems.append(f"withdrawn trade: risk {risk:.2f} vs implied {implied:.2f}")
    sign = 1 if w["direction"] == "LONG" else -1
    gross_then = sign * (WITHDRAWAL_PRICE - w["fill_price"]) / risk * w["filled_fraction"]
    report["withdrawn_trade"] = {
        "ref": WITHDRAWN_REF, "withdrawn_at_utc": WITHDRAWAL_TIME, "price_then": WITHDRAWAL_PRICE,
        "filled_fraction": w["filled_fraction"], "fill_price": w["fill_price"],
        "planned_risk": round(risk, 2), "as_scored_r_net": w["r_net"], "cost_r": w["cost_r"],
        "if_closed_then_r_net": round(gross_then - w["cost_r"], 2),
    }

    # Monthly as-of signals (the accumulate job's same-day runs).
    asof_signals = []
    for m in MARKETS:
        asof_signals += load_signals(PROJECT_ROOT / "_backtest_history", m)
    results, summary, baseline = score(asof_signals, prices, as_of, "entry_levels", "break_level", 0)
    cli = json.loads((TOOLS / "waterfall" / "fu18_asof_new.json").read_text())
    if jround(summary) != cli["summary"]:
        problems.append("as-of summary differs from waterfall/fu18_asof_new.json")
    report["as_of_monthly"] = {
        "accounting": summary["accounting"], "groups": groups_of(results),
        "coin_flip_all_issued": coin_groups(baseline).get("all_issued"),
        "rows": [{"ref": r["ref"], "signal_time_utc": r["signal_time_utc"],
                  "signal_time_source": r.get("signal_time_source"), "horizon": r["horizon"],
                  "direction": r["direction"], "issued": r["issued"], "passes_checks": r["passes_checks"],
                  "status": r["status"], "r_net": r.get("r_net")} for r in results],
    }

    # Test 1 and the blind repeat runs (exclusive scoring, first confirmed).
    for key, name in (("test1", "test1_exclusive.json"), ("blind", "blind_exclusive.json")):
        d = json.loads((TOOLS / "final" / name).read_text())
        s, sh = d["first_confirmed"]["summary"], d["shared_credit"]["summary"]
        report[key] = {
            "runs": s["runs"], "dates": s["dates"], "status": s["status"],
            "mean": s["mean"], "mass_cannot_win": s["mass_cannot_win"],
            "tests": {k: s["tests"][k] for k in s["tests"] if k.startswith("model, as stated|")},
            "lead": s["lead"], "median_verdict_days": statistics.median(s["verdict_days"]),
            "shared_credit_mean": sh["mean"],
            "shared_credit_tests": {k: sh["tests"][k] for k in sh["tests"]
                                    if k.startswith("model, as stated|") and k.endswith("|brier")},
        }

    report["problems"] = problems
    out = TOOLS / "final"
    (out / "final_numbers.json").write_text(json.dumps(jround(report), indent=1))
    (out / "final_numbers.md").write_text(markdown(report))
    print((out / "final_numbers.md").read_text())
    if problems:
        print("PROBLEMS:", *problems, sep="\n  ")
        sys.exit(2)


def r(x) -> str:
    return "n/a" if x is None else f"{x:+.2f}R"


def pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def stats_table(groups: dict, keys: list[tuple[str, str]]) -> list[str]:
    lines = ["| Group | Trades | Won | Net total | Gross total | Costs | Mean | Median | Profit factor |"
             " Avg win | Avg loss | Without the largest |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for key, label in keys:
        s = groups.get(key)
        if not s:
            continue
        if not s["trades"]:
            lines.append(f"| {label} | 0 | | | | | | | | | | |")
            continue
        pf = "n/a" if s["profit_factor"] is None else f"{s['profit_factor']:.2f}"
        lines.append(f"| {label} | {s['trades']} | {s['won']} ({s['win_rate_pct']:.0f}%) | {r(s['total_net_r'])} |"
                     f" {r(s['total_gross_r'])} | {s['costs_r']:.2f}R | {r(s['mean_net_r'])} |"
                     f" {r(s['median_net_r'])} | {pf} | {r(s['avg_win_r'])} | {r(s['avg_loss_r'])} |"
                     f" {r(s['total_net_without_largest_r'])} |")
    return lines


def coin_table(coin: dict, keys: list[tuple[str, str]]) -> list[str]:
    lines = ["| Group | Real total | Coin mean | Coin 5%-95% | Share of coins >= real, per signal |"
             " Same, one coin per market-day |",
             "|---|---|---|---|---|---|"]
    for key, label in keys:
        g = coin.get(key)
        if not g:
            continue
        ps, pd_ = g["per_signal"], g["per_day"]
        lines.append(f"| {label} | {r(g['real_total_r'])} | {r(ps['mean_r'])} |"
                     f" {r(ps['p5_r'])} to {r(ps['p95_r'])} | {pct(ps['share_at_or_above_real'])} |"
                     f" {pct(pd_['share_at_or_above_real'])} |")
    return lines


def markdown(rep: dict) -> str:
    live = rep["live"]
    acc = live["accounting"]
    mw = rep["made_with"]
    L = [f"# Final numbers, {mw['snapshot_as_of_utc'][:10]} snapshot",
         "",
         f"Code: release-fixes {mw['commit'][:7]}"
         f"{' (with uncommitted changes)' if mw['tracked_files_changed'] else ''}. Prices: the fixed snapshot"
         f" (hourly, to {mw['snapshot_as_of_utc'][:16]} UTC). 1R = the risk of the signal's full plan: every"
         " entry order filled at its price, then stopped. Net = after trading costs. Only closed trades count;"
         " every trade counts 1R, whatever else was open at the time.",
         "",
         "## Live signals, 17 Aug to 30 Nov 2026",
         "",
         f"{acc['rows']} stored rows, {acc['issued']} issued as trades, {acc['not_issued']} rejected when made."
         " Issued: " + ", ".join(f"{k} {v}" for k, v in acc.items()
                                 if k not in ("rows", "issued", "not_issued")) + ".",
         ""]
    keys = [("all_issued", "All issued"), ("pass_checks", "Issued and passing today's checks"),
            ("fail_checks_shadow", "Failing today's checks (shadow trades)")]
    keys += [(f"market_{m}", m) for m in MARKETS]
    keys += [(k, k.replace("horizon_", "Horizon ")) for k in live["groups"] if k.startswith("horizon_")]
    keys += [(k, k.replace("entry_", "Entry ")) for k in live["groups"] if k.startswith("entry_")]
    L += stats_table(live["groups"], keys)
    for name, c in (("All issued", live["curve_all_issued"]), ("Passing checks", live["curve_pass_checks"])):
        s = c["longest_losing_streak"]
        L += ["", f"{name}, in the order trades closed: ends at {r(c['final_r'])}; largest drop from a high"
              f" {c['max_drawdown_r']:.2f}R ({str(c['drawdown_from'])[:10]} to {str(c['drawdown_to'])[:10]});"
              f" longest run of losing trades {s['trades']} ({r(s['r'])}, {str(s['from'])[:10]} to"
              f" {str(s['to'])[:10]})."]
    months = live["curve_all_issued"]["by_exit_month"]
    L += ["", "By month the trade closed (all issued): " + "; ".join(
        f"{m} {v['trades']} trades {r(v['net_r'])}" for m, v in months.items()) + "."]
    if live["open_trades"]:
        L += ["", "Still open at the snapshot (not counted): " + "; ".join(
            f"{o['ref']} ({r(o['unrealized_r_gross'])} gross)" for o in live["open_trades"]) + "."]

    L += ["", "## Coin-flip test (live signals, as built)", "",
          "Each signal is also scored as its mirror image, the same trade in the other direction. A coin picks"
          " the real trade or its twin; the table compares the real total with all combinations the coins can"
          " give (exact). Per signal is one coin per signal; per market-day is one coin for all signals of a"
          " market on one day, which is stricter. It tests the direction against a coin, not against"
          " following the trend.", ""]
    ck = [("all_issued", "All issued"), ("all_issued_without_largest", "All issued, without the largest"),
          ("pass_checks", "Passing checks"), ("pass_checks_without_largest", "Passing checks, without the largest")]
    ck += [(f"market_{m}", m) for m in MARKETS]
    L += coin_table(live["coin_flip"], ck)
    lo = live["coin_flip"]["all_issued_without_largest"].get("left_out")
    if lo:
        L += ["", f"The largest trade left out: {lo['ref']} ({r(lo['r_net'])})."]

    L += ["", "## Sensitivity: the two entry rules a reader could choose differently", "",
          "| Settings | Trades | Net total | Without the largest | Passing checks: trades, net | Coin share >= real,"
          " per market-day (all issued) | Orders moved | Results changed |",
          "|---|---|---|---|---|---|---|---|"]
    for key, v in [("as_built", live)] + list(rep["sensitivity"].items()):
        a, p = v["groups"]["all_issued"], v["groups"]["pass_checks"]
        L.append(f"| {v['label']} | {a['trades']} | {r(a.get('total_net_r'))} |"
                 f" {r(a.get('total_net_without_largest_r'))} | {p['trades']}, {r(p.get('total_net_r'))} |"
                 f" {pct(v['coin_flip']['all_issued']['per_day']['share_at_or_above_real'])} |"
                 f" {len(v.get('orders_moved', [])) if key != 'as_built' else '-'} |"
                 f" {len(v.get('rows_changed', [])) if key != 'as_built' else '-'} |")
    for key, v in rep["sensitivity"].items():
        unchanged = [o for o in v["orders_moved"] if o["ref"] not in {c["ref"] for c in v["rows_changed"]}]
        if unchanged:
            L += ["", f"{v['label']}, orders moved without changing the result: " + "; ".join(
                f"{o['ref']} ({o['entry_type']}) {o['as_built'][0]} -> {o['variant'][0]}, {o['variant'][1]}"
                for o in unchanged) + "."]
        if v["rows_changed"]:
            L += ["", f"{v['label']}: " + "; ".join(
                f"{c['ref']} {c['as_built'][0]} {r(c['as_built'][1])} -> {c['variant'][0]} {r(c['variant'][1])}"
                for c in v["rows_changed"]) + "."]

    w = rep["withdrawn_trade"]
    L += ["", "## The one withdrawn trade (follow-up 8)", "",
          f"{w['ref']}: the model withdrew it at {w['withdrawn_at_utc']} (price {w['price_then']}), but the"
          f" withdrawal was never sent. It was {100 * w['filled_fraction']:.0f}% filled at {w['fill_price']}."
          f" As scored (kept, as delivered): {r(w['as_scored_r_net'])} net. Closed at the withdrawal:"
          f" about {r(w['if_closed_then_r_net'])} net."]

    a = rep["as_of_monthly"]
    L += ["", "## Monthly as-of runs (the accumulate job, 1 Sep to 1 Dec 2026)", "",
          f"{a['accounting']['rows']} rows, {a['accounting']['issued']} issued. Issued: " + ", ".join(
              f"{k} {v}" for k, v in a["accounting"].items() if k not in ("rows", "issued", "not_issued")) + ".", ""]
    L += stats_table(a["groups"], [("all_issued", "All issued"), ("pass_checks", "Passing checks")])

    for key, title in (("test1", "Test 1: 14 past dates of BTC, 2024-2026"),
                       ("blind", "Blind repeat runs (AB_blind, AB_blind2, HI_1, HI_2)")):
        t = rep[key]
        L += ["", f"## {title}", "",
              f"{t['runs']} runs on {t['dates']} dates. Each run rates its wave counts; the count the market"
              " confirms first wins. Lower scores are better.", "",
              "| Forecaster | Brier | Log |", "|---|---|---|"]
        for f, v in t["mean"].items():
            L.append(f"| {f} | {v['brier']:.3f} | {v['log']:.3f} |")
        L += ["", "| Model (as stated) vs | Score | Model better on | p (model better) | p (baseline better) |",
              "|---|---|---|---|---|"]
        for k, v in t["tests"].items():
            _, base, kind = k.split("|")
            L.append(f"| {base} | {kind} | {v['dates_better']} of {v['dates']} | {v['p_better']:.3f} |"
                     f" {v['p_worse']:.3f} |")
        ld = t["lead"]
        L += ["", f"The count rated highest was confirmed first {ld['k']} of {ld['n']} times; the model's own"
              f" numbers expect {ld['model, as stated']['expected']:.1f}, the fair game"
              f" {ld['fair game']['expected']:.1f}, picking at random {ld['uniform']['expected']:.1f}"
              f" (p = {ld['uniform']['p_two_sided']:.3f} against random).",
              f"Shared credit (robustness): model Brier {t['shared_credit_mean']['model, as stated']['brier']:.3f},"
              f" fair game {t['shared_credit_mean']['fair game']['brier']:.3f},"
              f" uniform {t['shared_credit_mean']['uniform']['brier']:.3f}."]
    if rep["problems"]:
        L += ["", "## PROBLEMS", ""] + [f"- {p}" for p in rep["problems"]]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
