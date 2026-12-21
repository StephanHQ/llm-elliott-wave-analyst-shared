#!/usr/bin/env python3
"""
test_quant_view.py — known answers for quant_view.py's building blocks

Plain assertions, no test framework, no network, no model calls. Each block
gets made-up prices or trades whose answer is worked out by hand. The last
section runs the whole report on the dated copy of the record (handoff/
2026-12-18) into a temporary folder: it must agree with final_numbers.json
there and list every signal in trades.csv.

Usage:
    python test_quant_view.py
"""

import csv
import io
import math
import tempfile
import traceback
from contextlib import redirect_stdout
from pathlib import Path

import pandas as pd

import quant_view as qv

FAILURES = []


def check(name, condition, detail=""):
    print(f"  {'✓' if condition else '✗'} {name}" + ("" if condition else f"  {detail}"))
    if not condition:
        FAILURES.append(name)


def section(title):
    def wrap(fn):
        print(f"\n{title}")
        try:
            fn()
        except Exception as e:  # noqa: BLE001 — report and carry on
            print(f"  ✗ section raised {type(e).__name__}: {e}")
            traceback.print_exc(limit=2)
            FAILURES.append(f"{title}: {type(e).__name__}")
        return fn
    return wrap


def bars(closes, start="2026-01-01 00:00"):
    """Hourly bars from start (UTC), one per close."""
    idx = pd.date_range(start, periods=len(closes), freq="h", tz="UTC")
    c = pd.Series(closes, index=idx, dtype=float)
    return pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 0.0})


@section("trend_at: the price change over the days before a signal")
def _trend():
    hours = 40 * 24
    up = bars([100 + i for i in range(hours)])
    down = bars([1000 - i for i in range(hours)])
    when = "2026-02-05 00:00"
    check("a rising market is LONG", qv.trend_at(up, when, 30) == "LONG", qv.trend_at(up, when, 30))
    check("a falling market is SHORT", qv.trend_at(down, when, 30) == "SHORT", qv.trend_at(down, when, 30))
    check("no bars that far back: None", qv.trend_at(up, "2026-01-05 00:00", 30) is None)
    flat = [100.0] * hours
    flat[-1] = 200.0                       # the last bar starts at 2026-02-09 23:00
    b = bars(flat)
    last_start = b.index[-1]
    check("a bar that has not finished is not used (flat until then: None)",
          qv.trend_at(b, last_start + pd.Timedelta(minutes=30), 10) is None,
          qv.trend_at(b, last_start + pd.Timedelta(minutes=30), 10))
    check("once it has finished, it is (LONG)", qv.trend_at(b, last_start + pd.Timedelta(hours=1), 10) == "LONG")


@section("pick: a rule takes the real trade or its mirror image")
def _pick():
    results = [{"issued": True, "direction": "LONG", "status": "filled", "r_net": 2.0, "ref": "a"},
               {"issued": True, "direction": "SHORT", "status": "filled", "r_net": -1.0, "ref": "b"},
               {"issued": False, "direction": "LONG", "status": "filled", "r_net": 5.0, "ref": "c"},
               {"issued": True, "direction": "SHORT", "status": "filled", "r_net": 3.0, "ref": "d"}]
    twins = [{"direction": "SHORT", "status": "filled", "r_net": -1.0, "ref": "a'"},
             {"direction": "LONG", "status": "filled", "r_net": 1.5, "ref": "b'"},
             {"direction": "SHORT", "status": "filled", "r_net": -2.0, "ref": "c'"},
             {"direction": "LONG", "status": "expired", "r_net": None, "ref": "d'"}]
    usable = [True, True, True, False]
    rows, nv = qv.pick(results, twins, usable, lambda i: "LONG")
    check("always long: real a, mirror b; c not issued, d has no mirror", [r["ref"] for r in rows] == ["a", "b'"],
          [r["ref"] for r in rows])
    check("no signal without a direction", nv == 0, nv)
    rows, nv = qv.pick(results, twins, usable, lambda i: None if i == 1 else "SHORT")
    check("no direction keeps the real trade, and is counted", [r["ref"] for r in rows] == ["a'", "b"] and nv == 1,
          ([r["ref"] for r in rows], nv))


@section("summary: closed trades only")
def _summary():
    s = qv.summary([{"status": "filled", "r_net": 2.0}, {"status": "filled", "r_net": -1.0},
                    {"status": "expired", "r_net": None}, {"status": "filled", "r_net": 0.5}])
    check("3 trades of 4 signals, 2 won", (s["signals"], s["trades"], s["won"]) == (4, 3, 2), s)
    check("total 1.5R, without the largest -0.5R", (s["total_r"], s["without_largest_r"]) == (1.5, -0.5), s)


