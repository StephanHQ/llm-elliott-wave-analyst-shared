#!/usr/bin/env python3
"""
historical_analysis.py — Run LLM analysis as if it were N days ago
══════════════════════════════════════════════════════════════════

Feeds Claude the SAME data pipeline but with OHLCV truncated at a
historical date. The resulting signals get saved to a separate
backtest store so the backtest engine can walk forward from there.

This tests the ANALYSIS quality — not just the confirmation engine.

Usage:
    # Single date
    python historical_analysis.py SPXUSD --date 2026-03-15

    # Range: one analysis per step
    python historical_analysis.py SPXUSD --from 2026-02-01 --to 2026-03-25 --step 5

    # Dry run (show what would be analyzed, no API calls)
    python historical_analysis.py SPXUSD --from 2026-02-01 --to 2026-03-25 --step 5 --dry-run

    # Then backtest all of them
    python backtest_signals.py SPXUSD --store _backtest_history
"""

import argparse
import gc
import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

import pandas as pd

from src.config import (
    STORE_DIR, HISTORY_DIR, PROFILES, DEFAULT_PROFILE,
    PROJECT_ROOT, resolve_symbol, MODEL, CLAUDE_CLI_EFFORT, PROMPT_VERSION,
)
from src.data import (
    fetch_ohlcv, resample, get_current_price,
    fetch_sentiment, fetch_index_extras,
    fetch_crypto_derivatives, fetch_commodity_extras,
)
from src.twelve_data import fetch_intraday_historical, load_from_archive
from src.engine import post_process_signals, generate_telegram_message, display
from src.engine.payload import build_context_entry
from src.engine.orchestrate import run_cascade_steps
from src.engine import call_records
from src.engine.history import recorded_signals
from src.engine.cascade_store import init_cascade_progress, assemble_final_output
from src.engine.period_cache import snapshot_period_key
from src.backtest import as_of_issue_time

# ═══════════════════════════════════════════════════════════════
# BACKTEST STORE — separate from live store
# ═══════════════════════════════════════════════════════════════

BACKTEST_STORE = PROJECT_ROOT / "_backtest_store"
BACKTEST_HISTORY = PROJECT_ROOT / "_backtest_history"


def _bt_store_path(symbol: str, as_of: str) -> Path:
    d = BACKTEST_STORE / symbol.upper()
    d.mkdir(parents=True, exist_ok=True)
    safe = as_of.replace("-", "").replace(":", "").replace("T", "_")
    return d / f"{safe}.json"


def _bt_history_path(symbol: str) -> Path:
    d = BACKTEST_HISTORY / symbol.upper()
    d.mkdir(parents=True, exist_ok=True)
    return d / "trades.jsonl"


