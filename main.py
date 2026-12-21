#!/usr/bin/env python3
"""
main.py — Trading Signal Bot v4.0
══════════════════════════════════

Single entry point for everything:

    python main.py start                          # production loop
    python main.py start --once --dry-run         # single dry cycle
    python main.py run BTCUSD                     # manual analysis
    python main.py run BTCUSD --profile intraday  # with options
    python main.py status                         # show schedule + signals
    python main.py status --telegram              # send status to TG group
    python main.py history BTCUSD                 # trade history
    python main.py costs                          # cost summary
    python main.py clear BTCUSD                   # wipe prior analysis
    python main.py relabel-scenario BTCUSD A "New label"  # rename + refresh charts, no LLM call
    python main.py init-config                    # write default config
    python main.py test-telegram                  # test TG connection

Docker entrypoint: python main.py start
"""

import argparse
import gc
import json
import os
import signal as sig_mod
import sys
import threading
import time
import traceback
from datetime import datetime, timezone, timedelta
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

from src.config import (
    STORE_DIR, PROFILES, DEFAULT_PROFILE, PROJECT_ROOT,
    resolve_symbol, list_symbols,
)
from src.confirm import ConfirmationEngine, Telegram, _load_confirm_state
from src.health import start_health_server, update_health
from src.filelock import locked_read_write, locked_read, locked_write_json
from src.log_rotation import run_maintenance
from src.validate_env import validate_env

# ═══════════════════════════════════════════════════════════════
# GRACEFUL SHUTDOWN
# ═══════════════════════════════════════════════════════════════

_shutdown = threading.Event()

def _handle_sigterm(signum, frame):
    print("\n⏹ Received SIGTERM — shutting down gracefully...")
    update_health(status="shutting_down")
    _shutdown.set()

def _handle_sigint(signum, frame):
    print("\n\n👋 Received SIGINT — stopping...")
    update_health(status="shutting_down")
    _shutdown.set()

sig_mod.signal(sig_mod.SIGTERM, _handle_sigterm)
sig_mod.signal(sig_mod.SIGINT, _handle_sigint)

# ═══════════════════════════════════════════════════════════════
# SCHEDULE CONFIG
# ═══════════════════════════════════════════════════════════════

SCHEDULE_PATH = PROJECT_ROOT / "schedule_config.json"

DEFAULT_SCHEDULE = {
    "symbols": {
        "BTCUSD": {
            "enabled": True,
            "interval_hours": 4,
            "profile": "swing",
            "chart_style": "candle",
            "confirm": True,
        },
        "XAUUSD": {
            "enabled": True,
            "interval_hours": 8,
            "profile": "swing",
            "chart_style": "candle",
            "confirm": True,
        },
        "SPXUSD": {
            "enabled": True,
            "interval_hours": 6,
            "profile": "swing",
            "chart_style": "candle",
            "confirm": False,
        },
        "ETHUSD": {
            "enabled": False,
            "interval_hours": 6,
            "profile": "swing",
            "chart_style": "candle",
            "confirm": True,
        },
    },
    "confirmation": {
        "enabled": True,
        "interval_seconds": 120,
    },
    "heartbeat_hours": 12,
    "max_consecutive_errors": 5,
    "health_port": 8080,
    "maintenance_interval_hours": 6,
}

def load_schedule() -> dict:
    if SCHEDULE_PATH.exists():
        try:
            return json.loads(SCHEDULE_PATH.read_text())
        except (json.JSONDecodeError, OSError) as e:
            print(f"⚠ Bad schedule config, using defaults: {e}")
    return DEFAULT_SCHEDULE

def save_default_schedule():
    if not SCHEDULE_PATH.exists():
        SCHEDULE_PATH.write_text(json.dumps(DEFAULT_SCHEDULE, indent=2))
        print(f"✓ Created {SCHEDULE_PATH}")
    else:
        print(f"  schedule_config.json already exists — not overwriting")

# ═══════════════════════════════════════════════════════════════
# SCHEDULER STATE (file-locked)
# ═══════════════════════════════════════════════════════════════

