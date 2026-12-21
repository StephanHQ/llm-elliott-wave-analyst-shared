"""
src/data.py — Market data fetching, chart rendering, formatters, sentiment, derivatives
"""

import base64
import hashlib
import io
import logging
import socket
import threading
import time
import zipfile
from datetime import datetime, timezone
from io import BytesIO

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import mplfinance as mpf
import pandas as pd
import requests
import yfinance as yf

from .config import CACHE_DIR, CHART_W, CHART_H, CHART_DPI, BINANCE_BASE

# ═══════════════════════════════════════════════════════════════
# PRICE DOWNLOADS — retried, and loud when they fail
# ═══════════════════════════════════════════════════════════════
#
# yfinance (1.6) sends ONE request per download and hides the exception: a
# dropped connection or a failed DNS lookup comes back as an empty frame and the
# misleading line "possibly delisted; no price data found". That is how the
# weekly live run was lost on 26 Oct, 2 Nov, 9 Nov and 23 Nov 2026: the Mac had
# just woken, its network was not up yet, and the first download failed within
# a second, with nothing to try again. So every download here is retried with
# growing waits. A required one that still fails raises PriceDataError naming
# the ticker, the attempts, yfinance's own message and whether the data host
# could be resolved at all; optional side data is left out with a printed
# warning instead of silently.
#
# The configured periods (7 days and up) always hold bars for these tickers,
# so an empty result is a failure to retry, never a legitimately empty answer.

REQUIRED_RETRY_WAITS = (15, 30, 60, 120, 240)   # seconds between tries: 6 tries over 7.75 min
OPTIONAL_RETRY_WAITS = (5, 15)                  # side data (DXY, VIX, yields, ETFs): 3 tries over 20 s
YAHOO_HOST = "query2.finance.yahoo.com"         # the host yfinance downloads prices from

_sleep = time.sleep   # module-level so tests can replace the waits


class PriceDataError(ValueError):
    """A price download returned no data after every retry. Subclasses
    ValueError, the type of the bare error it replaces, so existing handlers
    still catch it."""


class _YfinanceMessages(logging.Handler):
    """Collects what yfinance logs during one download, so a failure can quote
    yfinance's own reason instead of only 'empty'."""

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record):
        try:
            text = record.getMessage().strip()
        except Exception:
            return
        if text and "Failed download" not in text:
            self.messages.append(text)


def _dns_problem(host: str = YAHOO_HOST, timeout: float = 5.0) -> str | None:
    """None if `host` resolves, else a short reason. Bounded by `timeout`,
    because a resolver without a network can otherwise hang for half a minute."""
    outcome: list = []

    def probe():
        try:
            socket.getaddrinfo(host, 443)
            outcome.append(None)
        except OSError as e:
            outcome.append(f"cannot resolve {host}: {e}")

    t = threading.Thread(target=probe, daemon=True)
    t.start()
    t.join(timeout)
    return outcome[0] if outcome else f"cannot resolve {host}: no answer within {timeout:.0f}s"


def _download(ticker: str, period: str, interval: str,
              waits: tuple = REQUIRED_RETRY_WAITS) -> pd.DataFrame:
    """yf.download with retries: len(waits)+1 tries, sleeping waits[i] after
    try i+1 fails. Returns a non-empty frame with single-level columns, or
    raises PriceDataError."""
    tries = len(waits) + 1
    reason = ""
    yf_logger = logging.getLogger("yfinance")
    for attempt in range(1, tries + 1):
        catcher = _YfinanceMessages()
        yf_logger.addHandler(catcher)
        try:
            df = yf.download(ticker, period=period, interval=interval, progress=False)
            raised = None
        except Exception as e:   # yfinance normally swallows errors; don't rely on it
            df, raised = None, f"{type(e).__name__}: {e}"
        finally:
            yf_logger.removeHandler(catcher)

        if df is not None and not df.empty:
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            if attempt > 1:
                print(f"    ✓ {ticker} {period}/{interval}: data on try {attempt}/{tries}")
            return df

        said = raised or " | ".join(catcher.messages) or "empty result, no message from yfinance"
        network = _dns_problem()
        reason = said + (f" | {network}" if network else "")
        if attempt < tries:
            wait = waits[attempt - 1]
            print(f"    ⏳ {ticker} {period}/{interval}: no data on try {attempt}/{tries} "
                  f"({reason}) — retrying in {wait}s")
            _sleep(wait)

    raise PriceDataError(
        f"No data returned for {ticker} ({period}/{interval}) after {tries} tries "
        f"over {sum(waits)}s — last: {reason}"
    )


