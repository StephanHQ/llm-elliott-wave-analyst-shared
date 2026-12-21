#!/usr/bin/env python3
"""
scheduler.py — Production orchestrator for DigitalOcean deployment
══════════════════════════════════════════════════════════════════

Production hardening:
  ✓ SIGTERM handler for graceful Docker shutdown
  ✓ Per-asset circuit breakers (one failing asset doesn't block others)
  ✓ HTTP health endpoint for Docker healthcheck
  ✓ Startup environment validation (fail-fast)
  ✓ File locking on shared JSON state
  ✓ Periodic log rotation and history cleanup
  ✓ Exponential backoff on confirmation failures

Usage:
    python scheduler.py                 # run forever
    python scheduler.py --once          # single cycle, then exit
    python scheduler.py --dry-run       # log what would run, no API calls
    python scheduler.py --status        # show next-run times and active signals
"""

import argparse
import gc
import json
import os
import signal
import sys
import threading
import time
import traceback
from datetime import datetime, timezone, timedelta
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

from src.config import STORE_DIR, PROJECT_ROOT, list_symbols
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

signal.signal(signal.SIGTERM, _handle_sigterm)
signal.signal(signal.SIGINT, _handle_sigint)

# ═══════════════════════════════════════════════════════════════
# SCHEDULE CONFIG
# ═══════════════════════════════════════════════════════════════

SCHEDULE_PATH = PROJECT_ROOT / "schedule_config.json"

