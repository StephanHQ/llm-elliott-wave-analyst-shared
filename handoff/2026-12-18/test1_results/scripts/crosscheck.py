"""Independent cross-checks of the exclusive scoring (scratch only; uses numpy/scipy)."""
import json, sys, math, random
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path.cwd()))
import backtest_scenarios as bs

SNAP = "/Volumes/ATM_project/claude-scratch/elliott-public-repo/data_snapshot/test1/BTCUSD_1d.parquet"
bars = bs.load_bars_snapshot(SNAP)
runs = bs.load_runs("BTCUSD", as_of_to="2026-01-31")
rows = bs.score_exclusive(runs, bars, 180)

# 1. winners by an independent day-based method
import pandas as pd
def first_day(win, prev_closes, level):
    for n, (ts, b) in enumerate(win.iterrows()):
        lo, hi = min(b.Low, prev_closes[n]), max(b.High, prev_closes[n])
        if lo <= level <= hi:
            return (ts - win.index[0]).days + 1 if False else (ts - pd.Timestamp(a)).days
    return None
ok = True
for o, r in zip(runs, rows):
    a = o["_backtest_meta"]["as_of_date"]; spot = o["current_price"]
    s = pd.Timestamp(a)
    win = bars[(bars.index > s) & (bars.index <= s + pd.Timedelta(days=180))]
    prevs = [spot] + list(win.Close.values[:-1])
    cands = []
    for k, sc in enumerate(o["scenarios"]):
        c, i = sc["key_levels"]["confirmation"], sc["key_levels"]["invalidation"]
        dc, di = first_day(win, prevs, c), first_day(win, prevs, i)
        if dc is not None and (di is None or dc < di):
            cands.append((dc, k))
        elif dc is not None and di == dc:
            cands.append((dc, k, "sameday"))
    cands.sort()
    # winner = earliest own-race win, but a count also loses if it was knocked out before
    # the winning day by its invalidation (covered by di < dc above)
    first = [c for c in cands if c[0] == cands[0][0]] if cands else []
    won = sorted(k for k, sh in enumerate(r["outcome"]) if sh > 0)
    mine = sorted(c[1] for c in first)
    flag = "" if mine == won else "  <-- DIFF"
    if flag: ok = False
    print(a, "module:", [r["ids"][k] for k in won], "independent:", [r["ids"][k] for k in mine], first, flag)
print("winners agree:", ok)

# 2. Monte Carlo check of the exact fair-game odds: fine symmetric random walks
def mc(spot, counts, space, n=20000, step=0.002, seed=1):
    rng = np.random.default_rng(seed)
    levels = sorted({c["conf"] for c in counts} | {c["inval"] for c in counts})
    K = len(counts); acc = np.zeros(K); tot = 0
    for _ in range(n):
        x = math.log(spot) if space == "log" else spot
        lv = [math.log(l) for l in levels] if space == "log" else levels
        touched = []; left = set(range(len(levels)))
        lo = hi = x
        st = step if space == "log" else step * spot
        # walk until a verdict or 200k steps (absorb at 0 in price space)
        res = {}
        for t in range(200000):
            x += st if rng.random() < 0.5 else -st
            if space == "price" and x <= 0: break
            if x > hi or x < lo:
                lo, hi = min(lo, x), max(hi, x)
                newly = sorted([j for j in left if lo <= lv[j] <= hi], key=lambda j: abs(lv[j] - x), reverse=True)
                for j in newly:
                    touched.append(levels[j]); left.discard(j)
                if newly:
                    res = bs.first_confirmed(tuple(touched), counts)
                    if res: break
            if not left: break
        if res:
            tot += 1
            for k, v in res.items(): acc[k] += v
    return acc / max(tot, 1)
random.seed(0)
for idx in (0, 5, 9, 12):
    r = rows[idx]
    counts = [{"conf": c, "inval": i} for c, i in zip(r["conf"], r["inval"])]
    est = mc(r["spot"], counts, "price", n=3000)
    print(r["as_of"], "exact fair:", [round(x, 3) for x in r["fair"]], " MC:", [round(x, 3) for x in est])
    estl = mc(r["spot"], counts, "log", n=3000)
    print(r["as_of"], "exact log :", [round(x, 3) for x in r["fair_log"]], " MC:", [round(x, 3) for x in estl])

# 3. statistics vs scipy
from scipy import stats
diffs = [0.3, -0.1, 0.25, -0.4, 0.05, -0.2, 0.15, 0.1, -0.05, 0.3, -0.12, 0.2, 0.07, -0.3]
res = stats.permutation_test((np.array(diffs),), lambda x: np.sum(x), permutation_type="samples",
                             alternative="less", n_resamples=np.inf)
print("sign-flip mine", bs.sign_flip_p(diffs), "scipy", res.pvalue)
ps = [0.55, 0.63, 0.52, 0.88, 0.55, 0.35, 0.8, 0.89, 0.58, 0.18, 0.9, 0.67, 0.52, 0.79]
pmf = bs.poisson_binomial(ps)
# brute force
import itertools
bf = [0.0] * (len(ps) + 1)
for bits in itertools.product((0, 1), repeat=len(ps)):
    pr = 1.0
    for b, p in zip(bits, ps): pr *= p if b else 1 - p
    bf[sum(bits)] += pr
print("poisson-binomial max abs diff vs brute force:", max(abs(a - b) for a, b in zip(pmf, bf)))
print("binomial check: P(X>=11 | 14, .7) mine", sum(bs.poisson_binomial([.7]*14)[11:]), "scipy", stats.binom.sf(10, 14, .7))
print("two-sided mine", bs.two_sided_p(bs.poisson_binomial([.6]*14), 9), "scipy binomtest", stats.binomtest(9, 14, .6).pvalue)
