"""
src/engine/payload.py — Build the payload dict sent to Claude
"""

import pandas as pd

from ..config import (
    MIN_RR, RR_TOLERANCE,
    ENTRY_AT_PRICE_THRESHOLD_PCT,
    SMC_ENTRY_MODELS, EW_INVALIDATION_RULES,
    STRUCTURAL_LEVEL_TYPES, TF_TIER,
)
from ..data import ohlcv_hash, df_to_ohlcv_csv
from .store import load_tf_cache
from .delta import detect_run_mode
from .period_cache import live_period_key

def build_payload(
    symbol: str,
    asset_info: dict,
    frames: dict[str, pd.DataFrame],
    price: float,
    sentiment: dict,
    prior: dict,
    chart_style: str,
    profile_name: str,
    profile: list,
    trigger: str = "manual",
) -> tuple[dict, int, list[str], dict[str, str], str, dict[str, str]]:

    charts = []
    cached_tfs: list[str] = []
    tf_hashes: dict[str, str] = {}
    tf_period_keys: dict[str, str] = {}

    tf_cache = load_tf_cache(symbol)
    run_mode = detect_run_mode(prior, price)

    for tf, _, _, _, text_rows, cacheable in profile:
        df = frames[tf]
        data_hash = ohlcv_hash(df)
        tf_hashes[tf] = data_hash

        cur_period_key = live_period_key(tf, df) if cacheable else ""
        tf_period_keys[tf] = cur_period_key

        cached = tf_cache.get(tf)
        if (cacheable and cached and cur_period_key
                and cached.get("period_key") == cur_period_key
                and cached.get("analysis")):
            charts.append({
                "timeframe": tf,
                "format": "cached_analysis",
                "data_hash": data_hash,
                "period_key": cur_period_key,
                "bars_in_source": len(df),
                "last_close": round(float(df["Close"].iloc[-1]), 2),
                "cached_at": cached["cached_at"],
                "prior_analysis": cached["analysis"][:600],
                "prior_scenarios": cached.get("scenarios_summary", []),
                "note": (f"No new {tf} period has started since the last analysis "
                         f"({cached.get('period_key')}). Re-use or refine your prior analysis."),
            })
            cached_tfs.append(tf)
            continue

        ohlcv_text = df_to_ohlcv_csv(df, text_rows)
        charts.append({
            "timeframe": tf, "format": "ohlcv",
            "data": ohlcv_text, "bars": len(df.tail(text_rows)),
        })

    output_instructions = _build_output_instructions(run_mode, asset_info)

    payload = {
        "asset": asset_info["display"],
        "asset_type": asset_info["type"],
        "run_trigger": trigger,
        "run_mode": run_mode,
        "output_instructions": output_instructions,
        "data_format": "OHLCV (Date, Open, High, Low, Close, Volume)",
        "current_price": price,
        "profile": profile_name,
        "charts": charts,
        "sentiment_data": sentiment,
        "prior_analysis": prior,
    }

    return payload, 0, cached_tfs, tf_hashes, run_mode, tf_period_keys

def _risk_reward_rule() -> dict:
    """The reward-to-risk rule and the order of prices, as the model is told
    them, in the full analysis and in the cascade's signals step alike. The
    checks themselves are src/engine/validation.py's final_check, on the
    final prices. Part of the model instructions: a change here needs a new
    PROMPT_VERSION (src/config.py)."""
    return {
        "minimum_rr": MIN_RR,
        "instruction": (
            f"EVERY signal MUST have risk:reward >= {MIN_RR}, measured from the middle "
            f"of the entry zone: risk = distance from the zone middle to the stop, "
            f"reward = distance from the zone middle to the average of the targets. "
            f"I WILL VALIDATE it on the final prices, after I recalculate Elliott wave "
            f"entries and the stop from the wave invalidation: below {MIN_RR} = rejected. "
            f"A stated risk_reward more than {RR_TOLERANCE} away from mine = replaced by mine."
        ),
        "price_order": (
            "LONG: stop < entry zone low <= entry zone high < every target. "
            "SHORT: stop > entry zone high >= entry zone low > every target. "
            "No entry (an end of the entry zone or an entry level) at or beyond the "
            "wave invalidation. A signal that breaks this order = rejected."
        ),
    }


