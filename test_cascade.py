#!/usr/bin/env python3
"""
test_cascade.py — Regression checks for the cascading top-down analysis
pipeline (src/engine/orchestrate.py, cascade_store.py, delta.py's
merge_cascade_scenarios, payload.py's cascade helpers).

Plain assertions, no test framework (this repo has none — see test_ew_math.py
for the same convention). Entirely offline: no network, no real CLI calls —
the end-to-end orchestration check (§6) mocks call_claude/call_claude_tier_step
and every I/O boundary.

Usage:
    python test_cascade.py
"""

import copy
import json
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import pandas as pd

from src.config import PROFILES, resolve_symbol, TF_TIER, HISTORY_DIR, COST_LOG
from src.engine.delta import merge_cascade_scenarios, merge_delta_output
from src.engine.payload import (
    build_context_entry, build_cascade_step_payload,
    _build_cascade_step_instructions, _build_signals_only_instructions,
)
from src.engine.schema import (
    TIER_STEP_SCHEMA, SIGNALS_ONLY_SCHEMA, normalize_wave_count_degrees,
    _WAVE_COUNT, _SCENARIO_FULL, _SIGNAL,
)
from src.engine.claude import (
    validate_output_schema, validate_cascade_step_output, load_system_prompt,
    _strip_output_format, _SHAPE_FROM_INSTRUCTIONS,
    _extract_missing_required_fields, _build_missing_field_prompt, _build_correction_prompt,
    call_claude_tier_step, call_claude,
)
from src.engine.cascade_store import (
    init_cascade_progress, append_cascade_step, apply_signals_step, persist_cascade_progress,
    assemble_final_output, get_cascade_status, clear_cascade_progress, record_chart_pivots,
    load_resumable_progress, archive_cascade_progress, merge_step_into_progress,
    annotate_scenario_staleness,
)
from src.engine.charts import (
    _fits_panel_scale, _resolve_panel_scenarios, _MIN_CANDLE_FRACTION,
    _resolve_render_tf, _spans_enough_bars,
    _nearest_bar_idx, _nearest_bar_idx_by_date, _pivots_to_xy, _pivot_in_panel,
    export_wave_count_tree, relabel_scenario_label, load_chart_pivots_from_wave_count_tree,
    CHARTS_ROOT, wave_count_detail_index, wave_count_detail_for,
)
from src.engine.delta import detect_run_mode, _extract_prior_price
from jsonschema import Draft7Validator

FAILURES = []

# Snapshotted BEFORE any test runs: several checks below drive the real
# call_claude/call_claude_tier_step, which call log_cost for real unless it is
# patched. Unpatched, they append fake "TESTSP" rows to the genuine
# _store/_cost_log.jsonl, and print_cost_summary then reports phantom spend.
_COST_LOG_LINES_AT_START = (
    len(COST_LOG.read_text().splitlines()) if COST_LOG.exists() else 0)


def check(name, condition, detail=""):
    if condition:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}  {detail}")
        FAILURES.append(name)


SCENARIO_A = {"scenario_id": "A", "label": "Bull", "probability_pct": 60,
              "direction_bias": "BULLISH",
              "wave_count": {"pattern_type": "impulse", "degree": "Minor", "ew_rule_violations": "none"},
              "reasoning": "r1"}
SCENARIO_B = {"scenario_id": "B", "label": "Bear", "probability_pct": 40,
              "direction_bias": "BEARISH",
              "wave_count": {"pattern_type": "zigzag", "degree": "Minor", "ew_rule_violations": "none"},
              "reasoning": "r2"}


print("1. merge_cascade_scenarios — highest-TF seed, refine, UNCHANGED, new scenario, >4 cap")
running = merge_cascade_scenarios([], [SCENARIO_A, SCENARIO_B], "3M")
check("seeds 2 scenarios with supporting_timeframes=[3M]",
      len(running) == 2 and running[0]["supporting_timeframes"] == ["3M"])

running = merge_cascade_scenarios(
    running,
    [{"scenario_id": "A", "status": "UNCHANGED", "probability_pct": 65, "delta_note": "still bull"},
     {"scenario_id": "C", "label": "Neutral", "probability_pct": 10, "direction_bias": "NEUTRAL",
      "wave_count": {"pattern_type": "triangle", "degree": "Minor", "ew_rule_violations": "none"},
      "reasoning": "r3"}],
    "1M",
)
by_id = {s["scenario_id"]: s for s in running}
check("UNCHANGED patches probability_pct", by_id["A"]["probability_pct"] == 65)
check("UNCHANGED appends [TF] delta_note to reasoning", "[1M] still bull" in by_id["A"]["reasoning"])
check("supporting_timeframes accumulates additively", by_id["A"]["supporting_timeframes"] == ["3M", "1M"])
check("new scenario C gets its own supporting_timeframes", by_id["C"]["supporting_timeframes"] == ["1M"])
check("untouched scenario B not retroactively tagged with 1M", by_id["B"]["supporting_timeframes"] == ["3M"])
check("total scenario count is 3", len(running) == 3)

too_many = [
    {"scenario_id": "E", "label": "x", "probability_pct": 5, "direction_bias": "NEUTRAL",
     "wave_count": {}, "reasoning": "r"},
    {"scenario_id": "F", "label": "y", "probability_pct": 5, "direction_bias": "NEUTRAL",
     "wave_count": {}, "reasoning": "r"},
]  # running already has 3 (A, B, C) — adding 2 more makes 5, over the 4-scenario cap
errs = validate_cascade_step_output({"scenarios": too_many}, "1W", False, running)
check(">4-scenario cap is caught as a correctable error", len(errs) == 1, errs)


print("\n2. First-step constraint (validate_cascade_step_output)")
errs = validate_cascade_step_output(
    {"scenarios": [{"scenario_id": "A", "status": "UNCHANGED"}]}, "3M", True, [])
check("first step with 0 fresh + 1 UNCHANGED scenario -> 2 errors", len(errs) == 2, errs)
errs = validate_cascade_step_output({"scenarios": [SCENARIO_A, SCENARIO_B]}, "3M", True, [])
check("first step with 2 fresh scenarios -> no errors", errs == [], errs)


print("\n3. build_context_entry — truncation, capping, uses MERGED running_scenarios")
big_sl = {"demand_zones": [{"price_low": i, "price_high": i + 1} for i in range(10)],
          "supply_zones": [], "swing_highs": [{"price": 1}], "swing_lows": []}
step_output = {"tier_narrative": "x" * 900, "structural_levels": big_sl}
# An UNCHANGED-only step output would be missing label/direction_bias — the
# entry must be built from the MERGED running_scenarios, not step_output["scenarios"].
entry = build_context_entry("1M", step_output, running)
check("analysis truncates to <=600 chars", len(entry["analysis"]) <= 600)
check("demand_zones capped at 3", len(entry["key_levels"]["demand_zones"]) == 3)
check("scenarios_summary pulled from merged running_scenarios (has labels)",
      all(s.get("label") for s in entry["scenarios_summary"]), entry["scenarios_summary"])


print("\n4. Schema validation — TIER_STEP_SCHEMA / SIGNALS_ONLY_SCHEMA")
valid_step = {"tier_narrative": "n", "structural_levels": {}, "scenarios": [SCENARIO_A]}
check("valid tf step passes TIER_STEP_SCHEMA",
      not list(Draft7Validator(TIER_STEP_SCHEMA).iter_errors(valid_step)))
invalid_step = {"structural_levels": {}, "scenarios": [SCENARIO_A]}  # missing tier_narrative
check("step missing tier_narrative fails TIER_STEP_SCHEMA",
      list(Draft7Validator(TIER_STEP_SCHEMA).iter_errors(invalid_step)))

valid_signals = {
    "signals": [{"signal_id": "s1", "signal_type": "NO_TRADE", "trade_horizon": "swing", "direction": "LONG"}],
    "cross_tf_coherence": "aligned",
}
check("valid signals-only output passes SIGNALS_ONLY_SCHEMA",
      not list(Draft7Validator(SIGNALS_ONLY_SCHEMA).iter_errors(valid_signals)))
check("tf-step-shaped output (no signals/cross_tf_coherence) fails SIGNALS_ONLY_SCHEMA",
      list(Draft7Validator(SIGNALS_ONLY_SCHEMA).iter_errors(valid_step)))


print("\n5. cascade_store — incremental accumulation, status, final assembly conforms to FULL_OUTPUT_SCHEMA")
TEST_SYM = "TESTCASCADE"
steps = list(reversed(PROFILES["swing"]))
progress = init_cascade_progress(TEST_SYM, "swing", "run1", "full", 100.0, steps)
check("next_timeframe starts at highest TF (3M)", progress["next_timeframe"] == "3M")
check("total_steps accounts for the trailing signals phase (6 tf + 1 = 7)",
      progress["total_steps"] == 7, progress["total_steps"])

running2 = []
for i, (tf, *_rest, cacheable) in enumerate(steps):
    scenarios = [SCENARIO_A, SCENARIO_B] if i == 0 else \
        [{"scenario_id": "A", "status": "UNCHANGED", "probability_pct": 60}]
    running2 = merge_cascade_scenarios(running2, scenarios, tf)
    step_out = {
        "tier_narrative": f"narrative for {tf}",
        "dominant_frameworks_used": ["Elliott Wave"],
        "structural_levels": {"demand_zones": [
            {"price_low": 1, "price_high": 2, "type": "demand_zone", "timeframe": tf,
             "formed_date": "2026-01-01"}]},
        "scenarios": scenarios,
    }
    progress = append_cascade_step(TEST_SYM, progress, tf, TF_TIER[tf], step_out,
                                    f"hash_{tf}", f"pk_{tf}", False, 0.05)

check("all 6 timeframe steps recorded", progress["completed_steps"] == 6)
check("status still in_progress before the dedicated signals step runs",
      progress["status"] == "in_progress")
check("next_timeframe is 'signals' once every timeframe is done",
      progress["next_timeframe"] == "signals")

signals_out = {
    "signals": [{"signal_id": "sig1", "signal_type": "NO_TRADE", "trade_horizon": "swing", "direction": "LONG"}],
    "cross_tf_coherence": "aligned",
}
progress = apply_signals_step(progress, signals_out, 0.10)
persist_cascade_progress(TEST_SYM, progress)

check("all 7 steps recorded (6 timeframes + signals)", progress["completed_steps"] == 7)
check("status flips to complete only after the dedicated signals step", progress["status"] == "complete")
check("next_timeframe is None after the cascade finishes", progress["next_timeframe"] is None)
ms = progress["market_structure_read"]
check("highest tier joins 3M and 1M narratives",
      "narrative for 3M" in ms["highest_tf_wave_read"] and "narrative for 1M" in ms["highest_tf_wave_read"])
check("mid tier joins 1W/1D/4H narratives", all(
    f"narrative for {tf}" in ms.get("mid_tf_wave_read", "") for tf in ("1W", "1D", "4H")))
check("lowest tier has the 30m narrative", "narrative for 30m" in ms.get("lowest_tf_wave_read", ""))
check("structural_levels accumulates one zone per timeframe",
      len(progress["structural_levels"]["demand_zones"]) == 6)

status = get_cascade_status(TEST_SYM)
check("get_cascade_status reports completed timeframes in cascade order, "
      "including the trailing 'signals' phase",
      status["completed_timeframes"] == [tf for tf, *_ in steps] + ["signals"],
      status["completed_timeframes"])
check("get_cascade_status reports status=complete", status["status"] == "complete")

final = assemble_final_output(progress)
schema_errors = validate_output_schema(final, "full")
check("assembled cascade output conforms to FULL_OUTPUT_SCHEMA with zero errors",
      schema_errors == [], schema_errors)

clear_cascade_progress(TEST_SYM)
check("cascade progress file cleared", get_cascade_status(TEST_SYM) is None)


print("\n6. End-to-end orchestration, fully mocked — zero network, zero CLI cost")


def _fake_frames():
    idx = pd.date_range("2026-01-01", periods=30, freq="D")
    df = pd.DataFrame({"Open": 100.0, "High": 105.0, "Low": 95.0, "Close": 102.0,
                        "Volume": 1000.0}, index=idx)
    return {tf: df.copy() for tf, *_ in PROFILES["swing"]}


