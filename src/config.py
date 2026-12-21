"""
src/config.py — Constants, symbol definitions, timeframe profiles
"""

from pathlib import Path

# ═══════════════════════════════════════════════════════════════
# PATHS
# ═══════════════════════════════════════════════════════════════

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR    = PROJECT_ROOT / "_cache"
STORE_DIR    = PROJECT_ROOT / "_store"
PROMPTS_DIR  = PROJECT_ROOT / "prompts"
HISTORY_DIR  = PROJECT_ROOT / "_history"
COST_LOG     = STORE_DIR / "_cost_log.jsonl"

# ═══════════════════════════════════════════════════════════════
# CHART
# ═══════════════════════════════════════════════════════════════

CHART_W, CHART_H = 600, 350
CHART_DPI = 100

# ═══════════════════════════════════════════════════════════════
# MODEL — main analysis
# ═══════════════════════════════════════════════════════════════

MODEL = "claude-opus-5-5[1m]"
# Pinned, and written into every run file (_meta.model), so a run says which
# model made it. This used to be None (the CLI's own default), and the run
# files did not record the model, so for the runs from September to mid-
# November it is not known; the CLI's own transcripts, kept about 30 days,
# show this exact string requested on 30 Nov and 1 Dec 2026 (96 calls, all
# answered by claude-opus-5-5, CLI 2.1.296).
# "[1m]" asks Claude Code for the 1M-token context window. The largest prompt
# so far was 161,656 tokens, and correction rounds resume the same session,
# so the 200K window can be tight. On a plan without the 1M window, use
# "claude-opus-5-5".

PROMPT_VERSION = "2026-12-18"
# What the model is told: prompts/system_prompt.md and the instructions that
# src/engine/payload.py builds. Every run file records it (_meta.prompt_version,
# _backtest_meta.prompt_version), and each call record holds the exact prompt
# (src/engine/call_records.py). Give it a new date with any change to those
# two files: test_prompt_version.py pins their fingerprint to this version
# and fails until both are updated. 2026-12-18: the 3:1 rule measured from
# the middle of the entry zone to the average target, the order of stop, zone
# and targets, and no entry beyond the wave invalidation. Runs before it
# carry no version; the git history of the two files holds their text (last
# changed 27 Aug 2026, commit dcfee73, before that 8 Aug, dba67da).

MAX_TOKENS = 16384
MAX_RETRIES = 3
RETRY_BASE_DELAY = 10
MAX_SCHEMA_CORRECTIONS = 2   # bounded retry rounds if jsonschema validation fails
MAX_STEP_SCHEMA_CORRECTIONS = 1   # smaller budget for non-final cascade steps (§4) —
                                   # their schema surface is far simpler than the final step's
MAX_MISSING_FIELD_RETRIES = 1     # separate, uncounted-against-the-above budget for the case
                                   # where the ONLY problem is a missing required field (real
                                   # content loss, not a shape/correctness issue) — gets its own
                                   # narrowly-scoped "add this back, touch nothing else" retry

# Claude Opus 5.5 API prices, USD per million tokens. The runs go through the
# subscription CLI, so a run's cost_usd is what the same tokens would cost on
# the API, not a charge. These were Sonnet's prices ($3 / $15) until 17 Dec
# 2026, which understated the cost of the Opus runs.
PRICE_INPUT  = 4.0
PRICE_OUTPUT = 20.0
PRICE_CACHE_WRITE    = PRICE_INPUT * 1.25   # 5-minute cache write: $5.00
PRICE_CACHE_WRITE_1H = PRICE_INPUT * 2.0    # 1-hour cache write: $8.00. The CLI writes
                                            # these: all 3.7M cache-write tokens on
                                            # 30 Nov-1 Dec were 1-hour entries.
PRICE_CACHE_READ  = 0.20                    # 0.05 x input on Opus 5.5

