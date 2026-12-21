"""
src/engine/validation.py — R:R, entry zone, stop, target, confirmation validation
                           + EW Fibonacci math recalculation
"""

from .. import config
from ..config import (
    MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET, RR_TOLERANCE,
    ENTRY_AT_PRICE_THRESHOLD_PCT,
)
from ..smc_conditions import (
    validate_stop_structural,
    validate_targets_structural,
    validate_confirmation_levels,
    price_matches_structural_level,
    _extract_target_price,
)
from ..ew_math import post_process_all_ew_signals, post_process_wave_continuations

def validate_rr(signal: dict) -> dict:
    """Reward to risk of one signal, from its entry zone, stop and targets.

    blended_rr is the measure the minimum applies to
    (MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET in src/config.py):

        risk       = from the middle of the entry zone to the stop
        reward     = from the middle of the entry zone to the average target
        blended_rr = reward / risk, rounded to 2 decimals

    Both distances count in the trade's favour (a LONG gains as price rises,
    a SHORT as it falls), so a stop or target on the wrong side lowers the
    number instead of passing for a bigger trade. If the stop is not on the
    losing side of the zone middle there is no risk to measure: blended_rr is
    None and the minimum is not met. The minimum is compared with blended_rr
    as shown, rounded.

    best_rr (best end of the zone to the farthest target) and first_target_rr
    are information only; no decision uses them.

    A signal without an entry zone, stop or usable target price, or with its
    stop exactly at the zone middle, gets only {"valid": False, "reason": ...}.
    """
    entry = signal.get("entry_zone", [])
    stop = signal.get("stop_loss", 0)
    targets = signal.get("targets", [])
    direction = signal.get("direction", "LONG")
    stated_rr = signal.get("risk_reward")

    if not entry or not stop or not targets:
        return {"valid": False, "reason": "missing entry/stop/targets"}

    zone_low, zone_high = min(entry), max(entry)
    mid_entry = (zone_low + zone_high) / 2
    if mid_entry == stop:
        return {"valid": False, "reason": "zero risk (entry == stop)"}

    t_prices = [p for p in (_extract_target_price(t) for t in targets) if p > 0]
    if not t_prices:
        return {"valid": False, "reason": "no valid target prices"}

    side = -1 if direction == "SHORT" else 1      # the direction price must move to pay
    risk = side * (mid_entry - stop)
    avg_target = sum(t_prices) / len(t_prices)
    if risk > 0:
        blended_rr = round(side * (avg_target - mid_entry) / risk, 2)
        first_rr = round(side * (t_prices[0] - mid_entry) / risk, 2)
    else:
        blended_rr = first_rr = None

    best_entry = zone_low if side == 1 else zone_high
    best_risk = side * (best_entry - stop)
    best_reward = max(side * (t - best_entry) for t in t_prices)
    best_rr = round(best_reward / best_risk, 2) if best_risk > 0 else None

    try:
        stated = float(str(stated_rr).replace(":1", "").strip()) if stated_rr else 0
    except (ValueError, TypeError):
        stated = 0

    rr_mismatch = (stated > 0 and blended_rr is not None
                   and abs(blended_rr - stated) > RR_TOLERANCE)
    meets_minimum = (blended_rr is not None
                     and blended_rr >= MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET)

    return {
        "valid": meets_minimum,
        "stated_rr": stated, "blended_rr": blended_rr, "best_rr": best_rr,
        # risk_points is negative when the stop is on the profit side of the zone middle
        "first_target_rr": first_rr, "risk_points": round(risk, 2),
        "mid_entry": round(mid_entry, 2), "rr_mismatch": rr_mismatch,
        "meets_minimum": meets_minimum,
        "min_rr": MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET,
    }

