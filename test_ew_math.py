#!/usr/bin/env python3
"""
test_ew_math.py — Regression checks for src/ew_math.py

Plain assertions, no test framework (this repo has none — see test_signals.py
for the same convention). Pure functions on plain dicts, no network/CLI needed.

Usage:
    python test_ew_math.py
"""

import copy

from src.ew_math import (
    recalculate_entry_levels,
    recalculate_extension_price,
    recalculate_targets,
    detect_ew_boundary_issues,
    detect_target_math_issues,
    detect_wave_continuation_issues,
    post_process_wave_continuations,
    post_process_ew_signal,
)
from src.engine.validation import post_process_signals
from src.engine.schema import normalize_wave_count_degrees, _WAVE_COUNT, _DEGREE_TOKENS

FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}  {detail}")
        FAILURES.append(name)


# ═══════════════════════════════════════════════════════════════
# Real BTCUSD incident fixture (from _store/BTCUSD_last_output.json,
# reconstructed as the LLM's ORIGINAL confirmation_levels before any
# Python recalculation ever touched it)
# ═══════════════════════════════════════════════════════════════

BTC_LEVELS = {
    "wave_invalidation_price": 57747.0,
    "wave_invalidation_rule": "wave_ii_cannot_retrace_beyond_wave_i_origin",
    "active_wave_start_price": 66910.06,
    "active_wave_end_price": 63765.72,
    "active_wave_label": "Minor Wave 2 of Cycle Wave III (in progress)",
    "wave_degree": "Minor",
    "entry_levels": [
        {"price": 63410.0, "fib_ratio": "0.382", "size_pct": 0.3},
        {"price": 62328.5, "fib_ratio": "0.500", "size_pct": 0.4},
        {"price": 61247.0, "fib_ratio": "0.618", "size_pct": 0.3},
    ],
    "alternate_count_caution_price": 59708.0,
    "alternate_count_description": "78.6% retrace level",
}
BTC_CURRENT_PRICE = 63765.72


print("1. Regression — mid-loop detector fires on the real incident")
output = {
    "signals": [{
        "signal_id": "BTC-SW-LONG-20260731-001",
        "signal_type": "NEW",
        "direction": "LONG",
        "entry_trigger": {
            "entry_model": "ew_count_fib_retrace",
            "confirmation_levels": copy.deepcopy(BTC_LEVELS),
        },
    }]
}
issues = detect_ew_boundary_issues(output, BTC_CURRENT_PRICE)
check("detect_ew_boundary_issues flags the mislabeled signal", len(issues) == 1, issues)
check("issue text names the signal", issues and "BTC-SW-L" in issues[0], issues)


print("\n2. Regression — final-pass fallback reverts to Claude's stated price")
signal = {
    "signal_id": "BTC-SW-LONG-20260731-001",
    "signal_type": "NEW",
    "direction": "LONG",
    "targets": [66910.06, 77154.0, 86317.0],
    "stop_loss": 57660.0,
    "entry_zone": [64966.86, 65708.92],
    "entry_trigger": {
        "entry_model": "ew_count_fib_retrace",
        "confirmation_levels": copy.deepcopy(BTC_LEVELS),
    },
}
post_process_ew_signal(signal, BTC_CURRENT_PRICE)
levels = signal["entry_trigger"]["confirmation_levels"]
entries = levels["entry_levels"]
check("signal flagged ew_boundary_suspect", signal.get("ew_boundary_suspect") is True)
check("entry[0] reverted to Claude's stated price 63410.0 (not Python's 64966.86)",
      entries[0]["price"] == 63410.0, entries[0])
check("entry[1] reverted to 62328.5", entries[1]["price"] == 62328.5, entries[1])
check("entry[2] reverted to 61247.0", entries[2]["price"] == 61247.0, entries[2])
check("no spurious ew_math_corrected from the reverted entries",
      not signal.get("ew_corrections"), signal.get("ew_corrections"))


