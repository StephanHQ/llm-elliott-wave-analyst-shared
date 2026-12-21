"""
src/scoring_data.py — the hourly prices the paper-trade scorer plays signals on
══════════════════════════════════════════════════════════════════════════════════

Every frame this module returns has the same shape:
  - one row per HOURLY bar, indexed by the bar's OPEN time, tz-aware UTC;
  - columns Open, High, Low, Close (Volume kept when present);
  - sorted, no duplicate times, no rows with a missing price.

Two sources:
  load_snapshot(dir)                     the fixed copy every published number comes from
                                         (<MARKET>_1h.parquet + snapshot.json fingerprints)
  download_hourly(ticker, start, end)    Yahoo Finance via yfinance, for the monthly job

The scorer used to call yfinance with period="60d", which silently dropped every
signal older than 60 days onto the first bar of the window. Here a download always
names its start: the earliest signal minus HISTORY_DAYS, so the scorer can play each
signal from its own time and still has bars before it for the ATR.
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from .config import BACKTEST_HISTORY_DAYS

PRICE_COLUMNS = ["Open", "High", "Low", "Close"]

# Yahoo serves hourly bars for about the last 730 days only.
YAHOO_HOURLY_MAX_DAYS = 729


def to_utc_bars(df: pd.DataFrame) -> pd.DataFrame:
    """Normalise a price frame to the shape described in the module docstring.

    A tz-aware index is converted to UTC (yfinance returns ^GSPC and GC=F in
    New York time). A naive index is refused: its clock is unknown, and guessing
    it is how the old scorer shifted S&P 500 and gold bars by four hours.
    """
    if df is None or df.empty:
        raise ValueError("no price bars")
    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = out.columns.get_level_values(0)
    missing = [c for c in PRICE_COLUMNS if c not in out.columns]
    if missing:
        raise ValueError(f"price frame lacks columns {missing}")
    idx = pd.DatetimeIndex(out.index)
    if idx.tz is None:
        raise ValueError("price index has no time zone; give bar times in UTC "
                         "(or any explicit zone) so they can be placed correctly")
    out.index = idx.tz_convert("UTC")
    out.index.name = "timestamp_utc"
    keep = PRICE_COLUMNS + (["Volume"] if "Volume" in out.columns else [])
    out = out[keep].astype({c: float for c in PRICE_COLUMNS})
    out = out[~out.index.duplicated(keep="first")].sort_index()
    return out.dropna(subset=PRICE_COLUMNS)


def canonical_sha256(df: pd.DataFrame) -> str:
    """Fingerprint of a price frame, identical to make_price_snapshot.py's.

    Published next to the results so anyone who downloads the same bars can
    check they have exactly the data the numbers came from.
    """
    lines = ["timestamp_utc,open,high,low,close,volume"]
    vol = df["Volume"] if "Volume" in df.columns else pd.Series(0.0, index=df.index)
    for ts, o, h, l, c, v in zip(df.index, df["Open"], df["High"], df["Low"], df["Close"], vol):
        lines.append(f"{ts.isoformat()},{o:.6f},{h:.6f},{l:.6f},{c:.6f},{float(v):.0f}")
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def load_snapshot(snapshot_dir, markets=None, verify: bool = True) -> dict:
    """Load the fixed hourly snapshot: {market: frame}.

    With verify=True every market's row count, first and last bar and SHA-256
    fingerprint must match snapshot.json, so a changed or truncated file fails
    loudly instead of quietly producing different numbers.
    """
    d = Path(snapshot_dir)
    meta = json.loads((d / "snapshot.json").read_text())
    wanted = markets or list(meta["markets"])
    frames = {}
    for m in wanted:
        info = meta["markets"].get(m)
        if info is None:
            raise KeyError(f"{m} is not in {d / 'snapshot.json'}")
        df = to_utc_bars(pd.read_parquet(d / info["file"]))
        if verify:
            got = {"rows": len(df),
                   "first_bar_utc": df.index[0].isoformat(),
                   "last_bar_utc": df.index[-1].isoformat(),
                   "sha256_canonical_csv": canonical_sha256(df)}
            bad = {k: (v, info.get(k)) for k, v in got.items() if info.get(k) != v}
            if bad:
                raise ValueError(f"{m}: snapshot file does not match snapshot.json: {bad}")
        frames[m] = df
    return frames


def snapshot_as_of(snapshot_dir) -> pd.Timestamp:
    """The moment the snapshot was taken: nothing after it can be scored."""
    meta = json.loads((Path(snapshot_dir) / "snapshot.json").read_text())
    return pd.Timestamp(meta["downloaded_at_utc"]).tz_convert("UTC")


def download_hourly(ticker: str, start, end=None) -> pd.DataFrame:
    """Hourly bars for [start, end) from Yahoo Finance, in UTC.

    start and end are datetimes (naive = UTC). end defaults to now. Yahoo keeps
    hourly bars for about 730 days; an older start is clamped, and the caller
    sees it in the first bar's time.
    """
    import yfinance as yf  # imported here so scoring a snapshot never needs it

    now = datetime.now(timezone.utc)
    end = _utc(end) if end is not None else now + timedelta(hours=1)
    start = max(_utc(start), now - timedelta(days=YAHOO_HOURLY_MAX_DAYS))
    df = yf.download(ticker, start=start.strftime("%Y-%m-%d"),
                     end=(end + timedelta(days=1)).strftime("%Y-%m-%d"),
                     interval="1h", progress=False, auto_adjust=False)
    if df is None or df.empty:
        raise ValueError(f"No hourly data returned for {ticker} from {start:%Y-%m-%d}")
    out = to_utc_bars(df)
    return out[(out.index >= pd.Timestamp(start).floor("D")) & (out.index < pd.Timestamp(end))]


def download_start_for(signal_times, history_days: int = BACKTEST_HISTORY_DAYS) -> datetime:
    """Where a download must begin to score these signals: the earliest one,
    minus enough history for the indicators computed at entry."""
    times = [_utc(t) for t in signal_times if t]
    if not times:
        raise ValueError("no signal times")
    return min(times) - timedelta(days=history_days)


def _utc(t) -> datetime:
    ts = pd.Timestamp(t)
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    return ts.to_pydatetime()
