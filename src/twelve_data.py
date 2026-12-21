"""
src/twelve_data.py — Twelve Data API integration for historical intraday OHLCV
═══════════════════════════════════════════════════════════════════════════════

Free tier: 8 requests/min, 800/day. Enough for historical backtesting.
Used as fallback when yfinance can't serve old intraday data (30m, 1H).

Also includes a local parquet archive so we never fetch the same data twice.

Setup:
    1. Sign up at https://twelvedata.com (free)
    2. Add TWELVE_DATA_API_KEY=your_key to .env

Usage:
    from src.twelve_data import fetch_ohlcv_twelvedata, fetch_intraday_historical

Symbol mapping:
    yfinance "^GSPC"  → Twelve Data "SPX"
    yfinance "BTC-USD" → Twelve Data "BTC/USD"
    yfinance "GC=F"    → Twelve Data "XAU/USD"
"""

import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import requests

from .config import PROJECT_ROOT

TWELVE_DATA_BASE = "https://api.twelvedata.com"
TWELVE_DATA_KEY = os.getenv("TWELVE_DATA_API_KEY", "")

OHLCV_ARCHIVE = PROJECT_ROOT / "_ohlcv_archive"

# Rate limiting: 8 req/min on free tier
_last_request_time = 0.0
_REQUEST_INTERVAL = 8.0  # seconds between requests (safe for 8/min)

# ═══════════════════════════════════════════════════════════════
# SYMBOL MAPPING: yfinance → Twelve Data
# ═══════════════════════════════════════════════════════════════

# Indices use ETF proxies on free tier (indices require paid plan).
# Price scaling applied after fetch to match the index level.
_SYMBOL_MAP = {
    "^GSPC":   "SPY",       # SPY ≈ SPX / 10
    "^IXIC":   "QQQ",       # QQQ tracks Nasdaq-100 (not exact 1:1)
    "^DJI":    "DIA",       # DIA ≈ DJIA / 100
    "^VIX":    "VIXY",      # VIX proxy ETF (imperfect but directional)
    "BTC-USD": "BTC/USD",
    "ETH-USD": "ETH/USD",
    "SOL-USD": "SOL/USD",
    "GC=F":    "XAU/USD",
    "SI=F":    "XAG/USD",
    "CL=F":    "WTI/USD",
    "DX-Y.NYB": "DXY",
}

# Price multiplier to scale ETF proxy back to index level.
# Applied to Open/High/Low/Close after fetch.
_PRICE_SCALE = {
    "^GSPC": 10.0,    # SPY × 10 ≈ SPX
    "^DJI":  100.0,   # DIA × 100 ≈ DJIA
    # Others are 1:1
}

def _map_symbol(yf_ticker: str) -> str:
    return _SYMBOL_MAP.get(yf_ticker, yf_ticker)

# ═══════════════════════════════════════════════════════════════
# INTERVAL MAPPING
# ═══════════════════════════════════════════════════════════════

_INTERVAL_MAP = {
    "30m":  "30min",
    "1h":   "1h",
    "4h":   "4h",
    "1d":   "1day",
    "1wk":  "1week",
    "1mo":  "1month",
}

def _map_interval(yf_interval: str) -> str:
    return _INTERVAL_MAP.get(yf_interval, yf_interval)

# ═══════════════════════════════════════════════════════════════
# RATE LIMITER
# ═══════════════════════════════════════════════════════════════

def _rate_limit():
    global _last_request_time
    now = time.time()
    elapsed = now - _last_request_time
    if elapsed < _REQUEST_INTERVAL:
        sleep_time = _REQUEST_INTERVAL - elapsed
        time.sleep(sleep_time)
    _last_request_time = time.time()

# ═══════════════════════════════════════════════════════════════
# LOCAL ARCHIVE (parquet)
# ═══════════════════════════════════════════════════════════════

