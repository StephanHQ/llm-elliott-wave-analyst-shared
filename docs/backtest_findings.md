# Backtesting the EW counts — method, findings, and what they do NOT show

Measured 2026-08-27/28. Raw runs in `_backtest_store/`, scoring in
`backtest_scenarios.py`, historical runner in `historical_analysis.py`.

The headline: **on the evidence gathered so far the wave counts show no
measurable predictive edge, and the pipeline's own output is not reproducible
between identical runs.** Both statements carry heavy caveats, set out below.
Read the caveats before quoting the numbers.

---

## 1. The trap that shapes everything: geometry, not skill

Every scenario states a `key_levels.confirmation` and `.invalidation`, which
looks like a clean binary to score — walk forward, see which price touches
first. It is not clean, because the two levels are almost never equidistant.
Measured on the 2026-08-27 live runs:

| scenario | → confirmation | → invalidation | ratio |
|---|---:|---:|---:|
| BTCUSD A (64%) | 5.0% | 26.8% | 5.4x |
| XAUUSD B (20%) | 4.9% | 29.8% | 6.1x |
| XAUUSD A2 (12%) | 0.3% | 2.2% | 7.8x |

A predictor that knows nothing about Elliott Wave and answers *"whichever level
is nearer gets hit first"* scores well on a set like that. **Raw hit rate mostly
measures where the model chose to put two levels.** Every number below is
therefore reported against an explicit null.

---

## 2. What was measured

### Level races — 14 blind cutoffs, Jul 2024 → Jan 2026, BTCUSD

```
lead scenario confirmed    11/14  (79%)
base rate                  30/43  (70%)
Brier: model 0.407 · geometry 0.177 · climatology 0.173
```

The lead count "works" 79% of the time against a 70% base rate — confirmation is
simply the default outcome. **A constant "78%" forecast beats the model's own
probabilities.** Calibration is flat: the 0–20% bucket confirmed 83% of the
time, the 60–80% bucket 71%. The stated probability does not rank outcomes.

### Target races — did price reach the projection before the count broke?

Null is gambler's ruin: for a driftless walk, P(touch a barrier at distance a
before one at b) = b/(a+b). Exact and unfitted.

```
targets reached first   58/142  (41%)
random walk             53.7/142 (38%)
edge                    +3.0pp   (z = +0.83, not significant)

by stated confidence:   0-20% +10.4  ·  20-40% -8.8  ·  40-60% +32.2  ·  60-100% -12.9
```

No monotonic relationship with confidence — the highest-confidence bucket has
the *worst* edge. The 40–60% cell (z=+3.59) is one of four tested with no trend
around it; treat as multiple-comparisons noise until it survives another symbol.

### Were the levels turning points?

Projected levels sit closer to actual swings than a random price in the same
traded range at all five swing definitions, but never significantly. The effect
is largest for *major* turns (k=15–20: 2.38% vs 3.16%, p ≈ 0.07).

When a target *was* reached, price penetrated beyond it by a median **9.2%**
over the next 20 bars — against **8.4%** for random levels (p = 0.77). Only 12%
of reached targets held within 2%. **Reached targets behave like random prices.**

Coverage is 100% — every run had at least one scenario confirm and one target
reached — but each run places 11–19 targets in both directions, so hitting
something is near-certain by construction. Coverage is not evidence.

---

## 3. The reproducibility finding (arguably the most important)

Same symbol, same as-of date, same config, run twice:

```
median |Δ| on the lead scenario's key_levels    18.1%   (4 dates, effort=low)
direction flips                                  0/4
```

**The tradeable levels are not stable under re-running.** This is independent of
any backtest question: a single run's confirmation/invalidation should be read
as one draw, not the answer.

Raising `CLAUDE_CLI_EFFORT` from `low` to `high` (2 dates, run twice each):

```
effort   median |Δ|   max |Δ|    $/run
low          15.7%      58.8%     0.81
high         12.5%      15.3%     1.26
```

The median barely moves; **the worst case collapses ~4x**. `high` does not make
the pipeline precise — it stops it occasionally producing a wildly different
answer for no reason, at 1.55x cost. n=2 dates: directional, not established.

### Decision (2026-08-31): stay on `low`

Re-examined the same four archived runs (`_backtest_store/HI_1`, `HI_2` vs
`AB_blind`, `AB_blind2` on 2026-04-01 and 2026-05-01 — no new runs). The table
above reproduces, but it measures the wrong thing, and two facts it does not
show decide the question the other way.

