"""
src/engine/schema.py — JSON Schema for Claude's structured output

Built from the real output contract: prompts/system_prompt.md's OUTPUT FORMAT
section (market_structure_read / scenarios / signals shape) plus payload.py's
EW-specific entry_trigger override (structural_levels / entry_trigger schema).

Validates structure and types only — domain rules (R:R minimums, entry zone
proximity, EW invalidation math) stay in validation.py / ew_math.py, which run
after this on the parsed dict.
"""

_STRUCTURAL_ZONE = {
    "type": "object",
    "required": ["price_low", "price_high", "type", "timeframe", "formed_date"],
    "properties": {
        "price_low": {"type": "number"},
        "price_high": {"type": "number"},
        "type": {"type": "string"},
        "source": {"type": "string"},
        "timeframe": {"type": "string"},
        "formed_date": {"type": "string"},
        "description": {"type": "string"},
        "tested_count": {"type": "integer"},
    },
}

_STRUCTURAL_POINT = {
    "type": "object",
    "required": ["price", "type", "timeframe"],
    "properties": {
        "price": {"type": "number"},
        "type": {"type": "string"},
        "timeframe": {"type": "string"},
        "date": {"type": "string"},
        "significance": {"enum": ["minor", "intermediate", "major"]},
    },
}

_STRUCTURAL_LEVELS = {
    "type": "object",
    "properties": {
        "demand_zones": {"type": "array", "items": _STRUCTURAL_ZONE},
        "supply_zones": {"type": "array", "items": _STRUCTURAL_ZONE},
        "fvg_bullish": {"type": "array", "items": _STRUCTURAL_ZONE},
        "fvg_bearish": {"type": "array", "items": _STRUCTURAL_ZONE},
        "swing_highs": {"type": "array", "items": _STRUCTURAL_POINT},
        "swing_lows": {"type": "array", "items": _STRUCTURAL_POINT},
        "fib_levels": {"type": "array", "items": {"type": "object"}},
        "consolidation_ranges": {"type": "array", "items": {"type": "object"}},
        "equal_highs": {"type": "array", "items": {"type": "object"}},
        "equal_lows": {"type": "array", "items": {"type": "object"}},
    },
}

_MARKET_STRUCTURE_READ = {
    "type": "object",
    "required": ["highest_tf_wave_read", "dominant_frameworks_used"],
    "properties": {
        "highest_tf_wave_read": {"type": "string", "minLength": 1},
        "mid_tf_wave_read": {"type": "string"},
        "lowest_tf_wave_read": {"type": "string"},
        "cross_tf_coherence": {"type": "string"},
        "dominant_frameworks_used": {"type": "array", "items": {"type": "string"}},
    },
}

# Optional — only present when a scenario's uncertainty is specifically about
# whether its most-recently-formed wave is complete or still extending, not a
# different overall structure/degree/direction. Lets that ambiguity live as a
# structured fork on the shared count instead of spending a whole near-
# duplicate scenario on "same read, disagree about whether the tip is done"
# (see payload.py's wave_continuation_rule for the full prompt guidance).
# targets reuses the signal-targets {price, ext_ratio} shape on purpose —
# ew_math.py's existing recalculate_targets()/detect_target_math_issues()
# work on this unchanged, ext_ratio required (not optional, unlike signal
# targets) since the whole point is a Python-checkable projection.
_WAVE_CONTINUATION = {
    "type": "object",
    "required": ["basis_wave_start_price", "basis_wave_end_price", "targets", "invalidation_price"],
    "properties": {
        "basis_wave_start_price": {"type": "number"},
        "basis_wave_end_price": {"type": "number"},
        # Optional. The price the basis wave's scaled length is projected FROM.
        # Absent => basis_wave_start_price, which is the "this same wave runs
        # further" case. Present => a projection of one wave's length from a
        # different origin, e.g. wave 5 = 1.0 x wave 1 measured off the wave 4
        # low. Without it, ew_math.py flagged arithmetically-correct targets of
        # that second kind as 20%+ wrong. See recalculate_extension_price.
        "projection_origin_price": {"type": "number"},
        "extending_probability_pct": {"type": "number", "minimum": 0, "maximum": 100},
        "targets": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["ext_ratio"],
                "properties": {
                    "price": {"type": "number"},
                    "ext_ratio": {"type": ["number", "string"]},
                },
            },
        },
        "invalidation_price": {"type": "number"},
    },
}

