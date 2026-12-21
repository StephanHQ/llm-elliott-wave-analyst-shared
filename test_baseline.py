#!/usr/bin/env python3
"""
test_baseline.py — known-answer checks for the coin-flip test (src/baseline.py)

Does the system pick the direction better than chance? Every signal is also
scored as its mirror image (the same trade in the other direction), and the
real total is compared with the totals fair coins could give. These checks
pin down the mirror, the scorer's symmetry, the repeats, the exact
distribution, the draws, the report's groups and the command line.

Plain assertions, no test framework, no network. Answers are worked out by
hand in the comments.

Usage:
    python test_baseline.py
"""

import itertools
import json
import math
import random
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

import pandas as pd

import src.backtest as bt

try:
    import src.baseline as bl
except ImportError as e:      # the code before the coin-flip test
    bl, BL_MISSING = None, e

FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}  {detail}")
        FAILURES.append(name)


def section(title):
    """Run one section; an exception fails it instead of stopping the file."""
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


def need_baseline():
    if bl is None:
        raise ImportError(f"src/baseline.py is missing ({BL_MISSING})")


# ── Building blocks (as in test_scorer.py) ───────────────────────

def t(s: str) -> pd.Timestamp:
    return pd.Timestamp(s, tz="UTC")


def bars(spec: dict, start: str, end: str, base=(102.0, 102.5, 101.5, 102.0)) -> pd.DataFrame:
    """Hourly bars from start to end (inclusive), all equal to `base`
    (open, high, low, close) except the hours named in `spec`."""
    idx = pd.date_range(t(start), t(end), freq="1h")
    rows = [spec.get(ts.strftime("%Y-%m-%d %H:%M"), base) for ts in idx]
    df = pd.DataFrame(rows, index=idx, columns=["Open", "High", "Low", "Close"])
    df["Volume"] = 1000.0
    df.index.name = "timestamp_utc"
    return df


def mirror_bars(df: pd.DataFrame, around: float) -> pd.DataFrame:
    """The price path upside down around `around`: highs become lows."""
    out = df.copy()
    out["Open"], out["Close"] = 2 * around - df["Open"], 2 * around - df["Close"]
    out["High"], out["Low"] = 2 * around - df["Low"], 2 * around - df["High"]
    return out


def signal(**kw) -> dict:
    """A trades.jsonl-shaped row. Defaults: a swing LONG pullback, issued at
    102.0: zone 99-100, stop 95, targets 105/110/115."""
    s = {
        "market": "TEST",
        "timestamp": "2026-01-31T10:30:00+00:00",
        "run_id": "TEST-1", "signal_id": "TEST_SWING_LONG_A", "signal_type": "NEW",
        "trade_horizon": "swing", "direction": "LONG",
        "entry_zone": [99.0, 100.0], "stop_loss": 95.0,
        "targets": [105.0, 110.0, 115.0],
        "validity": "14d", "entry_model": "ew_count_fib_retrace",
        "price_at_signal": 102.0,
    }
    s.update(kw)
    return s


def score(signals, prices, as_of="2026-03-31 23:00"):
    return bt.score_signals(signals, prices, as_of_utc=t(as_of))


# A path on which the default LONG wins: at 02:00 on 1 Feb price dips to 98.5
# (the limit at the zone middle, 99.5, fills; the stop 95 is far), and at
# 06:00 it runs to 116 through all three targets.
WIN = {"2026-02-01 02:00": (102.0, 102.0, 98.5, 99.5),
       "2026-02-01 06:00": (100.0, 116.0, 100.0, 115.5)}
# The LONG's R, by hand: risk 99.5 - 95 = 4.5; exits 40% at 105, 35% at 110,
# 25% at 115: (0.40 * 5.5 + 0.35 * 10.5 + 0.25 * 15.5) / 4.5 = 9.75 / 4.5 = 2.17.
WIN_R = 2.17


# ═══════════════════════════════════════════════════════════════
# 1. A twin is the same trade in the other direction
# Around the price at signal (102.0) every price x becomes 204 - x.
# ═══════════════════════════════════════════════════════════════

