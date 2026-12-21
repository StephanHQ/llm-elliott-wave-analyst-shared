#!/usr/bin/env python3
"""
test_exclusive_scoring.py — Known-answer checks for the exclusive scoring in
backtest_scenarios.py: the alternatives of one run race each other and exactly
one can win, so the probability vector is scored as a whole.

Plain assertions, no test framework (repo convention — see test_ew_math.py).
Synthetic bars and hand-worked answers: no network, no stored runs, no LLM.

Usage:
    python test_exclusive_scoring.py
"""

import json
import math
import tempfile
from pathlib import Path

import pandas as pd

from backtest_scenarios import (
    CONFIRMED, INVALIDATED, VERDICT, TIE, NO_VERDICT, PENDING, UNSCOREABLE,
    FIRST_CONFIRMED, SHARED_CREDIT, LOG_FLOOR,
    run_counts, first_touch_orders, first_confirmed, shared_credit, exclusive_outcome,
    fair_game_orders, fair_game_probs, brier_multi, log_score, closest_level_base_rate,
    score_exclusive, summarize_exclusive, poisson_binomial, two_sided_p, sign_flip_p,
    legacy_oracle_brier, legacy_climatology_brier, resolve_scenario, score_runs,
    bars_fingerprint, save_bars_snapshot, load_bars_snapshot, load_runs,
)

FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}  {detail}")
        FAILURES.append(name)


def close(a, b, tol=1e-9):
    return abs(a - b) <= tol


def bars(*rows, start=100.0):
    """rows = (date, low, high, close); each bar opens where the last one closed."""
    opens, prev = [], start
    for r in rows:
        opens.append(prev)
        prev = r[3]
    return pd.DataFrame(
        {"Open": opens, "High": [r[2] for r in rows], "Low": [r[1] for r in rows],
         "Close": [r[3] for r in rows], "Volume": [1000] * len(rows)},
        index=pd.to_datetime([r[0] for r in rows]))


def count(conf, inval, p=0.25, cid="?"):
    return {"id": cid, "conf": float(conf), "inval": float(inval), "p": p}


AS_OF, SPOT = "2026-01-10", 100.0

# ─────────────────────────────────────────────────────────────────
print("1. first_touch_orders — the order in which levels traded")

B1 = bars(("2026-01-11", 99, 106, 104), ("2026-01-12", 89, 105, 90), ("2026-01-13", 79, 91, 80))
orders, day_of, complete = first_touch_orders(B1, AS_OF, SPOT, {105, 90, 80, 120}, 180)
check("levels on separate days give one order", orders == [(105, 90, 80)], orders)
check("...each with the day it first traded", day_of == {105: 1, 90: 2, 80: 3}, day_of)
check("a level never reached is not in the order", 120 not in orders[0])
check("bars ending before the horizon are flagged incomplete", complete is False)
check("...and complete once they cover it",
      first_touch_orders(B1, AS_OF, SPOT, {105}, 3)[2] is True)

two_sided = bars(("2026-01-11", 89, 106, 100))
orders, _, _ = first_touch_orders(two_sided, AS_OF, SPOT, {105, 90}, 180)
check("one bar through levels on BOTH sides keeps both possible orders",
      sorted(orders) == [(90, 105), (105, 90)], orders)

one_side = bars(("2026-01-11", 99, 125, 124))
orders, _, _ = first_touch_orders(one_side, AS_OF, SPOT, {120, 105}, 180)
check("levels on ONE side of the start are ordered by distance (no ambiguity)",
      orders == [(105, 120)], orders)

# Prev close 100, next bar trades 102.5-104 only: a path from 100 to 102.5 must
# cross 101. The legacy race looks at high/low only and misses it.
gap = bars(("2026-01-11", 102.5, 104, 103.5))
orders, day_of, _ = first_touch_orders(gap, AS_OF, SPOT, {101, 50}, 180)
check("a level inside the gap between two bars was crossed", day_of.get(101) == 1, day_of)
check("...which the legacy high/low race misses",
      resolve_scenario(gap, AS_OF, SPOT, 101, 50, 180)["outcome"] != CONFIRMED)

