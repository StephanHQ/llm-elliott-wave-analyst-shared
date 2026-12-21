#!/usr/bin/env python3
"""
test_as_of_time.py — known-answer checks for when an as-of signal is issued

An as-of run (historical_analysis.py) keeps the daily bar of its as-of day
and takes that bar's close as the current price, so its data runs to the
close of that bar. Its signals were stamped 16:00 UTC on the as-of day: for
a run made later, before its data ended (Bitcoin's daily bar closes at
24:00 UTC), so the scorer played signals on prices the model had already
seen; for a run made early on the as-of day itself (the monthly job), hours
after the signal existed. Now a signal is issued at the close of the as-of
day's daily bar, or when the run saved it if that came first.

Plain assertions, no test framework, no network, no Claude call.

Usage:
    python test_as_of_time.py
"""

import json
import tempfile
import traceback
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import src.backtest as bt
import historical_analysis as ha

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


def issue_time(*args):
    fn = getattr(bt, "as_of_issue_time", None)
    if fn is None:
        raise AttributeError("src.backtest has no as_of_issue_time (the code before this fix)")
    return fn(*args)


def t(s: str) -> pd.Timestamp:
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


CLOSE = "close of the as-of day's daily bar"
EARLY = "run saved, before the as-of day's daily bar closed"


# ═══════════════════════════════════════════════════════════════
# 1. The close of the as-of day's daily bar, per market
# ═══════════════════════════════════════════════════════════════

@section("1. An as-of signal is issued at the close of the as-of day's daily bar, or when its run saved it")
def _rule():
    cases = [
        # Bitcoin's daily bar is a UTC calendar day: it closes at 24:00 UTC.
        # The Test 1 run of 1 Jul 2024 was made on 27 Aug 2026.
        (("BTCUSD", "2024-07-01", "2026-08-27T09:54:40+00:00"), ("2024-07-02T00:00:00+00:00", CLOSE),
         "Bitcoin, 1 Jul 2024, run made in Aug 2026: 2 Jul 00:00 UTC"),
        # The S&P 500 closes at 16:00 New York: 20:00 UTC in summer time,
        # 21:00 UTC in winter time.
        (("SPXUSD", "2026-09-01", "2026-12-17T00:00:00+00:00"), ("2026-09-01T20:00:00+00:00", CLOSE),
         "S&P 500, 1 Sep 2026 (New York summer time): 20:00 UTC"),
        (("SPXUSD", "2026-12-01", "2026-12-17T00:00:00+00:00"), ("2026-12-01T21:00:00+00:00", CLOSE),
         "S&P 500, 1 Dec 2026 (New York winter time): 21:00 UTC"),
        # Gold futures close by 17:00 New York.
        (("XAUUSD", "2026-10-01", "2026-12-17T00:00:00+00:00"), ("2026-10-01T21:00:00+00:00", CLOSE),
         "gold, 1 Oct 2026: 17:00 New York = 21:00 UTC"),
        (("XAUUSD", "2026-12-01", None), ("2026-12-01T22:00:00+00:00", CLOSE),
         "gold, 1 Dec 2026, no save time known: 22:00 UTC"),
        # The monthly job runs on the as-of day itself, before that close:
        # its S&P 500 run of 1 Sep 2026 saved at 07:25:10 UTC.
        (("SPXUSD", "2026-09-01", "2026-09-01T07:25:10+00:00"), ("2026-09-01T07:25:10+00:00", EARLY),
         "a run made on the as-of day before the close: issued when it saved (07:25:10 UTC)"),
        (("BTCUSD", "2026-10-01", "2026-10-01T01:25:00+00:00"), ("2026-10-01T01:25:00+00:00", EARLY),
         "Bitcoin's monthly run of 1 Oct 2026, saved 01:25 UTC: issued then"),
        (("BTCUSD", "2026-10-01", "2026-10-02T00:00:00+00:00"), ("2026-10-02T00:00:00+00:00", CLOSE),
         "saved exactly at the close: the close"),
        # A market the symbol table does not know: the end of the day in UTC,
        # after every market's daily close.
        (("TEST", "2026-01-31", None),
         ("2026-02-01T00:00:00+00:00", "end of the as-of day in UTC (market of no known type)"),
         "a market of no known type: the end of the as-of day in UTC"),
    ]
    for args, (when, why), name in cases:
        got = issue_time(*args)
        check(name, (got[0].isoformat(), got[1]) == (when, why), got)


