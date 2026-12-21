"""
src/engine/cascade_store.py — Incremental persistence for the cascading
top-down analysis pipeline.

Each cascade step (one timeframe) writes its progress to
_store/<SYMBOL>_cascade_progress.json via the same atomic temp+flock+rename
write filelock.py already provides — this is what makes "which timeframe are
we at now" answerable mid-run, and what leaves a partial run's work visible
instead of nothing if it fails partway through.

Once the final step completes, assemble_final_output() produces a dict shaped
exactly like FULL_OUTPUT_SCHEMA — at that point the caller hands it to the
existing, unmodified save_run() and calls clear_cascade_progress().
"""

from datetime import datetime, timezone
from pathlib import Path

from ..config import STORE_DIR, HISTORY_DIR
from ..filelock import locked_write_json, locked_read
from .delta import merge_cascade_scenarios
from .schema import STRUCTURAL_LEVEL_ARRAY_KEYS


def _cascade_progress_path(symbol: str) -> Path:
    STORE_DIR.mkdir(exist_ok=True)
    return STORE_DIR / f"{symbol}_cascade_progress.json"


def init_cascade_progress(symbol: str, profile_name: str, run_id: str, run_mode: str,
                           price: float, steps: list) -> dict:
    # "signals" is a trailing pseudo-phase, not a real timeframe — the dedicated
    # post-loop call that turns the completed per-timeframe analysis into
    # trade signals (see apply_signals_step). Tracked the same way as a real
    # timeframe step so cascade-status/audit-trail stay consistent.
    all_phases = [tf for tf, *_ in steps] + ["signals"]
    return {
        "symbol": symbol, "profile": profile_name, "run_id": run_id,
        "run_mode": run_mode, "current_price": price,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "status": "in_progress",
        "all_timeframes": all_phases,
        "total_steps": len(all_phases),
        "completed_steps": 0,
        "current_timeframe": None,
        "next_timeframe": all_phases[0] if all_phases else None,
        "steps": [],
        "market_structure_read": {"dominant_frameworks_used": []},
        "structural_levels": {k: [] for k in STRUCTURAL_LEVEL_ARRAY_KEYS},
        "scenarios": [],
        "signals": [],
        "chart_pivots": {},
        "context_entries": [],
        "narratives": {},
    }