# Optional, ordered sequence of this wave_count's labeled turning points
# (e.g. [{"label": "0", "price": 4835.04, "date": "2026-08-01"}, ...]),
# origin through current tip, at the SAME degree/scale as
# wave_position_detail. Purely a machine-readable mirror of what the prose
# already states — lets charting plot the exact count without re-parsing
# narrative text (see src/engine/charts.py).
#
# date is REQUIRED, not just price: charts.py anchors each pivot to a real
# candle to draw it, and price alone is ambiguous whenever a level recurs at
# an unrelated later date (or the pivot's own timeframe's tail window simply
# doesn't reach back far enough to judge from price alone) — date lets that
# anchor be exact instead of a nearest-price guess. Must match the exact
# format the OHLCV data already uses (src/data.py::df_to_ohlcv_csv):
# "YYYY-MM-DD" for daily-and-coarser timeframes, "YYYY-MM-DD HH:MM" for
# intraday (30m/4H) — copy the bar's own index value, don't reformat it.
_WAVE_PIVOT = {
    "type": "object",
    "required": ["label", "price", "date"],
    "properties": {
        "label": {"type": "string"},
        "price": {"type": "number"},
        "date": {"type": "string"},
    },
}

_WAVE_COUNT = {
    "type": "object",
    "required": ["pattern_type", "degree", "ew_rule_violations"],
    "properties": {
        "wave_position_detail": {"type": "string"},
        "pattern_type": {"type": "string"},
        # Elliott's degree scale continues below Minute as Minuette then
        # Subminuette. Stopping at Minute meant the finest cascade steps had no
        # legal token for what they were actually naming: on the 6-timeframe
        # swing run the 30m step reached for "Sub-Minuette", failed the enum,
        # burned a correction round, and relabelled to Minute — coarser than it
        # meant. (Grand Supercycle, above Supercycle, is deliberately NOT added:
        # nothing has asked for it, and its space would land in the
        # by_degree/<symbol>_<sid>_<degree>.png filenames.)
        "degree": {"enum": ["Supercycle", "Cycle", "Primary", "Intermediate",
                             "Minor", "Minute", "Minuette", "Subminuette"]},
        "wave_completion_pct": {"type": "number"},
        "fibonacci_targets": {"type": "array", "items": {"type": "string"}},
        "ew_rule_violations": {"type": "string"},
        "wave_continuation": _WAVE_CONTINUATION,
        "wave_pivots": {"type": "array", "items": _WAVE_PIVOT},
    },
}

_DEGREE_TOKENS = ["Supercycle", "Cycle", "Primary", "Intermediate",
                  "Minor", "Minute", "Minuette", "Subminuette"]

# Hyphen/space/case variants of a canonical degree, keyed by the token with
# separators removed and lowercased. Without this, "Sub-Minuette" falls through
# to the substring scan below and coerces to "Minuette" — losing the "sub" and
# naming a degree one step coarser than stated.
_DEGREE_ALIASES = {t.replace(" ", "").lower(): t for t in _DEGREE_TOKENS}
_DEGREE_ALIASES["subminute"] = "Subminuette"     # seen in earlier runs' output


def _compact_degree(degree: str) -> str:
    return degree.replace("-", "").replace("_", "").replace(" ", "").lower()