# ═══════════════════════════════════════════════════════════════
# 2-4. The scorer plays an as-of signal from when it was issued
# ═══════════════════════════════════════════════════════════════

# A Bitcoin as-of signal for 31 Jan 2026, stored as rows were until 18 Dec
# 2026: stamped 16:00 UTC that day. Its run saw the whole daily bar of 31 Jan,
# up to 24:00 UTC, and its price (102.0) is that bar's close.
OLD_ROW = {
    "timestamp": "2026-01-31T16:00:00+00:00", "as_of_date": "2026-01-31",
    "run_mode": "historical_backtest", "price_at_signal": 102.0,
    "signal_id": "BTCUSD_SWING_LONG_20260131_A", "signal_type": "NEW", "issued": True,
    "trade_horizon": "swing", "direction": "LONG",
    "entry_zone": [99.0, 100.0], "stop_loss": 95.0, "targets": [105.0, 110.0, 115.0],
    "entry_model": "ew_count_fib_retrace", "validity": "14d",
}
# At 18:00 UTC on 31 Jan price dips to 94 and comes back by the close: a bar
# the model saw. It would fill the limit at the zone middle (99.5) and reach
# the stop (95) in the same bar: -1R. After the close, on 1 Feb, a dip to
# 98.5 fills it and a run to 116 takes every target: +2.17R gross
# (risk 4.5; 40% at 105, 35% at 110, 25% at 115: 9.75 / 4.5).
PATH = {"2026-01-31 18:00": (102.0, 102.0, 94.0, 96.0),
        "2026-02-01 02:00": (102.0, 102.0, 98.5, 99.5),
        "2026-02-01 06:00": (100.0, 116.0, 100.0, 115.5)}
PRICES = {"BTCUSD": bars(PATH, "2026-01-10 00:00", "2026-03-31 23:00")}
AS_OF = t("2026-03-31 23:00")


def store(tmp: Path, run_saved_at: str | None) -> Path:
    """A project folder with OLD_ROW in _backtest_history and, if run_saved_at
    is given, its run's file in _backtest_store (as historical_analysis.py
    lays them out). Returns the _backtest_history folder."""
    hist = tmp / "_backtest_history" / "BTCUSD"
    hist.mkdir(parents=True)
    (hist / "trades.jsonl").write_text(json.dumps(OLD_ROW) + "\n")
    if run_saved_at:
        runs = tmp / "_backtest_store" / "BTCUSD"
        runs.mkdir(parents=True)
        (runs / "20260131.json").write_text(json.dumps(
            {"_backtest_meta": {"as_of_date": "2026-01-31", "generated_at": run_saved_at}}))
    return tmp / "_backtest_history"


@section("2. A past-data signal starts at the close of its as-of day, not on prices its model saw")
def _past_data():
    with tempfile.TemporaryDirectory() as tmp:
        rows = bt.load_signals(store(Path(tmp), "2026-08-27T09:54:40+00:00"), "BTCUSD")
        check("the row loads", len(rows) == 1, rows)
        check("issued at 1 Feb 00:00 UTC, the close of 31 Jan's daily bar (the run was made in August)",
              (rows[0].get("issued_at"), rows[0].get("issued_at_source"))
              == ("2026-02-01T00:00:00+00:00", CLOSE),
              (rows[0].get("issued_at"), rows[0].get("issued_at_source")))
        r = bt.score_signals(rows, PRICES, as_of_utc=AS_OF)[0]
        check("so the 18:00 dip on 31 Jan, inside the bar the model saw, does not count: "
              "it fills at 99.5 on 1 Feb 02:00 and takes every target, +2.17R gross",
              (r["status"], r["fill_time_utc"], r["exit_reason"], r["r_gross"])
              == ("filled", "2026-02-01T02:00:00+00:00", "ALL_TARGETS", 2.17),
              (r["status"], r["fill_time_utc"], r["exit_reason"], r["r_gross"]))


