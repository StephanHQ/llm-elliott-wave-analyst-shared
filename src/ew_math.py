"""
src/ew_math.py — Elliott Wave Fibonacci recalculation + validation
═══════════════════════════════════════════════════════════════════

The analysis LLM returns wave boundaries, Fib ratios, and size allocations.
This module recalculates exact prices from those inputs and corrects any
arithmetic the LLM got wrong.

Also validates:
  - Invalidation rules match trade direction
  - Every entry is on the safe side of the wave invalidation
  - Alternate caution levels are on the correct side of entry
  - Stop = invalidation (+ buffer)
  - Entry levels are ordered correctly
  - Targets are on the correct side of entry
"""

from __future__ import annotations

# ═══════════════════════════════════════════════════════════════
# VALID INVALIDATION RULES PER DIRECTION
# ═══════════════════════════════════════════════════════════════

_VALID_RULES_SHORT = {
    "count_invalidation_new_high",
    "wave_b_cannot_exceed_wave_a_origin",
    "degree_violation",
}

_VALID_RULES_LONG = {
    "wave_ii_cannot_retrace_beyond_wave_i_origin",
    "wave_iv_cannot_enter_wave_i",
    "degree_violation",
    "count_invalidation_new_high",
}

# ═══════════════════════════════════════════════════════════════
# WAVE-BOUNDARY MISLABELING GUARD
# ═══════════════════════════════════════════════════════════════
# A wave's terminus (where a retracement BEGAN) shouldn't sit almost exactly
# at today's price if the retracement is genuinely underway. If it does, AND
# the LLM's stated entry prices deviate sharply from what those boundaries +
# fib ratios imply, that's a strong sign active_wave_start_price/
# active_wave_end_price describe the wave currently forming, not the wave
# being retraced (see docs/session_2026-07-31_cli_migration.md).

_WAVE_END_NEAR_PRICE_PCT = 0.5   # active_wave_end_price this close to current price is suspicious
_LARGE_DEVIATION_PCT = 1.5       # stated-vs-recalculated deviation this large signals a boundary
                                  # error, not simple arithmetic sloppiness (5x the 0.3% correction trigger)
_LARGE_TARGET_DEVIATION_PCT = 1.5   # same idea, for target ext_ratio math (see detect_target_math_issues) —
                                     # deviations below this are still silently corrected as before;
                                     # above this, Claude gets one more turn to reconcile its own math first

# ═══════════════════════════════════════════════════════════════
# CORE RECALCULATION
# ═══════════════════════════════════════════════════════════════

def recalculate_fib_price(
    wave_start: float,
    wave_end: float,
    fib_ratio: float,
    direction: str,
) -> float:
    """
    Calculate a Fibonacci retrace price.

    A retrace moves back from wave_end toward wave_start:
      retrace_price = wave_end + (wave_start - wave_end) * fib_ratio

    This works for both up-waves and down-waves because the sign
    of (wave_start - wave_end) handles the direction automatically.
    """
    move = wave_start - wave_end  # signed: positive if wave went down, negative if up
    return round(wave_end + move * fib_ratio, 2)


def recalculate_extension_price(
    wave_start: float,
    wave_end: float,
    ext_ratio: float,
    projection_origin: float | None = None,
) -> float:
    """
    Calculate a Fibonacci extension price (for targets): take the BASIS wave's
    length (wave_end - wave_start), scale it by ext_ratio, and project it from
    projection_origin.

        target = projection_origin + (wave_end - wave_start) * ext_ratio

    projection_origin defaults to wave_start, which reproduces the previous
    formula EXACTLY — `wave_end + move*(ext_ratio-1)` is algebraically
    `wave_start + move*ext_ratio` — so every existing caller and every stored
    target is unaffected when the field is absent.

    It exists because that default can only express "this same wave runs
    further." Real Elliott projections routinely measure ONE wave's length from
    a DIFFERENT origin — the standard "wave 5 equals wave 1, measured from
    wave 4's termination" being the common case. Forcing those through the
    origin-locked formula produced 20%+ phantom deviations on arithmetically
    correct targets (observed on BTCUSD-20260826T2107: W5 = 1.0xW1 = 9,162.29pts
    projected from the W4 low at 73,972.18 gives 83,134.47, which the old
    formula "corrected" to 66,910.06 — the basis wave's own end). The model
    either burned correction rounds defending correct math, or re-parameterised
    onto a weaker basis just to satisfy the check.
    """
    move = wave_end - wave_start  # signed
    origin = wave_start if projection_origin is None else projection_origin
    return round(origin + move * ext_ratio, 2)