def normalize_wave_count_degrees(output: dict) -> int:
    """Coerce compound/nested degree strings (e.g. 'Minute within Minor within
    Cycle') down to whichever canonical token appears earliest in the string,
    in place, BEFORE schema validation runs — so this never registers as a
    validation error or burns a correction round. The full compound phrasing
    isn't lost: it's already present in wave_position_detail (free text),
    this only touches the separate `degree` enum field. Plain string methods
    only (.find()/in) — no regex. Returns the number of scenarios normalized."""
    count = 0
    for s in output.get("scenarios", []):
        wc = s.get("wave_count")
        if not isinstance(wc, dict):
            continue
        degree = wc.get("degree") or ""
        if degree in _DEGREE_TOKENS:
            continue
        alias = _DEGREE_ALIASES.get(_compact_degree(degree))
        if alias:
            wc["degree"] = alias
            count += 1
            continue
        found = [(degree.find(t), t) for t in _DEGREE_TOKENS if t in degree]
        if found:
            wc["degree"] = min(found)[1]   # earliest-occurring token wins
            count += 1
    return count


_SCENARIO_FULL = {
    "type": "object",
    "required": ["scenario_id", "label", "probability_pct", "direction_bias", "wave_count", "reasoning"],
    "properties": {
        "scenario_id": {"type": "string"},
        "label": {"type": "string"},
        "probability_pct": {"type": "number"},
        "direction_bias": {"enum": ["BULLISH", "BEARISH", "NEUTRAL"]},
        "supporting_timeframes": {"type": "array", "items": {"type": "string"}},
        "frameworks_used": {"type": "array", "items": {"type": "string"}},
        "key_levels": {"type": "object"},
        "wave_count": _WAVE_COUNT,
        "reasoning": {"type": "string", "minLength": 1},
    },
}

_SCENARIO_DELTA_UNCHANGED = {
    "type": "object",
    "required": ["scenario_id", "status"],
    "properties": {
        "scenario_id": {"type": "string"},
        "status": {"const": "UNCHANGED"},
        "probability_pct": {"type": "number"},
        "delta_note": {"type": "string"},
    },
}

_ENTRY_TRIGGER = {
    "type": "object",
    "required": ["type", "description", "entry_model"],
    "properties": {
        "type": {"type": "string"},
        "description": {"type": "string"},
        "entry_model": {"type": "string"},
        "confirmation_timeframe": {"type": "string"},
        "entry_zone_reference": {"type": "string"},
        # confirmation_levels stays a free object (its fields depend on the
        # entry model — see payload.py's entry_trigger instructions), but the
        # three EW wave-boundary prices ew_math.py actually reads are typed
        # here so a string price fails validation rather than a float() call.
        "confirmation_levels": {
            "type": "object",
            "properties": {
                "active_wave_start_price": {"type": "number"},
                "active_wave_end_price": {"type": "number"},
                "active_wave_projection_origin_price": {"type": "number"},
            },
        },
        "invalidation_before_entry": {"type": "object"},
    },
}

_SIGNAL = {
    "type": "object",
    "required": ["signal_id", "signal_type", "trade_horizon", "direction"],
    "properties": {
        "signal_id": {"type": "string"},
        "signal_type": {"enum": ["NEW", "UPDATE", "INVALIDATED", "NO_TRADE"]},
        "trade_horizon": {"enum": ["swing", "intraday"]},
        "trade_context": {"enum": ["trend_following", "counter_trend"]},
        "direction": {"enum": ["LONG", "SHORT"]},
        "scenario_ref": {"type": "string"},
        "wave_label": {"type": "string"},
        "entry_zone": {"type": "array", "items": {"type": "number"}},
        "stop_loss": {"type": "number"},
        "targets": {
            "type": "array",
            "items": {
                "oneOf": [
                    {"type": "number"},
                    {
                        "type": "object",
                        "required": ["price"],
                        "properties": {
                            "price": {"type": "number"},
                            "ext_ratio": {"type": ["number", "string"]},
                        },
                    },
                ]
            },
        },
        "risk_reward": {"type": ["number", "string"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 100},
        "entry_trigger": _ENTRY_TRIGGER,
        "validity": {"type": "string"},
        "trade_management": {"type": "string"},
    },
    # NO_TRADE signals may omit entry/stop/targets/trigger — everything else must have them.
    "if": {"properties": {"signal_type": {"const": "NO_TRADE"}}},
    "then": {},
    "else": {"required": ["entry_zone", "stop_loss", "targets", "risk_reward", "entry_trigger"]},
}

FULL_OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["structural_levels", "market_structure_read", "scenarios", "signals"],
    "properties": {
        "structural_levels": {
            **_STRUCTURAL_LEVELS,
            "required": ["demand_zones", "supply_zones", "swing_highs", "swing_lows"],
        },
        "market_structure_read": _MARKET_STRUCTURE_READ,
        "scenarios": {
            "type": "array",
            "minItems": 2,
            "maxItems": 4,
            "items": _SCENARIO_FULL,
        },
        "signals": {
            "type": "array",
            "minItems": 1,
            "items": _SIGNAL,
        },
    },
}

