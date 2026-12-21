"""
src/confirm.py — Signal Confirmation Loop + Telegram Integration
─────────────────────────────────────────────────────────────────

Three confirmation paths:
  EW:     Pure price checks — no candle gate, no LLM ($0 per cycle)
  SMC:    Numeric model + Sonnet quality gate (~$0.004 per candle)
  Legacy: Haiku pattern evaluation (backward compat)

Standalone usage:
    python -m src.confirm BTCUSD --interval 120
    python -m src.confirm BTCUSD --once
    python -m src.confirm BTCUSD --test-telegram
"""

import argparse
import json
import os
import re
import time
from datetime import datetime, timezone, timedelta
from math import floor

import requests

from .config import (
    STORE_DIR, resolve_symbol,
    MODEL, PRICE_INPUT, PRICE_OUTPUT,
    HAIKU_MODEL, HAIKU_MAX_TOKENS, HAIKU_PRICE_INPUT, HAIKU_PRICE_OUTPUT,
    CONFIRM_CANDLE_COUNT, CONFIRM_TF_MAP, COST_LOG,
    SONNET_CONFIRM_MODEL, SONNET_CONFIRM_MAX_TOKENS,
    SONNET_CONFIRM_PRICE_INPUT, SONNET_CONFIRM_PRICE_OUTPUT,
)
from .data import fetch_ohlcv, resample, df_to_ohlcv_csv, get_current_price
from .engine.cli_client import cli_complete, strip_json_fences
from .smc_conditions import (
    evaluate_entry_model, check_stop_hit, check_target_hit,
    calculate_trailing_stop, SCORE_CONFIRMED, SCORE_DEVELOPING,
    evaluate_ew_entry, check_ew_invalidation, check_ew_alternate_caution,
)

CONFIRM_LOG   = STORE_DIR / "_confirm_log.jsonl"
CONFIRM_STATE = STORE_DIR / "_confirm_state.json"
OUTCOMES_LOG  = STORE_DIR / "_outcomes.jsonl"

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID", "")

# ═══════════════════════════════════════════════════════════════
# CANDLE TIMING
# ═══════════════════════════════════════════════════════════════

_TF_SECONDS = {
    "30m": 1800, "1H": 3600, "4H": 14400, "1D": 86400, "1W": 604800,
}