def recalculate_targets(
    targets: list,
    wave_start,
    wave_end,
    direction: str,
    trust_wave_boundaries: bool = True,
    projection_origin=None,
) -> dict:
    """
    Recalculate any target that supplies ext_ratio. Plain numbers, or dict
    targets without ext_ratio, pass through unchanged — recalculation is
    opt-in per target (see payload.py's targets instructions).

    projection_origin (optional) is the price the basis wave's scaled length is
    measured FROM; see recalculate_extension_price. None => wave_start, i.e.
    exactly the prior behaviour.
    """
    corrections: list[dict] = []
    warnings: list[str] = []
    recalced = []

    have_wave = trust_wave_boundaries and wave_start is not None and wave_end is not None
    if have_wave:
        wave_start = float(wave_start)
        wave_end = float(wave_end)

    for i, t in enumerate(targets):
        if not isinstance(t, dict) or "ext_ratio" not in t:
            recalced.append(t)
            continue

        stated_price = t.get("price", 0)
        ext_str = str(t.get("ext_ratio", ""))

        if not have_wave:
            warnings.append(
                f"Target {i}: ext_ratio '{ext_str}' given but wave boundaries "
                f"unavailable/untrusted — using stated price"
            )
            recalced.append(t)
            continue

        try:
            ext_ratio = float(ext_str)
        except (ValueError, TypeError):
            warnings.append(f"Target {i}: invalid ext_ratio '{ext_str}'")
            recalced.append(t)
            continue

        correct_price = recalculate_extension_price(
            wave_start, wave_end, ext_ratio, projection_origin)

        if stated_price and stated_price > 0:
            deviation = abs(stated_price - correct_price)
            deviation_pct = (deviation / correct_price * 100) if correct_price else 0

            if deviation_pct > 0.3:
                corrections.append({
                    "target_index": i,
                    "ext_ratio": ext_str,
                    "stated_price": stated_price,
                    "correct_price": correct_price,
                    "deviation_pts": round(deviation, 2),
                    "deviation_pct": round(deviation_pct, 2),
                    "action": "CORRECTED",
                })

        recalced.append({
            "price": correct_price,
            "ext_ratio": ext_str,
            "stated_price": stated_price if stated_price != correct_price else None,
        })

    return {"targets": recalced, "corrections": corrections, "warnings": warnings}