def _fake_tf_step_output(tf, is_first):
    """Every timeframe step (including the lowest one) now returns this same
    shape — narrative + structural_levels + scenarios only, no signals/
    cross_tf_coherence. Those come from the separate dedicated signals call
    (_fake_signals_output) exercised below."""
    scenarios = [SCENARIO_A, SCENARIO_B] if is_first else \
        [{"scenario_id": "A", "status": "UNCHANGED", "probability_pct": 55}]
    return {
        "tier_narrative": f"narrative {tf}",
        "dominant_frameworks_used": ["Elliott Wave"],
        "structural_levels": {
            "demand_zones": [
                {"price_low": 99, "price_high": 100, "type": "demand_zone", "timeframe": tf,
                 "formed_date": "2026-01-01"},
                # Fix B regression guard: a non-exempt level type tagged with the WRONG
                # timeframe must still be filtered out by orchestrate.py's per-step check.
                {"price_low": 50, "price_high": 51, "type": "demand_zone", "timeframe": "WRONG_TF",
                 "formed_date": "2026-01-01"},
            ],
            # Fix B: fib_levels carry no timeframe tag at all (matching the real prompt,
            # which never asks for one) and are identical across every step — this exercises
            # both the orchestrate.py filter exemption (must survive, not be dropped as
            # "wrong timeframe") and cascade_store.py's dedup guard (must collapse to 1).
            "fib_levels": [{"price": 123.45, "ratio": "0.618"}],
        },
        "scenarios": scenarios,
    }


def _fake_signals_output():
    return {
        "signals": [{
            "signal_id": "e2e-sig", "signal_type": "NO_TRADE",
            "trade_horizon": "swing", "direction": "LONG"}],
        "cross_tf_coherence": "aligned",
    }


call_log = []
signals_call_log = []


def _fake_call_claude(payload, sym, profile_name, cached_tfs, run_mode, schema=None):
    # Option 2 architecture: call_claude is now used ONLY for the dedicated
    # post-loop signals-only call (no "timeframe" key in cascade_step for it).
    signals_call_log.append(payload.get("cascade_step"))
    return _fake_signals_output(), 0.05


def _fake_call_claude_tier_step(payload, sym, profile_name, tf, is_first, is_cached, running_scenarios):
    call_log.append(tf)
    return _fake_tf_step_output(tf, is_first), 0.03


with patch("src.engine.orchestrate.fetch_all", return_value=_fake_frames()), \
     patch("src.engine.orchestrate.get_current_price", return_value=100.0), \
     patch("src.engine.orchestrate.fetch_sentiment", return_value={}), \
     patch("src.engine.orchestrate.fetch_crypto_derivatives", return_value={}), \
     patch("src.engine.orchestrate.load_prior",
           return_value={"last_run_id": None, "last_run_at": None, "theses": [], "active_signals": []}), \
     patch("src.engine.orchestrate.load_last_output", return_value=None), \
     patch("src.engine.orchestrate.save_run") as mock_save_run, \
     patch("src.engine.orchestrate.save_history") as mock_save_history, \
     patch("src.engine.orchestrate.display") as mock_display, \
     patch("src.engine.orchestrate.update_health"), \
     patch("src.engine.orchestrate.generate_cascade_charts") as mock_generate_charts, \
     patch("src.engine.orchestrate.generate_per_scenario_charts") as mock_generate_per_scenario_charts, \
     patch("src.engine.orchestrate.generate_per_degree_charts") as mock_generate_per_degree_charts, \
     patch("src.engine.orchestrate.generate_interactive_chart") as mock_generate_interactive_chart, \
     patch("src.engine.orchestrate.export_wave_count_tree") as mock_export_wave_count_tree, \
     patch("src.engine.orchestrate.archive_cascade_progress"), \
     patch("src.engine.orchestrate.call_claude", side_effect=_fake_call_claude), \
     patch("src.engine.orchestrate.call_claude_tier_step", side_effect=_fake_call_claude_tier_step):
    from src.engine.orchestrate import run_analysis_cascade
    cost = run_analysis_cascade("BTCUSD", profile_name="swing", trigger="manual", send_telegram=False)

check("run_analysis_cascade returns total accumulated cost", cost is not None and cost > 0, cost)
check("calls happened in highest-to-lowest order across ALL 6 timeframes "
      "(no more is_final dispatch to call_claude)",
      call_log == ["3M", "1M", "1W", "1D", "4H", "30m"], call_log)
check("exactly one dedicated post-loop signals-only call, phase=signals_only",
      len(signals_call_log) == 1 and signals_call_log[0] == {"phase": "signals_only"},
      signals_call_log)
check("save_run called exactly once with a schema-valid final output", mock_save_run.call_count == 1)
if mock_save_run.call_count == 1:
    saved_output = mock_save_run.call_args[0][1]
    check("saved output has signals from the dedicated signals call",
          len(saved_output.get("signals", [])) == 1)
    check("saved output has structural_levels from every step",
          len(saved_output.get("structural_levels", {}).get("demand_zones", [])) == 6)
    check("Fix B regression guard: wrong-timeframe demand_zones still filtered "
          "(non-exempt keys unaffected by the fib_levels exemption)",
          len(saved_output.get("structural_levels", {}).get("demand_zones", [])) == 6,
          saved_output.get("structural_levels", {}).get("demand_zones"))
    check("Fix B: fib_levels (no timeframe tag) survive the per-step filter instead of "
          "being dropped as 'wrong timeframe' on every single step",
          len(saved_output.get("structural_levels", {}).get("fib_levels", [])) >= 1,
          saved_output.get("structural_levels", {}))
    check("Fix B: identical-price fib_levels contributed by all 6 steps dedupe to 1, "
          "not 6, once the filter stops pruning them",
          len(saved_output.get("structural_levels", {}).get("fib_levels", [])) == 1,
          saved_output.get("structural_levels", {}).get("fib_levels"))
check("save_history called exactly once", mock_save_history.call_count == 1)
check("display called exactly once", mock_display.call_count == 1)
check("cascade progress file cleared after a successful run", get_cascade_status("BTCUSD") is None)
check("generate_cascade_charts called exactly once (mocked here — this test's fake flat "
      "OHLCV must never actually be rendered to the real charts/BTCUSD/ directory on disk)",
      mock_generate_charts.call_count == 1)
check("generate_per_scenario_charts called exactly once (mocked, same reason)",
      mock_generate_per_scenario_charts.call_count == 1)
check("generate_per_degree_charts called exactly once (mocked, same reason)",
      mock_generate_per_degree_charts.call_count == 1)
check("generate_interactive_chart called exactly once (mocked, same reason)",
      mock_generate_interactive_chart.call_count == 1)
check("export_wave_count_tree called exactly once (mocked, same reason)",
      mock_export_wave_count_tree.call_count == 1)


print("\n7. Fix A — normalize_wave_count_degrees coerces compound degree strings "
      "(exact strings from the real BTCUSD log)")
compound_cases = [
    ("Minor within Cycle", "Minor"),
    ("Minute within Minor within Cycle", "Minute"),
    ("Sub-Minute within Minute within Minor within Cycle", "Minute"),
]
for raw_degree, expected in compound_cases:
    out = {"scenarios": [{"wave_count": {"degree": raw_degree}}]}
    n = normalize_wave_count_degrees(out)
    check(f"'{raw_degree}' -> '{expected}'",
          n == 1 and out["scenarios"][0]["wave_count"]["degree"] == expected,
          out["scenarios"][0]["wave_count"]["degree"])

already_valid = {"scenarios": [{"wave_count": {"degree": "Minor"}}]}
check("already-canonical degree left untouched, not counted",
      normalize_wave_count_degrees(already_valid) == 0
      and already_valid["scenarios"][0]["wave_count"]["degree"] == "Minor")

no_match = {"scenarios": [{"wave_count": {"degree": "totally unrelated text"}}]}
check("no canonical token found -> left as-is, not counted",
      normalize_wave_count_degrees(no_match) == 0
      and no_match["scenarios"][0]["wave_count"]["degree"] == "totally unrelated text")

non_dict_wc = {"scenarios": [{"wave_count": "not a dict"}, {}]}
check("non-dict/missing wave_count doesn't crash", normalize_wave_count_degrees(non_dict_wc) == 0)

real_case = {"tier_narrative": "n", "structural_levels": {}, "scenarios": [{
    **SCENARIO_A,
    "wave_count": {"pattern_type": "Impulse", "degree": "Minute within Minor within Cycle",
                   "ew_rule_violations": "none"},
}]}
before = list(Draft7Validator(TIER_STEP_SCHEMA).iter_errors(real_case))
normalize_wave_count_degrees(real_case)
after = list(Draft7Validator(TIER_STEP_SCHEMA).iter_errors(real_case))
check("compound degree fails TIER_STEP_SCHEMA before normalization", len(before) == 1, before)
check("same object passes TIER_STEP_SCHEMA after normalization", len(after) == 0, after)


print("\n8. Fix B — cascade_store.py dedup guard for fib_levels (isolated from the "
      "orchestration mock above)")
progress_b = init_cascade_progress(
    "TESTFIBDEDUP", "swing", "runB", "full", 100.0,
    [("1M", None, None, None, None, True), ("1W", None, None, None, None, False)])
for tf in ("1M", "1W"):
    step_out = {
        "tier_narrative": f"n-{tf}",
        "dominant_frameworks_used": [],
        "structural_levels": {"fib_levels": [{"price": 123.45, "ratio": "0.618"},
                                               {"price": 200.0, "ratio": "0.5"}]},
        "scenarios": [SCENARIO_A],
    }
    progress_b = append_cascade_step("TESTFIBDEDUP", progress_b, tf, TF_TIER.get(tf, "mid"),
                                      step_out, f"h_{tf}", f"pk_{tf}", False, 0.01)
fib = progress_b["structural_levels"]["fib_levels"]
check("identical-price fib_levels across 2 steps dedupe to 2 total (not 4)", len(fib) == 2, fib)
check("distinct-price fib_levels both retained", {round(f["price"]) for f in fib} == {123, 200}, fib)
clear_cascade_progress("TESTFIBDEDUP")


print("\n9. Fix C — dedicated missing-field retry doesn't count against the normal "
      "correction budget")
check("_extract_missing_required_fields: pure missing-property errors -> field names",
      _extract_missing_required_fields(["<root>: 'tier_narrative' is a required property"])
      == ["tier_narrative"])
check("_extract_missing_required_fields: multiple missing fields",
      _extract_missing_required_fields([
          "<root>: 'tier_narrative' is a required property",
          "<root>: 'scenarios' is a required property"]) == ["tier_narrative", "scenarios"])
check("_extract_missing_required_fields: mixed with a non-required-property error -> None",
      _extract_missing_required_fields([
          "<root>: 'tier_narrative' is a required property",
          "scenarios: [] is too short"]) is None)
check("_extract_missing_required_fields: empty list -> None",
      _extract_missing_required_fields([]) is None)

missing_field_prompt = _build_missing_field_prompt(["tier_narrative"])
check("_build_missing_field_prompt names the field and says 'before anything else'",
      "tier_narrative" in missing_field_prompt and "before anything else" in missing_field_prompt.lower(),
      missing_field_prompt)

parse_fail_prompt = _build_correction_prompt(["JSON parse error: bad"], True)
check("Mechanism 1 fix: parse-failure correction prompt now asks to preserve unrelated fields",
      "preserving every field" in parse_fail_prompt, parse_fail_prompt)


def _usage():
    return {"input_tokens": 10, "output_tokens": 20, "cache_write_tokens": 0,
            "cache_read_tokens": 0, "cost": 0.001}


# Sequence: round 1 is missing tier_narrative ONLY (-> free retry, doesn't touch
# correction_round). Round 2 (after the free retry) has a DIFFERENT problem — empty
# scenarios, NOT a missing-required-field -> consumes the one real correction round
# (MAX_STEP_SCHEMA_CORRECTIONS=1). Round 3 is fully valid. This only succeeds in 3
# calls if the missing-field retry truly didn't eat the 1-round normal budget — under
# the old flat-budget design, round 2 would already be at the exhausted-budget branch
# and the function would have shipped the still-invalid (empty scenarios) output.
resp_missing_narrative = json.dumps({"structural_levels": {}, "scenarios": [SCENARIO_A]})
resp_empty_scenarios = json.dumps({"tier_narrative": "n", "structural_levels": {}, "scenarios": []})
resp_valid = json.dumps({"tier_narrative": "n", "structural_levels": {}, "scenarios": [SCENARIO_A]})

with patch("src.engine.claude.cli_complete", return_value=(resp_missing_narrative, _usage(), "sessX")), \
     patch("src.engine.claude.cli_resume",
           side_effect=[(resp_empty_scenarios, _usage(), "sessX"), (resp_valid, _usage(), "sessX")]), \
     patch("src.engine.claude.log_cost"):
    step_output, step_cost = call_claude_tier_step(
        {"cascade_step": {"timeframe": "1D"}}, "TESTSYM", "swing", "1D", False, False,
        [SCENARIO_A, SCENARIO_B])