def _structural_levels_instructions(scope_note: str | None = None) -> dict:
    """Shared structural_levels instruction block — used by both the combined
    (legacy) output instructions and each cascade step's instructions, so the
    schema/rules text never has to be kept in sync in two places."""
    instruction = (
        "Output ALL key structural levels identified from the OHLCV data. "
        "Every level MUST reference specific candle dates and prices. "
        "Entry zones in signals MUST reference one of these levels."
    )
    if scope_note:
        instruction += " " + scope_note
    return {
        "instruction": instruction,
        "schema": {
            "demand_zones": [{"price_low": "exact", "price_high": "exact", "type": "demand_zone",
                "source": "order_block|fvg_retest|accumulation", "timeframe": "TF",
                "formed_date": "date", "description": "brief", "tested_count": "int"}],
            "supply_zones": [{"price_low": "exact", "price_high": "exact", "type": "supply_zone",
                "source": "order_block|fvg_retest|distribution", "timeframe": "TF",
                "formed_date": "date", "description": "brief", "tested_count": "int"}],
            "fvg_bullish": [{"price_low": "candle1 high", "price_high": "candle3 low",
                "type": "fvg_bullish", "timeframe": "TF", "formed_date": "date", "filled": "bool"}],
            "fvg_bearish": [{"price_low": "candle3 high", "price_high": "candle1 low",
                "type": "fvg_bearish", "timeframe": "TF", "formed_date": "date", "filled": "bool"}],
            "swing_highs": [{"price": "exact", "type": "swing_high", "timeframe": "TF",
                "date": "date", "significance": "minor|intermediate|major"}],
            "swing_lows": [{"price": "exact", "type": "swing_low", "timeframe": "TF",
                "date": "date", "significance": "minor|intermediate|major"}],
            "fib_levels": [{"price": "calculated", "type": "fib_level",
                "ratio": "0.382|0.5|0.618|0.786|1.0|1.618",
                "of_move": "low to high", "direction": "retrace|extension"}],
            "consolidation_ranges": [{"price_low": "low", "price_high": "high",
                "type": "consolidation_range", "timeframe": "TF",
                "start_date": "date", "end_date": "date", "bars": "int"}],
            "equal_highs": [{"price": "exact", "type": "equal_highs", "timeframe": "TF",
                "count": "int", "description": "brief"}],
            "equal_lows": [{"price": "exact", "type": "equal_lows", "timeframe": "TF",
                "count": "int", "description": "brief"}],
        },
        "rules": [
            "Output at LEAST 3 demand zones and 3 supply zones across timeframes.",
            "Output up to 8 of the most structurally significant swing highs and up to 8 swing lows — "
            "prioritize the most recent and most significant, do not exhaustively list every minor pivot.",
            "Output up to 5 unfilled bullish FVGs and up to 5 unfilled bearish FVGs — "
            "prioritize the most recent/largest, not every gap on every timeframe.",
            "Fib levels: key retraces of the LARGEST recent impulse AND the confirmation-TF impulse.",
            "Every price MUST be exact from the OHLCV data, not rounded.",
        ],
    }


def _build_output_instructions(run_mode: str, asset_info: dict | None = None) -> dict:
    base = {
        "output_sections": (
            "structural_levels + market_structure_read + scenarios + signals. "
            "No prior_thesis_review, no key_watch_levels, no telegram_message, no sentiment_read."
        ),
        "market_structure_detail": (
            "DEEPLY detailed multi-sentence narratives per timeframe tier. "
            "Reference specific bars by date/time, price levels, volume figures."
        ),
        "scenario_reasoning_target_words": "150-300 words per scenario.",

        # ── Structural levels ──
        "structural_levels": _structural_levels_instructions(),

        # ── R:R and entry zone ──
        "risk_reward_rule": _risk_reward_rule(),
        "entry_zone_rules": {
            "instruction": (
                "Entry zones MUST be derived from structural levels — NOT from current price. "
                "Include 'entry_zone_reference' in entry_trigger stating WHICH structural level. "
                "If no structural zone is near current price, output NO_TRADE. "
                "NEVER set entry_zone as current_price ± buffer."
            ),
            "validation": (
                "I verify entry zones against structural_levels. "
                f"If within {ENTRY_AT_PRICE_THRESHOLD_PCT}% of current price AND no structural ref, "
                "the signal is auto-rejected."
            ),
        },

        # ── Signal format ──
        "signal_horizons": {
            "horizons": ["swing", "intraday"],
            "swing": {"confirmation_tf": ["4H", "1H"], "validity": "Xd (7d-30d)"},
            "intraday": {"confirmation_tf": ["1H", "30m"], "validity": "Xh (8h-48h)"},
            "rules": [
                "Output at least one signal per horizon. NO_TRADE if no setup.",
                "Do NOT duplicate same trade across horizons.",
                "Include trade_context: 'trend_following' or 'counter_trend'.",
                "Confirmation TF = one step below analysis TF.",
                "For EW count-based entries, include the primary count description "
                "in the signal's wave_label field.",
                "Include the alternate count in confirmation_levels.alternate_count_description.",
                "For EW entries, entry_zone should span the full range of entry_levels prices.",
                "For EW entries, stop_loss MUST equal wave_invalidation_price (+ buffer).",
                "trade_management should describe: "
                "(1) where to move stop after first target, "
                "(2) the alternate count caution level and what to do there, "
                "(3) partial exit sizes at each target.",
            ],
            "required_signal_fields": [
                "signal_id", "signal_type", "trade_horizon", "trade_context",
                "direction", "scenario_ref", "wave_label", "entry_zone",
                "stop_loss", "targets", "risk_reward", "confidence",
                "entry_trigger", "validity", "trade_management",
            ],
        },
        "fibonacci_targets_format": (
            "Array of numbers, OR — for EW models only — objects "
            "{price, ext_ratio} for Fibonacci-extension targets (see entry_trigger_format)."
        ),

        # ── Entry trigger format (EW + SMC combined) ──
        "entry_trigger_format": _build_entry_trigger_instructions(asset_info),
    }

    if run_mode == "delta":
        base["delta_rules"] = {
            "structural_levels": "Update changed levels only. Carry forward unchanged.",
            "market_structure_read": "OMIT unless changed. Output structure_update if lowest TF changed.",
            "scenarios": "UNCHANGED: {scenario_id, status:UNCHANGED, probability_pct, delta_note}. CHANGED: full.",
            "signals": "Output both horizons. NO_TRADE if no setup.",
        }

    return base