def detect_wave_continuation_issues(output: dict) -> list[str]:
    """
    Dry-run check for wave_continuation.targets ext_ratio math that doesn't
    add up — mirrors detect_target_math_issues() exactly, just scanning
    scenario wave counts (present at every cascade step) instead of signal
    targets (only present at the final/signals step). Reuses
    recalculate_targets() unchanged since wave_continuation.targets uses the
    identical {price, ext_ratio} shape as signal targets.

    Only flags LARGE deviations (_LARGE_TARGET_DEVIATION_PCT) — small ones
    are silently corrected in post_process_wave_continuations(). Safe to call
    speculatively: recalculate_targets() never mutates what it's given.
    """
    issues = []
    for s in output.get("scenarios", []):
        wc = s.get("wave_count")
        if not isinstance(wc, dict):
            continue
        wcont = wc.get("wave_continuation")
        if not isinstance(wcont, dict):
            continue
        wave_start = wcont.get("basis_wave_start_price")
        wave_end = wcont.get("basis_wave_end_price")
        origin = wcont.get("projection_origin_price")
        t_recalc = recalculate_targets(
            wcont.get("targets", []), wave_start, wave_end, s.get("direction_bias", "BULLISH"),
            projection_origin=origin)
        origin_desc = ("projection_origin_price" if origin is not None
                       else "basis_wave_start_price (no projection_origin_price given)")
        for c in t_recalc["corrections"]:
            if c["deviation_pct"] > _LARGE_TARGET_DEVIATION_PCT:
                sid = s.get("scenario_id", "?")
                issues.append(
                    f"Scenario {sid} wave_continuation: target[{c['target_index']}] stated "
                    f"price {c['stated_price']} doesn't match its own ext_ratio {c['ext_ratio']} — "
                    f"target_price = {origin_desc} + (basis_wave_end_price - "
                    f"basis_wave_start_price) × ext_ratio gives {c['correct_price']} "
                    f"({c['deviation_pct']}% off, {c['deviation_pts']}pts). Either fix the "
                    f"arithmetic, or — if you are projecting this wave's length from a "
                    f"DIFFERENT price than the basis wave's own start (e.g. wave 5 = 1.0 x "
                    f"wave 1 measured from the wave 4 low) — set projection_origin_price to "
                    f"the price you are measuring from."
                )
    return issues


def post_process_wave_continuations(output: dict) -> dict:
    """
    Final-pass silent correction for wave_continuation.targets across every
    scenario in the fully assembled output — mirrors how signal targets get
    recalculated in post_process_ew_signal(), just applied once globally
    here since wave_continuation lives on scenarios, not per-signal.
    """
    for s in output.get("scenarios", []):
        # wave_count is the latest (finest) reading; wave_count_history carries
        # each coarser timeframe's own reading of the same scenario (see
        # delta.py::merge_cascade_scenarios). Both are shown to the user, so
        # both get the same math treatment — a corrected 1D number sitting
        # above an unchecked 1W number would be worse than not showing it.
        for wc in [s.get("wave_count")] + list(s.get("wave_count_history") or []):
            if not isinstance(wc, dict):
                continue
            wcont = wc.get("wave_continuation")
            if not isinstance(wcont, dict):
                continue
            where = f" [{wc['timeframe']}]" if wc.get("timeframe") else ""
            t_recalc = recalculate_targets(
                wcont.get("targets", []),
                wcont.get("basis_wave_start_price"), wcont.get("basis_wave_end_price"),
                s.get("direction_bias", "BULLISH"),
                projection_origin=wcont.get("projection_origin_price"))
            if t_recalc["corrections"]:
                for c in t_recalc["corrections"]:
                    print(f"  ⚠ EW math fix scenario {s.get('scenario_id', '?')}{where} "
                          f"wave_continuation target[{c['target_index']}]: ext {c['ext_ratio']} "
                          f"stated {c['stated_price']} → correct {c['correct_price']} "
                          f"({c['deviation_pts']}pts / {c['deviation_pct']}% off)")
                s.setdefault("ew_corrections", []).extend(t_recalc["corrections"])
            wcont["targets"] = t_recalc["targets"]
    return output