check("missing-field-then-different-error sequence resolves to a fully valid output in "
      "3 calls, proving the free retry didn't consume the 1-round normal budget",
      step_output.get("tier_narrative") == "n" and step_output.get("scenarios") == [SCENARIO_A],
      step_output)


print("\n10. Stage 6 part 2 — historical_analysis.py's sweep_cache write-side extension "
      "(richer shape: analysis + scenarios_summary + key_levels, not just a bare string)")

from src.engine.cascade_store import merge_step_into_progress as _merge_step


def _fake_bt_ohlcv(ticker, period, interval):
    idx = pd.date_range("2020-01-01", periods=2000, freq="D")
    return pd.DataFrame({"Open": 100.0, "High": 105.0, "Low": 95.0, "Close": 102.0,
                          "Volume": 1000.0}, index=idx)


def _fake_run_cascade_steps(symbol, asset_info, steps, frames, price, sentiment,
                             prior, run_mode, chart_style, trigger, profile_name,
                             tf_cache, period_key_fn, progress, on_step_complete=None,
                             with_signals=True):
    total_cost = 0.0
    tf_hashes, tf_period_keys = {}, {}
    for i, (tf, *_rest) in enumerate(steps):
        step_output = {
            "tier_narrative": f"fake narrative for {tf} on this date",
            "dominant_frameworks_used": ["Elliott Wave"],
            "structural_levels": {"demand_zones": [
                {"price_low": 1, "price_high": 2, "type": "demand_zone", "timeframe": tf,
                 "formed_date": "2026-01-01"}]},
            "scenarios": [SCENARIO_A] if i == 0 else [
                {"scenario_id": "A", "status": "UNCHANGED", "probability_pct": 55}],
        }
        progress = _merge_step(progress, tf, TF_TIER.get(tf, "mid"), step_output,
                                f"hash_{tf}", f"pk_{tf}", False, 0.01)
        total_cost += 0.01
        tf_hashes[tf], tf_period_keys[tf] = f"hash_{tf}", f"pk_{tf}"
    # Mirrors the real run_cascade_steps(): a dedicated post-loop signals call,
    # no more cross_tf_coherence/signals bundled onto the last timeframe step.
    progress = apply_signals_step(progress, {"signals": [], "cross_tf_coherence": "aligned"}, 0.02)
    total_cost += 0.02
    return progress, total_cost, tf_hashes, tf_period_keys


sweep_cache_test: dict = {}
with patch("historical_analysis.fetch_ohlcv", side_effect=_fake_bt_ohlcv), \
     patch("historical_analysis.fetch_sentiment", return_value={}), \
     patch("historical_analysis.run_cascade_steps", side_effect=_fake_run_cascade_steps), \
     patch("historical_analysis.save_backtest_run"), \
     patch("historical_analysis.display"), \
     patch("historical_analysis.generate_telegram_message", return_value={"send": False}):
    import historical_analysis
    result = historical_analysis.run_historical_analysis(
        "BTCUSD", "2024-06-15", profile_name="swing",
        show_output=False, sweep_cache=sweep_cache_test)

check("run_historical_analysis returns a result with the mocked cascade wired in",
      result is not None and len(result.get("scenarios", [])) >= 1, result)

cacheable_tfs_swing = {tf for tf, _, _, _, _, cacheable in PROFILES["swing"] if cacheable}
check("sweep_cache gets an entry for every cacheable TF",
      cacheable_tfs_swing.issubset(sweep_cache_test.keys()), sweep_cache_test.keys())
if cacheable_tfs_swing:
    sample_tf = sorted(cacheable_tfs_swing)[0]
    entry = sweep_cache_test[sample_tf]
    check(f"sweep_cache[{sample_tf}] has the richer shape (period_key/analysis/"
          "scenarios_summary/key_levels), not just the old 2-key {period_key, analysis}",
          set(entry.keys()) == {"period_key", "analysis", "scenarios_summary", "key_levels"},
          entry.keys())
    check(f"sweep_cache[{sample_tf}]['analysis'] carries this TF's own narrative",
          sample_tf in entry["analysis"], entry["analysis"])
    check(f"sweep_cache[{sample_tf}]['scenarios_summary'] is non-empty (built from "
          "progress['scenarios'], not a bare string)",
          len(entry["scenarios_summary"]) >= 1, entry["scenarios_summary"])


print("\n11. wave_continuation — call_claude_tier_step() catches bad ext_ratio math "
      "in a scenario's wave_continuation and gets it fixed via a normal correction round")

wc_resp_bad = json.dumps({
    "tier_narrative": "n", "structural_levels": {},
    "scenarios": [{
        **SCENARIO_A,
        "wave_count": {
            "pattern_type": "Impulse", "degree": "Minute", "ew_rule_violations": "none",
            "wave_continuation": {
                "basis_wave_start_price": 100.0, "basis_wave_end_price": 200.0,
                "targets": [{"price": 999.0, "ext_ratio": "1.618"}],  # way off
                "invalidation_price": 100.0,
            },
        },
    }],
})
wc_resp_fixed = json.dumps({
    "tier_narrative": "n", "structural_levels": {},
    "scenarios": [{
        **SCENARIO_A,
        "wave_count": {
            "pattern_type": "Impulse", "degree": "Minute", "ew_rule_violations": "none",
            "wave_continuation": {
                "basis_wave_start_price": 100.0, "basis_wave_end_price": 200.0,
                "targets": [{"price": 261.8, "ext_ratio": "1.618"}],  # correct
                "invalidation_price": 100.0,
            },
        },
    }],
})

with patch("src.engine.claude.cli_complete", return_value=(wc_resp_bad, _usage(), "sessWC")), \
     patch("src.engine.claude.cli_resume", return_value=(wc_resp_fixed, _usage(), "sessWC")), \
     patch("src.engine.claude.log_cost"):
    wc_output, wc_cost = call_claude_tier_step(
        {"cascade_step": {"timeframe": "1D"}}, "TESTSYM", "swing", "1D", False, False, [])

check("bad wave_continuation math resolves to the corrected output via a normal "
      "correction round (not the missing-field free retry)",
      wc_output["scenarios"][0]["wave_count"]["wave_continuation"]["targets"][0]["price"] == 261.8,
      wc_output)


print("\n12. record_chart_pivots — snapshots each step's own wave_pivots for charting, "
      "keyed by timeframe, skips scenarios with no wave_pivots (e.g. UNCHANGED deltas)")

progress12 = init_cascade_progress("TESTSYM", "swing", "run12", "full", 100.0,
                                    [("1D", "1y", "1d", None, 40, False)])
check("chart_pivots seeded empty by init_cascade_progress", progress12["chart_pivots"] == {})

step_with_pivots = {
    "scenarios": [
        {**SCENARIO_A, "wave_count": {
            "pattern_type": "Impulse", "degree": "Minor", "ew_rule_violations": "none",
            "wave_pivots": [{"label": "0", "price": 100.0}, {"label": "1", "price": 110.0}],
        }},
        {"scenario_id": "B", "status": "UNCHANGED", "probability_pct": 40},  # no wave_count at all
    ],
}
progress12 = record_chart_pivots(progress12, "1D", step_with_pivots)
check("captures the scenario that has wave_pivots",
      progress12["chart_pivots"].get("1D", [{}])[0].get("scenario_id") == "A",
      progress12["chart_pivots"])
check("captured entry carries the pivots array through unchanged",
      progress12["chart_pivots"]["1D"][0]["pivots"] == step_with_pivots["scenarios"][0]["wave_count"]["wave_pivots"])
check("captured entry also carries the degree it was stated at (for by-degree charts)",
      progress12["chart_pivots"]["1D"][0]["degree"] == "Minor",
      progress12["chart_pivots"])
check("UNCHANGED scenario (no wave_count/wave_pivots) is silently skipped, not an entry",
      len(progress12["chart_pivots"]["1D"]) == 1)

progress12 = record_chart_pivots(progress12, "4H", {"scenarios": [{"scenario_id": "A", "status": "UNCHANGED"}]})
check("a step with zero wave_pivots anywhere doesn't create an empty key for that tf",
      "4H" not in progress12["chart_pivots"])

wc_pivot_schema_scenario = {
    **SCENARIO_A,
    "wave_count": {
        "pattern_type": "Impulse", "degree": "Minor", "ew_rule_violations": "none",
        "wave_pivots": [{"label": "0", "price": 100.0, "date": "2026-01-01"},
                         {"label": "1", "price": 110.5, "date": "2026-01-08"}],
    },
}
schema_errs = list(Draft7Validator(TIER_STEP_SCHEMA).iter_errors(
    {"tier_narrative": "n", "structural_levels": {}, "scenarios": [wc_pivot_schema_scenario]}))
check("TIER_STEP_SCHEMA accepts a scenario carrying wave_pivots (with the now-required date)",
      not schema_errs, schema_errs)

wc_pivot_missing_date = {
    **SCENARIO_A,
    "wave_count": {
        "pattern_type": "Impulse", "degree": "Minor", "ew_rule_violations": "none",
        "wave_pivots": [{"label": "0", "price": 100.0}],   # no date
    },
}
schema_errs_missing_date = list(Draft7Validator(TIER_STEP_SCHEMA).iter_errors(
    {"tier_narrative": "n", "structural_levels": {}, "scenarios": [wc_pivot_missing_date]}))
check("TIER_STEP_SCHEMA rejects a wave_pivot missing its now-required date "
      "(anchoring by price alone is exactly the ambiguity dates were added to fix)",
      len(schema_errs_missing_date) > 0, schema_errs_missing_date)


print("\n13. charts.py — _resolve_panel_scenarios fallback + _fits_panel_scale "
      "guards against plotting a coarser-degree pivot chain on a much tighter panel")

cp = {
    "3M": [{"scenario_id": "A", "pivots": [{"label": "0", "price": 2237.0}, {"label": "V", "price": 7793.68}]}],
    "1D": [{"scenario_id": "B", "pivots": [{"label": "3", "price": 7620.9}, {"label": "4", "price": 7313.92}]}],
}
tf_order13 = ["3M", "1M", "1W", "1D", "4H", "30m"]
resolved_30m = _resolve_panel_scenarios(cp, "30m", tf_order13)
check("scenario A (only ever seen at 3M) still resolves at 30m via backward fallback",
      resolved_30m.get("A", {}).get("source_tf") == "3M", resolved_30m)
check("scenario B (fresher at 1D) resolves from 1D, not further back",
      resolved_30m.get("B", {}).get("source_tf") == "1D", resolved_30m)
resolved_1d = _resolve_panel_scenarios(cp, "1D", tf_order13)
check("at 1D itself, scenario B uses its own 1D entry (not carried)",
      resolved_1d.get("B", {}).get("source_tf") == "1D")

check("Primary-degree span (2237->7793, carried onto a 30m panel) fails the fit check "
      "against a tight recent 30m range (~7650-7800)",
      not _fits_panel_scale([2237.0, 7793.68], panel_low=7650.0, panel_high=7800.0))
check("a genuinely 30m-scale pivot chain (~100pt span, inside the panel's own range) fits",
      _fits_panel_scale([7698.15, 7793.68], panel_low=7650.0, panel_high=7800.0))
check("fewer than 2 prices can't be judged -> treated as fitting (nothing to compare)",
      _fits_panel_scale([7793.68], panel_low=7650.0, panel_high=7800.0))
check("degenerate (zero-height) panel -> treated as fitting, not a false skip",
      _fits_panel_scale([2237.0, 7793.68], panel_low=100.0, panel_high=100.0))
check("real BTCUSD regression: a Supercycle-degree origin (~20000) carried onto a "
      "1D panel whose own real range is ~60000-80000 must be rejected (this exact case "
      "slipped past the earlier fixed-ratio check)",
      not _fits_panel_scale([21000.0, 65000.0], panel_low=60000.0, panel_high=80000.0))
check(f"boundary check: candle fraction exactly at _MIN_CANDLE_FRACTION ({_MIN_CANDLE_FRACTION}) still fits",
      _fits_panel_scale([0.0, 100.0 / _MIN_CANDLE_FRACTION], panel_low=0.0, panel_high=100.0))
check(f"boundary check: candle fraction just under _MIN_CANDLE_FRACTION ({_MIN_CANDLE_FRACTION}) does not fit",
      not _fits_panel_scale([0.0, 100.0 / _MIN_CANDLE_FRACTION + 1], panel_low=0.0, panel_high=100.0))


print("\n14. Cascade resume — load_resumable_progress detection (real bug: after burning "
      "6 Claude calls, the trailing signals-only call hit a quota error and the whole "
      "cascade had to restart from scratch, re-paying for all 6)")