# ═══════════════════════════════════════════════════════════════
# CLAUDE CODE CLI — production runs through the subscription CLI,
# not the pay-per-token API. See docs/claude_cli_auth.md for the
# `claude setup-token` headless-auth setup this depends on.
# ═══════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════
# SIGNAL / SCENARIO COHERENCE
# ═══════════════════════════════════════════════════════════════
# A signal whose direction opposes its own run's lead scenario is the system
# betting against its own primary read. Measured on the BTCUSD live runs to
# 2026-08-27: exactly 2 of 15 signals did this, both `counter_trend` intraday,
# and both were the only two 0%-win, -1.00R trades in the sample.
#
# n=2, so this is a cheap asymmetric bet, not an established result — which is
# why it suppresses at PRESENTATION only. The signal is still generated,
# validated and written to trades.jsonl with `contradicts_lead_scenario` set,
# so backtest_signals.py keeps scoring both arms and can overturn this. Marking
# them NO_TRADE instead would drop them from trades.jsonl (src/engine/history.py)
# and destroy the evidence that decides whether the filter was right.
SUPPRESS_SIGNALS_CONTRADICTING_LEAD = True

CLAUDE_CLI_EFFORT = "low"        # hardcoded, not left to ambient CLAUDE_EFFORT env. It must
                                 # stay explicit: Opus 5.5's own default is medium, and its
                                 # thinking cannot be turned off. Written into every run file.
CLI_TIMEOUT_SECONDS = 900        # kill a hung `claude -p` call after this long
CLI_MAX_RETRIES = 3              # transient failures (malformed output, CLI crash)
CLI_RETRY_BASE_DELAY = 15
CLI_RATE_LIMIT_BACKOFF_MULTIPLIER = 8   # subscription rate-limit hits back off much harder

# ═══════════════════════════════════════════════════════════════
# HAIKU — legacy confirmation fallback
# ═══════════════════════════════════════════════════════════════

HAIKU_MODEL = "haiku"   # CLI alias — deliberately a distinct, cheaper tier from
                        # the main analysis, so unlike MODEL this one DOES need
                        # to be passed explicitly (omitting --model would just
                        # get the default/sonnet, defeating the point of Haiku).
HAIKU_MAX_TOKENS = 2048
HAIKU_PRICE_INPUT  = 0.80
HAIKU_PRICE_OUTPUT = 4.00

# ═══════════════════════════════════════════════════════════════
# SONNET CONFIRMATION GATE
# ═══════════════════════════════════════════════════════════════

SONNET_CONFIRM_MODEL      = None   # same reasoning as MODEL above — don't pin
SONNET_CONFIRM_MAX_TOKENS = 200
SONNET_CONFIRM_PRICE_INPUT  = 3.0
SONNET_CONFIRM_PRICE_OUTPUT = 15.0

# ═══════════════════════════════════════════════════════════════
# DELTA MODE
# ═══════════════════════════════════════════════════════════════

DELTA_HOURS_THRESHOLD = 6
DELTA_PRICE_PCT       = 0.03
DELTA_MAX_TOKENS      = 8192

# ═══════════════════════════════════════════════════════════════
# R:R VALIDATION
# ═══════════════════════════════════════════════════════════════
# The one reward-to-risk rule that decides whether a signal is traded
# (owner decision, 17 Dec 2026), measured from the MIDDLE of the entry zone:
#     risk   = distance from the middle of the entry zone to the stop
#     reward = distance from the middle of the entry zone to the average target
# It is checked once, on the final prices (after the Elliott wave
# recalculation of entries, stop and targets in src/ew_math.py), in
# src/engine/validation.py. A NEW or UPDATE signal below it is rejected: it
# becomes NO_TRADE, with the reason in its notes. The best case (best end of
# the zone to the farthest target, recorded as best_rr) is information only.
MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET = 3.0

# The same minimum, under the name the model instructions in
# src/engine/payload.py quote ("EVERY signal MUST have risk:reward >= 3.0").
MIN_RR = MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET

