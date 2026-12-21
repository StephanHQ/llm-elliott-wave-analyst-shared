# Final numbers, 2026-12-17 snapshot

Code: release-fixes 1a1972c. Prices: the fixed snapshot (hourly, to 2026-12-17T11:14 UTC). 1R = the risk of the signal's full plan: every entry order filled at its price, then stopped. Net = after trading costs. Only closed trades count; every trade counts 1R, whatever else was open at the time.

## Live signals, 17 Aug to 30 Nov 2026

58 stored rows, 58 issued as trades, 0 rejected when made. Issued: filled 30, repeat 5, expired 19, invalid_geometry 3, invalidated 1.

| Group | Trades | Won | Net total | Gross total | Costs | Mean | Median | Profit factor | Avg win | Avg loss | Without the largest |
|---|---|---|---|---|---|---|---|---|---|---|---|
| All issued | 30 | 15 (50%) | +25.03R | +26.91R | 1.88R | +0.83R | -0.23R | 2.72 | +2.64R | -0.97R | +6.65R |
| Issued and passing today's checks | 22 | 9 (41%) | +22.08R | +23.79R | 1.71R | +1.00R | -0.71R | 2.74 | +3.86R | -0.98R | +3.70R |
| Failing today's checks (shadow trades) | 8 | 6 (75%) | +2.95R | +3.12R | 0.17R | +0.37R | +0.44R | 2.58 | +0.80R | -0.94R | +1.07R |
| BTCUSD | 15 | 6 (40%) | +16.70R | +18.47R | 1.77R | +1.11R | -1.04R | 2.75 | +4.37R | -1.06R | -1.68R |
| SPXUSD | 8 | 2 (25%) | -0.01R | +0.08R | 0.09R | -0.00R | -0.77R | 1.00 | +2.51R | -0.84R | -3.16R |
| XAUUSD | 7 | 7 (100%) | +8.34R | +8.36R | 0.02R | +1.19R | +1.01R | n/a | +1.19R | n/a | +6.20R |
| Horizon intraday | 11 | 7 (64%) | +2.41R | +3.51R | 1.10R | +0.22R | +0.27R | 1.57 | +0.95R | -1.06R | +0.53R |
| Horizon swing | 19 | 8 (42%) | +22.62R | +23.40R | 0.78R | +1.19R | -0.73R | 3.19 | +4.12R | -0.94R | +4.24R |
| Entry breakout | 2 | 1 (50%) | -0.15R | -0.07R | 0.08R | -0.08R | -0.08R | 0.86 | +0.89R | -1.04R | -1.04R |
| Entry market | 3 | 3 (100%) | +6.26R | +6.54R | 0.28R | +2.09R | +1.88R | n/a | +2.09R | n/a | +3.11R |
| Entry pullback | 25 | 11 (44%) | +18.92R | +20.44R | 1.52R | +0.76R | -0.70R | 2.40 | +2.95R | -0.97R | +0.54R |

All issued, in the order trades closed: ends at +25.03R; largest drop from a high 3.33R (2026-09-09 to 2026-09-21); longest run of losing trades 4 (-3.33R, 2026-09-15 to 2026-09-21).

Passing checks, in the order trades closed: ends at +22.08R; largest drop from a high 3.14R (2026-10-19 to 2026-10-24); longest run of losing trades 3 (-3.14R, 2026-10-20 to 2026-10-24).

By month the trade closed (all issued): 2026-08 7 trades +17.85R; 2026-09 10 trades +3.66R; 2026-10 8 trades -0.85R; 2026-11 3 trades +4.44R; 2026-12 2 trades -0.07R.

## Coin-flip test (live signals, as built)

Each signal is also scored as its mirror image, the same trade in the other direction. A coin picks the real trade or its twin; the table compares the real total with all combinations the coins can give (exact). Per signal is one coin per signal; per market-day is one coin for all signals of a market on one day, which is stricter. It tests the direction against a coin, not against following the trend.

| Group | Real total | Coin mean | Coin 5%-95% | Share of coins >= real, per signal | Same, one coin per market-day |
|---|---|---|---|---|---|
| All issued | +25.03R | +3.09R | -15.19R to +21.37R | 1.5% | 3.0% |
| All issued, without the largest | +6.65R | -5.45R | -16.17R to +5.28R | 3.1% | 4.3% |
| Passing checks | +22.08R | +4.48R | -13.25R to +22.21R | 5.2% | 7.4% |
| Passing checks, without the largest | +3.70R | -4.05R | -14.05R to +5.94R | 10.4% | 10.9% |
| BTCUSD | +16.70R | +5.57R | -10.77R to +21.91R | 20.1% | 24.9% |
| SPXUSD | -0.01R | -2.90R | -7.64R to +1.84R | 17.5% | 33.2% |
| XAUUSD | +8.34R | +0.42R | -4.90R to +5.74R | 0.4% | 0.2% |

