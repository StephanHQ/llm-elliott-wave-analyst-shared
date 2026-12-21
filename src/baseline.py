"""
src/baseline.py — the coin-flip test: does the system pick the direction
better than chance?
═════════════════════════════════════════════════════════════════════════

Every signal gets a twin: the same trade in the other direction, mirrored
around the price when the signal was issued (mirror_signal). A LONG that
waits 2% below the price for a limit fill becomes a SHORT that waits 2%
above it, with its stop and targets at the same distances on the other
side. Entry style, time, validity and position sizes stay the same, so the
reward to risk and the costs stay about the same: only the direction
changes.

The twins are scored by the same scorer on the same prices. If the
system's direction calls carried no information, each signal would have
given its own result or its twin's with equal chance. So the real total is
compared with every total fair coins could have given:

  - exactly, over all 2**n combinations of n coins (coin_flip, "exact");
  - and by drawing them, `draws` times with numpy's default_rng(seed)
    ("draws"), a check that must agree with the exact numbers.

Two ways to toss the coins:
  - per_signal: one coin per signal;
  - per_day: one coin per market and day (UTC date of the signal), which
    flips all of that day's signals on that market together. A run's swing
    and intraday signals, and the re-runs of one day, share one view of
    the market, so they are not independent: one coin each would overstate
    the evidence. per_day is the stricter of the two.

share_at_or_above_real is how often chance alone did at least as well as
the system: a small share says its directions carry information; a share
near one half says they do not. It tests the direction against a coin,
not against a simple rule such as "follow the trend".

A result counts its net R (costs included) when it is a closed trade
(status "filled"), and 0 otherwise: a signal that never filled, or was
cancelled before its fill, gained and lost nothing.

Repeats: a row that repeats an earlier signal (find_repeats) is mirrored
around that first signal's price, so its twin repeats the first one's twin
and neither is counted twice.

Usage:
    report = coin_flip_baseline(signals, results, prices_by_market, as_of_utc)
    # or step by step:
    twins = mirror_rows(signals)
    twin_results = score_signals(twins, prices_by_market, as_of_utc=as_of_utc)
    report = baseline_report(results, twin_results)

Deterministic: the same inputs, draws and seed always give the same report.
"""

import copy
import math
from fractions import Fraction

import numpy as np

from .backtest import _utc_time, find_repeats, score_signals

DEFAULT_DRAWS = 100_000
DEFAULT_SEED = 20261218
# Coins are drawn this many combinations at a time; a fixed size keeps the
# draws for one seed the same whatever the memory.
_CHUNK = 10_000
QUANTILES = (5, 50, 95)

# Price fields of a signal's confirmation levels (a run's signal keeps them in
# entry_trigger, a trades.jsonl row at its top level). Everything else in them
# (rules, labels, sizes, the wave degree) is not a price and stays as it is.
_LEVEL_PRICES = ("break_level", "wave_invalidation_price", "active_wave_start_price",
                 "active_wave_end_price", "active_wave_projection_origin_price",
                 "alternate_count_caution_price", "liquidity_grab_level", "mss_level")
_ENTRY_LEVEL_PRICES = ("price", "stated_price")
_TARGET_PRICES = ("price", "level", "value", "stated_price")
_FLIP = {"LONG": "SHORT", "SHORT": "LONG", "above": "below", "below": "above",
         "bullish": "bearish", "bearish": "bullish"}


# ═══════════════════════════════════════════════════════════════
# THE TWINS
# ═══════════════════════════════════════════════════════════════

def _mirror(x, around: float):
    """2 * around - x for a price (a number or a numeric text); anything else
    (None, words) as it is. Rounded to 6 decimals, which keeps every real
    digit and drops the float noise of the subtraction."""
    if x is None or isinstance(x, bool):
        return x
    try:
        v = float(x)
    except (TypeError, ValueError):
        return x
    return round(2 * around - v, 6)


def _mirror_levels(levels: dict, around: float) -> dict:
    """Confirmation levels mirrored: their prices, the entry levels' prices
    (sizes kept) and the break direction."""
    out = dict(levels)
    for k in _LEVEL_PRICES:
        if k in out:
            out[k] = _mirror(out[k], around)
    if out.get("break_direction") in _FLIP:
        out["break_direction"] = _FLIP[out["break_direction"]]
    if isinstance(out.get("entry_levels"), list):
        out["entry_levels"] = [
            {**lv, **{k: _mirror(lv[k], around) for k in _ENTRY_LEVEL_PRICES if k in lv}}
            if isinstance(lv, dict) else lv
            for lv in out["entry_levels"]]
    return out