FULL = signal(
    targets=[105.0, {"price": 110.0, "ext_ratio": "1.618", "stated_price": None}, 115.0],
    confirmation_levels={
        "wave_invalidation_price": 96.0,
        "wave_invalidation_rule": "wave_ii_cannot_retrace_beyond_wave_i_origin",
        "active_wave_start_price": 96.0, "active_wave_end_price": 104.0,
        "break_level": 101.0, "break_direction": "above", "wave_degree": "Minute",
        "entry_levels": [{"price": 100.0, "fib_ratio": "0.382", "size_pct": 0.4, "stated_price": 100.1},
                         {"price": 99.0, "fib_ratio": "0.5", "size_pct": 0.6}],
    })


@section("1. A twin is the same trade in the other direction, mirrored around the price at signal")
def _mirror():
    need_baseline()
    before = json.dumps(FULL, sort_keys=True)
    tw = bl.mirror_signal(FULL, 102.0)
    check("the direction flips: LONG becomes SHORT", tw["direction"] == "SHORT", tw["direction"])
    check("the entry zone 99-100 becomes 105-104", tw["entry_zone"] == [105.0, 104.0], tw["entry_zone"])
    check("the stop 95 becomes 109", tw["stop_loss"] == 109.0, tw["stop_loss"])
    check("targets, also a target given as a dict, become 99 / 94 / 89",
          tw["targets"] == [99.0, {"price": 94.0, "ext_ratio": "1.618", "stated_price": None}, 89.0],
          tw["targets"])
    lv = tw["confirmation_levels"]
    check("the wave invalidation 96 becomes 108 (above a SHORT's entries)",
          lv["wave_invalidation_price"] == 108.0, lv)
    check("the active wave 96 -> 104 becomes 108 -> 100",
          (lv["active_wave_start_price"], lv["active_wave_end_price"]) == (108.0, 100.0), lv)
    check("the break level 101 becomes 103, and 'above' becomes 'below'",
          (lv["break_level"], lv["break_direction"]) == (103.0, "below"), lv)
    check("the entry levels move to 104 and 105 with their sizes and ratios kept",
          lv["entry_levels"] == [{"price": 104.0, "fib_ratio": "0.382", "size_pct": 0.4, "stated_price": 103.9},
                                 {"price": 105.0, "fib_ratio": "0.5", "size_pct": 0.6}],
          lv["entry_levels"])
    check("words stay words: the rule and the wave degree are unchanged",
          (lv["wave_invalidation_rule"], lv["wave_degree"])
          == ("wave_ii_cannot_retrace_beyond_wave_i_origin", "Minute"), lv)
    kept = ("price_at_signal", "timestamp", "validity", "trade_horizon", "entry_model", "run_id")
    check("the price at signal, time, validity, horizon, entry model and run are kept",
          all(tw[k] == FULL[k] for k in kept), {k: tw[k] for k in kept})
    check("the twin is marked: signal_id ends in ~mirror, mirrored_around 102.0",
          (tw["signal_id"], tw["mirrored_around"]) == ("TEST_SWING_LONG_A~mirror", 102.0),
          (tw["signal_id"], tw.get("mirrored_around")))
    check("the input row is not changed", json.dumps(FULL, sort_keys=True) == before)
    back = bl.mirror_signal(tw, 102.0)
    check("mirroring the twin gives the original trade back",
          (back["direction"], back["entry_zone"], back["stop_loss"], back["targets"],
           back["confirmation_levels"]["entry_levels"])
          == ("LONG", [99.0, 100.0], 95.0, FULL["targets"], FULL["confirmation_levels"]["entry_levels"]),
          back)
    run_signal = {"direction": "SHORT", "entry_zone": [110.0, 112.0], "stop_loss": 115.0,
                  "targets": [100.0], "price_at_signal": 108.0,
                  "entry_trigger": {"entry_model": "ew_count_fib_retrace",
                                    "confirmation_levels": {"wave_invalidation_price": 114.0}}}
    rt = bl.mirror_signal(run_signal, 108.0)
    check("a run's signal: the levels inside entry_trigger are mirrored too (114 -> 102)",
          rt["entry_trigger"]["confirmation_levels"]["wave_invalidation_price"] == 102.0
          and rt["entry_trigger"]["entry_model"] == "ew_count_fib_retrace",
          rt["entry_trigger"])