print("\n3. False-positive guard — correctly labeled wave stays untouched")
good_levels = {
    "wave_invalidation_price": 57747.0,
    "wave_invalidation_rule": "wave_ii_cannot_retrace_beyond_wave_i_origin",
    "active_wave_start_price": 57747.0,
    "active_wave_end_price": 66910.06,
    "active_wave_label": "Minor Wave 1",
    "entry_levels": [
        {"price": 63414.0, "fib_ratio": "0.382", "size_pct": 0.3},
        {"price": 62328.53, "fib_ratio": "0.500", "size_pct": 0.4},
        {"price": 61243.05, "fib_ratio": "0.618", "size_pct": 0.3},
    ],
}
result = recalculate_entry_levels(good_levels, "LONG", current_price=63765.72)
check("boundary_suspect stays False for a correctly labeled wave",
      result["boundary_suspect"] is False, result["warnings"])
check("ordinary small-deviation entries pass through without a CORRECTED action",
      not result["corrections"], result["corrections"])


print("\n4. Bug 3 — target with ext_ratio gets corrected")
targets = [{"price": 90000.0, "ext_ratio": "1.618"}]
t_recalc = recalculate_targets(targets, wave_start=57747.0, wave_end=66910.06, direction="LONG")
correct = recalculate_extension_price(57747.0, 66910.06, 1.618)
check("recalculate_extension_price matches manual formula",
      correct == round(66910.06 + (66910.06 - 57747.0) * 0.618, 2))
check("recalculate_targets flags a CORRECTED target (stated 90000 vs correct)",
      len(t_recalc["corrections"]) == 1, t_recalc)
check("recalculated target price matches recalculate_extension_price",
      t_recalc["targets"][0]["price"] == correct, t_recalc["targets"])


print("\n5. Bug 3 — pass-through for plain numbers and ext_ratio-less dicts")
plain_targets = [66910.06, 77154.0, 86317.0]
t_recalc2 = recalculate_targets(plain_targets, wave_start=57747.0, wave_end=66910.06, direction="LONG")
check("plain-number targets pass through unchanged",
      t_recalc2["targets"] == plain_targets, t_recalc2["targets"])

dict_targets = [{"price": 70000.0}]
t_recalc3 = recalculate_targets(dict_targets, wave_start=57747.0, wave_end=66910.06, direction="LONG")
check("dict target without ext_ratio passes through unchanged",
      t_recalc3["targets"] == dict_targets, t_recalc3["targets"])


print("\n6. current_price threading — validate_entry_zone's OK branch is reachable")
entry_zone_output = {
    "current_price": 0,  # would have been used pre-fix; must be ignored now
    "structural_levels": {
        "demand_zones": [{"price_low": 99.0, "price_high": 101.0, "type": "demand_zone"}],
    },
    "signals": [{
        "signal_id": "sid1",
        "signal_type": "NEW",
        "direction": "LONG",
        "entry_zone": [100.0, 100.0],
        "stop_loss": 90.0,
        "targets": [150.0],
        "risk_reward": 5.0,
        "entry_trigger": {"entry_model": "ew_count_at_market", "confirmation_levels": {}},
    }],
}
post_process_signals(entry_zone_output, current_price=105.0)
ez = entry_zone_output["signals"][0]["entry_validation"]
check("entry-zone validation reaches the OK branch when current_price is real",
      ez["flag"] == "OK", ez)


print("\n7. Target math self-correction — large ext_ratio mismatch triggers a correction turn")
target_correct_price = recalculate_extension_price(57747.0, 66910.06, 1.618)  # = 72572.83

big_miss_output = {
    "signals": [{
        "signal_id": "target-math-sig",
        "signal_type": "NEW",
        "direction": "LONG",
        "targets": [{"price": 90000.0, "ext_ratio": "1.618"}],  # ~24% off target_correct_price
        "entry_trigger": {
            "entry_model": "ew_count_fib_retrace",
            "confirmation_levels": {
                "active_wave_start_price": 57747.0,
                "active_wave_end_price": 66910.06,
            },
        },
    }]
}
issues = detect_target_math_issues(big_miss_output)
check("large ext_ratio mismatch (>1.5%) is flagged for a correction turn",
      len(issues) == 1, issues)
