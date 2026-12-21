#!/usr/bin/env python3
"""Download one fixed copy of the hourly prices used to score the live signals.

Every later step (fixed scorer, re-score, random baseline, report) reads this copy, so all
numbers come from the same bars. Yahoo data is private here: it is never committed to the
public repo; only the fingerprints in snapshot.json are published.

Usage (with the analyst's venv, which has yfinance, pandas and pyarrow):
    ~/dev/LLM_Stock_Analyst/.venv/bin/python -I -B make_price_snapshot.py <out_dir>
"""
import datetime as dt
import hashlib
import json
import os
import sys

import pandas as pd
import yfinance as yf

TICKERS = {"BTCUSD": "BTC-USD", "SPXUSD": "^GSPC", "XAUUSD": "GC=F"}
START = "2026-07-01"   # well before the first live signal (17 Aug), so ATR history exists
END = (dt.date.today() + dt.timedelta(days=1)).isoformat()


def canonical_sha256(df: pd.DataFrame) -> str:
    lines = ["timestamp_utc,open,high,low,close,volume"]
    for ts, r in df.iterrows():
        lines.append(f"{ts.isoformat()},{r.Open:.6f},{r.High:.6f},{r.Low:.6f},{r.Close:.6f},{float(r.Volume):.0f}")
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def main(out_dir: str) -> None:
    os.makedirs(out_dir, exist_ok=True)
    meta = {"source": "Yahoo Finance via yfinance", "yfinance_version": yf.__version__,
            "interval": "1h", "start": START, "end_exclusive": END,
            "downloaded_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "markets": {}}
    for market, ticker in TICKERS.items():
        df = yf.download(ticker, start=START, end=END, interval="1h", progress=False, auto_adjust=False)
        if df.empty:
            raise SystemExit(f"no data for {ticker}")
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
        idx = df.index
        df.index = (idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC"))
        df.index.name = "timestamp_utc"
        df = df[~df.index.duplicated(keep="first")].sort_index()
        path = os.path.join(out_dir, f"{market}_1h.parquet")
        df.to_parquet(path)
        meta["markets"][market] = {
            "ticker": ticker, "source_timezone": str(idx.tz), "rows": int(len(df)),
            "first_bar_utc": df.index[0].isoformat(), "last_bar_utc": df.index[-1].isoformat(),
            "sha256_canonical_csv": canonical_sha256(df), "file": os.path.basename(path),
        }
        print(market, ticker, len(df), df.index[0], "->", df.index[-1], "source tz:", idx.tz)
    with open(os.path.join(out_dir, "snapshot.json"), "w") as f:
        json.dump(meta, f, indent=2)
    print("wrote", os.path.join(out_dir, "snapshot.json"))


if __name__ == "__main__":
    main(sys.argv[1])