def _optional_download(ticker: str, period: str, interval: str) -> pd.DataFrame:
    """Side data: a few quick retries, then an empty frame and one printed line
    naming what this run goes without. Never fatal, never silent."""
    try:
        return _download(ticker, period, interval, OPTIONAL_RETRY_WAITS)
    except PriceDataError as e:
        print(f"    ⚠ {ticker} left out of this run: {e}")
        return pd.DataFrame()


# ═══════════════════════════════════════════════════════════════
# OHLCV
# ═══════════════════════════════════════════════════════════════

def fetch_ohlcv(ticker: str, period: str, interval: str) -> pd.DataFrame:
    return _download(ticker, period, interval, REQUIRED_RETRY_WAITS)

def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    return df.resample(rule).agg({
        "Open": "first", "High": "max", "Low": "min",
        "Close": "last", "Volume": "sum",
    }).dropna()

def fetch_all(ticker: str, profile: list) -> dict[str, pd.DataFrame]:
    frames = {}
    raw_cache: dict[str, pd.DataFrame] = {}

    for tf, period, interval, rule, _, _ in profile:
        cache_key = f"{period}_{interval}"
        if cache_key not in raw_cache:
            raw_cache[cache_key] = fetch_ohlcv(ticker, period, interval)

        if rule and rule not in ("4h", "30min"):
            frames[tf] = resample(raw_cache[cache_key].copy(), rule)
        elif rule in ("4h", "30min"):
            frames[tf] = resample(raw_cache[cache_key].copy(), rule)
        else:
            frames[tf] = raw_cache[cache_key]

    return frames

def get_current_price(ticker: str) -> float:
    try:
        t = yf.Ticker(ticker)
        p = t.fast_info.get("lastPrice") or t.fast_info.get("last_price")
        if p:
            return round(float(p), 2)
        print(f"    ⚠ {ticker}: no live price from yfinance; using the last daily close")
    except Exception as e:
        print(f"    ⚠ {ticker}: live price failed ({type(e).__name__}: {e}); "
              f"using the last daily close")
    df = _download(ticker, "5d", "1d", REQUIRED_RETRY_WAITS)
    return round(float(df["Close"].iloc[-1]), 2)

# ═══════════════════════════════════════════════════════════════
# CHART RENDERING
# ═══════════════════════════════════════════════════════════════

def ohlcv_hash(df: pd.DataFrame) -> str:
    raw = df[["Open", "High", "Low", "Close"]].to_json()
    return hashlib.md5(raw.encode()).hexdigest()[:12]

def render_chart(df: pd.DataFrame, style: str) -> bytes:
    fig, _ = mpf.plot(
        df, type=style, style="charles",
        figsize=(CHART_W / CHART_DPI, CHART_H / CHART_DPI),
        tight_layout=True, title="", ylabel="", ylabel_lower="",
        returnfig=True,
    )
    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=CHART_DPI, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)
    buf.seek(0)
    return buf.read()

def get_chart(symbol: str, tf: str, df: pd.DataFrame, style: str) -> bytes:
    CACHE_DIR.mkdir(exist_ok=True)
    h = ohlcv_hash(df)
    path = CACHE_DIR / f"{symbol}_{tf}_{h}.png"

    if path.exists():
        return path.read_bytes()

    png = render_chart(df, style)
    path.write_bytes(png)

    for old in CACHE_DIR.glob(f"{symbol}_{tf}_*.png"):
        if old != path:
            old.unlink(missing_ok=True)
    return png

