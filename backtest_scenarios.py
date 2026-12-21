#!/usr/bin/env python3
"""
backtest_scenarios.py — Score Elliott Wave SCENARIOS, not signals
═════════════════════════════════════════════════════════════════

backtest_signals.py walks entry/stop/target and reports R-multiples. This
scores the layer above: every scenario states a `key_levels.confirmation` and
a `key_levels.invalidation`, which is a well-defined race — walk forward from
the as-of date and see which price touches first.

WHY HIT RATE IS THE WRONG HEADLINE NUMBER
─────────────────────────────────────────
Those two levels are almost never equidistant from spot. Measured on the
2026-08-27 live runs, scenario BTCUSD-A's confirmation sat 5.0% away and its
invalidation 26.8% away — 5.4x further. A predictor that knows nothing about
Elliott Wave and simply answers "whichever level is nearer gets hit first"
scores well on a set like that. Report raw hit rate and you will mostly be
measuring geometry.

So every scenario is also scored against that naive baseline, and three
numbers come out:

  1. CALIBRATION — bucket by the model's own probability_pct and compare to
     realised frequency. Skill lives in the ranking: a 65% scenario should
     resolve correct about 65% of the time. This is the headline.
  2. LIFT over the distance baseline — the only number that means "the wave
     count added something the geometry did not already imply".
  3. SYMMETRIC SUBSET — scenarios whose two levels are within `--symmetry`
     of equidistant. Genuine coin-flips where only analysis breaks the tie.
     Far fewer samples, far more signal per sample.

THE LEGACY SCORING ABOVE IS NOT A FAIR TEST OF THE PROBABILITIES
────────────────────────────────────────────────────────────────
It races each scenario against its own two levels, so several alternatives of
one run "win" at once, while probability_pct is the chance that a count is THE
right one (a run's alternatives add up to 100%). Its Brier score and
calibration therefore punish any coherent probability vector; on the 14-date
sweep even a clairvoyant forecaster whose numbers add up to 100% could not
have beaten the constant it was compared with. It is kept, unchanged, so the
published numbers can be reproduced and compared.

The fair test is the EXCLUSIVE SCORING (section at the end of the file): the
alternatives of one run race each other, a count is out once its invalidation
trades first, and the first count confirmed while still in wins. One winner per
run, so the probability vector is judged by proper scoring rules against
baselines that know nothing about waves (uniform, the fair-game odds implied by
the level positions, and a closest-level base rate), with exact small-sample
tests per date.

Usage:
    python backtest_scenarios.py BTCUSD                 # score everything in the store
    python backtest_scenarios.py BTCUSD --horizon 120   # days to allow for resolution
    python backtest_scenarios.py BTCUSD --symmetry 1.5  # max near/far ratio for "fair"

    # the 14-date sweep of Aug 2026, from a fixed price snapshot:
    python backtest_scenarios.py BTCUSD --as-of-to 2026-01-31 --bars <dir>/BTCUSD_1d.parquet
    # repeat runs filed under an experiment folder (repeat --dir to pool them):
    python backtest_scenarios.py BTCUSD --dir _backtest_store/AB_blind --bars ...
    # make a snapshot once (fingerprint in <dir>/snapshot.json), then score from it:
    python backtest_scenarios.py BTCUSD --save-bars <dir> --end 2026-12-17
"""

import argparse
import hashlib
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

import pandas as pd
import yfinance as yf

from src.config import PROJECT_ROOT, resolve_symbol

BACKTEST_STORE = PROJECT_ROOT / "_backtest_store"

CONFIRMED, INVALIDATED, UNRESOLVED, AMBIGUOUS = (
    "CONFIRMED", "INVALIDATED", "UNRESOLVED", "AMBIGUOUS")


# ═══════════════════════════════════════════════════════════════
# LOAD
# ═══════════════════════════════════════════════════════════════