**1. The high arm flips direction — the low arm does not.**

```
                    median |Δ|   max |Δ|   direction flips
low  (blind/blind2)      16.9%     45.4%        0/2   (0/4 over all its dates)
high (HI_1/HI_2)         12.1%     15.6%        1/2
```

On 2026-05-01 `HI_1` led BULLISH at 40% and `HI_2` led BEARISH at 62%. The
direction-flip lens is applied in §4 to the sentiment arms but was never turned
on the effort arms; doing so reverses the sign of the result.

**2. `high`'s apparent precision is role-assignment noise, not agreement.**

Match the two levels as an unordered *set* instead of by their role names:

```
                by role name          as a set
low             median 16.9%          median 16.9%   (unchanged)
high            median 12.1%          median  0.7%   (max 15.6% -> 4.1%)
```

The two high-effort runs pick **the same level to the cent** on both dates and
disagree about what it means:

```
2026-04-01  HI_1  BEARISH 65%   confirm 64971.71   invalidate 75988.40
            HI_2  BEARISH 58%   confirm 74901.86   invalidate 64971.71
2026-05-01  HI_1  BULLISH 40%   confirm 79488.17   invalidate 74958.57
            HI_2  BEARISH 62%   confirm 74958.57   invalidate 82792.21
```

The low arm shares **no** level on either date. Levels are drawn from a discrete
vocabulary of structural pivots (171 of 210 level slots across the corpus reuse a
value seen in another run; `126198.07` appears 24 times), which is why exact
matches are possible at all.