RESUME_SYM = "TESTCASCADE"
resume_steps = [("3M", "10y", "1mo", "QE", 16, True), ("1M", "5y", "1mo", None, 24, True)]


def _fresh_resumable_progress():
    p = init_cascade_progress(RESUME_SYM, "swing", "resume-run-1", "full", 100.0, resume_steps)
    running = []
    for tf, *_rest in resume_steps:
        step_output = {
            "tier_narrative": f"n-{tf}", "dominant_frameworks_used": [],
            "structural_levels": {},
            "scenarios": [SCENARIO_A, SCENARIO_B] if not running else
                [{"scenario_id": "A", "status": "UNCHANGED", "probability_pct": 60}],
        }
        running = merge_cascade_scenarios(running, step_output["scenarios"], tf)
        entry = build_context_entry(tf, step_output, running)
        p = _merge_step(p, tf, TF_TIER.get(tf, "mid"), step_output, f"hash-{tf}", f"period-{tf}",
                         False, 0.5, context_entry=entry)
    return p


clear_cascade_progress(RESUME_SYM)
check("no progress file on disk -> not resumable",
      load_resumable_progress(RESUME_SYM, "swing", resume_steps) is None)

p = _fresh_resumable_progress()
p["status"] = "complete"
persist_cascade_progress(RESUME_SYM, p)
check("status=complete (run actually succeeded) -> not resumable",
      load_resumable_progress(RESUME_SYM, "swing", resume_steps) is None)

p = _fresh_resumable_progress()
p["status"] = "failed"
persist_cascade_progress(RESUME_SYM, p)
check("profile mismatch vs. what's being requested now -> not resumable",
      load_resumable_progress(RESUME_SYM, "position", resume_steps) is None)

p = _fresh_resumable_progress()
p["status"] = "failed"
p["next_timeframe"] = "1M"   # simulates a MID-cascade failure, not "only signals left"
persist_cascade_progress(RESUME_SYM, p)
check("next_timeframe != signals (failed mid-cascade, not on the trailing call) -> "
      "not resumable — a more general resume isn't supported",
      load_resumable_progress(RESUME_SYM, "swing", resume_steps) is None)

p = _fresh_resumable_progress()
p["status"] = "failed"
persist_cascade_progress(RESUME_SYM, p)
check("timeframe list mismatch (different steps requested than were completed) -> not resumable",
      load_resumable_progress(RESUME_SYM, "swing",
                               resume_steps + [("1W", "2y", "1wk", None, 40, False)]) is None)

p = _fresh_resumable_progress()
p["status"] = "failed"
p["context_entries"] = []   # simulates an OLD progress file predating context_entries
persist_cascade_progress(RESUME_SYM, p)
check("missing context_entries (pre-upgrade progress file, nothing to reconstruct "
      "the signals payload from) -> not resumable",
      load_resumable_progress(RESUME_SYM, "swing", resume_steps) is None)

p = _fresh_resumable_progress()
p["status"] = "failed"
p["error"] = "You're out of extra usage"
persist_cascade_progress(RESUME_SYM, p)
resumable = load_resumable_progress(RESUME_SYM, "swing", resume_steps)
check("happy path: every timeframe done, only the signals call failed -> resumable",
      resumable is not None and resumable["next_timeframe"] == "signals", resumable)
check("resumable progress carries the accumulated scenarios through",
      resumable is not None and {s["scenario_id"] for s in resumable["scenarios"]} == {"A", "B"},
      resumable.get("scenarios") if resumable else None)
check("resumable progress carries one context_entry per completed timeframe",
      resumable is not None and len(resumable["context_entries"]) == len(resume_steps))

clear_cascade_progress(RESUME_SYM)


print("\n   Orchestration-level: run_analysis_cascade actually SKIPS the per-timeframe "
      "loop and makes only the signals call when a resumable progress file exists on disk")

swing_steps = list(reversed(PROFILES["swing"]))
seed = init_cascade_progress("BTCUSD", "swing", "BTCUSD-seed-run", "full", 100.0, swing_steps)
seed_running = []
for i, (tf, *_rest) in enumerate(swing_steps):
    step_output = _fake_tf_step_output(tf, is_first=(i == 0))
    seed_running = merge_cascade_scenarios(seed_running, step_output["scenarios"], tf)
    entry = build_context_entry(tf, step_output, seed_running)
    seed = _merge_step(seed, tf, TF_TIER.get(tf, "mid"), step_output, f"hash-{tf}", f"period-{tf}",
                        False, 0.4, context_entry=entry)
seed["status"] = "failed"
seed["error"] = "You're out of extra usage · resets 4:50pm (Europe/Berlin)"
persist_cascade_progress("BTCUSD", seed)

call_log.clear()
signals_call_log.clear()

with patch("src.engine.orchestrate.fetch_all", return_value=_fake_frames()), \
     patch("src.engine.orchestrate.get_current_price", return_value=105.0), \
     patch("src.engine.orchestrate.fetch_sentiment", return_value={}), \
     patch("src.engine.orchestrate.fetch_crypto_derivatives", return_value={}), \
     patch("src.engine.orchestrate.load_prior",
           return_value={"last_run_id": None, "last_run_at": None, "theses": [], "active_signals": []}), \
     patch("src.engine.orchestrate.load_last_output", return_value=None), \
     patch("src.engine.orchestrate.save_run") as mock_save_run2, \
     patch("src.engine.orchestrate.save_history") as mock_save_history2, \
     patch("src.engine.orchestrate.display"), \
     patch("src.engine.orchestrate.update_health"), \
     patch("src.engine.orchestrate.generate_cascade_charts"), \
     patch("src.engine.orchestrate.generate_per_scenario_charts"), \
     patch("src.engine.orchestrate.generate_per_degree_charts"), \
     patch("src.engine.orchestrate.export_wave_count_tree"), \
     patch("src.engine.orchestrate.archive_cascade_progress"), \
     patch("src.engine.orchestrate.call_claude", side_effect=_fake_call_claude), \
     patch("src.engine.orchestrate.call_claude_tier_step", side_effect=_fake_call_claude_tier_step):
    resumed_cost = run_analysis_cascade("BTCUSD", profile_name="swing", trigger="manual", send_telegram=False)

check("resumed run returns a cost (didn't fail)", resumed_cost is not None, resumed_cost)
check("resumed run calls call_claude_tier_step ZERO times — the per-timeframe loop was "
      "genuinely skipped, not silently re-run at full cost",
      call_log == [], call_log)
check("resumed run still makes exactly one signals-only call",
      len(signals_call_log) == 1 and signals_call_log[0] == {"phase": "signals_only"},
      signals_call_log)
check("save_run called with the resumed scenarios intact (not lost/reset)",
      mock_save_run2.call_count == 1 and
      {s["scenario_id"] for s in mock_save_run2.call_args[0][1].get("scenarios", [])} == {"A", "B"},
      mock_save_run2.call_args[0][1].get("scenarios") if mock_save_run2.call_count == 1 else None)
check("resumed run's saved current_price is the FRESH price fetched now (105.0), not the "
      "seeded attempt's stale price (100.0) — entry/stop distances must reflect where the "
      "market actually is, not where it was when the original attempt started",
      mock_save_run2.call_count == 1 and mock_save_run2.call_args[0][1].get("current_price") == 105.0,
      mock_save_run2.call_args[0][1].get("current_price") if mock_save_run2.call_count == 1 else None)
check("cascade progress file cleared after the resumed run completes successfully",
      get_cascade_status("BTCUSD") is None)


print("\n15. charts.py — _resolve_render_tf must also check bar-span legibility, not just "
      "price containment (real bug: BTCUSD_A_Primary.png crammed 4 labels onto 1-2 candles "
      "at its native 1M scale, even though every price was technically in range)")

tf_order15 = ["3M", "1M", "1W", "1D", "4H", "30m"]

# A degree captured at 1M whose entire chain (a real Cycle-III-Primary-W3 case)
# formed within the last few weeks -- realistic bar shapes: two old, irrelevant
# 1M bars far below the target range, then a current 1M bar whose own Low/High
# happens to span the whole chain (since that's literally what a real monthly
# candle is: the min/max across every day in the month) -- so every pivot price
# is technically "contained" by that one bar, but they all map to THE SAME bar.
d1m_15 = pd.DataFrame({
    "Open":  [20000, 25000, 65000], "High": [22000, 28000, 77000],
    "Low":   [18000, 24000, 57700], "Close": [21000, 26000, 76000], "Volume": [1, 1, 1],
}, index=pd.date_range("2026-06-01", periods=3, freq="MS"))

# The SAME date range at 1D resolution: each pivot price now lands on a
# distinct daily bar, spread across the month -- genuinely legible.
d1d_15 = pd.DataFrame({
    "Open":  [57000, 60000, 62000, 65000, 70000, 76000],
    "High":  [58000, 61000, 63000, 67000, 71000, 77500],
    "Low":   [56500, 59500, 61500, 64500, 69500, 75500],
    "Close": [57500, 60500, 62500, 66500, 70500, 76900],
    "Volume": [1] * 6,
}, index=pd.date_range("2026-08-15", periods=6, freq="D"))

frames15 = {"1M": d1m_15, "1D": d1d_15}
entry15 = {"pivots": [
    {"label": "0", "price": 57747.77}, {"label": "1", "price": 66910.06},
    {"label": "2", "price": 62226.58}, {"label": "3", "price": 76966.35},
]}

check("sanity: the 4 pivots ARE priced within the 1M bar's own range (containment "
      "alone would wrongly call this tf usable)",
      all(d1m_15["Low"].min() <= p["price"] <= d1m_15["High"].max() for p in entry15["pivots"]))
check("sanity: but they collapse onto a single 1M bar -- fails the span check directly",
      not _spans_enough_bars(d1m_15, entry15["pivots"]))
check("sanity: the same chain DOES span multiple distinct bars at 1D",
      _spans_enough_bars(d1d_15, entry15["pivots"]))

render_tf15 = _resolve_render_tf("1M", entry15, frames15, tf_order15)
check("_resolve_render_tf does NOT settle for its native 1M scale once it fails "
      "legibility there, even though 1M passes containment",
      render_tf15 != "1M", render_tf15)
check("_resolve_render_tf climbs FINER to 1D instead (spreading the same tight "
      "cluster across more, narrower bars) rather than coarser (which would only "
      "make the cramming worse)",
      render_tf15 == "1D", render_tf15)

# Regression guard: the original coarser-only climb for a genuinely
# out-of-range chain (an old origin point) must still work exactly as before.
frames15b = {"3M": d1m_15, "1M": d1m_15, "1D": d1d_15}
old_origin_entry = {"pivots": [
    {"label": "0", "price": 20500.0},   # only the old, far-below-range 1M/3M bars contain this
    {"label": "1", "price": 76966.35},
]}
render_tf15b = _resolve_render_tf("1D", old_origin_entry, frames15b, tf_order15)
check("regression guard: a chain reaching outside 1D's range still climbs COARSER "
      "(to 1M/3M) as before -- the new finer-search pass doesn't override this",
      render_tf15b in ("1M", "3M"), render_tf15b)


print("\n16. charts.py — date-based pivot anchoring (_nearest_bar_idx_by_date / "
      "_pivot_in_panel) is preferred over nearest-price, which is genuinely "
      "ambiguous whenever a price level recurs at an unrelated date")

df16 = pd.DataFrame({
    "Open":  [100, 105, 100, 105], "High": [102, 108, 102, 108],
    "Low":   [98,  103, 98,  103], "Close": [101, 106, 101, 106],
    "Volume": [1, 1, 1, 1],
}, index=pd.date_range("2026-01-01", periods=4, freq="D"))
# bar0=Jan1 (98-102), bar1=Jan2 (103-108), bar2=Jan3 (98-102, SAME range as bar0),
# bar3=Jan4 (103-108, SAME range as bar1) -- a price level recurring at a later date.

check("nearest-BY-PRICE alone is genuinely ambiguous here: price 100 ties between "
      "bar0 (Jan1) and bar2 (Jan3, identical range) and always resolves to the "
      "FIRST (Jan1) -- exactly the failure mode dates are meant to fix",
      _nearest_bar_idx(df16, 100.0) == 0)
check("nearest-BY-DATE correctly picks bar2 (Jan3) when the pivot states that "
      "date, even though price-matching alone would have picked bar0",
      _nearest_bar_idx_by_date(df16, "2026-01-03") == 2)
check("a pivot with no date returns None from the date-anchor, not a guess "
      "(so the caller knows to fall back to price)",
      _nearest_bar_idx_by_date(df16, None) is None)
