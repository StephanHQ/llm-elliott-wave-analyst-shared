"""
src/engine/claude.py — Claude Code CLI interaction

Runs through the `claude` CLI on a Pro/Max subscription (never the pay-per-token
API — see src/engine/cli_client.py and docs/claude_cli_auth.md). The CLI has no
--max-tokens equivalent, so MAX_TOKENS/DELTA_MAX_TOKENS in config.py are not
enforceable here — that's a real, accepted limitation of this architecture.
"""

import json

from jsonschema import Draft7Validator

from ..config import (
    MODEL, MAX_SCHEMA_CORRECTIONS, MAX_STEP_SCHEMA_CORRECTIONS, MAX_MISSING_FIELD_RETRIES,
    PRICE_INPUT, PRICE_OUTPUT, PRICE_CACHE_WRITE, PRICE_CACHE_WRITE_1H, PRICE_CACHE_READ,
    PROMPTS_DIR,
)
from .cost import log_cost
from .validation import post_process_signals
from .schema import get_output_schema, TIER_STEP_SCHEMA, normalize_wave_count_degrees
from .cli_client import cli_complete, cli_resume, strip_json_fences, ClaudeCLIError
from ..ew_math import detect_ew_boundary_issues, detect_target_math_issues, detect_wave_continuation_issues
from .delta import merge_cascade_scenarios


_OUTPUT_FORMAT_HEADING = "## OUTPUT FORMAT"

# Appended wherever OUTPUT FORMAT has been stripped, so "what shape do I emit"
# still has exactly one answer rather than none.
_SHAPE_FROM_INSTRUCTIONS = (
    "\n\nThe exact JSON shape for THIS call is defined by the "
    "`output_instructions` object in the message below — emit those top-level "
    "keys and no others. This call is ONE step of a larger pipeline, not a "
    "standalone full analysis: do NOT add `market_structure_read` or `signals` "
    "unless output_instructions asks for them."
)


def _strip_output_format(text: str) -> str:
    """Drop the system prompt's OUTPUT FORMAT section (its heading up to the
    next '## ' heading).

    That block spells out ONE fully-worked JSON shape —
    market_structure_read{highest,mid,lowest_tf_wave_read} + scenarios +
    signals — and used to be sent on every call, including the cascade's
    per-timeframe steps, whose real contract (TIER_STEP_SCHEMA) is
    tier_narrative + structural_levels + scenarios and has no
    market_structure_read at all. Handed two contradictory shapes the model
    followed the worked example: tier_narrative was missing from the first
    attempt of EVERY step (6/6 across three runs, each costing a retry
    round-trip), and every step also emitted market_structure_read + signals
    that merge_step_into_progress silently discards (~16% + ~12% of step
    output — see docs/token_budget_analysis.md).

    Calls whose shape genuinely IS that block (the legacy single-call full
    path) keep it. Calls that override the schema get it removed and rely on
    their own output_instructions, which already fully specify their shape."""
    start = text.find(_OUTPUT_FORMAT_HEADING)
    if start == -1:
        return text
    nxt = text.find("\n## ", start + len(_OUTPUT_FORMAT_HEADING))
    return (text[:start] + text[nxt + 1:]) if nxt != -1 else text[:start]


def load_system_prompt(include_output_format: bool = True) -> str:
    p = PROMPTS_DIR / "system_prompt.md"
    if p.exists():
        text = p.read_text()
        return text if include_output_format else _strip_output_format(text)
    print(f"  ⚠  {p} not found — using minimal fallback")
    return (
        "You are an expert multi-framework trading analyst. "
        "Analyze the provided OHLCV candlestick data. "
        "Respond in valid JSON only, following the output schema."
    )


def _validate_against_schema(output: dict, schema: dict) -> list[str]:
    validator = Draft7Validator(schema)
    errors = sorted(validator.iter_errors(output), key=lambda e: list(e.path))
    return [f"{'/'.join(str(p) for p in e.path) or '<root>'}: {e.message}" for e in errors]


def validate_output_schema(output: dict, run_mode: str) -> list[str]:
    return _validate_against_schema(output, get_output_schema(run_mode))


