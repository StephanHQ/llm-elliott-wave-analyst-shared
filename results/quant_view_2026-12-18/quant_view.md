# The quant view, 18 Dec 2026

Made by `quant_view.py` from the live record and the fixed hourly price snapshot, with the same scorer as every other number in this repo. Offline and deterministic: rerun it to get the same output. Inputs:
- live signals from 2026-08-17 to 2026-11-30; prices up to 2026-12-17 11:14 UTC;
- the record's trades.jsonl files (SHA-256): BTCUSD `d33d29eaed78`, SPXUSD `facdfb9d9a6e`, XAUUSD `06ff703c59e9`;
- the price snapshot (canonical SHA-256): BTCUSD `afadb3dd38ee`, SPXUSD `747c93f02c6c`, XAUUSD `9c28e5c6094b`.

58 signals, all issued; every one has a mirror image (58). Every trade, signal and mirror image is in `trades.csv`.

## 1. Portfolio view: every trade risks 1% of the starting capital

A trade's result is booked on the UTC day it closed, so a loss inside a trade that is still open does not show in the drawdown (each trade's worst point while open, `mae_r`, is in `trades.csv`). Not compounded. Sharpe on calendar days (daily result, x sqrt(365)).

| Signals | Trades | Total | Per year | Worst drawdown | Sharpe | Worst day | Most trades open | Most risk open | Days with a trade open |
|---|---|---|---|---|---|---|---|---|---|
| All signals | 30 | +25.03% | +74.30% | 2.61% (to 2026-09-21) | 1.95 | -2.13% | 6 | 5.00% | 54% |
| All signals, without the largest trade | 29 | +6.65% | +19.70% | 3.08% (to 2026-09-21) | 1.35 | -2.13% | 6 | 5.00% | 54% |
| Signals that pass today's checks | 22 | +22.08% | +65.50% | 2.56% (to 2026-10-24) | 1.73 | -1.47% | 4 | 4.00% | 51% |

## 2. Buy and hold over the same days

From the last close of the first signal's day to the last close in the snapshot; daily closes (days without trading carry the last close), Sharpe on calendar days like the portfolio view.

| Market | Change | Worst drawdown | Sharpe |
|---|---|---|---|
| Bitcoin | -29.00% | 50.31% | -1.5 |
| S&P 500 | -10.02% | 11.84% | -1.61 |
| Gold | -17.50% | 25.79% | -2.03 |
| Equal weight of the three | -18.27% | 26.88% | -2.06 |

## 3. Simple rules on the same signals

Each rule takes every signal in its own direction: the real trade when it agrees with the signal, else the signal's mirror image (the same distances on the other side of the price), scored the same way. So only the choice of direction differs. The trend is the price change over the 10 or 30 calendar days before the signal, from bars finished by then.

| Rule | Trades | Won | Total | Without the largest | Bitcoin | S&P 500 | Gold |
|---|---|---|---|---|---|---|---|
| The system, as it ran | 30 | 15 | +25.03R | +6.65R | +16.70R | -0.01R | +8.34R |
| Always long | 36 | 10 | +0.50R | -17.88R | +13.02R | -4.77R | -7.75R |
| Always short | 34 | 15 | +5.68R | +1.08R | -1.88R | -1.03R | +8.59R |
| Follow the 10-day trend | 32 | 9 | -8.89R | -13.45R | -2.79R | -7.47R | +1.37R |
| Follow the 30-day trend | 32 | 10 | -11.01R | -15.57R | -5.49R | -5.38R | -0.14R |

The system's closed trades with and against the trend:

| Trend | With the trend: trades, total | Against it: trades, total |
|---|---|---|
| 10 days | 13, +2.28R | 17, +22.75R |
| 30 days | 15, -2.12R | 15, +27.15R |

## 4. Statistics on the average trade

95% range: the middle 95% of averages from trades drawn with replacement (100,000 draws, seed 20261218). Trades needed: to tell an average this big from zero (one-sided 5%, 80% power), if the average and spread stay as they are; a smaller true average needs more. One very large trade makes these normal-based figures rough.

| Signals | Trades | Average | 95% range | Draws at or below 0 | t | Trades needed | Weeks at the rate so far |
|---|---|---|---|---|---|---|---|
| All signals | 30 | +0.83R | -0.16R to +2.31R | 7.3% | 1.26 | 118 | 59 |
| All signals, without the largest trade | 29 | +0.23R | -0.29R to +0.79R | 20.7% | 0.82 | 269 | 138 |
| Signals that pass today's checks | 22 | +1.00R | -0.33R to +2.98R | 11.5% | 1.12 | 110 | 75 |
| Same, without the largest trade | 21 | +0.18R | -0.48R to +0.92R | 32.5% | 0.48 | 571 | 404 |

## 5. How a trade is played (src/backtest.py)

- Hourly bars in UTC; a signal is played from the first bar that starts at or after the moment it was issued, on bars finished by the snapshot's end.
- Entry: limit orders at the signal's entry levels (a pullback), a stop order at its break level (a breakout), or the next bar's open (at market). A limit fills at its price or better and a stop order at its price or worse; when a bar opens beyond the order, at that open.
- The entry order is good for the signal's validity (default 24h for intraday, 14d for swing; a bar must end by then), and is cancelled when price touches the stop before it fills. A signal that repeats an earlier one counts once.
- 1R is the risk of the full plan: every entry order filled at its price, then stopped.
- Stop before target: when one hourly bar reaches both, the stop counts. A bar that opens beyond the stop exits at that open.
- Exits at targets 1, 2, 3: 40%, 35%, 25% of the position, at the target price. After the first target the stop trails 1.5 x ATR(14) of the 4-hour bars before the fill behind the best price (0.75 x risk without 15 such bars), never below the entry.
- At most 2000 hours after the signal.
- Costs for a round trip, taken off every trade: BTCUSD 0.1% of the price; SPXUSD 0.5 points; XAUUSD 0.3 points. No other slippage than the gaps above.

Cross-check against `handoff/2026-12-18/tools/final/final_numbers.json`: the system's totals agree.