The largest trade left out: BTCUSD-20260818T0834/BTCUSD_SWING_LONG_20260818_A (+18.38R).

## Sensitivity: the two entry rules a reader could choose differently

| Settings | Trades | Net total | Without the largest | Passing checks: trades, net | Coin share >= real, per market-day (all issued) | Orders moved | Results changed |
|---|---|---|---|---|---|---|---|
| as built: entry levels, break level | 30 | +25.03R | +6.65R | 22, +22.08R | 3.0% | - | - |
| pullbacks: one order at the zone middle | 21 | +19.88R | +2.56R | 17, +17.52R | 4.5% | 28 | 16 |
| breakouts: stop order at the zone edge | 30 | +25.03R | +6.65R | 22, +22.08R | 3.1% | 3 | 0 |
| both changes | 21 | +19.88R | +2.56R | 17, +17.52R | 4.6% | 31 | 16 |

pullbacks: one order at the zone middle, orders moved without changing the result: BTCUSD-20260818T1053/BTCUSD_SWING_LONG_20260818_A (pullback) 64091.9959 -> 64103.935, repeat; BTCUSD-20260826T2042/BTCUSD_SWING_LONG_20260826_A (pullback) 71057.905 -> 71730.805, expired; BTCUSD-20260826T2107/BTCUSD_SWING_LONG_20260826_A_v2 (pullback) 71057.905 -> 71730.805, expired; BTCUSD-20260826T2137/BTCUSD_SWING_LONG_20260826_A_v3 (pullback) 71057.905 -> 71730.805, repeat; BTCUSD-20260826T2153/BTCUSD_SWING_LONG_20260827_A_v4 (pullback) 71057.905 -> 71730.805, repeat; BTCUSD-20260826T2204/BTCUSD_SWING_LONG_20260827_A (pullback) 71057.905 -> 71730.805, repeat; BTCUSD-20260826T2211/BTCUSD_SWING_LONG_20260827_A (pullback) 68803.465 -> 69496.65, expired; BTCUSD-20260827T0348/BTCUSD_SWING_LONG_20260827_A (pullback) 68803.465 -> 69496.65, repeat; BTCUSD-20260907T0600/BTCUSD_SWING_LONG_20260907_A (pullback) 69281.815 -> 70004.98999999999, expired; BTCUSD-20260914T0530/BTCUSD_INTRADAY_LONG_20260914_A (pullback) 76989.214 -> 77006.57, expired; SPXUSD-20260914T0544/SPXUSD_intraday_SHORT_20260914_A (pullback) 7666.38 -> 7667.975, expired; XAUUSD-20260914T0553/XAUUSD_intraday_SHORT_20260914_A (pullback) 4420.456 -> 4423.48, expired; XAUUSD-20260928T0454/XAUUSD_swing_SHORT_20260928_A (pullback) 4285.731 -> 4281.9, expired; XAUUSD-20261012T0500/XAUUSD_swing_SHORT_20261012_A (pullback) 4411.3505000000005 -> 4423.1, expired; XAUUSD-20261019T0550/XAUUSD_swing_SHORT_20261012_A (pullback) 4376.102000000001 -> 4383.935, expired.

pullbacks: one order at the zone middle: BTCUSD-20260817T1817/BTCUSD_SWING_LONG_20260817_A filled +0.90R -> expired n/a; BTCUSD-20260818T0834/BTCUSD_SWING_LONG_20260818_A filled +18.38R -> filled +17.32R; BTCUSD-20260928T0430/BTCUSD_INTRADAY_SHORT_20260928_A2 filled +0.27R -> expired n/a; BTCUSD-20261116T0644/BTCUSD_SWING_SHORT_20261116_A filled +4.56R -> filled +4.62R; SPXUSD-20260907T0658/SPXUSD_swing_SHORT_20260907_A filled -0.63R -> expired n/a; SPXUSD-20260914T0544/SPXUSD_swing_SHORT_20260914_A filled -0.82R -> invalidated n/a; SPXUSD-20260921T0442/SPXUSD_swing_SHORT_20260921_A filled -0.84R -> filled -0.87R; SPXUSD-20260928T0444/SPXUSD_swing_SHORT_20260928_A filled -1.00R -> filled -1.01R; SPXUSD-20261130T0643/SPXUSD_swing_SHORT_20261130_A filled -0.73R -> filled -0.84R; XAUUSD-20260827T0803/XAUUSD_swing_SHORT_20260827_A filled +2.07R -> expired n/a; XAUUSD-20260907T0710/XAUUSD_swing_SHORT_20260907_A filled +2.14R -> expired n/a; XAUUSD-20260907T0710/XAUUSD_intraday_SHORT_20260907_A filled +1.50R -> filled +3.42R; XAUUSD-20260914T0553/XAUUSD_swing_SHORT_20260914_A filled +0.85R -> expired n/a; XAUUSD-20260921T0456/XAUUSD_intraday_SHORT_20260921_A filled +0.16R -> expired n/a; XAUUSD-20261116T1348/XAUUSD_intraday_LONG_20261116_A filled +0.61R -> filled +0.64R; XAUUSD-20261130T0655/XAUUSD_intraday_SHORT_20261130_A filled +1.01R -> expired n/a.