check("issue text names the (truncated) signal id and mentions ext_ratio",
      issues and "target-m" in issues[0] and "ext_ratio" in issues[0], issues)

small_miss_price = round(target_correct_price * 1.01, 2)  # ~1% off: above the 0.3% silent-
                                                            # correction threshold, below the
                                                            # 1.5% correction-turn threshold
small_miss_output = {
    "signals": [{
        "signal_id": "small-miss-sig",
        "signal_type": "NEW",
        "direction": "LONG",
        "targets": [{"price": small_miss_price, "ext_ratio": "1.618"}],
        "entry_trigger": {
            "entry_model": "ew_count_fib_retrace",
            "confirmation_levels": {
                "active_wave_start_price": 57747.0,
                "active_wave_end_price": 66910.06,
            },
        },
    }]
}
check("small deviation does not trigger a correction turn",
      detect_target_math_issues(small_miss_output) == [])
check("...but is still silently corrected by recalculate_targets as before",
      len(recalculate_targets(small_miss_output["signals"][0]["targets"], 57747.0, 66910.06,
                               "LONG")["corrections"]) == 1)

plain_number_output = {
    "signals": [{
        "signal_id": "plain-sig", "signal_type": "NEW", "direction": "LONG",
        "targets": [66910.06, 77154.0, 86317.0],
        "entry_trigger": {"entry_model": "ew_count_fib_retrace", "confirmation_levels": {}},
    }]
}
check("plain-number targets never trigger a correction turn",
      detect_target_math_issues(plain_number_output) == [])


print("\n8. wave_continuation — scenario-level continuation targets validated the same "
      "way as signal targets (reuses recalculate_targets unchanged)")
wc_correct_price = recalculate_extension_price(7313.92, 7512.04, 1.618)

wc_big_miss = {
    "scenarios": [{
        "scenario_id": "B",
        "direction_bias": "BULLISH",
        "wave_count": {
            "pattern_type": "Impulse", "degree": "Minute", "ew_rule_violations": "none",
            "wave_continuation": {
                "basis_wave_start_price": 7313.92,
                "basis_wave_end_price": 7512.04,
                "extending_probability_pct": 36,
                "targets": [{"price": 9000.0, "ext_ratio": "1.618"}],  # way off
                "invalidation_price": 7313.92,
            },
        },
    }]
}
issues = detect_wave_continuation_issues(wc_big_miss)
check("large ext_ratio mismatch in wave_continuation.targets is flagged for a correction turn",
      len(issues) == 1, issues)
check("issue text names the scenario and mentions ext_ratio",
      issues and "Scenario B" in issues[0] and "ext_ratio" in issues[0], issues)

wc_small_miss_price = round(wc_correct_price * 1.01, 2)
wc_small_miss = {
    "scenarios": [{
        "scenario_id": "B", "direction_bias": "BULLISH",
        "wave_count": {
            "pattern_type": "Impulse", "degree": "Minute", "ew_rule_violations": "none",
            "wave_continuation": {
                "basis_wave_start_price": 7313.92, "basis_wave_end_price": 7512.04,
                "targets": [{"price": wc_small_miss_price, "ext_ratio": "1.618"}],
                "invalidation_price": 7313.92,
            },
        },
    }]
}
check("small deviation does not trigger a correction turn",
      detect_wave_continuation_issues(wc_small_miss) == [])

corrected = post_process_wave_continuations(copy.deepcopy(wc_big_miss))
corrected_target = corrected["scenarios"][0]["wave_count"]["wave_continuation"]["targets"][0]
check("post_process_wave_continuations silently recalculates a bad target price",
      corrected_target["price"] == wc_correct_price, corrected_target)
