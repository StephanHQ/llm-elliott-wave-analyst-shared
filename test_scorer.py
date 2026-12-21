#!/usr/bin/env python3
"""
test_scorer.py — known-answer checks for the paper-trade scorer (src/backtest.py)

Plain assertions, no test framework, no network. Every check builds a small
synthetic series of hourly bars, plays one or a few hand-made signals on it,
and compares the result with an answer worked out by hand in the comment
next to it. One numbered section per scorer fix.

Usage:
    python test_scorer.py
"""

import json
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import src.backtest as bt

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


# ── Building blocks ──────────────────────────────────────────────

UTC = timezone.utc


def t(s: str) -> pd.Timestamp:
    """'2026-02-01 02:00' -> tz-aware UTC timestamp."""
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


def signal(**kw) -> dict:
    """A trades.jsonl-shaped row. Defaults: a swing LONG pullback."""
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


def score(signals, prices, as_of):
    return bt.score_signals(signals, prices, as_of_utc=t(as_of))


# ═══════════════════════════════════════════════════════════════
# Fix 1 — every signal is played from its own time
# The old scorer downloaded yfinance period="60d", so a signal older than
# 60 days was played from the first bar of that window instead.
# ═══════════════════════════════════════════════════════════════

@section("1a. Play every signal from its own time (not from a 60-day window)")
def _fix1():
    # Signal 31 Jan, scored on 1 Jun (121 days later). Right after the signal
    # price dips through the whole zone (01 Feb 02:00) and then runs through
    # all three targets (06:00): a winner. Inside the last 60 days (2 Apr)
    # price falls through the zone to below the stop: that is what a scorer
    # starting 60 days before 1 Jun would play instead, a loser.
    hist = bars({
        "2026-02-01 02:00": (102.0, 102.0, 98.5, 99.5),
        "2026-02-01 03:00": (99.6, 100.4, 99.6, 100.0),
        "2026-02-01 04:00": (100.0, 100.4, 99.6, 100.0),
        "2026-02-01 05:00": (100.0, 100.4, 99.6, 100.0),
        "2026-02-01 06:00": (100.0, 116.0, 100.0, 115.5),
        "2026-04-02 10:00": (101.0, 101.0, 94.0, 94.5),
    }, "2026-01-10 00:00", "2026-05-31 23:00")
    later = hist.index > t("2026-02-01 06:00")
    hist.loc[later & (hist.index < t("2026-04-02 10:00")), ["Open", "High", "Low", "Close"]] = \
        [115.5, 116.0, 115.0, 115.5]
    hist.loc[hist.index > t("2026-04-02 10:00"), ["Open", "High", "Low", "Close"]] = \
        [94.5, 94.8, 94.2, 94.5]

    r = score([signal()], {"TEST": hist}, "2026-06-01 00:00")[0]
    check("a signal 121 days old fills right after its own time (1 Feb), not in the last 60 days",
          str(r.get("fill_time_utc"))[:10] == "2026-02-01", r.get("fill_time_utc"))
    check("...and is the winner it was (all targets), not the April loser",
          r["status"] == "filled" and r.get("exit_reason") == "ALL_TARGETS",
          (r["status"], r.get("exit_reason")))


@section("1b. The monthly job downloads from before the earliest signal")
def _fix1b():
    # Without a snapshot the scorer downloads. It must name a start before the
    # signal (with history for the ATR), never ask for "the last 60 days".
    import yfinance
    calls = []

    def fake_download(ticker, *args, **kw):
        calls.append(kw)
        return bars({}, "2026-01-10 00:00", "2026-01-12 00:00").tz_convert("America/New_York")

    real = yfinance.download
    yfinance.download = fake_download
    try:
        bt.backtest_signal(signal(market="SPXUSD"), "^GSPC", "2026-01-31T10:30:00+00:00")
    finally:
        yfinance.download = real
    check("scoring without a snapshot asks yfinance for a start, never a period",
          len(calls) == 1 and "period" not in calls[0] and bool(calls[0].get("start")), calls)
    check("...and that start lies at least 14 days before the signal (ATR history)",
          bool(calls) and calls[0].get("start") is not None
          and pd.Timestamp(calls[0]["start"], tz="UTC") <= t("2026-01-31 10:30") - timedelta(days=14),
          calls[0].get("start") if calls else None)

    # The CLI downloads once per market, from before that market's earliest signal.
    import backtest_signals as cli
    calls.clear()
    yfinance.download = fake_download
    try:
        sigs = [signal(market="SPXUSD", timestamp="2026-03-01T08:00:00+00:00"),
                signal(market="SPXUSD")]  # 31 Jan, the earliest
        prices, _, _ = cli._load_prices(["SPXUSD"], sigs, None)
    finally:
        yfinance.download = real
    check("the CLI downloads once, starting before the earliest of the market's signals",
          len(calls) == 1 and pd.Timestamp(calls[0]["start"], tz="UTC") <= t("2026-01-31 00:00"),
          calls)
    check("downloaded New York-time bars come back in UTC",
          str(prices["SPXUSD"].index.tz) == "UTC"
          and prices["SPXUSD"].index[0] == t("2026-01-10 00:00"),
          prices["SPXUSD"].index[:1])


@section("1c. The fixed price snapshot is checked against its fingerprints")
def _fix1c():
    from src.scoring_data import canonical_sha256, load_snapshot
    with tempfile.TemporaryDirectory() as d:
        df = bars({}, "2026-01-10 00:00", "2026-01-11 00:00")
        df.to_parquet(Path(d) / "TEST_1h.parquet")
        meta = {"downloaded_at_utc": "2026-01-11T01:00:00+00:00", "markets": {"TEST": {
            "file": "TEST_1h.parquet", "rows": len(df),
            "first_bar_utc": df.index[0].isoformat(), "last_bar_utc": df.index[-1].isoformat(),
            "sha256_canonical_csv": canonical_sha256(df)}}}
        (Path(d) / "snapshot.json").write_text(json.dumps(meta))
        ok = load_snapshot(d)["TEST"]
        check("the snapshot loads when its fingerprint matches", len(ok) == len(df))
        df.iloc[5, 1] += 0.01
        df.to_parquet(Path(d) / "TEST_1h.parquet")
        try:
            load_snapshot(d)
            refused = False
        except ValueError:
            refused = True
        check("...and is refused after one price changes by 0.01", refused)


