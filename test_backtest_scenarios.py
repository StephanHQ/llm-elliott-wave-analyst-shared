#!/usr/bin/env python3
"""
test_backtest_scenarios.py — Regression checks for backtest_scenarios.py

Plain assertions, no test framework (repo convention — see test_ew_math.py).
Pure functions on synthetic bars: no network, no store, no LLM.

Usage:
    python test_backtest_scenarios.py
"""

import pandas as pd

from backtest_scenarios import (
    resolve_scenario, distance_baseline, score_runs, mark_coupled,
    CONFIRMED, INVALIDATED, UNRESOLVED, AMBIGUOUS,
)

FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}  {detail}")
        FAILURES.append(name)


def bars(rows):
    """rows = [(date, low, high), ...]"""
    return pd.DataFrame(
        {"Low": [r[1] for r in rows], "High": [r[2] for r in rows],
         "Open": [r[1] for r in rows], "Close": [r[2] for r in rows]},
        index=pd.to_datetime([r[0] for r in rows]))


AS_OF = "2026-01-10"

print("1. resolve_scenario — the confirmation/invalidation race")

B = bars([("2026-01-11", 95, 105), ("2026-01-12", 90, 100), ("2026-01-13", 80, 92)])
r = resolve_scenario(B, AS_OF, 100.0, confirmation=104, invalidation=85, horizon_days=180)
check("confirmation touched first -> CONFIRMED", r["outcome"] == CONFIRMED, r)
check("...and reports the day it resolved", r["resolved_on"] == "2026-01-11" and r["days"] == 1, r)

r = resolve_scenario(B, AS_OF, 100.0, confirmation=120, invalidation=91, horizon_days=180)
check("invalidation touched first -> INVALIDATED", r["outcome"] == INVALIDATED, r)
check("...on the correct later bar", r["resolved_on"] == "2026-01-12", r)

r = resolve_scenario(B, AS_OF, 100.0, confirmation=104, invalidation=96, horizon_days=180)
check("both levels inside ONE bar -> AMBIGUOUS, not a win for either",
      r["outcome"] == AMBIGUOUS, r)

r = resolve_scenario(B, AS_OF, 100.0, confirmation=500, invalidation=1, horizon_days=180)
check("neither level reached -> UNRESOLVED", r["outcome"] == UNRESOLVED, r)

# a level is touched when the bar's RANGE spans it, not when the close crosses
r = resolve_scenario(bars([("2026-01-11", 95, 130)]), AS_OF, 100.0,
                     confirmation=125, invalidation=50, horizon_days=180)
check("an intraday wick through the level counts as touched",
      r["outcome"] == CONFIRMED, r)

print("\n2. Window boundaries")

check("bars at or before the as-of date are ignored",
      resolve_scenario(bars([("2026-01-09", 1, 500), ("2026-01-10", 1, 500)]),
                       AS_OF, 100.0, 104, 85, 180)["outcome"] == UNRESOLVED)
late = bars([("2026-04-20", 95, 105)])       # 100 days out
check("a hit beyond the horizon does not count",
      resolve_scenario(late, AS_OF, 100.0, 104, 85, horizon_days=30)["outcome"] == UNRESOLVED)
check("...but does inside a wider horizon",
      resolve_scenario(late, AS_OF, 100.0, 104, 85, horizon_days=180)["outcome"] == CONFIRMED)
check("no forward bars at all -> UNRESOLVED with zero available",
      resolve_scenario(bars([("2026-01-01", 1, 2)]), AS_OF, 100.0, 104, 85, 180)
      == {"outcome": UNRESOLVED, "days": None, "resolved_on": None, "bars_available": 0})

print("\n3. distance_baseline — the geometry null model")

b = distance_baseline(100.0, confirmation=105.0, invalidation=80.0)
check("predicts whichever level is nearer", b["predicts"] == CONFIRMED, b)
check("asymmetry is the far/near ratio", b["asymmetry"] == 4.0, b)
check("distances are percentages of spot",
      b["pct_to_confirmation"] == 5.0 and b["pct_to_invalidation"] == 20.0, b)
check("the mirror case predicts the other side",
      distance_baseline(100.0, 120.0, 95.0)["predicts"] == INVALIDATED)
check("near-equidistant levels are asymmetry ~1",
      abs(distance_baseline(100.0, 101.0, 99.0)["asymmetry"] - 1.0) < 0.01)

# the real BTCUSD-A geometry that motivated this whole guard
real = distance_baseline(78851.98, confirmation=82792.21, invalidation=57747.77)
check("the live BTCUSD-A case reproduces its 5.4x asymmetry",
      abs(real["asymmetry"] - 5.4) < 0.1, real)
check("...and the naive model would call it CONFIRMED on geometry alone",
      real["predicts"] == CONFIRMED)

print("\n4. score_runs — wiring")