def load_runs(symbol: str, directory: str | Path | None = None,
              as_of_from: str | None = None, as_of_to: str | None = None) -> list[dict]:
    """Stored runs for one symbol, optionally from another folder or date range.

    `directory` reads e.g. _backtest_store/AB_blind (repeat runs filed under an
    experiment name, not a symbol). The as-of bounds are inclusive YYYY-MM-DD:
    the 14-date sweep of 27 Aug 2026 is `as_of_to="2026-01-31"`, which leaves
    out the later monthly runs and the imported live runs in the same folder.
    """
    d = Path(directory) if directory else BACKTEST_STORE / symbol.upper()
    if not d.exists():
        return []
    runs = []
    for f in sorted(d.glob("*.json")):
        try:
            o = json.loads(f.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        as_of = (o.get("_backtest_meta") or {}).get("as_of_date")
        if not (as_of and o.get("scenarios")):
            continue
        if (as_of_from and as_of < as_of_from) or (as_of_to and as_of > as_of_to):
            continue
        runs.append(o)
    return runs


def load_forward_bars(ticker: str, first_date: str, horizon_days: int) -> pd.DataFrame:
    """Daily bars from the earliest as-of date through the last horizon.

    Daily is the right granularity: a level touched intraday on an hourly bar
    is still touched on that day's high/low, and using one frame for every run
    keeps a single fetch rather than one per scenario.
    """
    start = datetime.strptime(first_date, "%Y-%m-%d") - timedelta(days=5)
    end = datetime.now() + timedelta(days=1)
    df = yf.download(ticker, start=start.strftime("%Y-%m-%d"),
                     end=end.strftime("%Y-%m-%d"), interval="1d", progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


# ═══════════════════════════════════════════════════════════════
# PRICE SNAPSHOT — score from one fixed copy of the bars
# ═══════════════════════════════════════════════════════════════
# A fresh download months later is not guaranteed to return the same bars
# (Yahoo revises history), so published numbers come from one saved copy. The
# copy is identified by a fingerprint: the sha256 of the bars written as a
# canonical CSV, in the same line format as the live-signal snapshot, so anyone
# can check they hold the same bars before comparing numbers. Only the
# fingerprint is meant for publication, not Yahoo's data itself.

_SNAPSHOT_COLS = ["Open", "High", "Low", "Close", "Volume"]


def bars_fingerprint(df: pd.DataFrame) -> str:
    """sha256 of the bars as canonical CSV (UTC ISO timestamp, 6 decimals).

    A tz-naive index is read as UTC, which is what Yahoo's daily crypto bars
    are: one bar per UTC calendar day, labelled with its 00:00.
    """
    idx = df.index if df.index.tz is not None else df.index.tz_localize("UTC")
    lines = ["timestamp_utc,open,high,low,close,volume"]
    for ts, (o, h, lo, c, v) in zip(idx.tz_convert("UTC"),
                                    df[_SNAPSHOT_COLS].itertuples(index=False)):
        lines.append(f"{ts.isoformat()},{o:.6f},{h:.6f},{lo:.6f},{c:.6f},{float(v):.0f}")
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def save_bars_snapshot(df: pd.DataFrame, out_dir: str, symbol: str, ticker: str,
                       start: str, end_exclusive: str) -> Path:
    """Write daily bars to <out_dir>/<symbol>_1d.parquet plus snapshot.json."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    bars = df[_SNAPSHOT_COLS].copy()
    if bars.index.tz is None:
        bars.index = bars.index.tz_localize("UTC")
    bars.index = bars.index.tz_convert("UTC")
    bars.index.name = "timestamp_utc"
    bars = bars[~bars.index.duplicated(keep="first")].sort_index()
    path = out / f"{symbol}_1d.parquet"
    bars.to_parquet(path)
    meta_path = out / "snapshot.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    meta.update({
        "source": "Yahoo Finance via yfinance",
        "yfinance_version": yf.__version__,
        "interval": "1d",
        "bar_convention": "one bar per UTC calendar day, labelled with its 00:00 UTC; "
                          "High/Low span the whole day",
        "start": start, "end_exclusive": end_exclusive,
        "downloaded_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    meta.setdefault("markets", {})[symbol] = {
        "ticker": ticker, "rows": int(len(bars)),
        "first_bar_utc": bars.index[0].isoformat(), "last_bar_utc": bars.index[-1].isoformat(),
        "sha256_canonical_csv": bars_fingerprint(bars), "file": path.name,
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return path


def load_bars_snapshot(path: str) -> pd.DataFrame:
    """Read saved bars; refuse them if they no longer match snapshot.json.

    Returns a tz-naive index (UTC days), the convention load_forward_bars and
    the scorer use.
    """
    p = Path(path)
    df = pd.read_parquet(p)
    meta_path = p.parent / "snapshot.json"
    if meta_path.exists():
        entries = [m for m in json.loads(meta_path.read_text()).get("markets", {}).values()
                   if m.get("file") == p.name]
        if entries and bars_fingerprint(df) != entries[0]["sha256_canonical_csv"]:
            raise SystemExit(f"{p} does not match the fingerprint in {meta_path}; "
                             f"the bars were changed after the snapshot was taken.")
    if df.index.tz is not None:
        df.index = df.index.tz_convert("UTC").tz_localize(None)
    return df


# ═══════════════════════════════════════════════════════════════
# THE RACE
# ═══════════════════════════════════════════════════════════════

def resolve_scenario(bars: pd.DataFrame, as_of: str, price: float,
                     confirmation: float, invalidation: float,
                     horizon_days: int) -> dict:
    """Walk daily bars forward and report which level price touched first.

    A level counts as touched when the day's high/low spans it, not when the
    close crosses it — a wave count is invalidated the moment price trades
    through the level, regardless of where the bar settles.

    Both levels inside one bar's range is AMBIGUOUS, not a win for either:
    daily bars cannot order two intraday touches, and silently picking one
    would bias exactly the volatile cases that matter most.
    """
    start = pd.Timestamp(as_of)
    window = bars[(bars.index > start) &
                  (bars.index <= start + pd.Timedelta(days=horizon_days))]
    if window.empty:
        return {"outcome": UNRESOLVED, "days": None, "resolved_on": None,
                "bars_available": 0}

    for ts, bar in window.iterrows():
        hi, lo = float(bar["High"]), float(bar["Low"])
        hit_c = lo <= confirmation <= hi
        hit_i = lo <= invalidation <= hi
        if hit_c and hit_i:
            outcome = AMBIGUOUS
        elif hit_c:
            outcome = CONFIRMED
        elif hit_i:
            outcome = INVALIDATED
        else:
            continue
        return {"outcome": outcome, "days": (ts - start).days,
                "resolved_on": ts.strftime("%Y-%m-%d"), "bars_available": len(window)}

    return {"outcome": UNRESOLVED, "days": None, "resolved_on": None,
            "bars_available": len(window)}


def distance_baseline(price: float, confirmation: float, invalidation: float) -> dict:
    """The null model: whichever level is nearer to spot gets hit first.

    Knows nothing about wave structure — pure geometry. Any claim that the
    counts have predictive value has to beat this, not a coin flip.
    """
    dc = abs(confirmation - price) / price * 100
    di = abs(invalidation - price) / price * 100
    near, far = min(dc, di), max(dc, di)
    return {
        "pct_to_confirmation": round(dc, 2),
        "pct_to_invalidation": round(di, 2),
        "predicts": CONFIRMED if dc < di else INVALIDATED,
        "asymmetry": round(far / near, 2) if near > 0.01 else 999.0,
    }


def mark_coupled(rows: list[dict], tol_pct: float = 1.0) -> list[dict]:
    """Flag scenarios within one run whose level pair is another's inverted.

    Scenarios are not independent observations. Measured on BTCUSD 2024-07-01,
    scenario A (55% BULLISH) confirmed at +5.7% and invalidated at -6.8%, while
    B (25% BEARISH) confirmed at -6.8% and invalidated at +5.7% — literally A's
    two levels in the opposite roles. One price move resolves both, in opposite
    directions, so they are ONE binary event scored twice. Counting both inflates
    n and distorts calibration, because a 55% and a 25% resolving oppositely is a
    single data point, not two agreeing ones.

    Each coupled group keeps one representative (`coupled_primary`) — the
    highest-probability member, i.e. the reading the run actually leads with.
    Matching is on both levels within tol_pct of each other, since the model
    restates the same price with small rounding differences.
    """
    def close(a, b):
        return abs(a - b) / max(abs(b), 1e-9) * 100 <= tol_pct

    def run_of(r):
        # Hand-built rows (and any pre-run_id caller) fall back to the date, which
        # reproduces the old group-by-date behaviour exactly for one-run-per-date
        # data.
        return r.get("run_id") or r["as_of"]

    for r in rows:
        r["coupled_with"], r["coupled_primary"] = [], True
    by_run: dict = {}
    for r in rows:
        # Group by RUN, not by date. Coupling is a within-run phenomenon — a
        # mirrored pair shares one level pair inverted. Grouping by date was
        # equivalent while every date had exactly one run, but silently starts
        # cross-coupling unrelated runs once same-day live runs are imported.
        by_run.setdefault((r["as_of"], run_of(r)), []).append(r)

    for group in by_run.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if close(a["confirmation"], b["invalidation"]) and \
                   close(a["invalidation"], b["confirmation"]):
                    a["coupled_with"].append(b["scenario_id"])
                    b["coupled_with"].append(a["scenario_id"])
        # within each coupled cluster only the top-probability member represents it.
        # Bare scenario_ids are safe here BECAUSE the group is now one run — ids
        # are unique within a run, and only collide across runs.
        seen: set = set()
        for a in sorted(group, key=lambda x: -(x["probability_pct"] or 0)):
            if not a["coupled_with"] or a["scenario_id"] in seen:
                continue
            seen.add(a["scenario_id"])
            for other in group:
                if other["scenario_id"] in a["coupled_with"]:
                    other["coupled_primary"] = False
                    seen.add(other["scenario_id"])
    return rows


def score_runs(runs: list[dict], bars: pd.DataFrame, horizon_days: int) -> list[dict]:
    rows = []
    for o in runs:
        as_of = o["_backtest_meta"]["as_of_date"]
        price = o.get("current_price")
        for s in o.get("scenarios", []):
            kl = s.get("key_levels") or {}
            c, i = kl.get("confirmation"), kl.get("invalidation")
            if not (isinstance(c, (int, float)) and isinstance(i, (int, float))
                    and isinstance(price, (int, float)) and price > 0):
                continue
            res = resolve_scenario(bars, as_of, price, float(c), float(i), horizon_days)
            base = distance_baseline(price, float(c), float(i))
            rows.append({
                "as_of": as_of,
                # Which run produced this. Reconstructed sweeps have one run per
                # date, but imported live runs can have several (2026-08-26 has
                # four), and every run restarts its scenario ids at "A".
                "run_id": (o.get("_backtest_meta") or {}).get("run_id") or o.get("run_id") or as_of,
                "source": (o.get("_backtest_meta") or {}).get("source", "reconstructed"),
                "scenario_id": s.get("scenario_id"),
                "probability_pct": s.get("probability_pct"),
                "direction_bias": s.get("direction_bias"),
                "degree": (s.get("wave_count") or {}).get("degree"),
                "stale": s.get("timeframes_since_refined"),
                "price": price, "confirmation": float(c), "invalidation": float(i),
                # Both levels on the same side of spot: the "race" has no
                # contest. Price moving that way crosses the nearer level first
                # and the further one second, so the outcome is fixed by
                # ordering rather than by whether the count was right. §1's
                # geometry problem in its extreme form -- these are NOT
                # malformed scenarios (a bearish count riding a corrective B
                # leg up legitimately confirms above spot), they are simply
                # unscoreable as a binary, so they are reported separately.
                "same_side": (float(c) - price) * (float(i) - price) > 0,
                **base, **res,
            })
    return mark_coupled(rows)


# ═══════════════════════════════════════════════════════════════
# REPORT
# ═══════════════════════════════════════════════════════════════

_NUM = None   # compiled lazily; see extract_target_price


def extract_target_price(text: str, spot: float) -> float | None:
    """Pull the projected price out of a free-text fibonacci_targets entry.

    The strings are heterogeneous — "W4 0.382 of W3: 73,367",
    "Minor C = Minor A from B-top 109,041: 109041 - 13684 = 95,357",
    "0.382: 51536" — but the projection is consistently the last number, and
    the working ("109041 - 13684") precedes it. So: take the first plausible
    number after the final '=' or ':', else the last plausible number anywhere.

    "Plausible" is judged against the run's own spot rather than a fixed
    threshold, so this works for BTC at 60k and SPX at 7k alike, and it filters
    out the Fibonacci ratios (0.382, 1.618) that appear in every string.
    Returns None rather than guessing when nothing qualifies.
    """
    import re
    global _NUM
    if _NUM is None:
        _NUM = re.compile(r"\d[\d,]*\.?\d*")

    def plausible(tok):
        try:
            v = float(tok.replace(",", ""))
        except ValueError:
            return None
        return v if 0.2 * spot <= v <= 5.0 * spot else None

    cut = max(text.rfind("="), text.rfind(":"))
    if cut != -1:
        for m in _NUM.finditer(text[cut + 1:]):
            v = plausible(m.group())
            if v is not None:
                return v
    found = [plausible(m.group()) for m in _NUM.finditer(text)]
    found = [v for v in found if v is not None]
    return found[-1] if found else None


def resolve_target(bars, as_of: str, target: float, invalidation: float,
                   horizon_days: int) -> dict:
    """Race a projected target against the count's own invalidation.

    This is what an Elliott count actually asserts — price reaches the
    projection before the structure breaks — as opposed to the
    confirmation/invalidation race, which mostly measures where the model chose
    to put two levels.
    """
    start = pd.Timestamp(as_of)
    window = bars[(bars.index > start) &
                  (bars.index <= start + pd.Timedelta(days=horizon_days))]
    if window.empty:
        return {"outcome": UNRESOLVED, "days": None}
    for ts, bar in window.iterrows():
        hi, lo = float(bar["High"]), float(bar["Low"])
        hit_t = lo <= target <= hi
        hit_i = lo <= invalidation <= hi
        if hit_t and hit_i:
            return {"outcome": AMBIGUOUS, "days": (ts - start).days}
        if hit_t:
            return {"outcome": "TARGET_HIT", "days": (ts - start).days}
        if hit_i:
            return {"outcome": INVALIDATED, "days": (ts - start).days}
    return {"outcome": UNRESOLVED, "days": None}


def random_walk_odds(spot: float, target: float, invalidation: float) -> float:
    """P(target reached before invalidation) for a driftless random walk.

    Gambler's ruin: with the two barriers at distances a and b from the start,
    the probability of touching the a-side first is b/(a+b). This is the
    principled null for a target race — it is exactly what "no predictive
    content, just two levels at these distances" implies, and it needs no
    fitting. A count with real information should beat it.
    """
    a = abs(target - spot)
    b = abs(invalidation - spot)
    if a + b == 0:
        return 0.5
    if (target > spot) == (invalidation > spot):
        return float("nan")   # both barriers same side: not a two-sided race
    return b / (a + b)


def _pct(n, d):
    return f"{n / d * 100:.0f}%" if d else "—"


def report(rows: list[dict], symmetry: float):
    if not rows:
        print("No scorable scenarios (need key_levels.confirmation + .invalidation).")
        return

    resolved = [r for r in rows if r["outcome"] in (CONFIRMED, INVALIDATED)]
    independent = [r for r in resolved if r["coupled_primary"]]
    n_coupled = len(resolved) - len(independent)
    n_same_side = sum(1 for r in rows if r.get("same_side"))
    n_runs = len({r.get("run_id") for r in rows})
    n_days = len({r["as_of"] for r in rows})
    n_live = len({r.get("run_id") for r in rows if r.get("source") == "live"})
    print(f"\n{'═' * 96}")
    print(f"  SCENARIO OUTCOMES — {len(rows)} scenario(s) from {n_runs} run(s) "
          f"across {n_days} as-of date(s)")
    if n_live:
        print(f"  {n_live} run(s) imported from live analysis (import_live_runs.py)")
    print(f"{'═' * 96}")
    if n_runs > n_days:
        # Repeat runs on one date share their input data AND their forward
        # window: re-running does not produce a second observation, it produces
        # a second draw of the same one. Independence is bounded by DAYS, and
        # more tightly by non-overlapping forward windows — see §6 of
        # docs/backtest_findings.md. Print it so n never looks larger than it is.
        print(f"  ⚠ {n_runs} runs on {n_days} date(s): {n_runs - n_days} are repeats of a "
              f"date already covered.")
        print(f"    Repeats are an ENSEMBLE of one observation, not extra samples — every "
              f"n below is inflated.")
    counts = {}
    for r in rows:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    print("  " + "   ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    if n_same_side:
        ss_res = [r for r in resolved if r.get("same_side")]
        print(f"  ⚠ {n_same_side} scenario(s) put BOTH levels on the same side of spot "
              f"({_pct(n_same_side, len(rows))}) — no race to win: the nearer level is "
              f"reached first by construction, whichever way the count was going.")
        if ss_res:
            hit = sum(1 for r in ss_res if r["outcome"] == r["predicts"])
            print(f"    {len(ss_res)} of them resolved, {hit} in the nearer level's "
                  f"favour. Dropped from the symmetric-races subset below.")
    if not resolved:
        print("\n  Nothing resolved inside the horizon — widen --horizon or wait for more data.")
        return

    print(f"\n{'as_of':11} {'id':4} {'prob':>5} {'bias':8} {'→conf':>6} {'→inv':>6} "
          f"{'asym':>5} {'baseline':11} {'outcome':11} {'days':>4}")
    print("  " + "─" * 92)
    for r in sorted(rows, key=lambda x: (x["as_of"], -(x["probability_pct"] or 0))):
        mark = "" if r["outcome"] in (UNRESOLVED, AMBIGUOUS) else (
            "✓" if r["outcome"] == r["predicts"] else "✗")
        print(f"{r['as_of']:11} {str(r['scenario_id']):4} {str(r['probability_pct']):>4}% "
              f"{str(r['direction_bias'] or ''):8} {r['pct_to_confirmation']:>5.1f}% "
              f"{r['pct_to_invalidation']:>5.1f}% {r['asymmetry']:>5.1f} "
              f"{r['predicts']:11} {r['outcome']:11} {str(r['days'] or '—'):>4} {mark}")

    # ── 0. the decision-relevant question ──
    # probability_pct is the model's confidence that THIS WAVE COUNT is correct,
    # not that confirmation gets tagged before invalidation. Everything below
    # scores it against the level race, which is a proxy — defensible, because a
    # count that is right should see its confirmation first, but not identical,
    # and it penalises a 5% count for having a nearby level. The lead scenario
    # is the one case where the proxy and the claim line up: the run commits to
    # it as the primary read, so "did the primary read play out" is both a fair
    # test and the number anyone actually acts on.
    leads = {}
    for r in rows:
        cur = leads.get(r["as_of"])
        if cur is None or (r["probability_pct"] or 0) > (cur["probability_pct"] or 0):
            leads[r["as_of"]] = r
    lead_res = [r for r in leads.values() if r["outcome"] in (CONFIRMED, INVALIDATED)]
    if lead_res:
        won = sum(1 for r in lead_res if r["outcome"] == CONFIRMED)
        base_won = sum(1 for r in lead_res if r["predicts"] == CONFIRMED)
        mean_p = sum((r["probability_pct"] or 0) for r in lead_res) / len(lead_res)
        print(f"\n{'─' * 96}\n  LEAD SCENARIO — when the run commits to a primary count, "
              f"does it play out?\n")
        print(f"  confirmed        {won}/{len(lead_res)}  ({_pct(won, len(lead_res))})")
        print(f"  mean stated      {mean_p:.0f}%   → {'over' if mean_p > won / len(lead_res) * 100 else 'under'}"
              f"confident by {abs(mean_p - won / len(lead_res) * 100):.0f} pts")
        print(f"  geometry alone   would have called {base_won}/{len(lead_res)} of these "
              f"confirmations")
        for r in sorted(lead_res, key=lambda x: x["as_of"]):
            mark = "✓" if r["outcome"] == CONFIRMED else "✗"
            print(f"    {r['as_of']}  {r['scenario_id']} {r['probability_pct']:>3}% "
                  f"{str(r['direction_bias'] or ''):8} → {r['outcome']:11} "
                  f"in {r['days']:>3}d  {mark}")

    # ── 1. calibration ──
    print(f"\n{'─' * 96}\n  CALIBRATION — does a stated probability mean anything?\n")
    if n_coupled:
        print(f"  Using {len(independent)} INDEPENDENT event(s); {n_coupled} coupled "
              f"scenario(s) excluded.\n  (A scenario whose two levels are another's "
              f"inverted is the same binary event —\n   scoring both would count one "
              f"price move twice.)\n")
    resolved = independent or resolved
    buckets = [(0, 20), (20, 40), (40, 60), (60, 80), (80, 101)]
    print(f"  {'stated':12} {'n':>4} {'confirmed':>10} {'realised':>9}   deviation")
    for lo, hi in buckets:
        b = [r for r in resolved if lo <= (r["probability_pct"] or 0) < hi]
        if not b:
            continue
        conf = sum(1 for r in b if r["outcome"] == CONFIRMED)
        realised = conf / len(b) * 100
        mid = (lo + hi) / 2
        print(f"  {f'{lo}-{hi}%':12} {len(b):>4} {conf:>10} {realised:>8.0f}%   "
              f"{realised - mid:+.0f} pts vs bucket midpoint")

    # ── 2. Brier scores against two reference forecasters ──
    # Scored probabilistically, NOT as accuracy. An accuracy rule like
    # ">=50% means the model expects confirmation" turns every 5% minority
    # scenario into a confident bet AGAINST itself, which is not what a 5%
    # forecast says and scores the model for a claim it never made.
    # Brier = mean((p - outcome)^2), lower is better, and it rewards a forecast
    # for being uncertain when it should be.
    print(f"\n{'─' * 96}\n  BRIER SCORES — probabilistic, lower is better\n")

    def brier(pairs):
        return sum((p - o) ** 2 for p, o in pairs) / len(pairs) if pairs else None

    obs = [(1.0 if r["outcome"] == CONFIRMED else 0.0) for r in resolved]
    model_p = [(r["probability_pct"] or 0) / 100 for r in resolved]
    # geometry as a PROBABILITY: the nearer level is likelier to be reached
    # first, in proportion to the distance split.
    geo_p = [r["pct_to_invalidation"] / max(r["pct_to_confirmation"] + r["pct_to_invalidation"], 1e-9)
             for r in resolved]
    base_rate = sum(obs) / len(obs)
    clim_p = [base_rate] * len(obs)

    b_model = brier(list(zip(model_p, obs)))
    b_geo = brier(list(zip(geo_p, obs)))
    b_clim = brier(list(zip(clim_p, obs)))
    print(f"  model (stated probability)      {b_model:.3f}")
    print(f"  geometry (distance split)       {b_geo:.3f}")
    print(f"  climatology (always {base_rate * 100:.0f}%)        {b_clim:.3f}")
    for name, ref in (("geometry", b_geo), ("climatology", b_clim)):
        if ref and ref > 0:
            skill = 1 - b_model / ref
            verdict = "BETTER than" if skill > 0 else "WORSE than"
            print(f"  skill vs {name:12}          {skill:+.3f}   ({verdict} the reference)")
    print(f"\n  n={len(resolved)} independent event(s), base rate "
          f"{base_rate * 100:.0f}% confirmed.")
    if len(resolved) < 30:
        print(f"  ⚠ n={len(resolved)} is far below what any of these numbers need. "
              f"Directional only.")

    # NOTE: a "coherence" check used to live here, asserting that mirrored
    # scenarios' probabilities should sum to 100 because they share one level
    # pair inverted. That was wrong. A and B are two of FOUR options, not two of
    # two — A=55% + B=25% is perfectly coherent when C+D=20% covers the rest,
    # and the probabilities do sum to exactly 100 in every run measured. The
    # real mismatch is that probability_pct answers "which count is correct"
    # while these sections score the level race; see the lead-scenario note.

    # ── 3. symmetric subset ──
    # asymmetry is a pure distance RATIO, so a same-side pair can sit well under
    # the threshold (spot 100, confirm 90, invalidate 80 is only 2x) and slip in
    # here. It is never a fair race whatever the ratio says: price cannot reach
    # the far level without crossing the near one first. This subset exists to
    # isolate analysis from geometry, so drop them explicitly.
    fair = [r for r in resolved
            if r["asymmetry"] <= symmetry and not r.get("same_side")]
    n_ss_dropped = sum(1 for r in resolved
                       if r["asymmetry"] <= symmetry and r.get("same_side"))
    print(f"\n{'─' * 96}\n  SYMMETRIC RACES ONLY (asymmetry <= {symmetry}x, "
          f"opposite sides of spot) — {len(fair)}/{len(resolved)} scenario(s)")
    if n_ss_dropped:
        print(f"  ({n_ss_dropped} passed the ratio test but had both levels on one "
              f"side — not a race, dropped)")
    print()
    if not fair:
        print("  None. Every race so far is lopsided, so nothing here isolates analysis\n"
              "  from geometry. More as-of dates would help.")
    else:
        fb = sum(1 for r in fair if r["outcome"] == r["predicts"])
        fm = sum(1 for r in fair
                 if (r["outcome"] == CONFIRMED) == ((r["probability_pct"] or 0) >= 50))
        print(f"  baseline {fb}/{len(fair)} ({_pct(fb, len(fair))})    "
              f"model {fm}/{len(fair)} ({_pct(fm, len(fair))})")
        if len(fair) < 20:
            print(f"  ⚠ n={len(fair)} is too small to conclude anything. Treat as directional only.")

    med = sorted(r["days"] for r in resolved if r["days"] is not None)
    if med:
        print(f"\n  Median days to resolution: {med[len(med) // 2]}  "
              f"(range {med[0]}–{med[-1]})")


def score_targets(runs: list[dict], bars: pd.DataFrame, horizon_days: int) -> list[dict]:
    """Race every projected target against its own scenario's invalidation."""
    out = []
    for o in runs:
        as_of = o["_backtest_meta"]["as_of_date"]
        spot = o.get("current_price")
        if not isinstance(spot, (int, float)) or spot <= 0:
            continue
        for sc in o.get("scenarios", []):
            wc = sc.get("wave_count") or {}
            inval = (sc.get("key_levels") or {}).get("invalidation")
            if not isinstance(inval, (int, float)):
                continue
            raw = list(wc.get("fibonacci_targets") or [])
            structured = [t.get("price") for t in
                          ((wc.get("wave_continuation") or {}).get("targets") or [])
                          if isinstance(t.get("price"), (int, float))]
            targets = [(t, extract_target_price(t, spot)) for t in raw]
            targets += [(f"wave_continuation {p:,.0f}", p) for p in structured]
            for label, tgt in targets:
                if tgt is None:
                    continue
                odds = random_walk_odds(spot, float(tgt), float(inval))
                if odds != odds:          # NaN: both barriers the same side
                    continue
                res = resolve_target(bars, as_of, float(tgt), float(inval), horizon_days)
                out.append({
                    "as_of": as_of, "scenario_id": sc.get("scenario_id"),
                    "probability_pct": sc.get("probability_pct"),
                    "target": float(tgt), "invalidation": float(inval), "spot": spot,
                    "pct_to_target": round(abs(tgt - spot) / spot * 100, 2),
                    "rw_odds": round(odds, 4), "label": label[:70], **res,
                })
    return out


def report_targets(trows: list[dict]):
    print(f"\n{'═' * 96}")
    print(f"  TARGET RACES — did price reach the projection before the count broke?")
    print(f"{'═' * 96}")
    if not trows:
        print("  No scorable targets.")
        return
    counts = {}
    for r in trows:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    print("  " + "   ".join(f"{k}: {v}" for k, v in sorted(counts.items())))

    done = [r for r in trows if r["outcome"] in ("TARGET_HIT", INVALIDATED)]
    if not done:
        print("\n  Nothing resolved inside the horizon.")
        return
    def z_score(grp):
        """How many SDs the hit count sits from the random-walk expectation.

        Each race is an independent Bernoulli with its own p (the gambler's-ruin
        odds), so the expected count is sum(p) and the variance is sum(p(1-p)).
        Quoted because an 'edge' of a few points on this sample size is noise,
        and a bucketed table invites reading one lucky cell as a finding.
        """
        h = sum(1 for r in grp if r["outcome"] == "TARGET_HIT")
        e = sum(r["rw_odds"] for r in grp)
        var = sum(r["rw_odds"] * (1 - r["rw_odds"]) for r in grp)
        return (h - e) / (var ** 0.5) if var > 0 else 0.0

    hits = sum(1 for r in done if r["outcome"] == "TARGET_HIT")
    expected = sum(r["rw_odds"] for r in done)
    print(f"\n  targets reached first     {hits}/{len(done)}  ({_pct(hits, len(done))})")
    print(f"  driftless random walk     {expected:.1f}/{len(done)}  "
          f"({expected / len(done) * 100:.0f}%)   ← gambler's ruin on the same two barriers")
    z = z_score(done)
    print(f"  edge                      {(hits - expected) / len(done) * 100:+.1f} "
          f"percentage points   (z = {z:+.2f}"
          f"{', not significant' if abs(z) < 2 else ''})")
    print(f"\n  The null is exact, not fitted: for a driftless walk the chance of touching a\n"
          f"  barrier at distance a before one at distance b is b/(a+b). A count carrying real\n"
          f"  information should beat it; matching it means the projection added nothing the\n"
          f"  two distances did not already imply.")

    print(f"\n  By the count's own confidence:")
    print(f"  {'stated':12} {'n':>4} {'reached':>8} {'actual':>8} {'rand-walk':>10} {'edge':>7} {'z':>6}")
    for lo, hi in [(0, 20), (20, 40), (40, 60), (60, 101)]:
        b = [r for r in done if lo <= (r["probability_pct"] or 0) < hi]
        if not b:
            continue
        h = sum(1 for r in b if r["outcome"] == "TARGET_HIT")
        e = sum(r["rw_odds"] for r in b)
        print(f"  {f'{lo}-{hi}%':12} {len(b):>4} {h:>8} {h / len(b) * 100:>7.0f}% "
              f"{e / len(b) * 100:>9.0f}% {(h - e) / len(b) * 100:>+6.1f} {z_score(b):>+6.2f}")

    near = [r for r in done if r["pct_to_target"] <= 10]
    far = [r for r in done if r["pct_to_target"] > 10]
    print(f"\n  By projection distance:")
    for name, grp in (("<=10% away", near), ("> 10% away", far)):
        if not grp:
            continue
        h = sum(1 for r in grp if r["outcome"] == "TARGET_HIT")
        e = sum(r["rw_odds"] for r in grp)
        print(f"  {name:12} {len(grp):>4} {h:>8} {h / len(grp) * 100:>7.0f}% "
              f"{e / len(grp) * 100:>9.0f}% {(h - e) / len(grp) * 100:>+6.1f} {z_score(grp):>+6.2f}")
    if len(done) < 30:
        print(f"\n  ⚠ n={len(done)} — directional only.")


# ═══════════════════════════════════════════════════════════════
# EXCLUSIVE SCORING — the alternatives race each other, one wins
# ═══════════════════════════════════════════════════════════════
#
# The scoring above races every count against ITS OWN two levels. That is not
# what probability_pct claims: it is the model's probability that a count is
# THE right one, and a run's 2-4 alternatives exclude each other and add up to
# 100%. Raced one by one, several alternatives "win" at once (28 of the 36
# independent counts in the 14-date sweep confirmed first), so the legacy Brier
# score compares a vector that sums to 100% with outcomes that sum to two or
# three per run. No coherent forecaster can score well on that: even one that
# knew every outcome in advance loses to a constant (legacy_oracle_brier).
#
# Here the counts of one run race EACH OTHER:
#   - walk forward bar by bar from the as-of date;
#   - a count drops out when its invalidation trades before its confirmation;
#   - the first count to reach its confirmation level while still in the race
#     wins: the count the market confirmed first.
# One count wins. Two counts sharing the winning confirmation price, or a daily
# bar that touched levels on both sides and cannot say which came first, split
# the point between the counts that could have won. No winner within the
# horizon: the date is listed, not scored.
#
# With one winner per run the probability vector is judged as a whole by proper
# scoring rules: the multi-class Brier score (squared errors summed over the
# counts; 0 is perfect, 2 the worst) and the log score (minus the natural log
# of the probability the winner was given). Both are best in expectation when
# the forecaster states what it really believes, so shading cannot game them.
#
# Baselines that know nothing about waves:
#   uniform           every count equally likely;
#   fair game         the odds the level positions alone imply when price moves
#                     like a fair game (a martingale), from gambler's ruin;
#                     exact, nothing fitted;
#   closest level     on the OTHER dates, how often the count whose
#                     confirmation sat closest to price won; today's closest
#                     count gets that share, the rest split the remainder.
#
# Robustness: SHARED_CREDIT splits the point evenly between every count that
# won its own race. That is the legacy outcome made to add up to one; it does
# not favour the count with the nearer confirmation the way "first" does.

FIRST_CONFIRMED, SHARED_CREDIT = "first_confirmed", "shared_credit"
VERDICT, TIE, NO_VERDICT, PENDING, UNSCOREABLE = (
    "VERDICT", "TIE", "NO_VERDICT", "PENDING", "UNSCOREABLE")
# A stated 0% is read as "under 0.5%", the least a whole percentage can say, so
# one confident miss costs ln(200) = 5.3 rather than infinity.
LOG_FLOOR = 0.005


def run_counts(run: dict) -> list[dict] | None:
    """The run's alternatives as [{id, p, conf, inval, ...}], or None.

    p is renormalised to add up to 1 (the stored numbers add up to 100, give
    or take a rounding point); p_stated keeps the original. The run is
    unscoreable as a whole when any count lacks two numeric levels or gives
    the same price for both: the race needs every alternative on the board.
    """
    out = []
    for s in run.get("scenarios", []):
        kl = s.get("key_levels") or {}
        c, i, p = kl.get("confirmation"), kl.get("invalidation"), s.get("probability_pct")
        if not all(isinstance(x, (int, float)) and math.isfinite(x) for x in (c, i, p)) \
                or c == i or p < 0:
            return None
        out.append({"id": s.get("scenario_id"), "p_stated": float(p), "conf": float(c),
                    "inval": float(i), "bias": s.get("direction_bias")})
    total = sum(x["p_stated"] for x in out)
    if len(out) < 2 or total <= 0:
        return None
    for x in out:
        x["p"] = x["p_stated"] / total
    return out


def _interleavings(a: list, b: list):
    """Every merge of a and b that keeps each list's own order."""
    if not a or not b:
        yield tuple(a) + tuple(b)
        return
    for rest in _interleavings(a[1:], b):
        yield (a[0],) + rest
    for rest in _interleavings(a, b[1:]):
        yield (b[0],) + rest


def first_touch_orders(bars: pd.DataFrame, as_of: str, spot: float, levels,
                       horizon_days: int) -> tuple[list[tuple], dict, bool]:
    """Every order in which `levels` may have been first touched after as_of.

    Each bar's path starts where the previous bar closed (at spot for the
    first bar), so a bar reaches its high and low and everything between them
    and that start: a level inside a gap between two bars was still crossed.
    From the start a continuous path meets the levels above in rising order
    and those below in falling order, but a daily bar cannot tell how the two
    sides interleave, so every interleaving is kept. A level exactly at spot
    is touched first.

    Returns (orders, day_of, complete): the possible orders as tuples of
    levels, the day (days after as_of) each touched level was first reached,
    and whether the bars cover the whole horizon.
    """
    start = pd.Timestamp(as_of)
    end = start + pd.Timedelta(days=horizon_days)
    window = bars[(bars.index > start) & (bars.index <= end)]
    complete = len(bars) > 0 and bars.index[-1] >= end
    left = sorted(set(levels))
    day_of: dict = {}
    segments: list[list[tuple]] = []
    if spot in left and len(window):
        day_of[spot] = (window.index[0] - start).days
        segments.append([(spot,)])
        left.remove(spot)
    prev = spot
    for ts, bar in window.iterrows():
        if not left:
            break
        lo, hi = min(float(bar["Low"]), prev), max(float(bar["High"]), prev)
        up = [lv for lv in left if prev < lv <= hi]                  # rising
        down = [lv for lv in reversed(left) if lo <= lv < prev]      # falling
        if up or down:
            for lv in up + down:
                day_of[lv] = (ts - start).days
            segments.append(list(_interleavings(up, down)))
            left = [lv for lv in left if lv not in day_of]
        prev = float(bar["Close"])
    orders: list[tuple] = [()]
    for seg in segments:
        orders = [o + s for o in orders for s in seg]
    return orders, day_of, complete


def first_confirmed(order, counts: list[dict]) -> dict:
    """Shares of the point when the first count confirmed while still in wins.

    A count is out once its invalidation trades before its confirmation. The
    first touch that confirms a count still in decides; counts sharing that
    confirmation price split the point. {} when no count is confirmed.
    """
    out = [False] * len(counts)
    for level in order:
        won = [k for k, c in enumerate(counts) if not out[k] and c["conf"] == level]
        if won:
            return {k: 1 / len(won) for k in won}
        for k, c in enumerate(counts):
            if c["inval"] == level:
                out[k] = True
    return {}


def shared_credit(order, counts: list[dict]) -> dict:
    """Shares of the point split evenly among every count that won its own race."""
    pos = {level: n for n, level in enumerate(order)}
    won = [k for k, c in enumerate(counts)
           if c["conf"] in pos and (c["inval"] not in pos or pos[c["conf"]] < pos[c["inval"]])]
    return {k: 1 / len(won) for k in won} if won else {}


RULES = {FIRST_CONFIRMED: first_confirmed, SHARED_CREDIT: shared_credit}


def exclusive_outcome(bars: pd.DataFrame, as_of: str, spot: float, counts: list[dict],
                      horizon_days: int, rule: str = FIRST_CONFIRMED) -> dict:
    """Which of one run's counts won, on the real bars.

    When the bars allow orders of touches that lead to different results, each
    distinct result gets equal weight and the status is TIE. Without a winner
    the status is NO_VERDICT once the whole horizon has passed and PENDING
    before; a shared-credit result also waits while a race is still open.
    """
    fn = RULES[rule]
    levels = {c["conf"] for c in counts} | {c["inval"] for c in counts}
    orders, day_of, complete = first_touch_orders(bars, as_of, spot, levels, horizon_days)
    results: list[dict] = []
    for o in orders:
        r = fn(o, counts)
        if r not in results:
            results.append(r)
    verdicts = [r for r in results if r]
    open_race = any(c["conf"] not in day_of and c["inval"] not in day_of for c in counts)
    if not verdicts or (rule == SHARED_CREDIT and open_race and not complete):
        return {"status": NO_VERDICT if complete else PENDING, "shares": {}, "day": None}
    shares: dict = {}
    for r in verdicts:
        for k, v in r.items():
            shares[k] = shares.get(k, 0.0) + v / len(verdicts)
    # TIE: the point is split because the bars cannot order the touches, or (first
    # confirmed) because two counts share the winning price. Shared credit splits
    # by design, so only the first reason applies to it.
    one = len(results) == 1 and (rule == SHARED_CREDIT or len(verdicts[0]) == 1)
    status = VERDICT if one else TIE
    return {"status": status, "shares": shares,
            "day": min(day_of[counts[k]["conf"]] for k in shares)}


def fair_game_orders(spot: float, levels, space: str = "price") -> list[tuple[float, tuple]]:
    """Every order in which a fair-game price path reaches `levels`, with its chance.

    Between the nearest untouched level below (d) and above (u), a continuous
    fair-game (martingale) price at x reaches u first with probability
    (x - d) / (u - d): gambler's ruin, the same null the target races use. It
    holds for ANY continuous martingale, so nothing is fitted. Chaining it from
    spot gives every order. With no level left below, the floor is zero
    (prices cannot go negative): u is reached with probability x / u, and
    otherwise nothing more is ever touched. With no level left above, the next
    level below is reached for sure.

    space="log" runs the same on log prices (a driftless walk in percentage
    terms, no floor), as a sensitivity check.
    """
    lv = sorted(set(levels))
    up = [x for x in lv if x > spot]
    down = [x for x in reversed(lv) if x < spot]
    f = math.log if space == "log" else (lambda v: v)
    out: list[tuple[float, tuple]] = []

    def walk(i, j, x, prob, seq):
        nu = up[i] if i < len(up) else None
        nd = down[j] if j < len(down) else None
        if nu is None and nd is None:
            out.append((prob, seq))
            return
        if nu is None:
            p_up = 0.0
        elif nd is None:
            p_up = 1.0 if space == "log" else x / nu
        else:
            p_up = (f(x) - f(nd)) / (f(nu) - f(nd))
        if p_up > 0:
            walk(i + 1, j, nu, prob * p_up, seq + (nu,))
        if p_up < 1:
            if nd is None:
                out.append((prob * (1 - p_up), seq))    # sank towards zero
            else:
                walk(i, j + 1, nd, prob * (1 - p_up), seq + (nd,))

    walk(0, 0, spot, 1.0, (spot,) if spot in lv else ())
    return out


def fair_game_probs(spot: float, counts: list[dict], rule: str = FIRST_CONFIRMED,
                    space: str = "price") -> list[float]:
    """Each count's chance of winning when only the level positions are known.

    Conditional on there being a winner, as the scored dates all have one.
    """
    fn = RULES[rule]
    levels = {c["conf"] for c in counts} | {c["inval"] for c in counts}
    acc, total = [0.0] * len(counts), 0.0
    for prob, seq in fair_game_orders(spot, levels, space):
        r = fn(seq, counts)
        if r:
            total += prob
            for k, v in r.items():
                acc[k] += prob * v
    if total <= 0:
        return [1 / len(counts)] * len(counts)
    return [a / total for a in acc]


def brier_multi(p: list[float], o: list[float]) -> float:
    """Multi-class Brier score: sum over the counts of (forecast - outcome)^2."""
    return sum((pk - ok) ** 2 for pk, ok in zip(p, o))


def log_score(p: list[float], o: list[float]) -> float:
    """-ln of the probability given to the winner (shares weight a split point)."""
    return -sum(ok * math.log(max(pk, LOG_FLOOR)) for pk, ok in zip(p, o) if ok > 0)


def _closest(counts: list[dict], spot: float) -> list[int]:
    """Indices of the count(s) whose confirmation level is nearest to spot."""
    d = [abs(c["conf"] - spot) for c in counts]
    return [k for k, x in enumerate(d) if x == min(d)]


def closest_level_base_rate(rows: list[dict]) -> None:
    """Fill row["clim"]: a base rate fitted on the OTHER dates only.

    f = (wins of the closest-confirmation count in the runs on other dates + 1)
    / (those runs + 2); the +1/+2 makes it 50% with no history. Today's
    closest count gets f, the others split 1 - f. Leaving out the whole date,
    not just the run, keeps repeat runs on one date from informing each other.
    """
    scored = [r for r in rows if r.get("outcome")]
    for r in scored:
        others = [x for x in scored if x["as_of"] != r["as_of"]]
        wins = sum(sum(x["outcome"][k] for k in x["closest"]) for x in others)
        f = (wins + 1) / (len(others) + 2)
        k_all, near = len(r["p"]), r["closest"]
        if len(near) == k_all:
            r["clim"] = [1 / k_all] * k_all
        else:
            r["clim"] = [f / len(near) if k in near else (1 - f) / (k_all - len(near))
                         for k in range(k_all)]


def score_exclusive(runs: list[dict], bars: pd.DataFrame, horizon_days: int,
                    rule: str = FIRST_CONFIRMED) -> list[dict]:
    """One row per run: the counts, every forecaster's numbers and the result."""
    rows = []
    for o in runs:
        meta = o.get("_backtest_meta") or {}
        as_of, spot = meta["as_of_date"], o.get("current_price")
        row = {"as_of": as_of, "rule": rule,
               "run_id": meta.get("run_id") or o.get("run_id") or as_of,
               "arm": meta.get("arm"), "source": meta.get("source", "reconstructed")}
        counts = run_counts(o)
        if not counts or not isinstance(spot, (int, float)) or spot <= 0:
            rows.append({**row, "status": UNSCOREABLE, "outcome": None})
            continue
        spot = float(spot)
        res = exclusive_outcome(bars, as_of, spot, counts, horizon_days, rule)
        k_all = len(counts)
        fair = fair_game_probs(spot, counts, rule)
        # Where the levels sit can rule a count out of this race altogether: when a
        # nearer pair of levels brackets spot, price must confirm one of that pair
        # before it can reach a count further out (often the degree alternative
        # the prompt requires). The fair game gives such a count exactly zero; the
        # model's own numbers, read for THIS question, are rescaled to the rest.
        can_win = [k for k in range(k_all) if fair[k] > 0]
        mass = sum(counts[k]["p"] for k in can_win)
        p_win = [(counts[k]["p"] / mass if mass > 0 else 1 / len(can_win)) if k in can_win
                 else 0.0 for k in range(k_all)]
        rows.append({
            **row, "status": res["status"], "day": res["day"], "spot": spot,
            "ids": [c["id"] for c in counts], "bias": [c["bias"] for c in counts],
            "conf": [c["conf"] for c in counts], "inval": [c["inval"] for c in counts],
            "p_stated": [c["p_stated"] for c in counts],
            "p": [c["p"] for c in counts],
            "p_win": p_win, "mass_cannot_win": 1 - mass,
            # the main count: highest probability, the first listed on a tie
            "lead": max(range(k_all), key=lambda k: (counts[k]["p"], -k)),
            "closest": _closest(counts, spot),
            "fair": fair,
            "fair_log": fair_game_probs(spot, counts, rule, space="log"),
            "uniform": [1 / k_all] * k_all,
            "outcome": [res["shares"].get(k, 0.0) for k in range(k_all)] if res["shares"] else None,
        })
    closest_level_base_rate(rows)
    return rows


# ── small exact statistics (no scipy: the repo does not depend on it) ──

def poisson_binomial(ps: list[float]) -> list[float]:
    """P(exactly k successes) for independent trials with chances ps."""
    pmf = [1.0]
    for p in ps:
        nxt = [0.0] * (len(pmf) + 1)
        for k, v in enumerate(pmf):
            nxt[k] += v * (1 - p)
            nxt[k + 1] += v * p
        pmf = nxt
    return pmf


def two_sided_p(pmf: list[float], k: int) -> float:
    """Exact two-sided p: total chance of every count no likelier than k."""
    return min(1.0, sum(v for v in pmf if v <= pmf[k] * (1 + 1e-9)))


def sign_flip_p(diffs: list[float]) -> float:
    """One-sided p that a total score difference this negative arises by chance.

    Paired randomisation test: if the model and the baseline were equally
    good, each date's difference would be as likely to carry the other sign,
    so all 2^n sign patterns are equally likely. p is the share of patterns
    whose total is at or below the observed one. Exact up to 16 dates (65,536
    patterns); beyond that 200,000 random patterns with a fixed seed.
    """
    import numpy as np       # always present: pandas depends on it
    if not diffs:
        return 1.0
    d = np.abs(np.asarray(diffs, dtype=float))
    obs = float(np.sum(diffs)) + 1e-12      # ties count against the model
    n = len(d)
    if n <= 16:
        patterns = np.arange(2 ** n)[:, None]
        signs = 1 - 2 * ((patterns >> np.arange(n)) & 1)      # every +/- pattern once
        return float(np.mean(signs @ d <= obs))
    totals = np.random.default_rng(0).choice((-1.0, 1.0), size=(200_000, n)) @ d
    return float((np.sum(totals <= obs) + 1) / (200_000 + 1))


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


MODELS = (("model, as stated", "p"), ("model, can-win only", "p_win"))
BASELINES = (("fair game", "fair"), ("closest level", "clim"), ("uniform", "uniform"))
FORECASTERS = MODELS + BASELINES


def _paired(scored: list[dict], a: list[float], b: list[float]) -> dict:
    """Compare two forecasters' per-run scores, one number per DATE.

    Repeat runs on one date share one outcome, so their differences are
    averaged before testing; n is the number of dates, never inflated.
    """
    by_date: dict = {}
    for r, x, y in zip(scored, a, b):
        by_date.setdefault(r["as_of"], []).append(x - y)
    d = [sum(v) / len(v) for v in by_date.values()]
    better = sum(1 for x in d if x < -1e-12)
    worse = sum(1 for x in d if x > 1e-12)
    pmf = poisson_binomial([0.5] * (better + worse))
    return {"mean_diff": _mean(d), "dates": len(d), "dates_better": better,
            "dates_worse": worse, "p_sign_test": sum(pmf[better:]),
            "p_better": sign_flip_p(d), "p_worse": sign_flip_p([-x for x in d])}


def summarize_exclusive(rows: list[dict]) -> dict:
    """The numbers report_exclusive prints, as data (also written by --exclusive-json)."""
    scored = [r for r in rows if r.get("outcome")]
    summary: dict = {
        "runs": len(rows), "dates": len({r["as_of"] for r in rows}),
        "scored_runs": len(scored), "scored_dates": len({r["as_of"] for r in scored}),
        "status": {s: sum(1 for r in rows if r["status"] == s)
                   for s in (VERDICT, TIE, NO_VERDICT, PENDING, UNSCOREABLE)},
    }
    if not scored:
        return summary
    scores = {name: {"brier": [brier_multi(r[key], r["outcome"]) for r in scored],
                     "log": [log_score(r[key], r["outcome"]) for r in scored]}
              for name, key in FORECASTERS}
    summary["mean"] = {name: {s: _mean(v) for s, v in sc.items()} for name, sc in scores.items()}
    summary["mass_cannot_win"] = _mean([r["mass_cannot_win"] for r in scored])
    summary["tests"] = {f"{m}|{b}|{s}": _paired(scored, scores[m][s], scores[b][s])
                        for m, _ in MODELS for b, _ in BASELINES for s in ("brier", "log")}
    # the main count: did the count rated highest win?
    hits = sum(r["outcome"][r["lead"]] for r in scored)
    k = int(hits + 1e-9)          # a split point counts down, never up
    lead = {"hits": hits, "n": len(scored), "k": k}
    for name, key in FORECASTERS:
        ps = [r[key][r["lead"]] for r in scored]
        pmf = poisson_binomial(ps)
        lead[name] = {"expected": sum(ps), "p_at_least": sum(pmf[k:]),
                      "p_two_sided": two_sided_p(pmf, k)}
    summary["lead"] = lead
    # calibration: every count of every scored run, by its stated probability
    cal = []
    for lo, hi in ((0, .2), (.2, .4), (.4, .6), (.6, .8), (.8, 1.01)):
        b = [(r["p"][k], r["fair"][k], r["outcome"][k]) for r in scored
             for k in range(len(r["p"])) if lo <= r["p"][k] < hi]
        if b:
            cal.append({"bucket": f"{lo * 100:.0f}-{min(hi, 1) * 100:.0f}%", "n": len(b),
                        "won": sum(x[2] for x in b), "stated": _mean([x[0] for x in b]),
                        "fair": _mean([x[1] for x in b]),
                        "realised": sum(x[2] for x in b) / len(b)})
    summary["calibration"] = cal
    summary["fair_log_space_brier"] = _mean([brier_multi(r["fair_log"], r["outcome"])
                                             for r in scored])
    summary["verdict_days"] = sorted(r["day"] for r in scored)
    return summary


def _simplex_projection(v: list[float]) -> list[float]:
    """The point on {p >= 0, sum p = 1} closest to v (Euclidean)."""
    u = sorted(v, reverse=True)
    css, theta = 0.0, 0.0
    for j, x in enumerate(u, 1):
        css += x
        t = (css - 1) / j
        if x - t > 0:          # holds for a leading run of j; the last one sets theta
            theta = t
    return [max(x - theta, 0.0) for x in v]


def _legacy_scored(rows: list[dict]) -> list[dict]:
    """The counts the legacy Brier score averages over (as report() picks them)."""
    resolved = [r for r in rows if r["outcome"] in (CONFIRMED, INVALIDATED)]
    return [r for r in resolved if r["coupled_primary"]] or resolved


def legacy_climatology_brier(rows: list[dict]) -> float | None:
    """The legacy 'always the base rate' Brier, recomputed as report() does."""
    obs = [1.0 if r["outcome"] == CONFIRMED else 0.0 for r in _legacy_scored(rows)]
    if not obs:
        return None
    b = _mean(obs)
    return _mean([(b - o) ** 2 for o in obs])


def legacy_oracle_brier(rows: list[dict]) -> float | None:
    """The best LEGACY Brier any forecaster whose numbers add up to 100% can get.

    Even knowing every outcome in advance. Per run the legacy score averages
    (p - outcome)^2 over the counts it scores; when two or three of them are
    confirmed, numbers that must add up to 100% cannot match the outcomes. The
    best they can do is the outcomes themselves when at most one scored count
    was confirmed (spare probability goes to an unscored count if the run has
    one), else the nearest point on the 100% simplex.
    """
    keep = {id(r) for r in _legacy_scored(rows)}
    by_run: dict = {}
    for r in rows:
        by_run.setdefault((r["as_of"], r.get("run_id")), []).append(r)
    errs = []
    for group in by_run.values():
        scored = [r for r in group if id(r) in keep]
        if not scored:
            continue
        o = [1.0 if r["outcome"] == CONFIRMED else 0.0 for r in scored]
        spare = len(scored) < len(group)
        p = o if (spare and sum(o) <= 1) else _simplex_projection(o)
        errs += [(pk - ok) ** 2 for pk, ok in zip(p, o)]
    return _mean(errs)


def report_exclusive(rows: list[dict], shared_rows: list[dict] | None = None,
                     legacy_rows: list[dict] | None = None, horizon_days: int = 180) -> dict:
    """Print the exclusive scoring, its robustness check and the legacy comparison."""
    s = summarize_exclusive(rows)
    print(f"\n{'═' * 96}")
    print("  EXCLUSIVE SCORING — the counts race each other; the first one the market confirms\n"
          "  wins (a count is out once its invalidation trades before its confirmation)")
    print(f"{'═' * 96}")
    st = s["status"]
    print(f"  {s['runs']} run(s) on {s['dates']} date(s): {st[VERDICT]} with one winner, "
          f"{st[TIE]} split, {st[NO_VERDICT]} without a winner in {horizon_days}d, "
          f"{st[PENDING]} still open, {st[UNSCOREABLE]} unscoreable")
    if s["runs"] > s["dates"]:
        print("  ⚠ repeat runs on one date share one outcome: the paired tests below work per DATE,\n"
              "    but the main-count test treats runs as independent and is optimistic.")
    if not s["scored_runs"]:
        return s

    print(f"\n  {'as_of':11}{'arm':>10}{'K':>3}  {'winner':10}{'day':>4}  {'main count':12}"
          f"{'fair':>5}  {'Brier: model':>12}{'fair':>6}{'unif':>6}   log: model  fair")
    print("  " + "─" * 94)
    for r in sorted(rows, key=lambda x: (x["as_of"], str(x["run_id"]))):
        rid = (r.get("arm") or "")[:10]
        if not r.get("outcome"):
            print(f"  {r['as_of']:11}{rid:>10}   {r['status']}")
            continue
        k_all, ld = len(r["p"]), r["lead"]
        won = [k for k in range(k_all) if r["outcome"][k] > 0]
        win = "+".join(str(r["ids"][k]) for k in won) + " " + \
              "/".join(f"{r['p_stated'][k]:.0f}%" for k in won)
        mark = "✓" if r["outcome"][ld] == 1 else ("½" if r["outcome"][ld] > 0 else "✗")
        print(f"  {r['as_of']:11}{rid:>10}{k_all:>3}  {win:10}{r['day']:>4}  "
              f"{r['ids'][ld]} {r['p_stated'][ld]:.0f}% {mark:3}  {r['fair'][ld] * 100:>5.0f}%"
              f"  {brier_multi(r['p'], r['outcome']):>12.3f}{brier_multi(r['fair'], r['outcome']):>6.3f}"
              f"{brier_multi(r['uniform'], r['outcome']):>6.3f}   "
              f"{log_score(r['p'], r['outcome']):>10.2f}{log_score(r['fair'], r['outcome']):>6.2f}")

    n, nd = s["scored_runs"], s["scored_dates"]
    print(f"\n  SCORES over {n} run(s) on {nd} date(s) — lower is better")
    print(f"  {'forecaster':22}{'Brier':>8}{'log':>8}")
    for name, _ in FORECASTERS:
        m = s["mean"][name]
        print(f"  {name:22}{m['brier']:>8.3f}{m['log']:>8.3f}")
    print(f"  ('can-win only' rescales the model's numbers to the counts that can still be\n"
          f"   confirmed first; on average {s['mass_cannot_win'] * 100:.1f}% of its stated "
          f"probability sat on counts that cannot.\n"
          f"   Fair game on log prices instead of prices: Brier {s['fair_log_space_brier']:.3f}.)")
    print(f"\n  PAIRED TESTS, one difference per date. Brier first, log score in brackets.\n"
          f"  p = exact one-sided sign-flip test (randomisation over dates).")
    print(f"  {'':22}{'vs':15}{'model better on':>17}{'p(model better)':>20}{'p(baseline better)':>21}")
    for m, _ in MODELS:
        for b, _ in BASELINES:
            tb, tl = s["tests"][f"{m}|{b}|brier"], s["tests"][f"{m}|{b}|log"]
            print(f"  {m:22}{b:15}{tb['dates_better']:>8} of {tb['dates']:<6}"
                  f"{tb['p_better']:>10.3f} [{tl['p_better']:.3f}]"
                  f"{tb['p_worse']:>11.3f} [{tl['p_worse']:.3f}]")

    ld = s["lead"]
    print(f"\n  MAIN COUNT FIRST — was the count rated highest the one the market confirmed first?")
    print(f"    confirmed first          {ld['hits']:g} of {ld['n']}  ({ld['hits'] / ld['n'] * 100:.0f}%)")
    for name, _ in FORECASTERS:
        e = ld[name]
        print(f"    {name:24} expects {e['expected']:>4.1f} ({e['expected'] / ld['n'] * 100:>3.0f}%)"
              f"   P(>= {ld['k']}) = {e['p_at_least']:.3f}   two-sided p = {e['p_two_sided']:.2f}")
    print("    (exact Poisson-binomial: each date its own chance; for the model's two readings\n"
          "     the two-sided p asks whether its numbers are right, for a baseline whether\n"
          "     the main count beat it.)")

    print(f"\n  CALIBRATION — every count, by its stated probability")
    print(f"  {'stated':9}{'n':>4}{'won':>6}{'realised':>10}{'mean stated':>13}{'fair game':>11}")
    for c in s["calibration"]:
        print(f"  {c['bucket']:9}{c['n']:>4}{c['won']:>6g}{c['realised'] * 100:>9.0f}%"
              f"{c['stated'] * 100:>12.0f}%{c['fair'] * 100:>10.0f}%")
    days = s["verdict_days"]
    print(f"\n  The winner was known after {days[0]}-{days[-1]} days (median {days[len(days) // 2]}).")

    if shared_rows is not None:
        ss = summarize_exclusive(shared_rows)
        if ss.get("mean"):
            print(f"\n  ROBUSTNESS — shared credit: the point split among every count that won its "
                  f"own race\n  ({ss['scored_runs']} run(s) on {ss['scored_dates']} date(s) scored, "
                  f"{ss['status'][PENDING]} still open)")
            for name, _ in FORECASTERS:
                m = ss["mean"][name]
                line = f"    {name:22}Brier {m['brier']:.3f}   log {m['log']:.3f}"
                if name not in dict(MODELS):
                    t = ss["tests"][f"{MODELS[0][0]}|{name}|brier"]
                    line += (f"   model (as stated) better on {t['dates_better']} of {t['dates']} "
                             f"dates, p = {t['p_better']:.3f} (baseline better: {t['p_worse']:.3f})")
                print(line)
    if legacy_rows:
        oracle, clim = legacy_oracle_brier(legacy_rows), legacy_climatology_brier(legacy_rows)
        base = _mean([1.0 if r["outcome"] == CONFIRMED else 0.0 for r in _legacy_scored(legacy_rows)])
        if oracle is not None:
            print(f"\n  THE LEGACY BRIER'S HANDICAP: the best legacy Brier any forecaster whose numbers\n"
                  f"  add up to 100% could reach on these runs, even knowing every outcome in advance,\n"
                  f"  is {oracle:.3f}; the legacy constant ('always {base * 100:.0f}%') scored {clim:.3f}.")
            if oracle > clim:
                print("  So no probability vector that adds up to 100%, not even a clairvoyant one,\n"
                      "  could have beaten the constant: losing to it was no evidence against the model.")
    return s


def main():
    ap = argparse.ArgumentParser(description="Score EW scenarios on confirmation/invalidation")
    ap.add_argument("symbol")
    ap.add_argument("--horizon", type=int, default=180,
                    help="Days allowed for a scenario to resolve (default 180)")
    ap.add_argument("--symmetry", type=float, default=1.5,
                    help="Max near/far distance ratio to count as a fair race (default 1.5)")
    ap.add_argument("--json", dest="json_out", default=None,
                    help="Also write the per-scenario rows to this path")
    ap.add_argument("--bars", default=None,
                    help="Score from a saved snapshot (<SYMBOL>_1d.parquet, checked against "
                         "the snapshot.json beside it) instead of downloading")
    ap.add_argument("--save-bars", default=None, metavar="DIR",
                    help="Download the daily bars, save them to DIR as a snapshot, and exit")
    ap.add_argument("--end", default=None,
                    help="With --save-bars: last bar is the day before this date "
                         "(YYYY-MM-DD, exclusive; default today in UTC, so no unfinished day)")
    ap.add_argument("--dir", action="append", default=None,
                    help="Read runs from this folder instead of _backtest_store/<SYMBOL> "
                         "(e.g. _backtest_store/AB_blind); repeat to pool folders, each run "
                         "then tagged with its folder name")
    ap.add_argument("--as-of-from", default=None, help="Only runs with as-of on/after YYYY-MM-DD")
    ap.add_argument("--as-of-to", default=None,
                    help="Only runs with as-of on/before YYYY-MM-DD "
                         "(the 14-date sweep of Aug 2026: 2026-01-31)")
    ap.add_argument("--exclusive-json", default=None,
                    help="Also write the exclusive scoring (rows and summary) to this path")
    args = ap.parse_args()

    info = resolve_symbol(args.symbol)
    sym, ticker = info["symbol"], info["ticker"]

    runs = []
    for d in args.dir or [None]:
        got = load_runs(sym, d, args.as_of_from, args.as_of_to)
        if args.dir and len(args.dir) > 1:
            # Stored runs name themselves "<SYM>-BT-<date>", identical across
            # experiment folders; tag them so the scorers never mix two arms'
            # counts into one run.
            arm = Path(d).name
            for o in got:
                o["_backtest_meta"] = {**o["_backtest_meta"], "arm": arm,
                                       "run_id": f"{arm}/{o['_backtest_meta']['as_of_date']}"}
        runs += got
    if not runs:
        print(f"No backtest runs for {sym} in {args.dir or BACKTEST_STORE / sym} "
              f"(with the date filters given) — generate some with historical_analysis.py first.")
        sys.exit(1)

    first = min(o["_backtest_meta"]["as_of_date"] for o in runs)
    if args.save_bars:
        start = (datetime.strptime(first, "%Y-%m-%d") - timedelta(days=5)).strftime("%Y-%m-%d")
        # The bars are UTC days: "today" must be the UTC date, or a run just after
        # local midnight east of Greenwich would save a day that has not ended.
        end = args.end or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        df = yf.download(ticker, start=start, end=end, interval="1d", progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        if df.empty:
            sys.exit(f"No bars returned for {ticker}")
        path = save_bars_snapshot(df, args.save_bars, sym, ticker, start, end)
        print(f"  ✓ {len(df)} daily bars saved to {path} (fingerprint in snapshot.json)")
        return
    if args.bars:
        bars = load_bars_snapshot(args.bars)
        print(f"⏳ {len(runs)} run(s) for {sym}, earliest {first} — bars from snapshot {args.bars}")
    else:
        print(f"⏳ {len(runs)} run(s) for {sym}, earliest {first} — fetching forward bars...")
        bars = load_forward_bars(ticker, first, args.horizon)
    print(f"  ✓ {len(bars)} daily bars ({bars.index[0].date()} → {bars.index[-1].date()})")

    rows = score_runs(runs, bars, args.horizon)
    print(f"\n  LEGACY SCORING (each count against its own two levels) — kept for comparison.\n"
          f"  Its Brier and calibration treat alternatives that exclude each other as\n"
          f"  independent bets; the EXCLUSIVE SCORING at the end is the fair test.")
    report(rows, args.symmetry)
    report_targets(score_targets(runs, bars, args.horizon))

    xrows = score_exclusive(runs, bars, args.horizon, FIRST_CONFIRMED)
    srows = score_exclusive(runs, bars, args.horizon, SHARED_CREDIT)
    summary = report_exclusive(xrows, srows, rows, args.horizon)

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(rows, indent=2))
        print(f"\n  📁 Rows written to {args.json_out}")
    if args.exclusive_json:
        Path(args.exclusive_json).write_text(json.dumps(
            {"first_confirmed": {"summary": summary, "rows": xrows},
             "shared_credit": {"summary": summarize_exclusive(srows), "rows": srows},
             "legacy_oracle_brier": legacy_oracle_brier(rows)}, indent=2))
        print(f"  📁 Exclusive scoring written to {args.exclusive_json}")


if __name__ == "__main__":
    main()