# ═══════════════════════════════════════════════════════════════
# 2. The twin enters the same way
# ═══════════════════════════════════════════════════════════════

@section("2. A pullback stays a pullback, a breakout a breakout, a market order at market")
def _entry_style():
    o = bt.entry_order(FULL)
    check("control: the LONG is a pullback with limits at its entry levels 100 (40%) and 99 (60%)",
          (o["type"], o["price_vs_zone"], o["orders"]) == ("pullback", "pullback", [(100.0, 0.4), (99.0, 0.6)]),
          o)
    need_baseline()
    o = bt.entry_order(bl.mirror_signal(FULL, 102.0))
    check("its twin is a SHORT pullback: limits above the price at 104 (40%) and 105 (60%)",
          (o["type"], o["price_vs_zone"], o["orders"]) == ("pullback", "pullback", [(104.0, 0.4), (105.0, 0.6)]),
          o)

    brk = signal(entry_model="ew_count_break_confirm", entry_zone=[103.0, 104.0], stop_loss=100.0,
                 targets=[108.0, 112.0], confirmation_levels={"break_level": 103.5, "break_direction": "above"})
    o = bt.entry_order(brk)
    check("control: a LONG breakout above the price has a stop order at its break level 103.5",
          (o["type"], o["price_vs_zone"], o["order_price"]) == ("breakout", "breakout", 103.5), o)
    o = bt.entry_order(bl.mirror_signal(brk, 102.0))
    check("its twin is a SHORT breakout below the price, stop order at 100.5",
          (o["type"], o["price_vs_zone"], o["order_price"]) == ("breakout", "breakout", 100.5), o)

    mkt = signal(entry_model="ew_count_at_market", entry_zone=[101.5, 102.5], stop_loss=99.0,
                 targets=[108.0, 112.0])
    o = bt.entry_order(bl.mirror_signal(mkt, 102.0))
    check("an at-market signal's twin enters at market too", o["type"] == "market", o)


# ═══════════════════════════════════════════════════════════════
# 3. The twin passes or fails the same checks
# Distances are kept, so the reward to risk, the geometry and the wave
# invalidation come out the same.
# ═══════════════════════════════════════════════════════════════

@section("3. The twin passes or fails the same checks as its signal")
def _checks():
    need_baseline()
    cases = {
        # zone middle 99.5, stop 95 (risk 4.5), average target 110 (reward
        # 10.5): 2.33, under 3. The twin: 104.5, 109, 94: the same 2.33.
        "under 3:1 (2.33)": (signal(), "reward_to_risk", 2.33),
        # targets 110/115/120: average 115, reward 15.5 / 4.5 = 3.44.
        "passing (3.44)": (signal(targets=[110.0, 115.0, 120.0]), None, 3.44),
        "stop inside the zone": (signal(stop_loss=99.5), "trade_geometry", None),
        "entry beyond the wave invalidation": (
            signal(targets=[110.0, 115.0, 120.0],
                   confirmation_levels={"wave_invalidation_price": 99.5}), "wave_invalidation", 3.44),
    }
    for name, (row, failed, rr) in cases.items():
        real, twin = bt.checks_of(row), bt.checks_of(bl.mirror_signal(row, 102.0))
        check(f"{name}: signal and twin both {failed or 'pass'}",
              real["failed_check"] == twin["failed_check"] == failed
              and real["passes_checks"] == twin["passes_checks"],
              (real["failed_check"], twin["failed_check"]))
        if rr is not None:
            check(f"{name}: the same reward to risk {rr}",
                  real["rr_zone_middle"] == twin["rr_zone_middle"] == rr,
                  (real["rr_zone_middle"], twin["rr_zone_middle"]))


# ═══════════════════════════════════════════════════════════════
# 4. The scorer plays a twin as the mirror image of its trade
# ═══════════════════════════════════════════════════════════════