def validate_entry_zone(signal: dict, structural_levels: dict,
                         current_price: float) -> dict:
    entry = signal.get("entry_zone", [])
    entry_ref = signal.get("entry_trigger", {}).get("entry_zone_reference", "")

    if not entry:
        return {"valid": False, "flag": "REJECT", "reason": "no entry zone"}

    mid_entry = (entry[0] + entry[-1]) / 2 if len(entry) > 1 else entry[0]
    distance = abs(mid_entry - current_price)
    pct_away = (distance / current_price * 100) if current_price > 0 else 0
    is_at_price = pct_away < ENTRY_AT_PRICE_THRESHOLD_PCT

    matched_level = None
    for zone_type in ("demand_zones", "supply_zones", "fvg_bullish", "fvg_bearish",
                        "consolidation_ranges", "breaker_blocks"):
        for lvl in structural_levels.get(zone_type, []):
            lo = lvl.get("price_low", lvl.get("price", 0))
            hi = lvl.get("price_high", lvl.get("price", 0))
            if lo == hi:
                if entry[0] * 0.997 <= lo <= entry[-1] * 1.003:
                    matched_level = lvl
                    break
            else:
                if max(entry[0], lo) <= min(entry[-1], hi):
                    matched_level = lvl
                    break
        if matched_level:
            break

    if not matched_level:
        for pt_type in ("swing_highs", "swing_lows", "fib_levels"):
            for lvl in structural_levels.get(pt_type, []):
                p = lvl.get("price", 0)
                if p and entry[0] * 0.997 <= p <= entry[-1] * 1.003:
                    matched_level = lvl
                    break
            if matched_level:
                break

    has_ref = matched_level is not None or bool(entry_ref)

    if is_at_price and not has_ref:
        flag, reason = "REJECT", (f"Entry {mid_entry:.0f} is at current price "
                                   f"{current_price:.0f} with no structural reference")
    elif is_at_price and has_ref:
        ref_name = matched_level.get("type", entry_ref) if matched_level else entry_ref
        flag, reason = "WARN", f"Entry at current price, structural ref: {ref_name}"
    elif not has_ref:
        flag, reason = "WARN", (f"Entry {mid_entry:.0f} ({pct_away:.1f}% from price) "
                                 f"has no structural level match")
    else:
        # has_ref may come from the model's entry_zone_reference alone, with no
        # structural level matched, so matched_level can be None here.
        ref_name = matched_level.get("type", "?") if matched_level else entry_ref
        dir_label = "below" if mid_entry < current_price else "above"
        flag, reason = "OK", f"Entry {pct_away:.1f}% {dir_label} price, aligned with {ref_name}"

    return {
        "valid": flag != "REJECT", "flag": flag, "reason": reason,
        "distance_from_price_pct": round(pct_away, 2),
        "is_at_current_price": is_at_price,
        "matched_level": matched_level,
        "has_structural_ref": has_ref, "entry_ref": entry_ref,
    }


# Signal types that are trades. INVALIDATED withdraws an earlier signal and
# NO_TRADE holds no position, so the final checks never reject either.
TRADE_SIGNAL_TYPES = ("NEW", "UPDATE")


def check_trade_geometry(signal: dict) -> list[str]:
    """What is out of order among a trade's stop, entry zone and targets.

    On its final prices every trade must read:

        LONG:   stop  <  entry zone low   <=  entry zone high  <  every target
        SHORT:  stop  >  entry zone high  >=  entry zone low   >  every target

    A stop inside the entry zone means part of the position would be opened
    beyond its own stop; a target inside or behind the zone would be a loss.
    Returns the problems in plain words; an empty list means the order is right.
    """
    direction = signal.get("direction")
    entry = signal.get("entry_zone") or []
    stop = signal.get("stop_loss")
    targets = signal.get("targets") or []

    if direction not in ("LONG", "SHORT"):
        return [f"direction must be LONG or SHORT, not {direction!r}"]
    if not entry or not stop or not targets:
        return ["entry zone, stop or targets missing"]

    low, high = min(entry), max(entry)
    zone = f"{low}" if low == high else f"{low}-{high}"
    problems = []
    if direction == "LONG" and not stop < low:
        problems.append(f"LONG stop {stop} is not below the entry zone {zone}")
    if direction == "SHORT" and not stop > high:
        problems.append(f"SHORT stop {stop} is not above the entry zone {zone}")
    for i, t in enumerate(targets, start=1):
        price = _extract_target_price(t)
        if price <= 0:
            problems.append(f"target {i} has no usable price ({t!r})")
        elif direction == "LONG" and not price > high:
            problems.append(f"LONG target {i} at {price} is not above the entry zone {zone}")
        elif direction == "SHORT" and not price < low:
            problems.append(f"SHORT target {i} at {price} is not below the entry zone {zone}")
    return problems