def _build_entry_trigger_instructions(asset_info: dict | None = None) -> dict:
    """
    Build entry trigger instructions.
    EW models are preferred; SMC models remain available as fallback.
    """
    return {
        "instruction": (
            "Select an entry model. EW count-based models are PREFERRED for signals "
            "with clear Elliott Wave structure. SMC models are available as fallback "
            "when the wave count is ambiguous. "
            "For EW models: provide wave invalidation level and entry limit prices "
            "based on Fibonacci retracements. NO candle confirmation needed — "
            "the count IS the confirmation. Stop MUST be at a wave-rule invalidation, "
            "not an arbitrary technical level."
        ),
        "philosophy": (
            "Trust the count. Entries are limit orders at Fib retrace levels. "
            "Stops are wave-rule invalidations. If the stop hits, the count was wrong, "
            "not 'the trade didn't work' — you learn something. "
            "For every trade, define the alternate count and the price level where "
            "the alternate becomes more probable than the primary."
        ),
        "confirmation_timeframe_rule": (
            "For EW entries: NOT USED (price-based, not candle-based). "
            "Set confirmation_timeframe to the wave's timeframe for display only. "
            "For SMC entries: one TF below the analysis TF."
        ),

        # ── EW Models (preferred) ──
        "ew_entry_models": {
            "ew_count_fib_retrace": {
                "description": (
                    "Multiple limit entries at Fibonacci retrace levels of active wave. "
                    "Best R:R. Use when the count is clear and you can identify "
                    "the exact wave boundaries for Fib calculation."
                ),
                "required_levels": [
                    "wave_invalidation_price",
                    "wave_invalidation_rule",
                    "active_wave_start_price",
                    "active_wave_end_price",
                    "active_wave_label",
                    "entry_levels",
                ],
                "entry_levels_format": [
                    {
                        "price": "exact fib retrace price (hint — I recalculate from wave + ratio)",
                        "fib_ratio": "0.382 | 0.5 | 0.618 | 0.786 | at_market",
                        "size_pct": "fraction of total position (must sum to 1.0)",
                    }
                ],
            },
            "ew_count_at_market": {
                "description": (
                    "Single entry at current price. Use when the count places "
                    "us deep in a corrective wave that's nearly complete, "
                    "or when waiting risks missing the move."
                ),
                "required_levels": [
                    "wave_invalidation_price",
                    "wave_invalidation_rule",
                    "active_wave_label",
                ],
            },
            "ew_count_break_confirm": {
                "description": (
                    "Wait for price to break a key level confirming the next wave. "
                    "More conservative — enters later for higher conviction. "
                    "Use when the count could still go either way."
                ),
                "required_levels": [
                    "wave_invalidation_price",
                    "wave_invalidation_rule",
                    "active_wave_label",
                    "break_level",
                    "break_direction",
                ],
            },
        },

        # ── SMC Models (fallback) ──
        "smc_entry_models": {
            name: {"description": m["description"],
                   "required_levels": m["required_levels"],
                   "optional_levels": m.get("optional_levels", [])}
            for name, m in SMC_ENTRY_MODELS.items()
        },

        # ── EW invalidation rules reference ──
        "ew_invalidation_rules": EW_INVALIDATION_RULES,

        # ── Combined schema ──
        "entry_trigger_schema": {
            "type": "ew_count | confirmation | reversal",
            "description": "text describing the wave position / entry logic",
            "entry_model": (
                "ew_count_fib_retrace | ew_count_at_market | ew_count_break_confirm | "
                "model_1_poi_mss_fvg | model_3_poi_mss_fvg_ote | model_4_box"
            ),
            "confirmation_timeframe": "4H|1H|30m (wave TF for EW, confirm TF for SMC)",
            "entry_zone_reference": "which structural level / wave boundary",
            "confirmation_levels": {
                "note": "Fields depend on model. EW fields below, SMC fields as before.",
                "wave_invalidation_price": "price where count is wrong (hard stop)",
                "wave_invalidation_rule": "which EW rule (e.g. wave_iv_cannot_enter_wave_i)",
                "active_wave_start_price": (
                    "origin of the COMPLETED wave being RETRACED (e.g. Wave 1) — "
                    "never the pullback wave now forming (e.g. Wave 2)"
                ),
                "active_wave_end_price": "terminus of that SAME completed wave — where the pullback began",
                "active_wave_projection_origin_price": (
                    "OPTIONAL, defaults to active_wave_start_price. I recalculate every "
                    "target that carries an ext_ratio as: target = "
                    "active_wave_projection_origin_price + (active_wave_end_price - "
                    "active_wave_start_price) × ext_ratio. Set this whenever you project "
                    "the active wave's LENGTH from a different price than its own start — "
                    "the standard 'wave 5 equals wave 1, measured from the wave 4 low' is "
                    "exactly that: active_wave_* describe wave 1, and this is the wave 4 "
                    "low. Leave it out when the projection runs from the active wave's own "
                    "start. Setting it correctly is strongly preferred over dropping "
                    "ext_ratio, which silently forfeits the arithmetic check."
                ),
                "active_wave_label": (
                    "label of the completed wave being retraced, e.g. 'Minor Wave 1' — "
                    "NOT the retracement wave itself"
                ),
                "wave_degree": "Subminuette | Minuette | Minute | Minor | Intermediate | Primary | Cycle | Supercycle",
                "entry_levels": [
                    {"price": "fib retrace price", "fib_ratio": "0.5", "size_pct": 0.33}
                ],
                "alternate_count_caution_price": "where alternate gains probability",
                "alternate_count_description": "what the alternate count is",
                "break_level": "(ew_count_break_confirm only) price to break",
                "break_direction": "(ew_count_break_confirm only) above | below",
            },
            "invalidation_before_entry": {
                "price": "same as wave_invalidation_price for EW",
                "condition": "close_above | close_below",
                "description": "EW rule / setup condition that kills the trade",
            },
        },

        # ── Level selection rules (with math delegation) ──
        "level_selection_rules": [
            # ── CRITICAL: Math delegation ──
            "IMPORTANT: I WILL RECALCULATE entry_levels prices from your wave boundaries "
            "and fib_ratios. Your stated 'price' in entry_levels is treated as a HINT — "
            "the actual price will be computed as: "
            "retrace_price = wave_end + (wave_start - wave_end) × fib_ratio. "
            "If your stated price deviates >0.3% from the calculation, it will be silently corrected. "
            "Focus on getting the WAVE BOUNDARIES and FIB RATIOS right, not the price arithmetic.",

            # ── Wave boundaries ──
            "active_wave_start_price and active_wave_end_price are the boundaries of the ONE "
            "wave being RETRACED — the completed impulse — NEVER the corrective wave now "
            "forming, even though that correction is the trade you're describing. "
            "start = impulse origin. end = impulse's swing high/low, i.e. where the pullback "
            "BEGAN — this is USUALLY NOT close to current price, since the pullback is "
            "already underway. "
            "Example: impulse ran 100→200 (Wave 1), now pulling back, currently at 160, "
            "buying the 38.2-61.8% retrace → active_wave_start_price=100, "
            "active_wave_end_price=200, active_wave_label='Wave 1'. NOT start=200/end=160 — "
            "that is Wave 2's OWN range so far, not the wave being retraced, and using it "
            "corrupts the Fib math. Both prices EXACT OHLCV highs/lows, not rounded.",

            # ── Invalidation ──
            "wave_invalidation_price: the EXACT price where an EW rule is violated. "
            "I will add a 0.15% buffer automatically for the stop_loss. "
            "Do NOT add your own buffer — give the raw invalidation level.",
            "wave_invalidation_rule: MUST match trade direction. "
            "SHORT trades: use 'count_invalidation_new_high' or 'wave_b_cannot_exceed_wave_a_origin'. "
            "LONG trades: use 'wave_iv_cannot_enter_wave_i' or 'wave_ii_cannot_retrace_beyond_wave_i_origin'. "
            "I WILL FLAG mismatches.",

            # ── Entry levels ──
            "entry_levels: provide fib_ratio and size_pct for each entry. "
            "The 'price' field is optional (I recalculate it), but include it as your best estimate. "
            "Common retrace ratios: 0.382, 0.5, 0.618, 0.786. "
            "size_pct values MUST sum to 1.0 across all entry_levels.",

            # ── Alternate count ──
            "alternate_count_caution_price: must be on the LOSING side of the trade. "
            "For SHORT: this level must be ABOVE your entry (where price going up hurts you). "
            "For LONG: this level must be BELOW your entry (where price going down hurts you). "
            "This is where you'd reduce size, NOT where you take profit. "
            "I WILL FLAG caution levels that are on the wrong side.",

            # ── Targets ──
            "ALL targets must be on the profitable side of entry. "
            "SHORT targets < entry prices. LONG targets > entry prices. "
            "I WILL FLAG targets on the wrong side.",

            # ── Targets: EW extension math ──
            "For EW models, targets SHOULD be given as objects instead of plain numbers "
            'whenever the target is a Fibonacci extension of the active wave: {"price": '
            "<your estimate>, \"ext_ratio\": <extension multiple of the active wave, e.g. "
            "1.0, 1.272, 1.618, 2.618>}. This is the common case — use it by default. "
            "When ext_ratio is present I WILL RECALCULATE that target's price the same way "
            "I recalculate entries: target_price = wave_end + (wave_end - wave_start) × "
            "(ext_ratio - 1), and I WILL CHECK your stated price against it — if they "
            "disagree by a wide margin I will ask you to reconcile before finalizing. "
            "Only fall back to a plain number when the target is measured off a genuinely "
            "different wave relationship than the active wave used for entries (e.g. Wave 3 "
            "= 1.618× Wave 1 measured from Wave 2's low) — do not force that case through "
            "ext_ratio. SMC models: continue using plain numbers; ext_ratio is unused.",

            # ── General ──
            "ALL wave boundary prices must be exact from OHLCV data, not rounded.",
            "stop_loss will be derived from wave_invalidation_price + buffer. "
            "You may still include stop_loss but it will be overridden if it differs.",

            # ── SMC-specific (when using SMC models) ──
            "For SMC models: liquidity_grab_level must differ from mss_level.",
            "For SMC models: displacement_fallback = true for daily SPX or similar.",
        ],
    }