@section("4. A winner's twin loses on the same prices, and wins the same R on the mirrored prices")
def _symmetry():
    hist = bars(WIN, "2026-01-10 00:00", "2026-03-31 23:00")
    real = score([signal()], {"TEST": hist})[0]
    check(f"control: the LONG fills at 99.5 and exits at all targets, +{WIN_R}R",
          (real["status"], real["exit_reason"], real["fill_price"], real["r_gross"], real["r_net"])
          == ("filled", "ALL_TARGETS", 99.5, WIN_R, WIN_R), real)
    need_baseline()
    twin_row = bl.mirror_signal(signal(), 102.0)
    # The twin: a SHORT limit at 104.5, stop 109. The dip at 02:00 does not
    # reach it; the 06:00 run to 116 fills it at 104.5 and, in the same bar,
    # reaches the stop: -1R.
    twin = score([twin_row], {"TEST": hist})[0]
    check("its twin fills at 104.5 in the 06:00 run and is stopped at 109 in that bar: -1.00R",
          (twin["status"], twin["exit_reason"], twin["fill_price"], twin["exit_price"], twin["r_net"])
          == ("filled", "STOP_LOSS", 104.5, 109.0, -1.0), twin)
    flipped = mirror_bars(hist, 102.0)
    twin_m = score([twin_row], {"TEST": flipped})[0]
    check(f"on the mirrored prices the twin fills at 104.5 and exits at 89, +{WIN_R}R",
          (twin_m["status"], twin_m["exit_reason"], twin_m["fill_price"], twin_m["exit_price"], twin_m["r_net"])
          == ("filled", "ALL_TARGETS", 104.5, 89.0, WIN_R), twin_m)
    real_m = score([signal()], {"TEST": flipped})[0]
    check("and the LONG loses there what its twin lost: -1.00R",
          (real_m["status"], real_m["exit_reason"], real_m["r_net"]) == ("filled", "STOP_LOSS", -1.0), real_m)


# ═══════════════════════════════════════════════════════════════
# 5. Repeats keep their structure
# A re-run that re-issues the same trade is one signal (find_repeats). Its
# twin must repeat the first one's twin, or the twins would count it twice.
# ═══════════════════════════════════════════════════════════════

@section("5. A repeat's twin repeats the first signal's twin")
def _repeats():
    first = signal()
    again = signal(timestamp="2026-02-01T10:30:00+00:00", run_id="TEST-2", price_at_signal=103.0)
    check("control: the second row repeats the first", bt.find_repeats([first, again]) == {1: 0},
          bt.find_repeats([first, again]))
    need_baseline()
    twins = bl.mirror_rows([first, again])
    check("the repeat is mirrored around the FIRST row's price (102.0, not its own 103.0)",
          twins[1]["mirrored_around"] == 102.0 and twins[1]["entry_zone"] == twins[0]["entry_zone"] == [105.0, 104.0],
          [(x["mirrored_around"], x["entry_zone"]) for x in twins])
    check("so its twin repeats the first twin", bt.find_repeats(twins) == {1: 0}, bt.find_repeats(twins))
    scored = score(twins, {"TEST": bars(WIN, "2026-01-10 00:00", "2026-03-31 23:00")})
    check("and the scorer counts it once: the second twin's status is repeat",
          [r["status"] for r in scored] == ["filled", "repeat"], [r["status"] for r in scored])
    own = bl.mirror_signal(again, 103.0)
    check("control: mirrored around its own price it would be a new signal (zone 107-106)",
          own["entry_zone"] == [107.0, 106.0] and bt.find_repeats([twins[0], own]) == {}, own["entry_zone"])
    lost = bl.mirror_rows([signal(price_at_signal=None)])[0]
    check("a row without a price at signal gets a twin without an entry zone (unusable)",
          lost["mirrored_around"] is None and lost["entry_zone"] == [], lost)


# ═══════════════════════════════════════════════════════════════
# 6. The coin flip, exactly and by draws
# ═══════════════════════════════════════════════════════════════