def _confirmation_levels(signal: dict) -> dict:
    """A signal's confirmation levels: in entry_trigger on a run's signal, at
    the top level on a trades.jsonl row."""
    return ((signal.get("entry_trigger") or {}).get("confirmation_levels")
            or signal.get("confirmation_levels") or {})


def check_entries_vs_invalidation(signal: dict) -> list[str]:
    """Entries at or beyond the wave invalidation, in plain words; [] if none.

    An Elliott wave signal names the price where its count is broken
    (confirmation_levels.wave_invalidation_price), and its stop sits beyond
    it. Every entry must be on the safe side of that price: both ends of the
    entry zone and every entry level. An entry at or beyond it is an order
    placed where the count is already broken; between the invalidation and
    the stop it has almost no room left before the stop. A signal that names
    no invalidation (or a price of zero or less) is not checked.
    """
    levels = _confirmation_levels(signal)
    direction = signal.get("direction")
    try:
        inv = float(levels.get("wave_invalidation_price"))
    except (TypeError, ValueError):
        return []
    if inv <= 0 or direction not in ("LONG", "SHORT"):
        return []
    prices = [float(z) for z in signal.get("entry_zone") or []]
    prices += [float(e["price"]) for e in levels.get("entry_levels") or []
               if isinstance(e, dict) and e.get("price") is not None]
    beyond = sorted({p for p in prices if (p >= inv if direction == "SHORT" else p <= inv)})
    if not beyond:
        return []
    side = "above" if direction == "SHORT" else "below"
    which = (f"entry {beyond[0]:g} is" if len(beyond) == 1 else
             f"entries {', '.join(f'{p:g}' for p in beyond)} are")
    return [f"{direction} {which} at or {side} the wave invalidation {inv:g}, "
            f"where the count is already broken"]


def _recalculation_note(signal: dict) -> str | None:
    """The entries the Elliott wave recalculation moved, in plain words, if any."""
    moved = [c for c in signal.get("ew_corrections") or [] if "entry_index" in c]
    if not moved:
        return None
    levels = signal.get("entry_trigger", {}).get("confirmation_levels", {})
    moves = ", ".join(f"{c['stated_price']} → {c['correct_price']}" for c in moved)
    return (f"the Elliott wave recalculation moved the model's entries {moves} "
            f"(retracements of the active wave {levels.get('active_wave_start_price')} → "
            f"{levels.get('active_wave_end_price')})")


def _reject(signal: dict, check: str, reasons: list[str]) -> None:
    """Make a signal NO_TRADE and keep the reason on the signal itself.

    The type the model gave it (NEW or UPDATE) is kept as proposed_signal_type:
    src/engine/history.py records the rejected trade in trades.jsonl (issued
    false) so the scorer can play it as a shadow trade, which shows what the
    checks remove. It is never traded.
    """
    signal["proposed_signal_type"] = signal.get("signal_type")
    signal["signal_type"] = "NO_TRADE"
    signal["rejected_by"] = check
    signal["rejection_reasons"] = reasons
    signal["notes"] = "Rejected: " + "; ".join(reasons)