def detect_target_math_issues(output: dict) -> list[str]:
    """
    Dry-run check for target ext_ratio math that doesn't add up — used inside
    src/engine/claude.py's correction-round loop BEFORE Python commits to
    silently correcting it, so Claude gets one more turn to reconcile its own
    extension math first (mirrors detect_ew_boundary_issues' pattern).

    Only flags LARGE deviations (_LARGE_TARGET_DEVIATION_PCT) — small ones
    (>0.3%, the existing recalculate_targets() threshold) are still corrected
    silently in the final post-processing pass, same as before. A large
    deviation here is far more likely to be genuine bad arithmetic than a
    boundary-mislabeling-style ambiguity, since by this point
    active_wave_start_price/active_wave_end_price have already survived the
    wave-boundary guard — so unlike that guard, there is no "revert to
    Claude's stated price" fallback for targets; if Claude doesn't fix it
    after this turn, Python's recalculation is trusted as the final answer.

    Safe to call speculatively: recalculate_targets() never mutates the
    signal dict it's given, so nothing is committed by checking.
    """
    issues = []
    for sig in output.get("signals", []):
        if sig.get("signal_type") == "NO_TRADE":
            continue
        trigger = sig.get("entry_trigger", {})
        if not trigger.get("entry_model", "").startswith("ew_"):
            continue
        levels = trigger.get("confirmation_levels", {})
        wave_start = levels.get("active_wave_start_price")
        wave_end = levels.get("active_wave_end_price")
        origin = levels.get("active_wave_projection_origin_price")
        t_recalc = recalculate_targets(
            sig.get("targets", []), wave_start, wave_end, sig.get("direction", "LONG"),
            projection_origin=origin)
        for c in t_recalc["corrections"]:
            if c["deviation_pct"] > _LARGE_TARGET_DEVIATION_PCT:
                sid = sig.get("signal_id", "?")[:8]
                issues.append(
                    f"Signal {sid}: target[{c['target_index']}] stated price "
                    f"{c['stated_price']} doesn't match its own ext_ratio {c['ext_ratio']} — "
                    f"target_price = {'active_wave_projection_origin_price' if origin is not None else 'active_wave_start_price'} "
                    f"+ (active_wave_end_price - active_wave_start_price) × ext_ratio gives "
                    f"{c['correct_price']} ({c['deviation_pct']}% off, {c['deviation_pts']}pts). "
                    f"Either fix the arithmetic, or — if you are projecting the active wave's "
                    f"LENGTH from a different price than its own start (e.g. wave 5 = 1.0 × "
                    f"wave 1 measured from the wave 4 low) — set "
                    f"active_wave_projection_origin_price to the price you are measuring from. "
                    f"Dropping ext_ratio to give a plain number also works but forfeits the check."
                )
    return issues


# ═══════════════════════════════════════════════════════════════
# RECALCULATE ALL ENTRY LEVELS
# ═══════════════════════════════════════════════════════════════