def last_closed_candle_time(tf: str, now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    secs = _TF_SECONDS.get(tf.upper(), 14400)

    if secs >= 86400:
        today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if secs == 86400:
            return today_midnight if now >= today_midnight + timedelta(seconds=1) else today_midnight - timedelta(days=1)
        else:
            days_since_mon = now.weekday()
            this_monday = (now - timedelta(days=days_since_mon)).replace(hour=0, minute=0, second=0, microsecond=0)
            return this_monday if now > this_monday else this_monday - timedelta(weeks=1)

    epoch = now.timestamp()
    candle_start = floor(epoch / secs) * secs
    return datetime.fromtimestamp(candle_start, tz=timezone.utc)

def next_candle_close_time(tf: str, now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    secs = _TF_SECONDS.get(tf.upper(), 14400)
    return last_closed_candle_time(tf, now) + timedelta(seconds=secs)

# ═══════════════════════════════════════════════════════════════
# MODEL TYPE DETECTION
# ═══════════════════════════════════════════════════════════════

def _detect_entry_model_type(signal: dict) -> str:
    """Determine which confirmation path to use: ew, smc, or legacy."""
    trigger = signal.get("entry_trigger", {})
    model = trigger.get("entry_model", "")

    if model.startswith("ew_"):
        return "ew"
    elif model.startswith("model_"):
        return "smc"
    elif model:
        levels = trigger.get("confirmation_levels", {})
        if "wave_invalidation_price" in levels:
            return "ew"
        elif "mss_level" in levels:
            return "smc"
    return "legacy"

# ═══════════════════════════════════════════════════════════════
# PER-SIGNAL STATE
# ═══════════════════════════════════════════════════════════════

def _load_confirm_state() -> dict:
    if CONFIRM_STATE.exists():
        try:
            return json.loads(CONFIRM_STATE.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {}

def _save_confirm_state(state: dict):
    STORE_DIR.mkdir(exist_ok=True)
    CONFIRM_STATE.write_text(json.dumps(state, indent=2))

def _default_signal_state() -> dict:
    return {
        "last_candle_checked": None,
        "consecutive_waits": 0,
        "total_sonnet_calls": 0,
        "total_numeric_checks": 0,
        "entered_zone_at": None,
        "approach_notified": False,
        "last_score": 0,
        "last_score_summary": "",
        "last_sonnet_result": None,
        "last_sonnet_at": None,
        "consecutive_suspect": 0,
        "entry_confirmed_at": None,
        "entry_price": None,
        "partial_exits": [],
        "trailing_stop": None,
        # EW-specific
        "ew_filled_entries": [],
        "alternate_caution_notified": False,
    }

def _get_signal_state(state: dict, signal_id: str) -> dict:
    if signal_id in state:
        base = _default_signal_state()
        base.update(state[signal_id])
        return base
    return _default_signal_state()

# ═══════════════════════════════════════════════════════════════
# TELEGRAM
# ═══════════════════════════════════════════════════════════════

class Telegram:
    def __init__(self, token: str = "", chat_id: str = ""):
        self.token = token or TELEGRAM_BOT_TOKEN
        self.chat_id = chat_id or TELEGRAM_CHAT_ID
        self.enabled = bool(self.token and self.chat_id)

    def send(self, text: str, parse_mode: str = "Markdown",
             disable_notification: bool = False) -> bool:
        if not self.enabled:
            print("  ⚠ Telegram not configured")
            print(f"  Would send:\n{text}\n")
            return False

        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_notification": disable_notification,
        }
        try:
            r = requests.post(url, json=payload, timeout=10)
            r.raise_for_status()
            print(f"  ✓ Telegram sent")
            return True
        except Exception as e:
            print(f"  ❌ Telegram failed: {e}")
            return False

    def send_analysis(self, output: dict) -> bool:
        tg = output.get("telegram_message", {})
        if not tg.get("send"):
            return False
        return self.send(
            tg.get("text", ""),
            parse_mode=tg.get("parse_mode", "Markdown"),
            disable_notification=tg.get("disable_notification", False),
        )

# ═══════════════════════════════════════════════════════════════
# PRE-FILTER (unchanged — free, runs every cycle)
# ═══════════════════════════════════════════════════════════════

class PreFilterResult:
    def __init__(self):
        self.in_entry_zone = False
        self.approaching_zone = False
        self.invalidated = False
        self.expired = False
        self.setup_dead = False
        self.should_check_candle = False
        self.reason = ""

def pre_filter(signal: dict, current_price: float, now: datetime) -> PreFilterResult:
    result = PreFilterResult()

    if signal.get("status", "ACTIVE") != "ACTIVE":
        result.reason = f"Signal status is {signal.get('status')}, skipping"
        return result

    entry_zone = signal.get("entry_zone", [])
    if not entry_zone:
        result.reason = "No entry zone defined"
        return result

    zone_low = min(entry_zone)
    zone_high = max(entry_zone)
    zone_range = zone_high - zone_low if zone_high != zone_low else zone_high * 0.015
    zone_buffer = zone_range * 0.015
    expanded_low = zone_low - zone_buffer
    expanded_high = zone_high + zone_buffer
    direction = signal.get("direction", "").upper()

    if expanded_low <= current_price <= expanded_high:
        result.in_entry_zone = True
    else:
        approach_buffer = zone_range * 0.5 if zone_range > 0 else zone_high * 0.02
        if direction == "LONG" and zone_low - approach_buffer <= current_price < expanded_low:
            result.approaching_zone = True
        elif direction == "SHORT" and expanded_high < current_price <= zone_high + approach_buffer:
            result.approaching_zone = True

    stop_loss = signal.get("stop_loss", signal.get("stop", 0))
    if stop_loss:
        if direction == "LONG" and current_price < stop_loss:
            result.invalidated = True
            result.reason = f"Price {current_price} below stop {stop_loss}"
            return result
        if direction == "SHORT" and current_price > stop_loss:
            result.invalidated = True
            result.reason = f"Price {current_price} above stop {stop_loss}"
            return result

    trigger = signal.get("entry_trigger", {})
    inv_before = trigger.get("invalidation_before_entry", {})
    if isinstance(inv_before, dict) and inv_before.get("price"):
        inv_level = float(inv_before["price"])
        condition = inv_before.get("condition", "")
        if condition in ("close_above", "above") and current_price > inv_level:
            result.setup_dead = True
            result.reason = f"Setup dead: price > {inv_level}"
            return result
        if condition in ("close_below", "below") and current_price < inv_level:
            result.setup_dead = True
            result.reason = f"Setup dead: price < {inv_level}"
            return result

    validity = signal.get("validity", "")
    created_at = signal.get("created_at", "")
    if validity and created_at:
        hours_match = re.match(r"(\d+)([hd])", validity)
        if hours_match:
            val = int(hours_match.group(1))
            unit = hours_match.group(2)
            total_hours = val if unit == "h" else val * 24
            try:
                created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                if (now - created).total_seconds() > total_hours * 3600:
                    result.expired = True
                    result.reason = f"Signal expired ({validity})"
                    return result
            except (ValueError, TypeError):
                pass

    if result.in_entry_zone:
        result.should_check_candle = True
        result.reason = f"Price {current_price} in entry zone [{zone_low}-{zone_high}]"
    elif result.approaching_zone:
        result.reason = f"Price {current_price} approaching zone [{zone_low}-{zone_high}]"
    else:
        result.reason = f"Price {current_price} outside zone [{zone_low}-{zone_high}]"

    return result

# ═══════════════════════════════════════════════════════════════
# SONNET QUALITY GATE (SMC path only)
# ═══════════════════════════════════════════════════════════════

SONNET_CONFIRM_SYSTEM = """You are a final quality gate for trade entry.

Numeric SMC conditions have ALREADY passed:
- Market structure shift: confirmed
- Entry model score: >= 80%

Your ONLY job: does the recent price action look like a genuine
structural shift, or is it a choppy fake-out?

Look at the last 20 candles on the confirmation timeframe.

Respond in JSON only:
{
  "quality": "clean" | "choppy" | "suspect",
  "enter": true | false,
  "note": "max 20 words"
}

Definitions:
- "clean": impulsive candles in the new direction, clear displacement,
  minimal wick overlap between consecutive bars, structure break is decisive
- "choppy": overlapping bars, long wicks on both sides, no clear commitment,
  structure break was marginal with immediate pullback
- "suspect": the MSS level was barely cleared, low volume, or price is
  stalling right at the break level without follow-through

Rules:
- Return "enter": true ONLY for "clean". Be strict.
- Evaluate ONLY what has printed. No speculation about future candles.
- If structure shift looks real but follow-through is weak, that's "suspect".
"""

def _resolve_confirm_tf(signal: dict) -> str:
    trigger = signal.get("entry_trigger", {})
    tf = trigger.get("confirmation_timeframe", "").upper().strip()
    if tf in CONFIRM_TF_MAP:
        return tf
    horizon = signal.get("trade_horizon", "swing")
    if horizon == "intraday":
        return "1H"
    return "4H"

def _fetch_confirm_df(ticker: str, confirm_tf: str):
    period, interval = CONFIRM_TF_MAP[confirm_tf]
    df = fetch_ohlcv(ticker, period, interval)
    if confirm_tf == "4H" and interval == "1h":
        df = resample(df, "4h")
    return df

def sonnet_quality_gate(
    df_confirm, signal: dict, model_result: dict,
) -> tuple[dict, float]:
    candle_csv = df_to_ohlcv_csv(df_confirm, 20)

    user_payload = json.dumps({
        "direction": signal.get("direction"),
        "trade_horizon": signal.get("trade_horizon", "swing"),
        "entry_model": model_result["model"],
        "confirmation_tf": _resolve_confirm_tf(signal),
        "conditions_passed": {
            k: {"met": v["met"], "note": v.get("note", "")}
            for k, v in model_result["results"].items()
        },
        "mss_bars_confirmed": model_result["results"].get("mss", {}).get("bars_confirmed", 0),
        "candles": candle_csv,
    })

    raw = ""
    try:
        raw, usage, _session_id = cli_complete(
            user_payload, SONNET_CONFIRM_SYSTEM, model=SONNET_CONFIRM_MODEL,
            price_input=SONNET_CONFIRM_PRICE_INPUT, price_output=SONNET_CONFIRM_PRICE_OUTPUT,
        )
        raw = strip_json_fences(raw)

        in_tok, out_tok, cost = usage["input_tokens"], usage["output_tokens"], usage["cost"]
        print(f"  ✓ Sonnet gate: {in_tok:,} in / {out_tok:,} out | ${cost:.4f}")
        _log_confirm_cost(in_tok, out_tok, cost, "sonnet_quality_gate")

        return json.loads(raw), cost

    except json.JSONDecodeError:
        print(f"  ⚠ Sonnet non-JSON: {raw[:200]}")
        return {"quality": "suspect", "enter": False, "note": "Parse error"}, 0.0
    except Exception as e:
        print(f"  ❌ Sonnet gate failed: {e}")
        return {"quality": "suspect", "enter": False, "note": f"CLI error: {e}"}, 0.0

def _log_confirm_cost(in_tok: int, out_tok: int, cost: float, call_type: str):
    STORE_DIR.mkdir(exist_ok=True)
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": SONNET_CONFIRM_MODEL,
        "type": call_type,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cost_usd": round(cost, 6),
    }
    with open(COST_LOG, "a") as f:
        f.write(json.dumps(entry) + "\n")

def _log_outcome(signal: dict, outcome: str, exit_price: float = 0,
                  r_multiple: float = 0, details: dict | None = None):
    STORE_DIR.mkdir(exist_ok=True)
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "signal_id": signal.get("signal_id", "?"),
        "direction": signal.get("direction"),
        "trade_horizon": signal.get("trade_horizon"),
        "entry_zone": signal.get("entry_zone"),
        "stop_loss": signal.get("stop_loss", signal.get("stop")),
        "outcome": outcome,
        "exit_price": exit_price,
        "r_multiple": round(r_multiple, 2),
        **(details or {}),
    }
    with open(OUTCOMES_LOG, "a") as f:
        f.write(json.dumps(entry) + "\n")