def save_backtest_run(symbol: str, as_of: str, output: dict, cost: float,
                      profile: str | None = None, llm: dict | None = None):
    """Save analysis output to backtest store.

    Its signals are issued at the close of the as-of day's daily bar, where
    the run's data ends, or now if the run is saved before that (a run made
    on the as-of day itself): src/backtest.py, as_of_issue_time. Until 18 Dec
    2026 they were stamped 16:00 UTC on the as-of day.
    """
    saved = datetime.now(timezone.utc)
    issued, issued_why = as_of_issue_time(symbol, as_of, saved)
    # Full output snapshot
    path = _bt_store_path(symbol, as_of)
    output["_backtest_meta"] = {
        "as_of_date": as_of,
        "cost_usd": round(cost, 6),
        "generated_at": saved.isoformat(),
        "issued_at": issued.isoformat(),
        "issued_at_source": issued_why,
        "model": MODEL,
        "effort": CLAUDE_CLI_EFFORT,
        "prompt_version": PROMPT_VERSION,
        "profile": profile,
        "llm": llm,          # the run's call records (src/engine/call_records.py)
    }
    path.write_text(json.dumps(output, indent=2))

    # Append signals to backtest trades.jsonl (for backtest_signals.py): the
    # issued trades, and the ones the checks rejected (issued false), as the
    # live runs do (src/engine/history.py, recorded_signals).
    trades_path = _bt_history_path(symbol)
    for sig, checks in recorded_signals(output):
        trigger = sig.get("entry_trigger", {})
        rr_val = sig.get("rr_validation", {})
        ez_val = sig.get("entry_validation", {})
        entry = {
            "timestamp": issued.isoformat(),
            "issued_at": issued.isoformat(),
            "issued_at_source": issued_why,
            "run_id": output.get("run_id"),
            "as_of_date": as_of,
            "run_mode": "historical_backtest",
            "price_at_signal": output.get("current_price"),
            "signal_id": sig.get("signal_id"),
            "signal_type": sig.get("signal_type"),
            **checks,   # issued, and for a rejected signal the check and its reasons
            "trade_horizon": sig.get("trade_horizon", "swing"),
            "trade_context": sig.get("trade_context", ""),
            # Whether this signal bets against its own run's lead scenario.
            # Recorded (not filtered) so backtest_signals.py can score both arms
            # and overturn the suppression if it turns out to be noise. String
            # form because _breakdown() treats a falsy value as "missing".
            "contradicts_lead_scenario": bool(sig.get("contradicts_lead_scenario")),
            "lead_alignment": ("contradicts_lead" if sig.get("contradicts_lead_scenario")
                               else "aligned_with_lead"),
            "direction": sig.get("direction"),
            "entry_zone": sig.get("entry_zone"),
            "entry_zone_reference": trigger.get("entry_zone_reference", ""),
            "stop_loss": sig.get("stop_loss"),
            "targets": sig.get("targets"),
            "risk_reward_stated": rr_val.get("stated_rr"),
            "risk_reward_blended": rr_val.get("blended_rr"),
            "risk_reward_best": rr_val.get("best_rr"),
            "rr_corrected": sig.get("rr_corrected", False),
            "risk_points": rr_val.get("risk_points"),
            "entry_at_current_price": ez_val.get("is_at_current_price"),
            "entry_structural_ref": (ez_val.get("matched_level", {}).get("type")
                                     if ez_val.get("matched_level") else None),
            "confidence": sig.get("confidence"),
            "wave_label": sig.get("wave_label"),
            "confirmation_tf": trigger.get("confirmation_timeframe"),
            "entry_model": trigger.get("entry_model"),
            "confirmation_levels": trigger.get("confirmation_levels"),
            "validity": sig.get("validity"),
            "scenario_ref": sig.get("scenario_ref"),
        }
        with open(trades_path, "a") as f:
            f.write(json.dumps(entry) + "\n")


# ═══════════════════════════════════════════════════════════════
# TRUNCATE OHLCV TO HISTORICAL DATE
# ═══════════════════════════════════════════════════════════════

def truncate_df(df: pd.DataFrame, as_of_date: str) -> pd.DataFrame:
    """Truncate a DataFrame to only include bars up to as_of_date."""
    cutoff = pd.Timestamp(as_of_date)

    # Handle timezone
    if df.index.tz is not None:
        cutoff = cutoff.tz_localize(df.index.tz)

    truncated = df[df.index <= cutoff]
    if truncated.empty:
        # Try end-of-day
        cutoff_eod = cutoff + pd.Timedelta(hours=23, minutes=59)
        truncated = df[df.index <= cutoff_eod]

    return truncated


def fetch_all_truncated(ticker: str, profile: list,
                         as_of_date: str) -> dict[str, pd.DataFrame]:
    """
    Fetch OHLCV for all timeframes and truncate to as_of_date.

    For intraday intervals (30m, 1h) that yfinance can't serve historically,
    falls back to Twelve Data API → local archive chain.
    """
    frames = {}
    raw_cache: dict[str, pd.DataFrame] = {}

    # Intraday intervals that yfinance limits to ~30-60 days
    INTRADAY_INTERVALS = {"30m", "1h"}

    for tf, period, interval, rule, _, _ in profile:
        cache_key = f"{period}_{interval}"

        if cache_key not in raw_cache:
            # Try yfinance first
            df = fetch_ohlcv(ticker, period, interval)
            truncated = truncate_df(df, as_of_date)

            # If empty and it's an intraday interval, try Twelve Data / archive
            if truncated.empty and interval in INTRADAY_INTERVALS:
                print(f"    ⚠ yfinance empty for {interval} at {as_of_date}, trying fallback...")
                fallback = fetch_intraday_historical(
                    ticker, interval, as_of_date,
                    lookback_days=30,
                )
                if fallback is not None and not fallback.empty:
                    truncated = fallback
                else:
                    print(f"    ⚠ No {interval} data available for {as_of_date}")

            raw_cache[cache_key] = truncated

        base = raw_cache[cache_key]

        if base.empty:
            frames[tf] = base
            continue

        if rule and rule in ("4h", "30min"):
            frames[tf] = resample(base.copy(), rule)
        elif rule:
            frames[tf] = resample(base.copy(), rule)
        else:
            frames[tf] = base

    return frames