# ═══════════════════════════════════════════════════════════════
# Fix 2 — a repeated signal is counted once
# trades.jsonl keeps every run's signals, so a re-run that re-issues the same
# trade adds a row, and the old scorer played and counted it again.
# Rule: same market, horizon, direction, entry zone, stop and targets, issued
# within the first one's validity = one signal; the first one is kept.
# ═══════════════════════════════════════════════════════════════

def winner_series():
    """Price dips into the 99-100 zone on 1 Feb 02:00 and runs through all
    three targets (105/110/115) at 06:00: every default LONG wins."""
    return bars({
        "2026-02-01 02:00": (102.0, 102.0, 98.5, 99.5),
        "2026-02-01 06:00": (100.0, 116.0, 100.0, 115.5),
    }, "2026-01-10 00:00", "2026-03-31 23:00")


def filled(results):
    return sum(r["status"] == "filled" for r in results)


@section("2. A repeated signal is counted once")
def _fix2():
    prices = {"TEST": winner_series()}
    first = signal()                                   # 31 Jan 10:30
    again = signal(run_id="TEST-2", timestamp="2026-01-31T11:30:00+00:00")
    rs = score([first, again], prices, "2026-03-31 00:00")
    check("the same signal re-issued an hour later is one trade, not two",
          filled(rs) == 1, [r["status"] for r in rs])
    check("...the later row is reported as a repeat of the first",
          rs[1]["status"] == "repeat" and rs[1].get("duplicate_of") == "TEST-1/TEST_SWING_LONG_A",
          (rs[1]["status"], rs[1].get("duplicate_of")))
    rs = score([again, first], prices, "2026-03-31 00:00")
    check("...and the earlier one is kept when the rows come in another order",
          [r["status"] for r in rs] == ["repeat", "filled"], [r["status"] for r in rs])

    # A 36-hour intraday signal: re-issued after 30 h it is the same signal,
    # after 40 h (first one expired) it is a new one.
    intra = dict(trade_horizon="intraday", signal_id="TEST_INTRADAY_LONG_A",
                 validity="36h (expires 2026-02-01 22:30 UTC)")
    rs = score([signal(**intra),
                signal(**intra, run_id="TEST-2", timestamp="2026-02-01T16:30:00+00:00"),
                signal(**intra, run_id="TEST-3", timestamp="2026-02-02T02:30:00+00:00")],
               prices, "2026-03-31 00:00")
    check("a 36h signal re-issued 30 h later is a repeat; 40 h later it is a new signal",
          rs[1]["status"] == "repeat" and rs[2]["status"] != "repeat",
          [r["status"] for r in rs])

    # Not the same signal: a changed first target, another horizon.
    rs = score([first, signal(run_id="TEST-2", timestamp="2026-01-31T11:30:00+00:00",
                              targets=[104.0, 110.0, 115.0])], prices, "2026-03-31 00:00")
    check("a re-issue with a different target is its own signal", filled(rs) == 2,
          [r["status"] for r in rs])
    rs = score([first, signal(run_id="TEST-2", timestamp="2026-01-31T11:30:00+00:00",
                              trade_horizon="intraday", validity="24h")],
               prices, "2026-03-31 00:00")
    check("the same levels on another horizon are another signal", filled(rs) == 2,
          [r["status"] for r in rs])


# ═══════════════════════════════════════════════════════════════
# Fix 3 — a signal that is not entered before it expires is no trade
# The old scorer read "validity" and never used it: a 24-hour signal that
# first touched its zone weeks later was still scored as a trade.
# Rule: the order is good for the signal's validity; a bar counts only if it
# ends by then (a bar spanning the expiry may have touched after it).
# ═══════════════════════════════════════════════════════════════

