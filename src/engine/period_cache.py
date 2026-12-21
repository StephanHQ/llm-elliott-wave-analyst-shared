"""
src/engine/period_cache.py — Calendar-period keys for timeframe cache gating

Distinct from the data-hash cache in store.py: this answers "has a NEW period
actually started" (e.g. a new month), not "did the forming candle's numbers
change" — the forming candle's OHLC keeps changing on nearly every fetch,
which defeats a hash-only check for "don't re-analyze until next month."
"""

import pandas as pd


def period_key(tf: str, ts) -> str:
    """Calendar period identifier for a bar timestamp, granularity by timeframe."""
    ts = pd.Timestamp(ts)
    if tf == "1M":
        return f"{ts.year}-{ts.month:02d}"
    if tf == "3M":
        return f"{ts.year}-Q{(ts.month - 1) // 3 + 1}"
    if tf == "6M":
        return f"{ts.year}-H{1 if ts.month <= 6 else 2}"
    if tf == "1Y":
        return f"{ts.year}"
    if tf == "1W":
        iso = ts.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    if tf == "1D":
        return f"{ts.year}-{ts.month:02d}-{ts.day:02d}"
    if tf == "4H":
        return f"{ts.year}-{ts.month:02d}-{ts.day:02d}T{(ts.hour // 4) * 4:02d}"
    if tf == "1H":
        return f"{ts.year}-{ts.month:02d}-{ts.day:02d}T{ts.hour:02d}"
    if tf == "30m":
        return f"{ts.year}-{ts.month:02d}-{ts.day:02d}T{ts.hour:02d}:{(ts.minute // 30) * 30:02d}"
    return ts.isoformat()


def live_period_key(tf: str, df) -> str:
    """Period key for LIVE use. Drops the final bar if it's still the in-progress
    current period — fetches normally include the forming candle, which would
    otherwise make the 'last bar' always look like a new period even when it isn't."""
    if df is None or len(df) == 0:
        return ""
    now = pd.Timestamp.now(tz=df.index.tz) if df.index.tz is not None else pd.Timestamp.now()
    last_key = period_key(tf, df.index[-1])
    if last_key == period_key(tf, now) and len(df) > 1:
        return period_key(tf, df.index[-2])
    return last_key


def snapshot_period_key(tf: str, df) -> str:
    """Period key for a historical/truncated snapshot. No 'is this still forming
    relative to real now' adjustment — the snapshot IS the point in time being
    analyzed, so its last bar is exactly the relevant period for that snapshot."""
    if df is None or len(df) == 0:
        return ""
    return period_key(tf, df.index[-1])