def validate_cascade_step_output(output: dict | None, tf: str, is_first: bool,
                                  running_scenarios: list[dict]) -> list[str]:
    """Domain-level checks for one cascade step's scenarios, beyond plain JSON
    Schema conformance — the first step must seed fresh scenarios (nothing
    precedes it to be UNCHANGED from), and merging this step's contribution
    into the running list must never exceed the 4-scenario cap."""
    if output is None:
        return []
    errors = []
    scenarios = output.get("scenarios", [])

    if is_first:
        non_unchanged = [s for s in scenarios if s.get("status") != "UNCHANGED"]
        if len(non_unchanged) < 2:
            errors.append(
                "This is the first (highest-timeframe) cascade step — you must "
                f"establish 2-4 fresh scenarios (found {len(non_unchanged)} non-UNCHANGED). "
                "None can be UNCHANGED since nothing precedes this step."
            )
        if any(s.get("status") == "UNCHANGED" for s in scenarios):
            errors.append(
                "First cascade step returned an UNCHANGED scenario, but there is no "
                "prior scenario list to reference — remove it or make it a full scenario."
            )

    merged_count = len(merge_cascade_scenarios(running_scenarios, scenarios, tf))
    if merged_count > 4:
        errors.append(
            f"Merging this step's scenarios into the running list would produce "
            f"{merged_count} total scenarios (max 4) — consolidate or mark an "
            "existing scenario UNCHANGED instead of introducing a new one."
        )
    return errors


def _build_correction_prompt(errors: list[str], was_parse_failure: bool) -> str:
    error_text = "\n".join(f"- {e}" for e in errors)
    if was_parse_failure:
        return (
            "Your previous response was not valid JSON:\n"
            f"{error_text}\n\n"
            "Return the FULL corrected JSON object, preserving every field from "
            "your previous response that wasn't part of the problem — do not "
            "drop or shorten unrelated fields while fixing this. "
            "Respond with JSON only — no markdown, no commentary."
        )
    return (
        "Your JSON response has the following schema validation errors:\n"
        f"{error_text}\n\n"
        "Return the FULL corrected JSON object with ONLY these issues fixed. "
        "Keep everything else unchanged. Respond with JSON only — no markdown, no commentary."
    )


def _extract_missing_required_fields(errors: list[str]) -> list[str] | None:
    """If EVERY error is a root-level 'required property' violation (nothing
    else wrong), return the missing field names — otherwise None. jsonschema's
    message format for this case is always exactly this shape."""
    names = []
    for e in errors:
        if not (e.startswith("<root>: '") and e.endswith("' is a required property")):
            return None
        names.append(e[len("<root>: '"):-len("' is a required property")])
    return names or None


def _build_missing_field_prompt(missing_fields: list[str]) -> str:
    fields = ", ".join(missing_fields)
    return (
        f"Your response is missing the required field(s): {fields}. "
        "Before anything else, add them back. Return the FULL JSON object "
        "again with every other field exactly as you already had it — do not "
        "change, shorten, or re-derive anything else, only add what's missing. "
        "Respond with JSON only — no markdown, no commentary."
    )


def _build_boundary_correction_prompt(issues: list[str]) -> str:
    issue_text = "\n".join(f"- {i}" for i in issues)
    return (
        "Some EW signals have wave-boundary fields that look suspicious:\n"
        f"{issue_text}\n\n"
        "Re-examine whether active_wave_start_price/active_wave_end_price describe "
        "the wave being RETRACED (a completed impulse), not the wave currently forming. "
        "If you're confident they're correct as given, leave them unchanged. "
        "Return the FULL corrected JSON object. Respond with JSON only — no markdown, no commentary."
    )


def _build_target_math_correction_prompt(issues: list[str]) -> str:
    issue_text = "\n".join(f"- {i}" for i in issues)
    return (
        "Some EW signal targets don't match their own stated ext_ratio math:\n"
        f"{issue_text}\n\n"
        "Re-check your Fibonacci extension arithmetic for these targets. If the target "
        "really is a simple extension of the active wave, fix the price (or the "
        "ext_ratio) so they agree. If the target is actually measured off a different "
        "wave than the active wave, remove ext_ratio and give it as a plain number instead. "
        "Return the FULL corrected JSON object. Respond with JSON only — no markdown, no commentary."
    )


