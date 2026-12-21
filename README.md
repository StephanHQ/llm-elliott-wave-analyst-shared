# LLM Elliott Wave Analyst

An AI system that reads the Elliott wave structure of Bitcoin, the S&P 500 and gold and turns it into trade plans:
an entry zone, a stop, targets and a time limit. Claude does the analysis. It ran about once a week from August to
November 2026 and still runs every Monday on my Mac.

**On this page:** [Results so far](#results-so-far-18-dec-2026) · [How it reads the waves](#how-it-reads-the-waves) · [What it trades](#what-it-trades) · [An example of Claude's answer](#an-example-of-claudes-answer) · [Where it stands](#where-it-stands) · [For quants](#for-quants)

## Results so far (18 Dec 2026)

**In short: the live signals made +25R after costs in four months, while Bitcoin, the S&P 500 and gold all fell. With 30 trades this is a promising start, not yet proof.**

**What was measured:**
- **Signals:** every live signal from 17 Aug to 30 Nov 2026: 15 Bitcoin runs, and 9 runs each for the S&P 500 and
  gold.
- **Trades:** 58 signals were issued, and 30 of them reached their entry and became trades. The rest expired,
  repeated an earlier signal or were invalid.
- **Prices:** each trade was played through on real hourly prices up to 17 Dec 2026, after trading costs.
- **1R** is the amount the trade plan risks (entry to stop), so +25R means 25 times that amount.

| Group | Trades | Won | Result |
|---|---|---|---|
| All signals | 30 | 15 | +25.03R |
| All signals, without the single largest trade | 29 | 14 | +6.65R |
| Signals that pass today's checks | 22 | 9 | +22.08R (+3.70R without the largest trade) |
| Bitcoin | 15 | 6 | +16.70R (-1.68R without its largest trade) |
| S&P 500 | 8 | 2 | -0.01R |
| Gold | 7 | 7 | +8.34R |

What to keep in mind:

- **A large share comes from one trade.** A Bitcoin long of 18 Aug made +18.38R, almost three quarters of the total.
- **August was the strongest month.** Trades that closed in August made +17.85R. September to mid-December together
  made +7.18R.
- **The coin-flip test.** Each signal was also traded as its mirror image: the same distances in the opposite
  direction. A coin then picked the real trade or its mirror for every signal. The table shows the share of coin
  outcomes that did as well as the real signals:

  | Group | Share as good as the real result |
  |---|---|
  | All signals | 1.5% |
  | All signals, without the largest trade | 3.1% |
  | Signals that pass today's checks | 5.2% |
  | Same, without the largest trade | 10.4% |

  Below about 5% is usually read as unlikely to be luck. Two of the four groups pass that line, and a third is just above it. Testing
  several groups also makes a single pass weaker.
- **Gold won 7 of 7.** 6 of them were shorts while gold fell 21.6% (27 Aug to 30 Nov), so shorting every gold signal would have made about the same (+8.59R against +8.34R). A rule that follows the 10- or 30-day trend did
  worse on the same signals (see "For quants" below).
- **On past data the model's picks beat chance.** On 14 past Bitcoin dates, the wave count the model rated most likely beat a random pick. A simple rule that only looks at how far each count's price levels are from the market did better still.
- **The model version wasn't fixed during the period,** so these results mix versions.
  The code on main now pins one version.

**Next step:** more weeks of live signals, made with frozen rules, sealed when issued and scored
the same way (see "For quants" below).

**Where the details are:**
- The full tables and the method:
  [handoff/2026-12-18/tools/final/final_numbers.md](handoff/2026-12-18/tools/final/final_numbers.md).
- The portfolio view, the simple rules and the statistics:
  [results/quant_view_2026-12-18/quant_view.md](results/quant_view_2026-12-18/quant_view.md).
- The raw record, and how to continue on another computer:
  [handoff/2026-12-18/README.md](handoff/2026-12-18/README.md).

## How it reads the waves

Claude uses the classic Elliott wave model, and it has to show its work:

- **Five waves with the trend, three against it.** A move in the direction of the larger trend runs in five waves, 1-2-3-4-5. Waves 1, 3 and 5 push, waves 2 and 4 correct. A correction against the trend runs in three waves, A-B-C.
- **Waves within waves.** Every wave is made of smaller waves of the same kind. Their size is called the degree, from Supercycle and Cycle (years) down to Minuette and Subminuette (hours). Labels such as I, i, (i) and [i] mark different degrees.
- **Three rules that never bend.** Wave 2 never goes beyond the start of wave 1. Wave 3 is never the shortest of waves 1, 3 and 5. Wave 4 never enters the price range of wave 1, except in a diagonal. A count that breaks one of them gets 0%.
- **Corrections have names.** Claude must name the shape: zigzag (5-3-5), flat (3-3-5), expanded flat, triangle (3-3-3-3-3) or a combination (W-X-Y). "A correction is happening" is not enough.
- **Fibonacci ratios link the waves.** Claude shows the math, for example "wave 3 = 1.618 × wave 1" or "wave C = 1.0 × wave A".
- **Each wave has its character.** A third wave is strong, with high volume. A fifth shows divergences and fading momentum. A second wave is sharp and scary, a fourth sideways and complex.
- **Never just one count.** Claude gives two to four competing counts, with probabilities that add up to 100%. At least one must question the degree of the main count, for example: this is not the top of the bull market, only the end of wave 3. The reason, in the prompt's words: the market's biggest surprises come from degree miscounts, not pattern miscounts.
- **From large to small.** Claude works through the timeframes one call at a time, from the quarterly chart down: 3M, 1M, 1W, 1D, 4H and 30m. Each step has to fit the larger waves above it. A seventh call turns the finished count into trade plans.
- **Other tools may support the count, but never replace it.** Volume, market structure (break of structure, change of character), Wyckoff, chart patterns and the mood of the market can confirm or challenge a count.

Claude reads prices and volume as numbers, not as a picture. It also gets some market mood data and its own last analysis. It is told to drop a count the market has broken, and never to defend it.

## What it trades

The idea: enter where a correction is likely to end, and ride the next wave of the larger move.

- **The typical trade** buys or sells the end of a wave 2, 4 or B, to catch wave 3, 5 or C. The entry is split into two or three limit orders at Fibonacci retracements of the last wave: 38.2%, 50%, 61.8%, sometimes 78.6%.
- **The stop sits where the count is wrong.** For an entry at the end of wave 2, that is just beyond the start of wave 1. If the stop is hit, the count was wrong.
- **The targets are Fibonacci extensions,** for example 1.0 and 1.618 times the last wave. The plan also says how much to close at each target and where to move the stop.
- **At least 3 to 1.** The reward is measured from the middle of the entry zone to the average target, the risk from the middle to the stop. Below 3 to 1, there is no trade.
- **Two horizons.** A swing plan runs for days to weeks (valid 7 to 30 days), an intraday plan for hours (valid 8 to 48 hours). They must trade different waves, and they may point in opposite directions. "No trade" is always allowed.
- **Two other ways in.** When the count could still go either way, Claude can wait until price breaks a level that confirms the next wave. When a correction is almost finished, it can enter at market. If the count is unclear, an entry from smart-money concepts (a point of interest, a market structure shift and a fair value gap) is the fallback.

**What it did in practice** (the 58 live signals from August to November 2026):
- 50 were limit orders at Fibonacci retracements, 4 waited for a break, 3 entered at market, and 1 used the smart-money fallback.
- 49 traded with the larger move. The other 9 traded the C leg of a correction against it.
- 37 were swing plans and 21 intraday plans.

## An example of Claude's answer

On 14 September 2026 gold stood at 4,370. Claude's main count, at 80%: gold is in a large correction, Supercycle wave (II), after its rise from 1,615 in 2022 to 5,586 in January 2026. Wave C of that correction is falling, and inside it a third wave down has begun. Two other counts got the rest: the fall is only a fourth wave inside a larger rise (12%), or the correction is an expanded flat that first rises to about 4,966 (8%).

![Gold short of 14 September 2026: Claude's wave count, the entry zone, the stop and the targets](docs/images/gold_short_2026-09-14.png)

Each of the seven calls answers in JSON, and the program joins them into one answer per run. This is that answer, shortened: long texts are cut (…), the two other counts are reduced to their headline, and the intraday plan is left out.

```json
{
  "market_structure_read": {
    "highest_tf_wave_read": "The 3M chart of XAUUSD frames a completed multi-year Cycle-degree impulse from the 2022-Q4 low of 1615.1 into the 2026-Q1 blowoff terminal at 5586.2 — a 3971.1-point advance across 13 quarters. …",
    "mid_tf_wave_read": "…",
    "lowest_tf_wave_read": "…",
    "cross_tf_coherence": "aligned"
  },
  "scenarios": [
    {
      "scenario_id": "A",
      "label": "Supercycle (II)-C Minute iii — Subminuette (iii) of Minuette (iii) Engaged, Targets 4336/4299",
      "probability_pct": 80,
      "direction_bias": "BEARISH",
      "key_levels": {"invalidation": 4444.9, "confirmation": 4384.9},
      "wave_count": {
        "wave_position_detail": "… From Minuette (ii) terminal 4444.9 (2026-09-11 09:30, vol climax 32,216 on preceding 08:30 bar), Subminuette (i) impulsed down 60.0pts to 4384.9 (2026-09-11 15:30) as a clean five …",
        "pattern_type": "Impulse (5-wave) — Subminuette sub-structure of Minuette (iii)",
        "degree": "Subminuette",
        "wave_completion_pct": 35,
        "fibonacci_targets": [
          "Subminuette (iii) = 1.0×(i) from 4396.8: 4396.8 − 60.0 = 4336.8",
          "Subminuette (iii) = 1.618×(i) from 4396.8: 4396.8 − 97.1 = 4299.7"
        ],
        "ew_rule_violations": "none",
        "wave_pivots": [
          {"label": "0", "price": 1615.1, "date": "2022-12-31"},
          {"label": "I", "price": 5586.2, "date": "2026-01-26"},
          {"label": "A", "price": 3962.5, "date": "2026-06-29"},
          {"label": "B", "price": 4670.9, "date": "2026-08-24"},
          {"label": "i", "price": 4292.2, "date": "2026-09-02"},
          {"label": "ii", "price": 4558.5, "date": "2026-09-03"},
          {"label": "(i)", "price": 4341.4, "date": "2026-09-10"},
          {"label": "(ii)", "price": 4444.9, "date": "2026-09-11 09:30"},
          {"label": "[i]", "price": 4384.9, "date": "2026-09-11 15:30"},
          {"label": "[ii]", "price": 4396.8, "date": "2026-09-13 22:30"}
        ]
      },
      "reasoning": "… (3) Subminuette (ii) retraced only 19.9% (to 4396.8) before rolling over — extremely shallow retrace is a hallmark of strong third-of-third setups …"
    },
    {"scenario_id": "B", "label": "Alternative Degree — Primary Wave 4 of Extended Cycle Impulse, Shallow ABC to 4070 then W5 to 6500+", "probability_pct": 12, "direction_bias": "NEUTRAL"},
    {"scenario_id": "C", "label": "Supercycle (II) Expanded Flat — B Still Building to 4966 Before Deep C", "probability_pct": 8, "direction_bias": "NEUTRAL"}
  ],
  "signals": [
    {
      "signal_id": "XAUUSD_swing_SHORT_20260914_A",
      "signal_type": "NEW",
      "trade_horizon": "swing",
      "trade_context": "trend_following",
      "direction": "SHORT",
      "scenario_ref": "A",
      "wave_label": "Minute Wave iii of Minor C of Supercycle (II) Zigzag — sell Minuette (ii) retrace into 4H supply",
      "entry_zone": [4424.33, 4475.57],
      "stop_loss": 4565.2,
      "targets": [
        {"price": 4227.8, "ext_ratio": "1.0"},
        {"price": 4093.63, "ext_ratio": "1.618"},
        {"price": 3883.0}
      ],
      "confidence": 76,
      "entry_trigger": {
        "entry_model": "ew_count_fib_retrace",
        "confirmation_levels": {
          "active_wave_label": "Minuette (i) of Minute iii",
          "active_wave_start_price": 4558.5,
          "active_wave_end_price": 4341.4,
          "wave_invalidation_price": 4558.5,
          "entry_levels": [
            {"price": 4424.33, "fib_ratio": "0.382", "size_pct": 0.5},
            {"price": 4449.95, "fib_ratio": "0.5", "size_pct": 0.3},
            {"price": 4475.57, "fib_ratio": "0.618", "size_pct": 0.2}
          ],
          "alternate_count_caution_price": 4497.0,
          "alternate_count_description": "Scenario C expanded flat B still extending toward 4966; or Minuette (ii) morphs into complex correction pushing to 4520-4558."
        }
      },
      "validity": "14d",
      "trade_management": "Scale in 50/30/20 at 4424/4450/4476. After T1 (4227.8) move stop to 4444.9 (Minuette ii). After T2 (4093.6) trail to 4227. Reduce 40% on 4H close above 4497. Partials: 40% T1, 40% T2, 20% runner T3 3883."
    }
  ]
}
```

**What the parts mean:**
- **`scenarios`** are the competing counts. `wave_pivots` is the main count as a list of turning points with price and date: the 2022 low (0), the top of Supercycle wave (I) in January 2026, waves A and B of the correction, then the waves inside C, down to the hour. The program draws the charts from it. `ew_rule_violations` must say "none" or name the broken rule.
- **`signals`** are the trade plans, each tied to a count by `scenario_ref`. `wave_label` names the wave the plan trades: here, sell the bounce after the first leg of a third wave down.
- **`entry_levels`** are three limit orders at 38.2%, 50% and 61.8% of that first leg (4,558.5 to 4,341.4), for 50%, 30% and 20% of the position.
- **`wave_invalidation_price`:** above 4,558.5 the count is wrong, so the stop sits just above it, at 4,565.2.
- **`targets`:** 1.0 and 1.618 times the first leg, measured down from 4,444.9, and a third target further down. From the middle of the entry zone to the average target, the plan offers 3.3 to 1.
- **`alternate_count_caution_price`:** above 4,497 the other count gains weight, and the plan cuts the position by 40%.

Claude writes the plan, and the program checks it. It recalculates every Fibonacci price from the wave and the ratio that Claude names (in this plan no price had to be corrected). It also checks that stop, entries and targets are in the right order, that no entry lies beyond the invalidation, and the 3-to-1 rule. Some of these checks were added after the live runs, which is why the results above show both all signals and the ones that pass today's checks.

**What happened:** only the first order filled, on 18 September. Gold reached the first target on 28 September, and the trailing stop closed the rest the next day at 4,207.4: +0.85R. A typical winner: 15 of the 30 trades won.

## Where it stands

It still runs every Monday on my Mac. From 21 December 2026 it uses the frozen rules described under "What would settle it" below. The first results are positive (see above). Confirming them takes about 120 trades or more, so one to almost three years of weekly runs. I keep it running, but I'm not extending it for now.

**What a run costs:** I use my Claude subscription instead of the paid API, so single runs aren't billed. The log
still records what they would have cost at API prices: about $6 per market at first, and about $2 after I made the
model's answers shorter. With the Opus model it uses now, it would be about $4.50.

## For quants

Every number here can be rerun from this repo, offline and without any model calls:

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python quant_view.py        # writes results/quant_view_2026-12-18/
.venv/bin/python test_quant_view.py   # known-answer checks of its building blocks
```

**Start here:**
- [trades.csv](results/quant_view_2026-12-18/trades.csv) lists all 58 live signals. Each row has:
  - its fill, exit, R before and after costs;
  - its best and worst point while open (`mfe_r`, `mae_r`);
  - the trend before it;
  - its mirror image's result.
- [quant_view.md](results/quant_view_2026-12-18/quant_view.md) has the tables below in full, and the exact rules of
  play: fills, stop before target in the same bar, exits, costs.

**Portfolio view:**
- **The setup:** every trade risks 1% of the starting capital. A result is booked on the day the trade closes, and
  nothing is compounded.
- **All signals:** +25.0% from 17 Aug to 17 Dec 2026, worst drawdown 2.6%, Sharpe 1.95 on calendar days.
- **Without the largest trade:** +6.7%, Sharpe 1.35.
- **Open at once:** at most 6 trades, 5% of capital at risk.
- **Booking at exit flatters these figures.** It hides the swings inside open trades, so the drawdown and the
  Sharpe ratio both look better than they were.
- **Buy and hold lost money over the same days:** Bitcoin -29% (with a 50% drop from its high), the S&P 500 -10%
  and gold -17.5%.

**Simple rules on the same signals.** Each rule keeps the same entries, stops and targets, and only the direction
can differ. Where a rule disagrees with a signal, it takes the signal's mirror image.

| Rule | Trades | Total | Gold alone |
|---|---|---|---|
| The system, as it ran | 30 | +25.03R | +8.34R |
| Always long | 36 | +0.50R | -7.75R |
| Always short | 34 | +5.68R | +8.59R |
| Follow the 10-day trend | 32 | -8.89R | +1.37R |
| Follow the 30-day trend | 32 | -11.01R | -0.14R |

Most of the system's result came from trades against the 30-day trend: 15 trades made +27.15R, and the 15 trades
with the trend made -2.12R. Even without the largest trade (a long against the trend), the trades against the trend
made +8.77R.

**The average trade:**
- **All trades:** +0.83R, with a 95% bootstrap range of -0.16R to +2.31R (t = 1.26).
- **Without the largest trade:** +0.23R, range -0.29R to +0.79R.
- **Trades needed:** about 120 trades to tell an average like this from zero (one-sided 5%, 80% power), or about
  270 without the largest trade. At about 2 trades a week, that is roughly 60 to 140 weeks (1 to 2.7 years).
- **The coin-flip test gives a smaller share (1.5%) than the plain average does (7.3% of draws at or below zero).**
  It compares each trade with its own mirror image, so the market's common moves cancel out.

**What was tried.** This list is for judging multiple testing:
- **The signals:** they came from one system as it ran. Its prompt text changed once, and the Claude model version
  was not fixed.
- **Choices made after the results were known:** the scorer's fixes, and the checks behind "signals that pass
  today's checks" (written on 17 Dec). Treat that group as in-sample.
- **Scoring:** as built, plus three other entry rules shown as a sensitivity check.
- **Groups shown:** all signals, signals that pass the checks, and each market, horizon and entry type.
- **Comparisons:** the coin flip, always long, always short, and the 10- and 30-day trend. They were chosen on
  18 Dec before computing them, and all of them are shown.

**Known limits:**
- **No outside proof of timing.** The live record went into git on 18 Dec 2026, after the outcomes. The files
  carry their own times, but nothing outside this computer confirms them.
- **The price data:** hourly bars from Yahoo Finance:
  - Bitcoin spot (BTC-USD);
  - the S&P 500 cash index (^GSPC), regular hours only, which can't be traded as such;
  - front-month gold futures (GC=F), whose roll can show as a jump.
- **Costs:** fixed per market, with no financing costs and no slippage beyond price gaps.
- **Hindsight in the model:** the tests on past dates (Test 1, and the monthly runs on past data) may be helped by
  what the model learned about those dates in training. Only the live signals are free of that.
- **A small sample:** 30 trades, one of them +18.4R, mostly in one month, while all three markets fell.

**What would settle it** is a forward test:
- freeze the rules: the code on main from 18 Dec 2026, with prompt version 2026-12-18, the pinned Claude model and
  today's checks;
- seal each Monday's signals when they're issued, by publishing them or sending them to the reviewers before the
  week starts;
- score them with `quant_view.py` against the same simple rules.

The weekly runs on these rules start on 21 December 2026, but the signals aren't sealed yet, so the forward test hasn't started.

## About this copy

This repository is a public copy of the project as of 21 December 2026, without its change history. Commit numbers mentioned in the documents refer to that history.