check("a pivot with an unparseable date also returns None",
      _nearest_bar_idx_by_date(df16, "not-a-real-date") is None)

xy16 = _pivots_to_xy(df16, [
    {"label": "0", "price": 100.0, "date": "2026-01-03"},
    {"label": "1", "price": 105.0, "date": "2026-01-04"},
])
check("_pivots_to_xy anchors by the STATED date, not price-proximity -- lands on "
      "bar2 (Jan3), not bar0 (Jan1), for the price-100 pivot",
      xy16[0][0] == 2, xy16)
check("_pivots_to_xy still advances chronologically for the second pivot (bar3, Jan4)",
      xy16[1][0] == 3, xy16)

xy16_nodate = _pivots_to_xy(df16, [{"label": "0", "price": 100.0}])
check("a pivot missing its date falls back to nearest-price anchoring (backward "
      "compatible with chart_pivots persisted before dates existed)",
      xy16_nodate[0][0] == 0, xy16_nodate)

check("_pivot_in_panel: a pivot with a date inside the panel's date range is "
      "contained even if its price is technically outside the panel's price "
      "range -- date is authoritative when present",
      _pivot_in_panel({"price": 9999.0, "date": "2026-01-02"}, df16))
check("_pivot_in_panel: a pivot with a date OUTSIDE the panel's range is not "
      "contained even if its price would fall inside the panel's price range",
      not _pivot_in_panel({"price": 100.0, "date": "2025-06-01"}, df16))
check("_pivot_in_panel: falls back to price-range containment when no date is given",
      _pivot_in_panel({"price": 100.0}, df16) and
      not _pivot_in_panel({"price": 9999.0}, df16))

# Regression guard: real OHLCV data (yfinance) comes back tz-AWARE (UTC);
# pd.Timestamp() on a pivot's plain date string is tz-NAIVE. Comparing them
# directly raises TypeError -- this crashed the first real end-to-end smoke
# test against actual BTCUSD frames despite df16 (tz-naive) passing cleanly.
df16_tz = df16.copy()
df16_tz.index = df16_tz.index.tz_localize("UTC")

check("_nearest_bar_idx_by_date doesn't crash on a tz-AWARE df index "
      "(matches real yfinance data) against a tz-naive pivot date",
      _nearest_bar_idx_by_date(df16_tz, "2026-01-03") == 2)
check("_pivot_in_panel doesn't crash on a tz-AWARE df index either",
      _pivot_in_panel({"price": 9999.0, "date": "2026-01-02"}, df16_tz))
xy16_tz = _pivots_to_xy(df16_tz, [{"label": "0", "price": 100.0, "date": "2026-01-03"}])
check("_pivots_to_xy against tz-aware real-shaped data still anchors by date "
      "correctly (bar2, Jan3), not price-proximity (which would pick bar0)",
      xy16_tz[0][0] == 2, xy16_tz)


print("\n17. interactive.py — data export + HTML generation for the interactive "
      "chart (Plotly-based, replaces the by_timeframe/by_degree PNG sprawl)")

from src.engine.interactive import (
    _frame_records, _scenario_traces_payload, _degree_tree_payload,
    export_interactive_chart_data, generate_interactive_chart, _PLOTLY_JS_PATH,
)

df17 = pd.DataFrame({
    "Open": [100, 105], "High": [102, 108], "Low": [98, 103], "Close": [101, 106], "Volume": [1000, 2000],
}, index=pd.date_range("2026-01-01", periods=2, freq="D", tz="UTC"))

records17 = _frame_records(df17)
check("_frame_records returns one dict per bar with all OHLCV fields",
      len(records17) == 2 and records17[0]["open"] == 100 and records17[0]["high"] == 102,
      records17)
check("_frame_records is NOT tail-truncated -- interactive charts show full "
      "history, unlike the static PNGs' _tail_df window",
      len(_frame_records(pd.concat([df17] * 100))) == 200)
check("_frame_records on empty/None df returns an empty list, not a crash",
      _frame_records(None) == [] and _frame_records(df17.iloc[:0]) == [])

entry17 = {
    "label": "Test scenario", "probability_pct": 55, "direction_bias": "BULLISH",
    "degree": "Minor", "source_tf": "1D",
    "pivots": [
        {"label": "0", "price": 100.0, "date": "2026-01-01"},
        {"label": "1", "price": 105.0},              # no date -- should be dropped
        {"label": "2", "price": None, "date": "2026-01-03"},  # no price -- should be dropped
        {"label": "3", "price": 108.0, "date": "2026-01-04"},
    ],
}
traces17 = _scenario_traces_payload(entry17)
check("_scenario_traces_payload keeps only pivots with BOTH price and date -- "
      "an interactive trace can't place a point without a real (x,y) coordinate",
      [p["label"] for p in traces17["pivots"]] == ["0", "3"], traces17)
check("_scenario_traces_payload passes through label/probability/degree/source_tf unchanged",
      traces17["degree"] == "Minor" and traces17["probability_pct"] == 55)

cp17 = {
    "3M": [{"scenario_id": "A", "label": "L", "probability_pct": 50, "direction_bias": "BULLISH",
            "degree": "Cycle", "pivots": [{"label": "0", "price": 100.0, "date": "2020-01-01"}]}],
    "1M": [{"scenario_id": "A", "label": "L", "probability_pct": 52, "direction_bias": "BULLISH",
            "degree": "Cycle", "pivots": [{"label": "0", "price": 100.0, "date": "2020-01-01"},
                                           {"label": "1", "price": 110.0, "date": "2021-01-01"}]}],
    "1W": [{"scenario_id": "A", "label": "L", "probability_pct": 55, "direction_bias": "BULLISH",
            "degree": "Primary", "pivots": [{"label": "i", "price": 105.0, "date": "2026-06-01"}]}],
}
tree17 = _degree_tree_payload(cp17, ["3M", "1M", "1W", "1D", "4H", "30m"])
check("_degree_tree_payload collapses consecutive SAME-degree cascade steps "
      "into ONE node (Cycle stated at both 3M and 1M -> 1 node, not 2)",
      len(tree17["A"]) == 2, tree17["A"])
check("...keeping the FINER (later) restatement's pivots for that collapsed node "
      "(1M's 2 pivots, not 3M's 1)",
      len(tree17["A"][0]["pivots"]) == 2, tree17["A"][0])
check("...and recording every timeframe that contributed to the collapsed node",
      tree17["A"][0]["timeframes"] == ["3M", "1M"], tree17["A"][0])
check("a genuinely different degree (Primary at 1W) becomes its own SEPARATE "
      "node, not merged into the Cycle node",
      tree17["A"][1]["degree"] == "Primary", tree17["A"][1])

frames17 = {tf: df17 for tf in ["3M", "1M", "1W", "1D", "4H", "30m"]}
sl17 = {"demand_zones": [{"price_low": 99, "price_high": 100, "timeframe": "1D"}], "supply_zones": []}
full17 = export_interactive_chart_data("TESTSYM", ["3M", "1M", "1W", "1D", "4H", "30m"], frames17, cp17, sl17)
check("export_interactive_chart_data top-level shape has every expected key",
      set(full17.keys()) == {"symbol", "tf_order", "frames", "scenarios_by_tf", "zones", "degree_tree"},
      full17.keys())
check("export_interactive_chart_data is fully JSON-serializable (no stray "
      "DataFrame/Timestamp objects leaking into the payload)",
      isinstance(json.dumps(full17), str))
check("zones are correctly scoped to their own timeframe (1D's demand zone "
      "doesn't leak onto 4H)",
      len(full17["zones"]["1D"]["demand_zones"]) == 1 and len(full17["zones"]["4H"]["demand_zones"]) == 0,
      full17["zones"])

check("vendored Plotly bundle exists on disk (interactive charts silently "
      "no-op without it -- this would be a packaging regression)",
      _PLOTLY_JS_PATH.exists(), _PLOTLY_JS_PATH)

out17 = generate_interactive_chart("TESTSYM", ["3M", "1M", "1W", "1D", "4H", "30m"], frames17, cp17, sl17)
check("generate_interactive_chart returns the output path and actually writes the file",
      out17 is not None and out17.exists(), out17)
if out17 is not None:
    html17 = out17.read_text()
    check("generated HTML starts with a real doctype", html17.startswith("<!doctype html>"))
    check("no leftover __TOKEN__ placeholders after substitution (a silent "
          "sign the .replace() chain missed one)",
          "__SYMBOL__" not in html17 and "__PLOTLY_JS__" not in html17
          and "__CHART_DATA_JSON__" not in html17 and "__COLORS_JSON__" not in html17,
          [t for t in ["__SYMBOL__", "__PLOTLY_JS__", "__CHART_DATA_JSON__", "__COLORS_JSON__"] if t in html17])
    check("the vendored Plotly library is actually embedded inline (page works "
          "offline) rather than loaded from a CDN <script src> tag -- note "
          "Plotly's own minified source harmlessly mentions cdn.plot.ly as an "
          "unused default config value (topojsonURL, for geo traces this page "
          "never renders), so check for the actual risk (an external script "
          "tag) instead of a blanket substring match",
          "Plotly.newPlot" in html17 and '<script src="http' not in html17
          and "<script src='http" not in html17)
    start17 = html17.index("const CHART_DATA = ") + len("const CHART_DATA = ")
    end17 = html17.index(";\nconst SCENARIO_COLORS")
    reparsed17 = json.loads(html17[start17:end17])
    check("the embedded CHART_DATA block is valid, re-parseable JSON matching "
          "what export_interactive_chart_data produced",
          reparsed17["symbol"] == "TESTSYM" and reparsed17["degree_tree"]["A"][0]["degree"] == "Cycle")
    out17.unlink()   # test artifact -- don't leave TESTSYM charts on disk
    out17.parent.rmdir()   # charts/TESTSYM/ only -- NOT charts/ itself, which holds real symbols


print("\n18. charts.py — relabel_scenario_label / load_chart_pivots_from_wave_count_tree "
      "(the relabel-scenario CLI command's underlying data layer, no LLM call)")

RELABEL_SYM = "TESTRELABEL"
cp18 = {
    "3M": [{"scenario_id": "A", "label": "Original label", "probability_pct": 60,
            "direction_bias": "BULLISH", "degree": "Cycle",
            "pivots": [{"label": "0", "price": 100.0, "date": "2020-01-01"}]}],
    "1D": [{"scenario_id": "A", "label": "Original label", "probability_pct": 65,
            "direction_bias": "BULLISH", "degree": "Minute",
            "pivots": [{"label": "i", "price": 110.0, "date": "2026-01-01"}]}],
}
tf_order18 = ["3M", "1M", "1W", "1D", "4H", "30m"]

check("relabel_scenario_label fails cleanly (False, no crash) when no "
      "wave_counts.json exists yet for this symbol",
      relabel_scenario_label(RELABEL_SYM, "A", "x") is False)

export_wave_count_tree(RELABEL_SYM, tf_order18, cp18)

check("relabel_scenario_label fails cleanly (False) for a scenario_id that "
      "doesn't exist in the file, without touching what IS there",
      relabel_scenario_label(RELABEL_SYM, "Z", "x") is False)

check("relabel_scenario_label succeeds (True) for a real scenario_id",
      relabel_scenario_label(RELABEL_SYM, "A", "New label") is True)

reloaded18 = json.loads(
    (CHARTS_ROOT / RELABEL_SYM / f"{RELABEL_SYM}_wave_counts.json").read_text())
check("the label is actually persisted to disk, not just returned",
      reloaded18["scenarios"]["A"]["label"] == "New label", reloaded18["scenarios"]["A"])
check("relabeling touches ONLY the label -- wave_counts/pivots/direction_bias "
      "for that scenario are byte-for-byte unchanged",
      len(reloaded18["scenarios"]["A"]["wave_counts"]) == 2 and
      reloaded18["scenarios"]["A"]["direction_bias"] == "BULLISH" and
      reloaded18["scenarios"]["A"]["wave_counts"][0]["pivots"][0]["price"] == 100.0,
      reloaded18["scenarios"]["A"])

reconstructed18 = load_chart_pivots_from_wave_count_tree(RELABEL_SYM)
check("load_chart_pivots_from_wave_count_tree reconstructs a chart_pivots dict "
      "keyed by timeframe, matching what was originally exported",
      reconstructed18 is not None and set(reconstructed18[0].keys()) == {"3M", "1D"},
      reconstructed18)
