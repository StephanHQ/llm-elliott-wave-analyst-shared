"""
src/engine/history.py — Trade history persistence and display
"""

import copy
import json
from datetime import datetime, timezone

from ..config import HISTORY_DIR, MODEL, CLAUDE_CLI_EFFORT, PROMPT_VERSION
from .validation import TRADE_SIGNAL_TYPES


def recorded_signals(output: dict) -> list[tuple[dict, dict]]:
    """The signals a run writes to trades.jsonl, each with how the checks judged it.

    Every trade the run proposed is written:
      - a NEW or UPDATE signal, issued as a trade: {"issued": True};
      - a NEW or UPDATE signal the checks rejected (src/engine/validation.py,
        _reject): {"issued": False, "proposed_signal_type", "rejected_by",
        "rejection_reasons"}. It is never traded. The scorer plays it as a
        shadow trade, so what the checks remove can be measured.
    The model's own NO_TRADE and INVALIDATED signals hold no trade and are
    not written. Used by save_history and historical_analysis.py.
    """
    rows = []
    for sig in output.get("signals", []):
        if sig.get("signal_type") in TRADE_SIGNAL_TYPES:
            rows.append((sig, {"issued": True}))
        elif sig.get("rejected_by") and sig.get("proposed_signal_type") in TRADE_SIGNAL_TYPES:
            rows.append((sig, {
                "issued": False,
                "proposed_signal_type": sig.get("proposed_signal_type"),
                "rejected_by": sig.get("rejected_by"),
                "rejection_reasons": sig.get("rejection_reasons"),
            }))
    return rows


def _history_asset_dir(symbol: str):
    d = HISTORY_DIR / symbol.upper()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _find_scenario_prob(output: dict, scenario_ref: str | None) -> int | None:
    if not scenario_ref:
        return None
    for s in output.get("scenarios", []):
        if s.get("scenario_id") == scenario_ref:
            return s.get("probability_pct")
    return None


def _tp(t) -> float:
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, dict):
        return float(t.get("price", t.get("level", t.get("value", 0))))
    try:
        return float(t)
    except (ValueError, TypeError):
        return 0.0


def save_history(symbol: str, output: dict, cost: float, run_mode: str,
                 profile: str | None = None, llm: dict | None = None):
    d = _history_asset_dir(symbol)
    ts = output.get("analyzed_at", datetime.now(timezone.utc).isoformat())
    # When this run issued its signals. A delta run carries the analysis time
    # (analyzed_at) of the run before it, which can be hours earlier, so the
    # output file is named after the save time: a delta run no longer
    # replaces the earlier run's file of the same name, and every
    # trades.jsonl row records its real issue time.
    saved_at = datetime.now(timezone.utc).isoformat()
    safe_ts = saved_at.replace(":", "-").replace("+", "_")

    full_path = d / f"{safe_ts}.json"
    record = copy.deepcopy(output)
    record["_meta"] = {
        "cost_usd": round(cost, 6),   # at the API prices in src/config.py
        "run_mode": run_mode,
        "saved_at": saved_at,
        # How the run was made: the model asked for, the effort, the version
        # of the model instructions and the cascade profile
        # (deploy/live_schedule.py counts only swing runs).
        "model": MODEL,
        "effort": CLAUDE_CLI_EFFORT,
        "prompt_version": PROMPT_VERSION,   # what the model was told (src/config.py)
        "profile": profile,
        # The run's Claude calls: where their records are, how many, and the
        # models, efforts and CLI versions they show (src/engine/call_records.py).
        "llm": llm,
    }
    full_path.write_text(json.dumps(record, indent=2))
    print(f"  📁 History: _history/{symbol}/{full_path.name}")

    # ── Append to trades.jsonl: issued trades, and rejected ones (issued false) ──
    trades_path = d / "trades.jsonl"
    for sig, checks in recorded_signals(output):
        trigger = sig.get("entry_trigger", {})
        rr_val = sig.get("rr_validation", {})
        ez_val = sig.get("entry_validation", {})
        entry = {
            "timestamp": ts,
            "issued_at": saved_at,
            "run_id": output.get("run_id"),
            "run_mode": run_mode,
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
            "scenario_probability": _find_scenario_prob(output, sig.get("scenario_ref")),
        }
        with open(trades_path, "a") as f:
            f.write(json.dumps(entry) + "\n")

    # ── Append to scenarios.jsonl ──
    scenarios_path = d / "scenarios.jsonl"
    snap = {
        "timestamp": ts,
        "run_id": output.get("run_id"),
        "price": output.get("current_price"),
        "scenarios": [
            {
                "id": s.get("scenario_id"),
                "label": s.get("label", ""),
                "probability_pct": s.get("probability_pct"),
                "direction_bias": s.get("direction_bias"),
                "status": s.get("status", ""),
            }
            for s in output.get("scenarios", [])
        ],
    }
    with open(scenarios_path, "a") as f:
        f.write(json.dumps(snap) + "\n")


def load_trade_history(symbol: str, limit: int = 50) -> list[dict]:
    d = _history_asset_dir(symbol)
    trades_path = d / "trades.jsonl"
    if not trades_path.exists():
        return []
    lines = trades_path.read_text().strip().split("\n")
    trades = [json.loads(l) for l in lines if l.strip()]
    return trades[-limit:]


def print_trade_history(symbol: str, limit: int = 30):
    trades = load_trade_history(symbol, limit)
    if not trades:
        print(f"\n  No trade history for {symbol}")
        return

    print(f"\n📜 TRADE HISTORY — {symbol} (last {len(trades)})")
    print("─" * 110)
    print(f"  {'Time':<17} {'Hz':<10} {'Dir':<6} {'Type':<7} "
          f"{'Entry':>22} {'RR(s/b)':>10} {'Conf':>5}  {'@ Price':>10}  {'Struct':>8}")
    print("─" * 110)

    for t in trades:
        # Any field may be empty (None): a signal rejected for missing prices
        # is recorded too, without an entry zone, stop or targets.
        direction = t.get("direction") or "?"
        icon = "🔴" if direction == "SHORT" else "🟢"
        entry = t.get("entry_zone") or []
        entry_str = (
            f"${entry[0]:,.0f}–${entry[-1]:,.0f}" if len(entry) > 1
            else f"${entry[0]:,.0f}" if entry else "—"
        )
        ts = (t.get("timestamp") or "?")[:16]
        conf = t.get("confidence") or 0
        stated = t.get("risk_reward_stated", "?")
        blended = t.get("risk_reward_blended", "?")
        rr_str = f"{stated}/{blended}"
        horizon = t.get("trade_horizon") or "swing"
        # A signal the checks rejected is recorded (issued false), never traded.
        sig_type = "REJECT" if t.get("issued") is False else (t.get("signal_type") or "?")
        struct = t.get("entry_structural_ref", "—") or "—"
        corrected = " ⚠" if t.get("rr_corrected") else ""
        at_price = " 📍" if t.get("entry_at_current_price") else ""

        print(
            f"  {ts} {icon}{horizon:<9} {direction:<6} {sig_type:<7} "
            f"{entry_str:>22} {rr_str:>10}{corrected}  {conf:>4}%  "
            f"${t.get('price_at_signal') or 0:>9,.0f}{at_price}  {struct:>8}"
        )