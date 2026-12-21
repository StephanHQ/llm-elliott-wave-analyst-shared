"""
src/engine/telegram.py — Telegram message generation from analysis output
"""

from ..config import SUPPRESS_SIGNALS_CONTRADICTING_LEAD


def _tp(t) -> float:
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, dict):
        return float(t.get("price", t.get("level", t.get("value", 0))))
    try:
        return float(t)
    except (ValueError, TypeError):
        return 0.0



def generate_telegram_message(output: dict) -> dict:
    asset = output.get("asset", "?")
    price = output.get("current_price", 0)
    signals = output.get("signals", [])
    scenarios = output.get("scenarios", [])

    actionable = [s for s in signals if s.get("signal_type") in ("NEW", "UPDATE")]
    # Hide signals that oppose this run's own lead scenario. They remain in
    # `output["signals"]` and in trades.jsonl so backtest_signals.py keeps
    # scoring them — only the tradeable message drops them.
    if SUPPRESS_SIGNALS_CONTRADICTING_LEAD:
        actionable = [s for s in actionable if not s.get("contradicts_lead_scenario")]
    if not actionable:
        return {"send": False, "text": "", "parse_mode": "Markdown", "disable_notification": False}

    parts = [
        f"📊 *{asset}* | ${price:,.0f}" if isinstance(price, (int, float))
        else f"📊 *{asset}* | ${price}"
    ]

    for s in scenarios[:3]:
        sid = s.get("scenario_id", "?")
        label = s.get("label", "")[:50]
        pct = s.get("probability_pct", "?")
        bias = s.get("direction_bias", "?")
        icon = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "⚪"}.get(bias, "•")
        parts.append(f"{icon} [{sid}] {label} — {pct}%")

    swing_sigs = [s for s in actionable if s.get("trade_horizon", "swing") == "swing"]
    intra_sigs = [s for s in actionable if s.get("trade_horizon") == "intraday"]

    for horizon_label, sigs in [("SWING", swing_sigs), ("INTRADAY", intra_sigs)]:
        if not sigs:
            continue
        parts.append(f"\n*— {horizon_label} —*")

        for sig in sigs:
            direction = sig.get("direction", "?")
            sig_icon = "🔻" if direction == "SHORT" else "🔺"
            entry = sig.get("entry_zone", [])
            stop = sig.get("stop_loss", "—")
            targets = sig.get("targets", [])
            conf = sig.get("confidence", 0)
            wave = sig.get("wave_label", "")
            ctx = sig.get("trade_context", "")
            model = sig.get("entry_trigger", {}).get("entry_model", "")

            # The reward to risk the checks apply: from the middle of the entry
            # zone to the average target (src/engine/validation.py). The best
            # case (best end of the zone to the farthest target) is shown after
            # it, never instead of it.
            rr_val = sig.get("rr_validation", {})
            measured = rr_val.get("blended_rr")
            rr_display = (f"{measured}:1 (best case {rr_val.get('best_rr')}:1)"
                          if measured is not None else f"{sig.get('risk_reward', '—')}:1")
            rr_warn = " ⚠️" if sig.get("rr_corrected") else ""

            entry_str = (f"${entry[0]:,.0f}–${entry[-1]:,.0f}" if len(entry) > 1
                         else (f"${entry[0]:,.0f}" if entry else "—"))
            targets_str = " / ".join(f"${_tp(t):,.0f}" for t in targets[:3]) if targets else "—"
            stop_str = f"${stop:,.0f}" if isinstance(stop, (int, float)) else str(stop)
            wave_label = f" ({wave})" if wave else ""
            ctx_str = f" [{ctx}]" if ctx else ""
            model_str = f"\n  📐 `{model}`" if model else ""

            ez_val = sig.get("entry_validation", {})
            matched = ez_val.get("matched_level")
            ref_str = ""
            if matched:
                ref_str = f"\n  📌 Zone: {matched.get('type', '?')} ({matched.get('timeframe', '?')})"

            parts.append(
                f"{sig_icon} *{direction}*{wave_label}{ctx_str}\n"
                f"  Entry {entry_str} | Stop {stop_str}\n"
                f"  Targets: {targets_str}\n"
                f"  RR {rr_display}{rr_warn} | Conf {conf}%{model_str}{ref_str}"
            )

            trigger = sig.get("entry_trigger", {})
            desc = trigger.get("description", "")
            if desc:
                parts.append(f"  ⚠️ _{desc}_")

    return {
        "send": bool(actionable),
        "text": "\n".join(parts),
        "parse_mode": "Markdown",
        "disable_notification": False,
    }