RR_TOLERANCE = 0.5   # a stated R:R further than this from the measured one is replaced

# ═══════════════════════════════════════════════════════════════
# ENTRIES AGAINST THE WAVE INVALIDATION
# ═══════════════════════════════════════════════════════════════
# An Elliott wave signal names the price where its count is broken
# (confirmation_levels.wave_invalidation_price); its stop sits beyond it.
# True: a NEW or UPDATE signal with any entry (an end of its entry zone or an
# entry level) at or beyond that price is rejected on its final prices
# (src/engine/validation.py, final_check), because such an order is placed
# where the count is already broken. False: it is only warned about
# (src/ew_math.py). Set 18 Dec 2026; it rejects one of the 58 live signals of
# Aug-Nov 2026 that the other checks pass (S&P 500 swing short of 14 Sep:
# entry 7690.12 above its invalidation 7681.19, stop 7692.71).
REJECT_ENTRY_BEYOND_INVALIDATION = True

# ═══════════════════════════════════════════════════════════════
# STOP / TARGET / CONFIRMATION VALIDATION
# ═══════════════════════════════════════════════════════════════

# The stop, target and confirmation checks only warn. The entry check rejects
# an entry zone at the current price with no structural reference
# (src/engine/validation.py). All four run on the final prices.
STOP_STRUCTURAL_TOLERANCE_PCT = 0.5   # a stop more than 0.5% from the level it protects is flagged
TARGET_STRUCTURAL_TOLERANCE_PCT = 1.0  # at least 1 target within 1% of a structural level
CONFIRM_LEVEL_TOLERANCE_PCT = 0.3     # confirmation levels must match structural levels within 0.3%
ENTRY_AT_PRICE_THRESHOLD_PCT = 0.15   # entry within 0.15% of current price = "at price"

# ═══════════════════════════════════════════════════════════════
# BACKTEST
# ═══════════════════════════════════════════════════════════════

BACKTEST_OHLCV_INTERVAL = "1h"     # granularity of the price bars the scorer loads
# Days of bars loaded BEFORE the earliest signal, so indicators computed at entry
# (the trailing-stop ATR) have history. Replaces BACKTEST_OHLCV_PERIOD = "60d",
# which loaded only the last 60 days and started every older signal there.
BACKTEST_HISTORY_DAYS = 21
# Time limit for a signal whose validity text does not start with a duration
# (every live signal so far states one; this only keeps odd rows scoreable).
BACKTEST_DEFAULT_VALIDITY = {"intraday": "24h", "swing": "14d"}
# A trade still running this long after its signal is closed at the close of
# the last bar inside the limit (exit "TIME_LIMIT"): 500 four-hour bars, as
# the old scorer's bar limit was.
BACKTEST_MAX_HOLD_HOURS = 2000
# When an as-of run's data ends (historical_analysis.py): it keeps the daily bar
# of the as-of day and takes that bar's close as the current price, so the data
# runs to the close of that bar. Per market type: (time zone, local close time,
# days after the as-of date). Bitcoin's daily bar ends at midnight UTC; the S&P
# 500's at the 16:00 New York cash close; CME futures (gold, silver, oil, grains)
# close by 17:00 New York. A signal of such a run is issued then, or when the
# run saved it if that came first (src/backtest.py, as_of_issue_time). A market
# whose type is not listed: the end of the as-of day in UTC, which comes after
# the daily close of every market.
AS_OF_DAY_CLOSE = {
    "crypto":    ("UTC", "00:00", 1),
    "index":     ("America/New_York", "16:00", 0),
    "commodity": ("America/New_York", "17:00", 0),
}
AS_OF_DAY_END_UTC = ("UTC", "00:00", 1)
# Where a breakout signal's stop order sits: "break_level" (the level the
# signal says must break, when it lies between the stop and the first target)
# or "zone_edge" (the entry zone's edge facing the price). They differ only
# where the break level is not the zone's near edge (2 of the 4 breakouts).
BACKTEST_BREAKOUT_TRIGGER = "break_level"
# How a pullback signal enters: "entry_levels" (the limit orders the signal
# names, with their sizes; a partial fill is a partial position) or
# "zone_middle" (one limit order at the middle of the entry zone). A signal
# without usable entry levels uses the zone middle either way.
BACKTEST_PULLBACK_ENTRY = "entry_levels"
# Trading costs per round trip (spread, fees, slippage), subtracted from every
# trade in R (cost / planned risk; a partial position pays its share):
# - BTCUSD 0.10% of the entry price: perpetual futures charge about 0.04-0.05%
#   a side to takers, plus the spread;
# - SPXUSD 0.5 index points: two ticks of the E-mini S&P 500 with fees, or a
#   typical index CFD spread;
# - XAUUSD 0.30 USD an ounce: a gold futures or CFD spread with fees.
BACKTEST_COSTS = {
    "BTCUSD": {"pct_of_price": 0.10},
    "SPXUSD": {"points": 0.5},
    "XAUUSD": {"points": 0.30},
}
BACKTEST_DEFAULT_MANAGEMENT = {
    "partial_1_pct": 0.40,
    "partial_2_pct": 0.35,
    "partial_3_pct": 0.25,
}