# ═══════════════════════════════════════════════════════════════
# CASCADING PER-TIMEFRAME STEPS
# ═══════════════════════════════════════════════════════════════
# One cascade step = one timeframe's analysis, highest timeframe first. Each
# step's payload carries only that timeframe's own chart data plus a condensed
# summary of every higher timeframe already analyzed this run
# (higher_timeframe_context) and the scenario list accumulated so far
# (running_scenarios) — never the full raw output of prior steps, to keep
# payload size bounded across a 6-step cascade. Only the final (lowest-TF)
# step's instructions additionally cover signal generation.

def build_context_entry(tf: str, step_output: dict, running_scenarios: list[dict]) -> dict:
    """Condensed context handed to the NEXT (lower) cascade step. Narrative +
    scenario summaries + key levels only — never full raw structural_levels or
    full scenario reasoning text.

    scenarios_summary is built from the already-merged running_scenarios, not
    this step's raw output — an UNCHANGED-status scenario in the raw step
    output only carries {scenario_id, status, probability_pct, delta_note}, so
    building the summary from it directly would drop label/direction_bias/
    key_levels for any scenario this step didn't touch.
    """
    sl = step_output.get("structural_levels", {})
    return {
        "timeframe": tf,
        "tier": TF_TIER.get(tf, "mid"),
        "analysis": step_output.get("tier_narrative", "")[:600],
        "scenarios_summary": [
            {"id": s.get("scenario_id"), "label": s.get("label"),
             "probability_pct": s.get("probability_pct"),
             "direction_bias": s.get("direction_bias"),
             "key_levels": s.get("key_levels", {})}
            for s in running_scenarios
        ],
        "key_levels": {
            "demand_zones": [{"price_low": z["price_low"], "price_high": z["price_high"]}
                              for z in sl.get("demand_zones", [])[:3]],
            "supply_zones": [{"price_low": z["price_low"], "price_high": z["price_high"]}
                              for z in sl.get("supply_zones", [])[:3]],
            "swing_highs": [z["price"] for z in sl.get("swing_highs", [])[:3]],
            "swing_lows": [z["price"] for z in sl.get("swing_lows", [])[:3]],
        },
    }