So the two settings are unstable in different places. `low` disagrees about
*which price levels matter at all*. `high` agrees on the levels and disagrees
about **where in the wave structure price currently sits** — on 2026-04-01 both
runs are bearish on the cycle, but `HI_1` reads the decline as already underway
(confirm below spot) while `HI_2` reads Primary B as still rising toward 78–80K
(confirm above spot, invalidate at B's 64,971 origin). Those are two coherent,
mutually exclusive wave counts from identical inputs, not a labelling slip.

**Conclusion.** Do not pay 1.55x standing cost for this. The evidence is n=2, the
arm being bought flipped direction on half of it, and what it buys is agreement
about pivots rather than agreement about the read.

#### Correction (same day): the orientation rule this section first proposed does not exist

The first version of this section claimed 4 of 91 scenarios (4%) state a
`confirmation` on the wrong side of spot for their own `direction_bias` — a
BEARISH thesis confirming on a move up — and recommended a validation rule
forcing confirmation onto the side the bias implies. **That was wrong, and the
rule was not implemented.**

Reading the four flagged scenarios' wave counts shows every one is structurally
coherent. In a corrective B wave a bearish *cycle* count legitimately confirms
*upward*:

```
HI_2 2026-04-01 A   BEARISH, confirm 74,902 > spot 68,079
  "Primary B is unfolding as an Intermediate zigzag ... toward 78-80K"
  -> confirmation = B completing up; invalidation = 64,972, B's own origin.

AB_blind 2026-03-03 A   BEARISH, confirm 72,207 > spot 68,294
  "A complete at 60,074, B-wave-c developing toward 85-93k"
  -> same shape; invalidation = the A low, which breaks the count.
```

There is no static geometric rule that separates "the model mislabelled the
levels" from "the model is describing a B wave", because the two are
observationally identical. Imposing one would force the model to distort valid
Elliott Wave structure — strictly worse than the inconsistency it was meant to
remove. **Do not add it.**

What survives is narrower and is a *scoring* concern, not a model defect: 4 of
105 scenarios put **both** levels on the same side of spot, where the level race
has no contest — price crosses the nearer level first and the further one
second, whichever way the count was going. `backtest_scenarios.py` now tags
these (`same_side`), reports them in the outcomes banner, and drops them from the
symmetric-races subset, which previously admitted them: `asymmetry` is a pure
distance ratio, so `spot 100 / confirm 90 / invalidate 80` scores 2.0x and slid
under a 1.5x threshold despite not being a race at all. No headline figure in §2
moves — the single same-side scenario in the BTCUSD sweep already failed the
ratio test — so this is a guard against future runs, not a restatement.

`CLAUDE_CLI_EFFORT` stays `low` ([src/config.py](../src/config.py)).

---

## 4. Does withholding sentiment change the analysis?

Paired A/B on 4 dates, plus a same-config control arm:

```
                              dir flips   median |Δ| levels
blind vs blind  (CONTROL)         0/4              18.1%
blind vs as_of  (TREATMENT)       2/4              21.5%
```

Level movement under treatment is **1.19x** the control — i.e. essentially all
of it is run-to-run noise, not sentiment. The one clean separation is direction:
0/4 flips from re-running alone vs 2/4 with sentiment added. n=4, Fisher's exact
≈ 0.43 — a hint, not a result.

The `as_of` arm demonstrably *uses* the data (16–38 mentions per run vs 0), so
this is not a plumbing failure.

---

## 5. What these results do NOT show

- **None of the 14 cutoffs were genuinely blind.** Sonnet 5's training cutoff is
  Jan 2026; 10 of 14 had their entire 180-day outcome window inside training
  data, 4 partially. Anonymisation failed — the model said "BTC" seven times
  with the name stripped, identifying the asset from the price series.
  *This makes the negative result stronger, not weaker*: leakage inflates
  apparent skill, and none was found. It does mean the two mild positives
  (+3pp targets, p≈0.07 on major turns) must be discounted further.
- **The sweep measured a weaker system than runs live.** It was
  price-and-volume only, cold-started (no prior theses), four timeframes, no
  signals call. The live pipeline has all of that plus ~40 sentiment fields.
- **One symbol, one regime.**

---

## 6. What a valid test needs, and why it is currently sample-limited

Two constraints converge:

```
sentiment cache starts     2026-02-28   (OKX/Bybit 180-day hard cap)
Sonnet 5 training cutoff   2026-01-31
=> valid cutoffs begin     2026-02-28

 90d forward window ->  3 monthly / 13 weekly samples
180d forward window ->  effectively zero
```

A backtest that is both genuinely blind and sentiment-complete currently holds
~3–4 monthly cutoffs per symbol. The earlier sweep's dates can never be
repaired — they predate the cache.

**The window grows a month every month.** Accumulating as-of runs forward is
more productive than mining backward, and the cache needs periodic rebuilds
(`python build_sentiment_history.py`) to stay current.

> **2026-08-31 — the cache floor is now load-bearing, and rebuilds preserve it.**
> The cache covers **2026-02-23 → 2026-08-31** (190 dates; the pre-02-28 head is
> macro-only, crypto starts 02-28 as before). Two ways a naive rebuild used to
> destroy data, both now fixed by merging instead of overwriting:
>
> - The exchange windows are a *rolling* 180-day cap, so a rebuild gained days
>   at the tail and dropped the same number off the head — permanently, since no
>   API will re-serve them. Rebuilding on 08-31 would have moved the floor to
>   03-04 and thrown away the earliest four valid cutoff days.
> - Individual fetches fail transiently and a failed fetch is indistinguishable
>   from an empty field at write time. Two real runs minutes apart: the first
>   lost `gold` (yfinance "possibly delisted") and `ls_ratio` (Bybit read
>   timeout), the second recovered both and lost `dxy` instead. It is a
>   different random symbol every run. Overwriting turned a 3-second network
>   blip into the deletion of a 180-day series.
>
> `build_sentiment_history.py` now unions dates and lets a fresh non-null
> reading win without letting a missing one erase a stored one; it warns when a
> run fetches fewer days than the cache already holds. Guarded by
> `test_sentiment_history.py`. **Rebuild often — the floor only holds for dates
> already captured.**

---

## 7. Method notes worth keeping

- **Scenarios within a run are not independent.** Mirrored pairs share one level
  pair inverted — the same binary event scored twice. `mark_coupled()` keeps one
  representative per cluster; without it, n roughly doubles and calibration
  distorts.
- **`probability_pct` answers "which count is correct", not "will confirmation
  be tagged first".** Scoring every scenario against the level race penalises a
  5% count for having a nearby level. The lead-scenario view is where claim and
  proxy line up.
- **yfinance periods are relative to today.** Truncating at an old as-of date
  silently starves the fine timeframes — 1D at `"1y"` gave *zero* bars for a
  2025-08-01 cutoff and 35 of 60 for 2025-09-30. The backtest profile
  deliberately over-sizes its periods, and `run_historical_analysis` aborts a
  date whose frames fall short.
- **Coarse-only profiles produce unscoreable scenarios.** A 3M/1M/1W run left
  two of three scenarios with their nearest level 27%+ away, unresolved after
  180 days. `1D` is in the backtest profile for that reason.