runs = [{
    "_backtest_meta": {"as_of_date": AS_OF}, "current_price": 100.0,
    "scenarios": [
        {"scenario_id": "A", "probability_pct": 70, "direction_bias": "BULLISH",
         "wave_count": {"degree": "Minor"}, "timeframes_since_refined": 0,
         "key_levels": {"confirmation": 104, "invalidation": 85}},
        {"scenario_id": "B", "probability_pct": 30, "direction_bias": "BEARISH",
         "wave_count": {"degree": "Cycle"},
         "key_levels": {"confirmation": 91, "invalidation": 120}},
        {"scenario_id": "X", "probability_pct": 10,
         "key_levels": {"confirmation": "not-a-number", "invalidation": 5}},
        {"scenario_id": "Y", "probability_pct": 10, "key_levels": {}},
    ],
}]
rows = score_runs(runs, B, 180)
by = {r["scenario_id"]: r for r in rows}
check("scenarios without usable numeric levels are skipped, not crashed on",
      set(by) == {"A", "B"}, sorted(by))
check("each row carries outcome, baseline and the model's probability",
      by["A"]["outcome"] == CONFIRMED and by["A"]["predicts"] == CONFIRMED
      and by["A"]["probability_pct"] == 70)
check("scenario metadata is carried through for later slicing",
      by["A"]["degree"] == "Minor" and by["B"]["degree"] == "Cycle"
      and by["A"]["stale"] == 0)
check("a bearish scenario resolves on its own levels independently",
      by["B"]["outcome"] == CONFIRMED and by["B"]["days"] == 2, by["B"])

check("opposite-side level pairs are not flagged same_side",
      by["A"]["same_side"] is False and by["B"]["same_side"] is False)

print("\n4b. same_side — a pair on one side of spot is not a race")

# NOT a malformed scenario: a bearish cycle count riding a corrective B wave up
# legitimately confirms above spot. It is simply unscoreable as a binary --
# price reaches the nearer level first and the further one second whichever way
# it travels, so the outcome is fixed by ordering, not by the count being right.
ss_runs = [{
    "_backtest_meta": {"as_of_date": AS_OF}, "current_price": 100.0,
    "scenarios": [
        {"scenario_id": "S", "probability_pct": 60, "direction_bias": "BEARISH",
         "key_levels": {"confirmation": 90, "invalidation": 80}},
        {"scenario_id": "U", "probability_pct": 40, "direction_bias": "BULLISH",
         "key_levels": {"confirmation": 110, "invalidation": 120}},
    ],
}]
ss = {r["scenario_id"]: r for r in score_runs(ss_runs, B, 180)}
check("both levels below spot is flagged", ss["S"]["same_side"] is True)
check("both levels above spot is flagged too", ss["U"]["same_side"] is True)
check("the ratio test alone would NOT have caught it — asymmetry is only 2.0x",
      ss["S"]["asymmetry"] == 2.0, ss["S"]["asymmetry"])

print("\n5. mark_coupled — scenarios are not independent observations")

# The real BTCUSD 2024-07-01 shape: A (55% BULLISH) confirms at +5.7% and
# invalidates at -6.8%; B (25% BEARISH) confirms at -6.8% and invalidates at
# +5.7% — A's two levels in the opposite roles. One price move resolves both.
def row(sid, prob, conf, inval, as_of="2026-01-10"):
    return {"as_of": as_of, "scenario_id": sid, "probability_pct": prob,
            "confirmation": conf, "invalidation": inval}

rows = mark_coupled([row("A", 55, 66_000, 58_500), row("B", 25, 58_500, 66_000),
                     row("C", 15, 74_000, 42_000), row("D", 5, 42_000, 74_000)])
by = {r["scenario_id"]: r for r in rows}
check("an inverted level pair is detected as coupled",
      by["A"]["coupled_with"] == ["B"] and by["B"]["coupled_with"] == ["A"], by["A"])
check("a second independent pair couples separately, not to the first",
      by["C"]["coupled_with"] == ["D"], by["C"])
check("the higher-probability member represents the pair",
      by["A"]["coupled_primary"] and not by["B"]["coupled_primary"])
check("...in the second pair too",
      by["C"]["coupled_primary"] and not by["D"]["coupled_primary"])
check("4 scenarios collapse to 2 independent events",
      sum(1 for r in rows if r["coupled_primary"]) == 2)

check("small rounding differences still couple (within 1%)",
      mark_coupled([row("A", 55, 66_000, 58_500),
                    row("B", 25, 58_530, 66_100)])[0]["coupled_with"] == ["B"])
check("genuinely different levels are NOT coupled",
      mark_coupled([row("A", 55, 66_000, 58_500),
                    row("B", 25, 91_000, 40_000)])[0]["coupled_with"] == [])
