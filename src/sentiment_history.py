"""
src/sentiment_history.py — Reconstruct sentiment as it stood on a past date
═══════════════════════════════════════════════════════════════════════════

historical_analysis.py used to withhold the entire sentiment block, because
every fetcher in data.py returns "now" and feeding today's readings into a run
pretending to be months ago is a straight lookahead leak. But withholding all
~40 fields handicapped the backtest far more than the leak required: most of
them ARE retrievable historically (see build_sentiment_history.py).

The obvious implementation — recompute each field from the cache — would mean
hand-porting ~20 derivation formulas (breadth spreads, yield direction,
gold/silver signals, credit stress) out of data.py. Those would then drift
silently from the live versions, and a backtest whose derived signals disagree
with production is worse than no backtest.

So instead this patches the two SOURCES and calls the real live functions
unchanged:

  yfinance      yf.download is wrapped to return only bars up to as_of. Every
                price-derived field — the whole breadth block, yields, TIP,
                gold/silver — is then computed by data.py's own code, so it
                cannot drift. This is the same trick as truncating OHLCV,
                applied to the sentiment series.
  HTTP fetchers fetch_funding_rate / _open_interest_hist / _long_short_ratio /
                _taker_volume / _cot_data and the fear & greed call are swapped
                for cache readers, because those hit APIs that only serve a
                recent window (or, for OKX/Bybit, need a different venue than
                production uses).

Anything the cache cannot supply is simply absent, exactly as it would be if
the live fetcher had failed — never invented, never carried forward from today.
"""

import json
import datetime as dt
from contextlib import contextmanager
from unittest.mock import patch

import pandas as pd

from .config import PROJECT_ROOT

CACHE = PROJECT_ROOT / "_cache" / "sentiment_history" / "daily.json"


