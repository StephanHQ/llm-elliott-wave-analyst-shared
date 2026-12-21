#!/usr/bin/env python3
"""
test_price_download.py — price downloads are retried, and loud when they fail

Plain assertions, no test framework, no network: yfinance, the waits and the
DNS probe are all replaced by fakes.

The weekly live run was lost on 26 Oct, 2 Nov, 9 Nov and 23 Nov 2026: the Mac
had just woken, its network was not up, and the first download came back empty
("possibly delisted; no price data found") with nothing trying again.

Usage:
    python test_price_download.py
"""

import io
import logging
import traceback
from contextlib import redirect_stdout
from unittest.mock import patch

import pandas as pd

import src.data as data

FAILURES = []


def check(name, condition, detail=""):
    print(f"  {'✓' if condition else '✗'} {name}" + ("" if condition else f"  {detail}"))
    if not condition:
        FAILURES.append(name)


def section(title):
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


def frame():
    idx = pd.date_range("2026-11-30", periods=3, freq="1D")
    return pd.DataFrame({"Open": [1.0, 2.0, 3.0], "High": [1.5, 2.5, 3.5], "Low": [0.5, 1.5, 2.5],
                         "Close": [1.2, 2.2, 3.2], "Volume": [10, 20, 30]}, index=idx)


class FakeYahoo:
    """yf.download replaced: returns the scripted results in turn (None means
    an empty frame, logged the way yfinance logs it) and records the calls."""

    def __init__(self, script):
        self.script, self.calls = list(script), []

    def __call__(self, ticker, **kw):
        self.calls.append(ticker)
        result = self.script.pop(0) if self.script else None
        if result is None:
            logging.getLogger("yfinance").error(
                f"${ticker}: possibly delisted; no price data found (period={kw.get('period')})")
            return pd.DataFrame()
        return result


def patched(fake, waits, dns="cannot resolve query2.finance.yahoo.com: [Errno 8] nodename nor servname"):
    """The fakes in place; create=True so the old code (which has no _sleep
    or _dns_problem) can be tested too."""
    return (patch("src.data.yf.download", fake),
            patch("src.data._sleep", waits.append, create=True),
            patch("src.data._dns_problem", lambda *a, **k: dns, create=True))


@section("1. A failed download is tried again, with growing waits")
def _retry():
    fake, waits = FakeYahoo([None, None, frame()]), []
    a, b, c = patched(fake, waits)
    with a, b, c, redirect_stdout(io.StringIO()):
        df = data.fetch_ohlcv("BTC-USD", "30d", "30m")
    check("two empty answers, then data: the data comes back", len(df) == 3, len(df))
    check("...after 3 tries, waiting 15 s and then 30 s", (len(fake.calls), waits) == (3, [15, 30]),
          (len(fake.calls), waits))


@section("2. A download that never works fails loudly, with the reason")
def _loud():
    fake, waits = FakeYahoo([]), []
    a, b, c = patched(fake, waits)
    out = io.StringIO()
    with a, b, c, redirect_stdout(out):
        try:
            data.fetch_ohlcv("BTC-USD", "30d", "30m")
            raised = None
        except ValueError as e:
            raised = e
    text = str(raised)
    check("it raises a PriceDataError (still a ValueError for old handlers)",
          type(raised).__name__ == "PriceDataError", type(raised).__name__)
    check("...after 6 tries over 7.75 minutes (15+30+60+120+240 s)",
          len(fake.calls) == 6 and sum(waits) == 465, (len(fake.calls), waits))
    check("...naming the ticker, yfinance's own words and the network problem",
          "BTC-USD" in text and "possibly delisted" in text and "cannot resolve" in text, text)


@section("3. The current price survives a failing live quote and an empty first answer")
def _price():
    class NoQuote:
        def __init__(self, ticker):
            pass

        @property
        def fast_info(self):
            raise ConnectionError("network is down")

    fake, waits = FakeYahoo([None, frame()]), []
    a, b, c = patched(fake, waits)
    out = io.StringIO()
    with a, b, c, patch("src.data.yf.Ticker", NoQuote), redirect_stdout(out):
        price = data.get_current_price("BTC-USD")
    check("it falls back to the last daily close (3.2), retrying the empty answer",
          price == 3.2, price)
    check("...and says that the live price failed", "live price failed" in out.getvalue(),
          out.getvalue())


@section("4. Side data that cannot be downloaded is left out, and the run says so")
def _side():
    fake, waits = FakeYahoo([]), []
    a, b, c = patched(fake, waits)
    out = io.StringIO()
    with a, b, c, redirect_stdout(out):
        result = data.fetch_vix()
    check("the VIX block is missing (None), the run goes on", result is None, result)
    check("...after 3 quick tries, with a printed line naming what is left out",
          len([t for t in fake.calls if t == "^VIX"]) == 3 and "^VIX left out of this run" in out.getvalue(),
          (fake.calls, out.getvalue()[:200]))


print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