def chart_to_b64(png_bytes: bytes) -> str:
    return base64.b64encode(png_bytes).decode()

# ═══════════════════════════════════════════════════════════════
# TEXT FORMATTERS
# ═══════════════════════════════════════════════════════════════

def df_to_close_vol_csv(df: pd.DataFrame, max_rows: int) -> str:
    cols = ["Close"]
    if "Volume" in df.columns:
        cols.append("Volume")
    subset = df.tail(max_rows)[cols].copy()
    subset["Close"] = subset["Close"].round(2)
    if "Volume" in subset.columns:
        subset["Volume"] = subset["Volume"].astype(int)
    fmt = "%Y-%m-%d %H:%M" if _has_intraday(df) else "%Y-%m-%d"
    subset.index = subset.index.strftime(fmt)
    return subset.to_csv()

def df_to_ohlcv_csv(df: pd.DataFrame, max_rows: int) -> str:
    subset = df.tail(max_rows)[["Open", "High", "Low", "Close", "Volume"]].copy()
    for c in ["Open", "High", "Low", "Close"]:
        subset[c] = subset[c].round(2)
    subset["Volume"] = subset["Volume"].astype(int)
    fmt = "%Y-%m-%d %H:%M" if _has_intraday(df) else "%Y-%m-%d"
    subset.index = subset.index.strftime(fmt)
    return subset.to_csv()

def _has_intraday(df: pd.DataFrame) -> bool:
    if len(df) < 2:
        return False
    return (df.index[1] - df.index[0]).total_seconds() < 86400

# ═══════════════════════════════════════════════════════════════
# SENTIMENT (base)
# ═══════════════════════════════════════════════════════════════

def fetch_sentiment(asset_type: str) -> dict:
    data = {}

    if asset_type == "crypto":
        try:
            r = requests.get("https://api.alternative.me/fng/?limit=1", timeout=5)
            d = r.json()["data"][0]
            data["fear_greed_index"] = int(d["value"])
            data["fear_greed_label"] = d["value_classification"]
        except Exception as e:
            print(f"    ⚠ Fear & Greed index left out of this run: {type(e).__name__}: {e}")

    if asset_type in ("crypto", "commodity", "index"):
        try:
            dxy = _optional_download("DX-Y.NYB", "5d", "1d")
            if isinstance(dxy.columns, pd.MultiIndex):
                dxy.columns = dxy.columns.get_level_values(0)
            if not dxy.empty:
                data["dxy_last"] = round(float(dxy["Close"].iloc[-1]), 2)
        except Exception:
            pass

    return data

# ═══════════════════════════════════════════════════════════════
# MARKET BREADTH — institutional-grade context
# ═══════════════════════════════════════════════════════════════