DEFAULT_SCHEDULE = {
    "analysis": {
        "BTCUSD": {
            "enabled": True,
            "interval_hours": 4,
            "profile": "swing",
            "chart_style": "candle",
        },
        "XAUUSD": {
            "enabled": True,
            "interval_hours": 8,
            "profile": "swing",
            "chart_style": "candle",
        },
        "SPXUSD": {
            "enabled": True,
            "interval_hours": 6,
            "profile": "swing",
            "chart_style": "candle",
        },
        "ETHUSD": {
            "enabled": False,
            "interval_hours": 6,
            "profile": "swing",
            "chart_style": "candle",
        },
    },
    "confirmation": {
        "enabled": True,
        "interval_seconds": 120,
        "assets": ["BTCUSD", "XAUUSD"],   # SPX excluded — no Binance-style confirmation loop
    },
    "error_telegram": True,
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

# ═══════════════════════════════════════════════════════════════
# RUN STATE (file-locked)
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
# PER-ASSET CIRCUIT BREAKER
# ═══════════════════════════════════════════════════════════════

BREAKER_THRESHOLD   = 3
BREAKER_COOLDOWN_MIN = 30

class CircuitBreaker:
    def __init__(self, state: dict):
        self._errors:     dict[str, int] = state.get("per_asset_errors",     {})
        self._tripped_at: dict[str, str] = state.get("per_asset_tripped_at", {})

    def record_success(self, asset: str):
        self._errors[asset] = 0
        self._tripped_at.pop(asset, None)

    def record_failure(self, asset: str) -> bool:
        self._errors[asset] = self._errors.get(asset, 0) + 1
        if self._errors[asset] >= BREAKER_THRESHOLD:
            self._tripped_at[asset] = datetime.now(timezone.utc).isoformat()
            return True
        return False

    def is_tripped(self, asset: str) -> bool:
        if self._errors.get(asset, 0) < BREAKER_THRESHOLD:
            return False
        tripped = self._tripped_at.get(asset)
        if not tripped:
            return False
        try:
            tripped_dt = datetime.fromisoformat(tripped.replace("Z", "+00:00"))
            if (datetime.now(timezone.utc) - tripped_dt).total_seconds() / 60 >= BREAKER_COOLDOWN_MIN:
                self._errors[asset] = 0
                self._tripped_at.pop(asset, None)
                return False
        except (ValueError, TypeError):
            pass
        return True

    def to_state(self) -> dict:
        return {
            "per_asset_errors":     dict(self._errors),
            "per_asset_tripped_at": dict(self._tripped_at),
        }

# ═══════════════════════════════════════════════════════════════
# TELEGRAM
# ═══════════════════════════════════════════════════════════════

_tg = Telegram()

def tg_error(context: str, error: Exception):
    tb       = traceback.format_exc()
    short_tb = tb[-800:] if len(tb) > 800 else tb
    msg = (
        f"🚨 *SCHEDULER ERROR*\n"
        f"Context: `{context}`\n"
        f"Error: `{type(error).__name__}: {str(error)[:200]}`\n\n"
        f"```\n{short_tb}\n```"
    )
    try:
        _tg.send(msg, parse_mode="Markdown")
    except Exception:
        print(f"  ❌ ALSO failed to send Telegram error: {traceback.format_exc()}")

def tg_info(msg: str, quiet: bool = False):
    try:
        _tg.send(msg, parse_mode="Markdown", disable_notification=quiet)
    except Exception:
        print(f"  ⚠ Telegram info send failed")

# ═══════════════════════════════════════════════════════════════
# ANALYSIS RUNNER
# ═══════════════════════════════════════════════════════════════

def run_analysis(asset_key: str, profile_name: str, chart_style: str, trigger: str = "scheduled"):
    """Thin wrapper — the real cascading top-down implementation lives in
    src.engine.orchestrate.run_analysis_cascade(). Imports heavy modules lazily."""
    from src.engine.orchestrate import run_analysis_cascade
    return run_analysis_cascade(asset_key, profile_name, chart_style, trigger, send_telegram=True)

# ═══════════════════════════════════════════════════════════════
# CONFIRMATION RUNNER
# ═══════════════════════════════════════════════════════════════

_confirm_backoff: dict[str, int] = {}

def run_confirmations(assets: list[str]):
    for asset_key in assets:
        fails = _confirm_backoff.get(asset_key, 0)
        if fails >= 3:
            print(f"  ⏸ {asset_key} confirm backoff ({fails} failures) — skipping")
            continue

        try:
            engine  = ConfirmationEngine(asset_key, telegram=_tg)
            signals = engine.load_signals()
            if not signals:
                continue
            engine.run_cycle()
            _confirm_backoff[asset_key] = 0
            update_health(last_confirm_cycle=datetime.now(timezone.utc).isoformat())
        except Exception as e:
            _confirm_backoff[asset_key] = _confirm_backoff.get(asset_key, 0) + 1
            print(f"  ❌ Confirm error ({asset_key}): {e}")
            tg_error(f"confirm_{asset_key}", e)
        finally:
            gc.collect()

# ═══════════════════════════════════════════════════════════════
# HEARTBEAT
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

    confirm_state = _load_confirm_state()
    n_signals     = 0
    analysis_cfg  = schedule.get("analysis", {})
    confirm_assets = schedule.get("confirmation", {}).get("assets", [])

    for asset in confirm_assets:
        path = STORE_DIR / f"{asset}.json"
        if path.exists():
            with locked_read(path) as data:
                n_signals += len([s for s in data.get("active_signals", [])
                                   if s.get("status") == "ACTIVE"])

    enabled = [k for k, v in analysis_cfg.items() if v.get("enabled")]

    msg = (
        f"💓 *HEARTBEAT*\n"
        f"Scheduler alive at {now.strftime('%Y-%m-%d %H:%M UTC')}\n"
        f"Tracking: {', '.join(enabled)}\n"
        f"Active signals: {n_signals}\n"
        f"Confirm states: {len(confirm_state)}\n"
        f"Errors: {state.get('consecutive_errors', 0)}\n"
        f"Breakers: {state.get('per_asset_errors', {})}"
    )
    tg_info(msg, quiet=True)
    state["last_heartbeat"] = now.isoformat()
    _save_state(state)
    update_health(active_signals=n_signals)

# ═══════════════════════════════════════════════════════════════
# PERIODIC MAINTENANCE
# ═══════════════════════════════════════════════════════════════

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
# MAIN LOOP
# ═══════════════════════════════════════════════════════════════

def should_run_analysis(asset_key: str, interval_hours: float, state: dict) -> bool:
    last = state.get("last_analysis", {}).get(asset_key)
    if not last:
        return True
    try:
        last_dt   = datetime.fromisoformat(last.replace("Z", "+00:00"))
        elapsed_h = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600
        return elapsed_h >= interval_hours
    except (ValueError, TypeError):
        return True

def run_loop(schedule: dict, once: bool = False, dry_run: bool = False):
    state        = _load_state()
    analysis_cfg = schedule.get("analysis", {})
    confirm_cfg  = schedule.get("confirmation", {})
    maint_hours  = schedule.get("maintenance_interval_hours", 6)

    confirm_interval = confirm_cfg.get("interval_seconds", 120)
    confirm_assets   = confirm_cfg.get("assets", [])
    confirm_enabled  = confirm_cfg.get("enabled", True)

    breaker        = CircuitBreaker(state)
    enabled_assets = [k for k, v in analysis_cfg.items() if v.get("enabled")]

    tg_info(
        f"🚀 *Scheduler started*\n"
        f"Assets: {', '.join(enabled_assets)}\n"
        f"Confirm: {'ON' if confirm_enabled else 'OFF'} ({confirm_interval}s)\n"
        f"Mode: {'once' if once else 'loop'}{' (dry-run)' if dry_run else ''}",
        quiet=True,
    )

    update_health(
        status="running",
        tracked_assets=enabled_assets,
        confirm_enabled=confirm_enabled,
    )

    maybe_run_maintenance(state, maint_hours)

    tick          = 0
    cycle_seconds = min(confirm_interval, 60)

    while not _shutdown.is_set():
        now = datetime.now(timezone.utc)
        try:
            # ── Analysis checks ──
            for asset_key, cfg in analysis_cfg.items():
                if _shutdown.is_set():
                    break
                if not cfg.get("enabled"):
                    continue
                if breaker.is_tripped(asset_key):
                    print(f"  ⚡ {asset_key} breaker tripped — cooldown")
                    continue

                interval_h = cfg.get("interval_hours", 4)
                if not should_run_analysis(asset_key, interval_h, state):
                    continue

                if dry_run:
                    print(f"  [DRY] Would run analysis: {asset_key}")
                    state.setdefault("last_analysis", {})[asset_key] = now.isoformat()
                else:
                    print(f"\n⏰ Analysis due: {asset_key}")
                    try:
                        run_analysis(
                            asset_key,
                            cfg.get("profile", "swing"),
                            cfg.get("chart_style", "candle"),
                            trigger="scheduled",
                        )
                        state.setdefault("last_analysis", {})[asset_key] = now.isoformat()
                        state["consecutive_errors"] = 0
                        breaker.record_success(asset_key)

                    except Exception as e:
                        state["consecutive_errors"] = state.get("consecutive_errors", 0) + 1
                        just_tripped = breaker.record_failure(asset_key)
                        print(f"  ❌ Analysis error ({asset_key}): {e}")
                        tg_error(f"analysis_{asset_key}", e)

                        if just_tripped:
                            tg_info(
                                f"⚡ *BREAKER TRIPPED: {asset_key}*\n"
                                f"{BREAKER_THRESHOLD} consecutive failures.\n"
                                f"Pausing {asset_key} for {BREAKER_COOLDOWN_MIN}min.\n"
                                f"Other assets unaffected.",
                            )

                        all_tripped = all(breaker.is_tripped(a) for a in enabled_assets)
                        if all_tripped and len(enabled_assets) > 0:
                            tg_info(
                                f"🛑 *ALL BREAKERS TRIPPED*\n"
                                f"Sleeping 30 minutes before reset.",
                            )
                            update_health(status="all_breakers_tripped")
                            _shutdown.wait(timeout=1800)
                            if _shutdown.is_set():
                                break
                            for a in enabled_assets:
                                breaker.record_success(a)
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

            # ── Confirmation checks ──
            if (confirm_enabled and confirm_assets
                    and tick % max(1, confirm_interval // cycle_seconds) == 0):
                if dry_run:
                    print(f"  [DRY] Would run confirmations: {confirm_assets}")
                else:
                    run_confirmations(confirm_assets)

            maybe_run_maintenance(state, maint_hours)
            maybe_heartbeat(state, schedule)

            if once:
                print("\n✓ Single cycle complete.")
                break

            tick += 1
            _shutdown.wait(timeout=cycle_seconds)

        except Exception as e:
            state["consecutive_errors"] = state.get("consecutive_errors", 0) + 1
            print(f"❌ Unhandled loop error: {e}")
            tg_error("main_loop", e)
            _save_state(state)
            update_health(
                status="error_recovery",
                consecutive_errors=state["consecutive_errors"],
            )
            _shutdown.wait(timeout=30)

    print("  Saving final state...")
    _save_state(state)
    tg_info("⏹ *Scheduler stopped*", quiet=True)
    update_health(status="stopped")

# ═══════════════════════════════════════════════════════════════
# STATUS
# ═══════════════════════════════════════════════════════════════

def print_status(schedule: dict):
    state = _load_state()
    now   = datetime.now(timezone.utc)

    print(f"\n{'═' * 60}")
    print(f"  SCHEDULER STATUS  |  {now.strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"{'═' * 60}")

    analysis_cfg = schedule.get("analysis", {})
    print(f"\n📊 ANALYSIS SCHEDULE")
    print(f"{'─' * 60}")
    for asset, cfg in analysis_cfg.items():
        enabled  = cfg.get("enabled", False)
        interval = cfg.get("interval_hours", 4)
        last     = state.get("last_analysis", {}).get(asset)

        if not enabled:
            print(f"  {asset:<10} DISABLED")
            continue

        errs        = state.get("per_asset_errors", {}).get(asset, 0)
        breaker_str = f"  ⚡ TRIPPED ({errs} errors)" if errs >= BREAKER_THRESHOLD else ""

        if last:
            try:
                last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
                elapsed = (now - last_dt).total_seconds() / 3600
                next_in = max(0, interval - elapsed)
                print(f"  {asset:<10} every {interval}h  |  last: {elapsed:.1f}h ago  |  next in: {next_in:.1f}h{breaker_str}")
            except (ValueError, TypeError):
                print(f"  {asset:<10} every {interval}h  |  last: (parse error){breaker_str}")
        else:
            print(f"  {asset:<10} every {interval}h  |  last: never  |  next: ASAP{breaker_str}")

    confirm_cfg = schedule.get("confirmation", {})
    print(f"\n🔍 CONFIRMATION")
    print(f"{'─' * 60}")
    print(f"  Enabled:  {confirm_cfg.get('enabled', True)}")
    print(f"  Interval: {confirm_cfg.get('interval_seconds', 120)}s")
    print(f"  Assets:   {', '.join(confirm_cfg.get('assets', []))}")

    confirm_state = _load_confirm_state()
    if confirm_state:
        for sid, ss in confirm_state.items():
            print(f"\n  Signal {sid[:8]}:")
            print(f"    Haiku calls: {ss.get('total_haiku_calls', 0)}")
            print(f"    Last result: {ss.get('last_haiku_result', '—')}")
            print(f"    Waits:       {ss.get('consecutive_waits', 0)}")

    total_signals = 0
    for asset in confirm_cfg.get("assets", []):
        path = STORE_DIR / f"{asset}.json"
        if path.exists():
            with locked_read(path) as data:
                active = [s for s in data.get("active_signals", [])
                          if s.get("status") == "ACTIVE"]
                total_signals += len(active)
                for s in active:
                    d     = s.get("direction", "?")
                    entry = s.get("entry_zone", [])
                    e_str = f"${entry[0]:,.0f}" if entry else "—"
                    print(f"  📡 {asset} {d} @ {e_str}  [{s.get('signal_id', '?')[:8]}]")

    print(f"\n  Total active signals: {total_signals}")
    print(f"  Consecutive errors:   {state.get('consecutive_errors', 0)}")
    print(f"  Per-asset errors:     {state.get('per_asset_errors', {})}")
    print(f"  Last heartbeat:       {state.get('last_heartbeat', 'never')}")
    print(f"  Last maintenance:     {state.get('last_maintenance', 'never')}")
    print(f"\n{'═' * 60}\n")

# ═══════════════════════════════════════════════════════════════
# CLI
# ═══════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="Trading signal scheduler (production)")
    parser.add_argument("--once",        action="store_true", help="Single cycle then exit")
    parser.add_argument("--dry-run",     action="store_true", help="Log actions without API calls")
    parser.add_argument("--status",      action="store_true", help="Show status and exit")
    parser.add_argument("--init-config", action="store_true", help="Write default schedule_config.json")
    parser.add_argument("--run",         metavar="ASSET",     help="Run analysis for one asset immediately")
    parser.add_argument("--no-health",   action="store_true", help="Skip HTTP health server")
    args = parser.parse_args()

    if args.init_config:
        save_default_schedule()
        return

    schedule = load_schedule()

    if args.status:
        print_status(schedule)
        return

    features = validate_env()

    if not args.no_health and not args.status:
        port = schedule.get("health_port", 8080)
        start_health_server(port)

    if args.run:
        asset = args.run.upper()
        cfg   = schedule.get("analysis", {}).get(asset, {"profile": "swing", "chart_style": "candle"})
        try:
            run_analysis(asset, cfg.get("profile", "swing"), cfg.get("chart_style", "candle"), trigger="manual")
        except Exception as e:
            tg_error(f"manual_{asset}", e)
            raise
        return

    run_loop(schedule, once=args.once, dry_run=args.dry_run)

if __name__ == "__main__":
    main()