def mirror_signal(sig: dict, around: float) -> dict:
    """The same trade in the other direction: every price x becomes
    2 * around - x, and LONG and SHORT swap.

    Mirrored: the entry zone, the stop, the targets (numbers, or a dict's
    price, level, value and stated_price), and in the confirmation levels
    (also inside entry_trigger) the entry levels' prices, the break level and
    its direction, the wave invalidation and the other wave prices.
    Kept: price_at_signal, the times, the validity, the horizon, the entry
    model, the entry levels' sizes, whether the row was issued, everything
    else. The signal_id gets "~mirror" added. The input is not changed.

    With around = the price when the signal was issued, the twin's orders
    sit the same distance from that price on the other side: a pullback
    stays a pullback, a breakout a breakout, an at-market order at market.
    """
    twin = copy.deepcopy(sig)
    twin["direction"] = _FLIP.get(sig.get("direction"), sig.get("direction"))
    if isinstance(twin.get("entry_zone"), list):
        twin["entry_zone"] = [_mirror(z, around) for z in twin["entry_zone"]]
    for k in ("stop_loss", "stop"):
        if k in twin:
            twin[k] = _mirror(twin[k], around)
    if isinstance(twin.get("targets"), list):
        twin["targets"] = [
            {**t, **{k: _mirror(t[k], around) for k in _TARGET_PRICES if k in t}}
            if isinstance(t, dict) else _mirror(t, around)
            for t in twin["targets"]]
    if isinstance(twin.get("confirmation_levels"), dict):
        twin["confirmation_levels"] = _mirror_levels(twin["confirmation_levels"], around)
    trig = twin.get("entry_trigger")
    if isinstance(trig, dict) and isinstance(trig.get("confirmation_levels"), dict):
        trig["confirmation_levels"] = _mirror_levels(trig["confirmation_levels"], around)
    if twin.get("signal_id"):
        twin["signal_id"] = f"{twin['signal_id']}~mirror"
    twin["mirrored_around"] = around
    return twin


def _price_at_signal(sig: dict) -> float | None:
    try:
        p = float(sig.get("price_at_signal"))
    except (TypeError, ValueError):
        return None
    return p if p > 0 and math.isfinite(p) else None


def mirror_rows(rows: list[dict]) -> list[dict]:
    """One twin per row, in the same order (mirror_signal), each mirrored
    around its price at signal.

    A row that repeats an earlier signal (find_repeats) is mirrored around
    that first signal's price instead of its own, so its twin has the first
    twin's prices and repeats it: the twins keep the rows' repeat structure,
    and a re-issued signal is not counted twice among the twins.

    A row without a usable price at signal gets a twin without an entry
    zone and with mirrored_around None: the scorer reports it as invalid,
    and baseline_report leaves the pair out."""
    repeats = find_repeats(rows)
    twins = []
    for i, sig in enumerate(rows):
        around = _price_at_signal(rows[repeats.get(i, i)])
        if around is None:
            twin = copy.deepcopy(sig)
            twin["entry_zone"], twin["mirrored_around"] = [], None
        else:
            twin = mirror_signal(sig, around)
        twins.append(twin)
    return twins


# ═══════════════════════════════════════════════════════════════
# THE COIN FLIP
# ═══════════════════════════════════════════════════════════════

def result_cents(result: dict) -> int:
    """A result's net R in hundredths of R (r_net is rounded to 2 decimals):
    a closed trade's r_net, else 0. Whole numbers keep every total exact."""
    if result.get("status") == "filled" and result.get("r_net") is not None:
        return round(result["r_net"] * 100)
    return 0


def _quantile(sorted_totals: list[int], counts: dict[int, int], whole: int, q: int) -> int:
    """The smallest total t with P(total <= t) >= q% (whole = all combinations)."""
    need = math.ceil(Fraction(q, 100) * whole)
    seen = 0
    for t in sorted_totals:
        seen += counts[t]
        if seen >= need:
            return t
    return sorted_totals[-1]