@section("3. A run made on the as-of day itself issues its signal when it saved it")
def _same_day():
    with tempfile.TemporaryDirectory() as tmp:
        rows = bt.load_signals(store(Path(tmp), "2026-01-31T03:20:00+00:00"), "BTCUSD")
        check("issued at 03:20 UTC on 31 Jan, when the run saved it (not 16:00)",
              (rows[0].get("issued_at"), rows[0].get("issued_at_source"))
              == ("2026-01-31T03:20:00+00:00", EARLY),
              (rows[0].get("issued_at"), rows[0].get("issued_at_source")))
        r = bt.score_signals(rows, PRICES, as_of_utc=AS_OF)[0]
        check("then the 18:00 dip came after the signal: it fills at 99.5 and stops at 95, -1.00R gross",
              (r["status"], r["fill_time_utc"], r["exit_reason"], r["r_gross"])
              == ("filled", "2026-01-31T18:00:00+00:00", "STOP_LOSS", -1.0),
              (r["status"], r["fill_time_utc"], r["exit_reason"], r["r_gross"]))


@section("4. Without its run's file, an as-of row is issued at the close of the as-of day")
def _no_run_file():
    with tempfile.TemporaryDirectory() as tmp:
        rows = bt.load_signals(store(Path(tmp), None), "BTCUSD")
        check("issued at 1 Feb 00:00 UTC",
              (rows[0].get("issued_at"), rows[0].get("issued_at_source"))
              == ("2026-02-01T00:00:00+00:00", CLOSE),
              (rows[0].get("issued_at"), rows[0].get("issued_at_source")))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "_history" / "BTCUSD").mkdir(parents=True)
        live = {k: v for k, v in OLD_ROW.items() if k not in ("as_of_date", "run_mode")}
        live["issued_at"] = "2026-01-31T16:05:00+00:00"
        (tmp / "_history" / "BTCUSD" / "trades.jsonl").write_text(json.dumps(live) + "\n")
        rows = bt.load_signals(tmp / "_history", "BTCUSD")
        check("control: a live row keeps its own issued_at",
              (rows[0]["issued_at"], rows[0]["issued_at_source"]) == ("2026-01-31T16:05:00+00:00", "row issued_at"),
              (rows[0]["issued_at"], rows[0]["issued_at_source"]))


# ═══════════════════════════════════════════════════════════════
# 5-6. historical_analysis.py stamps what it saves
# ═══════════════════════════════════════════════════════════════

OUTPUT = {
    "run_id": "BTCUSD-BT-2026-01-31", "current_price": 102.0,
    "signals": [{
        "signal_id": "BTCUSD_SWING_LONG_20260131_A", "signal_type": "NEW", "direction": "LONG",
        "entry_zone": [99.0, 100.0], "stop_loss": 95.0, "targets": [105.0, 110.0, 115.0],
        "trade_horizon": "swing", "validity": "14d",
        "entry_trigger": {"entry_model": "ew_count_fib_retrace", "confirmation_levels": {}},
    }],
}


class _At0320(datetime):
    """A clock that reads 31 Jan 2026 03:20 UTC: a run made on its as-of day."""
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 1, 31, 3, 20, tzinfo=timezone.utc)


def saved_rows(tmp: Path, clock=None) -> tuple[list[dict], dict]:
    with patch.object(ha, "BACKTEST_STORE", tmp / "_backtest_store"), \
            patch.object(ha, "BACKTEST_HISTORY", tmp / "_backtest_history"):
        if clock:
            with patch.object(ha, "datetime", clock):
                ha.save_backtest_run("BTCUSD", "2026-01-31", json.loads(json.dumps(OUTPUT)), 0.5)
        else:
            ha.save_backtest_run("BTCUSD", "2026-01-31", json.loads(json.dumps(OUTPUT)), 0.5)
    rows = [json.loads(x) for x in
            (tmp / "_backtest_history" / "BTCUSD" / "trades.jsonl").read_text().splitlines() if x.strip()]
    meta = json.loads((tmp / "_backtest_store" / "BTCUSD" / "20260131.json").read_text())["_backtest_meta"]
    return rows, meta