check("post_process_wave_continuations logs the correction on the scenario",
      len(corrected["scenarios"][0].get("ew_corrections", [])) == 1)

no_continuation = {"scenarios": [{
    "scenario_id": "A", "direction_bias": "BEARISH",
    "wave_count": {"pattern_type": "Impulse", "degree": "Minor", "ew_rule_violations": "none"},
}]}
check("scenario without wave_continuation passes through untouched, no crash",
      detect_wave_continuation_issues(no_continuation) == [])
check("post_process_wave_continuations on a wave_continuation-less scenario doesn't crash",
      post_process_wave_continuations(copy.deepcopy(no_continuation)) == no_continuation)


print("\n9. Regression: post_process_signals must not crash when validate_rr hits an "
      "early-return/degenerate path (real BTCUSD crash: KeyError 'best_rr')")

degenerate_cases = {
    "missing targets": {
        "signal_id": "deg-1", "signal_type": "NEW", "direction": "LONG",
        "entry_zone": [100.0, 100.0], "stop_loss": 90.0, "targets": [],
    },
    "zero risk (entry == stop)": {
        "signal_id": "deg-2", "signal_type": "NEW", "direction": "LONG",
        "entry_zone": [100.0, 100.0], "stop_loss": 100.0, "targets": [150.0],
    },
    "no valid (positive) target prices": {
        "signal_id": "deg-3", "signal_type": "NEW", "direction": "LONG",
        "entry_zone": [100.0, 100.0], "stop_loss": 90.0, "targets": [0.0, -5.0],
    },
}
for case_name, sig in degenerate_cases.items():
    output = {"signals": [copy.deepcopy(sig)], "structural_levels": {}}
    try:
        post_process_signals(output, current_price=100.0)
        crashed = False
    except KeyError:
        crashed = True
    check(f"post_process_signals doesn't crash on {case_name}", not crashed)
    if not crashed:
        result_sig = output["signals"][0]
        check(f"{case_name}: signal rejected to NO_TRADE rather than left in a "
              "half-validated state",
              result_sig.get("signal_type") == "NO_TRADE", result_sig)


print("\n10. projection_origin_price — projecting one wave's length from a DIFFERENT origin")

# The real incident (BTCUSD-20260826T2107, scenario A): the model projected
# Minor W5 using Minor W1's length (57,747.77 -> 66,910.06 = 9,162.29pts)
# measured from the W4 0.382 termination at 73,972.18. Arithmetically exact.
# The origin-locked formula measured from W1's own start instead and called
# it 24% wrong, so the 1W step burned a correction round defending correct
# math and the 1D step re-parameterised onto a weaker basis to satisfy it.
W1_START, W1_END, W4_LOW = 57747.77, 66910.06, 73972.18

check("origin omitted reproduces the OLD formula exactly (no behaviour change)",
      all(recalculate_extension_price(st, en, r)
          == round(en + (en - st) * (r - 1.0), 2)
          for st, en, r in [(100.0, 200.0, 1.618), (W1_START, W1_END, 1.0),
                            (200.0, 100.0, 1.382), (50.0, 75.5, 0.618)]))
check("origin=wave_start is explicitly identical to omitting it",
      recalculate_extension_price(W1_START, W1_END, 1.618)
      == recalculate_extension_price(W1_START, W1_END, 1.618, W1_START))
check("W5 = 1.0 x W1 measured from the W4 low now computes the model's own number",
      recalculate_extension_price(W1_START, W1_END, 1.0, W4_LOW) == 83134.47)
check("...and the 1.618 leg too (within rounding of the stated 88,795.66)",
      abs(recalculate_extension_price(W1_START, W1_END, 1.618, W4_LOW) - 88795.66) < 2)
check("a DOWN basis wave projects downward from the origin (sign preserved)",
      recalculate_extension_price(200.0, 100.0, 1.0, 150.0) == 50.0)