def get_price_at_date(df_daily: pd.DataFrame, as_of_date: str) -> float:
    """Get the closing price on or just before as_of_date."""
    truncated = truncate_df(df_daily, as_of_date)
    if truncated.empty:
        raise ValueError(f"No price data for {as_of_date}")
    return round(float(truncated["Close"].iloc[-1]), 2)


# ═══════════════════════════════════════════════════════════════
# RUN HISTORICAL ANALYSIS
# ═══════════════════════════════════════════════════════════════

BLIND_SENTIMENT_NOTE = {
    "_unavailable": (
        "Sentiment, positioning and derivatives data are deliberately WITHHELD for "
        "this historical run — they can only be fetched live, so including them "
        "would leak information from after the as-of date. Base the analysis on "
        "price and volume structure alone. Do not guess at or infer sentiment "
        "readings, and do not treat their absence as a signal."
    )
}


@call_records.scoped
def run_historical_analysis(
    symbol: str,
    as_of_date: str,
    profile_name: str = DEFAULT_PROFILE,
    show_output: bool = True,
    sweep_cache: dict | None = None,
    sentiment_mode: str = "as_of",
    anonymise: bool = False,
    with_signals: bool = True,
) -> dict | None:
    """
    Run the full analysis pipeline as if the date were as_of_date.

    - OHLCV truncated to as_of_date
    - current_price = close on as_of_date
    - Sentiment WITHHELD by default (blind_sentiment=True) — see below
    - No prior analysis (each historical run is independent)
    - Results saved to _backtest_store/

    sentiment_mode:
      "as_of"  (default) reconstruct each reading as it stood on as_of_date,
               from _cache/sentiment_history/daily.json — see
               src/sentiment_history.py. Fields the cache cannot supply are
               ABSENT and named in the payload, never carried back from today.
      "blind"  withhold the whole block with an explanatory note. The safe
               fallback when the cache is missing or does not cover the date.
      "live"   send TODAY's readings. A lookahead leak that invalidates the
               run — kept only to reproduce the old behaviour for comparison.

    Every one of these sources returns "now" by default, and the scenarios lean
    on them heavily ("L/S ratio 1.089", "fear/greed 65"), so a run that leaves
    them live measures the future as much as the analysis.

    anonymise: replace the asset's display name with a neutral label so the
    model is less able to recall the instrument's actual history from training.
    MITIGATION, NOT ELIMINATION — the bar dates and the absolute price scale
    still identify a liquid asset. Treat a named-vs-anonymised A/B at the same
    cutoff as the real test of whether parametric memory is driving results.

    sweep_cache: optional dict, shared across a single run_date_range() sweep
    only — never touches the live _store/ cache. When a cacheable timeframe's
    calendar period hasn't changed since the previous sweep step, its analysis
    is reused instead of re-derived, to avoid redundant work on dense sweeps
    (e.g. daily steps against a monthly timeframe). Pass None for standalone
    single-date runs (no prior sweep step exists to reuse).
    """
    asset_info = resolve_symbol(symbol)
    sym = asset_info["symbol"]
    ticker = asset_info["ticker"]
    asset_type = asset_info["type"]
    profile = PROFILES.get(profile_name, PROFILES[DEFAULT_PROFILE])

    # Only what reaches the LLM is anonymised — sym still keys the store, the
    # ticker still drives the fetch. asset_type is deliberately KEPT: it selects
    # the entry-model instructions, so changing it would alter the analysis
    # rather than merely hide the name.
    llm_asset_info = dict(asset_info)
    if anonymise:
        llm_asset_info["display"] = "ASSET"

    tfs = " → ".join(tf for tf, *_ in profile)
    print(f"\n{'═' * 60}")
    print(f"  HISTORICAL ANALYSIS — {sym}")
    print(f"  As-of date: {as_of_date}")
    print(f"  Profile: {profile_name}  |  TFs: {tfs}")
    print(f"{'═' * 60}")

    # ── Fetch and truncate OHLCV ──
    print(f"\n⏳ Fetching & truncating OHLCV to {as_of_date}...")
    try:
        frames = fetch_all_truncated(ticker, profile, as_of_date)
    except Exception as e:
        print(f"  ❌ Data fetch failed: {e}")
        return None

    # Abort rather than analyse a starved window. yfinance periods are relative
    # to today, so truncating at an old as-of date can leave a timeframe with
    # far fewer bars than the profile asks for — measured at 0 daily bars for a
    # 2025-08-01 cutoff under a "1y" period, and 35 of 60 for 2025-09-30. That
    # degradation is invisible in the output and gets worse the further back you
    # sample, so it would bias a calibration curve by age. Failing the date
    # loudly is the only safe behaviour: a sweep with holes is recoverable, a
    # sweep of quietly-degraded analyses is not.
    starved = []
    for tf, _period, _interval, _rule, text_rows, _cacheable in profile:
        df = frames.get(tf)
        n = 0 if df is None or df.empty else len(df)
        if n < text_rows:
            starved.append(f"{tf}: {n} bars < the {text_rows} this profile asks for")
            continue
        print(f"  ✓ {tf}: {n} bars  "
              f"({df.index[0].strftime('%Y-%m-%d')} → {df.index[-1].strftime('%Y-%m-%d')})")
    if starved:
        print(f"  ❌ Not enough history at {as_of_date} after truncation:")
        for msg in starved:
            print(f"       {msg}")
        print(f"     Widen the profile's `period` fields — they are relative to today, "
              f"not to the as-of date.")
        return None

    # ── Get price at date ──
    # Use the daily frame if available, otherwise the lowest TF
    daily_tf = None
    for tf, _, interval, *_ in profile:
        if interval == "1d":
            daily_tf = tf
            break

    if daily_tf and daily_tf in frames and not frames[daily_tf].empty:
        price = round(float(frames[daily_tf]["Close"].iloc[-1]), 2)
    else:
        # Fallback: use whatever the lowest TF's last close is
        first_tf = profile[0][0]
        if first_tf in frames and not frames[first_tf].empty:
            price = round(float(frames[first_tf]["Close"].iloc[-1]), 2)
        else:
            print(f"  ❌ Cannot determine price for {as_of_date}")
            return None

    print(f"  📊 Price at {as_of_date}: ${price:,.2f}")

    # ── Sentiment ──
    sentiment_note = None
    if sentiment_mode == "as_of":
        from src.sentiment_history import build_sentiment_as_of, load_cache
        if load_cache() is None:
            print(f"\n  ⚠ No sentiment history cache — falling back to blind. "
                  f"Build one with: python build_sentiment_history.py")
            sentiment_mode = "blind"
        else:
            print(f"\n🕰  Reconstructing sentiment as of {as_of_date}...")
            sentiment, missing = build_sentiment_as_of(asset_info, as_of_date)
            n = len([k for k in sentiment if not k.startswith("_")])
            print(f"  ✓ {n} field(s) reconstructed"
                  + (f"  |  ABSENT: {', '.join(missing)}" if missing else ""))
            sentiment_note = {"mode": "as_of", "fields": n, "missing": missing}

    if sentiment_mode == "blind":
        print(f"\n🙈 Sentiment WITHHELD (live-only sources would leak the future)")
        sentiment = dict(BLIND_SENTIMENT_NOTE)
        sentiment_note = {"mode": "blind"}
    elif sentiment_mode == "live":
        print(f"\n⚠  Fetching sentiment data (CURRENT, not historical — THIS LEAKS)...")
        sentiment = fetch_sentiment(asset_type)

        if asset_type == "index":
            extras = fetch_index_extras(sym)
            sentiment.update(extras)
        elif asset_type == "crypto" and asset_info.get("binance_futures"):
            derivatives = fetch_crypto_derivatives(asset_info["binance_futures"])
            sentiment.update(derivatives)
        elif asset_type == "commodity":
            extras = fetch_commodity_extras(sym)
            sentiment.update(extras)

    # ── Cascade: highest TF first, same shared loop the live pipeline uses ──
    # No prior, no per-symbol on-disk cache — sweep_cache is a cross-DATE cache
    # local to one run_date_range() sweep (never touches live _store/), and it
    # plugs into the same tf_cache/period_key_fn slots build_cascade_step_payload
    # uses live for load_tf_cache()/live_period_key(). No incremental
    # persistence (on_step_complete=None) — each date's cascade accumulates
    # purely in memory; a mid-loop failure just marks that date FAILED in
    # run_date_range(), matching this file's existing per-date atomicity.
    steps = list(reversed(profile))   # highest TF first — PROFILES is stored lowest→highest
    prior = {"last_run_id": None, "last_run_at": None, "theses": [], "active_signals": []}
    run_id = f"{sym}-BT-{as_of_date}"
    call_records.bind(BACKTEST_STORE / sym / run_id, run_id)   # _backtest_store/<SYM>/<run_id>/calls/
    progress = init_cascade_progress(sym, profile_name, run_id, "full", price, steps)

    print(f"\n📡 Calling Claude (historical cascade, {as_of_date})...")
    try:
        progress, total_cost, tf_hashes, tf_period_keys = run_cascade_steps(
            sym, llm_asset_info, steps, frames, price, sentiment,
            prior, "full", "line", "historical_backtest", profile_name,
            tf_cache=sweep_cache if sweep_cache is not None else {},
            period_key_fn=snapshot_period_key,
            progress=progress,
            on_step_complete=None,
            with_signals=with_signals,
        )
    except Exception as e:
        print(f"  ❌ Historical cascade failed: {e}")
        return None

    output = assemble_final_output(progress)

    print(f"\n🔍 Validating signals...")
    output = post_process_signals(output, price)

    output["current_price"] = price
    # As of the close of the as-of day's daily bar, where the data ends (or
    # now, for a run made before that close): src/backtest.py, as_of_issue_time.
    output["analyzed_at"] = as_of_issue_time(sym, as_of_date, datetime.now(timezone.utc))[0].isoformat()
    output["run_id"] = run_id
    output["run_trigger"] = "historical_backtest"
    output["run_mode"] = "full"

    # ── Update sweep-local cache (never touches live _store/) — richer shape
    # than a plain narrative string, matching the live cascade's context-entry
    # shape (analysis + scenarios_summary + key_levels) so a cache-hit on a
    # LATER date can still build a proper condensed-context entry for the
    # next-lower step in that date's cascade, not just a bare text blurb.
    if sweep_cache is not None:
        cacheable_tfs = {tf for tf, _, _, _, _, cacheable in profile if cacheable}
        for step_record in progress["steps"]:
            tf = step_record["timeframe"]
            if tf not in cacheable_tfs or not step_record.get("narrative"):
                continue
            entry = build_context_entry(tf, {
                "tier_narrative": step_record["narrative"],
                "structural_levels": step_record["structural_levels_contributed"],
            }, progress["scenarios"])
            sweep_cache[tf] = {
                "period_key": step_record["period_key"],
                "analysis": entry["analysis"],
                "scenarios_summary": entry["scenarios_summary"],
                "key_levels": entry["key_levels"],
            }

    # ── Display ──
    if show_output:
        output["telegram_message"] = generate_telegram_message(output)
        display(output)

    # ── Save to backtest store ──
    save_backtest_run(sym, as_of_date, output, total_cost, profile=profile_name,
                      llm=call_records.summary())

    signals_saved = sum(1 for s in output.get("signals", [])
                        if s.get("signal_type") in ("NEW", "UPDATE"))
    print(f"  📁 Saved: {_bt_store_path(sym, as_of_date).name} ({signals_saved} signals)")

    gc.collect()
    return output