def fetch_market_breadth() -> dict | None:
    """
    Market breadth proxies using freely available ETFs/indices.
    Gives context on whether a move is broad-based or narrow.
    """
    try:
        data: dict = {}

        # RSP (equal-weight S&P) vs SPY (cap-weight) — divergence = narrow market
        rsp = _optional_download("RSP", "30d", "1d")
        spy = _optional_download("SPY", "30d", "1d")
        for df in (rsp, spy):
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)

        if not rsp.empty and not spy.empty and len(rsp) >= 5 and len(spy) >= 5:
            rsp_5d_ret = (float(rsp["Close"].iloc[-1]) / float(rsp["Close"].iloc[-5]) - 1) * 100
            spy_5d_ret = (float(spy["Close"].iloc[-1]) / float(spy["Close"].iloc[-5]) - 1) * 100
            data["rsp_5d_return_pct"] = round(rsp_5d_ret, 2)
            data["spy_5d_return_pct"] = round(spy_5d_ret, 2)
            data["breadth_5d_spread"] = round(rsp_5d_ret - spy_5d_ret, 2)
            data["breadth_signal_5d"] = (
                "broad_selling_equal_weight_weaker" if data["breadth_5d_spread"] < -0.5 else
                "broad_selling_equal_weight_stronger" if data["breadth_5d_spread"] > 0.5 else
                "selling_evenly_distributed"
            )

            if len(rsp) >= 20 and len(spy) >= 20:
                rsp_20d = (float(rsp["Close"].iloc[-1]) / float(rsp["Close"].iloc[-20]) - 1) * 100
                spy_20d = (float(spy["Close"].iloc[-1]) / float(spy["Close"].iloc[-20]) - 1) * 100
                data["breadth_20d_spread"] = round(rsp_20d - spy_20d, 2)

        # IWM (Russell 2000) — small caps lead/lag risk appetite
        iwm = _optional_download("IWM", "30d", "1d")
        if isinstance(iwm.columns, pd.MultiIndex):
            iwm.columns = iwm.columns.get_level_values(0)
        if not iwm.empty and len(iwm) >= 5:
            iwm_5d = (float(iwm["Close"].iloc[-1]) / float(iwm["Close"].iloc[-5]) - 1) * 100
            data["iwm_5d_return_pct"] = round(iwm_5d, 2)
            data["small_cap_signal"] = (
                "small_caps_leading_down_risk_off" if iwm_5d < spy_5d_ret - 1.0 else
                "small_caps_leading_up_risk_on" if iwm_5d > spy_5d_ret + 1.0 else
                "small_caps_in_line"
            )

        # XLU (utilities) vs XLK (tech) — defensive rotation signal
        xlu = _optional_download("XLU", "10d", "1d")
        xlk = _optional_download("XLK", "10d", "1d")
        for df in (xlu, xlk):
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
        if not xlu.empty and not xlk.empty and len(xlu) >= 5 and len(xlk) >= 5:
            xlu_5d = (float(xlu["Close"].iloc[-1]) / float(xlu["Close"].iloc[-5]) - 1) * 100
            xlk_5d = (float(xlk["Close"].iloc[-1]) / float(xlk["Close"].iloc[-5]) - 1) * 100
            data["xlu_5d_return_pct"] = round(xlu_5d, 2)
            data["xlk_5d_return_pct"] = round(xlk_5d, 2)
            data["sector_rotation_signal"] = (
                "defensive_rotation_utilities_outperforming" if xlu_5d > xlk_5d + 1.0 else
                "risk_on_rotation_tech_outperforming" if xlk_5d > xlu_5d + 1.0 else
                "no_clear_rotation"
            )

        # HYG (high yield bonds) — credit stress indicator
        hyg = _optional_download("HYG", "10d", "1d")
        if isinstance(hyg.columns, pd.MultiIndex):
            hyg.columns = hyg.columns.get_level_values(0)
        if not hyg.empty and len(hyg) >= 5:
            hyg_5d = (float(hyg["Close"].iloc[-1]) / float(hyg["Close"].iloc[-5]) - 1) * 100
            data["hyg_5d_return_pct"] = round(hyg_5d, 2)
            data["credit_stress_signal"] = (
                "credit_stress_high_yield_selling" if hyg_5d < -1.0 else
                "credit_calm_high_yield_stable" if hyg_5d > -0.3 else
                "mild_credit_concern"
            )

        return data if data else None
    except Exception as e:
        print(f"    ⚠ Market breadth fetch failed: {e}")
        return None

# ═══════════════════════════════════════════════════════════════
# INDEX EXTRAS — VIX + Put/Call Ratio + Yields + Breadth
# ═══════════════════════════════════════════════════════════════