check("a scenario sharing only ONE level is not coupled",
      mark_coupled([row("A", 55, 66_000, 58_500),
                    row("B", 25, 58_500, 40_000)])[0]["coupled_with"] == [])
check("coupling never spans different as-of dates",
      mark_coupled([row("A", 55, 66_000, 58_500),
                    row("B", 25, 58_500, 66_000, as_of="2026-02-10")])[0]["coupled_with"] == [])
check("an uncoupled scenario stays its own primary",
      mark_coupled([row("A", 55, 66_000, 58_500)])[0]["coupled_primary"])

# Coupling is a WITHIN-RUN phenomenon (a mirrored pair sharing one level pair
# inverted). Grouping by date was equivalent while every date had one run, but
# imported live runs put several on one date — 2026-08-26 has four — and every
# run restarts its scenario ids at "A". Without the run split, run 1's A and
# run 2's A cross-couple and cancel each other out.
_two_runs = [dict(row("A", 55, 66_000, 58_500), run_id="r1"),
             dict(row("A", 60, 58_500, 66_000), run_id="r2")]
_marked = mark_coupled(_two_runs)
check("mirrored levels in DIFFERENT runs on one date are not coupled",
      all(m["coupled_with"] == [] and m["coupled_primary"] for m in _marked),
      [(m["run_id"], m["coupled_with"]) for m in _marked])
check("...while the same mirror WITHIN one run still couples",
      mark_coupled([dict(row("A", 55, 66_000, 58_500), run_id="r1"),
                    dict(row("B", 25, 58_500, 66_000), run_id="r1")])[1]["coupled_primary"] is False)

print("\n6. import_live_runs — live runs as sample points, without inflating n")

import json as _json, tempfile as _tf, pathlib as _pl
from unittest.mock import patch as _patch
import import_live_runs as _ilr

def _run(rid, ts, price=100.0, conf=104.0, inval=95.0, legacy=False):
    kl = ({"support": [90], "resistance": [110], "invalidation": inval} if legacy
          else {"confirmation": conf, "invalidation": inval})
    return {"run_id": rid, "analyzed_at": ts, "current_price": price,
            "scenarios": [{"scenario_id": "A", "probability_pct": 60,
                           "direction_bias": "BULLISH", "key_levels": kl}]}

with _tf.TemporaryDirectory() as _td:
    _root = _pl.Path(_td)
    _hist, _store = _root/"_history"/"BTCUSD", _root/"_backtest_store"
    _hist.mkdir(parents=True)
    (_hist/"2026-08-17T20-02-39.json").write_text(_json.dumps(
        _run("BTCUSD-20260817T1817", "2026-08-17T20:02:39+00:00")))
    # same run_id in a progress archive — must NOT be filed a second time
    (_hist/"BTCUSD-20260817T1817_cascade.json").write_text(_json.dumps(
        _run("BTCUSD-20260817T1817", "2026-08-17T20:02:39+00:00")))
    # a second run the SAME day: an ensemble draw, not a new observation
    (_hist/"2026-08-17T22-00-00.json").write_text(_json.dumps(
        _run("BTCUSD-20260817T2200", "2026-08-17T22:00:00+00:00")))
    with _patch.object(_ilr, "HISTORY_DIR", _root/"_history"), \
         _patch.object(_ilr, "BACKTEST_STORE", _store), \
         _patch.object(_ilr, "PROJECT_ROOT", _root):
        st = _ilr.import_symbol("BTCUSD")
        check("the cascade progress archive is not imported as a second run",
              st["imported"] == 2, st)
        check("...and both same-day runs are kept, but counted as one date",
              len(st["days"]) == 1 and st["found"] == 2, st)
        again = _ilr.import_symbol("BTCUSD")
        check("re-importing is idempotent", again["imported"] == 0 and again["skipped"] == 2, again)
    _imported = sorted(f.name for f in _store.glob("BTCUSD/live_*.json"))
    check("files are keyed by run_id so same-day runs cannot overwrite",
          _imported == ["live_BTCUSD-20260817T1817.json",
                        "live_BTCUSD-20260817T2200.json"], _imported)
    _meta = _json.loads((_store/"BTCUSD"/"live_BTCUSD-20260817T1817.json").read_text())["_backtest_meta"]
    check("imported runs carry as_of + source so the scorer can tell them apart",
          _meta["as_of_date"] == "2026-08-17" and _meta["source"] == "live", _meta)

# The 2026-03-27 run in _history/BTC/ uses an older key_levels schema
# (support/resistance lists, no `confirmation`). score_runs skips those, so the
# importer must count them rather than report an import that adds nothing.
check("runs with no confirmation level are counted as unscoreable",
      _ilr._scoreable(_run("x", "2026-01-01T00:00:00+00:00", legacy=True)) == 0)
check("...while a normal run scores", _ilr._scoreable(_run("y", "2026-01-01T00:00:00+00:00")) == 1)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
