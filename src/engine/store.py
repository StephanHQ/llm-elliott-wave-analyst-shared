"""
src/engine/store.py — Prior analysis store, TF cache, save/load
"""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from ..config import STORE_DIR


def _store_path(symbol: str) -> Path:
    STORE_DIR.mkdir(exist_ok=True)
    return STORE_DIR / f"{symbol}.json"

def _tf_cache_path(symbol: str) -> Path:
    STORE_DIR.mkdir(exist_ok=True)
    return STORE_DIR / f"{symbol}_tf_cache.json"

def _last_output_path(symbol: str) -> Path:
    STORE_DIR.mkdir(exist_ok=True)
    return STORE_DIR / f"{symbol}_last_output.json"


def load_prior(symbol: str) -> dict:
    p = _store_path(symbol)
    if p.exists():
        return json.loads(p.read_text())
    return {"last_run_id": None, "last_run_at": None, "theses": [], "active_signals": []}


def load_last_output(symbol: str) -> dict | None:
    p = _last_output_path(symbol)
    if p.exists():
        try:
            return json.loads(p.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return None


def load_tf_cache(symbol: str) -> dict:
    p = _tf_cache_path(symbol)
    if p.exists():
        return json.loads(p.read_text())
    return {}


def save_tf_cache(symbol: str, cache: dict):
    _tf_cache_path(symbol).write_text(json.dumps(cache, indent=2))


def save_run(symbol: str, output: dict, tf_hashes: dict[str, str],
             tf_period_keys: dict[str, str] | None = None):
    """Persist analysis output: theses, signals, structural levels, TF cache."""
    theses = []
    for s in output.get("scenarios", []):
        if s.get("status") == "UNCHANGED" and not s.get("label"):
            continue
        theses.append({
            "thesis_id": s.get("scenario_id", str(uuid.uuid4())),
            "created_at": output.get("analyzed_at"),
            "status": "ACTIVE",
            "summary": s.get("label", ""),
            "direction": s.get("direction_bias", "NEUTRAL"),
            "frameworks_used": s.get("frameworks_used", []),
            "key_levels": s.get("key_levels", {}),
            "confidence_at_creation": s.get("probability_pct", 0),
            "last_updated": output.get("analyzed_at"),
            "update_history": [],
        })

    signals = []
    for sig in output.get("signals", []):
        if sig.get("signal_type") in ("NEW", "UPDATE"):
            trigger = sig.get("entry_trigger", {})
            signals.append({
                "signal_id": sig.get("signal_id", str(uuid.uuid4())),
                "thesis_ref": sig.get("scenario_ref"),
                "direction": sig.get("direction", ""),
                "trade_horizon": sig.get("trade_horizon", "swing"),
                "trade_context": sig.get("trade_context", ""),
                "entry_zone": sig.get("entry_zone", []),
                "entry_zone_reference": trigger.get("entry_zone_reference", ""),
                "entry": sig.get("entry_zone", [0])[0] if sig.get("entry_zone") else 0,
                "stop_loss": sig.get("stop_loss", 0),
                "stop": sig.get("stop_loss", 0),
                "targets": sig.get("targets", []),
                "entry_trigger": trigger,
                "wave_label": sig.get("wave_label", ""),
                "confidence": sig.get("confidence", 0),
                "validity": sig.get("validity", ""),
                "trade_management": sig.get("trade_management", ""),
                "risk_reward": sig.get("risk_reward"),
                "risk_reward_blended": sig.get("risk_reward_blended"),
                "rr_corrected": sig.get("rr_corrected", False),
                "rr_validation": sig.get("rr_validation"),
                "entry_validation": sig.get("entry_validation"),
                "stop_validation": sig.get("stop_validation"),
                "target_validation": sig.get("target_validation"),
                "confirm_validation": sig.get("confirm_validation"),
                "status": "ACTIVE",
                "created_at": output.get("analyzed_at"),
            })

    prior = load_prior(symbol)
    new_sig_ids = {s["signal_id"] for s in signals}
    for ps in prior.get("active_signals", []):
        if ps.get("status") == "ACTIVE" and ps.get("signal_id") not in new_sig_ids:
            signals.append(ps)

    store = {
        "last_run_id": output.get("run_id"),
        "last_run_at": output.get("analyzed_at"),
        # The spot price this run actually analysed. delta.py's run-mode check
        # needs "how far has price moved since last time"; before this it had to
        # infer the prior price from the first active signal's entry-zone low,
        # which is a LIMIT level, not a spot price — a pullback entry sitting
        # 13% below spot read as a 13% move and forced FULL mode every run.
        "last_price": output.get("current_price"),
        "theses": theses,
        "active_signals": signals,
        "structural_levels": output.get("structural_levels", {}),
    }
    _store_path(symbol).write_text(json.dumps(store, indent=2))
    _last_output_path(symbol).write_text(json.dumps(output, indent=2))

    # ── TF cache update ──
    ms = output.get("market_structure_read", {})
    scenarios = output.get("scenarios", [])

    tf_analysis: dict[str, list] = {}
    for scenario in scenarios:
        for stf in scenario.get("supporting_timeframes", []):
            tf_analysis.setdefault(stf, []).append(
                f"[{scenario.get('scenario_id', '?')}] {scenario.get('label', '')}: "
                f"{scenario.get('reasoning', '')[:200]}"
            )

    cache = load_tf_cache(symbol)
    analyzed_at = output.get("analyzed_at", datetime.now(timezone.utc).isoformat())

    for tf, data_hash in tf_hashes.items():
        reads = []
        for key in ("highest_tf_wave_read", "mid_tf_wave_read", "lowest_tf_wave_read"):
            val = ms.get(key, "")
            if val:
                reads.append(val[:300])
        if tf in tf_analysis:
            reads.extend(tf_analysis[tf])
        if reads:
            cache[tf] = {
                "data_hash": data_hash,
                "period_key": (tf_period_keys or {}).get(tf, ""),
                "analysis": "\n".join(reads),
                "scenarios_summary": [
                    {
                        "id": s.get("scenario_id"),
                        "label": s.get("label"),
                        "probability_pct": s.get("probability_pct"),
                        "direction_bias": s.get("direction_bias"),
                        "key_levels": s.get("key_levels", {}),
                    }
                    for s in scenarios if tf in s.get("supporting_timeframes", [])
                ],
                "cached_at": analyzed_at,
            }

    save_tf_cache(symbol, cache)


def clear_prior(symbol: str):
    for p in [_store_path(symbol), _tf_cache_path(symbol), _last_output_path(symbol)]:
        if p.exists():
            p.unlink()
            print(f"  Cleared {p.name}")


def store_path_for(symbol: str) -> Path:
    return _store_path(symbol)