STATE_PATH = STORE_DIR / "_scheduler_state.json"

def _load_state() -> dict:
    with locked_read(STATE_PATH) as data:
        if data:
            return data
    return {
        "last_analysis": {},
        "last_heartbeat": None,
        "consecutive_errors": 0,
        "per_asset_errors": {},
        "per_asset_tripped_at": {},
        "last_maintenance": None,
    }

def _save_state(state: dict):
    STORE_DIR.mkdir(exist_ok=True)
    locked_write_json(STATE_PATH, state)

# ═══════════════════════════════════════════════════════════════
# PER-SYMBOL CIRCUIT BREAKER
# ═══════════════════════════════════════════════════════════════

BREAKER_THRESHOLD = 3
BREAKER_COOLDOWN_MIN = 30

class CircuitBreaker:
    def __init__(self, state: dict):
        self._errors: dict[str, int] = state.get("per_asset_errors", {})
        self._tripped_at: dict[str, str] = state.get("per_asset_tripped_at", {})

    def record_success(self, sym: str):
        self._errors[sym] = 0
        self._tripped_at.pop(sym, None)

    def record_failure(self, sym: str) -> bool:
        self._errors[sym] = self._errors.get(sym, 0) + 1
        if self._errors[sym] >= BREAKER_THRESHOLD:
            self._tripped_at[sym] = datetime.now(timezone.utc).isoformat()
            return True
        return False

    def is_tripped(self, sym: str) -> bool:
        if self._errors.get(sym, 0) < BREAKER_THRESHOLD:
            return False
        tripped = self._tripped_at.get(sym)
        if not tripped:
            return False
        try:
            dt = datetime.fromisoformat(tripped.replace("Z", "+00:00"))
            if (datetime.now(timezone.utc) - dt).total_seconds() / 60 >= BREAKER_COOLDOWN_MIN:
                self._errors[sym] = 0
                self._tripped_at.pop(sym, None)
                return False
        except (ValueError, TypeError):
            pass
        return True

    def to_state(self) -> dict:
        return {
            "per_asset_errors": dict(self._errors),
            "per_asset_tripped_at": dict(self._tripped_at),
        }

# ═══════════════════════════════════════════════════════════════
# TELEGRAM
# ═══════════════════════════════════════════════════════════════

_tg = Telegram()

def tg_error(ctx: str, error: Exception):
    tb = traceback.format_exc()
    short = tb[-800:] if len(tb) > 800 else tb
    msg = (
        f"🚨 *ERROR*\n"
        f"Context: `{ctx}`\n"
        f"Error: `{type(error).__name__}: {str(error)[:200]}`\n\n"
        f"```\n{short}\n```"
    )
    try:
        _tg.send(msg, parse_mode="Markdown")
    except Exception:
        print(f"  ❌ Telegram error send also failed")

def tg_info(msg: str, quiet: bool = False):
    try:
        _tg.send(msg, parse_mode="Markdown", disable_notification=quiet)
    except Exception:
        print(f"  ⚠ Telegram info send failed")

# ═══════════════════════════════════════════════════════════════
# TELEGRAM STATUS SUMMARY
# ═══════════════════════════════════════════════════════════════