# ═══════════════════════════════════════════════════════════════
# RANGE RUNNER
# ═══════════════════════════════════════════════════════════════

def run_date_range(symbol: str, start_date: str, end_date: str,
                    step_days: int = 5, profile_name: str = DEFAULT_PROFILE,
                    show_output: bool = False, dry_run: bool = False,
                    sentiment_mode: str = "as_of", anonymise: bool = False,
                    with_signals: bool = True):
    """Run analysis at regular intervals across a date range."""
    start = datetime.strptime(start_date, "%Y-%m-%d")
    end = datetime.strptime(end_date, "%Y-%m-%d")
    current = start

    dates = []
    while current <= end:
        # Skip weekends for equity indices
        if current.weekday() < 5:  # Mon-Fri
            dates.append(current.strftime("%Y-%m-%d"))
        current += timedelta(days=step_days)

    # Each date is now a full N-step cascade (highest TF -> lowest), not one
    # combined call — n_steps real CLI calls per date instead of 1. Rough
    # placeholder pricing per step (~$0.02 for a non-final tier step, ~$0.06
    # for the final step that also generates signals); recalibrate against
    # _cost_log.jsonl / real sweep costs once available. sweep_cache period-
    # gating can reduce this in practice (a period-gated step still makes a
    # real call, just a cheaper one — this estimate doesn't account for that).
    profile = PROFILES.get(profile_name, PROFILES[DEFAULT_PROFILE])
    n_steps = len(profile)
    est_cost = len(dates) * (0.02 * (n_steps - 1) + 0.06)

    print(f"\n{'═' * 60}")
    print(f"  HISTORICAL BACKTEST RANGE — {symbol}")
    print(f"  From: {start_date}  To: {end_date}  Step: {step_days}d")
    print(f"  Dates to analyze: {len(dates)}  ({n_steps} cascade steps/date = "
          f"up to {len(dates) * n_steps} real CLI calls)")
    print(f"  Estimated cost: ~${est_cost:.2f}  (rough placeholder — each date is now "
          f"a full {n_steps}-step cascade, not 1 combined call; this will take "
          f"meaningfully longer per date than before)")
    print(f"{'═' * 60}")

    if dry_run:
        print(f"\n  [DRY RUN] Would analyze these dates:")
        for i, d in enumerate(dates, 1):
            print(f"    {i:>3}. {d}")
        print(f"\n  Total: {len(dates)} dates × {n_steps} cascade steps "
              f"(up to {len(dates) * n_steps} calls) = ~${est_cost:.2f}")
        return

    results = []
    total_cost = 0.0
    sweep_cache: dict = {}   # scoped to this sweep only — never touches live _store/

    for i, dt in enumerate(dates, 1):
        print(f"\n{'─' * 60}")
        print(f"  [{i}/{len(dates)}] Analyzing {symbol} as of {dt}")
        print(f"{'─' * 60}")

        try:
            output = run_historical_analysis(
                symbol, dt,
                profile_name=profile_name,
                show_output=show_output,
                sweep_cache=sweep_cache,
                sentiment_mode=sentiment_mode,
                anonymise=anonymise,
                with_signals=with_signals,
            )
            if output:
                cost = output.get("_backtest_meta", {}).get("cost_usd", 0)
                total_cost += cost
                n_signals = sum(1 for s in output.get("signals", [])
                                if s.get("signal_type") in ("NEW", "UPDATE"))
                results.append({"date": dt, "status": "OK", "signals": n_signals, "cost": cost})
            else:
                results.append({"date": dt, "status": "FAILED", "signals": 0, "cost": 0})

        except Exception as e:
            print(f"  ❌ Error: {e}")
            results.append({"date": dt, "status": "ERROR", "signals": 0, "cost": 0, "error": str(e)})

    # ── Summary ──
    print(f"\n{'═' * 60}")
    print(f"  RANGE COMPLETE — {symbol}")
    print(f"{'═' * 60}")

    ok = sum(1 for r in results if r["status"] == "OK")
    failed = sum(1 for r in results if r["status"] != "OK")
    total_sigs = sum(r["signals"] for r in results)

    print(f"\n  Analyzed: {ok}/{len(dates)} dates")
    if failed:
        print(f"  Failed:   {failed}")
    print(f"  Signals:  {total_sigs} total")
    print(f"  Cost:     ${total_cost:.4f}")
    print(f"\n  Results saved to: {BACKTEST_STORE / symbol.upper()}/")
    print(f"  Trades saved to:  {_bt_history_path(symbol)}")

    print(f"\n  Next step:")
    print(f"    python backtest_signals.py {symbol} --store _backtest_history")

    print(f"\n{'═' * 60}\n")

    return results