def fetch_vix() -> dict | None:
    """VIX level, 5-day change, regime label, and term structure."""
    try:
        vix_df = _optional_download("^VIX", "30d", "1d")
        if isinstance(vix_df.columns, pd.MultiIndex):
            vix_df.columns = vix_df.columns.get_level_values(0)
        if vix_df.empty:
            return None

        latest = round(float(vix_df["Close"].iloc[-1]), 2)
        prev5  = round(float(vix_df["Close"].iloc[-5]), 2) if len(vix_df) >= 5 else latest

        result: dict = {
            "vix": latest,
            "vix_5d_ago": prev5,
            "vix_change_5d": round(latest - prev5, 2),
            "vix_regime": (
                "extreme_fear"  if latest > 40 else
                "fear"          if latest > 25 else
                "elevated"      if latest > 20 else
                "complacency"   if latest < 15 else
                "normal"
            ),
        }

        try:
            vix9d = _optional_download("^VIX9D", "5d", "1d")
            if isinstance(vix9d.columns, pd.MultiIndex):
                vix9d.columns = vix9d.columns.get_level_values(0)
            if not vix9d.empty:
                v9 = round(float(vix9d["Close"].iloc[-1]), 2)
                result["vix9d"] = v9
                result["vix_term_structure"] = (
                    "backwardation_near_term_panic" if v9 > latest else "contango_normal"
                )
        except Exception as e:
            print(f"    ⚠ ^VIX9D term structure left out of this run: {type(e).__name__}: {e}")

        return result
    except Exception as e:
        print(f"    ⚠ VIX fetch failed: {e}")
        return None

def fetch_put_call_ratio() -> dict | None:
    """
    CBOE total put/call ratio.
    Updates daily after market close.
    """
    try:
        url = (
            "https://www.cboe.com/publish/scheduledtask/"
            "mktdata/datahouse/totalpc.csv"
        )
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/124.0.0.0 Safari/537.36",
            "Accept": "text/csv,text/plain,*/*",
            "Referer": "https://www.cboe.com/",
        }
        r = requests.get(url, headers=headers, timeout=15)
        r.raise_for_status()

        df = pd.read_csv(
            io.StringIO(r.text),
            skiprows=2,
            names=["date", "pcr_total", "pcr_equity", "pcr_index"],
            on_bad_lines="skip",
            sep=",",
            engine="python",
        )
        df["pcr_total"] = pd.to_numeric(df["pcr_total"], errors="coerce")
        df = df.dropna(subset=["pcr_total"])
        if df.empty:
            return None

        latest  = df.iloc[-1]
        pcr     = round(float(latest["pcr_total"]), 3)
        ma5     = round(float(df["pcr_total"].tail(5).mean()),  3)
        ma20    = round(float(df["pcr_total"].tail(20).mean()), 3)

        return {
            "pcr_total":   pcr,
            "pcr_equity":  round(float(pd.to_numeric(latest.get("pcr_equity",  0), errors="coerce") or 0), 3),
            "pcr_index":   round(float(pd.to_numeric(latest.get("pcr_index",   0), errors="coerce") or 0), 3),
            "pcr_5d_ma":   ma5,
            "pcr_20d_ma":  ma20,
            "pcr_date":    str(latest["date"]),
            "pcr_signal": (
                "extreme_bearish_sentiment_contrarian_long" if pcr > 1.2 else
                "bearish_sentiment"                         if pcr > 1.0 else
                "bullish_complacency_contrarian_short"      if pcr < 0.7 else
                "neutral"
            ),
        }
    except Exception as e:
        print(f"    ⚠ Put/call ratio fetch failed: {e}")
        return None