breakouts: stop order at the zone edge, orders moved without changing the result: BTCUSD-20260822T1509/BTCUSD_SWING_LONG_20260822_A (breakout) 77321.91 -> 77322.0, filled; SPXUSD-20260827T0752/SPXUSD_intraday_SHORT_20260827_A (breakout) 7638.17 -> 7657.41, invalidated; SPXUSD-20260907T0658/SPXUSD_intraday_SHORT_20260907_A (breakout) 7706.99 -> 7715.31, expired.

both changes, orders moved without changing the result: BTCUSD-20260818T1053/BTCUSD_SWING_LONG_20260818_A (pullback) 64091.9959 -> 64103.935, repeat; BTCUSD-20260822T1509/BTCUSD_SWING_LONG_20260822_A (breakout) 77321.91 -> 77322.0, filled; BTCUSD-20260826T2042/BTCUSD_SWING_LONG_20260826_A (pullback) 71057.905 -> 71730.805, expired; BTCUSD-20260826T2107/BTCUSD_SWING_LONG_20260826_A_v2 (pullback) 71057.905 -> 71730.805, expired; BTCUSD-20260826T2137/BTCUSD_SWING_LONG_20260826_A_v3 (pullback) 71057.905 -> 71730.805, repeat; BTCUSD-20260826T2153/BTCUSD_SWING_LONG_20260827_A_v4 (pullback) 71057.905 -> 71730.805, repeat; BTCUSD-20260826T2204/BTCUSD_SWING_LONG_20260827_A (pullback) 71057.905 -> 71730.805, repeat; BTCUSD-20260826T2211/BTCUSD_SWING_LONG_20260827_A (pullback) 68803.465 -> 69496.65, expired; BTCUSD-20260827T0348/BTCUSD_SWING_LONG_20260827_A (pullback) 68803.465 -> 69496.65, repeat; BTCUSD-20260907T0600/BTCUSD_SWING_LONG_20260907_A (pullback) 69281.815 -> 70004.98999999999, expired; BTCUSD-20260914T0530/BTCUSD_INTRADAY_LONG_20260914_A (pullback) 76989.214 -> 77006.57, expired; SPXUSD-20260827T0752/SPXUSD_intraday_SHORT_20260827_A (breakout) 7638.17 -> 7657.41, invalidated; SPXUSD-20260907T0658/SPXUSD_intraday_SHORT_20260907_A (breakout) 7706.99 -> 7715.31, expired; SPXUSD-20260914T0544/SPXUSD_intraday_SHORT_20260914_A (pullback) 7666.38 -> 7667.975, expired; XAUUSD-20260914T0553/XAUUSD_intraday_SHORT_20260914_A (pullback) 4420.456 -> 4423.48, expired; XAUUSD-20260928T0454/XAUUSD_swing_SHORT_20260928_A (pullback) 4285.731 -> 4281.9, expired; XAUUSD-20261012T0500/XAUUSD_swing_SHORT_20261012_A (pullback) 4411.3505000000005 -> 4423.1, expired; XAUUSD-20261019T0550/XAUUSD_swing_SHORT_20261012_A (pullback) 4376.102000000001 -> 4383.935, expired.