# ═══════════════════════════════════════════════════════════════
# CLI
# ═══════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="Run LLM analysis on historical dates for backtesting"
    )
    parser.add_argument("symbol", help="Symbol (SPXUSD, BTCUSD, etc.)")
    parser.add_argument("--date", "-d", default=None,
                        help="Single date to analyze (YYYY-MM-DD)")
    parser.add_argument("--from", dest="from_date", default=None,
                        help="Start date for range (YYYY-MM-DD)")
    parser.add_argument("--to", dest="to_date", default=None,
                        help="End date for range (YYYY-MM-DD)")
    parser.add_argument("--step", type=int, default=5,
                        help="Days between analyses in range mode (default 5)")
    parser.add_argument("--profile", default=DEFAULT_PROFILE,
                        choices=list(PROFILES.keys()))
    parser.add_argument("--show", action="store_true",
                        help="Show full output for each analysis")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show dates without calling API")
    parser.add_argument("--sentiment", choices=["as_of", "blind", "live"], default="as_of",
                        help="as_of (default): reconstruct readings for the as-of date from "
                             "the local history cache. blind: withhold them. live: send "
                             "TODAY's readings — a lookahead leak, for comparison only.")
    parser.add_argument("--anonymise", action="store_true",
                        help="Hide the asset's display name from the model (bar dates and "
                             "price scale still identify it — mitigation, not elimination)")
    parser.add_argument("--no-signals", action="store_true",
                        help="Skip the trailing signals call. Scenario backtesting scores "
                             "confirmation/invalidation, which the timeframe steps already "
                             "produce — this saves one call per date and measures nothing less.")
    parser.add_argument("--clear", action="store_true",
                        help="Clear backtest store for symbol before running")
    args = parser.parse_args()

    symbol = resolve_symbol(args.symbol)["symbol"]

    if args.clear:
        bt_dir = BACKTEST_STORE / symbol
        hist_path = _bt_history_path(symbol)
        if bt_dir.exists():
            import shutil
            shutil.rmtree(bt_dir)
            print(f"  🗑 Cleared {bt_dir}")
        if hist_path.exists():
            hist_path.unlink()
            print(f"  🗑 Cleared {hist_path}")
        if not args.date and not args.from_date:
            return

    if args.date:
        # run_historical_analysis returns None when the data fetch or the
        # cascade failed. Without propagating that as a non-zero exit,
        # deploy/accumulate.sh logs "✓ <sym> recorded" and the whole job
        # exits 0 for a date that produced no _backtest_store entry at all --
        # which is exactly what happened to BTCUSD and XAUUSD on 2026-09-01.
        if run_historical_analysis(
            symbol, args.date,
            profile_name=args.profile,
            show_output=True,
            sentiment_mode=args.sentiment,
            anonymise=args.anonymise,
            with_signals=not args.no_signals,
        ) is None:
            sys.exit(1)
    elif args.from_date and args.to_date:
        run_date_range(
            symbol,
            args.from_date, args.to_date,
            step_days=args.step,
            profile_name=args.profile,
            show_output=args.show,
            dry_run=args.dry_run,
            sentiment_mode=args.sentiment,
            anonymise=args.anonymise,
            with_signals=not args.no_signals,
        )
    else:
        print("  Specify --date for single analysis or --from/--to for range")
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()