def fetch_index_extras(symbol: str) -> dict:
    """
    Bundle all extra sentiment data for index assets (SPXUSD, NASUSD).
    Included: VIX, Put/Call ratio, 10Y yield, market breadth.
    """
    data: dict = {}

    print(f"    Fetching VIX...")
    vix = fetch_vix()
    if vix:
        data.update(vix)

    print(f"    Fetching CBOE Put/Call ratio...")
    pcr = fetch_put_call_ratio()
    if pcr:
        data.update(pcr)

    print(f"    Fetching 10Y yield...")
    try:
        tnx = _optional_download("^TNX", "10d", "1d")
        if isinstance(tnx.columns, pd.MultiIndex):
            tnx.columns = tnx.columns.get_level_values(0)
        if not tnx.empty:
            y_now  = round(float(tnx["Close"].iloc[-1]), 2)
            y_5d   = round(float(tnx["Close"].iloc[-5]),  2) if len(tnx) >= 5 else y_now
            data["nominal_10y_yield"]        = y_now
            data["nominal_10y_yield_5d_ago"] = y_5d
            data["yield_direction"]          = "rising" if y_now > y_5d else "falling"
            data["yield_equity_impact"]      = (
                "headwind_for_equities" if y_now > y_5d else "tailwind_for_equities"
            )
    except Exception as e:
        print(f"    ⚠ 10Y yield fetch failed: {e}")

    print(f"    Fetching market breadth (RSP, IWM, sectors, HYG)...")
    breadth = fetch_market_breadth()
    if breadth:
        data.update(breadth)
        for k, v in breadth.items():
            if not isinstance(v, (dict, list)):
                print(f"      ✓ {k}: {v}")

    return data

# ═══════════════════════════════════════════════════════════════
# COMMODITY EXTRAS — COT + Real Yields + Gold/Silver Ratio
# ═══════════════════════════════════════════════════════════════

def fetch_cot_data(market: str = "GOLD") -> dict | None:
    """
    CFTC disaggregated COT report for a given futures market.
    """
    now = datetime.now(timezone.utc)
    for try_year in [now.year, now.year - 1]:
        try:
            url = (
                f"https://www.cftc.gov/files/dea/history/"
                f"fut_disagg_txt_{try_year}.zip"
            )
            r = requests.get(url, timeout=45)
            if r.status_code != 200:
                continue

            z   = zipfile.ZipFile(io.BytesIO(r.content))
            txts = [n for n in z.namelist() if n.endswith(".txt")]
            if not txts:
                continue

            df = pd.read_csv(z.open(txts[0]), low_memory=False)

            mask = (
                df["Market_and_Exchange_Names"]
                .astype(str).str.upper()
                .str.contains(market.upper(), na=False)
            )
            sub = df[mask]
            if sub.empty:
                continue

            latest = sub.iloc[-1]

            def _int(col: str) -> int:
                try:
                    return int(float(str(latest.get(col, 0)).replace(",", "")))
                except (ValueError, TypeError):
                    return 0

            comm_long  = _int("Comm_Positions_Long_All")
            comm_short = _int("Comm_Positions_Short_All")
            nc_long    = _int("NonComm_Positions_Long_All")
            nc_short   = _int("NonComm_Positions_Short_All")
            comm_net   = comm_long  - comm_short
            nc_net     = nc_long   - nc_short

            return {
                "cot_report_date":    str(latest.get("As_of_Date_In_Form_YYMMDD", "")),
                "comm_net":           comm_net,
                "comm_long":          comm_long,
                "comm_short":         comm_short,
                "noncomm_net":        nc_net,
                "noncomm_long":       nc_long,
                "noncomm_short":      nc_short,
                "comm_signal": (
                    "commercials_net_long_bullish"          if comm_net > 0 else
                    "commercials_net_short_bearish_hedge"
                ),
                "spec_signal": (
                    "specs_extremely_long_crowded_trade"    if nc_net > 200_000 else
                    "specs_net_long"                        if nc_net > 0 else
                    "specs_net_short_contrarian_bullish"
                ),
            }
        except Exception as e:
            print(f"    ⚠ COT {market} ({try_year}) failed: {e}")
            continue

    return None