def recalculate_entry_levels(levels: dict, direction: str, current_price: float = 0) -> dict:
    """
    Takes the LLM's confirmation_levels and recalculates entry_levels
    prices from wave boundaries + fib ratios.

    Returns a new dict with:
      - corrected entry_levels (prices recalculated)
      - corrections log (what was changed)
      - warnings list
      - boundary_suspect: True if active_wave_end_price looks like it may be
        the wrong wave (see module docstring above _WAVE_END_NEAR_PRICE_PCT).
        This function only detects — it never mutates prices itself; the
        caller decides what to do about a suspect boundary.
    """
    wave_start = levels.get("active_wave_start_price")
    wave_end = levels.get("active_wave_end_price")
    entry_levels = levels.get("entry_levels", [])
    invalidation = levels.get("wave_invalidation_price")
    inv_rule = levels.get("wave_invalidation_rule", "")
    alt_caution = levels.get("alternate_count_caution_price")
    alt_desc = levels.get("alternate_count_description", "")

    corrections = []
    warnings = []
    is_short = direction.upper() in ("SHORT", "BEARISH")

    result = {
        "entry_levels": [],
        "corrections": corrections,
        "warnings": warnings,
        "valid": True,
        "boundary_suspect": False,
    }

    # ── Validate we have wave boundaries ──
    if wave_start is None or wave_end is None:
        if entry_levels:
            # at_market or break_confirm model — no recalc needed
            result["entry_levels"] = entry_levels
            return result
        warnings.append("Missing active_wave_start_price or active_wave_end_price")
        result["valid"] = False
        return result

    wave_start = float(wave_start)
    wave_end = float(wave_end)
    move = abs(wave_start - wave_end)

    if move < 0.01:
        warnings.append(f"Wave move is near-zero: {wave_start} → {wave_end}")
        result["valid"] = False
        return result

    # ── Recalculate each entry level ──
    total_size = 0.0
    recalced = []

    for i, entry in enumerate(entry_levels):
        if not isinstance(entry, dict):
            continue

        stated_price = entry.get("price", 0)
        fib_str = str(entry.get("fib_ratio", "0.5"))
        size_pct = float(entry.get("size_pct", 0))

        # Handle special ratios
        if fib_str == "at_market":
            recalced.append(entry)
            total_size += size_pct
            continue

        try:
            fib_ratio = float(fib_str)
        except (ValueError, TypeError):
            warnings.append(f"Entry {i}: invalid fib_ratio '{fib_str}'")
            recalced.append(entry)
            total_size += size_pct
            continue

        # Calculate correct price
        correct_price = recalculate_fib_price(
            wave_start, wave_end, fib_ratio, direction
        )

        # Check deviation
        if stated_price and stated_price > 0:
            deviation = abs(stated_price - correct_price)
            deviation_pct = (deviation / correct_price * 100) if correct_price else 0

            if deviation_pct > 0.3:
                corrections.append({
                    "entry_index": i,
                    "fib_ratio": fib_str,
                    "stated_price": stated_price,
                    "correct_price": correct_price,
                    "deviation_pts": round(deviation, 2),
                    "deviation_pct": round(deviation_pct, 2),
                    "action": "CORRECTED",
                })

        recalced.append({
            "price": correct_price,
            "fib_ratio": fib_str,
            "size_pct": size_pct,
            "stated_price": stated_price if stated_price != correct_price else None,
        })
        total_size += size_pct

    # ── Detect suspected wave-boundary mislabeling ──
    wave_end_suspect = False
    if current_price and current_price > 0:
        wave_end_dev_pct = abs(wave_end - current_price) / current_price * 100
        wave_end_suspect = wave_end_dev_pct < _WAVE_END_NEAR_PRICE_PCT
        if wave_end_suspect:
            warnings.append(
                f"active_wave_end_price ({wave_end}) is within {_WAVE_END_NEAR_PRICE_PCT}% "
                f"of current price ({current_price}) — verify this is the wave BEING "
                f"RETRACED, not the wave currently forming."
            )

    large_deviation = any(c["deviation_pct"] > _LARGE_DEVIATION_PCT for c in corrections)
    if wave_end_suspect and large_deviation:
        result["boundary_suspect"] = True
        warnings.append(
            "SUSPECTED WAVE BOUNDARY MISLABEL: wave_end suspiciously close to current "
            f"price AND stated vs. recalculated entries deviate >{_LARGE_DEVIATION_PCT}%."
        )

    # ── Validate size_pct sums to ~1.0 ──
    if recalced and abs(total_size - 1.0) > 0.05:
        warnings.append(
            f"entry_levels size_pct sums to {total_size:.2f}, not 1.0 — normalizing"
        )
        if total_size > 0:
            for entry in recalced:
                entry["size_pct"] = round(entry["size_pct"] / total_size, 3)

    # ── Validate entry ordering — check for near-duplicates ──
    prices = [e["price"] for e in recalced if e.get("price")]
    if len(prices) >= 2:
        if len(set(round(p, 0) for p in prices)) < len(prices):
            warnings.append("Some entry levels are nearly identical")

    result["entry_levels"] = recalced

    # ── Validate invalidation rule matches direction ──
    if inv_rule:
        valid_rules = _VALID_RULES_SHORT if is_short else _VALID_RULES_LONG
        if inv_rule not in valid_rules:
            warnings.append(
                f"Invalidation rule '{inv_rule}' is unusual for "
                f"{'SHORT' if is_short else 'LONG'} direction"
            )

    # ── Validate every entry is on the safe side of the invalidation ──
    # Entry by entry, not on the average: a single entry beyond the invalidation
    # is an order at a price where the count is already broken. (Live case
    # SPXUSD 14 Sep 2026: entries 7651.02 / 7690.12 against an invalidation of
    # 7681.19. The average, 7670.57, sat on the safe side and hid it.)
    # A warning here, on the recalculated entry levels. The hard rule is
    # src/engine/validation.py's final_check on the final prices
    # (config.REJECT_ENTRY_BEYOND_INVALIDATION).
    if invalidation is not None and prices:
        inv = float(invalidation)
        beyond = [p for p in prices if (p >= inv if is_short else p <= inv)]
        if beyond:
            label, side = ("SHORT", "above") if is_short else ("LONG", "below")
            entries = (f"entry {beyond[0]} is" if len(beyond) == 1 else
                       f"entries {', '.join(str(p) for p in beyond)} are")
            warnings.append(
                f"{label} {entries} at or {side} the wave invalidation {inv}, where "
                f"the count is already broken (entries with a fib_ratio are retracements "
                f"of the active wave {wave_start} → {wave_end})"
            )

    # ── Validate alternate caution is on the LOSING side ──
    if alt_caution is not None and prices:
        alt = float(alt_caution)
        avg_entry = sum(prices) / len(prices)

        if is_short and alt < avg_entry:
            warnings.append(
                f"SHORT alternate_caution {alt} is below avg entry {avg_entry:.2f} — "
                f"should be ABOVE entry where the bullish alternate gains credibility. "
                f"'{alt_desc}'"
            )
        elif not is_short and alt > avg_entry:
            warnings.append(
                f"LONG alternate_caution {alt} is above avg entry {avg_entry:.2f} — "
                f"should be BELOW entry where the bearish alternate gains credibility. "
                f"'{alt_desc}'"
            )

    return result