def _archive_key(ticker: str, interval: str) -> Path:
    safe_ticker = ticker.replace("^", "").replace("=", "").replace("/", "_").replace("-", "")
    d = OHLCV_ARCHIVE / safe_ticker
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{interval}.parquet"


def _save_to_archive(ticker: str, interval: str, df: pd.DataFrame):
    """Merge new data into local archive."""
    if df.empty:
        return

    path = _archive_key(ticker, interval)

    if path.exists():
        try:
            existing = pd.read_parquet(path)
            # Ensure compatible index
            if existing.index.tz is not None and df.index.tz is None:
                df.index = df.index.tz_localize(existing.index.tz)
            elif existing.index.tz is None and df.index.tz is not None:
                df.index = df.index.tz_localize(None)
            combined = pd.concat([existing, df])
            combined = combined[~combined.index.duplicated(keep="last")]
            combined.sort_index(inplace=True)
            combined.to_parquet(path)
        except Exception as e:
            print(f"    ⚠ Archive merge failed: {e}, overwriting")
            df.to_parquet(path)
    else:
        df.to_parquet(path)


def load_from_archive(ticker: str, interval: str,
                       as_of: str | None = None) -> pd.DataFrame | None:
    """Load OHLCV from local archive, optionally truncated to as_of date."""
    path = _archive_key(ticker, interval)
    if not path.exists():
        return None

    try:
        df = pd.read_parquet(path)
    except Exception:
        return None

    if as_of:
        cutoff = pd.Timestamp(as_of)
        if df.index.tz is not None:
            try:
                cutoff = cutoff.tz_localize(df.index.tz)
            except TypeError:
                cutoff = cutoff.tz_convert(df.index.tz)
        df = df[df.index <= cutoff]

    return df if not df.empty else None


# ═══════════════════════════════════════════════════════════════
# TWELVE DATA API
# ═══════════════════════════════════════════════════════════════