orders, day_of, _ = first_touch_orders(bars(("2026-01-11", 99, 101, 100.5)), AS_OF, SPOT,
                                       {100.0, 101}, 180)
check("a level exactly at spot is touched first", orders == [(100.0, 101)], orders)

early = bars(("2026-01-09", 1, 500, 100), ("2026-01-10", 1, 500, 100))
check("bars on or before the as-of date are ignored",
      first_touch_orders(early, AS_OF, SPOT, {105}, 180)[1] == {})
late = bars(("2026-04-20", 95, 106, 100))
check("a touch beyond the horizon does not count",
      first_touch_orders(late, AS_OF, SPOT, {105}, 30)[1] == {})

# ─────────────────────────────────────────────────────────────────
print("\n2. first_confirmed / shared_credit — the rules on a known order")

A, Bm, C, D = count(105, 90), count(90, 105), count(120, 80), count(80, 120)
check("the first confirmation of a count still in wins",
      first_confirmed((105, 120, 90, 80), [A, Bm, C, D]) == {0: 1.0})
check("one touch can confirm a count and knock out its mirror at once",
      first_confirmed((90, 105), [A, Bm, C, D]) == {1: 1.0})
X, Y = count(110, 95), count(130, 85)
check("a count knocked out earlier cannot win when its confirmation trades later",
      first_confirmed((95, 110, 130), [X, Y]) == {1: 1.0})
check("two counts with the same confirmation price split the point",
      first_confirmed((110,), [count(110, 90), count(110, 80)]) == {0: 0.5, 1: 0.5})
check("no confirmation, no winner", first_confirmed((95, 85), [X, Y]) == {})
check("shared credit: every count that won its own race shares the point",
      shared_credit((105, 120, 90, 80), [A, Bm, C, D]) == {0: 0.5, 2: 0.5})

# ─────────────────────────────────────────────────────────────────
print("\n3. exclusive_outcome — several counts win their own race, one wins the race")

# Four alternatives, the shape the model writes: a near mirrored pair (A/B) and
# two counts further out. Price rises through 105, then 115 and 120.
RUN = {"_backtest_meta": {"as_of_date": AS_OF}, "current_price": SPOT, "scenarios": [
    {"scenario_id": "A", "probability_pct": 40, "key_levels": {"confirmation": 105, "invalidation": 90}},
    {"scenario_id": "B", "probability_pct": 30, "key_levels": {"confirmation": 90, "invalidation": 105}},
    {"scenario_id": "C", "probability_pct": 20, "key_levels": {"confirmation": 120, "invalidation": 80}},
    {"scenario_id": "E", "probability_pct": 10, "key_levels": {"confirmation": 115, "invalidation": 85}},
]}
UP = bars(("2026-01-11", 99, 106, 105), ("2026-01-12", 104, 121, 120))
legacy = score_runs([RUN], UP, 180)
check("legacy: three of the four alternatives 'win' at once",
      sum(r["outcome"] == CONFIRMED for r in legacy) == 3, [r["outcome"] for r in legacy])
counts = run_counts(RUN)
res = exclusive_outcome(UP, AS_OF, SPOT, counts, 180)
check("exclusive: exactly one winner, the count confirmed first (A, day 1)",
      res["status"] == VERDICT and res["shares"] == {0: 1.0} and res["day"] == 1, res)
res_s = exclusive_outcome(UP, AS_OF, SPOT, counts, 2, SHARED_CREDIT)
check("shared credit splits the point among A, C and E",
      res_s["shares"] == {0: 1 / 3, 2: 1 / 3, 3: 1 / 3}, res_s)
check("...a split by design, so not flagged as a tie", res_s["status"] == VERDICT, res_s)

tie = exclusive_outcome(bars(("2026-01-11", 89, 106, 100)), AS_OF, SPOT, counts, 180)
check("one bar through A's and B's confirmations: a TIE, the point split",
      tie["status"] == TIE and tie["shares"] == {0: 0.5, 1: 0.5}, tie)