# ═══════════════════════════════════════════════════════════════
# LEGACY HAIKU FALLBACK
# ═══════════════════════════════════════════════════════════════

HAIKU_SYSTEM = """You evaluate candle pattern conditions against OHLCV data.

You receive one or more conditions and recent OHLCV candles.
For each condition, determine if the pattern/criteria is met.

Respond in JSON only:
{
  "confirmed": true/false,
  "recommendation": "ENTER_NOW | WAIT | SETUP_DEAD",
  "confidence": 0-100,
  "note": "max 20 words"
}

Rules:
- Evaluate ONLY what has printed. No speculation about future candles.
- Be strict: partial formations = false.
"""

def _legacy_haiku_check(signal: dict, ticker: str) -> tuple[dict, float]:
    confirm_tf = _resolve_confirm_tf(signal)
    df = _fetch_confirm_df(ticker, confirm_tf)
    candle_csv = df_to_ohlcv_csv(df, CONFIRM_CANDLE_COUNT)

    trigger = signal.get("entry_trigger", {})

    user_msg = json.dumps({
        "signal_direction": signal.get("direction"),
        "entry_zone": signal.get("entry_zone"),
        "entry_trigger": trigger,
        "confirmation_timeframe": confirm_tf,
        "recent_candles": candle_csv,
    }, indent=2)

    try:
        raw, usage, _session_id = cli_complete(
            user_msg, HAIKU_SYSTEM, model=HAIKU_MODEL,
            price_input=HAIKU_PRICE_INPUT, price_output=HAIKU_PRICE_OUTPUT,
        )
        raw = strip_json_fences(raw)

        in_tok, out_tok, cost = usage["input_tokens"], usage["output_tokens"], usage["cost"]
        print(f"  ✓ Haiku (legacy): {in_tok:,} in / {out_tok:,} out | ${cost:.4f}")
        _log_confirm_cost(in_tok, out_tok, cost, "haiku_legacy")

        return json.loads(raw.strip()), cost
    except Exception as e:
        print(f"  ❌ Haiku legacy failed: {e}")
        return {"confirmed": False, "recommendation": "WAIT", "note": str(e)}, 0.0

# ═══════════════════════════════════════════════════════════════
# CONFIRMATION ENGINE
# ═══════════════════════════════════════════════════════════════

