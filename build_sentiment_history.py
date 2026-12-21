#!/usr/bin/env python3
"""
build_sentiment_history.py — Cache 6 months of daily sentiment locally
══════════════════════════════════════════════════════════════════════

historical_analysis.py withholds the whole sentiment block because every
live fetcher returns only "now". Most of those fields ARE retrievable
historically — they're daily series, or APIs that accept a date range — so
withholding all ~40 handicapped the backtest far more than the leak required.

This pulls each one back 6 months and stores it keyed by date, so a historical
run can be handed the readings as they stood on its as-of date.

Source per field, and why:

  yfinance dailies    dxy, vix, 10y yield, TIP, RSP/SPY/IWM/XLU/XLK/HYG, GC/SI
                      Just price series — the same truncation OHLCV already gets.
  alternative.me      fear & greed, full archive via limit=0 (~3,100 days).
  Binance             funding rate — /fapi/v1/fundingRate honours startTime.
  Bybit               open interest + account (long/short) ratio.
                      Binance's /futures/data/* endpoints reject any startTime
                      older than 30 days (-1130), verified; Bybit v5 serves the
                      same measures for 180 days.
  OKX (rubik)         taker buy/sell volume — the one field Bybit has no
                      equivalent for — plus its own long/short ratio and open
                      interest, stored under okx_* keys. Keeping a full
                      single-venue set matters because mixing exchanges makes
                      the three positioning measures mutually inconsistent;
                      a consumer wanting internal consistency can take the okx_*
                      set wholesale. OKX caps hard at 180 days (asking 365 or
                      730 still returns 180).
  CBOE                total put/call — UNAVAILABLE. The documented totalpc.csv URL
                      now serves an HTML page and every cdn.cboe.com path tried
                      returns 403. This also means src/data.py's live
                      fetch_put_call_ratio() has been silently returning None.
  CFTC                COT — per-year zips, the existing fetcher already takes a year.

NOT recoverable: CBOE put/call (endpoint retired/gated) — left absent rather
than approximated, and flagged in the output.

Re-running MERGES into the existing cache rather than replacing it: the exchange
windows are a rolling 180-day cap, so each rebuild would otherwise drop as many
days off the head as it gains at the tail, and any field whose fetch failed that
run (they fail randomly, one symbol at a time) would be deleted outright.

Usage:
    python build_sentiment_history.py            # 180 days, merged into the cache
    python build_sentiment_history.py --days 365
"""
import argparse, io, json, time, zipfile
import datetime as dt
from pathlib import Path

import requests
import pandas as pd
import yfinance as yf

from src.config import PROJECT_ROOT

OUT = PROJECT_ROOT / "_cache" / "sentiment_history"
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

YF_SERIES = {
    "dxy": "DX-Y.NYB", "vix": "^VIX", "nominal_10y_yield": "^TNX",
    "tip_etf_price": "TIP", "rsp": "RSP", "spy": "SPY", "iwm": "IWM",
    "xlu": "XLU", "xlk": "XLK", "hyg": "HYG", "gold": "GC=F", "silver": "SI=F",
}


def _merge(store: dict, date: str, key: str, value):
    if value is None or (isinstance(value, float) and value != value):
        return
    store.setdefault(date, {})[key] = value