if reconstructed18 is not None:
    rebuilt_cp, rebuilt_tf_order = reconstructed18
    check("...and the RENAMED label carries through to every timeframe entry "
          "for that scenario (both 3M's and 1D's), not just the one that "
          "happened to be edited",
          rebuilt_cp["3M"][0]["label"] == "New label" and rebuilt_cp["1D"][0]["label"] == "New label",
          rebuilt_cp)
    check("...pivots/degree/probability_pct survive the round-trip unchanged",
          rebuilt_cp["3M"][0]["pivots"] == [{"label": "0", "price": 100.0, "date": "2020-01-01"}] and
          rebuilt_cp["1D"][0]["degree"] == "Minute" and rebuilt_cp["1D"][0]["probability_pct"] == 65,
          rebuilt_cp)
    check("tf_order round-trips unchanged too",
          rebuilt_tf_order == tf_order18, rebuilt_tf_order)

check("load_chart_pivots_from_wave_count_tree returns None (not a crash) for "
      "a symbol with no wave_counts.json at all",
      load_chart_pivots_from_wave_count_tree("NO_SUCH_SYMBOL_XYZ") is None)

# Cleanup -- don't leave TESTRELABEL charts on disk
_relabel_dir = CHARTS_ROOT / RELABEL_SYM
for f in _relabel_dir.iterdir():
    f.unlink()
_relabel_dir.rmdir()


print("\n19. Tier 1 — per-timeframe detail that the cascade used to destroy on its way down")

# ── 19a. wave_count_history: the coarse TF's own reading survives the finer TF ──
# The real bug: merge_cascade_scenarios dict-merges, so a finer timeframe's
# wave_count REPLACED the coarser one wholesale. record_chart_pivots() rescued
# pivots/degree/probability for charting and nothing else, so the weekly step's
# wave_position_detail / fibonacci_targets / wave_continuation for a scenario
# were simply gone from the finished run. Observed live on BTCUSD-20260826T2042:
# scenario A carried a wave_continuation at 1W and none at all by 1D.
WK = {"scenario_id": "A", "label": "Bull", "probability_pct": 58, "direction_bias": "BULLISH",
      "reasoning": "weekly read",
      "wave_count": {"pattern_type": "impulse", "degree": "Minor", "ew_rule_violations": "none",
                     "wave_position_detail": "W3 topped at 81,235",
                     "fibonacci_targets": ["W4 0.382 = 73,972"],
                     "wave_continuation": {"basis_wave_start_price": 62226.58,
                                            "basis_wave_end_price": 81235.03,
                                            "extending_probability_pct": 35,
                                            "targets": [{"price": 86000.0, "ext_ratio": 1.618}],
                                            "invalidation_price": 75624.95},
                     "wave_pivots": [{"label": "0", "price": 57747.77, "date": "2026-06-29"},
                                     {"label": "3", "price": 81235.03, "date": "2026-08-24"}]}}
DY = {"scenario_id": "A", "label": "Bull", "probability_pct": 62, "direction_bias": "BULLISH",
      "reasoning": "daily read",
      "wave_count": {"pattern_type": "impulse", "degree": "Minute", "ew_rule_violations": "none",
                     "wave_position_detail": "Minute (iv) shelf at 75,624.95",
                     "fibonacci_targets": ["W5 = 1.0xW1 from 76,749 = 85,911"],
                     "wave_pivots": [{"label": "0", "price": 57747.77, "date": "2026-07-01"},
                                     {"label": "(iii)", "price": 79463.71, "date": "2026-08-21"},
                                     {"label": "3", "price": 81235.03, "date": "2026-08-25"}]}}

hist_run = merge_cascade_scenarios([], [WK], "1W")
check("first full contribution seeds wave_count_history with one tagged entry",
      [h["timeframe"] for h in hist_run[0]["wave_count_history"]] == ["1W"],
      hist_run[0].get("wave_count_history"))

hist_run = merge_cascade_scenarios(hist_run, [DY], "1D")
A_hist = hist_run[0]["wave_count_history"]
check("second full contribution appends, in cascade order (coarse -> fine)",
      [h["timeframe"] for h in A_hist] == ["1W", "1D"], [h["timeframe"] for h in A_hist])
check("history preserves each timeframe's OWN degree (Minor at 1W, Minute at 1D)",
      [h["degree"] for h in A_hist] == ["Minor", "Minute"], [h["degree"] for h in A_hist])
check("the 1W reading's wave_continuation survives the 1D overwrite -- THE regression this fixes",
      A_hist[0]["wave_continuation"]["invalidation_price"] == 75624.95)
check("...and it is genuinely absent from the current wave_count, so history is the only copy",
      "wave_continuation" not in hist_run[0]["wave_count"])
check("the 1W reading's own fibonacci_targets survive too",
      A_hist[0]["fibonacci_targets"] == ["W4 0.382 = 73,972"])
check("the 1W reading's own wave_position_detail survives too",
      A_hist[0]["wave_position_detail"] == "W3 topped at 81,235")
check("wave_count still holds the LATEST reading (every existing consumer unaffected)",
      hist_run[0]["wave_count"]["degree"] == "Minute"
      and len(hist_run[0]["wave_count"]["wave_pivots"]) == 3)

unchanged_run = merge_cascade_scenarios(hist_run, [
    {"scenario_id": "A", "status": "UNCHANGED", "probability_pct": 60, "delta_note": "no change"}], "4H")
check("UNCHANGED appends nothing to history (it states no wave_count by definition)",
      [h["timeframe"] for h in unchanged_run[0]["wave_count_history"]] == ["1W", "1D"])
check("...but UNCHANGED still patches probability, as before",
      unchanged_run[0]["probability_pct"] == 60)

# aliasing: the merge must not mutate the caller's own list in place
_before = merge_cascade_scenarios([], [WK], "1W")
_snapshot = list(_before[0]["wave_count_history"])
_after = merge_cascade_scenarios(_before, [DY], "1D")
check("merging does not mutate the prior list in place (no shared-reference bleed)",
      _before[0]["wave_count_history"] == _snapshot and len(_after[0]["wave_count_history"]) == 2)

# deep copy: later mutation of the step output must not reach into history
DY_mut = copy.deepcopy(DY)
_m = merge_cascade_scenarios(merge_cascade_scenarios([], [WK], "1W"), [DY_mut], "1D")
DY_mut["wave_count"]["degree"] = "MUTATED"
check("history entries are deep-copied, not aliased to the step output",
      _m[0]["wave_count_history"][1]["degree"] == "Minute")

check("a full contribution with no wave_count at all appends nothing (no crash)",
      "wave_count_history" not in merge_cascade_scenarios(
          [], [{"scenario_id": "Z", "label": "z", "probability_pct": 5,
                "direction_bias": "NEUTRAL", "reasoning": "r"}], "1W")[0])

# ── 19b. narratives: two same-tier timeframes stay separable ──
# 1W and 1D BOTH map to tier "mid", so the tier rollup concatenates them into a
# single mid_tf_wave_read blob that could previously only be split back apart by
# guessing at the prose ("find the substring 'The 1D chart'").
WD_SYM = "TESTTIER1"
wd_steps = list(reversed(PROFILES["weekly_daily"]))
wd_prog = init_cascade_progress(WD_SYM, "weekly_daily", "run-tier1", "full", 78424.63, wd_steps)
for tf, *_r in wd_steps:
    wd_prog = merge_step_into_progress(
        wd_prog, tf, TF_TIER[tf],
        {"tier_narrative": f"the {tf} chart shows...", "dominant_frameworks_used": ["Elliott Wave"],
         "structural_levels": {}, "scenarios": []},
        f"h_{tf}", f"pk_{tf}", False, 0.5)

check("both mid-tier timeframes keep their own separate narrative entry",
      wd_prog["narratives"] == {"1W": "the 1W chart shows...", "1D": "the 1D chart shows..."},
      wd_prog.get("narratives"))
check("the lossy tier rollup is UNCHANGED (backward compat for display/telegram/schema)",
      "the 1W chart shows..." in wd_prog["market_structure_read"]["mid_tf_wave_read"]
      and "the 1D chart shows..." in wd_prog["market_structure_read"]["mid_tf_wave_read"])

wd_prog = apply_signals_step(wd_prog, {"signals": [], "cross_tf_coherence": "aligned"}, 0.7)
wd_final = assemble_final_output(wd_prog)
check("assemble_final_output surfaces narratives on the finished run",
      wd_final["narratives"]["1D"] == "the 1D chart shows...")

blank = init_cascade_progress("TESTTIER2", "weekly_daily", "r", "full", 1.0, wd_steps)
blank = merge_step_into_progress(blank, "1W", "mid",
                                  {"tier_narrative": "", "dominant_frameworks_used": [],
                                   "structural_levels": {}, "scenarios": []},
                                  "h", "pk", False, 0.0)
check("an empty narrative creates no key (no blank entries to filter downstream)",
      blank["narratives"] == {})

# a run assembled with the new keys must still satisfy the output contract
sch_prog = init_cascade_progress("TESTTIER3", "weekly_daily", "r3", "full", 100.0, wd_steps)
sch_run = []
for i, (tf, *_r) in enumerate(wd_steps):
    sc = [SCENARIO_A, SCENARIO_B] if i == 0 else [{"scenario_id": "A", "status": "UNCHANGED",
                                                   "probability_pct": 60}]
    sch_run = merge_cascade_scenarios(sch_run, sc, tf)
    sch_prog = merge_step_into_progress(
        sch_prog, tf, TF_TIER[tf],
        {"tier_narrative": f"n {tf}", "dominant_frameworks_used": ["Elliott Wave"],
         "structural_levels": {"demand_zones": [{"price_low": 1, "price_high": 2,
                                                  "type": "demand_zone", "timeframe": tf,
                                                  "formed_date": "2026-01-01"}],
                                "supply_zones": [], "swing_highs": [], "swing_lows": []},
         "scenarios": sc},
        f"h_{tf}", f"pk_{tf}", False, 0.1)
sch_prog["market_structure_read"]["highest_tf_wave_read"] = "n/a — no highest-tier step in this profile"
sch_prog = apply_signals_step(sch_prog, {"signals": [
    {"signal_id": "s1", "signal_type": "NO_TRADE", "trade_horizon": "swing", "direction": "LONG"}],
    "cross_tf_coherence": "aligned"}, 0.1)
sch_errs = validate_output_schema(assemble_final_output(sch_prog), "full")
check("wave_count_history + narratives still validate against FULL_OUTPUT_SCHEMA",
      sch_errs == [], sch_errs)

# delta mode: merged = {**prior_output}, so this run's narratives must be
# explicitly carried or a delta run republishes LAST run's per-timeframe text.
_dm = merge_delta_output(
    {"narratives": {"1W": "fresh weekly", "1D": "fresh daily"}, "scenarios": [], "run_id": "new"},
    {"narratives": {"1W": "stale weekly"}, "scenarios": [], "run_id": "old"})
check("a delta run publishes THIS run's narratives, not the prior run's",
      _dm["narratives"] == {"1W": "fresh weekly", "1D": "fresh daily"}, _dm.get("narratives"))
_dm2 = merge_delta_output({"scenarios": [], "run_id": "new"},
                          {"narratives": {"1W": "stale weekly"}, "scenarios": [], "run_id": "old"})
check("...and a delta with no narratives at all leaves the prior ones alone",
      _dm2["narratives"] == {"1W": "stale weekly"})

# ── 19c. archive_cascade_progress: success no longer destroys the audit trail ──
ARC_SYM = "TESTARCHIVE"
arc_prog = init_cascade_progress(ARC_SYM, "weekly_daily", "TESTARCHIVE-20260826T2042", "full",
                                  78424.63, wd_steps)
arc_prog = merge_step_into_progress(
    arc_prog, "1W", "mid",
    {"tier_narrative": "weekly narrative", "dominant_frameworks_used": ["Elliott Wave"],
     "structural_levels": {"demand_zones": [{"price_low": 69230, "price_high": 70588,
                                              "type": "demand_zone", "timeframe": "1W",
                                              "formed_date": "2026-08-03"}]},
     "scenarios": [WK]},
    "hash1w", "pk1w", False, 0.657773, context_entry={"timeframe": "1W", "scenarios_summary": []})
persist_cascade_progress(ARC_SYM, arc_prog)

arc_path = archive_cascade_progress(ARC_SYM, arc_prog)
check("archive_cascade_progress returns the path it wrote", arc_path is not None and arc_path.exists())
check("archive is named for the run_id, under _history/<SYM>/",
      arc_path.name == "TESTARCHIVE-20260826T2042_cascade.json"
      and arc_path.parent == HISTORY_DIR / ARC_SYM, str(arc_path))

archived = json.loads(arc_path.read_text())
check("archived run keeps the per-step audit trail assemble_final_output drops",
      archived["steps"][0]["data_hash"] == "hash1w"
      and archived["steps"][0]["cost_usd"] == 0.657773
      and archived["steps"][0]["period_key"] == "pk1w")