class ConfirmationEngine:
    def __init__(self, symbol: str, telegram: Telegram | None = None):
        self.asset_info = resolve_symbol(symbol)
        self.symbol = self.asset_info["symbol"]
        self.telegram = telegram or Telegram()
        self.store_path = STORE_DIR / f"{self.symbol}.json"

    def load_signals(self) -> list[dict]:
        if not self.store_path.exists():
            return []
        data = json.loads(self.store_path.read_text())
        return [s for s in data.get("active_signals", []) if s.get("status") == "ACTIVE"]

    def update_signal_status(self, signal_id: str, new_status: str, note: str = ""):
        if not self.store_path.exists():
            return
        data = json.loads(self.store_path.read_text())
        for sig in data.get("active_signals", []):
            if sig.get("signal_id") == signal_id:
                sig["status"] = new_status
                if note:
                    sig["confirm_note"] = note
                sig["status_updated_at"] = datetime.now(timezone.utc).isoformat()
                break
        self.store_path.write_text(json.dumps(data, indent=2))

    def run_cycle(self) -> list[dict]:
        signals = self.load_signals()
        if not signals:
            print(f"  No active signals for {self.symbol}")
            return []

        now = datetime.now(timezone.utc)
        price = get_current_price(self.asset_info["ticker"])
        state = _load_confirm_state()
        print(f"\n🔍 {self.symbol} @ ${price:,.2f}  |  {len(signals)} signal(s)  |  {now.strftime('%H:%M UTC')}")

        results = []

        for sig in signals:
            sig_id = sig.get("signal_id", "?")
            sig_short = sig_id[:8]
            direction = sig.get("direction", "?")
            entry = sig.get("entry_zone", [])
            model_type = _detect_entry_model_type(sig)

            print(f"\n  ── {sig_short} {direction} @ {entry}"
                  f" [{model_type.upper()}] ──")

            ss = _get_signal_state(state, sig_id)

            # ── Outcome tracking for already-confirmed entries ──
            if ss.get("entry_confirmed_at"):
                result_out = self._check_outcome(sig, ss, price, now)
                if result_out:
                    state[sig_id] = ss
                    results.append(result_out)
                    continue

            # ── Pre-filter ──
            pf = pre_filter(sig, price, now)
            print(f"  Pre-filter: {pf.reason}")

            result = {
                "signal_id": sig_id, "direction": direction,
                "price": price, "pre_filter": pf.reason,
                "timestamp": now.isoformat(),
            }

            # Terminal states
            if pf.invalidated:
                result["action"] = "INVALIDATED"
                self.update_signal_status(sig_id, "INVALIDATED", pf.reason)
                self._notify_invalidation(sig, price, pf.reason)
                self._clear_signal_state(state, sig_id)
                results.append(result)
                continue

            if pf.expired:
                result["action"] = "EXPIRED"
                self.update_signal_status(sig_id, "EXPIRED", pf.reason)
                self._notify_expiry(sig, price, pf.reason)
                self._clear_signal_state(state, sig_id)
                results.append(result)
                continue

            if pf.setup_dead:
                result["action"] = "SETUP_DEAD"
                self.update_signal_status(sig_id, "INVALIDATED", pf.reason)
                self._notify_invalidation(sig, price, pf.reason)
                self._clear_signal_state(state, sig_id)
                results.append(result)
                continue

            # Approaching
            if pf.approaching_zone and not ss.get("approach_notified"):
                self._notify_approaching(sig, price)
                ss["approach_notified"] = True
                state[sig_id] = ss
                result["action"] = "APPROACHING"
                results.append(result)
                continue

            # ── In zone → route to correct confirmation path ──
            if pf.should_check_candle:
                if not ss.get("entered_zone_at"):
                    ss["entered_zone_at"] = now.isoformat()
                    self._notify_zone_entered(sig, price)

                if model_type == "ew":
                    # ── EW: no candle gate — runs every cycle ──
                    action = self._run_ew_confirmation(sig, ss, price, now, result)

                elif model_type == "smc":
                    # ── SMC: candle-gated ──
                    confirm_tf = _resolve_confirm_tf(sig)
                    last_candle = last_closed_candle_time(confirm_tf, now)
                    last_candle_iso = last_candle.isoformat()

                    if ss.get("last_candle_checked") == last_candle_iso:
                        next_close = next_candle_close_time(confirm_tf, now)
                        mins_left = max(0, (next_close - now).total_seconds() / 60)
                        print(f"  ⏸ Same {confirm_tf} candle — next in {mins_left:.0f}m"
                              f" (score: {ss.get('last_score', 0):.0%})")
                        result["action"] = "WAITING_NEW_CANDLE"
                        result["last_score"] = ss.get("last_score", 0)
                        results.append(result)
                        continue

                    ss["last_candle_checked"] = last_candle_iso
                    action = self._run_smc_confirmation(sig, ss, price, now, result)

                else:
                    # ── Legacy: candle-gated Haiku ──
                    confirm_tf = _resolve_confirm_tf(sig)
                    last_candle = last_closed_candle_time(confirm_tf, now)
                    last_candle_iso = last_candle.isoformat()

                    if ss.get("last_candle_checked") == last_candle_iso:
                        next_close = next_candle_close_time(confirm_tf, now)
                        mins_left = max(0, (next_close - now).total_seconds() / 60)
                        print(f"  ⏸ Same {confirm_tf} candle — next in {mins_left:.0f}m")
                        result["action"] = "WAITING_NEW_CANDLE"
                        results.append(result)
                        continue

                    ss["last_candle_checked"] = last_candle_iso
                    action = self._run_legacy_confirmation(sig, ss, price, now, result)

                state[sig_id] = ss
                result["action"] = action
            else:
                result["action"] = "OUT_OF_ZONE"
                if ss.get("entered_zone_at"):
                    ss["entered_zone_at"] = None
                    ss["approach_notified"] = False
                    ss["consecutive_waits"] = 0
                    ss["consecutive_suspect"] = 0
                    state[sig_id] = ss

            results.append(result)

        _save_confirm_state(state)
        self._log_cycle(results)
        return results

    # ─────────────────────────────────────────────────────────
    # EW CONFIRMATION (new — $0 per cycle)
    # ─────────────────────────────────────────────────────────

    def _run_ew_confirmation(self, sig, ss, price, now, result) -> str:
        trigger = sig.get("entry_trigger", {})
        model_name = trigger.get("entry_model", "ew_count_fib_retrace")
        levels = trigger.get("confirmation_levels", {})
        direction = sig.get("direction", "LONG")
        sig_id = sig.get("signal_id", "?")

        inv_price = levels.get("wave_invalidation_price")
        wave_label = levels.get("active_wave_label", "?")
        wave_rule = levels.get("wave_invalidation_rule", "?")

        print(f"  📐 EW {model_name} | {wave_label}")

        # 1. Invalidation check
        if inv_price is not None:
            inv_check = check_ew_invalidation(price, float(inv_price), direction)
            if inv_check["invalidated"]:
                print(f"  ❌ INVALIDATED — {wave_rule}")
                print(f"     Price {price:.2f} breached {inv_price} "
                      f"({inv_check['distance_pts']}pts past)")

                self.update_signal_status(
                    sig_id, "INVALIDATED",
                    f"EW invalidation: {wave_rule} — price {price:.2f} breached {inv_price}"
                )
                self._notify_invalidation(
                    sig, price,
                    f"Wave count invalidated: {wave_rule}. Price breached {inv_price}."
                )
                self._clear_signal_state(state=_load_confirm_state(), signal_id=sig_id)

                result["action"] = "INVALIDATED"
                result["ew_rule"] = wave_rule
                return "INVALIDATED"

            dist = inv_check["distance_pts"]
            print(f"  ✓ Invalidation intact — {dist:.0f}pts away from {inv_price}")

        # 2. Alternate count caution
        alt_price = levels.get("alternate_count_caution_price")
        if alt_price is not None and inv_price is not None:
            alt_check = check_ew_alternate_caution(
                price, float(alt_price), float(inv_price), direction
            )
            if alt_check["caution"]:
                severity = alt_check["severity"]
                alt_desc = levels.get("alternate_count_description", "alternate count")
                print(f"  ⚠ Alternate count caution ({severity}): "
                      f"price nearing {alt_price} — {alt_desc}")

                if not ss.get("alternate_caution_notified") and severity in ("medium", "high"):
                    ss["alternate_caution_notified"] = True
                    self.telegram.send(
                        f"⚠️ *EW CAUTION* — {self.symbol}\n"
                        f"Price ${price:,.0f} approaching alternate count level "
                        f"${float(alt_price):,.0f}\n"
                        f"Alternate: _{alt_desc}_\n"
                        f"Consider reducing size.",
                        disable_notification=severity != "high",
                    )
                result["alternate_caution"] = severity

        # 3. Evaluate entry
        ew_result = evaluate_ew_entry(model_name, direction, levels, price)

        ss["total_numeric_checks"] = ss.get("total_numeric_checks", 0) + 1
        ss["last_score"] = ew_result.get("total_fill_pct", 0)
        ss["last_score_summary"] = ew_result.get("summary", "")

        result["ew_result"] = {
            "filled": len(ew_result.get("filled_entries", [])),
            "pending": len(ew_result.get("pending_entries", [])),
            "fill_pct": ew_result.get("total_fill_pct", 0),
            "summary": ew_result.get("summary", ""),
        }

        for entry in ew_result.get("filled_entries", []):
            print(f"  ✅ Entry filled: {entry['price']:.2f} "
                  f"(fib {entry['fib_ratio']}, {entry['size_pct']:.0%} size)")
        for entry in ew_result.get("pending_entries", []):
            print(f"  ⏳ Entry pending: {entry['price']:.2f} "
                  f"(fib {entry['fib_ratio']}, {entry['size_pct']:.0%} size)")
        print(f"  📊 {ew_result['summary']}")

        if ew_result["confirmed"]:
            filled = ew_result["filled_entries"]
            fill_pct = ew_result["total_fill_pct"]

            already_filled = set(
                e.get("price", 0) for e in ss.get("ew_filled_entries", [])
            )
            new_fills = [e for e in filled if e["price"] not in already_filled]

            if new_fills:
                ss.setdefault("ew_filled_entries", []).extend(new_fills)

                if not ss.get("entry_confirmed_at"):
                    ss["entry_confirmed_at"] = now.isoformat()
                    ss["entry_price"] = new_fills[0]["price"]

                    self.update_signal_status(
                        sig_id, "TRIGGERED",
                        f"EW {model_name}: {len(filled)} of "
                        f"{len(filled) + len(ew_result.get('pending_entries', []))} "
                        f"entries filled ({fill_pct:.0%} size) | {wave_label}"
                    )
                    self._notify_ew_entry(sig, price, ew_result)
                    return "CONFIRMED"
                else:
                    for nf in new_fills:
                        print(f"  🎯 Additional fill: {nf['price']:.2f}")
                    self._notify_ew_additional_fill(sig, price, new_fills)
                    return "ADDITIONAL_FILL"
            else:
                return "HOLDING"
        else:
            ss["consecutive_waits"] = ss.get("consecutive_waits", 0) + 1
            pending = ew_result.get("pending_entries", [])
            if pending:
                nearest = pending[0]
                dist = abs(price - nearest["price"])
                print(f"  ⏳ Nearest entry: {nearest['price']:.2f} "
                      f"({dist:.0f}pts away, fib {nearest['fib_ratio']})")
            return "WAITING_ENTRY_LEVEL"

    # ─────────────────────────────────────────────────────────
    # SMC CONFIRMATION (unchanged)
    # ─────────────────────────────────────────────────────────

    def _run_smc_confirmation(self, sig, ss, price, now, result) -> str:
        trigger = sig.get("entry_trigger", {})
        model_name = trigger.get("entry_model", "model_1_poi_mss_fvg")
        levels = trigger.get("confirmation_levels", {})
        direction = sig.get("direction", "LONG")
        confirm_tf = _resolve_confirm_tf(sig)

        print(f"  📊 {confirm_tf} candle — running {model_name}...")

        try:
            df = _fetch_confirm_df(self.asset_info["ticker"], confirm_tf)
        except Exception as e:
            print(f"  ❌ Candle fetch failed: {e}")
            return "ERR_DATA"

        model_result = evaluate_entry_model(model_name, direction, levels, df)
        ss["total_numeric_checks"] = ss.get("total_numeric_checks", 0) + 1
        ss["last_score"] = model_result["score"]
        ss["last_score_summary"] = model_result["summary"]

        result["smc_score"] = model_result["score_pct"]
        result["smc_summary"] = model_result["summary"]

        for name, cond in model_result["results"].items():
            icon = "✅" if cond.get("met") else "❌"
            w = cond.get("weight", 0)
            print(f"    {icon} {name} (w={w:.2f}): {cond.get('note', '')}")

        print(f"  Score: {model_result['score_pct']}% | MSS: {'✅' if model_result['mss_met'] else '❌'}"
              f" | Status: {model_result['summary'].split(' |')[0]}")

        if not model_result["developing"]:
            ss["consecutive_waits"] = ss.get("consecutive_waits", 0) + 1
            print(f"  ⏳ Not ready ({model_result['score_pct']}% < {int(SCORE_DEVELOPING*100)}%)")
            return "WAITING_CONDITIONS"

        if not model_result["confirmed"]:
            ss["consecutive_waits"] = ss.get("consecutive_waits", 0) + 1
            met = [k for k, v in model_result["results"].items() if v.get("met")]
            pending = [k for k, v in model_result["results"].items() if not v.get("met")]
            print(f"  🔄 Developing: met=[{', '.join(met)}], pending=[{', '.join(pending)}]")
            if ss["consecutive_waits"] == 1:
                self._notify_developing(sig, price, model_result)
            return "DEVELOPING"

        print(f"  🎯 Score {model_result['score_pct']}% + MSS met → Sonnet quality gate...")
        sonnet_result, cost = sonnet_quality_gate(df, sig, model_result)

        ss["total_sonnet_calls"] = ss.get("total_sonnet_calls", 0) + 1
        ss["last_sonnet_result"] = sonnet_result.get("quality", "unknown")
        ss["last_sonnet_at"] = now.isoformat()
        result["sonnet_result"] = sonnet_result

        quality = sonnet_result.get("quality", "suspect")
        enter = sonnet_result.get("enter", False)
        note = sonnet_result.get("note", "")

        print(f"  🤖 Sonnet: quality={quality}, enter={enter}")
        if note:
            print(f"     {note}")

        if quality == "clean" and enter:
            ss["consecutive_waits"] = 0
            ss["consecutive_suspect"] = 0
            ss["entry_confirmed_at"] = now.isoformat()
            ss["entry_price"] = price
            ss["trailing_stop"] = calculate_trailing_stop(df)

            self.update_signal_status(
                sig.get("signal_id", ""), "TRIGGERED",
                f"SMC {model_name} confirmed (score {model_result['score_pct']}%, Sonnet: clean)",
            )
            self._notify_confirmation_smc(sig, price, model_result, sonnet_result)
            return "CONFIRMED"

        elif quality == "suspect":
            ss["consecutive_suspect"] = ss.get("consecutive_suspect", 0) + 1
            ss["consecutive_waits"] = ss.get("consecutive_waits", 0) + 1

            if ss["consecutive_suspect"] >= 3:
                print(f"  💀 3 consecutive 'suspect' — marking setup dead")
                self.update_signal_status(
                    sig.get("signal_id", ""), "INVALIDATED",
                    "Sonnet quality gate: 3× suspect — structure unconvincing",
                )
                self._notify_invalidation(sig, price, "3× suspect quality — structure unconvincing")
                return "SETUP_DEAD"

            print(f"  ⚠ Suspect ({ss['consecutive_suspect']}/3)")
            return "WAITING_SUSPECT"

        else:
            ss["consecutive_waits"] = ss.get("consecutive_waits", 0) + 1
            ss["consecutive_suspect"] = 0
            print(f"  ⏳ Choppy — waiting for cleaner structure")
            return "WAITING_CHOPPY"

    # ─────────────────────────────────────────────────────────
    # LEGACY CONFIRMATION (unchanged)
    # ─────────────────────────────────────────────────────────

    def _run_legacy_confirmation(self, sig, ss, price, now, result) -> str:
        confirm_tf = _resolve_confirm_tf(sig)
        print(f"  📊 {confirm_tf} candle — legacy Haiku check...")

        consec = ss.get("consecutive_waits", 0)
        if consec >= 3 and consec % 2 == 0:
            print(f"  ⏸ Backoff ({consec} waits) — skipping")
            return "BACKOFF_SKIP"

        haiku_result, cost = _legacy_haiku_check(sig, self.asset_info["ticker"])
        ss["total_sonnet_calls"] = ss.get("total_sonnet_calls", 0) + 1
        ss["last_sonnet_result"] = haiku_result.get("recommendation", "WAIT")
        result["haiku_result"] = haiku_result

        rec = haiku_result.get("recommendation", "WAIT")

        if rec == "ENTER_NOW" and haiku_result.get("confirmed"):
            ss["consecutive_waits"] = 0
            ss["entry_confirmed_at"] = now.isoformat()
            ss["entry_price"] = price
            self.update_signal_status(sig.get("signal_id", ""), "TRIGGERED",
                                       haiku_result.get("note", ""))
            self._notify_confirmation_legacy(sig, price, haiku_result)
            return "CONFIRMED"

        elif rec == "SETUP_DEAD":
            self.update_signal_status(sig.get("signal_id", ""), "INVALIDATED",
                                       haiku_result.get("note", ""))
            self._notify_invalidation(sig, price, haiku_result.get("note", ""))
            return "SETUP_DEAD"

        else:
            ss["consecutive_waits"] = consec + 1
            return "WAITING"

    # ─────────────────────────────────────────────────────────
    # OUTCOME TRACKING (unchanged)
    # ─────────────────────────────────────────────────────────

    def _check_outcome(self, sig, ss, price, now) -> dict | None:
        direction = sig.get("direction", "LONG")
        stop = sig.get("stop_loss", sig.get("stop", 0))
        targets = sig.get("targets", [])
        entry_price = ss.get("entry_price", 0)
        sig_id = sig.get("signal_id", "?")

        confirm_tf = _resolve_confirm_tf(sig)
        try:
            df = _fetch_confirm_df(self.asset_info["ticker"], confirm_tf)
        except Exception:
            return None

        stop_result = check_stop_hit(df, stop, direction)
        if stop_result["hit"]:
            print(f"  🛑 STOP HIT @ {stop} for {sig_id[:8]}")
            self.update_signal_status(sig_id, "STOPPED_OUT", f"Stop hit at {stop}")

            risk = abs(entry_price - stop) if entry_price else 1
            r_mult = -(abs(price - entry_price) / risk) if risk > 0 else -1

            _log_outcome(sig, "STOPPED_OUT", exit_price=price, r_multiple=r_mult)
            self._notify_stop_hit(sig, price)
            self._clear_signal_state_keep_outcome(ss)

            return {
                "signal_id": sig_id, "action": "STOPPED_OUT",
                "price": price, "timestamp": now.isoformat(),
            }

        target_result = check_target_hit(df, targets, direction)
        if target_result["targets_hit"]:
            highest = target_result["highest_hit"]
            idx = highest["index"]
            t_price = highest["price"]
            already_hit = [p.get("index") for p in ss.get("partial_exits", [])]

            if idx not in already_hit:
                print(f"  🎯 TARGET {idx+1} HIT @ {t_price} for {sig_id[:8]}")
                ss.setdefault("partial_exits", []).append({
                    "index": idx, "price": t_price, "at": now.isoformat(),
                })

                risk = abs(entry_price - stop) if entry_price and stop else 1
                r_mult = abs(t_price - entry_price) / risk if risk > 0 else 0

                _log_outcome(sig, f"TARGET_{idx+1}", exit_price=t_price, r_multiple=r_mult)
                self._notify_target_hit(sig, price, idx + 1, t_price)

                if len(ss.get("partial_exits", [])) >= len(targets):
                    self.update_signal_status(sig_id, "COMPLETED", "All targets reached")
                    self._clear_signal_state_keep_outcome(ss)
                    return {
                        "signal_id": sig_id, "action": "COMPLETED",
                        "price": price, "timestamp": now.isoformat(),
                    }

        return None

    # ─────────────────────────────────────────────────────────
    # TELEGRAM NOTIFICATIONS
    # ─────────────────────────────────────────────────────────

    def _notify_ew_entry(self, signal, price, ew_result):
        d = signal.get("direction", "?")
        icon = "🟢" if d == "LONG" else "🔴"
        stop = signal.get("stop_loss", signal.get("stop", "—"))
        targets = signal.get("targets", [])
        levels = signal.get("entry_trigger", {}).get("confirmation_levels", {})

        wave_label = levels.get("active_wave_label", "?")
        wave_rule = levels.get("wave_invalidation_rule", "?")
        inv_price = levels.get("wave_invalidation_price", "?")

        filled = ew_result.get("filled_entries", [])
        pending = ew_result.get("pending_entries", [])
        fill_pct = ew_result.get("total_fill_pct", 0)

        filled_str = "\n".join(
            f"  ✅ ${e['price']:,.0f} ({e['fib_ratio']}, {e['size_pct']:.0%})"
            for e in filled
        )
        pending_str = "\n".join(
            f"  ⏳ ${e['price']:,.0f} ({e['fib_ratio']}, {e['size_pct']:.0%})"
            for e in pending
        ) if pending else "  (all filled)"

        targets_str = " / ".join(f"${_tp(t):,.0f}" for t in targets[:4]) if targets else "—"
        stop_str = f"${stop:,.0f}" if isinstance(stop, (int, float)) else str(stop)

        msg = (
            f"🚨 *EW ENTRY* {icon}\n"
            f"*{self.symbol}* @ ${price:,.0f}\n\n"
            f"Wave: `{wave_label}`\n"
            f"Direction: *{d}*\n"
            f"Stop: {stop_str} ({wave_rule})\n"
            f"Targets: {targets_str}\n\n"
            f"*Entries ({fill_pct:.0%} filled):*\n"
            f"{filled_str}\n"
            f"*Pending:*\n"
            f"{pending_str}\n\n"
            f"_Invalidation: {inv_price} — count is wrong above this_"
        )
        self.telegram.send(msg)

    def _notify_ew_additional_fill(self, signal, price, new_fills):
        d = signal.get("direction", "?")
        icon = "🟢" if d == "LONG" else "🔴"
        fills_str = ", ".join(f"${e['price']:,.0f}" for e in new_fills)
        msg = (
            f"🎯 *ADDITIONAL FILL* {icon}\n"
            f"*{self.symbol}* @ ${price:,.0f}\n"
            f"New entries: {fills_str}"
        )
        self.telegram.send(msg, disable_notification=True)

    def _notify_confirmation_smc(self, signal, price, model_result, sonnet_result):
        d = signal.get("direction", "?")
        icon = "🟢" if d == "LONG" else "🔴"
        entry = signal.get("entry_zone", [])
        stop = signal.get("stop_loss", signal.get("stop", "—"))
        targets = signal.get("targets", [])
        model = model_result.get("model", "?")
        score = model_result.get("score_pct", 0)

        entry_str = f"${entry[0]:,.0f}" if entry else "—"
        targets_str = " / ".join(f"${_tp(t):,.0f}" for t in targets[:3]) if targets else "—"
        stop_str = f"${stop:,.0f}" if isinstance(stop, (int, float)) else str(stop)
        met_list = [k for k, v in model_result.get("results", {}).items() if v.get("met")]

        msg = (
            f"🚨 *ENTRY CONFIRMED* {icon}\n"
            f"*{self.symbol}* @ ${price:,.0f}\n\n"
            f"Direction: *{d}*\n"
            f"Entry: {entry_str}  |  Stop: {stop_str}\n"
            f"Targets: {targets_str}\n\n"
            f"Model: `{model}` ({score}%)\n"
            f"Conditions: {', '.join(met_list)}\n"
            f"Quality: {sonnet_result.get('quality', '?')}\n"
            f"💡 _{sonnet_result.get('note', '')}_"
        )
        self.telegram.send(msg)

    def _notify_confirmation_legacy(self, signal, price, haiku_result):
        d = signal.get("direction", "?")
        icon = "🟢" if d == "LONG" else "🔴"
        entry = signal.get("entry_zone", [])
        stop = signal.get("stop_loss", signal.get("stop", "—"))
        targets = signal.get("targets", [])

        entry_str = f"${entry[0]:,.0f}" if entry else "—"
        targets_str = " / ".join(f"${_tp(t):,.0f}" for t in targets[:3]) if targets else "—"
        stop_str = f"${stop:,.0f}" if isinstance(stop, (int, float)) else str(stop)

        msg = (
            f"🚨 *ENTRY CONFIRMED* {icon}\n"
            f"*{self.symbol}* @ ${price:,.0f}\n\n"
            f"Direction: *{d}*\n"
            f"Entry: {entry_str}  |  Stop: {stop_str}\n"
            f"Targets: {targets_str}\n"
            f"(legacy Haiku confirmation)\n"
            f"💡 _{haiku_result.get('note', '')}_"
        )
        self.telegram.send(msg)

    def _notify_invalidation(self, signal, price, reason):
        d = signal.get("direction", "?")
        entry = signal.get("entry_zone", [])
        entry_str = f"${entry[0]:,.0f}" if entry else "—"
        msg = (
            f"❌ *SIGNAL INVALIDATED*\n"
            f"*{self.symbol}* @ ${price:,.0f}\n"
            f"{d} entry {entry_str} — cancelled\n"
            f"Reason: {reason[:150]}"
        )
        self.telegram.send(msg)

    def _notify_expiry(self, signal, price, reason):
        d = signal.get("direction", "?")
        msg = (
            f"⏰ *SIGNAL EXPIRED*\n"
            f"*{self.symbol}* {d} @ ${price:,.0f}\n{reason}"
        )
        self.telegram.send(msg, disable_notification=True)

    def _notify_zone_entered(self, signal, price):
        d = signal.get("direction", "?")
        icon = "🟢" if d == "LONG" else "🔴"
        entry = signal.get("entry_zone", [])
        entry_str = (f"${entry[0]:,.0f}-${entry[-1]:,.0f}" if len(entry) > 1
                     else f"${entry[0]:,.0f}" if entry else "—")
        confirm_tf = _resolve_confirm_tf(signal)
        model = signal.get("entry_trigger", {}).get("entry_model", "legacy")
        model_type = _detect_entry_model_type(signal)

        if model_type == "ew":
            monitor_msg = "Monitoring price levels (no candle gate)..."
        else:
            monitor_msg = f"Monitoring {confirm_tf} candles..."

        msg = (
            f"🎯 *PRICE IN ENTRY ZONE* {icon}\n"
            f"*{self.symbol}* @ ${price:,.0f}\n\n"
            f"{d} zone: {entry_str}\n"
            f"Model: `{model}`\n"
            f"{monitor_msg}\n"
            f"_Will notify when confirmed._"
        )
        self.telegram.send(msg)

    def _notify_approaching(self, signal, price):
        d = signal.get("direction", "?")
        entry = signal.get("entry_zone", [])
        entry_str = (f"${entry[0]:,.0f}-${entry[-1]:,.0f}" if len(entry) > 1
                     else f"${entry[0]:,.0f}" if entry else "—")
        msg = (
            f"👀 *APPROACHING ZONE*\n"
            f"*{self.symbol}* @ ${price:,.0f}\n"
            f"{d} zone: {entry_str}"
        )
        self.telegram.send(msg, disable_notification=True)

    def _notify_developing(self, signal, price, model_result):
        d = signal.get("direction", "?")
        confirm_tf = _resolve_confirm_tf(signal)
        met = [k for k, v in model_result.get("results", {}).items() if v.get("met")]
        pending = [k for k, v in model_result.get("results", {}).items() if not v.get("met")]
        msg = (
            f"🔄 *DEVELOPING*\n"
            f"*{self.symbol}* {d} @ ${price:,.0f}\n\n"
            f"Score: {model_result.get('score_pct', 0)}%\n"
            f"Met: {', '.join(met)}\n"
            f"Pending: {', '.join(pending)}\n"
            f"Watching {confirm_tf}..."
        )
        self.telegram.send(msg, disable_notification=True)

    def _notify_stop_hit(self, signal, price):
        d = signal.get("direction", "?")
        stop = signal.get("stop_loss", signal.get("stop", "?"))
        msg = (
            f"🛑 *STOP HIT*\n"
            f"*{self.symbol}* {d} @ ${price:,.0f}\n"
            f"Stop: ${stop:,.0f}"
        )
        self.telegram.send(msg)

    def _notify_target_hit(self, signal, price, target_num, target_price):
        d = signal.get("direction", "?")
        msg = (
            f"🎯 *TARGET {target_num} HIT*\n"
            f"*{self.symbol}* {d} @ ${price:,.0f}\n"
            f"Target: ${target_price:,.0f}"
        )
        self.telegram.send(msg)

    def _clear_signal_state(self, state, signal_id):
        state.pop(signal_id, None)

    def _clear_signal_state_keep_outcome(self, ss):
        ss["last_candle_checked"] = None
        ss["consecutive_waits"] = 0
        ss["consecutive_suspect"] = 0

    def _log_cycle(self, results):
        STORE_DIR.mkdir(exist_ok=True)
        with open(CONFIRM_LOG, "a") as f:
            for r in results:
                log = {k: v for k, v in r.items()
                       if k not in ("sonnet_result", "haiku_result", "ew_result")}
                if "sonnet_result" in r:
                    log["sonnet_quality"] = r["sonnet_result"].get("quality")
                    log["sonnet_enter"] = r["sonnet_result"].get("enter")
                if "haiku_result" in r:
                    log["haiku_rec"] = r["haiku_result"].get("recommendation")
                if "ew_result" in r:
                    log["ew_filled"] = r["ew_result"].get("filled", 0)
                    log["ew_fill_pct"] = r["ew_result"].get("fill_pct", 0)
                f.write(json.dumps(log) + "\n")

