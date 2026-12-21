#!/usr/bin/env python3
"""
test_signals.py — Signal confirmation test via SMC conditions + legacy fallback
────────────────────────────────────────────────────────────────────────────────

Tests active signals against current market data using the new SMC entry
model conditions (numeric checks) plus optional Sonnet quality gate.

Falls back to legacy Haiku-based checks for signals without an entry_model.

Usage:
    python test_signals.py SPXUSD
    python test_signals.py SPXUSD -v
    python test_signals.py SPXUSD -s abc123
    python test_signals.py SPXUSD --dry-run
    python test_signals.py SPXUSD --sonnet-gate   # also run Sonnet quality check
"""

import argparse
import json
import sys
import time
from datetime import datetime, timezone

from src.config import (
    STORE_DIR, COST_LOG, resolve_symbol,
    HAIKU_MODEL, HAIKU_PRICE_INPUT, HAIKU_PRICE_OUTPUT,
    CONFIRM_TF_MAP, CONFIRM_CANDLE_COUNT,
    SONNET_CONFIRM_MODEL, SONNET_CONFIRM_MAX_TOKENS,
    SONNET_CONFIRM_PRICE_INPUT, SONNET_CONFIRM_PRICE_OUTPUT,
)
from src.data import (
    fetch_ohlcv, resample, df_to_ohlcv_csv, get_current_price,
    fetch_sentiment, fetch_funding_rate, fetch_long_short_ratio,
    fetch_taker_volume, fetch_open_interest_hist,
)
from src.smc_conditions import (
    evaluate_entry_model,
    check_stop_hit, check_target_hit, calculate_trailing_stop,
    SCORE_CONFIRMED, SCORE_DEVELOPING,
)
from src.confirm import sonnet_quality_gate
from src.engine.cli_client import cli_complete, strip_json_fences

# ═══════════════════════════════════════════════════════════════
# HAIKU — legacy fallback for signals without entry_model
# ═══════════════════════════════════════════════════════════════

HAIKU_SYSTEM = """You evaluate candle pattern conditions against OHLCV data.

You receive one or more candle_pattern conditions and recent OHLCV candles.
For each condition, determine if the pattern is present in the data.

Respond in JSON only:
{
  "results": [
    {"pattern": "<pattern_name>", "met": true|false, "note": "<max 15 words>"}
  ]
}

Rules:
- Evaluate ONLY what has printed. No speculation about future candles.
- Be strict: partial formations = false.
- Keep each note under 15 words.
"""

# ═══════════════════════════════════════════════════════════════
# LOAD SIGNALS
# ═══════════════════════════════════════════════════════════════

def load_active_signals(symbol: str) -> list[dict]:
    path = STORE_DIR / f"{symbol}.json"
    if not path.exists():
        print(f"  ❌ No store file: {path}")
        return []
    data = json.loads(path.read_text())
    return [s for s in data.get("active_signals", []) if s.get("status") == "ACTIVE"]

def resolve_confirm_tf(signal: dict) -> str:
    trigger = signal.get("entry_trigger", {})
    tf = trigger.get("confirmation_timeframe", "").upper().strip()
    if tf in CONFIRM_TF_MAP:
        return tf
    return "4H"

# ═══════════════════════════════════════════════════════════════
# FETCH DATA
# ═══════════════════════════════════════════════════════════════

def fetch_candles_df(ticker: str, confirm_tf: str):
    period, interval = CONFIRM_TF_MAP[confirm_tf]
    df = fetch_ohlcv(ticker, period, interval)
    if confirm_tf == "4H" and interval == "1h":
        df = resample(df, "4h")
    return df

def fetch_secondary_df(ticker: str, confirm_tf: str):
    secondary_map = {
        "4H": ("30m", "14d", "30m"),
        "1D": ("4H",  "30d", "1h"),
        "1W": ("1D",  "60d", "1d"),
    }
    entry = secondary_map.get(confirm_tf)
    if not entry:
        return None, None
    label, period, interval = entry
    df = fetch_ohlcv(ticker, period, interval)
    if label == "4H" and interval == "1h":
        df = resample(df, "4h")
    return label, df