@section("6. The coin flip: exact numbers by hand, draws that agree, a fixed seed")
def _coin_flip():
    need_baseline()
    # Signals give +2.00, -1.00, 0; their twins -1.00, +1.00, 0 (in cents of R).
    # The third coin's sides are equal, so 2 coins matter: 4 combinations,
    # totals 2-1 = 1, 2+1 = 3, -1-1 = -2, -1+1 = 0, each 1/4.
    cf = bl.coin_flip([200, -100, 0], [-100, 100, 0], draws=100_000, seed=1)
    e, d = cf["exact"], cf["draws"]
    check("2 coins matter, 4 combinations", (cf["coins"], e["combinations"]) == (2, 4), cf)
    check("real total +1.00R, all twins 0.00R", (cf["real_total_r"], cf["all_twins_total_r"]) == (1.0, 0.0), cf)
    check("exact mean (1 + 3 - 2 + 0) / 4 = 0.50R", e["mean_r"] == 0.5, e)
    check("exact sd sqrt(1.5^2 + 1^2) = 1.8028R", e["sd_r"] == round(math.sqrt(3.25), 4), e)
    check("exact 5th / 50th / 95th percentiles -2 / 0 / 3",
          (e["p5_r"], e["p50_r"], e["p95_r"]) == (-2.0, 0.0, 3.0), e)
    check("exact share at or above the real total: 1 and 3 of 4 = 0.5", e["share_at_or_above_real"] == 0.5, e)
    check("100,000 draws: mean within 0.03R of 0.50 (5 standard errors)", abs(d["mean_r"] - 0.5) < 0.03, d)
    check("draws: share within 0.01 of 0.5", abs(d["share_at_or_above_real"] - 0.5) < 0.01, d)
    check("draws: 5th and 95th percentiles -2 and 3", (d["p5_r"], d["p95_r"]) == (-2.0, 3.0), d)
    again = bl.coin_flip([200, -100, 0], [-100, 100, 0], draws=100_000, seed=1)
    check("the same seed gives the same draws", again == cf)
    other = bl.coin_flip([200, -100, 0], [-100, 100, 0], draws=100_000, seed=2)
    check("another seed: other draws, the same exact numbers",
          other["draws"] != cf["draws"] and other["exact"] == cf["exact"], other["draws"])

    # Against brute force: 10 coins, all 1024 combinations listed.
    rnd = random.Random(7)
    real = [rnd.randint(-150, 400) for _ in range(10)]
    twin = [rnd.randint(-150, 400) for _ in range(10)]
    totals = sorted(sum(pair[c] for pair, c in zip(zip(real, twin), coins))
                    for coins in itertools.product((0, 1), repeat=10))
    cf = bl.coin_flip(real, twin, draws=0)

    def q(p):   # the smallest total reached with probability >= p%
        need = math.ceil(p / 100 * 1024)
        return totals[need - 1]

    check("brute force over 1024 combinations: the same share at or above the real total",
          cf["exact"]["share_at_or_above_real"] == round(sum(x >= sum(real) for x in totals) / 1024, 6),
          (cf["exact"]["share_at_or_above_real"], sum(x >= sum(real) for x in totals) / 1024))
    check("brute force: the same mean and percentiles",
          (cf["exact"]["mean_r"], cf["exact"]["p5_r"], cf["exact"]["p50_r"], cf["exact"]["p95_r"])
          == (round(sum(totals) / 1024 / 100, 4), q(5) / 100, q(50) / 100, q(95) / 100),
          cf["exact"])


# ═══════════════════════════════════════════════════════════════
# 7. The report's groups
# ═══════════════════════════════════════════════════════════════

def _res(ref, market, day, status, r_net, issued=True, passes=True):
    return {"ref": ref, "market": market, "signal_time_utc": f"{day}T10:00:00+00:00",
            "direction": "LONG", "status": status, "r_net": r_net,
            "issued": issued, "passes_checks": passes}


ROWS = [
    _res("a", "M1", "2026-01-05", "filled", 5.0),
    _res("b", "M1", "2026-01-05", "filled", -1.0, passes=False),
    _res("c", "M2", "2026-01-06", "expired", None),
    _res("d", "M2", "2026-01-07", "filled", 2.0),
    _res("e", "M2", "2026-01-07", "filled", 1.0, issued=False, passes=False),
]
TWINS = [{"status": "filled", "r_net": -1.0}, {"status": "filled", "r_net": 1.5},
         {"status": "filled", "r_net": 3.0}, {"status": "expired", "r_net": None},
         {"status": "filled", "r_net": -1.0}]