_cont = {
    "scenarios": [{
        "scenario_id": "A", "direction_bias": "BULLISH",
        "wave_count": {"wave_continuation": {
            "basis_wave_start_price": W1_START, "basis_wave_end_price": W1_END,
            "projection_origin_price": W4_LOW,
            "invalidation_price": 66809.69,
            "targets": [{"price": 83134.47, "ext_ratio": 1.0},
                        {"price": 88795.66, "ext_ratio": 1.618}]}}}]}
check("detect_wave_continuation_issues: correct off-origin projection no longer flagged",
      detect_wave_continuation_issues(copy.deepcopy(_cont)) == [],
      detect_wave_continuation_issues(copy.deepcopy(_cont)))

_no_origin = copy.deepcopy(_cont)
del _no_origin["scenarios"][0]["wave_count"]["wave_continuation"]["projection_origin_price"]
_iss = detect_wave_continuation_issues(_no_origin)
check("...but the SAME targets without an origin are still flagged (check not weakened)",
      len(_iss) == 2, len(_iss))
check("the flag now names the field that would fix it",
      "projection_origin_price" in _iss[0], _iss[0][:120])

_bad = copy.deepcopy(_cont)
_bad["scenarios"][0]["wave_count"]["wave_continuation"]["targets"][0]["price"] = 99999.0
check("genuinely wrong arithmetic is still caught even WITH an origin",
      len(detect_wave_continuation_issues(_bad)) == 1)

_pp = post_process_wave_continuations(copy.deepcopy(_cont))
_tg = _pp["scenarios"][0]["wave_count"]["wave_continuation"]["targets"]
check("post_process leaves a correct off-origin projection's prices intact",
      _tg[0]["price"] == 83134.47 and "ew_corrections" not in _pp["scenarios"][0], _tg)

# the corruption path: before the fix this rewrote 83,134.47 -> 66,910.06
_pp_no = post_process_wave_continuations(copy.deepcopy(_no_origin))
check("without an origin post_process still rewrites to the basis-start projection "
      "(unchanged legacy behaviour, not silently loosened)",
      _pp_no["scenarios"][0]["wave_count"]["wave_continuation"]["targets"][0]["price"]
      == W1_END)

# post_process must reach wave_count_history too, or a corrected current-TF
# number would sit above an unchecked coarser-TF one in the same view
_hist = {"scenarios": [{
    "scenario_id": "A", "direction_bias": "BULLISH",
    "wave_count": {"degree": "Minute"},
    "wave_count_history": [{
        "timeframe": "1W", "degree": "Minor",
        "wave_continuation": {"basis_wave_start_price": 100.0, "basis_wave_end_price": 200.0,
                              "invalidation_price": 90.0,
                              "targets": [{"price": 12345.0, "ext_ratio": 1.0}]}}]}]}
_out = post_process_wave_continuations(copy.deepcopy(_hist))
check("post_process also corrects wave_continuation inside wave_count_history",
      _out["scenarios"][0]["wave_count_history"][0]["wave_continuation"]["targets"][0]["price"]
      == 200.0)
check("...and records the correction against the scenario",
      len(_out["scenarios"][0].get("ew_corrections", [])) == 1)

print("\n11. Signal targets get the same projection origin as wave_continuation")

# Same bug class, but on the numbers actually traded. Run BTCUSD-20260826T2211's
# signals step: "Target math doesn't match ext_ratio (2 issues)" on targets that
# were arithmetically correct -- W5 = 1.0xW1 measured from the W4 low.
def _sig(extra):
    lv = {"active_wave_start_price": 57747.77, "active_wave_end_price": 66910.06}
    lv.update(extra)
    return {"signals": [{"signal_id": "S1", "signal_type": "NEW", "direction": "LONG",
                          "targets": [{"price": 83134.47, "ext_ratio": 1.0},
                                      {"price": 88795.66, "ext_ratio": 1.618}],
                          "entry_trigger": {"entry_model": "ew_wave2_retrace",
                                             "confirmation_levels": lv}}]}