def touch_series(touch: str):
    """Price dips into the 99-100 zone in the hour `touch` and runs through all
    three targets six hours later; flat at 102 otherwise."""
    dip = t(touch)
    up = dip + timedelta(hours=6)
    return bars({dip.strftime("%Y-%m-%d %H:%M"): (102.0, 102.0, 98.5, 99.5),
                 up.strftime("%Y-%m-%d %H:%M"): (100.0, 116.0, 100.0, 115.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")


@section("3. A signal not entered before it expires is no trade")
def _fix3():
    # Intraday LONG issued 31 Jan 10:30, valid 24h: until 1 Feb 10:30.
    day = dict(trade_horizon="intraday", validity="24h")
    late = score([signal(**day)], {"TEST": touch_series("2026-02-01 12:00")}, "2026-03-31 00:00")[0]
    check("a 24h signal first touched 25.5 h later is 'expired', not a trade",
          late["status"] == "expired" and late.get("fill_time_utc") is None,
          (late["status"], late.get("fill_time_utc")))
    check("...and the result names when it expired",
          late.get("valid_until_utc") == "2026-02-01T10:30:00+00:00", late.get("valid_until_utc"))
    edge = score([signal(**day)], {"TEST": touch_series("2026-02-01 10:00")}, "2026-03-31 00:00")[0]
    check("a touch in the hour that spans the expiry (10:00-11:00) does not count",
          edge["status"] == "expired", edge["status"])
    ok = score([signal(**day)], {"TEST": touch_series("2026-02-01 05:00")}, "2026-03-31 00:00")[0]
    check("a touch at 05:00, inside the 24 hours, fills", ok["status"] == "filled", ok["status"])
    swing = score([signal()], {"TEST": touch_series("2026-02-01 12:00")}, "2026-03-31 00:00")[0]
    check("the same touch fills a 14-day swing signal", swing["status"] == "filled", swing["status"])

    # Issued 30 Mar with 14 days to run; the prices end on 31 Mar: not expired yet.
    fresh = signal(timestamp="2026-03-30T10:30:00+00:00")
    rs = score([fresh], {"TEST": touch_series("2026-02-01 05:00")}, "2026-04-01 00:00")[0]
    check("a signal still valid when the prices end is 'pending', not 'expired'",
          rs["status"] == "pending", rs["status"])


# ═══════════════════════════════════════════════════════════════
# Fix 4 — a signal whose levels cannot make a trade is never scored
# Known case: SPX swing SHORT of 27 Aug, zone 7706.89-7778.67 with its stop
# 7728.86 INSIDE the zone: the old scorer filled at 7706.89, a risk of 21.97
# points, and scored a normal fall as +10.70R.
# Rule: LONG stop below the zone and every target above it; SHORT mirrored.
# ═══════════════════════════════════════════════════════════════

def short_series():
    """Price rallies into 7706.89-7778.67 on 1 Feb 02:00, through its middle
    (7742.78) to 7750, and then falls 280 points by 08:00; flat at 7690
    otherwise."""
    return bars({
        "2026-02-01 02:00": (7690.0, 7750.0, 7689.0, 7745.0),
        "2026-02-01 08:00": (7700.0, 7700.0, 7470.0, 7480.0),
    }, "2026-01-10 00:00", "2026-03-31 23:00", base=(7690.0, 7692.0, 7688.0, 7690.0))


@section("4. A signal whose levels cannot make a trade is never scored")
def _fix4():
    spx = signal(market="SPXUSD", direction="SHORT", entry_zone=[7706.89, 7778.67],
                 stop_loss=7728.86, targets=[7519.42, 7409.61, 7314.01], price_at_signal=7690.0)
    r = score([spx], {"SPXUSD": short_series()}, "2026-03-31 00:00")[0]
    check("the 27 Aug SPX short (stop 7728.86 inside its zone) is 'invalid_geometry', no R",
          r["status"] == "invalid_geometry" and r.get("r_gross") is None,
          (r["status"], r.get("r_gross")))
    ok = dict(spx, stop_loss=7800.0)
    r = score([ok], {"SPXUSD": short_series()}, "2026-03-31 00:00")[0]
    check("...with its stop above the zone (7800) the same signal is a trade",
          r["status"] != "invalid_geometry" and r.get("fill_time_utc") is not None,
          (r["status"], r.get("fill_time_utc")))

    prices = {"TEST": winner_series()}
    cases = {
        "a LONG stop inside its zone (99.5 in 99-100)": signal(stop_loss=99.5),
        "a LONG stop on the zone's low edge (99)": signal(stop_loss=99.0),
        "a LONG first target inside its zone (99.8)": signal(targets=[99.8, 110.0, 115.0]),
        "a LONG target below its zone (98)": signal(targets=[105.0, 110.0, 98.0]),
    }
    for name, sig in cases.items():
        r = score([sig], prices, "2026-03-31 00:00")[0]
        check(f"{name} is 'invalid_geometry'", r["status"] == "invalid_geometry", r["status"])
    r = score([signal()], prices, "2026-03-31 00:00")[0]
    check("the default LONG (stop 95 below 99-100, targets above) is scored", r["status"] == "filled",
          r["status"])


# ═══════════════════════════════════════════════════════════════
# Fix 7 — all times in UTC
# yfinance gives ^GSPC and GC=F bars in New York time. The old scorer dropped
# the zone (tz_localize(None)) instead of converting, so New York 07:00 was
# compared with a signal time of 10:30 UTC as if both were the same clock:
# those markets were played 4-5 hours late.
# ═══════════════════════════════════════════════════════════════

@section("7. Bars in New York time give the same result as bars in UTC")
def _fix7():
    # LONG issued 31 Jan 10:30 UTC, valid 24h. Price dips into the zone at
    # 13:00 UTC (08:00 in New York) and runs through all targets at 20:00 UTC.
    utc_bars = bars({"2026-01-31 13:00": (102.0, 102.0, 98.5, 99.5),
                     "2026-01-31 20:00": (100.0, 116.0, 100.0, 115.5)},
                    "2026-01-10 00:00", "2026-03-31 23:00")
    sig = signal(trade_horizon="intraday", validity="24h")
    a = score([sig], {"TEST": utc_bars}, "2026-03-31 00:00")[0]
    b = score([sig], {"TEST": utc_bars.tz_convert("America/New_York")}, "2026-03-31 00:00")[0]
    check("UTC bars: the dip at 13:00 UTC, 2.5 h after the signal, fills it on 31 Jan",
          a["status"] == "filled" and str(a.get("fill_time_utc"))[:10] == "2026-01-31",
          (a["status"], a.get("fill_time_utc")))
    check("the same bars in New York time fill it the same way, not 4-5 hours late",
          (b["status"], b.get("fill_time_utc"), b.get("fill_price"), b.get("r_gross"))
          == (a["status"], a.get("fill_time_utc"), a.get("fill_price"), a.get("r_gross")),
          ((b["status"], b.get("fill_time_utc"), b.get("r_gross")),
           (a["status"], a.get("fill_time_utc"), a.get("r_gross"))))
    check("fill times are written with their zone, in UTC",
          str(a.get("fill_time_utc")).endswith("+00:00"), a.get("fill_time_utc"))

    naive = utc_bars.tz_localize(None)
    try:
        bt.score_signals([sig], {"TEST": naive}, as_of_utc=None)
        refused = False
    except ValueError:
        refused = True
    check("bars without a time zone are refused, not guessed", refused)


# ═══════════════════════════════════════════════════════════════
# Fix 8 — the trailing stop's distance comes from the history before the fill
# The intended distance is 1.5 x ATR(14) of 4-hour bars. The old scorer
# computed it only from bars AFTER the signal, so a trade filled within the
# first 14 four-hour bars (28 of the 30 trades) fell back to 0.75 x risk.
# ═══════════════════════════════════════════════════════════════

@section("8. The trailing stop uses 1.5 x ATR(14) of the 4-hour bars before the fill")
def _fix8():
    # Every bar before the trade spans 101.5-102.5, so each 4-hour bar's true
    # range is 1.0, ATR(14) = 1.0 and the trail distance 1.5. Filled at 99.5
    # on 1 Feb 02:00 (stop 95, risk 4.5). At 07:00 price reaches 106: T1 (105)
    # is hit and the trail starts at 106 - 1.5 = 104.5. At 08:00 price dips
    # to 104.0 and the trail sells the rest at 104.5. With the old fallback
    # (0.75 x 4.5 = 3.375) the trail would sit at 102.625 and not be touched.
    hist = bars({"2026-02-01 02:00": (102.0, 102.0, 99.5, 99.8),
                 "2026-02-01 07:00": (102.0, 106.0, 102.0, 105.5),
                 "2026-02-01 08:00": (105.5, 105.5, 104.0, 105.0)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([signal()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("filled within the first bars after the signal, the trail still uses the ATR: exit at 104.5",
          (r.get("exit_reason"), r.get("exit_price")) == ("TRAILING_STOP", 104.5),
          (r.get("exit_reason"), r.get("exit_price")))
    check("...and the result says how the distance was set (1.5, from the ATR)",
          r.get("trail_distance") == 1.5 and "ATR" in str(r.get("trail_basis")),
          (r.get("trail_distance"), r.get("trail_basis")))

    # Without 15 finished 4-hour bars before the fill there is no ATR(14):
    # the distance falls back to 0.75 x risk, and the result says so.
    short_hist = hist[hist.index >= t("2026-01-31 12:00")]
    r = score([signal()], {"TEST": short_hist}, "2026-03-31 00:00")[0]
    check("with too little history the distance is 0.75 x risk (3.375), and the result says so",
          r.get("trail_distance") == 3.375 and "0.75" in str(r.get("trail_basis")),
          (r.get("trail_distance"), r.get("trail_basis")))


# ═══════════════════════════════════════════════════════════════
# Fix 9 — hourly bars, gaps, a time limit and the scoring cut-off
# The old scorer walked 4-hour bars, so a touch early in a 4-hour bar that
# ended after the expiry did not count. It exited a trailing stop at the stop
# level even when the next bar opened far below it. A trade still open after
# 500 bars was reported as open, valued at the last bar of ALL the data. And
# a bar that had only started at the cut-off counted as finished.
# ═══════════════════════════════════════════════════════════════

@section("9. Hourly bars, gap exits at the open, a time limit, complete bars only")
def _fix9():
    # Hourly: a 24h LONG issued 31 Jan 10:30 expires 1 Feb 10:30. Price dips
    # into the zone in the hour 09:00-10:00 on 1 Feb, which ends before the
    # expiry. On 4-hour bars that touch sat in the bar 08:00-12:00, which
    # ends after the expiry, so it did not count.
    hist = bars({"2026-02-01 09:00": (102.0, 102.0, 98.5, 99.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([signal(trade_horizon="intraday", validity="24h")], {"TEST": hist},
              "2026-03-31 00:00")[0]
    check("a touch in the hour 09:00-10:00, before the 10:30 expiry, fills",
          r["status"] != "expired" and str(r.get("fill_time_utc"))[:16] == "2026-02-01T09:00",
          (r["status"], r.get("fill_time_utc")))

    # Gap through the trailing stop: filled 1 Feb 02:00; at 07:00 price runs
    # to 112 (T1 105 and T2 110 hit, so the trail follows at 112 minus its
    # distance, at least 107.5 whatever the distance rule). The next bar
    # opens at 104, below the trail: the rest of the position is sold at
    # 104, the price there was, not at the trail level it gapped through.
    hist = bars({"2026-02-01 02:00": (102.0, 102.0, 98.5, 99.5),
                 "2026-02-01 07:00": (102.0, 112.0, 102.0, 111.0),
                 "2026-02-01 08:00": (104.0, 104.5, 103.5, 104.0)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([signal()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("a bar opening below the trailing stop exits at its open (104), not at the stop level",
          (r.get("exit_reason"), r.get("exit_price")) == ("TRAILING_STOP", 104.0),
          (r.get("exit_reason"), r.get("exit_price")))

    # Time limit: filled 1 Feb, then price stays between the stop and T1. The
    # limit is 2000 hours after the signal (500 four-hour bars, as before):
    # 31 Jan 10:30 + 2000 h = 24 Apr 18:30. The last bar inside it is
    # 24 Apr 17:00-18:00; its close (102) ends the trade. Price moves to 103
    # only in May; the old scorer reported the trade as open, valued there.
    hist = bars({"2026-02-01 02:00": (102.0, 102.0, 98.5, 99.5)},
                "2026-01-10 00:00", "2026-05-31 23:00")
    hist.loc[hist.index >= t("2026-05-01 00:00"), ["Open", "High", "Low", "Close"]] = \
        [103.0, 103.5, 102.5, 103.0]
    r = score([signal()], {"TEST": hist}, "2026-06-01 00:00")[0]
    check("a trade still running 2000 h after its signal is closed by the time limit, not left open",
          (r["status"], r.get("exit_reason")) == ("filled", "TIME_LIMIT"),
          (r["status"], r.get("exit_reason")))
    check("...at the close of the last bar inside the limit (24 Apr 17:00, 102), not at a May price",
          str(r.get("exit_time_utc"))[:16] == "2026-04-24T17:00" and r.get("exit_price") == 102.0,
          (r.get("exit_time_utc"), r.get("exit_price")))

    # Complete bars only: scored at 3 Feb 13:30, the dip in the bar 13:00-14:00
    # has not finished. The signal is still valid, so it is pending.
    hist = bars({"2026-02-03 13:00": (102.0, 102.0, 98.5, 99.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([signal()], {"TEST": hist}, "2026-02-03 13:30")[0]
    check("a bar that has not finished at the cut-off is not used: the signal is 'pending'",
          r["status"] == "pending", (r["status"], r.get("fill_time_utc")))

    # Expired at the cut-off although no bar came after the expiry: a 24h
    # signal, prices end 1 Feb 06:00 (market closed), scored 1 Feb 16:30.
    hist = bars({}, "2026-01-10 00:00", "2026-02-01 06:00")
    r = score([signal(trade_horizon="intraday", validity="24h")], {"TEST": hist},
              "2026-02-01 16:30")[0]
    check("a signal past its expiry at the cut-off is 'expired', even with no bar after the expiry",
          r["status"] == "expired", r["status"])


# ═══════════════════════════════════════════════════════════════
# Fix 5 — a trade opens the way its order would have filled
# The old scorer filled a LONG on any bar whose low reached the zone's top,
# at a price clipped into the zone, and a SHORT on any bar whose high
# reached the zone's bottom: also on a bar entirely beyond the zone, at a
# price that never traded. Now each signal enters by its own order type:
# a pullback is a limit order at the zone middle, a breakout a stop order
# at its break level, an at-market signal fills at the next bar's open.
# ═══════════════════════════════════════════════════════════════

def breakout_long(**kw):
    """A LONG breakout: price 97 below the zone 99-100, break level 99.2."""
    return signal(price_at_signal=97.0, entry_model="ew_count_break_confirm",
                  confirmation_levels={"break_level": 99.2, "break_direction": "above"}, **kw)


@section("5. A trade opens the way its order would have filled")
def _fix5():
    # The S&P 500 intraday short of 27 Aug: zone 7638.17-7657.41, stop
    # 7708.66, a breakout below 7638.17, issued 08:03 UTC with the index at
    # 7675.7. Until the cash session it trades 7670-7690; then it opens at
    # 7710.34, above the stop. The old scorer filled it at 7657.41, a price
    # never traded, on the first bar (its high reached the zone's bottom).
    spx = bars({"2026-08-27 13:00": (7710.34, 7716.89, 7710.17, 7714.15),
                "2026-08-27 14:00": (7714.45, 7728.98, 7712.0, 7720.45)},
               "2026-08-10 00:00", "2026-08-31 23:00", base=(7680.0, 7690.0, 7670.0, 7680.0))
    spx.loc[spx.index > t("2026-08-27 14:00"), ["Open", "High", "Low", "Close"]] = \
        [7720.0, 7741.27, 7715.0, 7735.0]
    sig = signal(timestamp="2026-08-27T08:03:00+00:00", trade_horizon="intraday", validity="24h",
                 direction="SHORT", entry_zone=[7638.17, 7657.41], stop_loss=7708.66,
                 targets=[7605.0, 7580.0, 7550.0], price_at_signal=7675.7,
                 entry_model="ew_count_break_confirm",
                 confirmation_levels={"break_level": 7638.17, "break_direction": "below"})
    r = score([sig], {"TEST": spx}, "2026-08-31 00:00")[0]
    check("the 27 Aug S&P short is not filled at 7657.41, a price never traded",
          r.get("fill_price") is None, (r["status"], r.get("fill_time_utc"), r.get("fill_price")))
    check("...the session opened above its stop, so the order is cancelled ('invalidated')",
          r["status"] == "invalidated", (r["status"], r.get("status_detail")))

    # A pullback is a limit order at the zone middle (99.5). A bar dipping to
    # 99.6 does not reach it (the old scorer filled there, at 99.6); the
    # next dip to 98.5 does, at 99.5.
    hist = bars({"2026-02-01 02:00": (102.0, 102.0, 99.6, 99.9),
                 "2026-02-01 05:00": (102.0, 102.0, 98.5, 99.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([signal()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("a pullback fills only when price trades through the zone middle, at the middle (99.5)",
          (str(r.get("fill_time_utc"))[:16], r.get("fill_price")) == ("2026-02-01T05:00", 99.5),
          (r.get("fill_time_utc"), r.get("fill_price")))

    # A bar that opens below the limit fills it at the open (99.2), the first
    # price there was; the old scorer used the zone's bottom (99.0).
    hist = bars({"2026-02-01 02:00": (99.2, 99.8, 98.8, 99.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([signal()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("a bar opening beyond the limit fills it at its open (99.2)",
          r.get("fill_price") == 99.2, r.get("fill_price"))

    # A breakout is a stop order at its break level (99.2). Price sits at 97,
    # below the zone: the old scorer filled on the first bar at 99.0, a price
    # never traded. The order fills when price rises through 99.2.
    low97 = (97.0, 97.5, 96.5, 97.0)
    hist = bars({"2026-02-01 02:00": (97.0, 99.6, 96.8, 99.4)},
                "2026-01-10 00:00", "2026-03-31 23:00", base=low97)
    r = score([breakout_long()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("a breakout fills when price rises through its break level, at the level (99.2)",
          (str(r.get("fill_time_utc"))[:16], r.get("fill_price")) == ("2026-02-01T02:00", 99.2),
          (r.get("fill_time_utc"), r.get("fill_price")))
    check("...and the result names the entry: a breakout, with price below the zone as expected",
          (r.get("entry_type"), r.get("price_vs_zone"), r.get("entry_type_agrees"))
          == ("breakout", "breakout", True),
          (r.get("entry_type"), r.get("price_vs_zone"), r.get("entry_type_agrees")))
    saved = bt.BACKTEST_BREAKOUT_TRIGGER
    try:
        bt.BACKTEST_BREAKOUT_TRIGGER = "zone_edge"
        r = score([breakout_long()], {"TEST": hist}, "2026-03-31 00:00")[0]
    finally:
        bt.BACKTEST_BREAKOUT_TRIGGER = saved
    check("with the zone-edge setting the trigger is the zone's near edge (99.0)",
          r.get("fill_price") == 99.0, r.get("fill_price"))

    hist = bars({"2026-02-01 02:00": (99.5, 100.2, 99.4, 100.0)},
                "2026-01-10 00:00", "2026-03-31 23:00", base=low97)
    r = score([breakout_long()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("a breakout gapping past its trigger fills at the open (99.5), the worse price",
          r.get("fill_price") == 99.5, r.get("fill_price"))

    hist = bars({"2026-02-01 02:00": (97.0, 97.2, 94.8, 95.5)},
                "2026-01-10 00:00", "2026-03-31 23:00", base=low97)
    r = score([breakout_long()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("a breakout whose stop is touched before its trigger is cancelled",
          r["status"] == "invalidated", (r["status"], r.get("fill_price")))

    # An at-market signal fills at the open of the first bar after it (11:00,
    # 102.0); the old scorer took the zone's bottom (101.5).
    hist = bars({}, "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([signal(entry_model="ew_count_at_market", entry_zone=[101.5, 102.5])],
              {"TEST": hist}, "2026-03-31 00:00")[0]
    check("an at-market signal fills at the next bar's open (31 Jan 11:00, 102.0)",
          (str(r.get("fill_time_utc"))[:16], r.get("fill_price")) == ("2026-01-31T11:00", 102.0),
          (r.get("fill_time_utc"), r.get("fill_price")))


# ═══════════════════════════════════════════════════════════════
# Fix 6 — the bar of the fill
# The old scorer skipped the bar in which the order filled. Price may have
# reached the stop after the fill in that bar: that loss was never seen.
# A target reached in it may have come before the fill: it must not count.
# ═══════════════════════════════════════════════════════════════

@section("6. In the bar of the fill the stop counts, the targets do not")
def _fix6():
    # Filled at 99.5 in the bar 1 Feb 02:00, which goes on down to 94.5,
    # through the stop (95). The next bar rallies through every target: the
    # old scorer, which skipped the fill's bar, scored a winner.
    hist = bars({"2026-02-01 02:00": (102.0, 102.0, 94.5, 95.5),
                 "2026-02-01 03:00": (96.0, 116.0, 96.0, 115.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([signal()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("a bar that fills the order and goes on through the stop is a loss of 1R",
          (r["status"], r.get("exit_reason"), r.get("r_gross")) == ("filled", "STOP_LOSS", -1.0),
          (r["status"], r.get("exit_reason"), r.get("r_gross")))

    # Filled at 99.5 in a bar whose high (106) passes T1 (105): that high may
    # have come before the fill, so T1 is not taken there. Price then drifts
    # and falls to the stop on 2 Feb: a loss, not a T1 profit.
    hist = bars({"2026-02-01 02:00": (102.0, 106.0, 99.0, 101.0),
                 "2026-02-02 10:00": (101.0, 101.0, 94.0, 94.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([signal()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("a target reached in the bar of the fill is not taken (control: the old scorer skipped that bar)",
          (r.get("exit_reason"), r.get("r_gross")) == ("STOP_LOSS", -1.0),
          (r.get("exit_reason"), r.get("r_gross"), r.get("exits")))

    # Excursions: the fill's bar dips to 97 (2.5 below the 99.5 fill, 0.56R
    # with risk 4.5), which counts as adverse; its high does not count as
    # favourable. Later price runs to 116 (16.5 above: 3.67R).
    hist = bars({"2026-02-01 02:00": (102.0, 102.0, 97.0, 101.0),
                 "2026-02-01 06:00": (102.0, 116.0, 102.0, 115.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([signal()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("the adverse move in the bar of the fill counts (MAE 0.56R)",
          r.get("mae_r") == 0.56, r.get("mae_r"))
    check("...the favourable one does not; later bars do (MFE 3.67R) (control)",
          r.get("mfe_r") == 3.67, r.get("mfe_r"))


# ═══════════════════════════════════════════════════════════════
# Fix 5b — a pullback enters in steps, at the signal's own entry levels
# Every pullback signal names 2 or 3 limit entries with their sizes (for
# example 25% at the zone's top, 35% at its middle, 40% at its bottom).
# A trader following it places those orders, so a partial fill is a
# partial position. 1R is the planned risk: all orders filled, then stopped.
# ═══════════════════════════════════════════════════════════════

def scaled(**kw):
    """The default LONG with entries 25% at 100, 35% at 99.5, 40% at 99.0.
    Planned risk to the stop (95): 0.25*5 + 0.35*4.5 + 0.40*4 = 4.425."""
    return signal(confirmation_levels={"entry_levels": [
        {"price": 100.0, "fib_ratio": "0.382", "size_pct": 0.25},
        {"price": 99.5, "fib_ratio": "0.5", "size_pct": 0.35},
        {"price": 99.0, "fib_ratio": "0.618", "size_pct": 0.40}]}, **kw)


@section("5b. A pullback enters in steps, at the signal's own entry levels")
def _fix5b():
    # Price dips to 99.8 (the 25% at 100 fills), then to 99.3 (the 35% at
    # 99.5 fills), then runs through every target (105, 110, 115) at 06:00.
    # The 40% at 99.0 never fills. Held: 0.6 of the plan at an average of
    # (0.25*100 + 0.35*99.5) / 0.6 = 99.7083. Result per unit of position:
    # (0.40*5.2917 + 0.35*10.2917 + 0.25*15.2917) / 4.425 = 2.1563;
    # times 0.6 held = +1.29R. One order at the middle would give +2.17R.
    hist = bars({"2026-02-01 02:00": (102.0, 102.0, 99.8, 100.5),
                 "2026-02-01 03:00": (100.5, 100.6, 99.3, 100.0),
                 "2026-02-01 06:00": (102.0, 116.0, 102.0, 115.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([scaled()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("two of three entries fill: 60% of the plan at 99.71 on average, +1.29R",
          (r.get("filled_fraction"), r.get("fill_price"), r.get("r_gross")) == (0.6, 99.71, 1.29),
          (r.get("filled_fraction"), r.get("fill_price"), r.get("r_gross")))
    check("...and the result says the entries were the signal's own levels",
          "entry levels" in str(r.get("order_basis")), r.get("order_basis"))
    saved = bt.BACKTEST_PULLBACK_ENTRY
    try:
        bt.BACKTEST_PULLBACK_ENTRY = "zone_middle"
        m = score([scaled()], {"TEST": hist}, "2026-03-31 00:00")[0]
    finally:
        bt.BACKTEST_PULLBACK_ENTRY = saved
    check("with the zone-middle setting: one order at 99.5, +2.17R",
          (m.get("fill_price"), m.get("r_gross")) == (99.5, 2.17), (m.get("fill_price"), m.get("r_gross")))

    # All three fill (dip to 98.8), then price falls to the stop: -1R exactly,
    # because 1R is the planned risk of the full position. (Control: one
    # order at the middle also loses 1R.)
    hist = bars({"2026-02-01 02:00": (102.0, 102.0, 98.8, 99.2),
                 "2026-02-01 10:00": (99.0, 99.2, 94.0, 94.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score([scaled()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("all entries filled, then stopped: exactly -1R, the full planned risk",
          (r.get("filled_fraction"), r.get("exit_reason"), r.get("r_gross")) == (1.0, "STOP_LOSS", -1.0),
          (r.get("filled_fraction"), r.get("exit_reason"), r.get("r_gross")))

    # Only the 25% at 100 fills; the next bar opens at 94, below the stop:
    # that lot exits at 94 and the deeper orders are not filled in the gap.
    # 0.25 * (94 - 100) / 4.425 = -0.34R. (One order at the middle would
    # never have filled: the signal would be cancelled at the gap.)
    hist = bars({"2026-02-01 02:00": (102.0, 102.0, 99.8, 100.5),
                 "2026-02-01 03:00": (94.0, 94.5, 93.5, 94.0)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    hist.loc[hist.index > t("2026-02-01 03:00"), ["Open", "High", "Low", "Close"]] = \
        [94.0, 94.5, 93.5, 94.0]
    r = score([scaled()], {"TEST": hist}, "2026-03-31 00:00")[0]
    check("a quarter filled, then a gap through the stop: a partial loss of 0.34R",
          (r.get("filled_fraction"), r.get("exit_price"), r.get("r_gross")) == (0.25, 94.0, -0.34),
          (r["status"], r.get("filled_fraction"), r.get("exit_price"), r.get("r_gross")))


# ═══════════════════════════════════════════════════════════════
# Fix 10 — trading costs
# The old scorer had none. Each trade now pays a round trip of spread and
# fees per market, in R (cost / planned risk): tight stops make it matter.
# ═══════════════════════════════════════════════════════════════

@section("10. Every trade pays its trading costs, shown as gross and net R")
def _fix10():
    # Bitcoin: 0.10% of the price for a round trip. A LONG filled at 64,100
    # with its stop at 63,915 risks 185: the cost is 64.1, or 0.35R. The
    # stop-out is -1.00R gross and -1.35R net.
    btc = bars({"2026-02-01 02:00": (64300.0, 64300.0, 64050.0, 64120.0),
                "2026-02-01 05:00": (64100.0, 64110.0, 63800.0, 63850.0)},
               "2026-01-10 00:00", "2026-03-31 23:00", base=(64300.0, 64350.0, 64250.0, 64300.0))
    sig = signal(market="BTCUSD", entry_zone=[64000.0, 64200.0], stop_loss=63915.0,
                 targets=[64800.0, 65300.0, 65800.0], price_at_signal=64300.0)
    r = bt.score_signals([sig], {"BTCUSD": btc}, as_of_utc=t("2026-03-31 00:00"))[0]
    check("a Bitcoin stop-out risking 185 at 64,100: -1.00R gross, -1.35R net",
          (r.get("r_gross"), r.get("r_net")) == (-1.0, -1.35), (r.get("r_gross"), r.get("r_net")))
    check("...and the result says what the cost was based on",
          "0.1" in str(r.get("cost_basis")) and r.get("cost_r") == 0.35,
          (r.get("cost_r"), r.get("cost_basis")))

    # S&P 500: 0.5 index points; gold: 0.30 USD an ounce; both per round
    # trip, divided by the risk. Half a position pays half.
    check("S&P 500: 0.5 points on a 25-point risk is 0.02R",
          round(bt.trading_cost_r("SPXUSD", 7000.0, 25.0, 1.0)[0], 4) == 0.02,
          bt.trading_cost_r("SPXUSD", 7000.0, 25.0, 1.0))
    check("gold: 0.30 on a 6.0 risk is 0.05R, and 0.025R for half a position",
          (round(bt.trading_cost_r("XAUUSD", 4400.0, 6.0, 1.0)[0], 4),
           round(bt.trading_cost_r("XAUUSD", 4400.0, 6.0, 0.5)[0], 4)) == (0.05, 0.025),
          bt.trading_cost_r("XAUUSD", 4400.0, 6.0, 0.5))
    check("a market without a set cost pays none, and says so",
          bt.trading_cost_r("TEST", 100.0, 4.5, 1.0)[0] == 0.0
          and "no cost" in bt.trading_cost_r("TEST", 100.0, 4.5, 1.0)[1],
          bt.trading_cost_r("TEST", 100.0, 4.5, 1.0))
    s = bt.summarize([r])
    check("the summary shows both: total -1.00R gross, -1.35R net",
          (s["total"]["gross"]["total_r"], s["total"]["net"]["total_r"]) == (-1.0, -1.35),
          (s["total"].get("gross"), s["total"].get("net")))


# ═══════════════════════════════════════════════════════════════
# A — a signal's time is when it was really issued
# A delta run copies the analysis time of the run before it, so its rows in
# trades.jsonl carry a time up to 2 hours before the signal existed (18 Aug:
# stamped 10:01, saved 12:14). Price moves in that gap could fill a signal
# that was not issued yet. The run's own files say when it was saved.
# ═══════════════════════════════════════════════════════════════

@section("A. A delta run's signals are timed when the run saved them")
def _issued():
    def store(files: dict) -> list:
        with tempfile.TemporaryDirectory() as d:
            sym = Path(d) / "TEST"
            sym.mkdir()
            row = signal(run_id="TEST-20260131T0900", timestamp="2026-01-31T08:00:00+00:00")
            row.pop("market")
            (sym / "trades.jsonl").write_text(json.dumps(row) + "\n")
            for name, content in files.items():
                (sym / name).write_text(json.dumps(content))
            return bt.load_signals(Path(d), "TEST")

    # The run's saved output: run_id, the inherited analysis time, saved 10:30.
    sigs = store({"2026-01-31T08-00-00.000000_00-00.json": {
        "run_id": "TEST-20260131T0900", "analyzed_at": "2026-01-31T08:00:00+00:00",
        "_meta": {"run_mode": "delta", "saved_at": "2026-01-31T10:30:00+00:00"}}})
    check("the signal is timed 10:30, when its run saved it, not 08:00 as its row says",
          bt.signal_time(sigs[0]) == t("2026-01-31 10:30"), sigs[0].get("issued_at"))

    # Price dips through the zone at 09:00, before the signal existed, and
    # again on 2 Feb. Only the second dip can fill it.
    hist = bars({"2026-01-31 09:00": (102.0, 102.0, 98.5, 99.5),
                 "2026-02-02 09:00": (102.0, 102.0, 98.5, 99.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = score(sigs, {"TEST": hist}, "2026-03-31 00:00")[0]
    check("a dip at 09:00, before the signal existed, does not fill it; the one on 2 Feb does",
          str(r.get("fill_time_utc"))[:10] == "2026-02-02", r.get("fill_time_utc"))

    # Without the saved output, the run's cascade file: its last step's end.
    sigs = store({"TEST-20260131T0900_cascade.json": {
        "run_id": "TEST-20260131T0900", "started_at": "2026-01-31T09:00:05+00:00",
        "steps": [{"timeframe": "1D", "completed_at": "2026-01-31T09:40:00+00:00"},
                  {"timeframe": "signals", "completed_at": "2026-01-31T10:20:00+00:00"}]}})
    check("without it, the cascade file's last finished step (10:20) times the signal",
          bt.signal_time(sigs[0]) == t("2026-01-31 10:20"), sigs[0].get("issued_at"))

    # No run file at all: the row's own time stands, and the result says so.
    sigs = store({})
    check("with no run file the row's own time is used, and named as such",
          bt.signal_time(sigs[0]) == t("2026-01-31 08:00")
          and sigs[0].get("issued_at_source") == "row timestamp",
          (sigs[0].get("issued_at"), sigs[0].get("issued_at_source")))


@section("B. New runs record when they issued their signals, and keep every run file")
def _history_writer():
    import src.engine.history as hist_mod
    from unittest.mock import patch

    def run_output(run_id):
        return {"run_id": run_id, "analyzed_at": "2026-01-31T08:00:00+00:00", "current_price": 102.0,
                "scenarios": [], "signals": [{
                    "signal_id": "TEST_SWING_LONG_A", "signal_type": "NEW", "direction": "LONG",
                    "trade_horizon": "swing", "entry_zone": [99.0, 100.0], "stop_loss": 95.0,
                    "targets": [105.0, 110.0], "validity": "14d",
                    "entry_trigger": {"entry_model": "ew_count_fib_retrace"}}]}

    with tempfile.TemporaryDirectory() as d, patch.object(hist_mod, "HISTORY_DIR", Path(d)):
        # A full run, then a delta run that inherited its analysis time.
        hist_mod.save_history("TEST", run_output("TEST-20260131T0700"), 1.0, "full")
        hist_mod.save_history("TEST", run_output("TEST-20260131T0900"), 0.5, "delta")
        files = sorted(p.name for p in (Path(d) / "TEST").glob("*.json"))
        rows = [json.loads(x) for x in (Path(d) / "TEST" / "trades.jsonl").read_text().splitlines()]
        saved = [bt.run_save_times(Path(d) / "TEST").get(r["run_id"], (None,))[0] for r in rows]
    check("the delta run's output is a file of its own; the full run's is kept",
          len(files) == 2, files)
    check("every trades.jsonl row records when it was issued (the run's save time)",
          all(r.get("issued_at") and r.get("issued_at") == s for r, s in zip(rows, saved)),
          [(r.get("issued_at"), s) for r, s in zip(rows, saved)])


@section("C. test_stop_placement.py counts every closed trade")
def _stop_placement():
    import test_stop_placement as tsp
    closed = getattr(tsp, "CLOSED", getattr(tsp, "TERMINAL", ()))
    # A winner through all three targets: the engine says "ALL_TARGETS". The
    # script's old list said "ALL_TARGETS_HIT", so such winners were dropped.
    hist = bars({"2026-02-01 02:00": (102.0, 102.0, 98.5, 99.5),
                 "2026-02-01 06:00": (100.0, 116.0, 100.0, 115.5)},
                "2026-01-10 00:00", "2026-03-31 23:00")
    r = tsp._run(signal(), None, hist)
    check("a trade through all its targets counts as closed",
          r is not None and r.get("outcome") in closed, (r or {}).get("outcome"))
    # A signal that expired unfilled has no R: it must not count as closed.
    r = tsp._run(signal(trade_horizon="intraday", validity="24h"), None,
                 bars({}, "2026-01-10 00:00", "2026-03-31 23:00"))
    check("a signal that expired unfilled does not count as closed",
          r is not None and r.get("outcome") not in closed, (r or {}).get("outcome"))


# ═══════════════════════════════════════════════════════════════

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