def merge_step_into_progress(progress: dict, tf: str, tier: str, step_output: dict,
                              data_hash: str, period_key: str, was_cached: bool, cost: float,
                              context_entry: dict | None = None) -> dict:
    """Pure in-memory merge of one cascade step's output into the running
    progress dict — no disk I/O. This is the reusable core both the live
    incremental-persistence path (append_cascade_step, below) and the
    backtest cascade (which accumulates entirely in memory, never touching
    _store/) drive through, so the merge logic — narrative rollup,
    structural_levels accumulation with the fib_levels dedup guard, scenario
    merging — exists in exactly one place.

    context_entry, if given, is the SAME condensed context object the caller
    is about to hand to the next cascade step (payload.py's
    build_context_entry output) — persisting it here is what lets
    load_resumable_progress() reconstruct the full context_so_far list for a
    later resume, instead of only ever having the final merged scenario
    state. Optional (defaults to not persisting anything) so the backtest
    cascade and any other caller that doesn't need resumability is
    unaffected."""
    step_record = {
        "timeframe": tf, "tier": tier, "step_index": len(progress["steps"]) + 1,
        "status": "complete", "completed_at": datetime.now(timezone.utc).isoformat(),
        "data_hash": data_hash, "period_key": period_key, "was_cached": was_cached,
        "cost_usd": round(cost, 6),
        "narrative": step_output.get("tier_narrative", ""),
        "dominant_frameworks_used": step_output.get("dominant_frameworks_used", []),
        "structural_levels_contributed": step_output.get("structural_levels", {}),
        # How much analysis this step actually produced, as opposed to how much
        # it was asked for. A step that returns UNCHANGED for every scenario
        # costs a full call and contributes no wave count — the 1M step did
        # exactly that on both 6-timeframe runs so far. Recorded per step so
        # that is countable across archived runs instead of needing to be
        # re-derived by hand each time.
        "scenarios_contributed": sum(
            1 for sc in step_output.get("scenarios", [])
            if sc.get("status") != "UNCHANGED" and sc.get("wave_count")),
        "scenarios_unchanged": sum(
            1 for sc in step_output.get("scenarios", [])
            if sc.get("status") == "UNCHANGED"),
    }
    if step_record["scenarios_contributed"] == 0 and step_record["scenarios_unchanged"]:
        print(f"  ○ {tf} contributed no new wave count "
              f"({step_record['scenarios_unchanged']} scenario(s) UNCHANGED)")

    progress["steps"].append(step_record)
    progress["completed_steps"] = len(progress["steps"])
    progress["current_timeframe"] = tf
    remaining = progress["all_timeframes"][progress["completed_steps"]:]
    progress["next_timeframe"] = remaining[0] if remaining else None
    if context_entry is not None:
        progress.setdefault("context_entries", []).append(context_entry)

    # Per-timeframe narrative, kept UNMERGED. The tier rollup below is lossy:
    # every timeframe sharing a tier (1W/1D/4H are all "mid") concatenates into
    # one blob, so a two-mid-timeframe profile like weekly_daily produced a
    # single mid_tf_wave_read that could only be split back apart by guessing at
    # its prose. Both representations are kept — this one for anything that
    # wants "what did the 1D step actually say", the rollup for every existing
    # consumer of market_structure_read.
    if step_record["narrative"]:
        progress.setdefault("narratives", {})[tf] = step_record["narrative"]

    ms = progress["market_structure_read"]
    key = f"{tier}_tf_wave_read"
    narrative = step_record["narrative"]
    if key in ms:
        ms[key] = (ms[key] + "\n\n" + narrative).strip() if narrative else ms[key]
    else:
        ms[key] = narrative
    for fw in step_record["dominant_frameworks_used"]:
        if fw not in ms["dominant_frameworks_used"]:
            ms["dominant_frameworks_used"].append(fw)

    for k, items in step_record["structural_levels_contributed"].items():
        bucket = progress["structural_levels"].setdefault(k, [])
        if k == "fib_levels":
            seen = {round(float(it.get("price", 0)), 0) for it in bucket if it.get("price") is not None}
            items = [it for it in items if round(float(it.get("price", 0)), 0) not in seen]
        bucket.extend(items)

    progress["scenarios"] = merge_cascade_scenarios(
        progress["scenarios"], step_output.get("scenarios", []), tf)

    return progress


def record_chart_pivots(progress: dict, tf: str, step_output: dict) -> dict:
    """Snapshot this step's own scenarios' wave_pivots (and the degree they
    were stated at) into progress['chart_pivots'][tf]. progress['scenarios']
    keeps getting overwritten as later steps refine each scenario, so by the
    end of the run it only holds the LOWEST timeframe's pivot chain for each
    scenario — a Primary-degree count's pivots on 1W look nothing like the
    same scenario's Minute-degree pivots on 30m, and both are worth keeping
    for charting (see charts.py's by-degree charts, which rely on `degree`
    here to tell those nested counts apart). UNCHANGED delta entries carry no
    wave_count/wave_pivots (by design — nothing new to say at this tf), so
    they're simply skipped here; chart-building falls back to the most
    recent higher-timeframe snapshot for that scenario_id (see charts.py)."""
    entries = []
    for s in step_output.get("scenarios", []):
        wc = s.get("wave_count") or {}
        pivots = wc.get("wave_pivots")
        if not pivots:
            continue
        entries.append({
            "scenario_id": s.get("scenario_id"),
            "label": s.get("label"),
            "probability_pct": s.get("probability_pct"),
            "direction_bias": s.get("direction_bias"),
            "degree": wc.get("degree"),
            "pivots": pivots,
        })
    if entries:
        progress.setdefault("chart_pivots", {})[tf] = entries
    return progress