# ═══════════════════════════════════════════════════════════════
# SYMBOLS
# ═══════════════════════════════════════════════════════════════

SYMBOLS = {
    "BTCUSD": {
        "yfinance":        "BTC-USD",
        "binance_futures": "BTCUSDT",
        "type":            "crypto",
    },
    "ETHUSD": {
        "yfinance":        "ETH-USD",
        "binance_futures": "ETHUSDT",
        "type":            "crypto",
    },
    "SOLUSD": {
        "yfinance":        "SOL-USD",
        "binance_futures": "SOLUSDT",
        "type":            "crypto",
    },
    "SPXUSD": {
        "yfinance":        "^GSPC",
        "binance_futures": None,
        "type":            "index",
    },
    "NASUSD": {
        "yfinance":        "^IXIC",
        "binance_futures": None,
        "type":            "index",
    },
    "XAUUSD": {
        "yfinance":        "GC=F",
        "binance_futures": None,
        "type":            "commodity",
    },
    "XAGUSD": {
        "yfinance":        "SI=F",
        "binance_futures": None,
        "type":            "commodity",
    },
    "CRUDE_OIL": {
        "yfinance":        "CL=F",
        "binance_futures": None,
        "type":            "commodity",
    },
    "CORN": {
        "yfinance":        "ZC=F",
        "binance_futures": None,
        "type":            "commodity",
    },
    "WHEAT": {
        "yfinance":        "ZW=F",
        "binance_futures": None,
        "type":            "commodity",
    },
}

def resolve_symbol(name: str) -> dict:
    name = name.upper().replace("-", "").replace("=", "").replace("/", "")
    if name in SYMBOLS:
        cfg = SYMBOLS[name]
        return {
            "symbol": name, "ticker": cfg["yfinance"],
            "display": name, "type": cfg["type"],
            "binance_futures": cfg.get("binance_futures"),
        }
    for sym, cfg in SYMBOLS.items():
        yf_norm = cfg["yfinance"].upper().replace("-", "").replace("=", "")
        if name == yf_norm:
            return {
                "symbol": sym, "ticker": cfg["yfinance"],
                "display": sym, "type": cfg["type"],
                "binance_futures": cfg.get("binance_futures"),
            }
    for sym, cfg in SYMBOLS.items():
        if cfg.get("binance_futures") and name == cfg["binance_futures"].upper():
            return {
                "symbol": sym, "ticker": cfg["yfinance"],
                "display": sym, "type": cfg["type"],
                "binance_futures": cfg["binance_futures"],
            }
    raise ValueError(f"Unknown symbol: '{name}'. Available: {', '.join(sorted(SYMBOLS.keys()))}")