def _lead_direction(output: dict) -> str | None:
    """Direction of the scenario the run actually commits to."""
    scenarios = [s for s in output.get("scenarios", []) if s.get("direction_bias")]
    if not scenarios:
        return None
    lead = max(scenarios, key=lambda s: s.get("probability_pct") or 0)
    return lead.get("direction_bias")


def annotate_lead_coherence(output: dict) -> dict:
    """Mark every signal that bets against its own run's lead scenario.

    Recorded on the signal itself rather than acted on here: this is metadata,
    and the suppression decision belongs to the presentation layer. See
    SUPPRESS_SIGNALS_CONTRADICTING_LEAD in src/config.py for why.
    """
    lead = _lead_direction(output)
    for sig in output.get("signals", []):
        d = sig.get("direction")
        if lead in ("BULLISH", "BEARISH") and d in ("LONG", "SHORT"):
            aligned = (lead == "BULLISH" and d == "LONG") or \
                      (lead == "BEARISH" and d == "SHORT")
            sig["contradicts_lead_scenario"] = not aligned
            sig["lead_scenario_bias"] = lead
        else:
            # NEUTRAL lead, or a signal with no direction — nothing to contradict.
            sig["contradicts_lead_scenario"] = False
            sig["lead_scenario_bias"] = lead
    return output


def final_check(signal: dict, rr_val: dict | None = None) -> tuple[str | None, list[str]]:
    """The final check a trade fails on its own prices, and why.

    In order:
      1. trade_geometry: the stop, entry zone and targets must be in order
         (check_trade_geometry);
      2. wave_invalidation: no entry at or beyond the wave invalidation
         (check_entries_vs_invalidation), while
         config.REJECT_ENTRY_BEYOND_INVALIDATION is True;
      3. reward_to_risk: from the middle of the entry zone to the average
         target, at least MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET (validate_rr).
    Returns the failed check's name and the reasons in plain words, or
    (None, []) when the trade passes. rr_val is validate_rr(signal) when the
    caller already has it.

    _final_checks rejects a signal on it when a run makes it, and the scorer
    (src/backtest.py) applies it again to every recorded row, so a rule
    added here reaches both.
    """
    problems = check_trade_geometry(signal)
    if problems:
        return "trade_geometry", problems
    if config.REJECT_ENTRY_BEYOND_INVALIDATION:
        beyond = check_entries_vs_invalidation(signal)
        if beyond:
            return "wave_invalidation", beyond
    rr_val = validate_rr(signal) if rr_val is None else rr_val
    if rr_val.get("meets_minimum"):
        return None, []
    if "blended_rr" in rr_val:
        reason = (f"reward to risk {rr_val['blended_rr']} from the middle of the entry "
                  f"zone to the average target is below the minimum "
                  f"{MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET} (risk "
                  f"{rr_val['risk_points']} points; best case {rr_val['best_rr']})")
    else:
        reason = rr_val.get("reason", "reward to risk could not be measured")
    return "reward_to_risk", [reason]