def apply_signals_step(progress: dict, signals_output: dict, cost: float) -> dict:
    """Merge the dedicated post-loop signals-only call's output into progress
    as a final pseudo-step (timeframe='signals') — not tied to any real
    timeframe (it's a synthesis call over every timeframe already analyzed),
    but tracked the same way as merge_step_into_progress() so cascade-status
    and the step audit-trail stay consistent. This is what actually flips
    status to 'complete' and populates progress['signals'] — no per-timeframe
    step carries cross_tf_coherence/signals anymore."""
    step_record = {
        "timeframe": "signals", "tier": "signals", "step_index": len(progress["steps"]) + 1,
        "status": "complete", "completed_at": datetime.now(timezone.utc).isoformat(),
        "cost_usd": round(cost, 6),
    }
    progress["steps"].append(step_record)
    progress["completed_steps"] = len(progress["steps"])
    progress["current_timeframe"] = "signals"
    remaining = progress["all_timeframes"][progress["completed_steps"]:]
    progress["next_timeframe"] = remaining[0] if remaining else None

    progress["market_structure_read"]["cross_tf_coherence"] = signals_output.get("cross_tf_coherence")
    progress["signals"] = signals_output.get("signals", [])
    progress["status"] = "complete"

    return progress


def persist_cascade_progress(symbol: str, progress: dict) -> None:
    """Write-only — assumes progress has already been updated via
    merge_step_into_progress()/apply_signals_step(). This is the live
    cascade's on_step_complete hook; the backtest cascade never calls this
    (accumulates in memory only)."""
    locked_write_json(_cascade_progress_path(symbol), progress)


def append_cascade_step(symbol: str, progress: dict, tf: str, tier: str, step_output: dict,
                         data_hash: str, period_key: str, was_cached: bool, cost: float) -> dict:
    """merge_step_into_progress() + persist_cascade_progress() — kept as a
    single call for existing callers (tests, anything outside the cascade
    loop) that want the old merge-and-write-in-one contract."""
    progress = merge_step_into_progress(
        progress, tf, tier, step_output, data_hash, period_key, was_cached, cost)
    persist_cascade_progress(symbol, progress)
    return progress


def mark_cascade_failed(symbol: str, progress: dict, error: str) -> dict:
    progress["status"] = "failed"
    progress["error"] = error
    progress["failed_at"] = datetime.now(timezone.utc).isoformat()
    locked_write_json(_cascade_progress_path(symbol), progress)
    return progress


def annotate_scenario_staleness(scenarios: list, all_timeframes: list) -> list:
    """Tag each scenario with the finest timeframe that actually restated it
    (last_refined_timeframe) and how many cascade steps ran after that without
    touching it (timeframes_since_refined). Mutates and returns `scenarios`.

    Reproducible on every 6-timeframe run so far: two of four scenarios are
    stated once at the coarsest step and never revisited — on
    BTCUSD-20260826T2211 and -20260827T0348, B (19%) and D (6-8%) were both 5
    timeframes stale, so roughly a quarter of the probability mass reaching the
    signals call had been examined by exactly one call.

    This deliberately only REPORTS. A high value is not automatically a defect:
    B and D are Supercycle/Cycle-degree challenges, and a 30m chart genuinely
    cannot speak to whether a multi-year top was Supercycle III or Cycle III —
    leaving them untouched is the correct call, not an oversight. What the
    output could not previously show is the difference between "nothing to say
    at this scale" and "silently forgotten", and a 19%-probability scenario
    feeding a live signal deserves that label attached. Retiring stale
    scenarios to free a slot would be acting on it, and is not done here."""
    tfs = [t for t in all_timeframes if t != "signals"]
    for sc in scenarios:
        history = sc.get("wave_count_history") or []
        last = history[-1].get("timeframe") if history else None
        sc["last_refined_timeframe"] = last
        sc["timeframes_since_refined"] = (
            len(tfs) - 1 - tfs.index(last) if last in tfs else None
        )
    return scenarios