def fetch_ohlcv_twelvedata(
    yf_ticker: str,
    interval: str,
    start_date: str,
    end_date: str,
    outputsize: int = 5000,
) -> pd.DataFrame:
    """
    Fetch OHLCV from Twelve Data API.

    Args:
        yf_ticker: yfinance-style ticker (e.g. "^GSPC")
        interval: yfinance-style interval (e.g. "30m", "1h")
        start_date: "YYYY-MM-DD"
        end_date: "YYYY-MM-DD"
        outputsize: max bars to return

    Returns:
        DataFrame with DatetimeIndex and Open/High/Low/Close/Volume columns
    """
    if not TWELVE_DATA_KEY:
        raise ValueError(
            "TWELVE_DATA_API_KEY not set. "
            "Sign up free at https://twelvedata.com and add to .env"
        )

    td_symbol = _map_symbol(yf_ticker)
    td_interval = _map_interval(interval)

    params = {
        "symbol": td_symbol,
        "interval": td_interval,
        "start_date": start_date,
        "end_date": end_date,
        "outputsize": outputsize,
        "apikey": TWELVE_DATA_KEY,
        "format": "JSON",
        "order": "ASC",
    }

    _rate_limit()

    try:
        r = requests.get(f"{TWELVE_DATA_BASE}/time_series", params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        print(f"    ❌ Twelve Data API error: {e}")
        return pd.DataFrame()

    if "code" in data and data["code"] != 200:
        msg = data.get("message", "Unknown error")
        print(f"    ❌ Twelve Data error: {msg}")
        return pd.DataFrame()

    values = data.get("values", [])
    if not values:
        print(f"    ⚠ Twelve Data: no data for {td_symbol} {td_interval} {start_date}→{end_date}")
        return pd.DataFrame()

    # Parse into DataFrame
    rows = []
    for v in values:
        rows.append({
            "datetime": v["datetime"],
            "Open": float(v["open"]),
            "High": float(v["high"]),
            "Low": float(v["low"]),
            "Close": float(v["close"]),
            "Volume": int(v.get("volume", 0)),
        })

    df = pd.DataFrame(rows)
    df["datetime"] = pd.to_datetime(df["datetime"])
    df.set_index("datetime", inplace=True)
    df.sort_index(inplace=True)

    # Scale ETF proxy prices back to index level
    scale = _PRICE_SCALE.get(yf_ticker, 1.0)
    if scale != 1.0:
        for col in ("Open", "High", "Low", "Close"):
            df[col] = df[col] * scale
        # Volume stays as-is (ETF volume, not index volume)
        print(f"    📐 Scaled {td_symbol} × {scale} → {yf_ticker} equivalent")

    # Archive for future use
    _save_to_archive(yf_ticker, interval, df)

    return df


# ═══════════════════════════════════════════════════════════════
# HIGH-LEVEL: FETCH INTRADAY WITH FALLBACK CHAIN
# ═══════════════════════════════════════════════════════════════

def fetch_intraday_historical(
    yf_ticker: str,
    interval: str,
    as_of_date: str,
    lookback_days: int = 30,
) -> pd.DataFrame | None:
    """
    Fetch historical intraday data with fallback chain:
      1. Local archive (free, instant)
      2. Twelve Data API (free tier, rate limited)
      3. Return None if both fail

    Args:
        yf_ticker: yfinance ticker
        interval: "30m" or "1h"
        as_of_date: "YYYY-MM-DD" — data up to this date
        lookback_days: how many days of history to fetch

    Returns:
        DataFrame or None
    """
    # 1. Try archive first
    archived = load_from_archive(yf_ticker, interval, as_of=as_of_date)
    if archived is not None and len(archived) >= 20:
        print(f"    ✓ {interval} from archive: {len(archived)} bars")
        return archived

    # 2. Try Twelve Data
    if not TWELVE_DATA_KEY:
        print(f"    ⚠ No TWELVE_DATA_API_KEY — cannot fetch historical {interval}")
        return archived  # might have partial archive

    end_dt = datetime.strptime(as_of_date, "%Y-%m-%d")
    start_dt = end_dt - timedelta(days=lookback_days)
    start_str = start_dt.strftime("%Y-%m-%d")
    end_str = end_dt.strftime("%Y-%m-%d")

    print(f"    📡 Fetching {interval} from Twelve Data ({start_str} → {end_str})...")

    try:
        df = fetch_ohlcv_twelvedata(yf_ticker, interval, start_str, end_str)
        if not df.empty:
            print(f"    ✓ {interval} from Twelve Data: {len(df)} bars")
            return df
    except Exception as e:
        print(f"    ❌ Twelve Data fetch failed: {e}")

    # 3. Return whatever archive had (might be None)
    return archived


# ═══════════════════════════════════════════════════════════════
# ARCHIVE STATS
# ═══════════════════════════════════════════════════════════════

def print_archive_stats():
    """Show what's in the local archive."""
    if not OHLCV_ARCHIVE.exists():
        print("  No archive yet.")
        return

    print(f"\n📦 OHLCV ARCHIVE ({OHLCV_ARCHIVE})")
    print("─" * 60)

    for ticker_dir in sorted(OHLCV_ARCHIVE.iterdir()):
        if not ticker_dir.is_dir():
            continue
        print(f"\n  {ticker_dir.name}:")
        for parquet in sorted(ticker_dir.glob("*.parquet")):
            try:
                df = pd.read_parquet(parquet)
                start = df.index[0].strftime("%Y-%m-%d")
                end = df.index[-1].strftime("%Y-%m-%d")
                size_mb = parquet.stat().st_size / (1024 * 1024)
                print(f"    {parquet.stem:<8} {len(df):>6} bars  "
                      f"{start} → {end}  ({size_mb:.1f} MB)")
            except Exception as e:
                print(f"    {parquet.stem:<8} ERROR: {e}")