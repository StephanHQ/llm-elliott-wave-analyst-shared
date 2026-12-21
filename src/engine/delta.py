"""
src/engine/delta.py — Delta mode detection and output merging
"""

import copy
from datetime import datetime, timezone

from ..config import DELTA_HOURS_THRESHOLD, DELTA_PRICE_PCT


def detect_run_mode(prior: dict, current_price: float) -> str:
    last_at = prior.get("last_run_at")
    if not last_at:
        return "full"
    try:
        last_dt = datetime.fromisoformat(last_at.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return "full"
    hours_elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600
    if hours_elapsed > DELTA_HOURS_THRESHOLD:
        return "full"
    prior_price = _extract_prior_price(prior)
    if prior_price and prior_price > 0:
        pct_change = abs(current_price - prior_price) / prior_price
        if pct_change > DELTA_PRICE_PCT:
            return "full"
    return "delta"


def _extract_prior_price(prior: dict) -> float | None:
    """The spot price of the previous run, for the "has price moved materially"
    half of detect_run_mode().

    Prefers last_price, written by store.py::save_run from that run's own
    current_price. The active-signal entry-zone fallback below is what this
    used to do exclusively, and it was wrong in a way that silently disabled
    delta mode: an entry_zone is a LIMIT price chosen for where the analysis
    WANTS to trade, not where the market was. One pullback signal entering at
    69,487 against spot 78,479 read as a 12.9% move — over DELTA_PRICE_PCT — so
    every subsequent run was forced to FULL. The fallback is kept only so
    stores written before last_price existed still behave as they did."""
    last_price = prior.get("last_price")
    if last_price:
        try:
            return float(last_price)
        except (ValueError, TypeError):
            pass
    for sig in prior.get("active_signals", []):
        entry = sig.get("entry_zone", [])
        if entry:
            return float(entry[0])
    return None


def merge_delta_output(delta: dict, prior_output: dict) -> dict:
    merged = {**prior_output}
    merged["run_id"] = delta.get("run_id", prior_output.get("run_id"))
    merged["analyzed_at"] = delta.get("analyzed_at", prior_output.get("analyzed_at"))
    merged["run_trigger"] = delta.get("run_trigger", prior_output.get("run_trigger"))
    merged["current_price"] = delta.get("current_price", prior_output.get("current_price"))
    merged["run_mode"] = "delta"

    if delta.get("structural_levels"):
        merged["structural_levels"] = delta["structural_levels"]

    # This run's own per-timeframe narratives always win over the prior run's.
    # merged starts as {**prior_output}, so without this a delta run would
    # publish LAST run's narratives (or none at all, for a prior_output written
    # before narratives existed) alongside this run's scenarios — the same
    # silent-drop-on-merge failure wave_count_history exists to prevent.
    if delta.get("narratives"):
        merged["narratives"] = delta["narratives"]

    if delta.get("market_structure_read"):
        merged["market_structure_read"] = delta["market_structure_read"]
    elif delta.get("structure_update"):
        ms = dict(prior_output.get("market_structure_read", {}))
        lowest = ms.get("lowest_tf_wave_read", "")
        ms["lowest_tf_wave_read"] = lowest + " [UPDATE] " + delta["structure_update"]
        merged["market_structure_read"] = ms

    prior_scenarios = {s["scenario_id"]: s for s in prior_output.get("scenarios", [])}
    delta_scenarios = delta.get("scenarios", [])
    final_scenarios = []

    if delta_scenarios:
        for ds in delta_scenarios:
            sid = ds.get("scenario_id", "")
            if ds.get("status") == "UNCHANGED":
                prior_s = prior_scenarios.get(sid, {})
                if prior_s:
                    s = dict(prior_s)
                    if "probability_pct" in ds:
                        s["probability_pct"] = ds["probability_pct"]
                    if ds.get("delta_note"):
                        s["reasoning"] = s.get("reasoning", "") + " [DELTA] " + ds["delta_note"]
                    final_scenarios.append(s)
            else:
                prior_s = prior_scenarios.get(sid, {})
                s = {**prior_s, **{k: v for k, v in ds.items() if v is not None}}
                final_scenarios.append(s)

        delta_ids = {ds.get("scenario_id") for ds in delta_scenarios}
        for sid, ps in prior_scenarios.items():
            if sid not in delta_ids:
                final_scenarios.append(ps)
    else:
        final_scenarios = list(prior_scenarios.values())

    merged["scenarios"] = final_scenarios

    if delta.get("signals"):
        merged["signals"] = delta["signals"]

    return merged


def merge_cascade_scenarios(running_scenarios: list[dict], step_scenarios: list[dict],
                             tf: str) -> list[dict]:
    """
    Merge one cascade step's scenario contributions into the list accumulated so
    far THIS run. Adapted from merge_delta_output()'s keyed-by-scenario_id,
    UNCHANGED-vs-full-replace pattern — but INTRA-run (this step vs earlier steps
    in the SAME cascade), not temporal (this run vs last saved run).
    supporting_timeframes accumulates additively as scenarios pass down the
    cascade, rather than being replaced.

    A full (non-UNCHANGED) contribution REPLACES the scenario's wave_count
    wholesale, so the coarser timeframe's own reading of that same scenario —
    its wave_position_detail, fibonacci_targets, wave_continuation — used to
    be destroyed the moment a finer timeframe restated it. record_chart_pivots()
    rescued only pivots/degree/probability for charting, nothing else. Every
    full wave_count is therefore appended to wave_count_history, tagged with
    the timeframe that stated it, so the whole per-timeframe progression
    survives the run instead of only its last link. `wave_count` itself still
    holds the latest (finest) reading — every existing downstream consumer is
    unaffected; this is purely additive.
    """
    running = {s["scenario_id"]: s for s in running_scenarios}

    for ss in step_scenarios:
        sid = ss.get("scenario_id", "")
        if ss.get("status") == "UNCHANGED":
            prior_s = running.get(sid)
            if not prior_s:
                continue   # unknown scenario_id referenced — drop, don't crash
            s = dict(prior_s)
            if "probability_pct" in ss:
                s["probability_pct"] = ss["probability_pct"]
            if ss.get("delta_note"):
                s["reasoning"] = s.get("reasoning", "") + f" [{tf}] " + ss["delta_note"]
            # No wave_count stated at this tf (by definition of UNCHANGED) —
            # nothing to append; history keeps whatever the last full step said.
        else:
            prior_s = running.get(sid, {})
            s = {**prior_s, **{k: v for k, v in ss.items() if v is not None}}
            wc = ss.get("wave_count")
            if wc:
                # list(...) not .append() — prior_s's own list must not be
                # mutated in place (callers hold references to it).
                s["wave_count_history"] = list(prior_s.get("wave_count_history", [])) + [
                    {"timeframe": tf, **copy.deepcopy(wc)}
                ]

        s["supporting_timeframes"] = list(dict.fromkeys(s.get("supporting_timeframes", []) + [tf]))
        running[sid] = s

    # Scenarios from earlier steps this step didn't touch carry forward untouched.
    return list(running.values())