def _build_cascade_step_instructions(tf: str, tier: str, is_first: bool, is_final: bool,
                                      running_scenario_count: int,
                                      asset_info: dict | None = None) -> dict:
    """Output instructions for ONE cascade step: tier narrative + this step's
    own structural levels + scenario refinements. EVERY timeframe step
    (including the lowest/last one) uses this same shape — signal generation
    is a separate, dedicated call after the whole per-timeframe loop finishes
    (see _build_signals_only_instructions), not bundled into this step."""
    scenario_slots_left = max(0, 4 - running_scenario_count)

    if is_first:
        scenarios_rule = (
            "This is the FIRST (highest-timeframe) step of the cascade — there are "
            "no prior scenarios yet. You MUST establish 2-4 fresh scenarios from "
            "scratch (full scenario objects: direction_bias, wave_count, reasoning, "
            "etc.). None can be status UNCHANGED since nothing precedes this step."
        )
    else:
        scenarios_rule = (
            "You are given running_scenarios — the scenario list accumulated from "
            "every higher timeframe already analyzed this run. For EACH one: either "
            "mark it UNCHANGED ({scenario_id, status: 'UNCHANGED', probability_pct, "
            "delta_note}) if this timeframe doesn't add anything new to it, OR "
            "return the FULL updated scenario object with detail refined by what "
            f"this {tf} timeframe shows. You may add up to {scenario_slots_left} "
            "genuinely new scenario(s) ONLY if this timeframe reveals a distinct "
            "interpretation not covered by any existing one — the TOTAL scenario "
            "count across the whole cascade must never exceed 4. Finer sub-structure "
            "now visible at this timeframe (see degree_rule below) counts as "
            "'something new' — you must return the full updated object, not "
            "UNCHANGED, whenever that's the case."
        )

    props = {
        # The exact top-level shape, worked out. system_prompt.md's OUTPUT
        # FORMAT block used to be the only place a JSON example lived, and it
        # showed a DIFFERENT shape (market_structure_read + signals, no
        # tier_narrative) — so the model followed it and omitted tier_narrative
        # on every step. Stripping that block for cascade calls fixed the
        # omission but removed the only specification of pattern_type and
        # ew_rule_violations, which _WAVE_COUNT REQUIRES and no prose rule here
        # mentions; the model then mimicked prior_analysis's thesis shape
        # (thesis_id/summary/status:NEW) and failed validation outright. The
        # shape has to be shown exactly once, here, where it is correct.
        "output_shape": {
            "tier_narrative": "<string, see below>",
            "dominant_frameworks_used": ["Elliott Wave", "Fibonacci", "..."],
            "structural_levels": {"<see structural_levels below>": []},
            "scenarios": [{
                "scenario_id": "A",
                "label": "<short descriptive headline — pattern + target range>",
                "probability_pct": 0,
                "direction_bias": "BULLISH | BEARISH | NEUTRAL",
                "supporting_timeframes": ["1W"],
                "frameworks_used": ["Elliott Wave", "Fibonacci Extension"],
                "key_levels": {"invalidation": 0.0, "confirmation": 0.0},
                "wave_count": {
                    "wave_position_detail": "<full context — see wave_pivots_rule>",
                    "pattern_type": ("REQUIRED — Zigzag (5-3-5) | Flat (3-3-5) | Expanded Flat | "
                                      "Triangle | Impulse | Diagonal | WXY | etc."),
                    "degree": ("REQUIRED — exactly one of: Supercycle | Cycle | Primary | "
                                "Intermediate | Minor | Minute | Minuette | Subminuette"),
                    "wave_completion_pct": 0,
                    "fibonacci_targets": ["<show the math>"],
                    "ew_rule_violations": "REQUIRED — 'none', or describe the broken rule",
                    "wave_pivots": [{"label": "0", "price": 0.0, "date": "YYYY-MM-DD"}],
                },
                "reasoning": "<see scenario_reasoning_target_words>",
            }],
        },
        "output_shape_rule": (
            "Emit EXACTLY these four top-level keys and no others. This is one "
            "step of a cascade, not a standalone analysis: do NOT emit "
            "market_structure_read, signals, cross_tf_coherence, thesis_id, "
            "summary, status:'NEW'/'UPDATED', direction, confidence or "
            "invalidation_price at the scenario level — several of those appear "
            "in prior_analysis, which is INPUT describing the last run, not a "
            "template for your output. The only status value that ever appears "
            "in your scenarios is 'UNCHANGED', and only in the delta form "
            "described by scenarios_rule. pattern_type, degree and "
            "ew_rule_violations are REQUIRED on every full wave_count."
        ),
        "cascade_context": (
            f"You are analyzing ONLY the {tf} timeframe ({tier} tier) as one step of "
            "a top-down sequential cascade — NOT the full multi-timeframe picture. "
            "Do not attempt to synthesize other timeframes yourself; "
            "higher_timeframe_context (if present) is already-established "
            f"higher-degree structure your {tf} read must fit within, not something "
            "to re-derive or contradict without strong evidence from this "
            "timeframe's own OHLCV data."
        ),
        "tier_narrative": (
            f"A DEEPLY detailed multi-sentence narrative for the {tf} timeframe "
            "specifically — reference specific bars by date, price levels, and "
            "volume figures, matching the per-tier narrative quality the system "
            "prompt's MARKET STRUCTURE READ section describes."
        ),
        "structural_levels": _structural_levels_instructions(
            scope_note=(f"Only output levels formed on the {tf} timeframe itself — "
                        "levels from other timeframes are supplied via "
                        "higher_timeframe_context and must not be repeated here.")
        ),
        "scenarios_rule": scenarios_rule,
        "scenario_reasoning_target_words": (
            "150-300 words per FULL scenario (not required for UNCHANGED entries)."
        ),
        "wave_continuation_rule": (
            "If your uncertainty about a scenario is ONLY about whether its most-"
            "recently-formed wave is complete or still extending — NOT a different "
            "overall structure, degree, or direction — do NOT spend a whole "
            "near-duplicate scenario on it. Instead, add a wave_continuation object "
            "to that wave_count: {basis_wave_start_price, basis_wave_end_price} "
            "(the wave used as the Fibonacci basis for projecting how far the "
            "current wave could still run — e.g. wave 1's start/end, if this is "
            "wave 5), extending_probability_pct (0-100, how likely this wave is "
            "still developing vs already complete), targets: [{price, ext_ratio}] "
            "(I RECALCULATE these: target_price = projection_origin_price + "
            "(basis_wave_end_price - basis_wave_start_price) × ext_ratio — "
            "ext_ratio is REQUIRED on every target here, unlike signal targets), "
            "projection_origin_price (OPTIONAL, defaults to basis_wave_start_price: "
            "the price you are measuring the projection FROM, when that is not the "
            "basis wave's own start. Set it whenever you project one wave's length "
            "from a different origin — the standard 'wave 5 equals wave 1, measured "
            "from the wave 4 termination' is exactly this: basis = wave 1's "
            "start/end, projection_origin_price = the wave 4 low. Leave it out only "
            "when the basis wave itself is simply running further), "
            "and invalidation_price (the price that would prove this wave already "
            "topped/bottomed, i.e. it is NOT still extending). Only create a "
            "genuinely separate scenario when the interpretation differs in "
            "overall wave structure, degree, or directional bias — not just in "
            "whether the tip of an otherwise-shared count is finished."
        ),
        "degree_rule": (
            "Judge the wave_count.degree token on its own merits at THIS "
            f"timeframe ({tf}, {tier} tier) — don't reflexively copy the degree an "
            "existing scenario already carries, and don't reflexively narrow it "
            "either. Concrete test: narrow the degree only when the new "
            "wave_pivots SUBDIVIDE an existing leg between two already-labeled "
            "pivots (e.g. inserting i-ii-iii-iv-v between old pivots '2' and "
            "'3') — that means you're now naming the internal wave count INSIDE "
            "what was previously a single wave at the coarser degree, so the "
            "degree must narrow to name that sub-structure specifically. If you "
            "cannot point to which specific prior leg is being subdivided — "
            "e.g. you're just extending past the prior tip with more bars of "
            "evidence for the SAME wave — keep the existing degree; that's "
            "correct, not lazy. As a sanity check, a lower-tier timeframe "
            "(4H/30m) scenario still labeled Supercycle or Cycle should be rare "
            "— by then you're normally naming Minor/Minute, or Minuette/"
            "Subminuette on the very finest steps, sub-structure unless "
            "this scenario genuinely has nothing new to say, in which case it "
            "should usually be UNCHANGED rather than restated at the same "
            "coarse degree."
        ),
        "wave_pivots_rule": (
            "Also add wave_pivots to that same wave_count: the ordered sequence "
            "of labeled turning points for the count you just described in "
            "wave_position_detail, from its origin through its current tip — "
            "[{label, price, date}, ...]. label is the short wave label at each "
            "pivot (e.g. '0','1','2','3','4','5' for an impulse; '0','A','B','C' "
            "for a correction; 'i','ii','iii','iv','v' for a sub-degree count). "
            "price is that exact pivot's REAL price from this timeframe's own "
            "OHLCV data — the SAME prices you already state in "
            "wave_position_detail/key_levels, never estimates. date is REQUIRED "
            "on every pivot — the exact bar date/timestamp where that price "
            "actually occurred, copied verbatim from the OHLCV data's own index "
            "format ('YYYY-MM-DD', or 'YYYY-MM-DD HH:MM' on an intraday "
            "timeframe) — this is what anchors the pivot to a real candle when "
            "the chart is drawn, so a right price with a wrong or missing date "
            "will visibly misplace the wave. Include the origin point (label "
            "'0') even if it was established on a higher timeframe — if so, "
            "state its ACTUAL historical date (from when that higher timeframe "
            "was analyzed / higher_timeframe_context), not a date from this "
            "timeframe's own visible window just because that's what's in "
            "front of you. This is what plots your count on a chart, so it "
            "must be internally consistent with everything else you say about "
            "this scenario."
        ),
    }

    if is_final:
        props["lowest_tf_note"] = (
            "This is the LOWEST-timeframe step of the cascade — the last piece "
            "of the analysis puzzle. A dedicated follow-up call will translate "
            "everything accumulated this run (including your read here) into "
            "trade signals next; focus this response entirely on the most "
            "precise, well-evidenced read of this timeframe's own structure — "
            "do not attempt to produce signals or cross_tf_coherence yourself."
        )

    return props