@section("portfolio: 1% a trade, booked at exit, overlaps counted together")
def _portfolio():
    a = {"fill_time_utc": "2026-03-01T10:00:00+00:00", "exit_time_utc": "2026-03-03T10:00:00+00:00",
         "r_net": 2.0, "filled_fraction": 1.0}
    b = {"fill_time_utc": "2026-03-02T10:00:00+00:00", "exit_time_utc": "2026-03-04T10:00:00+00:00",
         "r_net": -1.0, "filled_fraction": 0.5}
    p = qv.portfolio([a, b], "2026-03-01T00:00Z", "2026-03-05T12:00Z", risk_pct=1.0)
    check("5 days, total +1%", (p["days"], p["total_pct"]) == (5, 1.0), p)
    check("worst drawdown 1/102 = 0.98%, on 4 Mar", (p["max_drawdown_pct"], p["max_drawdown_until"])
          == (0.98, "2026-03-04"), p)
    check("2 trades open at once, 1.5% at risk (half of b filled)",
          (p["max_trades_open"], p["max_open_risk_pct"]) == (2, 1.5), p)
    check("a trade open on 4 of 5 days", p["days_with_open_trade_pct"] == 80.0, p)
    check("best day +2%, worst day -1%", (p["best_day_pct"], p["worst_day_pct"]) == (2.0, -1.0), p)
    first_loss = qv.portfolio([dict(a, r_net=-1.0)], "2026-03-01T00:00Z", "2026-03-04T00:00Z")
    check("a first trade that loses is a drawdown from the start (1%)", first_loss["max_drawdown_pct"] == 1.0,
          first_loss)


@section("buy and hold: daily closes carried over days without trading")
def _hold():
    fri = pd.date_range("2026-03-06 14:00", periods=3, freq="h", tz="UTC")
    mon = pd.date_range("2026-03-09 14:00", periods=2, freq="h", tz="UTC")
    c = pd.Series([100, 101, 102, 110, 111], index=fri.append(mon), dtype=float)
    df = pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 0.0})
    d = qv.daily_closes(df, "2026-03-06T00:00Z", "2026-03-09T23:00Z")
    check("Saturday and Sunday carry Friday's last close", list(d.values) == [102, 102, 102, 111], list(d.values))
    h = qv.hold_stats(pd.Series([100.0, 110.0, 99.0, 120.0]))
    check("change +20%, worst drop 110 -> 99 = 10%", (h["change_pct"], h["max_drawdown_pct"]) == (20.0, 10.0), h)


@section("bootstrap_mean and trades_needed")
def _stats():
    x = [1.0, -1.0, 2.0, -0.5, 0.5, 3.0, -1.0]
    a, b = qv.bootstrap_mean(x, draws=20_000, seed=7), qv.bootstrap_mean(x, draws=20_000, seed=7)
    check("the same seed gives the same numbers", a == b, (a, b))
    check("the range holds the average", a["range_low_r"] < a["mean_r"] < a["range_high_r"], a)
    pos = qv.bootstrap_mean([1.0, 2.0, 0.5], draws=5_000)
    check("all trades won: no draw at or below 0", pos["share_at_or_below_zero"] == 0.0, pos)
    check("average 0.5R, spread 2R: 99 trades ((1.6449 + 0.8416) x 2 / 0.5, squared, up)",
          qv.trades_needed(0.5, 2.0) == 99, qv.trades_needed(0.5, 2.0))
    check("an average not above 0 needs n/a", qv.trades_needed(0.0, 1.0) is None and qv.trades_needed(-0.1, 1.0) is None)
    check("no spread to work with: n/a", qv.trades_needed(0.5, math.nan) is None)


@section("the whole report on the dated record agrees with final_numbers.json")
def _whole():
    if not (qv.HANDOFF / "record" / "_history").exists():
        check("the dated record is in the repo", False, str(qv.HANDOFF))
        return
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        with redirect_stdout(io.StringIO()):
            code = qv.main(["--out", str(out)])
        check("exit 0: the system's totals agree with final_numbers.json", code == 0, code)
        rows = list(csv.DictReader((out / "trades.csv").open()))
        check("trades.csv lists all 58 signals", len(rows) == 58, len(rows))
        filled = [r for r in rows if r["status"] == "filled"]
        total = round(sum(float(r["r_net"]) for r in filled), 2)
        check("30 closed trades, +25.03R in trades.csv", (len(filled), total) == (30, 25.03), (len(filled), total))
        md = (out / "quant_view.md").read_text()
        check("the report says the cross-check agrees", "the system's totals agree" in md)


if __name__ == "__main__":
    print(f"\n{'═' * 60}")
    if FAILURES:
        print(f"  ✗ {len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        raise SystemExit(1)
    print("  ✓ all checks passed")