def coin_flip(real: list[int], twin: list[int], draws: int = DEFAULT_DRAWS,
              seed: int = DEFAULT_SEED) -> dict:
    """The coin-flip test for one set of coins.

    real[i], twin[i]: what coin i's signals gave and what their twins gave,
    in hundredths of R (result_cents). A combination takes, for every coin,
    the real result or the twin's; all are equally likely under fair coins.
    A coin whose two sides are equal changes nothing and is left out, so
    coins counts only those that matter, and there are 2**coins
    combinations. Returns, in R:
      real_total_r: the system's total (every coin on its real side);
      all_twins_total_r: every coin on its twin's side;
      exact: mean, standard deviation, the 5th, 50th and 95th percentiles
        (the smallest total reached with at least that probability) and
        the share of combinations at or above real_total_r;
      draws: the same from `draws` random combinations (numpy
        default_rng(seed), one fair coin per coin and draw), percentiles by
        the same definition (numpy "inverted_cdf").
    """
    if len(real) != len(twin):
        raise ValueError(f"{len(real)} results but {len(twin)} twins")
    actual, twins_total = sum(real), sum(twin)
    pairs = [(a, b) for a, b in zip(real, twin) if a != b]
    n = len(pairs)

    # Exact: how many combinations give each total.
    fixed = sum(a for a, b in zip(real, twin) if a == b)
    counts = {fixed: 1}
    for a, b in pairs:
        nxt: dict[int, int] = {}
        for s, c in counts.items():
            nxt[s + a] = nxt.get(s + a, 0) + c
            nxt[s + b] = nxt.get(s + b, 0) + c
        counts = nxt
    whole = 2 ** n
    totals = sorted(counts)
    at_or_above = sum(c for s, c in counts.items() if s >= actual)
    mean = fixed + sum(a + b for a, b in pairs) / 2
    var = sum(((a - b) / 2) ** 2 for a, b in pairs)
    exact = {
        "combinations": whole,
        "mean_r": round(mean / 100, 4),
        "sd_r": round(math.sqrt(var) / 100, 4),
        **{f"p{q}_r": _quantile(totals, counts, whole, q) / 100 for q in QUANTILES},
        "share_at_or_above_real": round(float(Fraction(at_or_above, whole)), 6),
    }

    # Drawn: one fair coin per coin and draw.
    rng = np.random.default_rng(seed)
    base = np.array([a for a, _ in pairs], dtype=np.int64)
    diff = np.array([b for _, b in pairs], dtype=np.int64) - base
    start_total = fixed + int(base.sum())
    drawn = np.empty(draws, dtype=np.int64)
    for start in range(0, draws, _CHUNK):
        k = min(_CHUNK, draws - start)
        coins = rng.integers(0, 2, size=(k, n), dtype=np.int64)
        drawn[start:start + k] = start_total + coins @ diff
    sampled = {"draws": draws, "seed": seed}
    if draws:
        pct = np.percentile(drawn, QUANTILES, method="inverted_cdf")
        sampled.update({
            "mean_r": round(float(drawn.mean()) / 100, 4),
            "sd_r": round(float(drawn.std()) / 100, 4),
            **{f"p{q}_r": int(v) / 100 for q, v in zip(QUANTILES, pct)},
            "share_at_or_above_real": round(float((drawn >= actual).mean()), 6),
        })
    return {
        "coins": n,
        "real_total_r": actual / 100,
        "all_twins_total_r": twins_total / 100,
        "exact": exact,
        "draws": sampled,
    }


def by_unit(real: list[int], twin: list[int], keys: list) -> tuple[list[int], list[int]]:
    """Sums of real and twin per key (first-seen order): one coin per key."""
    sums: dict = {}
    for a, b, k in zip(real, twin, keys):
        ra, rb = sums.get(k, (0, 0))
        sums[k] = (ra + a, rb + b)
    return [a for a, _ in sums.values()], [b for _, b in sums.values()]


def market_day(result: dict) -> tuple:
    """(market, UTC date of the signal): the unit of the per_day coins."""
    when = _utc_time(result.get("signal_time_utc"))
    return result.get("market"), (when.date().isoformat() if when is not None else None)


# ═══════════════════════════════════════════════════════════════
# THE REPORT
# ═══════════════════════════════════════════════════════════════