@section("7. The report: groups, per signal and per market-day, without the largest trade")
def _report():
    need_baseline()
    rep = bl.baseline_report(ROWS, TWINS, draws=1000, seed=3)
    g = rep["groups"]["all_issued"]
    # Issued: a, b, c, d (e was rejected when made). Real 5 - 1 + 0 + 2 = 6;
    # twins -1 + 1.5 + 3 + 0 = 3.5.
    check("all issued: 4 signals on 3 market-days, real +6.00R, all twins +3.50R",
          (g["signals"], g["market_days"], g["real_total_r"], g["all_twins_total_r"]) == (4, 3, 6.0, 3.5), g)
    check("all issued: 3 real trades closed, 3 twins closed",
          (g["trades"], g["twin_trades"]) == (3, 3), g)
    # One coin per signal: (5, -1), (-1, 1.5), (0, 3), (2, 0). Mean
    # (4 + 0.5 + 3 + 2) / 2 = 4.75. At or above 6: with a's +5, the rest must
    # make >= +1: 3 of 4 when b gives -1, 4 of 4 when +1.5; with a's -1, at
    # most 1.5 + 3 + 2 = 6.5 more, total 5.5 < 6: none. 7 of 16.
    ps = g["per_signal"]["exact"]
    check("per signal: 4 coins, mean +4.75R, share 7/16 = 0.4375",
          (g["per_signal"]["coins"], ps["mean_r"], ps["share_at_or_above_real"]) == (4, 4.75, 0.4375), ps)
    # One coin per market-day: M1 5 Jan (a + b) = (4, 0.5), M2 6 Jan (0, 3),
    # M2 7 Jan (d) = (2, 0). Totals 6, 4, 9, 7, 2.5, 0.5, 5.5, 3.5: three of
    # the eight are at or above 6: 0.375. The mean stays 4.75.
    pd_ = g["per_day"]["exact"]
    check("per market-day: 3 coins, mean +4.75R, share 3/8 = 0.375",
          (g["per_day"]["coins"], pd_["mean_r"], pd_["share_at_or_above_real"]) == (3, 4.75, 0.375), pd_)
    w = rep["groups"]["all_issued_without_largest"]
    check("without the largest trade: a (+5.00R) left out, real +1.00R",
          (w["left_out"], w["signals"], w["real_total_r"]) == ({"ref": "a", "r_net": 5.0}, 3, 1.0), w)
    p = rep["groups"]["pass_checks"]
    check("passing the checks: a, c, d: real +7.00R, twins +2.00R",
          (p["signals"], p["real_total_r"], p["all_twins_total_r"]) == (3, 7.0, 2.0), p)
    check("per market (issued only): M1 +4.00R, M2 +2.00R",
          (rep["groups"]["market_M1"]["real_total_r"], rep["groups"]["market_M2"]["real_total_r"]) == (4.0, 2.0),
          {k: v["real_total_r"] for k, v in rep["groups"].items() if k.startswith("market_")})
    check("the twins' statuses are counted", rep["twin_accounting"] == {"filled": 4, "expired": 1},
          rep["twin_accounting"])
    check("every row is listed with its twin", [x["ref"] for x in rep["pairs"]] == list("abcde")
          and rep["pairs"][2]["twin_r_net"] == 3.0, rep["pairs"][2])
    out = bl.baseline_report(ROWS, TWINS, usable=[True, True, False, True, True], draws=1000, seed=3)
    check("a pair without a usable twin is left out of every group",
          (out["left_out_without_price"], out["groups"]["all_issued"]["signals"]) == (1, 3), out["groups"]["all_issued"])


# ═══════════════════════════════════════════════════════════════
# 8. The whole test on scored rows
# ═══════════════════════════════════════════════════════════════