@section("5. save_backtest_run writes the issue time, its source and the run into every row")
def _save():
    with tempfile.TemporaryDirectory() as tmp:
        rows, meta = saved_rows(Path(tmp))
        r = rows[0] if rows else {}
        check("a past-data run: the row's time is 1 Feb 00:00 UTC, the close of the as-of day (not 16:00)",
              (r.get("timestamp"), r.get("issued_at"), r.get("issued_at_source"))
              == ("2026-02-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00", CLOSE),
              {k: r.get(k) for k in ("timestamp", "issued_at", "issued_at_source")})
        check("the row names its run", r.get("run_id") == "BTCUSD-BT-2026-01-31", r.get("run_id"))
        check("the run's file records the same issue time",
              meta.get("issued_at") == "2026-02-01T00:00:00+00:00", meta)
        loaded = bt.load_signals(Path(tmp) / "_backtest_history", "BTCUSD")
        r = bt.score_signals(loaded, PRICES, as_of_utc=AS_OF)[0]
        check("scored as saved: +2.17R gross from 1 Feb", (r["fill_time_utc"], r["r_gross"])
              == ("2026-02-01T02:00:00+00:00", 2.17), (r["fill_time_utc"], r["r_gross"]))
    with tempfile.TemporaryDirectory() as tmp:
        rows, meta = saved_rows(Path(tmp), clock=_At0320)
        r = rows[0] if rows else {}
        check("a run saved at 03:20 UTC on its as-of day: the row's time is 03:20 UTC",
              (r.get("timestamp"), r.get("issued_at"), r.get("issued_at_source"))
              == ("2026-01-31T03:20:00+00:00", "2026-01-31T03:20:00+00:00", EARLY),
              {k: r.get(k) for k in ("timestamp", "issued_at", "issued_at_source")})
        check("its run's file: saved 03:20, issued 03:20",
              (meta.get("generated_at"), meta.get("issued_at"))
              == ("2026-01-31T03:20:00+00:00", "2026-01-31T03:20:00+00:00"), meta)


@section("6. run_historical_analysis dates its output at the close of the as-of day")
def _analyzed_at():
    def ohlcv(ticker, period, interval):
        idx = pd.date_range("2020-01-01", periods=2000, freq="D")
        return pd.DataFrame({"Open": 100.0, "High": 105.0, "Low": 95.0, "Close": 102.0,
                             "Volume": 1000.0}, index=idx)

    def cascade_steps(*args, progress=None, **kwargs):
        return progress, 0.0, {}, {}

    with tempfile.TemporaryDirectory() as tmp:
        with patch("historical_analysis.fetch_ohlcv", side_effect=ohlcv), \
                patch("historical_analysis.run_cascade_steps", side_effect=cascade_steps), \
                patch("historical_analysis.save_backtest_run") as save_run, \
                patch("historical_analysis.display"), \
                patch("historical_analysis.generate_telegram_message", return_value={"send": False}), \
                patch("historical_analysis.BACKTEST_STORE", Path(tmp)):
            out = ha.run_historical_analysis("BTCUSD", "2024-06-15", profile_name="swing",
                                             show_output=False, sentiment_mode="blind")
    check("the run completes", out is not None and save_run.called, out)
    check("analyzed_at is 16 Jun 2024 00:00 UTC, the close of 15 Jun's daily bar (not 16:00 on 15 Jun)",
          (out or {}).get("analyzed_at") == "2024-06-16T00:00:00+00:00", (out or {}).get("analyzed_at"))


# ═══════════════════════════════════════════════════════════════

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