def _build_signals_only_instructions(asset_info: dict | None = None) -> dict:
    """Output instructions for the dedicated post-cascade signals-only call.
    Every timeframe has already been analyzed by this point (see
    build_signals_payload) — this call's only job is translating that
    completed analysis into tradeable signals and judging cross_tf_coherence.
    Split out from _build_cascade_step_instructions's old final-step block so
    it can be requested as its own, lighter, dedicated call instead of being
    bundled onto the already-heaviest step in the cascade."""
    return {
        # Same reasoning as _build_cascade_step_instructions's output_shape: this
        # call no longer receives system_prompt.md's OUTPUT FORMAT block (its
        # shape is SIGNALS_ONLY_SCHEMA, not FULL_OUTPUT_SCHEMA), so the two keys
        # it must emit — and the closed direction enum — are stated here.
        "output_shape": {
            "cross_tf_coherence": "aligned | conflicting | transitional",
            "signals": [{
                "signal_id": "<SYMBOL>_<HORIZON>_<DIRECTION>_<YYYYMMDD>_<scenario_ref>",
                "signal_type": "NEW | UPDATE | NO_TRADE",
                "trade_horizon": "swing | intraday | position",
                "direction": "REQUIRED — LONG or SHORT ONLY. There is no 'FLAT'/'NEUTRAL' "
                             "direction: a no-position call is signal_type NO_TRADE, which "
                             "still states the LONG/SHORT it would have been.",
                "scenario_ref": "A",
            }],
        },
        "output_shape_rule": (
            "Emit EXACTLY these two top-level keys and no others — no "
            "structural_levels, no scenarios, no market_structure_read. Every "
            "non-NO_TRADE signal additionally needs entry_zone, stop_loss, "
            "targets, risk_reward and entry_trigger, per the rules below."
        ),
        "phase_context": (
            "Every timeframe (highest through lowest) has ALREADY been analyzed "
            "this run — structural_levels, market structure narrative, and the "
            "final scenario list are all complete and given to you below as "
            "completed_analysis / structural_levels / final_scenarios. Your ONLY "
            "job now is to translate that completed analysis into tradeable "
            "signals and judge cross_tf_coherence. Do NOT re-derive or "
            "contradict the given analysis."
        ),
        "cross_tf_coherence_rule": (
            "'aligned' | 'conflicting' | 'transitional', judged across "
            "everything accumulated this cascade."
        ),
        "risk_reward_rule": _risk_reward_rule(),
        "entry_zone_rules": {
            "instruction": (
                "Entry zones MUST be derived from structural levels — NOT from current price. "
                "Include 'entry_zone_reference' in entry_trigger stating WHICH structural level. "
                "If no structural zone is near current price, output NO_TRADE. "
                "NEVER set entry_zone as current_price ± buffer."
            ),
            "validation": (
                "I verify entry zones against structural_levels. "
                f"If within {ENTRY_AT_PRICE_THRESHOLD_PCT}% of current price AND no structural ref, "
                "the signal is auto-rejected."
            ),
        },
        "signal_horizons": {
            "horizons": ["swing", "intraday"],
            "swing": {"confirmation_tf": ["4H", "1H"], "validity": "Xd (7d-30d)"},
            "intraday": {"confirmation_tf": ["1H", "30m"], "validity": "Xh (8h-48h)"},
            "rules": [
                "Output at least one signal per horizon. NO_TRADE if no setup.",
                "Do NOT duplicate same trade across horizons.",
                "Include trade_context: 'trend_following' or 'counter_trend'.",
                "Confirmation TF = one step below analysis TF.",
                "For EW count-based entries, include the primary count description "
                "in the signal's wave_label field.",
                "Include the alternate count in confirmation_levels.alternate_count_description.",
                "For EW entries, entry_zone should span the full range of entry_levels prices.",
                "For EW entries, stop_loss MUST equal wave_invalidation_price (+ buffer).",
                "trade_management should describe: "
                "(1) where to move stop after first target, "
                "(2) the alternate count caution level and what to do there, "
                "(3) partial exit sizes at each target.",
            ],
            "required_signal_fields": [
                "signal_id", "signal_type", "trade_horizon", "trade_context",
                "direction", "scenario_ref", "wave_label", "entry_zone",
                "stop_loss", "targets", "risk_reward", "confidence",
                "entry_trigger", "validity", "trade_management",
            ],
        },
        "fibonacci_targets_format": (
            "Array of numbers, OR — for EW models only — objects "
            "{price, ext_ratio} for Fibonacci-extension targets (see entry_trigger_format)."
        ),
        "entry_trigger_format": _build_entry_trigger_instructions(asset_info),
    }