@section("8. coin_flip_baseline mirrors, scores and reports in one call")
def _whole():
    need_baseline()
    prices = {"TEST": bars(WIN, "2026-01-10 00:00", "2026-03-31 23:00")}
    rows = [signal()]
    results = score(rows, prices)
    rep = bl.coin_flip_baseline(rows, results, prices, as_of_utc=t("2026-03-31 23:00"), draws=2000, seed=9)
    g = rep["groups"]["all_issued"]
    # One coin: +2.17R or its twin's -1.00R. Mean (2.17 - 1.00) / 2 = 0.585;
    # the real side is the higher one: share 0.5.
    check(f"real +{WIN_R}R, twin -1.00R, mean +0.585R, share 0.5",
          (g["real_total_r"], g["all_twins_total_r"], g["per_signal"]["exact"]["mean_r"],
           g["per_signal"]["exact"]["share_at_or_above_real"]) == (WIN_R, -1.0, 0.585, 0.5), g)
    check("the pair is listed: LONG filled, its SHORT twin filled",
          (rep["pairs"][0]["direction"], rep["pairs"][0]["twin_direction"], rep["pairs"][0]["twin_status"])
          == ("LONG", "SHORT", "filled"), rep["pairs"][0])


# ═══════════════════════════════════════════════════════════════
# 9. The command line
# ═══════════════════════════════════════════════════════════════

@section("9. backtest_signals.py --baseline prints the test and writes it to --out")
def _cli():
    from src.scoring_data import canonical_sha256, load_snapshot, snapshot_as_of, to_utc_bars
    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        store, snap = tmp / "store", tmp / "snap"
        (store / "BTCUSD").mkdir(parents=True)
        snap.mkdir()
        rows = [signal(), signal(timestamp="2026-02-20T10:30:00+00:00", run_id="TEST-3", direction="SHORT",
                                 entry_zone=[104.0, 105.0], stop_loss=109.0, targets=[99.0, 94.0, 89.0],
                                 signal_id="TEST_SWING_SHORT_B")]
        (store / "BTCUSD" / "trades.jsonl").write_text(
            "".join(json.dumps({k: v for k, v in r.items() if k != "market"}) + "\n" for r in rows))
        df = bars(WIN, "2026-01-10 00:00", "2026-03-31 23:00")
        df.to_parquet(snap / "BTCUSD_1h.parquet")
        df = to_utc_bars(pd.read_parquet(snap / "BTCUSD_1h.parquet"))
        (snap / "snapshot.json").write_text(json.dumps({
            "downloaded_at_utc": "2026-04-01T00:00:00+00:00",
            "markets": {"BTCUSD": {"file": "BTCUSD_1h.parquet", "rows": len(df),
                                   "first_bar_utc": df.index[0].isoformat(),
                                   "last_bar_utc": df.index[-1].isoformat(),
                                   "sha256_canonical_csv": canonical_sha256(df)}}}))
        base = [sys.executable, "-B", "backtest_signals.py", "BTCUSD", "--store", str(store),
                "--prices-snapshot", str(snap)]
        out = tmp / "with.json"
        run = subprocess.run(base + ["--out", str(out), "--baseline", "--draws", "2000", "--seed", "5"],
                             cwd=root, capture_output=True, text=True)
        check("it runs", run.returncode == 0, run.stderr[-600:])
        check("it prints the coin-flip test", "COIN-FLIP TEST" in run.stdout, run.stdout[-800:])
        payload = json.loads(out.read_text()) if out.exists() else {}
        b = payload.get("baseline") or {}
        check("the --out file holds it, with the draws and seed asked for",
              (b.get("draws"), b.get("seed")) == (2000, 5), {k: b.get(k) for k in ("draws", "seed")})
        need_baseline()
        signals = bt.load_signals(store, "BTCUSD")
        prices = load_snapshot(snap, ["BTCUSD"])
        as_of = snapshot_as_of(snap)
        results = bt.score_signals(signals, prices, as_of_utc=as_of)
        same = bl.coin_flip_baseline(signals, results, prices, as_of_utc=as_of, draws=2000, seed=5)
        check("its numbers are coin_flip_baseline's on the same rows and prices",
              json.loads(json.dumps(same["groups"], default=str)) == b.get("groups"),
              (same["groups"]["all_issued"]["real_total_r"], (b.get("groups") or {}).get("all_issued")))
        plain = tmp / "without.json"
        run = subprocess.run(base + ["--out", str(plain)], cwd=root, capture_output=True, text=True)
        check("without --baseline it is not run",
              run.returncode == 0 and "baseline" not in json.loads(plain.read_text())
              and "COIN-FLIP TEST" not in run.stdout, run.stderr[-300:])


# ═══════════════════════════════════════════════════════════════

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