check("archived run keeps each step's OWN structural_levels_contributed",
      archived["steps"][0]["structural_levels_contributed"]["demand_zones"][0]["price_low"] == 69230)
check("archived run keeps the context_entries handed down the cascade",
      archived["context_entries"][0]["timeframe"] == "1W")
check("archived run keeps the per-timeframe narratives too",
      archived["narratives"]["1W"] == "weekly narrative")

clear_cascade_progress(ARC_SYM)
check("clearing the live progress file leaves the archive intact",
      get_cascade_status(ARC_SYM) is None and arc_path.exists())

check("archiving a non-serializable progress dict fails soft (never sinks a finished run)",
      archive_cascade_progress(ARC_SYM, {"run_id": "bad-run", "x": {1, 2, 3}}) is None)

arc_path.unlink()
for _leftover in (HISTORY_DIR / ARC_SYM).glob("*"):
    _leftover.unlink()
(HISTORY_DIR / ARC_SYM).rmdir()


def _tiny_frame():
    idx = pd.date_range("2026-01-01", periods=12, freq="D")
    return pd.DataFrame({"Open": 100.0, "High": 105.0, "Low": 95.0, "Close": 102.0,
                          "Volume": 1000.0}, index=idx)


def _save_run_store_keys():
    """The keys save_run() actually writes to _store/<SYM>.json — asserted
    rather than eyeballed so the delta-mode fix can't be silently undone by a
    later edit to that dict."""
    import inspect, re
    from src.engine import store as _store_mod
    src = inspect.getsource(_store_mod.save_run)
    block = src[src.index("store = {"):src.index("_store_path(symbol).write_text")]
    return set(re.findall(r'"([a-z_]+)":', block))


print("\n20. Surfacing the preserved per-timeframe readings + a reachable delta mode")

# ── 20a. wave_count_detail_index / _for ──
_scen = [{"scenario_id": "A", "wave_count_history": [
    {"timeframe": "1W", "degree": "Minor", "pattern_type": "Impulse",
     "wave_position_detail": "Minor W4 of a 5-wave impulse", "wave_completion_pct": 20,
     "fibonacci_targets": ["W4 0.382 = 73,972"], "ew_rule_violations": "none",
     "wave_continuation": {"invalidation_price": 75624.95, "targets": []}},
    {"timeframe": "1D", "degree": "Minute",
     "wave_position_detail": "1D subdivides the 1W Minor W3 leg"}]}]
idx = wave_count_detail_index(_scen)
check("detail index is keyed {scenario_id: {timeframe: entry}}",
      sorted(idx["A"]) == ["1D", "1W"])
d1w = wave_count_detail_for(idx, "A", "1W")
check("detail carries what chart_pivots always dropped",
      d1w["wave_position_detail"].startswith("Minor W4")
      and d1w["fibonacci_targets"] == ["W4 0.382 = 73,972"]
      and d1w["wave_continuation"]["invalidation_price"] == 75624.95)
check("each timeframe gets its OWN text, not the finest step's survivor",
      wave_count_detail_for(idx, "A", "1D")["wave_position_detail"]
      != d1w["wave_position_detail"])
check("absent keys are omitted rather than emitted as None",
      "wave_continuation" not in wave_count_detail_for(idx, "A", "1D"))
check("no history / no scenarios degrades to {} (pre-Tier-1 runs unaffected)",
      wave_count_detail_index(None) == {} and wave_count_detail_index([{"scenario_id": "Z"}]) == {}
      and wave_count_detail_for({}, "A", "1W") == {})

# ── 20b. export_wave_count_tree enrichment ──
TREE_SYM = "TESTDETAIL"
_pivots = {
    "1W": [{"scenario_id": "A", "label": "Bull", "direction_bias": "BULLISH", "degree": "Minor",
            "probability_pct": 58, "pivots": [{"label": "0", "price": 1.0, "date": "2026-01-01"}]}],
    "1D": [{"scenario_id": "A", "label": "Bull", "direction_bias": "BULLISH", "degree": "Minute",
            "probability_pct": 62, "pivots": [{"label": "0", "price": 1.0, "date": "2026-01-02"}]}],
}
_plain = json.loads(export_wave_count_tree(TREE_SYM, ["1W", "1D"], _pivots).read_text())
check("without scenarios the tree is byte-identical to before (pure opt-in)",
      all("wave_position_detail" not in w for w in _plain["scenarios"]["A"]["wave_counts"]))

_rich = json.loads(export_wave_count_tree(TREE_SYM, ["1W", "1D"], _pivots, _scen).read_text())
_by_tf = {w["timeframe"]: w for w in _rich["scenarios"]["A"]["wave_counts"]}
check("with scenarios each timeframe entry carries its own reading",
      _by_tf["1W"]["wave_position_detail"].startswith("Minor W4")
      and _by_tf["1D"]["wave_position_detail"].startswith("1D subdivides"))
check("enrichment is additive — pivots/degree/probability untouched",
      _by_tf["1W"]["degree"] == "Minor" and _by_tf["1W"]["probability_pct"] == 58
      and _by_tf["1D"]["pivots"] == _pivots["1D"][0]["pivots"])
check("the round-trip loader still reads an ENRICHED tree",
      load_chart_pivots_from_wave_count_tree(TREE_SYM)[1] == ["1W", "1D"])

# ── 20c. interactive degree tree carries the detail ──
_tree = _degree_tree_payload(_pivots, ["1W", "1D"], _scen)
check("each degree node carries its own detail block",
      _tree["A"][0]["detail"]["wave_position_detail"].startswith("Minor W4")
      and _tree["A"][1]["detail"]["wave_position_detail"].startswith("1D subdivides"))
check("degree-tree without scenarios still builds (detail simply empty)",
      _degree_tree_payload(_pivots, ["1W", "1D"])["A"][0]["detail"] == {})

# same-degree consecutive steps collapse into one node — it must keep a detail
_same = {"1W": _pivots["1W"], "1D": [{**_pivots["1D"][0], "degree": "Minor"}]}
_coll = _degree_tree_payload(_same, ["1W", "1D"], _scen)
check("a collapsed same-degree node keeps the finer step's detail",
      len(_coll["A"]) == 1 and _coll["A"][0]["timeframes"] == ["1W", "1D"]
      and _coll["A"][0]["detail"]["wave_position_detail"].startswith("1D subdivides"))

_html = generate_interactive_chart(
    TREE_SYM, ["1W", "1D"], {"1W": _tiny_frame(), "1D": _tiny_frame()},
    _pivots, {}, _scen)
check("interactive page still generates with the enriched payload", _html is not None)
if _html:
    _txt = _html.read_text()
    check("the per-degree reading is actually embedded in the page",
          "1D subdivides the 1W Minor W3 leg" in _txt)
    check("no undefined CSS var slipped into the new detail styles",
          "var(--panel)" not in _txt)

for _f in (CHARTS_ROOT / TREE_SYM).iterdir():
    _f.unlink()
(CHARTS_ROOT / TREE_SYM).rmdir()

# ── 20d. delta mode is reachable again ──
# An entry_zone is a LIMIT price, not spot. One pullback signal 12.9% below
# spot made every subsequent run read as a >3% move and forced FULL mode.
_recent = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
_prior_new = {"last_run_at": _recent, "last_price": 78479.79,
              "active_signals": [{"entry_zone": [69487.81, 73973.8]}]}
check("last_price is preferred over the entry-zone heuristic",
      _extract_prior_price(_prior_new) == 78479.79)
check("a flat market one hour later now correctly yields DELTA",
      detect_run_mode(_prior_new, 78500.0) == "delta",
      detect_run_mode(_prior_new, 78500.0))
check("...while a genuine >3% move still forces FULL",
      detect_run_mode(_prior_new, 85000.0) == "full")
_prior_old = {"last_run_at": _recent, "active_signals": [{"entry_zone": [69487.81, 73973.8]}]}
check("stores written before last_price fall back to the old behaviour unchanged",
      _extract_prior_price(_prior_old) == 69487.81
      and detect_run_mode(_prior_old, 78479.79) == "full")
check("a stale run is still FULL regardless of price",
      detect_run_mode({"last_run_at": "2020-01-01T00:00:00+00:00", "last_price": 78479.79},
                      78479.79) == "full")
check("save_run persists last_price from the run's own current_price",
      "last_price" in _save_run_store_keys())

def _fake_full_output():
    """A FULL_OUTPUT_SCHEMA-valid single-call output — must validate first time,
    or call_claude enters a correction round and reaches the unpatched
    cli_resume (i.e. a real CLI call) from inside the test."""
    return {
        "structural_levels": {
            "demand_zones": [{"price_low": 90.0, "price_high": 95.0, "type": "demand_zone",
                               "timeframe": "1W", "formed_date": "2026-01-01"}],
            "supply_zones": [], "swing_highs": [], "swing_lows": [],
        },
        "market_structure_read": {"highest_tf_wave_read": "hi",
                                   "dominant_frameworks_used": ["Elliott Wave"]},
        "scenarios": [copy.deepcopy(SCENARIO_A), copy.deepcopy(SCENARIO_B)],
        "signals": [{"signal_id": "s1", "signal_type": "NO_TRADE",
                      "trade_horizon": "swing", "direction": "LONG"}],
    }


print("\n21. system prompt / schema contradiction — the 100%-reproducible missing tier_narrative")

# system_prompt.md's OUTPUT FORMAT block spells out market_structure_read +
# scenarios + signals and has NO tier_narrative; TIER_STEP_SCHEMA requires
# tier_narrative and has no market_structure_read. Both were sent on every
# tier step, so the model followed the worked example: tier_narrative was
# missing from the first attempt of EVERY step (6/6 over three real runs).
_full = load_system_prompt()
_strip = load_system_prompt(include_output_format=False)
check("the contradiction is real: OUTPUT FORMAT never mentions tier_narrative",
      "## OUTPUT FORMAT" in _full and "tier_narrative" not in _full)
check("...while TIER_STEP_SCHEMA requires exactly that field",
      "tier_narrative" in TIER_STEP_SCHEMA["required"])
check("stripped prompt drops the OUTPUT FORMAT section", "## OUTPUT FORMAT" not in _strip)
check("...including the worked shape that was being copied",
      "mid_tf_wave_read" not in _strip and '"signals"' not in _strip)
check("every OTHER section survives intact",
      all(h in _strip for h in ("## CORE PRINCIPLES", "## MARKET STRUCTURE READ",
                                 "## SCENARIOS", "## SIGNALS",
                                 "## WHAT MAKES YOUR ANALYSIS GOOD", "## HARD RULES")))
check("the section AFTER the block is not swallowed by the strip",
      _strip.count("## HARD RULES") == 1 and _full.split("## HARD RULES")[1] == _strip.split("## HARD RULES")[1])
check("default stays inclusive — the legacy full path is untouched", load_system_prompt() == _full)
check("a prompt with no OUTPUT FORMAT section passes through unchanged",
      _strip_output_format("## A\nx\n## B\ny") == "## A\nx\n## B\ny")
check("a trailing OUTPUT FORMAT section (no following heading) is still removed",
      _strip_output_format("## A\nx\n## OUTPUT FORMAT\njunk") == "## A\nx\n")
check("the replacement instruction names the two fields that were being over-emitted",
      "market_structure_read" in _SHAPE_FROM_INSTRUCTIONS and "signals" in _SHAPE_FROM_INSTRUCTIONS)

_seen = {}
_orig_cli = None
def _capture_cli(prompt, system_prompt, **kw):
    _seen["system_prompt"] = system_prompt
    return json.dumps(_fake_tf_step_output("1W", True)), _usage(), "sess-21"

with patch("src.engine.claude.cli_complete", _capture_cli), \
     patch("src.engine.claude.log_cost"):
    call_claude_tier_step(
        {"output_instructions": {}}, "TESTSP", "weekly_daily", "1W", True, False, [])
check("call_claude_tier_step actually sends the STRIPPED prompt",
      "## OUTPUT FORMAT" not in _seen["system_prompt"], )
check("...and appends the shape-source instruction instead",
      "output_instructions" in _seen["system_prompt"]
      and "do NOT add `market_structure_read`" in _seen["system_prompt"])

_seen.clear()
def _capture_signals(prompt, system_prompt, **kw):
    _seen["system_prompt"] = system_prompt
    return json.dumps(_fake_signals_output()), _usage(), "sess-21b"
with patch("src.engine.claude.cli_complete", _capture_signals), \
     patch("src.engine.claude.log_cost"):
    call_claude({"current_price": 1.0}, "TESTSP", "weekly_daily", [], "full",
                schema=SIGNALS_ONLY_SCHEMA)