def build_cascade_step_payload(
    symbol: str,
    asset_info: dict,
    tf: str,
    tier: str,
    df: pd.DataFrame,
    price: float,
    sentiment: dict,
    prior: dict | None,
    higher_tf_context: list[dict],
    running_scenarios: list[dict],
    chart_style: str,
    profile_name: str,
    is_first: bool,
    is_final: bool,
    step_index: int,
    total_steps: int,
    trigger: str,
    run_mode: str,
    text_rows: int,
    cacheable: bool,
    tf_cache: dict | None = None,
    period_key_fn=None,
) -> tuple[dict, str, str, bool]:
    """Build the payload for ONE cascade step (one timeframe).

    tf_cache/period_key_fn let the per-step cache source be swapped — default
    (None) preserves live behavior (load_tf_cache()/live_period_key()); the
    backtest cascade passes its own sweep_cache dict and snapshot_period_key
    instead, since it has no on-disk per-symbol cache of its own.

    Returns (payload, data_hash, period_key, is_cached).
    """
    if period_key_fn is None:
        period_key_fn = live_period_key
    data_hash = ohlcv_hash(df)
    cur_period_key = period_key_fn(tf, df) if cacheable else ""

    if tf_cache is None:
        tf_cache = load_tf_cache(symbol)
    cached = tf_cache.get(tf)
    is_cached = bool(
        cacheable and cached and cur_period_key
        and cached.get("period_key") == cur_period_key
        and cached.get("analysis")
    )

    if is_cached:
        chart = {
            "timeframe": tf, "format": "cached_analysis",
            "data_hash": data_hash, "period_key": cur_period_key,
            "bars_in_source": len(df),
            "last_close": round(float(df["Close"].iloc[-1]), 2),
            "cached_at": cached.get("cached_at", cached.get("period_key", "")),
            "prior_analysis": cached["analysis"][:600],
            "prior_scenarios": cached.get("scenarios_summary", []),
            "note": (f"No new {tf} period has started since the last analysis "
                     f"({cached.get('period_key')}). Re-use or refine your prior analysis."),
        }
    else:
        chart = {
            "timeframe": tf, "format": "ohlcv",
            "data": df_to_ohlcv_csv(df, text_rows), "bars": len(df.tail(text_rows)),
        }

    output_instructions = _build_cascade_step_instructions(
        tf, tier, is_first, is_final, len(running_scenarios), asset_info)

    payload = {
        "asset": asset_info["display"],
        "asset_type": asset_info["type"],
        "run_trigger": trigger,
        "run_mode": run_mode,
        "cascade_step": {
            "index": step_index + 1, "total": total_steps,
            "timeframe": tf, "tier": tier,
            "is_first": is_first, "is_final": is_final,
        },
        "output_instructions": output_instructions,
        "data_format": "OHLCV (Date, Open, High, Low, Close, Volume)",
        "current_price": price,
        "profile": profile_name,
        "chart": chart,
        "higher_timeframe_context": higher_tf_context,
        "running_scenarios": running_scenarios,
        "sentiment_data": sentiment,
    }
    if prior is not None:
        payload["prior_analysis"] = prior

    return payload, data_hash, cur_period_key, is_cached