def fetch_real_yield() -> dict | None:
    """
    10Y nominal yield (^TNX) + TIP ETF as inflation proxy.
    """
    try:
        data: dict = {}

        tnx = _optional_download("^TNX", "30d", "1d")
        if isinstance(tnx.columns, pd.MultiIndex):
            tnx.columns = tnx.columns.get_level_values(0)
        if not tnx.empty:
            y_now = round(float(tnx["Close"].iloc[-1]), 2)
            y_5d  = round(float(tnx["Close"].iloc[-5]),  2) if len(tnx) >= 5 else y_now
            y_20d = round(float(tnx["Close"].iloc[-20]), 2) if len(tnx) >= 20 else y_now
            data["nominal_10y_yield"]        = y_now
            data["nominal_10y_yield_5d_ago"] = y_5d
            data["nominal_10y_yield_20d_ago"]= y_20d
            data["yield_direction_5d"]       = "rising" if y_now > y_5d  else "falling"
            data["yield_direction_20d"]      = "rising" if y_now > y_20d else "falling"

        tip = _optional_download("TIP", "30d", "1d")
        if isinstance(tip.columns, pd.MultiIndex):
            tip.columns = tip.columns.get_level_values(0)
        if not tip.empty:
            t_now = round(float(tip["Close"].iloc[-1]), 2)
            t_5d  = round(float(tip["Close"].iloc[-5]),  2) if len(tip) >= 5 else t_now
            data["tip_etf_price"]            = t_now
            data["inflation_expectations"]   = "rising" if t_now > t_5d else "falling"

        if "yield_direction_5d" in data:
            data["real_yield_impact_on_gold"] = (
                "positive_tailwind"  if data["yield_direction_5d"] == "falling" else
                "negative_headwind"
            )

        return data if data else None
    except Exception as e:
        print(f"    ⚠ Real yield fetch failed: {e}")
        return None

def fetch_gold_silver_ratio() -> dict | None:
    """Current gold/silver ratio with historical context and signal."""
    try:
        gold   = _optional_download("GC=F", "60d", "1d")
        silver = _optional_download("SI=F", "60d", "1d")
        for df in (gold, silver):
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
        if gold.empty or silver.empty:
            return None

        g_now  = float(gold["Close"].iloc[-1])
        s_now  = float(silver["Close"].iloc[-1])
        ratio  = round(g_now / s_now, 1)

        ratio_20d = round(
            float(gold["Close"].iloc[-20]) / float(silver["Close"].iloc[-20]), 1
        ) if len(gold) >= 20 and len(silver) >= 20 else ratio

        return {
            "gold_silver_ratio":       ratio,
            "gold_silver_ratio_20d":   ratio_20d,
            "gs_ratio_direction":      "expanding" if ratio > ratio_20d else "compressing",
            "gs_ratio_signal": (
                "silver_historically_cheap_vs_gold"       if ratio > 80 else
                "silver_historically_expensive_vs_gold"   if ratio < 50 else
                "gs_ratio_neutral"
            ),
        }
    except Exception as e:
        print(f"    ⚠ Gold/silver ratio fetch failed: {e}")
        return None

def fetch_commodity_extras(symbol: str) -> dict:
    """
    Bundle all extra data for commodity assets (XAUUSD, XAGUSD).
    """
    data: dict = {}

    print(f"    Fetching real yields + TIP ETF...")
    ry = fetch_real_yield()
    if ry:
        data.update(ry)

    print(f"    Fetching gold/silver ratio...")
    gsr = fetch_gold_silver_ratio()
    if gsr:
        data.update(gsr)

    sym_upper = symbol.upper()
    if "XAU" in sym_upper or "GOLD" in sym_upper:
        market = "GOLD"
    elif "XAG" in sym_upper or "SILVER" in sym_upper:
        market = "SILVER"
    else:
        market = None

    if market:
        print(f"    Fetching CFTC COT ({market}) — ~5 MB download, may take 15s...")
        cot = fetch_cot_data(market)
        if cot:
            data[f"cot_{market.lower()}"] = cot

    return data

# ═══════════════════════════════════════════════════════════════
# CRYPTO DERIVATIVES (Binance public APIs)
# ═══════════════════════════════════════════════════════════════