DELTA_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "structural_levels": _STRUCTURAL_LEVELS,
        "market_structure_read": {"type": "object"},
        "structure_update": {"type": "string"},
        "scenarios": {
            "type": "array",
            "items": {"oneOf": [_SCENARIO_FULL, _SCENARIO_DELTA_UNCHANGED]},
        },
        "signals": {
            "type": "array",
            "items": _SIGNAL,
        },
    },
}


def get_output_schema(run_mode: str) -> dict:
    return DELTA_OUTPUT_SCHEMA if run_mode == "delta" else FULL_OUTPUT_SCHEMA


# ═══════════════════════════════════════════════════════════════
# CASCADING PER-TIMEFRAME TIER STEPS
# ═══════════════════════════════════════════════════════════════
# One cascade step = one timeframe's analysis: narrative + this step's own
# structural levels + scenario refinements. EVERY timeframe step (including
# the lowest/last one) uses this same schema — signal generation is a
# separate, dedicated call AFTER the per-timeframe loop finishes (see
# SIGNALS_ONLY_SCHEMA below), not bundled into the last timeframe step.
# Splitting them keeps any single real CLI call from having to both digest
# the full accumulated cross-timeframe context AND write out detailed
# signals in one shot — the combined version was the single heaviest call
# in the whole cascade and the one most likely to run long enough to hit
# the CLI's per-call timeout.
#
# The scenarios field reuses the same delta union type as DELTA_OUTPUT_SCHEMA
# (full scenario OR {scenario_id, status: UNCHANGED, ...}) since the semantics
# match: a step either introduces/refines a scenario or explicitly leaves one
# unchanged.

_TIER_STEP_COMMON_PROPS = {
    "tier_narrative": {"type": "string", "minLength": 1},
    "dominant_frameworks_used": {"type": "array", "items": {"type": "string"}},
    "structural_levels": _STRUCTURAL_LEVELS,          # this step's OWN contribution only
    "scenarios": {
        "type": "array",
        "minItems": 1,
        "maxItems": 4,
        "items": {"oneOf": [_SCENARIO_FULL, _SCENARIO_DELTA_UNCHANGED]},
    },
}

TIER_STEP_SCHEMA = {
    "type": "object",
    "required": ["tier_narrative", "structural_levels", "scenarios"],
    "properties": _TIER_STEP_COMMON_PROPS,
}

# The dedicated post-cascade call: given every timeframe's analysis already
# complete (narrative/structural_levels/scenarios from every step, handed
# back as context — see payload.py::build_signals_payload), translate it
# into tradeable signals and judge cross-timeframe coherence. No OHLCV/chart
# data — the analysis is already done; this call only synthesizes signals
# from it.
SIGNALS_ONLY_SCHEMA = {
    "type": "object",
    "required": ["signals", "cross_tf_coherence"],
    "properties": {
        "cross_tf_coherence": {"enum": ["aligned", "conflicting", "transitional"]},
        "signals": {"type": "array", "minItems": 1, "items": _SIGNAL},
    },
}

# The array keys a fresh structural_levels pool needs — derived from the schema
# itself so cascade_store.py's initial pool never drifts from what's validated here.
STRUCTURAL_LEVEL_ARRAY_KEYS = list(_STRUCTURAL_LEVELS["properties"].keys())