def fetch_derivatives_snapshot(binance_symbol: str | None) -> dict:
    if not binance_symbol:
        return {}
    data = {}
    funding = fetch_funding_rate(binance_symbol, limit=10)
    if funding:
        data["funding_rate"] = funding[-1]["rate"]
        data["funding_rate_recent"] = [f["rate"] for f in funding[-5:]]
    ls = fetch_long_short_ratio(binance_symbol, period="1d", limit=5)
    if ls:
        data["ls_ratio"] = ls[-1]["ratio"]
    taker = fetch_taker_volume(binance_symbol, period="1d", limit=5)
    if taker:
        data["taker_ratio"] = taker[-1]["buy_sell_ratio"]
    oi = fetch_open_interest_hist(binance_symbol, period="1d", limit=5)
    if oi:
        data["oi_usd"] = oi[-1]["oi_value_usd"]
    return data

# ═══════════════════════════════════════════════════════════════
# LEGACY NUMERIC CONDITION EVALUATOR
# ═══════════════════════════════════════════════════════════════

def compare(actual: float, operator: str, target) -> bool:
    if operator == "gt":      return actual > target
    if operator == "lt":      return actual < target
    if operator == "gte":     return actual >= target
    if operator == "lte":     return actual <= target
    if operator == "eq":      return actual == target
    if operator == "between":
        if isinstance(target, list) and len(target) == 2:
            return target[0] <= actual <= target[1]
    return False

def eval_numeric_condition(cond, price, df_primary, df_secondary, derivatives, sentiment):
    ctype = cond.get("type", "")
    op = cond.get("operator", "")
    target = cond.get("value")
    desc = cond.get("description", "")

    if target is None:
        return {"met": False, "actual": None, "note": f"No target: {desc}"}

    if ctype == "price":
        metric = cond.get("metric", "close")
        if df_primary is None or df_primary.empty:
            return {"met": False, "actual": None, "note": "No candle data"}
        col_map = {"close": "Close", "high": "High", "low": "Low", "open": "Open"}
        col = col_map.get(metric, "Close")
        actual = float(df_primary[col].iloc[-1])
        return {"met": compare(actual, op, target), "actual": round(actual, 2), "note": desc}

    if ctype == "funding_rate":
        actual = derivatives.get("funding_rate")
        if actual is None:
            return {"met": False, "actual": None, "note": "No funding rate"}
        return {"met": compare(actual, op, target), "actual": actual, "note": desc}

    if ctype == "ls_ratio":
        actual = derivatives.get("ls_ratio")
        if actual is None:
            return {"met": False, "actual": None, "note": "No L/S ratio"}
        return {"met": compare(actual, op, target), "actual": actual, "note": desc}

    if ctype == "taker_ratio":
        actual = derivatives.get("taker_ratio")
        if actual is None:
            return {"met": False, "actual": None, "note": "No taker ratio"}
        return {"met": compare(actual, op, target), "actual": actual, "note": desc}

    if ctype == "volume":
        if df_primary is None or df_primary.empty:
            return {"met": False, "actual": None, "note": "No volume data"}
        actual = float(df_primary["Volume"].iloc[-1])
        return {"met": compare(actual, op, target), "actual": round(actual, 0), "note": desc}

    return {"met": False, "actual": None, "note": f"Unknown type: {ctype}"}

# ═══════════════════════════════════════════════════════════════
# HAIKU PATTERN EVALUATOR (legacy)
# ═══════════════════════════════════════════════════════════════

def eval_pattern_conditions(pattern_conds, df_primary, df_secondary, max_candles):
    if not pattern_conds:
        return [], {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}

    candles = {}
    if df_primary is not None and not df_primary.empty:
        candles["primary"] = df_to_ohlcv_csv(df_primary, max_candles)
    if df_secondary is not None and not df_secondary.empty:
        candles["secondary"] = df_to_ohlcv_csv(df_secondary, max_candles)

    payload = {
        "conditions": [
            {"pattern": c.get("pattern", "?"),
             "timeframe": c.get("timeframe", "?"),
             "description": c.get("description", "")}
            for c in pattern_conds
        ],
        "candles": candles,
    }

    try:
        raw, cli_usage, _session_id = cli_complete(
            json.dumps(payload), HAIKU_SYSTEM, model=HAIKU_MODEL,
            price_input=HAIKU_PRICE_INPUT, price_output=HAIKU_PRICE_OUTPUT,
        )
    except Exception as e:
        print(f"    ❌ Haiku error: {e}")
        results = [{"pattern": c.get("pattern", "?"), "met": False, "note": "CLI error"}
                   for c in pattern_conds]
        return results, {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}

    raw = strip_json_fences(raw)

    in_tok, out_tok = cli_usage["input_tokens"], cli_usage["output_tokens"]
    cost = cli_usage["cost"]
    usage = {"input_tokens": in_tok, "output_tokens": out_tok, "cost_usd": round(cost, 6)}

    try:
        parsed = json.loads(raw)
        results = parsed.get("results", [])
    except json.JSONDecodeError:
        print(f"    ⚠ Non-JSON: {raw[:200]}")
        results = [{"pattern": c.get("pattern", "?"), "met": False, "note": "Parse error"}
                   for c in pattern_conds]

    return results, usage