def _tp(t) -> float:
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, dict):
        return float(t.get("price", t.get("level", t.get("value", 0))))
    try:
        return float(t)
    except (ValueError, TypeError):
        return 0.0

# ═══════════════════════════════════════════════════════════════
# CLI
# ═══════════════════════════════════════════════════════════════

def main():
    from dotenv import load_dotenv
    load_dotenv()

    parser = argparse.ArgumentParser(description="Signal Confirmation (SMC + EW)")
    parser.add_argument("symbol", help="Symbol (BTCUSD, XAUUSD, SPXUSD, etc.)")
    parser.add_argument("--interval", type=int, default=120)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--test-telegram", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()

    tg = Telegram()

    if args.test_telegram:
        tg.send("🤖 Trading Signal Bot — Telegram test ✅")
        return

    if args.status:
        state = _load_confirm_state()
        print(f"\n📋 Confirmation state:")
        for sid, ss in state.items():
            score = ss.get("last_score", 0)
            ew_fills = ss.get("ew_filled_entries", [])
            print(f"\n  {sid[:8]}:")
            print(f"    Score: {score:.0%}")
            print(f"    Sonnet calls: {ss.get('total_sonnet_calls', 0)}")
            print(f"    Numeric checks: {ss.get('total_numeric_checks', 0)}")
            print(f"    Last Sonnet: {ss.get('last_sonnet_result', '—')}")
            print(f"    Waits: {ss.get('consecutive_waits', 0)}")
            print(f"    Suspect: {ss.get('consecutive_suspect', 0)}/3")
            if ew_fills:
                print(f"    EW fills: {len(ew_fills)} entries")
            if ss.get("alternate_caution_notified"):
                print(f"    ⚠ Alternate count caution notified")
            if ss.get("entry_confirmed_at"):
                print(f"    ✅ Confirmed at {ss['entry_confirmed_at']}")
                print(f"    Partials: {len(ss.get('partial_exits', []))}")
        return

    engine = ConfirmationEngine(args.symbol, telegram=tg)

    if args.once:
        engine.run_cycle()
        return

    print(f"\n🔄 Confirmation for {args.symbol} | every {args.interval}s")
    try:
        while True:
            engine.run_cycle()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n👋 Stopped.")

if __name__ == "__main__":
    main()