def detect_ew_boundary_issues(output: dict, current_price: float) -> list[str]:
    """
    Dry-run check for suspected wave-boundary mislabeling, used inside
    src/engine/claude.py's correction-round loop BEFORE Python commits to
    any price recalculation — gives the LLM a chance to self-correct via
    --resume instead of Python silently guessing which price to trust.

    Safe to call speculatively: recalculate_entry_levels() never mutates
    the levels dict it's given, so nothing is committed by checking.
    """
    issues = []
    for sig in output.get("signals", []):
        if sig.get("signal_type") == "NO_TRADE":
            continue
        trigger = sig.get("entry_trigger", {})
        if not trigger.get("entry_model", "").startswith("ew_"):
            continue
        levels = trigger.get("confirmation_levels", {})
        direction = sig.get("direction", "LONG")
        recalc = recalculate_entry_levels(levels, direction, current_price)
        if recalc.get("boundary_suspect"):
            sid = sig.get("signal_id", "?")[:8]
            issues.append(
                f"Signal {sid} ({direction}): active_wave_end_price "
                f"({levels.get('active_wave_end_price')}) is suspiciously close to "
                f"current price ({current_price}), and your stated entry prices deviate "
                f">{_LARGE_DEVIATION_PCT}% from what active_wave_start_price/"
                f"active_wave_end_price + fib_ratio imply. This usually means these "
                f"boundaries describe the wave CURRENTLY FORMING, not the wave being "
                f"RETRACED."
            )
    return issues


# ═══════════════════════════════════════════════════════════════
# VALIDATE TARGETS DIRECTION
# ═══════════════════════════════════════════════════════════════

def validate_targets_direction(
    targets: list,
    entry_prices: list[float],
    direction: str,
) -> list[dict]:
    """
    Validate that targets are on the correct side of entry.
    Returns list of issues found.
    """
    if not targets or not entry_prices:
        return []

    avg_entry = sum(entry_prices) / len(entry_prices)
    is_short = direction.upper() in ("SHORT", "BEARISH")
    issues = []

    for i, t in enumerate(targets):
        t_price = _extract_price(t)
        if t_price <= 0:
            continue

        if is_short and t_price > avg_entry:
            issues.append({
                "target_index": i,
                "target_price": t_price,
                "avg_entry": round(avg_entry, 2),
                "issue": f"SHORT target {t_price} is ABOVE entry {avg_entry:.2f}",
            })
        elif not is_short and t_price < avg_entry:
            issues.append({
                "target_index": i,
                "target_price": t_price,
                "avg_entry": round(avg_entry, 2),
                "issue": f"LONG target {t_price} is BELOW entry {avg_entry:.2f}",
            })

    return issues