XY = [count(105, 95), count(130, 70)]
amb = exclusive_outcome(bars(("2026-01-11", 94, 106, 100), ("2026-01-12", 98, 102, 100)),
                        AS_OF, SPOT, XY, 2)
check("a bar that may have knocked X out before confirming it is flagged TIE",
      amb["status"] == TIE and amb["shares"] == {0: 1.0}, amb)

flat = bars(("2026-01-11", 98, 102, 100), ("2026-01-12", 98, 102, 100),
            ("2026-01-13", 98, 102, 100))
check("no winner once the horizon has passed: NO_VERDICT",
      exclusive_outcome(flat, AS_OF, SPOT, counts, 3)["status"] == NO_VERDICT)
check("no winner yet with bars missing: PENDING, not a loss",
      exclusive_outcome(flat, AS_OF, SPOT, counts, 180)["status"] == PENDING)

# ─────────────────────────────────────────────────────────────────
print("\n4. fair_game_probs — gambler's ruin, worked by hand")

pair = [count(105, 80), count(80, 105)]
check("a mirrored pair: (spot - low) / (high - low) = 20/25 = 80% for the upper",
      all(close(a, b) for a, b in zip(fair_game_probs(SPOT, pair), [0.8, 0.2])),
      fair_game_probs(SPOT, pair))

# A: confirm 110 / out at 95; B: confirm 90 / out at 120. From 100: 110 before 95
# with 5/15 (A wins). Else from 95: 90 first with 15/20... B wins; else 110 (A is
# out), then 90 before 120 with 1/3 (B wins), else 120 knocks B out: no winner.
#   P(A) = 1/3,  P(B) = 2/3 * (3/4 + 1/4 * 1/3) = 5/9,  P(none) = 1/9
two = [count(110, 95), count(90, 120)]
seqs = fair_game_orders(SPOT, {110, 95, 90, 120})
check("every order's chance adds up to 1", close(sum(p for p, _ in seqs), 1.0))
p_a = sum(p for p, s in seqs if first_confirmed(s, two) == {0: 1.0})
p_b = sum(p for p, s in seqs if first_confirmed(s, two) == {1: 1.0})
check("hand-worked: P(A first) = 1/3", close(p_a, 1 / 3), p_a)
check("hand-worked: P(B first) = 5/9", close(p_b, 5 / 9), p_b)
check("...and conditional on a winner 3/8 vs 5/8",
      all(close(a, b) for a, b in zip(fair_game_probs(SPOT, two), [3 / 8, 5 / 8])))

outer = [count(105, 95), count(95, 105), count(120, 80)]
check("a count whose levels lie outside a nearer pair around spot can never win: 0",
      fair_game_probs(SPOT, outer)[2] == 0.0, fair_game_probs(SPOT, outer))

# Nothing below spot: the floor is zero, so 125 is reached with 100/125 = 80%,
# then 150 from 125 with 125/150.
seqs = fair_game_orders(SPOT, {125, 150})
want = {(125.0, 150.0): 0.8 * 125 / 150, (125.0,): 0.8 * (1 - 125 / 150), (): 0.2}
check("no level below: price can sink towards zero instead",
      len(seqs) == 3 and all(close(p, want[tuple(s)]) for p, s in seqs), seqs)

wide = [count(200, 50), count(50, 200)]
check("on prices, 200 before 50 from 100: (100-50)/(200-50) = 1/3",
      close(fair_game_probs(SPOT, wide)[0], 1 / 3))
check("on log prices: ln(100/50) / ln(200/50) = 1/2",
      close(fair_game_probs(SPOT, wide, space="log")[0], 0.5))

# ─────────────────────────────────────────────────────────────────
print("\n5. Scores — proper scoring rules")

check("multi-class Brier: (.5,.3,.2) when the 2nd wins = .25+.49+.04 = .78",
      close(brier_multi([.5, .3, .2], [0, 1, 0]), 0.78))