def build_status_message(schedule: dict, state: dict | None = None) -> str:
    if state is None:
        state = _load_state()

    now = datetime.now(timezone.utc)
    sym_cfg = schedule.get("symbols", {})
    confirm_cfg = schedule.get("confirmation", {})
    confirm_on = confirm_cfg.get("enabled", True)
    confirm_sec = confirm_cfg.get("interval_seconds", 120)

    parts = [
        f"📊 *Trading Bot Status*",
        f"_{now.strftime('%Y-%m-%d %H:%M UTC')}_",
    ]

    parts.append(f"\n*Tracked Symbols*")

    next_due = None
    next_due_sym = ""

    for sym, cfg in sym_cfg.items():
        if not cfg.get("enabled"):
            continue

        interval_h = cfg.get("interval_hours", 4)
        profile = cfg.get("profile", "swing")
        last = state.get("last_analysis", {}).get(sym)

        if last:
            try:
                last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
                elapsed_h = (now - last_dt).total_seconds() / 3600
                remaining_h = max(0, interval_h - elapsed_h)
                last_str = f"{elapsed_h:.1f}h ago"
                if next_due is None or remaining_h < next_due:
                    next_due = remaining_h
                    next_due_sym = sym
            except (ValueError, TypeError):
                last_str = "unknown"
                remaining_h = 0
        else:
            last_str = "never"
            remaining_h = 0
            if next_due is None:
                next_due = 0
                next_due_sym = sym

        sig_count = 0
        store_path = STORE_DIR / f"{sym}.json"
        if store_path.exists():
            try:
                with locked_read(store_path) as data:
                    for s in data.get("active_signals", []):
                        if s.get("status") == "ACTIVE":
                            sig_count += 1
            except (json.JSONDecodeError, OSError):
                pass

        confirm_icon = "🔍" if cfg.get("confirm") and confirm_on else ""
        sig_str = f"📡 {sig_count} signal(s)" if sig_count else "no signals"

        parts.append(
            f"  `{sym:<10}` ⏱{interval_h}h  {profile:<8} "
            f"📅 {last_str}  {sig_str} {confirm_icon}"
        )

    all_signals = []
    for sym, cfg in sym_cfg.items():
        if not cfg.get("enabled"):
            continue
        store_path = STORE_DIR / f"{sym}.json"
        if not store_path.exists():
            continue
        try:
            with locked_read(store_path) as data:
                for s in data.get("active_signals", []):
                    if s.get("status") == "ACTIVE":
                        all_signals.append((sym, s))
        except (json.JSONDecodeError, OSError):
            pass

    if all_signals:
        parts.append(f"\n*Active Signals ({len(all_signals)})*")
        confirm_state = _load_confirm_state()

        for sym, s in all_signals:
            d = s.get("direction", "?")
            icon = "🟢" if d == "LONG" else "🔴"
            sid = s.get("signal_id", "?")
            entry = s.get("entry_zone", [])
            entry_str = (
                f"${entry[0]:,.0f}–${entry[-1]:,.0f}"
                if len(entry) > 1
                else f"${entry[0]:,.0f}" if entry else "—"
            )
            horizon = s.get("trade_horizon", "swing")

            ss = confirm_state.get(sid, {})
            haiku_calls = ss.get("total_haiku_calls", 0)
            last_result = ss.get("last_haiku_result", "")

            if last_result == "ENTER_NOW":
                status = "✅ confirmed"
            elif haiku_calls > 0:
                status = f"⏳ {last_result.lower()} ({haiku_calls} checks)"
            elif ss.get("entered_zone_at"):
                status = "🎯 in zone, awaiting candle"
            else:
                status = "⏳ waiting"

            parts.append(
                f"  {icon} `{sym}` {d} {horizon} {entry_str} — {status}"
            )

    errs = state.get("consecutive_errors", 0)
    per_asset = state.get("per_asset_errors", {})
    tripped = {k: v for k, v in per_asset.items() if v >= BREAKER_THRESHOLD}
    if errs > 0 or tripped:
        parts.append(f"\n⚠️ Errors: {errs} consecutive")
        for k, v in tripped.items():
            parts.append(f"  ⚡ {k} breaker tripped ({v} failures)")

    if next_due is not None:
        if next_due <= 0:
            parts.append(f"\n⏰ Next: `{next_due_sym}` — *now*")
        else:
            parts.append(f"\n⏰ Next: `{next_due_sym}` in {next_due:.1f}h")

    if confirm_on:
        parts.append(f"🔍 Confirmation loop: every {confirm_sec}s")

    return "\n".join(parts)

def send_status_telegram(schedule: dict, state: dict | None = None):
    msg = build_status_message(schedule, state)
    _tg.send(msg, parse_mode="Markdown", disable_notification=True)