def list_symbols() -> list[str]:
    return sorted(SYMBOLS.keys())

# ═══════════════════════════════════════════════════════════════
# TIMEFRAME PROFILES
# ═══════════════════════════════════════════════════════════════

PROFILES = {
    "position": [
        ("1W",  "2y",  "1wk", None,    40, False),
        ("1M",  "5y",  "1mo", None,    24, True),
        ("3M",  "10y", "1mo", "QE",    16, True),
        ("6M",  "15y", "1mo", "6ME",   12, True),
        ("1Y",  "20y", "1mo", "YE",    10, True),
    ],
    "swing": [
        ("30m", "30d", "30m", None,    50, False),
        ("4H",  "60d", "1h",  "4h",    40, False),
        ("1D",  "1y",  "1d",  None,    60, False),
        ("1W",  "2y",  "1wk", None,    40, False),
        ("1M",  "5y",  "1mo", None,    24, True),
        ("3M",  "10y", "1mo", "QE",    16, True),
    ],
    # Cascade for scenario backtesting. Drops 4H/30m: their counts resolve in
    # hours, far inside any months-long scoring window, so they are wasted spend
    # at the wrong horizon. Keeps 1D deliberately — key_levels come from the
    # LAST step that touched a scenario, and a 3M/1M/1W-only run leaves them at
    # Cycle-degree distance. Measured on BTCUSD 2026-02-20 with 1D omitted: two
    # of three scenarios had their nearest level 27%+ away and were still
    # UNRESOLVED after 180 days, i.e. paid for and unscoreable. 1D pulls them
    # back to the single-digit percentages the live swing runs produce.
    # NOTE the deliberately oversized `period` values. yfinance periods are
    # relative to TODAY, and historical_analysis.py truncates the result at the
    # as-of date — so a live-sized window silently starves older cutoffs. With
    # 1D at "1y", a 2025-08-01 cutoff yielded ZERO daily bars (the run failed)
    # and 2025-09-30 yielded 35 against the 60 the profile asks for, a bias that
    # worsens the further back you sample and would quietly corrupt a
    # calibration curve. Widening costs nothing at the model: the 5th tuple
    # field still caps how many rows reach the prompt, so only the yfinance
    # download grows. Intraday timeframes could NOT be widened this way
    # (yfinance caps 30m at ~60d), which is a second reason the backtest
    # profile stops at 1D.
    "backtest": [
        ("1D",  "10y", "1d",  None,    60, False),
        ("1W",  "10y", "1wk", None,    40, False),
        ("1M",  "max", "1mo", None,    24, True),
        ("3M",  "max", "1mo", "QE",    16, True),
    ],
    # Two-step cascade: establish the weekly count, then let the daily step
    # nest its sub-structure inside that same scenario set (no fan-out — the
    # 4-scenario cascade cap in payload.py applies across both steps).
    "weekly_daily": [
        ("1D",  "1y",  "1d",  None,    60, False),
        ("1W",  "2y",  "1wk", None,    40, False),
    ],
    "intraday": [
        ("30m", "30d", "30m", None,    50, False),
        ("1H",  "30d", "1h",  None,    50, False),
        ("4H",  "60d", "1h",  "4h",    40, False),
        ("1D",  "1y",  "1d",  None,    40, False),
        ("1W",  "2y",  "1wk", None,    30, True),
        ("1M",  "5y",  "1mo", None,    16, True),
    ],
}

DEFAULT_PROFILE = "swing"

# Maps each timeframe to one of the three narrative tiers the prompt/schema
# already use (market_structure_read.{highest,mid,lowest}_tf_wave_read). Used
# by the cascading pipeline to know which tier a given cascade step's narrative
# rolls up into.
TF_TIER = {
    "1Y": "highest", "6M": "highest", "3M": "highest", "1M": "highest",
    "1W": "mid", "1D": "mid", "4H": "mid",
    "1H": "lowest", "30m": "lowest",
}