def fetch_funding_rate(symbol: str, limit: int = 30) -> list[dict] | None:
    try:
        r = requests.get(
            f"{BINANCE_BASE}/fapi/v1/fundingRate",
            params={"symbol": symbol, "limit": limit}, timeout=10,
        )
        r.raise_for_status()
        return [
            {
                "time": datetime.fromtimestamp(e["fundingTime"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
                "rate": round(float(e["fundingRate"]) * 100, 4),
            }
            for e in r.json()
        ]
    except Exception as e:
        print(f"  ⚠ Funding rate fetch failed: {e}")
        return None

def fetch_open_interest_hist(symbol: str, period: str = "1d", limit: int = 30) -> list[dict] | None:
    try:
        r = requests.get(
            f"{BINANCE_BASE}/futures/data/openInterestHist",
            params={"symbol": symbol, "period": period, "limit": limit}, timeout=10,
        )
        r.raise_for_status()
        return [
            {
                "time": datetime.fromtimestamp(e["timestamp"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
                "oi_contracts": round(float(e["sumOpenInterest"]), 2),
                "oi_value_usd": round(float(e["sumOpenInterestValue"]), 0),
            }
            for e in r.json()
        ]
    except Exception as e:
        print(f"  ⚠ Open interest fetch failed: {e}")
        return None

def fetch_long_short_ratio(symbol: str, period: str = "1d", limit: int = 15) -> list[dict] | None:
    try:
        r = requests.get(
            f"{BINANCE_BASE}/futures/data/topLongShortAccountRatio",
            params={"symbol": symbol, "period": period, "limit": limit}, timeout=10,
        )
        r.raise_for_status()
        return [
            {
                "time": datetime.fromtimestamp(e["timestamp"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
                "long_pct":  round(float(e["longAccount"])  * 100, 1),
                "short_pct": round(float(e["shortAccount"]) * 100, 1),
                "ratio":     round(float(e["longShortRatio"]), 3),
            }
            for e in r.json()
        ]
    except Exception as e:
        print(f"  ⚠ Long/short ratio fetch failed: {e}")
        return None

def fetch_taker_volume(symbol: str, period: str = "1d", limit: int = 15) -> list[dict] | None:
    try:
        r = requests.get(
            f"{BINANCE_BASE}/futures/data/takerlongshortRatio",
            params={"symbol": symbol, "period": period, "limit": limit}, timeout=10,
        )
        r.raise_for_status()
        return [
            {
                "time":            datetime.fromtimestamp(e["timestamp"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
                "buy_vol":         round(float(e["buyVol"]),       2),
                "sell_vol":        round(float(e["sellVol"]),      2),
                "buy_sell_ratio":  round(float(e["buySellRatio"]), 3),
            }
            for e in r.json()
        ]
    except Exception as e:
        print(f"  ⚠ Taker volume fetch failed: {e}")
        return None

def fetch_crypto_derivatives(binance_symbol: str) -> dict:
    if not binance_symbol:
        return {}

    data = {}

    funding = fetch_funding_rate(binance_symbol, limit=30)
    if funding:
        data["funding_rate_history"]    = funding
        data["funding_rate_latest"]     = funding[-1]["rate"]
        data["funding_rate_30d_avg"]    = round(sum(f["rate"] for f in funding) / len(funding), 4)

    oi = fetch_open_interest_hist(binance_symbol, period="1d", limit=30)
    if oi:
        data["open_interest_daily"]     = oi
        data["oi_latest_usd"]           = oi[-1]["oi_value_usd"]
        if len(oi) >= 7:
            oi_7d  = oi[-7]["oi_value_usd"]
            oi_now = oi[-1]["oi_value_usd"]
            if oi_7d > 0:
                data["oi_7d_change_pct"] = round((oi_now - oi_7d) / oi_7d * 100, 1)

    ls = fetch_long_short_ratio(binance_symbol, period="1d", limit=15)
    if ls:
        data["long_short_ratio_daily"]  = ls
        data["ls_ratio_latest"]         = ls[-1]["ratio"]

    taker = fetch_taker_volume(binance_symbol, period="1d", limit=15)
    if taker:
        data["taker_buy_sell_daily"]    = taker
        data["taker_ratio_latest"]      = taker[-1]["buy_sell_ratio"]

    return data