both changes: BTCUSD-20260817T1817/BTCUSD_SWING_LONG_20260817_A filled +0.90R -> expired n/a; BTCUSD-20260818T0834/BTCUSD_SWING_LONG_20260818_A filled +18.38R -> filled +17.32R; BTCUSD-20260928T0430/BTCUSD_INTRADAY_SHORT_20260928_A2 filled +0.27R -> expired n/a; BTCUSD-20261116T0644/BTCUSD_SWING_SHORT_20261116_A filled +4.56R -> filled +4.62R; SPXUSD-20260907T0658/SPXUSD_swing_SHORT_20260907_A filled -0.63R -> expired n/a; SPXUSD-20260914T0544/SPXUSD_swing_SHORT_20260914_A filled -0.82R -> invalidated n/a; SPXUSD-20260921T0442/SPXUSD_swing_SHORT_20260921_A filled -0.84R -> filled -0.87R; SPXUSD-20260928T0444/SPXUSD_swing_SHORT_20260928_A filled -1.00R -> filled -1.01R; SPXUSD-20261130T0643/SPXUSD_swing_SHORT_20261130_A filled -0.73R -> filled -0.84R; XAUUSD-20260827T0803/XAUUSD_swing_SHORT_20260827_A filled +2.07R -> expired n/a; XAUUSD-20260907T0710/XAUUSD_swing_SHORT_20260907_A filled +2.14R -> expired n/a; XAUUSD-20260907T0710/XAUUSD_intraday_SHORT_20260907_A filled +1.50R -> filled +3.42R; XAUUSD-20260914T0553/XAUUSD_swing_SHORT_20260914_A filled +0.85R -> expired n/a; XAUUSD-20260921T0456/XAUUSD_intraday_SHORT_20260921_A filled +0.16R -> expired n/a; XAUUSD-20261116T1348/XAUUSD_intraday_LONG_20261116_A filled +0.61R -> filled +0.64R; XAUUSD-20261130T0655/XAUUSD_intraday_SHORT_20261130_A filled +1.01R -> expired n/a.

## The one withdrawn trade (follow-up 8)

BTCUSD-20260817T1817/BTCUSD_SWING_LONG_20260817_A: the model withdrew it at 2026-08-18T10:01Z (price 64134.7), but the withdrawal was never sent. It was 25% filled at 64029.64. As scored (kept, as delivered): +0.90R net. Closed at the withdrawal: about +0.01R net.

## Monthly as-of runs (the accumulate job, 1 Sep to 1 Dec 2026)

17 rows, 17 issued. Issued: filled 9, expired 3, open 2, invalidated 1, invalid_geometry 2.

| Group | Trades | Won | Net total | Gross total | Costs | Mean | Median | Profit factor | Avg win | Avg loss | Without the largest |
|---|---|---|---|---|---|---|---|---|---|---|---|
| All issued | 9 | 2 (22%) | +0.43R | +0.78R | 0.35R | +0.05R | -1.01R | 1.06 | +3.86R | -1.04R | -4.65R |
| Passing checks | 6 | 2 (33%) | +3.56R | +3.82R | 0.26R | +0.59R | -0.98R | 1.86 | +3.86R | -1.04R | -1.52R |

## Test 1: 14 past dates of BTC, 2024-2026

14 runs on 14 dates. Each run rates its wave counts; the count the market confirms first wins. Lower scores are better.

| Forecaster | Brier | Log |
|---|---|---|
| model, as stated | 0.465 | 0.804 |
| model, can-win only | 0.442 | 0.665 |
| fair game | 0.310 | 0.480 |
| closest level | 0.505 | 0.952 |
| uniform | 0.702 | 1.222 |

| Model (as stated) vs | Score | Model better on | p (model better) | p (baseline better) |
|---|---|---|---|---|
| fair game | brier | 3 of 14 | 0.938 | 0.062 |
| fair game | log | 3 of 14 | 0.995 | 0.005 |
| closest level | brier | 6 of 14 | 0.387 | 0.613 |
| closest level | log | 6 of 14 | 0.250 | 0.750 |
| uniform | brier | 10 of 14 | 0.012 | 0.988 |
| uniform | log | 11 of 14 | 0.003 | 0.997 |

The count rated highest was confirmed first 9 of 14 times; the model's own numbers expect 8.4, the fair game 8.7, picking at random 4.2 (p = 0.008 against random).
Shared credit (robustness): model Brier 0.292, fair game 0.170, uniform 0.226.

## Blind repeat runs (AB_blind, AB_blind2, HI_1, HI_2)

12 runs on 4 dates. Each run rates its wave counts; the count the market confirms first wins. Lower scores are better.

| Forecaster | Brier | Log |
|---|---|---|
| model, as stated | 0.767 | 1.310 |
| model, can-win only | 0.762 | 1.116 |
| fair game | 0.602 | 0.940 |
| closest level | 0.751 | 1.307 |
| uniform | 0.715 | 1.266 |

| Model (as stated) vs | Score | Model better on | p (model better) | p (baseline better) |
|---|---|---|---|---|
| fair game | brier | 0 of 4 | 1.000 | 0.062 |
| fair game | log | 0 of 4 | 1.000 | 0.062 |
| closest level | brier | 1 of 4 | 0.500 | 0.562 |
| closest level | log | 2 of 4 | 0.438 | 0.625 |
| uniform | brier | 2 of 4 | 0.562 | 0.500 |
| uniform | log | 2 of 4 | 0.562 | 0.500 |

The count rated highest was confirmed first 5 of 12 times; the model's own numbers expect 7.0, the fair game 6.3, picking at random 3.4 (p = 0.339 against random).
Shared credit (robustness): model Brier 0.668, fair game 0.371, uniform 0.576.