# ═══════════════════════════════════════════════════════════════
# ANALYSIS RUNNER
# ═══════════════════════════════════════════════════════════════

def run_analysis(
    symbol: str,
    profile_name: str = DEFAULT_PROFILE,
    chart_style: str = "line",
    trigger: str = "manual",
    send_telegram: bool = True,
) -> float | None:
    """Thin wrapper — the real cascading top-down implementation lives in
    src.engine.orchestrate.run_analysis_cascade(). Lazy import keeps trivial
    CLI commands (--help, status, etc.) from paying for the whole engine/data
    import chain, matching scheduler.py's existing lazy-import convention."""
    from src.engine.orchestrate import run_analysis_cascade
    return run_analysis_cascade(symbol, profile_name, chart_style, trigger, send_telegram)

# ═══════════════════════════════════════════════════════════════
# CONFIRMATION RUNNER
# ═══════════════════════════════════════════════════════════════

_confirm_backoff: dict[str, int] = {}

def run_confirmations(symbols: list[str]):
    for sym in symbols:
        fails = _confirm_backoff.get(sym, 0)
        if fails >= 3:
            print(f"  ⏸ {sym} confirm backoff ({fails} failures) — skipping")
            continue

        try:
            engine = ConfirmationEngine(sym, telegram=_tg)
            signals = engine.load_signals()
            if not signals:
                print(f"  ℹ {sym}: no active signals to confirm")
                continue
            print(f"  🔍 {sym}: confirming {len(signals)} signal(s)...")
            engine.run_cycle()
            _confirm_backoff[sym] = 0
            update_health(last_confirm_cycle=datetime.now(timezone.utc).isoformat())
        except Exception as e:
            _confirm_backoff[sym] = _confirm_backoff.get(sym, 0) + 1
            print(f"  ❌ Confirm error ({sym}): {e}")
            tg_error(f"confirm_{sym}", e)
        finally:
            gc.collect()

# ═══════════════════════════════════════════════════════════════
# HEARTBEAT + MAINTENANCE
# ═══════════════════════════════════════════════════════════════

def maybe_heartbeat(state: dict, schedule: dict):
    interval_h = schedule.get("heartbeat_hours", 12)
    if not interval_h:
        return

    last = state.get("last_heartbeat")
    now  = datetime.now(timezone.utc)

    if last:
        try:
            last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
            if (now - last_dt).total_seconds() < interval_h * 3600:
                return
        except (ValueError, TypeError):
            pass

    send_status_telegram(schedule, state)
    state["last_heartbeat"] = now.isoformat()
    _save_state(state)

def maybe_run_maintenance(state: dict, interval_hours: int = 6):
    last = state.get("last_maintenance")
    now  = datetime.now(timezone.utc)

    if last:
        try:
            last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
            if (now - last_dt).total_seconds() < interval_hours * 3600:
                return
        except (ValueError, TypeError):
            pass

    try:
        run_maintenance()
        state["last_maintenance"] = now.isoformat()
    except Exception as e:
        print(f"  ⚠ Maintenance error (non-fatal): {e}")

# ═══════════════════════════════════════════════════════════════
# SCHEDULER LOOP
# ═══════════════════════════════════════════════════════════════

def should_run(sym: str, interval_h: float, state: dict) -> bool:
    last = state.get("last_analysis", {}).get(sym)
    if not last:
        return True
    try:
        last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600 >= interval_h
    except (ValueError, TypeError):
        return True