# ═══════════════════════════════════════════════════════════════
# RECALCULATE STOP FROM INVALIDATION
# ═══════════════════════════════════════════════════════════════

def calculate_stop_from_invalidation(
    invalidation_price: float,
    direction: str,
    buffer_pct: float = 0.15,
) -> float:
    """
    Derive stop_loss from wave_invalidation_price + buffer.

    Buffer is added on the LOSING side:
      - SHORT: stop = invalidation + buffer (above)
      - LONG:  stop = invalidation - buffer (below)
    """
    buffer = invalidation_price * buffer_pct / 100
    is_short = direction.upper() in ("SHORT", "BEARISH")

    if is_short:
        return round(invalidation_price + buffer, 2)
    else:
        return round(invalidation_price - buffer, 2)


# ═══════════════════════════════════════════════════════════════
# FULL SIGNAL POST-PROCESSING
# ═══════════════════════════════════════════════════════════════

def post_process_ew_signal(signal: dict, current_price: float = 0) -> dict:
    """
    Full post-processing for an EW-model signal:
      1. Recalculate entry_levels from wave boundaries + fib ratios (falls
         back to Claude's stated prices instead if the boundaries still look
         mislabeled after call_claude()'s correction-round loop — see
         recalculate_entry_levels()'s boundary_suspect)
      2. Validate invalidation rule vs direction
      3. Validate alternate caution side
      4. Recalculate targets with an ext_ratio, then validate direction
      5. Recalculate stop from invalidation + buffer
      6. Update entry_zone to span recalculated entries

    The entries are always retracements of the wave named in
    active_wave_start_price / active_wave_end_price, as the model is told. If
    the model placed its own entry prices on a different leg, the recalculated
    entries can land beyond its invalidation level and even beyond its stop.
    Seen live on 27 Aug 2026 (SPXUSD swing, XAUUSD intraday): the model's
    entries sat on the latest leg, from active_wave_projection_origin_price to
    the wave end, while it named the larger wave that its targets project.
    This module only warns about that; src/engine/validation.py rejects a
    signal whose final stop, entry zone and targets are out of order.

    Mutates and returns the signal dict.
    """
    trigger = signal.get("entry_trigger", {})
    model = trigger.get("entry_model", "")

    if not model.startswith("ew_"):
        return signal

    levels = trigger.get("confirmation_levels", {})
    direction = signal.get("direction", "LONG")

    # ── 1. Recalculate entry levels ──
    recalc = recalculate_entry_levels(levels, direction, current_price)

    if recalc.get("boundary_suspect"):
        # Wave boundaries still look suspect after the correction-round loop
        # in call_claude() gave the LLM a chance to self-correct (or this
        # signal bypassed that loop entirely, e.g. historical_analysis.py's
        # one-shot backtest path). Don't ship Python's recalculation from a
        # likely-wrong wave — fall back to Claude's own stated prices and
        # flag the signal for human review instead of silently guessing.
        for entry in recalc["entry_levels"]:
            if isinstance(entry, dict) and entry.get("stated_price"):
                entry["price"] = entry["stated_price"]
                entry["stated_price"] = None
        recalc["corrections"] = []
        signal["ew_boundary_suspect"] = True
        print(f"  ⚠ Wave boundaries still suspect — reverted to Claude's stated "
              f"entry prices and flagged signal for review")

    if recalc["corrections"]:
        for c in recalc["corrections"]:
            print(f"  ⚠ EW math fix entry[{c['entry_index']}]: "
                  f"fib {c['fib_ratio']} stated {c['stated_price']} "
                  f"→ correct {c['correct_price']} "
                  f"({c['deviation_pts']}pts / {c['deviation_pct']}% off)")

        signal["ew_math_corrected"] = True
        signal.setdefault("ew_corrections", []).extend(recalc["corrections"])

    for w in recalc["warnings"]:
        print(f"  ⚠ EW validation: {w}")

    signal.setdefault("ew_warnings", []).extend(recalc["warnings"])

    # Update the entry_levels in confirmation_levels
    levels["entry_levels"] = recalc["entry_levels"]

    # ── 2. Update entry_zone to match recalculated prices ──
    entry_prices = [
        e["price"] for e in recalc["entry_levels"]
        if isinstance(e, dict) and e.get("price", 0) > 0
    ]

    if entry_prices:
        new_zone = [min(entry_prices), max(entry_prices)]
        old_zone = signal.get("entry_zone", [])

        if old_zone != new_zone:
            signal["entry_zone"] = new_zone
            if old_zone:
                print(f"  📐 Entry zone adjusted: {old_zone} → {new_zone}")

    # ── 3. Recalculate stop from invalidation ──
    inv_price = levels.get("wave_invalidation_price")
    if inv_price is not None:
        correct_stop = calculate_stop_from_invalidation(
            float(inv_price), direction
        )
        current_stop = signal.get("stop_loss", 0)

        if current_stop and abs(current_stop - correct_stop) > 1.0:
            print(f"  📐 Stop adjusted: {current_stop} → {correct_stop} "
                  f"(invalidation {inv_price} + buffer)")
            signal["stop_loss"] = correct_stop

    # ── 4. Recalculate targets (ext_ratio), then validate direction ──
    targets = signal.get("targets", [])
    if targets:
        t_recalc = recalculate_targets(
            targets, levels.get("active_wave_start_price"), levels.get("active_wave_end_price"),
            direction, trust_wave_boundaries=not signal.get("ew_boundary_suspect", False),
            projection_origin=levels.get("active_wave_projection_origin_price"),
        )
        if t_recalc["corrections"]:
            for c in t_recalc["corrections"]:
                print(f"  ⚠ EW math fix target[{c['target_index']}]: ext {c['ext_ratio']} "
                      f"stated {c['stated_price']} → correct {c['correct_price']} "
                      f"({c['deviation_pts']}pts / {c['deviation_pct']}% off)")
            signal["ew_math_corrected"] = True
            signal.setdefault("ew_corrections", []).extend(t_recalc["corrections"])
        for w in t_recalc["warnings"]:
            print(f"  ⚠ EW validation: {w}")
        signal.setdefault("ew_warnings", []).extend(t_recalc["warnings"])
        signal["targets"] = targets = t_recalc["targets"]

    if entry_prices:
        target_issues = validate_targets_direction(targets, entry_prices, direction)
        for issue in target_issues:
            print(f"  ❌ EW target error: {issue['issue']}")
        if target_issues:
            signal.setdefault("ew_warnings", []).extend(
                [i["issue"] for i in target_issues]
            )

    return signal


def post_process_all_ew_signals(output: dict, current_price: float = 0) -> dict:
    """
    Run EW math correction on all signals in an analysis output.
    Called from src/engine/validation.py after standard validation.
    """
    signals = output.get("signals", [])
    ew_count = 0

    for sig in signals:
        if sig.get("signal_type") == "NO_TRADE":
            continue
        trigger = sig.get("entry_trigger", {})
        if trigger.get("entry_model", "").startswith("ew_"):
            ew_count += 1
            post_process_ew_signal(sig, current_price)

    if ew_count:
        print(f"  📐 EW math validation: {ew_count} signal(s) checked")

    return output


# ═══════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════

def _extract_price(t) -> float:
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, dict):
        return float(t.get("price", t.get("level", t.get("value", 0))))
    try:
        return float(t)
    except (ValueError, TypeError):
        return 0.0