def baseline_report(results: list[dict], twin_results: list[dict],
                    usable: list[bool] | None = None,
                    draws: int = DEFAULT_DRAWS, seed: int = DEFAULT_SEED) -> dict:
    """The coin-flip test for the groups the results are read in.

    results[i] and twin_results[i] are row i and its twin, scored
    (score_signals on the rows and on mirror_rows(rows)). usable[i] False
    leaves pair i out (a row without a price to mirror around); default all.

    Groups:
      all_issued: every row issued as a trade (the system as it ran);
      pass_checks: the issued rows that pass today's checks;
      each also "_without_largest": without the row of the group's largest
        closed trade (its ref and R in left_out), since one trade can carry
        a total;
      and market_<MARKET> for each market (all issued).
    Each group: signals, market_days, trades (closed real trades),
    twin_trades, real_total_r, all_twins_total_r, and the coin flip
    per_signal and per_day (coin_flip: coins, exact, draws).
    pairs: every row with its twin, as the coins used them.
    """
    if len(results) != len(twin_results):
        raise ValueError(f"{len(results)} results but {len(twin_results)} twin results")
    usable = list(usable) if usable is not None else [True] * len(results)
    real = [result_cents(r) for r in results]
    twin = [result_cents(w) for w in twin_results]
    days = [market_day(r) for r in results]

    def rows(keep) -> list[int]:
        return [i for i, r in enumerate(results) if usable[i] and keep(r)]

    def test(idx: list[int]) -> dict:
        a, b = [real[i] for i in idx], [twin[i] for i in idx]
        per_signal = coin_flip(a, b, draws, seed)
        per_day = coin_flip(*by_unit(a, b, [days[i] for i in idx]), draws, seed)
        return {
            "signals": len(idx),
            "market_days": len({days[i] for i in idx}),
            "trades": sum(1 for i in idx if results[i].get("status") == "filled"),
            "twin_trades": sum(1 for i in idx if twin_results[i].get("status") == "filled"),
            "real_total_r": per_signal["real_total_r"],
            "all_twins_total_r": per_signal["all_twins_total_r"],
            "per_signal": {k: per_signal[k] for k in ("coins", "exact", "draws")},
            "per_day": {k: per_day[k] for k in ("coins", "exact", "draws")},
        }

    def without_largest(idx: list[int]) -> dict:
        closed = [i for i in idx if results[i].get("status") == "filled"]
        if not closed:
            return {**test(idx), "left_out": None}
        top = max(closed, key=lambda i: (real[i], -i))      # the first one on a tie
        out = test([i for i in idx if i != top])
        out["left_out"] = {"ref": results[top].get("ref"), "r_net": real[top] / 100}
        return out

    issued = rows(lambda r: bool(r.get("issued")))
    passing = rows(lambda r: bool(r.get("passes_checks")))
    groups = {
        "all_issued": test(issued),
        "all_issued_without_largest": without_largest(issued),
        "pass_checks": test(passing),
        "pass_checks_without_largest": without_largest(passing),
    }
    for m in sorted({results[i].get("market") for i in issued}):
        groups[f"market_{m}"] = test([i for i in issued if results[i].get("market") == m])

    twin_accounting: dict[str, int] = {}
    for w, ok in zip(twin_results, usable):
        if ok:
            twin_accounting[w.get("status")] = twin_accounting.get(w.get("status"), 0) + 1
    return {
        "method": ("Every signal is also scored as its mirror image: the same trade in the "
                   "other direction, at the same distances from the price when it was issued "
                   "(same entry style, time, validity and sizes). If the directions carried no "
                   "information, each signal would have given its own result or its twin's "
                   "with equal chance. The real total is compared with every combination fair "
                   "coins could give, exactly and by random draws: per_signal tosses one coin "
                   "per signal; per_day one coin per market and day, flipping that day's "
                   "signals on that market together (they share one view of the market), the "
                   "stricter test. Net R, costs included; a signal that never became a closed "
                   "trade counts 0."),
        "draws": draws,
        "seed": seed,
        "rows": len(results),
        "left_out_without_price": sum(1 for ok in usable if not ok),
        "twin_accounting": twin_accounting,
        "groups": groups,
        "pairs": [{
            "ref": r.get("ref"), "market": r.get("market"), "day": d[1],
            "direction": r.get("direction"), "issued": r.get("issued"),
            "passes_checks": r.get("passes_checks"),
            "status": r.get("status"), "r_net": r.get("r_net"),
            "twin_direction": w.get("direction"), "twin_status": w.get("status"),
            "twin_r_net": w.get("r_net"), "used": ok,
        } for r, w, ok, d in zip(results, twin_results, usable, days)],
    }


def coin_flip_baseline(signals: list[dict], results: list[dict], prices_by_market: dict,
                       as_of_utc=None, draws: int = DEFAULT_DRAWS,
                       seed: int = DEFAULT_SEED) -> dict:
    """The whole test: mirror the rows, score the twins on the same prices
    with the same cut-off, and report (baseline_report). results must be
    score_signals(signals, prices_by_market, as_of_utc)."""
    twins = mirror_rows(signals)
    twin_results = score_signals(twins, prices_by_market, as_of_utc=as_of_utc)
    usable = [t.get("mirrored_around") is not None for t in twins]
    return baseline_report(results, twin_results, usable, draws, seed)