def fetch_yf(days: int, store: dict):
    start = (dt.date.today() - dt.timedelta(days=days + 10)).isoformat()
    for name, ticker in YF_SERIES.items():
        try:
            df = yf.download(ticker, start=start, interval="1d", progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            if df.empty:
                print(f"    ⚠ {name} ({ticker}): no data"); continue
            for ts, row in df.iterrows():
                _merge(store, ts.date().isoformat(), name, round(float(row["Close"]), 4))
            print(f"    ✓ {name:18} {len(df):>4} bars  ({df.index[0].date()} → {df.index[-1].date()})")
        except Exception as e:
            print(f"    ⚠ {name} ({ticker}) failed: {str(e)[:60]}")


def fetch_fear_greed(store: dict):
    try:
        r = requests.get("https://api.alternative.me/fng/?limit=0", timeout=30).json()
        n = 0
        for d in r["data"]:
            date = dt.datetime.fromtimestamp(int(d["timestamp"])).date().isoformat()
            _merge(store, date, "fear_greed_index", int(d["value"]))
            _merge(store, date, "fear_greed_label", d["value_classification"])
            n += 1
        print(f"    ✓ fear_greed        {n:>4} days (full archive)")
    except Exception as e:
        print(f"    ⚠ fear_greed failed: {str(e)[:60]}")


def fetch_funding(symbol: str, days: int, store: dict):
    """Binance honours startTime here (unlike /futures/data/*), paginated 1000/call."""
    end = int(time.time() * 1000)
    start = end - days * 86400 * 1000
    got, cursor = 0, start
    try:
        while cursor < end:
            r = requests.get("https://fapi.binance.com/fapi/v1/fundingRate",
                             params={"symbol": symbol, "startTime": cursor,
                                     "endTime": end, "limit": 1000}, timeout=20).json()
            if not isinstance(r, list) or not r:
                break
            for x in r:
                date = dt.datetime.fromtimestamp(int(x["fundingTime"]) / 1000).date().isoformat()
                store.setdefault(date, {}).setdefault("_funding", []).append(float(x["fundingRate"]))
            got += len(r)
            nxt = int(r[-1]["fundingTime"]) + 1
            if nxt <= cursor:
                break
            cursor = nxt
            if len(r) < 1000:
                break
        # collapse the 3 intraday prints into a daily mean
        for date, d in store.items():
            if "_funding" in d:
                d["funding_rate"] = round(sum(d["_funding"]) / len(d["_funding"]), 6)
                del d["_funding"]
        print(f"    ✓ funding_rate      {got:>4} prints → daily means")
    except Exception as e:
        print(f"    ⚠ funding failed: {str(e)[:60]}")


def fetch_bybit(symbol: str, days: int, store: dict):
    """Binance /futures/data/* rejects startTime older than 30d (-1130). Bybit serves 180d."""
    end = int(time.time() * 1000)
    start = end - days * 86400 * 1000
    for label, url, params, extract in [
        ("open_interest", "https://api.bybit.com/v5/market/open-interest",
         {"category": "linear", "symbol": symbol, "intervalTime": "1d", "limit": 200},
         lambda x: ("open_interest", round(float(x["openInterest"]), 2))),
        ("long_short_ratio", "https://api.bybit.com/v5/market/account-ratio",
         {"category": "linear", "symbol": symbol, "period": "1d", "limit": 500},
         lambda x: ("ls_ratio", round(float(x["buyRatio"]) / float(x["sellRatio"]), 4)
                    if float(x["sellRatio"]) else None)),
    ]:
        try:
            r = requests.get(url, params={**params, "startTime": start, "endTime": end},
                             timeout=25).json()
            if r.get("retCode") != 0:
                print(f"    ⚠ {label}: {r.get('retMsg')}"); continue
            lst = r["result"].get("list", [])
            for x in lst:
                date = dt.datetime.fromtimestamp(int(x["timestamp"]) / 1000).date().isoformat()
                k, v = extract(x)
                _merge(store, date, k, v)
            print(f"    ✓ {label:18} {len(lst):>4} days (bybit)")
        except Exception as e:
            print(f"    ⚠ {label} failed: {str(e)[:60]}")


def fetch_okx(days: int, store: dict):
    """OKX rubik — the only venue found carrying historical TAKER volume.

    Binance caps /futures/data/takerlongshortRatio at 30 days and Bybit v5 has
    no equivalent, so this is what closes that gap. Its long/short ratio and
    open interest are stored too (okx_* keys) so the three positioning measures
    can be taken from ONE venue — mixing Bybit OI with OKX taker would make them
    mutually inconsistent.
    """
    end = int(time.time() * 1000)
    start = end - days * 86400 * 1000
    base = "https://www.okx.com/api/v5/rubik/stat"
    for label, url, params, rows in [
        ("taker_buy_sell_ratio", f"{base}/taker-volume",
         {"ccy": "BTC", "instType": "CONTRACTS", "period": "1D"},
         lambda x: ("taker_buy_sell_ratio",
                    round(float(x[2]) / float(x[1]), 4) if float(x[1]) else None)),
        ("okx_ls_ratio", f"{base}/contracts/long-short-account-ratio",
         {"ccy": "BTC", "period": "1D"},
         lambda x: ("okx_ls_ratio", round(float(x[1]), 4))),
        ("okx_open_interest", f"{base}/contracts/open-interest-volume",
         {"ccy": "BTC", "period": "1D"},
         lambda x: ("okx_open_interest", round(float(x[1]), 2))),
    ]:
        try:
            r = requests.get(url, params={**params, "begin": start, "end": end},
                             timeout=25).json()
            if r.get("code") != "0":
                print(f"    ⚠ {label}: code={r.get('code')} {r.get('msg')}"); continue
            data = r.get("data", [])
            for x in data:
                date = dt.datetime.fromtimestamp(int(x[0]) / 1000).date().isoformat()
                k, v = rows(x)
                _merge(store, date, k, v)
            print(f"    ✓ {label:18} {len(data):>4} days (okx)")
        except Exception as e:
            print(f"    ⚠ {label} failed: {str(e)[:60]}")


def fetch_put_call(store: dict):
    try:
        r = requests.get("https://www.cboe.com/publish/scheduledtask/mktdata/datahouse/totalpc.csv",
                         headers=UA, timeout=25)
        r.raise_for_status()
        df = pd.read_csv(io.StringIO(r.text), skiprows=2)
        dcol = next(c for c in df.columns if "DATE" in c.upper())
        rcol = next(c for c in df.columns if "RATIO" in c.upper())
        n = 0
        for _, row in df.iterrows():
            try:
                date = pd.to_datetime(row[dcol]).date().isoformat()
                _merge(store, date, "put_call_ratio", round(float(row[rcol]), 4)); n += 1
            except Exception:
                continue
        print(f"    ✓ put_call_ratio    {n:>4} days (cboe)")
    except Exception as e:
        print(f"    ⚠ put_call failed: {str(e)[:60]}")


def fetch_cot(store: dict, market_key="GOLD"):
    now = dt.date.today()
    for year in (now.year, now.year - 1):
        try:
            r = requests.get(f"https://www.cftc.gov/files/dea/history/fut_disagg_txt_{year}.zip",
                             timeout=60)
            if r.status_code != 200:
                continue
            z = zipfile.ZipFile(io.BytesIO(r.content))
            df = pd.read_csv(z.open(z.namelist()[0]), low_memory=False)
            namecol = df.columns[0]
            sub = df[df[namecol].astype(str).str.contains(market_key, case=False, na=False)]
            datecol = next((c for c in df.columns if "Report_Date" in c), None)
            longcol = next((c for c in df.columns if "M_Money_Positions_Long" in c), None)
            shortcol = next((c for c in df.columns if "M_Money_Positions_Short" in c), None)
            if not (datecol and longcol and shortcol):
                print(f"    ⚠ COT {year}: expected columns absent"); continue
            n = 0
            for _, row in sub.iterrows():
                try:
                    date = pd.to_datetime(row[datecol]).date().isoformat()
                    net = int(row[longcol]) - int(row[shortcol])
                    _merge(store, date, "cot_managed_money_net", net); n += 1
                except Exception:
                    continue
            print(f"    ✓ cot {year}          {n:>4} weekly reports")
        except Exception as e:
            print(f"    ⚠ COT {year} failed: {str(e)[:60]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--symbol", default="BTCUSDT")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    cutoff = (dt.date.today() - dt.timedelta(days=args.days)).isoformat()

    print(f"\n⏳ Building {args.days}-day sentiment history (from {cutoff})\n")
    print("  macro / breadth (yfinance)")
    store: dict = {}
    fetch_yf(args.days, store)
    print("\n  crypto")
    fetch_fear_greed(store)
    fetch_funding(args.symbol, args.days, store)
    fetch_bybit(args.symbol, args.days, store)
    fetch_okx(args.days, store)
    print("\n  index")
    fetch_put_call(store)
    print("\n  commodity")
    fetch_cot(store)

    trimmed = {d: v for d, v in store.items() if d >= cutoff}
    path = OUT / "daily.json"

    # MERGE, never overwrite. Two independent ways a plain rebuild loses data:
    #
    #   1. The exchange windows are a rolling 180-day cap, so `cutoff` slides
    #      forward every day. Rebuilding on 2026-08-31 over a 2026-08-27 cache
    #      gains 4 days at the tail and drops 4 at the head -- and the head is
    #      gone for good, because no API will serve it again.
    #   2. Individual fetches fail transiently, and a failed fetch is
    #      indistinguishable from an empty field at write time. Observed on two
    #      consecutive real runs minutes apart: the first lost gold (GC=F
    #      "possibly delisted") and bybit ls_ratio (read timeout), the second
    #      recovered both and lost dxy instead. It is a different random symbol
    #      each run, and overwriting turns a 3-second network blip into the
    #      permanent deletion of a 180-day series.
    #
    # So: union the dates, and per date let a fresh non-null reading win but
    # never let a missing one erase a stored one.
    prior: dict = {}
    if path.exists():
        try:
            prior = json.loads(path.read_text()).get("series", {})
        except (json.JSONDecodeError, OSError) as e:
            print(f"    ⚠ existing cache unreadable, starting fresh: {e}")

    merged: dict = {d: dict(v) for d, v in prior.items()}
    for d, rec in trimmed.items():
        for k, v in rec.items():
            if v is not None:
                merged.setdefault(d, {})[k] = v
    merged = {d: v for d, v in sorted(merged.items()) if v}

    def _coverage(series):
        c: dict = {}
        for rec in series.values():
            for k in rec:
                c[k] = c.get(k, 0) + 1
        return c

    # Surface fields where THIS RUN came back short -- the transient failure the
    # merge just absorbed. Two things this must NOT do: compare against the
    # merge (a superset by construction, so it could never fire), or compare
    # against the whole cache (which legitimately holds more days than any
    # 180-day fetch returns, so every field looks short). Compare like for like:
    # only the dates inside the window this run actually asked for.
    stored_in_window = _coverage({d: v for d, v in prior.items() if d >= cutoff})
    fetched = _coverage(trimmed)
    for k in sorted(stored_in_window):
        if fetched.get(k, 0) < stored_in_window[k]:
            print(f"    ⚠ {k}: fetched {fetched.get(k, 0)} days in-window, cache holds "
                  f"{stored_in_window[k]} — kept the stored readings (fetch failure?)")
    if prior:
        kept = len(set(prior) - set(trimmed))
        print(f"    ✓ merged with existing cache: {len(prior)} stored dates, "
              f"{kept} of them now outside the {args.days}-day window and preserved")

    trimmed = merged
    path.write_text(json.dumps({
        "built_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        # span of what the file actually holds, which after merging exceeds the
        # window this run requested; `requested_days` keeps that distinction.
        "days": ((dt.date.fromisoformat(max(trimmed))
                  - dt.date.fromisoformat(min(trimmed))).days + 1) if trimmed else 0,
        "requested_days": args.days, "symbol": args.symbol,
        "unavailable": {
            "put_call_ratio":
                "CBOE's totalpc.csv now returns HTML and cdn.cboe.com paths 403. "
                "src/data.py::fetch_put_call_ratio() is broken LIVE for the same "
                "reason — it returns None and the field is silently absent from "
                "every index run.",
        },
        "notes": {
            "positioning_venues":
                "open_interest/ls_ratio come from Bybit, taker_buy_sell_ratio from "
                "OKX (no Bybit equivalent). For an internally consistent single-venue "
                "set use okx_open_interest + okx_ls_ratio + taker_buy_sell_ratio. "
                "The live pipeline reads all three from Binance, which cannot serve "
                "them beyond 30 days."
        },
        "series": dict(sorted(trimmed.items())),
    }, indent=2))

    fields: dict = {}
    for v in trimmed.values():
        for k in v:
            fields[k] = fields.get(k, 0) + 1
    print(f"\n  📁 {path}  —  {len(trimmed)} dates\n")
    print(f"  {'field':24} {'days covered':>13}")
    for k, c in sorted(fields.items(), key=lambda x: -x[1]):
        print(f"  {k:24} {c:>13}")


if __name__ == "__main__":
    main()