check("a perfect forecast scores 0", brier_multi([0, 1, 0], [0, 1, 0]) == 0)
check("uniform over 4 counts scores 1 - 1/4 = 0.75",
      close(brier_multi([.25] * 4, [1, 0, 0, 0]), 0.75))
check("log score: -ln(0.3) when the 0.3 count wins",
      close(log_score([.5, .3, .2], [0, 1, 0]), -math.log(0.3)))
check("a stated 0% that wins costs -ln(0.005), not infinity",
      close(log_score([1, 0], [0, 1]), -math.log(LOG_FLOOR)))
check("a split point weights the log score by its shares",
      close(log_score([.5, .3, .2], [.5, .5, 0]), -(.5 * math.log(.5) + .5 * math.log(.3))))
q = [0.6, 0.3, 0.1]                      # the true chances


def expected(score, p):
    return sum(qk * score(p, [1.0 if j == k else 0.0 for j in range(3)]) for k, qk in enumerate(q))


for name, sc in (("Brier", brier_multi), ("log", log_score)):
    honest = expected(sc, q)
    check(f"{name} is proper: stating the true chances beats shading them",
          all(expected(sc, alt) > honest for alt in ([.8, .15, .05], [.4, .4, .2],
                                                      [1 / 3] * 3, [.6, .4, 0.0])))

# ─────────────────────────────────────────────────────────────────
print("\n6. run_counts and score_exclusive — wiring")

c = run_counts({"scenarios": [
    {"scenario_id": "A", "probability_pct": 61, "key_levels": {"confirmation": 1, "invalidation": 2}},
    {"scenario_id": "B", "probability_pct": 40, "key_levels": {"confirmation": 3, "invalidation": 4}}]})
check("probabilities adding up to 101 are rescaled to 1",
      close(sum(x["p"] for x in c), 1.0) and c[0]["p_stated"] == 61)
check("a run with a count lacking levels is unscoreable as a whole",
      run_counts({"scenarios": [{"probability_pct": 50, "key_levels": {"confirmation": 1}},
                                {"probability_pct": 50, "key_levels": {"confirmation": 3,
                                                                       "invalidation": 4}}]}) is None)
check("...and so is one with a level that is not a finite number",
      run_counts({"scenarios": [{"probability_pct": 50, "key_levels": {"confirmation": float("nan"),
                                                                       "invalidation": 2}},
                                {"probability_pct": 50, "key_levels": {"confirmation": 3,
                                                                       "invalidation": 4}}]}) is None)
check("...and so is one giving one price for both levels",
      run_counts({"scenarios": [{"probability_pct": 50, "key_levels": {"confirmation": 1,
                                                                       "invalidation": 1}},
                                {"probability_pct": 50, "key_levels": {"confirmation": 3,
                                                                       "invalidation": 4}}]}) is None)


def run(as_of, pa, pb, pc, a_conf=104):
    return {"_backtest_meta": {"as_of_date": as_of}, "current_price": SPOT, "scenarios": [
        {"scenario_id": "A", "probability_pct": pa, "key_levels": {"confirmation": a_conf, "invalidation": 95}},
        {"scenario_id": "B", "probability_pct": pb, "key_levels": {"confirmation": 95, "invalidation": a_conf}},
        {"scenario_id": "C", "probability_pct": pc, "key_levels": {"confirmation": 130, "invalidation": 60}}]}


# three dates, same levels: A won, B won, A won
PATHS = bars(("2026-01-11", 99, 106, 105), ("2026-02-11", 94, 101, 95), ("2026-03-11", 99, 106, 105))
RUNS = [run("2026-01-10", 60, 30, 10), run("2026-02-10", 50, 40, 10), run("2026-03-10", 70, 20, 10)]
rows = score_exclusive(RUNS, PATHS, 20)
check("each run's winner: A, B, A",
      [r["outcome"] for r in rows] == [[1, 0, 0], [0, 1, 0], [1, 0, 0]], [r["outcome"] for r in rows])