check("the dedicated signals call (schema override) is stripped too",
      "## OUTPUT FORMAT" not in _seen["system_prompt"])

_seen.clear()
def _capture_legacy(prompt, system_prompt, **kw):
    _seen["system_prompt"] = system_prompt
    return json.dumps(_fake_full_output()), _usage(), "sess-21c"
with patch("src.engine.claude.cli_complete", _capture_legacy), \
     patch("src.engine.claude.log_cost"):
    try:
        call_claude({"current_price": 1.0}, "TESTSP", "swing", [], "full")
    except Exception:
        pass
check("the legacy full path (no schema override) KEEPS the block — its shape IS that example",
      "## OUTPUT FORMAT" in _seen.get("system_prompt", ""))

print("\n22. Every REQUIRED schema field must be specified in the instructions that replaced "
      "the stripped OUTPUT FORMAT block")

# The real regression this guards (run BTCUSD-20260826T2216): stripping the
# system prompt's worked example removed the ONLY specification of pattern_type
# and ew_rule_violations -- both REQUIRED by _WAVE_COUNT, neither mentioned by
# any prose rule. The model fell back to mimicking prior_analysis's thesis shape
# (thesis_id / summary / status:'NEW') and every scenario failed validation.
_step_instr = _build_cascade_step_instructions("1W", "mid", True, False, 0, None)
_step_blob = json.dumps(_step_instr)
for _f in _WAVE_COUNT["required"]:
    check(f"tier-step instructions specify REQUIRED wave_count field '{_f}'",
          _f in _step_blob)
for _f in _SCENARIO_FULL["required"]:
    check(f"tier-step instructions specify REQUIRED scenario field '{_f}'", _f in _step_blob)
for _f in TIER_STEP_SCHEMA["required"]:
    check(f"tier-step instructions specify REQUIRED top-level field '{_f}'", _f in _step_blob)
check("the worked shape's top-level keys ARE exactly TIER_STEP_SCHEMA's shape",
      set(_step_instr["output_shape"]) == set(TIER_STEP_SCHEMA["properties"]),
      set(_step_instr["output_shape"]) ^ set(TIER_STEP_SCHEMA["properties"]))
check("the shape example itself validates against TIER_STEP_SCHEMA's own required list",
      all(k in _step_instr["output_shape"] for k in TIER_STEP_SCHEMA["required"]))
check("instructions explicitly rule out the prior_analysis keys the model copied",
      all(k in _step_blob for k in ("thesis_id", "summary", "confidence")))

_sig_instr = _build_signals_only_instructions()
_sig_blob = json.dumps(_sig_instr)
for _f in _SIGNAL["required"]:
    check(f"signals instructions specify REQUIRED signal field '{_f}'", _f in _sig_blob)
check("signals instructions state the closed direction enum",
      all(d in _sig_blob for d in _SIGNAL["properties"]["direction"]["enum"]))
check("...and explicitly rule out the invented 'FLAT' direction that failed validation",
      "FLAT" in _sig_blob)
check("signals worked shape covers both SIGNALS_ONLY_SCHEMA keys",
      set(_sig_instr["output_shape"]) == set(SIGNALS_ONLY_SCHEMA["properties"]),
      set(_sig_instr["output_shape"]) ^ set(SIGNALS_ONLY_SCHEMA["properties"]))

print("\n23. Scenario staleness + per-step contribution — reporting, not acting")

# Reproducible on both 6-timeframe runs (BTCUSD-20260826T2211, -20260827T0348):
# B (19%) and D (6-8%) were each stated once at 3M and never revisited, so ~a
# quarter of the probability mass reaching the signals call had been examined
# by exactly one call. Nothing in the output said so.
_TFS7 = ["3M", "1M", "1W", "1D", "4H", "30m", "signals"]
_sc = annotate_scenario_staleness([
    {"scenario_id": "A", "wave_count_history": [{"timeframe": t} for t in ("3M", "1W", "1D", "4H", "30m")]},
    {"scenario_id": "B", "wave_count_history": [{"timeframe": "3M"}]},
    {"scenario_id": "C", "wave_count_history": [{"timeframe": t} for t in ("3M", "1W", "4H")]},
    {"scenario_id": "N"},
], _TFS7)
_by = {x["scenario_id"]: x for x in _sc}
check("a scenario refined at the finest timeframe is 0 stale",
      _by["A"]["timeframes_since_refined"] == 0 and _by["A"]["last_refined_timeframe"] == "30m")
check("the real B case — stated once at 3M — reports 5 timeframes stale",
      _by["B"]["timeframes_since_refined"] == 5 and _by["B"]["last_refined_timeframe"] == "3M")
check("a mid-cascade refinement counts only the steps AFTER it",
      _by["C"]["timeframes_since_refined"] == 1 and _by["C"]["last_refined_timeframe"] == "4H")
check("'signals' is excluded — it is a synthesis phase, not a timeframe",
      _by["A"]["timeframes_since_refined"] == 0)
check("a scenario with no history at all reports None rather than crashing or faking 0",
      _by["N"]["last_refined_timeframe"] is None and _by["N"]["timeframes_since_refined"] is None)

# it must REPORT, never retire: the count itself is untouched
_orig = {"scenario_id": "B", "probability_pct": 19, "wave_count": {"degree": "Supercycle"},
         "wave_count_history": [{"timeframe": "3M"}]}
_after = annotate_scenario_staleness([copy.deepcopy(_orig)], _TFS7)[0]
check("annotating never drops or reweights a stale scenario (report-only)",
      _after["probability_pct"] == 19 and _after["wave_count"] == _orig["wave_count"]
      and len(_after["wave_count_history"]) == 1)

_st_prog = init_cascade_progress("TESTSTALE", "swing", "r-stale", "full", 100.0,
                                  list(reversed(PROFILES["swing"])))
_st_run = []
for i, (tf, *_r) in enumerate(reversed(PROFILES["swing"])):
    sc = [SCENARIO_A, SCENARIO_B] if i == 0 else [{"scenario_id": "A", "status": "UNCHANGED",
                                                    "probability_pct": 60}]
    _st_run = merge_cascade_scenarios(_st_run, sc, tf)
    _st_prog["scenarios"] = _st_run
    _st_prog = merge_step_into_progress(
        _st_prog, tf, TF_TIER[tf],
        {"tier_narrative": f"n {tf}", "dominant_frameworks_used": [], "structural_levels": {},
         "scenarios": sc}, "h", "pk", False, 0.1)
_st_prog = apply_signals_step(_st_prog, {"signals": [], "cross_tf_coherence": "aligned"}, 0.1)
_st_final = assemble_final_output(_st_prog)
_fb = {x["scenario_id"]: x for x in _st_final["scenarios"]}
check("assemble_final_output annotates staleness on the finished run",
      _fb["B"]["timeframes_since_refined"] == 5, _fb["B"].get("timeframes_since_refined"))
check("...and a scenario the later steps only marked UNCHANGED is stale too",
      _fb["A"]["timeframes_since_refined"] == 5, _fb["A"].get("timeframes_since_refined"))

# ── per-step contribution ──
_steps = {s["timeframe"]: s for s in _st_prog["steps"] if s["timeframe"] != "signals"}
check("the seeding step records the wave counts it contributed",
      _steps["3M"]["scenarios_contributed"] == 2 and _steps["3M"]["scenarios_unchanged"] == 0,
      (_steps["3M"]["scenarios_contributed"], _steps["3M"]["scenarios_unchanged"]))
check("an all-UNCHANGED step records ZERO contributed — the 1M case, now countable",
      _steps["1M"]["scenarios_contributed"] == 0 and _steps["1M"]["scenarios_unchanged"] == 1)
check("every timeframe step carries both counters",
      all("scenarios_contributed" in s and "scenarios_unchanged" in s for s in _steps.values()))
check("a full contribution WITHOUT a wave_count is not counted as one",
      merge_step_into_progress(
          init_cascade_progress("TESTC2", "swing", "r", "full", 1.0,
                                 list(reversed(PROFILES["swing"]))),
          "3M", "highest",
          {"tier_narrative": "n", "dominant_frameworks_used": [], "structural_levels": {},
           "scenarios": [{"scenario_id": "X", "label": "no count"}]},
          "h", "pk", False, 0.0)["steps"][0]["scenarios_contributed"] == 0)

# The two E2E blocks above drive the real run_analysis_cascade under the real
# "BTCUSD" symbol (resolve_symbol needs one). archive_cascade_progress is mocked
# there so they cannot drop fixture archives into the genuine _history/BTCUSD/;
# this asserts it, because the pollution is invisible until someone reads the
# archive directory and finds "Bull"/"Bear" runs mixed in with real analysis.
_fixture_archives = [
    f for f in (HISTORY_DIR / "BTCUSD").glob("*_cascade.json")
    if {s.get("label") for s in json.loads(f.read_text()).get("scenarios", [])} <= {"Bull", "Bear"}
] if (HISTORY_DIR / "BTCUSD").exists() else []
check("the E2E runs leave no fixture archives in the real _history/BTCUSD/",
      not _fixture_archives, [f.name for f in _fixture_archives])

# Same class of invisible pollution, different store: every call_claude path logs
# cost, so any check driving one without patching log_cost writes a fake row into
# the real _store/_cost_log.jsonl. Gitignored, so it never shows up as a dirty
# tree -- it just quietly inflates print_cost_summary with a "TESTSP" line.
_cost_log_now = len(COST_LOG.read_text().splitlines()) if COST_LOG.exists() else 0
check("the tests append nothing to the real _store/_cost_log.jsonl",
      _cost_log_now == _COST_LOG_LINES_AT_START,
      f"grew by {_cost_log_now - _COST_LOG_LINES_AT_START} row(s) -- "
      "a call_claude* check is missing patch('src.engine.claude.log_cost')")

print("\n23. Signal/scenario coherence — recorded, suppressed only at presentation")

from src.engine.validation import annotate_lead_coherence, _lead_direction
from src.engine.telegram import generate_telegram_message

def _out(lead_bias, lead_p, sig_dirs, other=None):
    scen = [{"scenario_id": "A", "probability_pct": lead_p, "direction_bias": lead_bias,
             "label": "lead"}]
    if other:
        scen.append({"scenario_id": "B", "probability_pct": other[1],
                     "direction_bias": other[0], "label": "other"})
    return {"asset": "BTCUSD", "current_price": 100.0, "scenarios": scen,
            "signals": [{"signal_id": f"S{i}", "signal_type": "NEW", "direction": d,
                         "trade_horizon": "swing", "entry_zone": [99, 100],
                         "stop_loss": 98, "targets": [110]}
                        for i, d in enumerate(sig_dirs)]}

o = annotate_lead_coherence(_out("BULLISH", 64, ["LONG", "SHORT"]))
check("a signal opposing the lead scenario is flagged",
      o["signals"][1]["contradicts_lead_scenario"] is True)
check("...and one agreeing with it is not",
      o["signals"][0]["contradicts_lead_scenario"] is False)
check("the lead is the HIGHEST-probability scenario, not the first",
      _lead_direction({"scenarios": [{"direction_bias": "BULLISH", "probability_pct": 20},
                                     {"direction_bias": "BEARISH", "probability_pct": 70}]})
      == "BEARISH")
check("a NEUTRAL lead makes nothing contradictory",
      annotate_lead_coherence(_out("NEUTRAL", 55, ["LONG", "SHORT"]))
      ["signals"][1]["contradicts_lead_scenario"] is False)

# The whole design rests on this: suppression must not delete the evidence that
# decides whether suppressing was right. Marking them NO_TRADE would drop them
# from trades.jsonl (src/engine/history.py only records NEW/UPDATE).
_sup = annotate_lead_coherence(_out("BULLISH", 64, ["LONG", "SHORT"]))
check("a suppressed signal keeps signal_type NEW so it still reaches trades.jsonl",
      all(s["signal_type"] == "NEW" for s in _sup["signals"]),
      [s["signal_type"] for s in _sup["signals"]])
check("...and stays in output['signals'] rather than being removed",
      len(_sup["signals"]) == 2)

# The message renders directions and levels, not signal_ids — so assert on the
# rendered SHORT/LONG blocks.
_msg = generate_telegram_message(_sup).get("text", "")
check("the telegram message drops the contradicting signal",
      "SHORT" not in _msg, _msg[:220])
check("...while keeping the aligned one", "LONG" in _msg, _msg[:220])
check("suppressing every signal stops the message entirely rather than sending an empty one",
      generate_telegram_message(
          annotate_lead_coherence(_out("BULLISH", 64, ["SHORT"]))).get("send") is False)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