def assemble_final_output(progress: dict) -> dict:
    annotate_scenario_staleness(progress["scenarios"], progress.get("all_timeframes", []))
    return {
        "structural_levels": progress["structural_levels"],
        "market_structure_read": progress["market_structure_read"],
        "narratives": progress.get("narratives", {}),   # {tf: text}, unmerged —
                                                          # market_structure_read's
                                                          # tier rollup is lossy
        "scenarios": progress["scenarios"],
        "signals": progress["signals"],
        "run_id": progress["run_id"],
        "run_mode": progress["run_mode"],
        "current_price": progress["current_price"],
    }


def clear_cascade_progress(symbol: str):
    p = _cascade_progress_path(symbol)
    if p.exists():
        p.unlink()


def archive_cascade_progress(symbol: str, progress: dict) -> Path | None:
    """Write the completed run's FULL progress dict to _history/<SYM>/ before
    clearing it. assemble_final_output() keeps only four of progress's keys,
    so unlinking the progress file used to destroy the entire per-step audit
    trail — each step's own raw structural_levels_contributed, cost, data_hash,
    period_key, timings, and the context_entries handed down the cascade — the
    moment a run succeeded. Failed runs already kept theirs (mark_cascade_failed
    leaves the file in place for resume); this makes success no longer the case
    that loses the most information.

    Never raises: an archiving failure must not sink a run that already
    produced its real output. Returns the path written, or None."""
    try:
        d = HISTORY_DIR / symbol.upper()
        d.mkdir(parents=True, exist_ok=True)
        run_id = progress.get("run_id") or "unknown-run"
        out = d / f"{run_id}_cascade.json"
        locked_write_json(out, progress)
        print(f"  📁 Cascade audit trail: _history/{symbol.upper()}/{out.name}")
        return out
    except Exception as e:
        print(f"  ⚠ Cascade progress archiving failed (non-fatal): {e}")
        return None


def get_cascade_status(symbol: str) -> dict | None:
    """Answers 'which timeframe are we at now' — shared lock, safe against a
    concurrently-writing cascade."""
    p = _cascade_progress_path(symbol)
    if not p.exists():
        return None
    with locked_read(p) as data:
        if not data:
            return None
        return {
            "status": data.get("status"),
            "completed_timeframes": [s["timeframe"] for s in data.get("steps", [])],
            "current_timeframe": data.get("current_timeframe"),
            "next_timeframe": data.get("next_timeframe"),
            "total_steps": data.get("total_steps"),
            "completed_steps": data.get("completed_steps"),
            "started_at": data.get("started_at"),
            "error": data.get("error"),
        }


def load_resumable_progress(symbol: str, profile_name: str, steps: list) -> dict | None:
    """If a previous cascade for this symbol got through every real
    timeframe step and only failed on the trailing signals-only call (see
    docs/claude_cli_auth.md — that call is the single most timeout/quota-
    prone one, since it's the last thing to run after everything else
    already succeeded), return its persisted progress dict so the caller
    can skip straight to that call instead of re-running the whole
    (expensive — 6+ Claude calls) cascade from scratch. Returns None if
    there's nothing to resume, the profile doesn't match the one being
    requested, or anything other than "every timeframe done, only signals
    left" is true — a more general mid-cascade resume (picking back up in
    the MIDDLE of the per-timeframe loop) isn't supported here; it's safer
    to restart a partially-done cascade fresh than guess at reconstructing
    an interrupted step's context precisely enough to trust it."""
    p = _cascade_progress_path(symbol)
    if not p.exists():
        return None
    with locked_read(p) as progress:
        if not progress:
            return None
        if progress.get("status") not in ("failed", "in_progress"):
            return None
        if progress.get("profile") != profile_name:
            return None
        if progress.get("next_timeframe") != "signals":
            return None
        expected_tfs = [tf for tf, *_ in steps]
        done_tfs = [s.get("timeframe") for s in progress.get("steps", [])]
        if done_tfs != expected_tfs:
            return None
        if len(progress.get("context_entries", [])) != len(expected_tfs):
            return None
        return progress