check("the main count is the highest stated probability", [r["lead"] for r in rows] == [0, 0, 0])
check("fair game: A (4 above) before B (5 below) with 5/9; C, outside the pair, 0",
      all(close(a, b) for a, b in zip(rows[0]["fair"], [5 / 9, 4 / 9, 0.0])), rows[0]["fair"])
check("...and the model read for this race rescales A and B to 60/90 and 30/90",
      all(close(a, b) for a, b in zip(rows[0]["p_win"], [2 / 3, 1 / 3, 0])) and
      close(rows[0]["mass_cannot_win"], 0.10), rows[0]["p_win"])
# A's confirmation (4 away) is the closest on every date. Leave-one-out: for
# date 1 the others are B-won and A-won -> 1 win of 2 -> (1+1)/(2+2) = 0.5.
check("closest-level base rate, leave-one-out: date 1 gives A (1+1)/(2+2) = 0.5",
      all(close(a, b) for a, b in zip(rows[0]["clim"], [0.5, 0.25, 0.25])), rows[0]["clim"])
check("...date 2 (A won both others): (2+1)/(2+2) = 0.75, the rest 0.125 each",
      all(close(a, b) for a, b in zip(rows[1]["clim"], [0.75, 0.125, 0.125])), rows[1]["clim"])
tied = score_exclusive([run(r["_backtest_meta"]["as_of_date"], 60, 30, 10, a_conf=105)
                        for r in RUNS], PATHS, 20)
check("two confirmations equally close share the base rate: (2+1)/(2+2) split in two",
      all(close(a, b) for a, b in zip(tied[0]["clim"], [0.375, 0.375, 0.25])), tied[0]["clim"])
s = summarize_exclusive(rows)
check("main count first: 2 of 3", s["lead"]["hits"] == 2 and s["lead"]["n"] == 3)
want = (brier_multi([.6, .3, .1], [1, 0, 0]) + brier_multi([.5, .4, .1], [0, 1, 0])
        + brier_multi([.7, .2, .1], [1, 0, 0])) / 3
check("mean model Brier matches the hand sum", close(s["mean"]["model, as stated"]["brier"], want))
check("model's own expectation of main-count hits = 0.6 + 0.5 + 0.7",
      close(s["lead"]["model, as stated"]["expected"], 1.8))

# repeat runs on one date share one outcome: tests count dates
REP = [run("2026-01-10", 60, 30, 10), run("2026-01-10", 55, 35, 10), run("2026-02-10", 50, 40, 10)]
s2 = summarize_exclusive(score_exclusive(REP, PATHS, 20))
check("two runs on one date count as ONE date in the paired tests",
      s2["tests"]["model, as stated|uniform|brier"]["dates"] == 2, s2["tests"])
bad = score_exclusive([{"_backtest_meta": {"as_of_date": AS_OF}, "current_price": SPOT,
                        "scenarios": [{"probability_pct": 100, "key_levels": {}}]}], PATHS, 20)
check("an unscoreable run is listed, not scored", bad[0]["status"] == UNSCOREABLE)

# ─────────────────────────────────────────────────────────────────
print("\n7. Exact statistics")

check("sign-flip: three equal wins -> only 1 of 8 patterns is as good: p = 1/8",
      close(sign_flip_p([-1, -1, -1]), 1 / 8))
check("sign-flip: one win, one loss -> 3 of 4 patterns at or below 0",
      close(sign_flip_p([-1, 1]), 3 / 4))
check("above 16 dates the test samples patterns: 20 equal wins -> p near 2^-20",
      sign_flip_p([-1.0] * 20) < 1e-4, sign_flip_p([-1.0] * 20))
check("...and 10 wins, 10 losses of one size -> p near one half",
      0.5 < sign_flip_p([-1.0, 1.0] * 10) < 0.7, sign_flip_p([-1.0, 1.0] * 10))
check("Poisson-binomial with equal chances is the binomial",
      all(close(a, math.comb(10, k) / 1024) for k, a in enumerate(poisson_binomial([.5] * 10))))