def _build_wave_continuation_correction_prompt(issues: list[str]) -> str:
    issue_text = "\n".join(f"- {i}" for i in issues)
    return (
        "Some scenario wave_continuation targets don't match their own stated ext_ratio math:\n"
        f"{issue_text}\n\n"
        "Re-check your Fibonacci extension arithmetic for these targets. "
        "target_price = basis_wave_end_price + (basis_wave_end_price - basis_wave_start_price) "
        "× (ext_ratio - 1). Fix the price (or the ext_ratio) so they agree. "
        "Return the FULL corrected JSON object. Respond with JSON only — no markdown, no commentary."
    )


def call_claude(payload: dict, symbol: str, profile_name: str,
                cached_tfs: list[str], run_mode: str = "full",
                schema: dict | None = None) -> tuple[dict, float]:
    """
    schema: overrides the schema validated against (default: get_output_schema(run_mode)).
    Passed by the cascading pipeline's final step (FINAL_TIER_STEP_SCHEMA) — when
    set, post_process_signals() is NOT run here, since the final step's raw
    output only carries its own timeframe's structural_levels, not the full
    accumulated pool from every cascade step. The caller (run_analysis_cascade)
    runs post_process_signals() itself, once, on the fully assembled output.
    """
    current_price = payload.get("current_price", 0)
    active_schema = schema if schema is not None else get_output_schema(run_mode)
    prompt = json.dumps(payload, indent=2)
    # A schema override means this call's shape is NOT the system prompt's
    # worked OUTPUT FORMAT example — it is the cascade's dedicated signals
    # call (SIGNALS_ONLY_SCHEMA). Sending both made the model follow the example.
    system_prompt = load_system_prompt(include_output_format=schema is None) + (
        "\n\nCRITICAL: Respond with ONLY a single valid JSON object. "
        "No markdown, no code fences, no commentary before or after the JSON."
    ) + ("" if schema is None else _SHAPE_FROM_INSTRUCTIONS)
    label = "full" if schema is None else "signals"   # the name of this call's records

    total = {"input_tokens": 0, "output_tokens": 0, "cache_write_tokens": 0, "cache_read_tokens": 0}
    total_cost = 0.0
    output = None
    session_id = None
    raw = ""
    next_prompt = prompt

    correction_round = 0
    missing_field_retries = 0
    while True:
        if session_id is None:
            raw, usage, session_id = cli_complete(
                next_prompt, system_prompt, model=MODEL,
                price_input=PRICE_INPUT, price_output=PRICE_OUTPUT,
                price_cache_write=PRICE_CACHE_WRITE, price_cache_read=PRICE_CACHE_READ,
                price_cache_write_1h=PRICE_CACHE_WRITE_1H, record_label=label,
            )
        else:
            raw, usage, session_id = cli_resume(
                session_id, next_prompt, model=MODEL,
                price_input=PRICE_INPUT, price_output=PRICE_OUTPUT,
                price_cache_write=PRICE_CACHE_WRITE, price_cache_read=PRICE_CACHE_READ,
                price_cache_write_1h=PRICE_CACHE_WRITE_1H, record_label=label,
            )

        for k in total:
            total[k] += usage[k]
        total_cost += usage["cost"]

        raw_clean = strip_json_fences(raw)
        try:
            output = json.loads(raw_clean)
            was_parse_failure = False
        except json.JSONDecodeError as e:
            output = None
            errors = [f"JSON parse error: {e}"]
            was_parse_failure = True

        if not was_parse_failure:
            normalize_wave_count_degrees(output)   # Fix A — before validation, never a validation error
            errors = _validate_against_schema(output, active_schema)

        boundary_issues = detect_ew_boundary_issues(output, current_price) if not errors else []
        target_issues = detect_target_math_issues(output) if not errors else []

        if not errors and not boundary_issues and not target_issues:
            if correction_round > 0 or missing_field_retries > 0:
                extra = f" + {missing_field_retries} missing-field retr(ies)" if missing_field_retries else ""
                print(f"  ✓ Schema valid after {correction_round} correction round(s){extra}")
            break

        missing_fields = _extract_missing_required_fields(errors) if not was_parse_failure else None
        if missing_fields and missing_field_retries < MAX_MISSING_FIELD_RETRIES:
            missing_field_retries += 1
            print(f"  ⚠ Missing required field(s) {missing_fields} — dedicated retry "
                  f"{missing_field_retries}/{MAX_MISSING_FIELD_RETRIES} (free — not "
                  f"counted against the normal correction budget)")
            next_prompt = _build_missing_field_prompt(missing_fields)
            continue

        if errors:
            print(f"  ⚠ Validation failed ({len(errors)} issue(s)):")
            for e in errors[:10]:
                print(f"     - {e}")
        if boundary_issues:
            print(f"  ⚠ Suspected wave-boundary mislabeling ({len(boundary_issues)} signal(s)):")
            for i in boundary_issues:
                print(f"     - {i}")
        if target_issues:
            print(f"  ⚠ Target math doesn't match ext_ratio ({len(target_issues)} issue(s)):")
            for i in target_issues:
                print(f"     - {i}")

        if correction_round == MAX_SCHEMA_CORRECTIONS:
            if output is None:
                raise ClaudeCLIError(
                    f"Could not obtain valid JSON after {MAX_SCHEMA_CORRECTIONS} correction round(s): {errors[0]}"
                )
            print(f"  ❌ Still flagged after {MAX_SCHEMA_CORRECTIONS} correction round(s) — proceeding with best-effort output")
            break

        next_prompt = (
            _build_correction_prompt(errors, was_parse_failure) if errors
            else _build_boundary_correction_prompt(boundary_issues) if boundary_issues
            else _build_target_math_correction_prompt(target_issues)
        )
        correction_round += 1

    in_tok, out_tok = total["input_tokens"], total["output_tokens"]
    print(f"  ✓ Tokens: {in_tok:,} in / {out_tok:,} out "
          f"/ {total['cache_write_tokens']:,} cache-write / {total['cache_read_tokens']:,} cache-read"
          f"  |  Cost: ${total_cost:.4f}  |  Mode: {run_mode}")
    log_cost(symbol, profile_name, in_tok, out_tok, total_cost, cached_tfs, run_mode)

    if schema is None:
        # Legacy single-call path: this output IS the full FULL_OUTPUT_SCHEMA-
        # shaped result, safe to post-process immediately. A cascade final step
        # (schema=FINAL_TIER_STEP_SCHEMA) skips this — its structural_levels is
        # only this timeframe's own contribution, not the accumulated pool; the
        # caller runs post_process_signals() itself on the assembled output.
        print(f"\n🔍 Validating signals...")
        output = post_process_signals(output, current_price)

    return output, total_cost