def log_test_cost(symbol: str, signal_id: str, usage: dict, model: str = ""):
    STORE_DIR.mkdir(exist_ok=True)
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": model or HAIKU_MODEL,
        "type": "test_confirmation",
        "symbol": symbol,
        "signal_id": signal_id,
        "input_tokens": usage.get("input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "cost_usd": usage.get("cost_usd", 0),
    }
    with open(COST_LOG, "a") as f:
        f.write(json.dumps(entry) + "\n")

# ═══════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════

SEP = "─" * 70

def main():
    from dotenv import load_dotenv
    load_dotenv()

    parser = argparse.ArgumentParser(description="Signal confirmation test")
    parser.add_argument("symbol", help="Symbol (BTCUSD, XAUUSD, etc.)")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--signal", "-s", default=None, help="Signal ID prefix filter")
    parser.add_argument("--candles", "-c", type=int, default=CONFIRM_CANDLE_COUNT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--sonnet-gate", action="store_true",
                        help="Also run Sonnet quality gate on SMC-confirmed signals")
    args = parser.parse_args()

    asset_info = resolve_symbol(args.symbol)
    symbol = asset_info["symbol"]
    ticker = asset_info["ticker"]

    signals = load_active_signals(symbol)
    if not signals:
        print(f"\n  No active signals for {symbol}")
        sys.exit(0)

    if args.signal:
        signals = [s for s in signals if s.get("signal_id", "").startswith(args.signal)]
        if not signals:
            print(f"\n  No signal matching '{args.signal}'")
            sys.exit(1)

    print(f"\n⏳ Fetching shared data...")
    price = get_current_price(ticker)
    print(f"  Price: ${price:,.2f}")

    derivatives = fetch_derivatives_snapshot(asset_info.get("binance_futures"))
    for k, v in derivatives.items():
        if not isinstance(v, list):
            print(f"  {k}: {v}")

    sentiment = fetch_sentiment(asset_info["type"])
    for k, v in sentiment.items():
        print(f"  {k}: {v}")

    # Count SMC vs legacy signals
    smc_count = sum(1 for s in signals if s.get("entry_trigger", {}).get("entry_model"))
    legacy_count = len(signals) - smc_count

    print(f"\n{'═' * 70}")
    print(f"  SIGNAL CONFIRMATION — {symbol} @ ${price:,.2f}")
    print(f"  Signals: {len(signals)} ({smc_count} SMC, {legacy_count} legacy)")
    print(f"  Sonnet gate: {'ON' if args.sonnet_gate else 'OFF'}")
    print(f"{'═' * 70}")

    total_cost = 0.0
    rows = []

    for i, sig in enumerate(signals, 1):
        sig_id = sig.get("signal_id", "?")[:12]
        direction = sig.get("direction", "?")
        horizon = sig.get("trade_horizon", "?")
        confirm_tf = resolve_confirm_tf(sig)
        entry_zone = sig.get("entry_zone", [])
        entry_str = (
            f"${entry_zone[0]:,.0f}–${entry_zone[-1]:,.0f}" if len(entry_zone) > 1
            else f"${entry_zone[0]:,.0f}" if entry_zone else "—"
        )

        trigger = sig.get("entry_trigger", {})
        has_smc_model = bool(trigger.get("entry_model"))

        print(f"\n{SEP}")
        dir_icon = "🔴" if direction == "SHORT" else "🟢"
        mode_label = f"SMC:{trigger.get('entry_model', '?')}" if has_smc_model else "LEGACY"
        print(f"  [{i}/{len(signals)}] {dir_icon} {sig_id} {direction} {horizon.upper()}"
              f" | TF: {confirm_tf} | Entry: {entry_str} | {mode_label}")

        if args.dry_run:
            if has_smc_model:
                print(f"  [DRY RUN] SMC levels: {json.dumps(trigger.get('confirmation_levels', {}))}")
            else:
                conditions = trigger.get("conditions", [])
                print(f"  [DRY RUN] {len(conditions)} legacy conditions")
            rows.append({"sig_id": sig_id, "direction": direction, "horizon": horizon,
                         "tf": confirm_tf, "status": "DRY", "cost": 0, "mode": mode_label})
            continue

        # ── Fetch candles ──
        try:
            df_primary = fetch_candles_df(ticker, confirm_tf)
            sec_label, df_secondary = fetch_secondary_df(ticker, confirm_tf)
        except Exception as e:
            print(f"  ❌ Candle fetch failed: {e}")
            rows.append({"sig_id": sig_id, "direction": direction, "horizon": horizon,
                         "tf": confirm_tf, "status": "ERR", "cost": 0, "mode": mode_label})
            continue

        # ════════════════════════════════════════════════════
        # SMC PATH
        # ════════════════════════════════════════════════════
        if has_smc_model:
            model_name = trigger.get("entry_model", "model_1_poi_mss_fvg")
            levels = trigger.get("confirmation_levels", {})

            print(f"  📐 Running {model_name}...")
            model_result = evaluate_entry_model(model_name, direction, levels, df_primary)

            # Display individual conditions
            for name, cond in model_result["results"].items():
                icon = "✅" if cond.get("met") else "❌"
                w = cond.get("weight", 0)
                note = cond.get("note", "")[:60]
                print(f"    {icon} {name} (w={w:.2f}): {note}")

                # Verbose: show extra details
                if args.verbose:
                    for k, v in cond.items():
                        if k not in ("met", "weight", "note", "source"):
                            print(f"       {k}: {v}")

            score = model_result["score_pct"]
            mss = model_result["mss_met"]
            confirmed = model_result["confirmed"]

            status_icon = "✅" if confirmed else ("🔄" if model_result["developing"] else "❌")
            print(f"\n  {status_icon} Score: {score}% | MSS: {'✅' if mss else '❌'}"
                  f" | {model_result['summary'].split(' |')[0]}")

            # Stop distance info
            trail = calculate_trailing_stop(df_primary)
            if trail:
                print(f"  📏 ATR trailing stop: {trail:.2f} points ({confirm_tf})")

            # Sonnet quality gate (optional)
            sonnet_cost = 0.0
            sonnet_result = None
            if confirmed and args.sonnet_gate:
                print(f"\n  🤖 Running Sonnet quality gate...")
                sonnet_result, sonnet_cost = sonnet_quality_gate(df_primary, sig, model_result)
                total_cost += sonnet_cost

                quality = sonnet_result.get("quality", "?")
                enter = sonnet_result.get("enter", False)
                note = sonnet_result.get("note", "")
                q_icon = "✅" if enter else "❌"
                print(f"  {q_icon} Sonnet: quality={quality}, enter={enter}")
                if note:
                    print(f"     {note}")

            rows.append({
                "sig_id": sig_id, "direction": direction, "horizon": horizon,
                "tf": confirm_tf, "mode": f"SMC:{model_name}",
                "confirmed": confirmed,
                "score": score, "mss_met": mss,
                "sonnet": sonnet_result.get("quality") if sonnet_result else None,
                "cost": sonnet_cost,
            })

        # ════════════════════════════════════════════════════
        # LEGACY PATH
        # ════════════════════════════════════════════════════
        else:
            conditions = trigger.get("conditions", [])
            if not conditions:
                text_criteria = trigger.get("confirmation_criteria", [])
                print(f"  ⚠ No structured conditions — {len(text_criteria)} text criteria only")
                for tc in text_criteria[:5]:
                    print(f"    • {tc[:100]}")
                rows.append({"sig_id": sig_id, "direction": direction, "horizon": horizon,
                             "tf": confirm_tf, "status": "NO_CONDITIONS", "cost": 0,
                             "mode": "LEGACY"})
                continue

            numeric_conds = [c for c in conditions if c.get("type") != "candle_pattern"]
            pattern_conds = [c for c in conditions if c.get("type") == "candle_pattern"]
            print(f"  Conditions: {len(numeric_conds)} numeric + {len(pattern_conds)} pattern")

            # Evaluate numeric
            numeric_results = []
            for cond in numeric_conds:
                result = eval_numeric_condition(cond, price, df_primary, df_secondary,
                                                 derivatives, sentiment)
                numeric_results.append({**cond, **result})

            # Evaluate patterns (Haiku)
            haiku_usage = {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
            pattern_results = []

            if pattern_conds:
                t0 = time.time()
                haiku_results, haiku_usage = eval_pattern_conditions(
                    pattern_conds, df_primary,
                    df_secondary if sec_label else None,
                    args.candles,
                )
                elapsed = time.time() - t0
                print(f"  🤖 Haiku: {haiku_usage['input_tokens']:,} in /"
                      f" {haiku_usage['output_tokens']:,} out |"
                      f" ${haiku_usage['cost_usd']:.6f} | {elapsed:.1f}s")
                log_test_cost(symbol, sig.get("signal_id", ""), haiku_usage)
                total_cost += haiku_usage["cost_usd"]

                haiku_by_pat = {r.get("pattern", ""): r for r in haiku_results}
                for cond in pattern_conds:
                    pat = cond.get("pattern", "?")
                    hr = haiku_by_pat.get(pat, {"met": False, "note": "No result"})
                    pattern_results.append({**cond, "met": hr.get("met", False),
                                            "note": hr.get("note", "")})
            else:
                print(f"  ✓ No pattern conditions — Haiku not needed")

            all_results = numeric_results + pattern_results
            all_met = all(r.get("met", False) for r in all_results)

            verdict = "✅ CONFIRMED" if all_met else "❌ NOT CONFIRMED"
            n_met = sum(1 for r in all_results if r.get("met"))
            print(f"\n  {verdict}  ({n_met}/{len(all_results)} conditions met)")

            for r in all_results:
                ctype = r.get("type", "?")
                met = r.get("met", False)
                icon_r = "✅" if met else "❌"
                desc = r.get("description", "")[:60]

                if ctype == "candle_pattern":
                    pat = r.get("pattern", "?")
                    note = r.get("note", "")[:40]
                    print(f"    {icon_r} [{ctype}] {pat} — {desc}")
                    if note and args.verbose:
                        print(f"       {note}")
                else:
                    actual = r.get("actual")
                    op = r.get("operator", "?")
                    target = r.get("value", "?")
                    metric = r.get("metric", "")
                    m_str = f".{metric}" if metric else ""

                    if ctype == "price" and isinstance(actual, (int, float)):
                        a_str = f"${actual:,.2f}"
                        t_str = f"${target:,.0f}" if isinstance(target, (int, float)) else str(target)
                    elif isinstance(actual, (int, float)):
                        a_str = f"{actual}"
                        t_str = str(target)
                    else:
                        a_str = str(actual)
                        t_str = str(target)

                    print(f"    {icon_r} [{ctype}{m_str}] {a_str} {op} {t_str} — {desc}")

            rows.append({
                "sig_id": sig_id, "direction": direction, "horizon": horizon,
                "tf": confirm_tf, "mode": "LEGACY",
                "confirmed": all_met,
                "met": n_met, "total": len(all_results),
                "haiku_calls": 1 if pattern_conds else 0,
                "cost": haiku_usage["cost_usd"],
            })

    # ── Summary ──
    print(f"\n{'═' * 70}")
    print(f"  SUMMARY — {symbol} @ ${price:,.2f}")
    print(f"{'═' * 70}")

    tested = [r for r in rows if "confirmed" in r]

    if tested:
        print(f"\n  {'Signal':<14} {'Dir':<6} {'Hz':<10} {'TF':<5} "
              f"{'Mode':<28} {'Entry?':<8} {'Score':>6} {'Cost':>10}")
        print(f"  {'─'*14} {'─'*6} {'─'*10} {'─'*5} "
              f"{'─'*28} {'─'*8} {'─'*6} {'─'*10}")

        for r in rows:
            if "confirmed" not in r:
                status = r.get("status", "?")
                print(f"  {r['sig_id']:<14} {r['direction']:<6} {r['horizon']:<10} "
                      f"{r['tf']:<5} {r.get('mode', '?'):<28} {status:<8}")
                continue

            icon = "✅" if r["confirmed"] else "❌"
            mode = r.get("mode", "?")[:28]

            if "score" in r:
                # SMC path
                score_str = f"{r['score']}%"
                sonnet_str = f" S:{r['sonnet']}" if r.get("sonnet") else ""
            else:
                # Legacy path
                score_str = f"{r.get('met', 0)}/{r.get('total', 0)}"
                sonnet_str = ""

            cost_str = f"${r['cost']:.6f}" if r.get("cost", 0) > 0 else "free"

            print(
                f"  {r['sig_id']:<14} {r['direction']:<6} {r['horizon']:<10} "
                f"{r['tf']:<5} {mode:<28} {icon:<8} {score_str:>6}{sonnet_str} {cost_str:>10}"
            )

    if total_cost > 0:
        print(f"\n  Total cost: ${total_cost:.6f}")
    else:
        print(f"\n  All numeric — $0")

    print(f"\n{'═' * 70}\n")

if __name__ == "__main__":
    main()