def _structure_checks(sig: dict, structural: dict, price: float) -> dict:
    """The structure checks on a signal's prices, printed and recorded on the signal.

    entry: validate_entry_zone; stop: validate_stop_structural; targets:
    validate_targets_structural; confirm: validate_confirmation_levels
    (src/smc_conditions.py), each against the run's structural levels. The
    results are kept on the signal as entry_validation, stop_validation,
    target_validation and confirm_validation. A stop, target or confirmation
    result with a problem also sets stop_warning, target_warning or
    confirm_warning, and one without removes it. Nothing is rejected here:
    _final_checks applies the entry check's REJECT. Returns the four results.
    """
    sid = sig.get("signal_id", "?")[:8]
    direction = sig.get("direction", "?")
    stop = sig.get("stop_loss", 0)
    targets = sig.get("targets", [])
    levels = (sig.get("entry_trigger") or {}).get("confirmation_levels") or {}

    found = {
        "entry": validate_entry_zone(sig, structural, price),
        "stop": (validate_stop_structural(stop, direction, structural)
                 if stop and structural else None),
        "targets": (validate_targets_structural(targets, direction, structural)
                    if targets and structural else None),
        "confirm": (validate_confirmation_levels(levels, structural)
                    if levels and structural else None),
    }
    ez, st, tg, cf = found["entry"], found["stop"], found["targets"], found["confirm"]

    if ez["flag"] == "WARN":
        print(f"  ⚠ {sid} {direction}: {ez['reason']}")
    elif ez["flag"] == "OK":
        print(f"  ✓ {sid} {direction}: {ez['reason']}")
    if st is not None:
        print(f"  {'✓' if st['valid'] else '⚠'} {sid} {direction}: {st['reason']}")
    if tg is not None:
        if tg["valid"]:
            types = [r.get("level_type", "?") for r in tg.get("target_results", [])
                     if r.get("matched")]
            print(f"  ✓ {sid} {direction}: {len(types)} target(s) match [{', '.join(types)}]")
        else:
            print(f"  ⚠ {sid} {direction}: no targets match structural levels")
    if cf is not None:
        for issue in cf.get("issues") or []:
            print(f"  ⚠ {sid} {direction}: {issue['issue']}")
        if not cf.get("issues"):
            print(f"  ✓ {sid} {direction}: {cf['matched']}/{cf['checked']}"
                  f" confirm levels match structure")

    sig["entry_validation"] = ez
    sig["stop_validation"] = st
    sig["target_validation"] = tg
    sig["confirm_validation"] = cf
    for field, result, problem in (
            ("stop_warning", st, st is not None and not st["valid"]),
            ("target_warning", tg, tg is not None and not tg["valid"]),
            ("confirm_warning", cf, cf is not None and bool(cf.get("issues")))):
        if problem:
            sig[field] = result["reason"]
        else:
            sig.pop(field, None)
    return found


def _final_checks(sig: dict, entry_val: dict | None = None) -> dict:
    """The checks on the prices as they will be traded, after every correction.

    Records the final reward to risk on the signal. A NEW or UPDATE signal is
    then rejected if its entry zone is at the current price with no
    structural reference (entry_val: validate_entry_zone's REJECT on these
    prices), or if it fails final_check: its stop, entry zone and targets are
    out of order (check_trade_geometry), or an entry is at or beyond the wave
    invalidation (check_entries_vs_invalidation), or its reward to risk is
    below MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET (validate_rr). Other signal
    types are recorded, never rejected. Returns the final R:R result.
    """
    sid = sig.get("signal_id", "?")[:8]
    direction = sig.get("direction", "?")

    rr_val = validate_rr(sig)
    sig["rr_validation"] = rr_val
    if "blended_rr" in rr_val:
        sig["risk_reward_blended"] = rr_val["blended_rr"]
        if rr_val["rr_mismatch"]:
            # The headline R:R becomes the measured one, never the best case.
            print(f"  ⚠ {sid} {direction}: stated R:R {rr_val['stated_rr']} → measured "
                  f"{rr_val['blended_rr']} (best case {rr_val['best_rr']})")
            sig["risk_reward"] = rr_val["blended_rr"]
            sig["rr_corrected"] = True

    if sig.get("signal_type") not in TRADE_SIGNAL_TYPES:
        return rr_val

    if entry_val and entry_val.get("flag") == "REJECT":
        check, reasons = "entry_zone", [entry_val["reason"]]
    else:
        check, reasons = final_check(sig, rr_val)
    if check in ("entry_zone", "trade_geometry"):
        # Both can follow from the recalculation moving the model's entries.
        note = _recalculation_note(sig)
        _reject(sig, check, reasons + ([note] if note else []))
        print(f"  ❌ {sid} {direction}: {'; '.join(reasons)} — REJECTED")
    elif check:
        _reject(sig, check, reasons)
        print(f"  ❌ {sid} {direction}: {'; '.join(reasons)} — REJECTED")
    else:
        print(f"  ✓ {sid} {direction}: R:R {rr_val['blended_rr']} from the zone middle "
              f"to the average target (best case {rr_val['best_rr']})")
    return rr_val