def cmd_start(args, schedule: dict):
    features = validate_env()

    if not args.no_health:
        port = schedule.get("health_port", 8080)
        start_health_server(port)

    state      = _load_state()
    sym_cfg    = schedule.get("symbols", {})
    confirm_cfg = schedule.get("confirmation", {})
    maint_hours = schedule.get("maintenance_interval_hours", 6)

    confirm_interval = confirm_cfg.get("interval_seconds", 120)
    confirm_enabled  = confirm_cfg.get("enabled", True)

    confirm_symbols = [
        sym for sym, cfg in sym_cfg.items()
        if cfg.get("enabled") and cfg.get("confirm", True)
    ]

    enabled_symbols = [sym for sym, cfg in sym_cfg.items() if cfg.get("enabled")]
    breaker = CircuitBreaker(state)

    # ── Startup banner ──
    print(f"\n{'═' * 60}")
    print(f"  🚀 STARTING TRADING BOT")
    print(f"  Mode: {'once' if args.once else 'loop'}{' (dry-run)' if args.dry_run else ''}")
    print(f"  Tracked: {', '.join(enabled_symbols)}")
    print(f"  Confirm: {'ON' if confirm_enabled else 'OFF'} — {', '.join(confirm_symbols) or 'none'} (every {confirm_interval}s)")
    print(f"{'═' * 60}")

    # Show what's due / how long until next
    now = datetime.now(timezone.utc)
    print(f"\n📅 Schedule at startup ({now.strftime('%H:%M UTC')}):")
    for sym, cfg in sym_cfg.items():
        if not cfg.get("enabled"):
            print(f"  {sym:<12} DISABLED")
            continue
        interval_h = cfg.get("interval_hours", 4)
        last = state.get("last_analysis", {}).get(sym)
        if last:
            try:
                last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
                elapsed_h = (now - last_dt).total_seconds() / 3600
                remaining_h = max(0, interval_h - elapsed_h)
                if remaining_h <= 0:
                    print(f"  {sym:<12} ⏱{interval_h}h  → DUE NOW (last {elapsed_h:.1f}h ago)")
                else:
                    print(f"  {sym:<12} ⏱{interval_h}h  → next in {remaining_h:.1f}h (last {elapsed_h:.1f}h ago)")
            except (ValueError, TypeError):
                print(f"  {sym:<12} ⏱{interval_h}h  → DUE NOW (parse error)")
        else:
            print(f"  {sym:<12} ⏱{interval_h}h  → DUE NOW (never run)")

    startup_msg = build_status_message(schedule, state)
    startup_header = (
        f"🚀 *Bot Started*\n"
        f"Mode: {'once' if args.once else 'loop'}"
        f"{' (dry-run)' if args.dry_run else ''}\n\n"
    )
    tg_info(startup_header + startup_msg, quiet=True)
    update_health(status="running", tracked_symbols=enabled_symbols)

    print(f"\n🔧 Running startup maintenance...")
    maybe_run_maintenance(state, maint_hours)

    tick = 0
    cycle_seconds = min(confirm_interval, 60)
    print(f"\n🔄 Entering main loop (cycle every {cycle_seconds}s)\n")

    while not _shutdown.is_set():
        now = datetime.now(timezone.utc)
        try:
            # ── Analysis ──
            for sym, cfg in sym_cfg.items():
                if _shutdown.is_set():
                    break
                if not cfg.get("enabled"):
                    continue
                if breaker.is_tripped(sym):
                    if tick % 30 == 0:
                        print(f"  ⚡ {sym} breaker tripped — cooling down")
                    continue

                interval_h = cfg.get("interval_hours", 4)
                if not should_run(sym, interval_h, state):
                    if tick % 5 == 0:
                        last = state.get("last_analysis", {}).get(sym)
                        if last:
                            try:
                                last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
                                remaining_h = max(0, interval_h - (now - last_dt).total_seconds() / 3600)
                                print(f"  ⏳ {sym}: next analysis in {remaining_h:.1f}h")
                            except (ValueError, TypeError):
                                pass
                    continue

                if args.dry_run:
                    print(f"  [DRY] Would run analysis: {sym}")
                    state.setdefault("last_analysis", {})[sym] = now.isoformat()
                else:
                    print(f"\n⏰ Analysis due: {sym}")
                    try:
                        run_analysis(
                            sym,
                            profile_name=cfg.get("profile", DEFAULT_PROFILE),
                            chart_style=cfg.get("chart_style", "line"),
                            trigger="scheduled",
                        )
                        state.setdefault("last_analysis", {})[sym] = now.isoformat()
                        state["consecutive_errors"] = 0
                        breaker.record_success(sym)
                        print(f"  ✓ {sym} analysis complete")

                    except Exception as e:
                        state["consecutive_errors"] = state.get("consecutive_errors", 0) + 1
                        tripped = breaker.record_failure(sym)
                        print(f"  ❌ Analysis error ({sym}): {e}")
                        tg_error(f"analysis_{sym}", e)

                        if tripped:
                            tg_info(
                                f"⚡ *BREAKER: {sym}*\n"
                                f"{BREAKER_THRESHOLD} failures — pausing {BREAKER_COOLDOWN_MIN}min.\n"
                                f"Other symbols unaffected.",
                            )

                        if all(breaker.is_tripped(s) for s in enabled_symbols):
                            tg_info(f"🛑 *ALL BREAKERS TRIPPED* — sleeping 30min")
                            update_health(status="all_breakers_tripped")
                            _shutdown.wait(timeout=1800)
                            if _shutdown.is_set():
                                break
                            for s in enabled_symbols:
                                breaker.record_success(s)
                            state["consecutive_errors"] = 0
                            update_health(status="running")

                state.update(breaker.to_state())
                _save_state(state)
                update_health(
                    consecutive_errors=state.get("consecutive_errors", 0),
                    per_asset_errors=breaker._errors,
                )

            if _shutdown.is_set():
                break

            # ── Confirmation ──
            run_confirm_this_tick = (
                confirm_enabled and confirm_symbols
                and tick % max(1, confirm_interval // cycle_seconds) == 0
            )
            if run_confirm_this_tick:
                if args.dry_run:
                    print(f"  [DRY] Would confirm: {confirm_symbols}")
                else:
                    print(f"  🔍 Running confirmation cycle for {', '.join(confirm_symbols)}...")
                    run_confirmations(confirm_symbols)
            elif tick % 10 == 0 and confirm_enabled and confirm_symbols:
                confirm_mod = max(1, confirm_interval // cycle_seconds)
                ticks_left = confirm_mod - (tick % confirm_mod)
                secs_left = ticks_left * cycle_seconds
                print(f"  🔍 Next confirmation in ~{secs_left}s")

            maybe_run_maintenance(state, maint_hours)
            maybe_heartbeat(state, schedule)

            if args.once:
                print("\n✓ Single cycle complete.")
                break

            # ── Heartbeat log line every ~5 min ──
            if tick % 5 == 0 and tick > 0:
                errs = state.get("consecutive_errors", 0)
                print(f"  💓 tick={tick} | {now.strftime('%H:%M UTC')} | errors={errs} | sleeping {cycle_seconds}s")

            tick += 1
            _shutdown.wait(timeout=cycle_seconds)

        except Exception as e:
            state["consecutive_errors"] = state.get("consecutive_errors", 0) + 1
            print(f"❌ Unhandled loop error: {e}")
            tg_error("main_loop", e)
            _save_state(state)
            update_health(status="error_recovery", consecutive_errors=state["consecutive_errors"])
            _shutdown.wait(timeout=30)

    _save_state(state)
    tg_info("⏹ *Bot stopped*", quiet=True)
    update_health(status="stopped")
    print("  ✓ Final state saved. Goodbye.")

# ═══════════════════════════════════════════════════════════════
# SUBCOMMANDS
# ═══════════════════════════════════════════════════════════════

def cmd_run(args, schedule: dict):
    validate_env()
    result = run_analysis(
        args.symbol,
        profile_name=args.profile,
        chart_style=args.style,
        trigger="manual",
        send_telegram=args.telegram,
    )
    if result is None:
        sys.exit(1)

def cmd_cascade_status(args, schedule: dict):
    from src.engine import get_cascade_status
    status = get_cascade_status(args.symbol)
    if status is None:
        print(f"No cascade in progress (or already cleared) for {args.symbol}")
        return
    done = "  ".join(f"{tf} ✓" for tf in status["completed_timeframes"])
    if status["status"] == "in_progress":
        target = status["next_timeframe"] or "—"
        print(f"{args.symbol} cascade: {done}  →  currently analyzing {target} "
              f"(step {status['completed_steps']}/{status['total_steps']})")
    else:
        print(f"{args.symbol} cascade: {done}  "
              f"(step {status['completed_steps']}/{status['total_steps']})")
    print(f"status={status['status']}  started {status['started_at']}")
    if status.get("error"):
        print(f"error: {status['error']}")

def cmd_status(args, schedule: dict):
    state = _load_state()
    now   = datetime.now(timezone.utc)
    sym_cfg = schedule.get("symbols", {})

    print(f"\n{'═' * 60}")
    print(f"  BOT STATUS  |  {now.strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"{'═' * 60}")

    print(f"\n📊 ANALYSIS SCHEDULE")
    print(f"{'─' * 60}")
    for sym, cfg in sym_cfg.items():
        enabled  = cfg.get("enabled", False)
        interval = cfg.get("interval_hours", 4)
        profile  = cfg.get("profile", "swing")
        last     = state.get("last_analysis", {}).get(sym)

        if not enabled:
            print(f"  {sym:<12} DISABLED")
            continue

        errs         = state.get("per_asset_errors", {}).get(sym, 0)
        breaker_str  = f"  ⚡ TRIPPED" if errs >= BREAKER_THRESHOLD else ""

        if last:
            try:
                last_dt   = datetime.fromisoformat(last.replace("Z", "+00:00"))
                elapsed   = (now - last_dt).total_seconds() / 3600
                remaining = max(0, interval - elapsed)
                print(f"  {sym:<12} {profile:<10} ⏱{interval}h  📅 {elapsed:.1f}h ago  next: {remaining:.1f}h{breaker_str}")
            except (ValueError, TypeError):
                print(f"  {sym:<12} {profile:<10} ⏱{interval}h  📅 parse error{breaker_str}")
        else:
            print(f"  {sym:<12} {profile:<10} ⏱{interval}h  📅 never  next: ASAP{breaker_str}")

    total = 0
    for sym, cfg in sym_cfg.items():
        if not cfg.get("enabled"):
            continue
        path = STORE_DIR / f"{sym}.json"
        if not path.exists():
            continue
        try:
            with locked_read(path) as data:
                active = [s for s in data.get("active_signals", [])
                          if s.get("status") == "ACTIVE"]
                total += len(active)
                for s in active:
                    d     = s.get("direction", "?")
                    entry = s.get("entry_zone", [])
                    e_str = f"${entry[0]:,.0f}" if entry else "—"
                    hz    = s.get("trade_horizon", "?")
                    print(f"  📡 {sym} {d} {hz} @ {e_str}  [{s.get('signal_id', '?')[:8]}]")
        except (json.JSONDecodeError, OSError):
            pass

    confirm_state = _load_confirm_state()
    if confirm_state:
        print(f"\n🔍 CONFIRMATION STATE")
        print(f"{'─' * 60}")
        for sid, ss in confirm_state.items():
            print(f"  {sid[:8]}: {ss.get('total_haiku_calls', 0)} checks, "
                  f"last={ss.get('last_haiku_result', '—')}, "
                  f"waits={ss.get('consecutive_waits', 0)}")

    print(f"\n  Signals: {total}  |  Errors: {state.get('consecutive_errors', 0)}  |  "
          f"Heartbeat: {state.get('last_heartbeat', 'never')}")
    print(f"{'═' * 60}\n")

    if args.telegram:
        send_status_telegram(schedule, state)
        print("  ✓ Status sent to Telegram")

def cmd_history(args, schedule: dict):
    from src.engine import print_trade_history
    print_trade_history(args.symbol.upper(), args.limit)

def cmd_costs(args, schedule: dict):
    from src.engine import print_cost_summary
    print_cost_summary()

def cmd_clear(args, schedule: dict):
    from src.engine import clear_prior
    sym = resolve_symbol(args.symbol)["symbol"]
    print(f"\n🗑  Clearing prior analysis for {sym}...")
    clear_prior(sym)
    print("  Done.")

def cmd_relabel_scenario(args, schedule: dict):
    from src.engine.charts import relabel_scenario_label
    from src.engine.orchestrate import regenerate_charts_from_wave_counts
    sym = resolve_symbol(args.symbol)["symbol"]
    if not relabel_scenario_label(sym, args.scenario_id, args.new_label):
        sys.exit(1)
    if args.no_regenerate:
        print("  (skipped chart regeneration — pass without --no-regenerate to refresh charts)")
        return
    if not regenerate_charts_from_wave_counts(sym, profile_name=args.profile):
        sys.exit(1)

def cmd_init_config(args, schedule: dict):
    save_default_schedule()

def cmd_test_telegram(args, schedule: dict):
    schedule = load_schedule()
    msg = build_status_message(schedule)
    header = "🤖 *Test Message*\n\n"
    _tg.send(header + msg, parse_mode="Markdown")
    print("  ✓ Test message sent")

# ═══════════════════════════════════════════════════════════════
# CLI
# ═══════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Trading Signal Bot v4.0",
    )
    sub = parser.add_subparsers(dest="command")

    # ── start ──
    p = sub.add_parser("start", help="Production loop (analysis + confirmation)")
    p.add_argument("--once",      action="store_true", help="Single cycle then exit")
    p.add_argument("--dry-run",   action="store_true", help="Log actions, no API calls")
    p.add_argument("--no-health", action="store_true", help="Skip HTTP health server")

    # ── run ──
    p = sub.add_parser("run", help="Manual one-shot analysis")
    p.add_argument("symbol", help=f"Symbol ({', '.join(list_symbols()[:6])}...)")
    p.add_argument("--profile", default=DEFAULT_PROFILE, choices=list(PROFILES.keys()))
    p.add_argument("--style",   default="text", choices=["text"])
    p.add_argument("--telegram", action="store_true", help="Send result to Telegram")

    # ── cascade-status ──
    p = sub.add_parser("cascade-status", help="Check progress of an in-flight/last cascade run")
    p.add_argument("symbol", help="Symbol to check")

    # ── status ──
    p = sub.add_parser("status", help="Show schedule, signals, state")
    p.add_argument("--telegram", action="store_true", help="Also send status to Telegram group")

    # ── history ──
    p = sub.add_parser("history", help="Show trade history")
    p.add_argument("symbol")
    p.add_argument("--limit", type=int, default=30)

    # ── costs ──
    sub.add_parser("costs", help="Cost summary")

    # ── clear ──
    p = sub.add_parser("clear", help="Wipe prior analysis for a symbol")
    p.add_argument("symbol")

    # ── relabel-scenario ──
    p = sub.add_parser("relabel-scenario",
                        help="Rename a scenario's display label and refresh charts (no LLM call)")
    p.add_argument("symbol")
    p.add_argument("scenario_id", help="e.g. A, B, C, D")
    p.add_argument("new_label", help="New display label text")
    p.add_argument("--profile", default=DEFAULT_PROFILE, choices=list(PROFILES.keys()),
                    help="Needed to pick the right timeframe order when regenerating charts")
    p.add_argument("--no-regenerate", action="store_true",
                    help="Only update wave_counts.json, skip regenerating chart files")

    # ── init-config ──
    sub.add_parser("init-config", help="Write default schedule_config.json")

    # ── test-telegram ──
    sub.add_parser("test-telegram", help="Send test message to Telegram")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    schedule = load_schedule()

    commands = {
        "start":          cmd_start,
        "run":            cmd_run,
        "cascade-status": cmd_cascade_status,
        "status":         cmd_status,
        "history":        cmd_history,
        "costs":          cmd_costs,
        "clear":          cmd_clear,
        "relabel-scenario": cmd_relabel_scenario,
        "init-config":    cmd_init_config,
        "test-telegram":  cmd_test_telegram,
    }

    commands[args.command](args, schedule)

if __name__ == "__main__":
    main()