WATCH_INTERVAL_SECONDS = 300
BINANCE_BASE = "https://fapi.binance.com"

# ═══════════════════════════════════════════════════════════════
# CONFIRMATION ENGINE
# ═══════════════════════════════════════════════════════════════

CONFIRM_CANDLE_COUNT = 50

CONFIRM_TF_MAP = {
    "30m": ("14d",  "30m"),
    "1H":  ("7d",   "1h"),
    "4H":  ("30d",  "1h"),
    "1D":  ("60d",  "1d"),
    "1W":  ("1y",   "1wk"),
}

# ═══════════════════════════════════════════════════════════════
# SMC ENTRY MODELS
# ═══════════════════════════════════════════════════════════════

SMC_ENTRY_MODELS = {
    "model_1_poi_mss_fvg": {
        "name": "POI + MSS + FVG",
        "description": "HTF POI test + market structure shift + fair value gap entry",
        "required_levels": ["liquidity_grab_level", "mss_level", "fvg_lookback_bars"],
        "optional_levels": ["displacement_fallback"],
    },
    "model_3_poi_mss_fvg_ote": {
        "name": "POI + MSS + FVG in OTE",
        "description": "HTF POI + MSS + FVG within optimal trade entry (62-79% retrace)",
        "required_levels": ["liquidity_grab_level", "mss_level", "ote_swing_low", "ote_swing_high", "fvg_lookback_bars"],
        "optional_levels": ["displacement_fallback"],
    },
    "model_4_box": {
        "name": "Box Setup",
        "description": "Consolidation range break + liquidity grab + retest of range",
        "required_levels": ["consolidation_high", "consolidation_low", "liquidity_grab_level"],
        "optional_levels": ["mss_level"],
    },
}

# ═══════════════════════════════════════════════════════════════
# EW COUNT-BASED ENTRY MODELS
# ═══════════════════════════════════════════════════════════════
# NOTE: the real EW entry-model definitions sent to the LLM live in
# src/engine/payload.py's _build_entry_trigger_instructions() — this file
# used to have a duplicate copy here (EW_ENTRY_MODELS) that was imported
# but never referenced; it was deleted to avoid the two drifting apart.

EW_INVALIDATION_RULES = {
    "wave_iv_cannot_enter_wave_i": (
        "In an impulse, wave 4 cannot enter wave 1 price territory"
    ),
    "wave_ii_cannot_retrace_beyond_wave_i_origin": (
        "Wave 2 cannot retrace beyond the origin of wave 1"
    ),
    "wave_iii_cannot_be_shortest": (
        "Wave 3 cannot be the shortest impulse wave"
    ),
    "wave_b_cannot_exceed_wave_a_origin": (
        "In a flat/zigzag, wave B cannot exceed wave A's origin (for regular flats)"
    ),
    "count_invalidation_new_high": (
        "A new high/low invalidates the bearish/bullish count entirely"
    ),
    "degree_violation": (
        "Price action violates the assumed wave degree structure"
    ),
}

STRUCTURAL_LEVEL_TYPES = {
    "demand_zone":         "Bullish order block / demand zone",
    "supply_zone":         "Bearish order block / supply zone",
    "fvg_bullish":         "Bullish fair value gap",
    "fvg_bearish":         "Bearish fair value gap",
    "swing_high":          "Confirmed swing high",
    "swing_low":           "Confirmed swing low",
    "fib_level":           "Fibonacci retracement or extension level",
    "consolidation_high":  "Upper boundary of consolidation",
    "consolidation_low":   "Lower boundary of consolidation",
    "breaker_block":       "Former support turned resistance (or vice versa)",
    "equal_highs":         "Liquidity above equal highs",
    "equal_lows":          "Liquidity below equal lows",
}