check("two-sided exact binomial: 9 of 10 at 1/2 -> 22/1024",
      close(two_sided_p(poisson_binomial([.5] * 10), 9), 22 / 1024))
check("P(X >= 11 | 14 at 70%) = 0.355, the legacy row-1 p",
      round(sum(poisson_binomial([.7] * 14)[11:]), 3) == 0.355)

# ─────────────────────────────────────────────────────────────────
print("\n8. The legacy Brier's handicap, on the section-3 run")

# Scored legacy counts: A (B is A's mirror, so coupled away), C and E — all
# three confirmed. The base rate is 100%, so the constant scores 0. Numbers
# adding up to 100% are best at 1/3 each: (2/3)^2 = 0.444 per count.
check("legacy constant: 0", legacy_climatology_brier(legacy) == 0.0)
check("best legacy Brier for numbers adding up to 100%, even clairvoyant: 4/9",
      close(legacy_oracle_brier(legacy), 4 / 9), legacy_oracle_brier(legacy))
check("...while a forecaster all-in on the true winner scores 0 on the exclusive test",
      brier_multi([1, 0, 0, 0], [1, 0, 0, 0]) == 0)

# ─────────────────────────────────────────────────────────────────
print("\n9. Price snapshot — one fixed copy of the bars, checked by fingerprint")

with tempfile.TemporaryDirectory() as td:
    snap = bars(("2026-01-11", 99, 106, 104), ("2026-01-12", 89, 105, 90))
    path = save_bars_snapshot(snap, td, "BTCUSD", "BTC-USD", "2026-01-11", "2026-01-13")
    meta = json.loads((Path(td) / "snapshot.json").read_text())["markets"]["BTCUSD"]
    lines = ["timestamp_utc,open,high,low,close,volume",
             "2026-01-11T00:00:00+00:00,100.000000,106.000000,99.000000,104.000000,1000",
             "2026-01-12T00:00:00+00:00,104.000000,105.000000,89.000000,90.000000,1000"]
    import hashlib
    check("the fingerprint is the sha256 of the canonical CSV",
          meta["sha256_canonical_csv"] == hashlib.sha256("\n".join(lines).encode()).hexdigest())
    check("rows and first/last bar in UTC are recorded",
          meta["rows"] == 2 and meta["first_bar_utc"] == "2026-01-11T00:00:00+00:00"
          and meta["last_bar_utc"] == "2026-01-12T00:00:00+00:00", meta)
    back = load_bars_snapshot(path)
    check("loading gives the same bars back (UTC days, tz-naive)",
          back.index.tz is None and bars_fingerprint(back) == meta["sha256_canonical_csv"])
    tampered = pd.read_parquet(path)
    tampered.iloc[0, tampered.columns.get_loc("High")] = 107.0
    tampered.to_parquet(path)
    try:
        load_bars_snapshot(path)
        refused = False
    except SystemExit:
        refused = True
    check("a changed bar no longer matches the fingerprint and is refused", refused)

# ─────────────────────────────────────────────────────────────────
print("\n10. load_runs — choosing the runs to score")

with tempfile.TemporaryDirectory() as td:
    for d in ("2024-07-01", "2026-01-22", "2026-10-01"):
        (Path(td) / f"{d}.json").write_text(json.dumps(
            {"_backtest_meta": {"as_of_date": d}, "scenarios": [{"scenario_id": "A"}]}))
    (Path(td) / "broken.json").write_text("{")
    got = [o["_backtest_meta"]["as_of_date"] for o in load_runs("X", td, as_of_to="2026-01-31")]
    check("--as-of-to keeps the sweep and drops later runs", got == ["2024-07-01", "2026-01-22"], got)
    got = [o["_backtest_meta"]["as_of_date"] for o in load_runs("X", td, as_of_from="2026-01-01")]
    check("--as-of-from drops earlier runs", got == ["2026-01-22", "2026-10-01"], got)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