def post_process_signals(output: dict, current_price: float = 0) -> dict:
    """Check every signal; correct what can be corrected; reject what cannot be traded.

    1. A NEW or UPDATE signal must come with an entry zone, a stop and a
       usable target; one without is rejected here (incomplete_prices).
    2. The Elliott wave recalculation (src/ew_math.py) rewrites the entries,
       entry zone, stop and targets of ew_* signals from the wave boundaries
       and Fibonacci ratios.
    3. Then, on the prices as they will be traded:
       - the structure checks (_structure_checks): entry zone, stop, targets
         and confirmation levels against the run's structural levels,
         recorded on the signal and in output["_validations"];
       - the final checks (_final_checks): no entry zone at the current price
         without a structural reference, the order of stop, entry zone and
         targets, no entry beyond the wave invalidation, and the minimum
         reward to risk.
       A NEW or UPDATE signal that fails becomes NO_TRADE, with the reason in
       its notes. Other signal types (an INVALIDATED withdrawal of an earlier
       signal) are checked and recorded, never rejected.

    Until 18 Dec 2026 the structure checks ran before the recalculation, on
    the model's prices: what they recorded could describe prices that were
    never traded, and an entry zone was rejected on them.
    """
    signals = output.get("signals", [])
    structural = output.get("structural_levels", {})
    validations = []

    annotate_lead_coherence(output)
    for sig in signals:
        if sig.get("contradicts_lead_scenario") and \
           sig.get("signal_type") in ("NEW", "UPDATE"):
            print(f"  ⚠ {sig.get('signal_id','?')[:8]} {sig.get('direction')}: opposes this "
                  f"run's lead scenario ({sig.get('lead_scenario_bias')}) — recorded and "
                  f"scored, hidden from the tradeable output")

    # 1. Every price a trade needs must be there. The checks themselves wait
    #    for the prices as they will be traded, after the recalculation.
    for sig in signals:
        if sig.get("signal_type") not in TRADE_SIGNAL_TYPES:
            continue
        rr_val = validate_rr(sig)
        if "best_rr" not in rr_val:
            # One of validate_rr's short results (missing entry/stop/targets,
            # zero risk, no usable target price): nothing to measure.
            sid = sig.get("signal_id", "?")[:8]
            reason = rr_val.get("reason", "R:R validation failed")
            print(f"  ❌ {sid} {sig.get('direction', '?')}: {reason} — REJECTED")
            _reject(sig, "incomplete_prices", [reason])
            sig["rr_validation"] = rr_val
            validations.append({"signal_id": sid, "rr": rr_val})

    # ══════════════════════════════════════════════════════════
    # 2. EW MATH RECALCULATION
    # Recalculates entry prices from wave boundaries + fib ratios, fixes
    # entry_zone, stop and targets, validates the invalidation rule
    # direction and the alternate caution side.
    # ══════════════════════════════════════════════════════════
    output = post_process_all_ew_signals(output, current_price)
    output = post_process_wave_continuations(output)

    # ══════════════════════════════════════════════════════════
    # 3. STRUCTURE AND FINAL CHECKS — on the prices as they will be traded
    # Runs AFTER every correction above, on every signal still standing.
    # ══════════════════════════════════════════════════════════
    for sig in output.get("signals", []):
        if sig.get("signal_type") == "NO_TRADE":
            continue
        found = _structure_checks(sig, structural, current_price)
        rr_val = _final_checks(sig, found["entry"])
        validations.append({"signal_id": sig.get("signal_id", "?")[:8],
                            "direction": sig.get("direction", "?"),
                            "rr": rr_val, **found})

    output["_validations"] = validations
    return output