def call_claude_tier_step(payload: dict, symbol: str, profile_name: str, tf: str,
                           is_first: bool, is_cached: bool,
                           running_scenarios: list[dict]) -> tuple[dict, float]:
    """
    One non-final cascade step (one timeframe, no signals yet). Same
    schema-correction-round shape as call_claude(), validated against
    TIER_STEP_SCHEMA, with a smaller budget (MAX_STEP_SCHEMA_CORRECTIONS) since
    a non-final step's schema surface is far simpler. No wave-boundary check —
    structurally inapplicable, no signals exist at this stage. Also enforces
    the first-step-must-seed-scenarios rule and the <=4-scenario cap via
    validate_cascade_step_output().
    """
    prompt = json.dumps(payload, indent=2)
    system_prompt = load_system_prompt(include_output_format=False) + (
        "\n\nCRITICAL: Respond with ONLY a single valid JSON object. "
        "No markdown, no code fences, no commentary before or after the JSON."
    ) + _SHAPE_FROM_INSTRUCTIONS
    label = tf                                         # the name of this call's records

    total = {"input_tokens": 0, "output_tokens": 0, "cache_write_tokens": 0, "cache_read_tokens": 0}
    total_cost = 0.0
    output = None
    session_id = None
    raw = ""
    next_prompt = prompt

    correction_round = 0
    missing_field_retries = 0
    while True:
        if session_id is None:
            raw, usage, session_id = cli_complete(
                next_prompt, system_prompt, model=MODEL,
                price_input=PRICE_INPUT, price_output=PRICE_OUTPUT,
                price_cache_write=PRICE_CACHE_WRITE, price_cache_read=PRICE_CACHE_READ,
                price_cache_write_1h=PRICE_CACHE_WRITE_1H, record_label=label,
            )
        else:
            raw, usage, session_id = cli_resume(
                session_id, next_prompt, model=MODEL,
                price_input=PRICE_INPUT, price_output=PRICE_OUTPUT,
                price_cache_write=PRICE_CACHE_WRITE, price_cache_read=PRICE_CACHE_READ,
                price_cache_write_1h=PRICE_CACHE_WRITE_1H, record_label=label,
            )

        for k in total:
            total[k] += usage[k]
        total_cost += usage["cost"]

        raw_clean = strip_json_fences(raw)
        try:
            output = json.loads(raw_clean)
            was_parse_failure = False
        except json.JSONDecodeError as e:
            output = None
            errors = [f"JSON parse error: {e}"]
            was_parse_failure = True

        if not was_parse_failure:
            normalize_wave_count_degrees(output)   # Fix A — before validation, never a validation error
            errors = _validate_against_schema(output, TIER_STEP_SCHEMA)

        step_errors = (
            validate_cascade_step_output(output, tf, is_first, running_scenarios)
            if not errors else []
        )
        wave_continuation_issues = (
            detect_wave_continuation_issues(output) if not errors else []
        )
        all_errors = errors + step_errors

        if not all_errors and not wave_continuation_issues:
            if correction_round > 0 or missing_field_retries > 0:
                extra = f" + {missing_field_retries} missing-field retr(ies)" if missing_field_retries else ""
                print(f"  ✓ {tf} step schema valid after {correction_round} correction round(s){extra}")
            break

        missing_fields = _extract_missing_required_fields(all_errors) if not was_parse_failure else None
        if missing_fields and missing_field_retries < MAX_MISSING_FIELD_RETRIES:
            missing_field_retries += 1
            print(f"  ⚠ {tf} step missing required field(s) {missing_fields} — dedicated "
                  f"retry {missing_field_retries}/{MAX_MISSING_FIELD_RETRIES} (free — not "
                  f"counted against the normal correction budget)")
            next_prompt = _build_missing_field_prompt(missing_fields)
            continue

        if all_errors:
            print(f"  ⚠ {tf} step validation failed ({len(all_errors)} issue(s)):")
            for e in all_errors[:10]:
                print(f"     - {e}")
        if wave_continuation_issues:
            print(f"  ⚠ {tf} step wave_continuation math doesn't match ext_ratio "
                  f"({len(wave_continuation_issues)} issue(s)):")
            for i in wave_continuation_issues:
                print(f"     - {i}")

        if correction_round == MAX_STEP_SCHEMA_CORRECTIONS:
            if output is None:
                raise ClaudeCLIError(
                    f"Could not obtain valid JSON for {tf} step after "
                    f"{MAX_STEP_SCHEMA_CORRECTIONS} correction round(s): {all_errors[0]}"
                )
            print(f"  ❌ {tf} step still flagged after {MAX_STEP_SCHEMA_CORRECTIONS} "
                  f"correction round(s) — proceeding with best-effort output")
            break

        next_prompt = (
            _build_correction_prompt(all_errors, was_parse_failure) if all_errors
            else _build_wave_continuation_correction_prompt(wave_continuation_issues)
        )
        correction_round += 1

    in_tok, out_tok = total["input_tokens"], total["output_tokens"]
    print(f"  ✓ {tf} step tokens: {in_tok:,} in / {out_tok:,} out "
          f"/ {total['cache_write_tokens']:,} cache-write / {total['cache_read_tokens']:,} cache-read"
          f"  |  Cost: ${total_cost:.4f}")
    log_cost(symbol, profile_name, in_tok, out_tok, total_cost,
             [tf] if is_cached else [], "cascade_step")

    return output, total_cost