check("without an origin the correct off-origin targets are still flagged (unchanged)",
      len(detect_target_math_issues(_sig({}))) == 2)
check("with active_wave_projection_origin_price they validate clean",
      detect_target_math_issues(_sig({"active_wave_projection_origin_price": 73972.18})) == [],
      detect_target_math_issues(_sig({"active_wave_projection_origin_price": 73972.18})))
check("the message names the field that would fix it",
      "active_wave_projection_origin_price" in detect_target_math_issues(_sig({}))[0])
_wrong = _sig({"active_wave_projection_origin_price": 73972.18})
_wrong["signals"][0]["targets"][0]["price"] = 99999.0
check("genuinely wrong arithmetic is still caught WITH an origin",
      len(detect_target_math_issues(_wrong)) == 1)

# a full enough signal to survive post_process_signals' own reject rules, so the
# target recalculation is actually reached. The stop sits at 70,000 so that the
# reward to risk from the zone middle to the average target is 3.56, above the
# 3:1 minimum (at the old 66,809.69 it was 1.86 and the signal was rejected).
_full = _sig({"active_wave_projection_origin_price": 73972.18})
_full["signals"][0].update({"entry_zone": [73000.0, 74000.0], "stop_loss": 70000.0,
                             "trade_horizon": "swing", "scenario_ref": "A"})
_pp = post_process_signals(_full, 78000.0)
check("the signal survives every reject rule (still a NEW trade)",
      _pp["signals"][0].get("signal_type") == "NEW", _pp["signals"][0].get("notes"))
_prices = [(t.get("price") if isinstance(t, dict) else t)
           for t in _pp["signals"][0].get("targets", [])]
check("post_process_signals leaves a correct off-origin target's price intact "
      "(it used to silently rewrite 83,134 -> 66,910)",
      any(abs(float(x) - 83134.47) < 1 for x in _prices if x), _prices)


print("\n12. Degree enum reaches the bottom of Elliott's scale")

# Run BTCUSD-20260826T2211's 30m step emitted "Sub-Minuette", failed the
# 6-token enum, burned a correction round, and relabelled to Minute -- coarser
# than it meant. Minuette and Subminuette are standard degrees below Minute.
_enum = _WAVE_COUNT["properties"]["degree"]["enum"]
check("Minuette and Subminuette are legal degrees",
      "Minuette" in _enum and "Subminuette" in _enum, _enum)
check("the enum and the normalizer's token list agree exactly",
      list(_enum) == list(_DEGREE_TOKENS), (list(_enum), list(_DEGREE_TOKENS)))
check("no token is a substring of another (the scan picks by position, not overlap)",
      not any(a != b and a in b for a in _DEGREE_TOKENS for b in _DEGREE_TOKENS))

def _norm(raw):
    o = {"scenarios": [{"wave_count": {"degree": raw}}]}
    normalize_wave_count_degrees(o)
    return o["scenarios"][0]["wave_count"]["degree"]

check("the exact string that failed live coerces to Subminuette",
      _norm("Sub-Minuette") == "Subminuette")
for _v in ("Sub Minuette", "subminuette", "SUBMINUETTE", "Sub_Minuette", "Subminute"):
    check(f"variant {_v!r} coerces to Subminuette", _norm(_v) == "Subminuette")
check("a compound naming a fine degree first still picks the fine one",
      _norm("Subminuette within Minor") == "Subminuette")
check("the pre-existing compound behaviour is unchanged",
      _norm("Minute within Minor within Cycle") == "Minute")
check("an already-canonical fine degree is left alone",
      _norm("Minuette") == "Minuette" and _norm("Minor") == "Minor")
check("Minuette is NOT swallowed by Minute (they differ by one letter)",
      _norm("Minuette") != "Minute")
check("no degree token contains a space (they land in by_degree/ filenames)",
      not any(" " in t for t in _DEGREE_TOKENS))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