def load_cache() -> dict | None:
    if not CACHE.exists():
        return None
    try:
        return json.loads(CACHE.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def _rows_upto(series: dict, as_of: str, field: str, limit: int) -> list[tuple[str, float]]:
    """The last `limit` dated values of `field` at or before as_of, oldest first."""
    out = [(d, v[field]) for d, v in series.items() if d <= as_of and field in v]
    out.sort()
    return out[-limit:]


@contextmanager
def sentiment_as_of(as_of_date: str):
    """Make every sentiment source in data.py answer as of `as_of_date`.

    Used around the real fetch_sentiment / fetch_index_extras /
    fetch_commodity_extras / fetch_crypto_derivatives calls so their derived
    fields are produced by production code rather than a parallel
    reimplementation.
    """
    cache = load_cache() or {}
    series = cache.get("series", {})
    cutoff = pd.Timestamp(as_of_date)

    import yfinance as _yf
    real_download = _yf.download

    def truncated_download(tickers, *a, **kw):
        """Serve a window ENDING at as_of, wide enough for the caller's lookback.

        data.py asks for relative periods ("30d", "10d") then indexes back with
        .iloc[-5] / .iloc[-20], so the window is over-fetched 4x and truncated —
        leaving enough bars for the deepest lookback without leaking anything
        after the cutoff.
        """
        period = kw.pop("period", None)
        days = 400
        if isinstance(period, str) and period.endswith("d"):
            try:
                days = max(int(period[:-1]) * 4, 60)
            except ValueError:
                pass
        elif isinstance(period, str) and period.endswith("y"):
            days = 400
        kw.pop("start", None)
        kw.pop("end", None)
        df = real_download(
            tickers,
            start=(cutoff - pd.Timedelta(days=days)).date().isoformat(),
            end=(cutoff + pd.Timedelta(days=1)).date().isoformat(),
            *a, **kw,
        )
        if df is None or df.empty:
            return df
        idx = df.index
        if getattr(idx, "tz", None) is not None:
            df = df.copy()
            df.index = idx.tz_localize(None)
        return df[df.index <= cutoff]

    # ── cache-backed replacements for the non-price sources ──
    def fake_funding(symbol, limit=30):
        rows = _rows_upto(series, as_of_date, "funding_rate", limit)
        return [{"time": d, "rate": v} for d, v in rows] or None

    def fake_oi(symbol, period="1d", limit=30):
        rows = _rows_upto(series, as_of_date, "open_interest", limit)
        return [{"time": d, "oi_value_usd": v} for d, v in rows] or None

    def fake_ls(symbol, period="1d", limit=15):
        rows = _rows_upto(series, as_of_date, "ls_ratio", limit)
        return [{"time": d, "ratio": v} for d, v in rows] or None

    def fake_taker(symbol, period="1d", limit=15):
        rows = _rows_upto(series, as_of_date, "taker_buy_sell_ratio", limit)
        return [{"time": d, "buy_sell_ratio": v} for d, v in rows] or None

    def fake_cot(market="GOLD"):
        rows = _rows_upto(series, as_of_date, "cot_managed_money_net", 1)
        if not rows:
            return None
        d, v = rows[-1]
        return {"cot_report_date": d, "cot_managed_money_net": v}

    def fake_fng():
        """fear & greed is read inline in fetch_sentiment via requests.get, so
        that call is intercepted rather than a named function."""
        rows_i = _rows_upto(series, as_of_date, "fear_greed_index", 1)
        rows_l = _rows_upto(series, as_of_date, "fear_greed_label", 1)
        if not rows_i:
            return None
        return {"value": str(int(rows_i[-1][1])),
                "value_classification": rows_l[-1][1] if rows_l else ""}

    real_get = __import__("requests").get

    def patched_get(url, *a, **kw):
        if "alternative.me/fng" in str(url):
            d = fake_fng()

            class _R:
                status_code = 200
                def json(self_inner):
                    return {"data": [d]} if d else {"data": []}
                def raise_for_status(self_inner):
                    return None
            return _R()
        return real_get(url, *a, **kw)

    from . import data as _data
    with patch.object(_yf, "download", truncated_download), \
         patch.object(_data, "yf", _yf), \
         patch.object(_data, "fetch_funding_rate", fake_funding), \
         patch.object(_data, "fetch_open_interest_hist", fake_oi), \
         patch.object(_data, "fetch_long_short_ratio", fake_ls), \
         patch.object(_data, "fetch_taker_volume", fake_taker), \
         patch.object(_data, "fetch_cot_data", fake_cot), \
         patch.object(_data.requests, "get", patched_get):
        yield


def build_sentiment_as_of(asset_info: dict, as_of_date: str) -> tuple[dict, list[str]]:
    """The same sentiment dict the live pipeline builds, as of `as_of_date`.

    Returns (sentiment, missing_field_names). Missing fields are reported so a
    run records what it could NOT see rather than silently pretending the input
    set was complete.
    """
    from .data import (fetch_sentiment, fetch_index_extras,
                       fetch_commodity_extras, fetch_crypto_derivatives)

    asset_type = asset_info["type"]

    # The cache holds ONE venue symbol's derivatives (BTCUSDT by default) and
    # ONE COT market (GOLD). sentiment_as_of's fake_funding/_oi/_ls/_taker
    # ignore the symbol they are handed and fake_cot ignores its market, so
    # asking for ETHUSD here would silently serve BTC's funding rate, open
    # interest and long/short ratio as if they were ETH's — contaminating the
    # accumulated backtest sample in a way nothing downstream could detect.
    # Refuse to reconstruct what the cache cannot actually answer for.
    cache = load_cache() or {}
    cache_futures = (cache.get("symbol") or "").upper()
    want_futures = (asset_info.get("binance_futures") or "").upper()
    crypto_matches = bool(want_futures) and want_futures == cache_futures
    mismatched: list[str] = []

    with sentiment_as_of(as_of_date):
        sentiment = fetch_sentiment(asset_type)
        if asset_type == "index":
            sentiment.update(fetch_index_extras(asset_info["symbol"]))
        elif asset_type == "crypto" and asset_info.get("binance_futures"):
            if crypto_matches:
                sentiment.update(fetch_crypto_derivatives(want_futures))
            else:
                mismatched = ["funding_rate_latest", "oi_latest_usd",
                              "ls_ratio_latest", "taker_ratio_latest"]
        elif asset_type == "commodity":
            sentiment.update(fetch_commodity_extras(asset_info["symbol"]))
            # fake_cot serves the cache's COT market (GOLD) regardless of the
            # market asked for, and fetch_commodity_extras files the result under
            # cot_{market} — so silver comes back as "cot_silver" holding gold's
            # numbers verbatim (verified identical payload). Only the gold
            # contract may keep it.
            # NOTE: the ticker lives under "ticker"; "symbol" is the display name
            # ("XAUUSD"), and keying off that strips COT from gold as well.
            if asset_info.get("ticker", "").upper() != "GC=F":
                for k in [k for k in sentiment if k.startswith("cot_")]:
                    sentiment.pop(k, None)
                    mismatched.append(k)

    expected = {
        "crypto": ["fear_greed_index", "dxy_last", "funding_rate_latest",
                   "oi_latest_usd", "ls_ratio_latest", "taker_ratio_latest"],
        "index": ["vix", "put_call_ratio", "nominal_10y_yield", "breadth_5d_spread"],
        "commodity": ["gold_silver_ratio", "nominal_10y_yield", "tip_etf_price"],
    }.get(asset_type, [])
    missing = [f for f in expected if f not in sentiment]
    for f in mismatched:
        if f not in missing:
            missing.append(f)
    if missing:
        note = (
            "These inputs could not be reconstructed for this date and are ABSENT, "
            "not neutral: " + ", ".join(missing) + ". Do not infer them."
        )
        if mismatched:
            note += (
                f" (The sentiment cache holds {cache_futures or 'no'} derivatives and "
                "GOLD COT only; fields belonging to a different market are withheld "
                "rather than substituted.)"
            )
        sentiment["_unavailable_fields"] = note
    return sentiment, missing