def build_signals_payload(
    symbol: str,
    asset_info: dict,
    price: float,
    sentiment: dict,
    prior: dict | None,
    full_context: list[dict],
    final_scenarios: list[dict],
    accumulated_structural_levels: dict,
    profile_name: str,
    trigger: str,
    run_mode: str,
) -> dict:
    """Build the payload for the dedicated post-cascade signals-only call —
    every timeframe step has already run; this is a separate, lighter call
    whose only job is turning the completed analysis into signals. No
    OHLCV/chart data (nothing left to analyze), no tf_cache/period_key
    (this isn't a per-timeframe step, nothing to cache-gate).

    accumulated_structural_levels should be the FULL merged pool from every
    cascade step (e.g. progress["structural_levels"]), not the truncated
    per-step key_levels condensed into full_context's entries — signals need
    exact prices/dates to cite as entry_zone_reference, which the condensed
    context entries don't carry.
    """
    output_instructions = _build_signals_only_instructions(asset_info)
    payload = {
        "asset": asset_info["display"],
        "asset_type": asset_info["type"],
        "run_trigger": trigger,
        "run_mode": run_mode,
        "cascade_step": {"phase": "signals_only"},
        "output_instructions": output_instructions,
        "current_price": price,
        "profile": profile_name,
        "completed_analysis_context": full_context,
        "structural_levels": accumulated_structural_levels,
        "final_scenarios": final_scenarios,
        "sentiment_data": sentiment,
    }
    if prior is not None:
        payload["prior_analysis"] = prior

    return payload