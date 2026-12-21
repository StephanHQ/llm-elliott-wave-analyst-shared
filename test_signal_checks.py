#!/usr/bin/env python3
"""
test_signal_checks.py — the checks every trade signal must pass

Plain assertions, no test framework (repo convention, see test_ew_math.py).
Pure functions on plain dicts: no network, no data folders, no LLM.

Usage:
    python test_signal_checks.py

The live cases are rebuilt from the stored runs of August-September 2026
(_history/<MARKET>/*_cascade.json). The model's own prices come from each
signal's stated_price and ew_corrections records, because the stored signal
holds the prices after Python's corrections.

Names that do not exist yet are imported defensively, so that running this
script against older code reports failed checks instead of stopping at the
first missing import.
"""

import contextlib
import copy
import io

from src import config
from src.ew_math import recalculate_entry_levels, recalculate_fib_price
from src.engine.validation import post_process_signals, validate_entry_zone, validate_rr

try:
    from src.engine.validation import check_trade_geometry
except ImportError:
    check_trade_geometry = None

FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}  {detail}")
        FAILURES.append(name)


def run_pipeline(signals, current_price, structural_levels=None):
    """post_process_signals on a copy of the signals, quietly.

    Returns (output, error). An exception is reported as a string rather than
    raised, so one broken case does not hide the results of the others.
    """
    output = {"signals": copy.deepcopy(signals), "scenarios": [],
              "structural_levels": structural_levels or {}}
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            post_process_signals(output, current_price=current_price)
        return output, None
    except Exception as e:  # noqa: BLE001 - reported as a failed check
        return output, f"{type(e).__name__}: {e}"


# ═══════════════════════════════════════════════════════════════
print("1. Entry zone check: a named reference but no matching structural level")
# ═══════════════════════════════════════════════════════════════
# The zone is not at the current price, no structural level overlaps it, and
# the model named its reference in entry_zone_reference. The OK branch used to
# read the type of the matched level, which is None here, and crashed the
# whole validation of the run.

_ref_only = {"entry_zone": [4660.9, 4677.5],
             "entry_trigger": {"entry_zone_reference": "30m broken shelf 4666-4672"}}
for _label, _structural in [
        ("no structural levels at all", {}),
        ("structural levels that do not touch the zone",
         {"supply_zones": [{"price_low": 4800.0, "price_high": 4810.0,
                            "type": "supply_zone"}]})]:
    try:
        _ez = validate_entry_zone(copy.deepcopy(_ref_only), _structural, 4651.5)
        _err = None
    except Exception as e:  # noqa: BLE001
        _ez, _err = None, f"{type(e).__name__}: {e}"
    check(f"no crash with {_label}", _err is None, _err)
    if _ez is not None:
        check(f"...flag OK, and the reason names the model's reference ({_label})",
              _ez["flag"] == "OK" and "30m broken shelf" in _ez["reason"], _ez)


# ═══════════════════════════════════════════════════════════════
# Live signals, as the model gave them
# ═══════════════════════════════════════════════════════════════

def _ew_signal(sid, horizon, direction, zone, stop, targets, stated_rr, levels, ref):
    return {"signal_id": sid, "signal_type": "NEW", "trade_horizon": horizon,
            "direction": direction, "entry_zone": zone, "stop_loss": stop,
            "targets": targets, "risk_reward": stated_rr,
            "entry_trigger": {"type": "ew_count", "description": ref,
                              "entry_model": "ew_count_fib_retrace",
                              "entry_zone_reference": ref,
                              "confirmation_levels": levels}}


# SPXUSD run 20260827T0752, swing short. The model sold "the 0.382-0.786
# retrace of the 4H Minuette b-leg (7697.11→7638.17)" but named the larger
# wave (a) 7816.70→7639.01 as the active wave, which its targets project.
SPX_0827_PRICE = 7675.7
SPX_0827_SWING = _ew_signal(
    "SPXUSD_swing_SHORT_20260827_A", "swing", "SHORT",
    [7674.64, 7692.32], 7728.86,
    [{"price": 7519.42, "ext_ratio": "1.0"}, {"price": 7409.61, "ext_ratio": "1.618"},
     {"price": 7313.92, "ext_ratio": "2.156"}],
    10.36,
    {"wave_invalidation_price": 7717.25,
     "wave_invalidation_rule": "wave_b_cannot_exceed_wave_a_origin",
     "active_wave_start_price": 7816.7, "active_wave_end_price": 7639.01,
     "active_wave_projection_origin_price": 7697.11,
     "entry_levels": [{"price": 7674.64, "fib_ratio": "0.382", "size_pct": 0.4},
                      {"price": 7683.75, "fib_ratio": "0.5", "size_pct": 0.35},
                      {"price": 7692.32, "fib_ratio": "0.786", "size_pct": 0.25}]},
    "Fib retrace of Minuette (a) down-leg 7816.70→7639.01, projected from (b) 7697.11")

# XAUUSD run 20260827T0803, intraday short (signals[1]). Its stated entries are
# exact retracements of 4697.7→4638.2 (the projection origin to the wave end);
# it named 4755.0→4638.2 as the active wave.
XAU_0827_PRICE = 4651.5
XAU_0827_INTRADAY = _ew_signal(
    "XAUUSD_intraday_SHORT_20260827_A", "intraday", "SHORT",
    [4660.9, 4677.5], 4704.7,
    [{"price": 4580.9, "ext_ratio": "1.0"}, {"price": 4508.5, "ext_ratio": "1.618"},
     {"price": 4391.7, "ext_ratio": "2.618"}],
    4.7,
    {"wave_invalidation_price": 4697.7,
     "wave_invalidation_rule": "count_invalidation_new_high",
     "active_wave_start_price": 4755.0, "active_wave_end_price": 4638.2,
     "active_wave_projection_origin_price": 4697.7,
     "entry_levels": [{"price": 4660.9, "fib_ratio": "0.382", "size_pct": 0.5},
                      {"price": 4667.9, "fib_ratio": "0.5", "size_pct": 0.3},
                      {"price": 4677.5, "fib_ratio": "0.667", "size_pct": 0.2}]},
    "30m broken shelf 4666-4672 + fib 0.382-0.618 of c-(i) 4697.7→4638.2")

# XAUUSD run 20260827T0803, swing short (signals[0]): the same wave, used
# consistently (invalidation at the wave's own start). A good trade, the control.
XAU_0827_SWING = _ew_signal(
    "XAUUSD_swing_SHORT_20260827_A", "swing", "SHORT",
    [4674.9, 4730.9], 4762.1, [4330.5, 4069.4, 3600.6], 5.8,
    {"wave_invalidation_price": 4755.0,
     "wave_invalidation_rule": "wave_b_cannot_exceed_wave_a_origin",
     "active_wave_start_price": 4755.0, "active_wave_end_price": 4638.2,
     "active_wave_projection_origin_price": 4697.7,
     "entry_levels": [{"price": 4674.9, "fib_ratio": "0.382", "size_pct": 0.4},
                      {"price": 4697.7, "fib_ratio": "0.5", "size_pct": 0.35},
                      {"price": 4730.9, "fib_ratio": "0.786", "size_pct": 0.25}]},
    "4H supply 4677.5-4697.7 + 4710.3-4730.9 LH cluster, capped by 4755 B-terminal")

# XAUUSD run 20260921T0456, swing short. The model itself put two of its three
# entries above its own invalidation ("A2 hedge"); the recalculation moved them
# by less than a point.
XAU_0921_PRICE = 4398.7
XAU_0921_SWING = _ew_signal(
    "XAUUSD_swing_SHORT_20260921_A", "swing", "SHORT",
    [4413.1, 4495.0], 4446.4,
    [{"price": 4273.3, "ext_ratio": "minute_i_pivot"}, {"price": 4069.4},
     {"price": 3958.1, "ext_ratio": "1.0_minute_i"}],
    6.2,
    {"wave_invalidation_price": 4439.8,
     "wave_invalidation_rule": "count_invalidation_new_high",
     "active_wave_start_price": 4755.0, "active_wave_end_price": 4273.3,
     "active_wave_projection_origin_price": 4439.8,
     "entry_levels": [{"price": 4413.1, "fib_ratio": "at_market", "size_pct": 0.4},
                      {"price": 4457.3, "fib_ratio": "0.382", "size_pct": 0.35},
                      {"price": 4495.0, "fib_ratio": "0.462", "size_pct": 0.25}]},
    "4H supply 4413.1-4439.8 + 1D distribution OB 4422.3-4495.0")

# SPXUSD run 20260914T0544, swing short: one entry between the invalidation
# and the stop. The stop order is fine; the second entry is beyond the
# invalidation, which only the per-entry check sees.
SPX_0914_LEVELS = {
    "wave_invalidation_price": 7681.19,
    "wave_invalidation_rule": "count_invalidation_new_high",
    "active_wave_start_price": 7816.7, "active_wave_end_price": 7485.35,
    "entry_levels": [{"price": 7650.85, "fib_ratio": "0.5", "size_pct": 0.5},
                     {"price": 7690.09, "fib_ratio": "0.618", "size_pct": 0.5}]}


def _prices(levels, direction, current_price):
    return [e["price"] for e in
            recalculate_entry_levels(copy.deepcopy(levels), direction,
                                     current_price)["entry_levels"]]


# ═══════════════════════════════════════════════════════════════
print("\n2. Fix A, root cause: the arithmetic is right; the model used another leg")
# ═══════════════════════════════════════════════════════════════
# These pin facts and pass on old and new code alike: there was no calculation
# error to fix. The recalculation computes exactly the documented retracement
# (wave_end + (wave_start - wave_end) x fib_ratio) of the wave it is given.

_spx_lv = SPX_0827_SWING["entry_trigger"]["confirmation_levels"]
_spx_new = _prices(_spx_lv, "SHORT", SPX_0827_PRICE)
check("SPX 27 Aug: entries are the retracements of the named wave 7816.7→7639.01 "
      "(7706.89 / 7727.85 / 7778.67)", _spx_new == [7706.89, 7727.85, 7778.67], _spx_new)
check("...a down-wave retraces upward from its end, as a short entry should",
      all(7639.01 < p < 7816.7 for p in _spx_new), _spx_new)
check("...but 7727.85 and 7778.67 lie above the model's own invalidation 7717.25",
      [p for p in _spx_new if p >= 7717.25] == [7727.85, 7778.67], _spx_new)
check("...while all three of the model's own entries lie inside the latest leg, "
      "between its end 7639.01 and the projection origin 7697.11",
      all(7639.01 < e["price"] < 7697.11 for e in _spx_lv["entry_levels"]))

_xau_lv = XAU_0827_INTRADAY["entry_trigger"]["confirmation_levels"]
_xau_new = _prices(_xau_lv, "SHORT", XAU_0827_PRICE)
check("XAU 27 Aug intraday: entries are the retracements of the named wave "
      "4755.0→4638.2 (4682.82 / 4696.6 / 4716.11)",
      _xau_new == [4682.82, 4696.6, 4716.11], _xau_new)
_xau_leg = [recalculate_fib_price(4697.7, 4638.2, float(e["fib_ratio"]), "SHORT")
            for e in _xau_lv["entry_levels"]]
check("...while the model's own entries 4660.9 / 4667.9 / 4677.5 are the same ratios "
      "of 4697.7→4638.2, the leg from the projection origin, within 0.4 points",
      all(abs(a - e["price"]) < 0.4 for a, e in zip(_xau_leg, _xau_lv["entry_levels"])),
      _xau_leg)


# ═══════════════════════════════════════════════════════════════
print("\n3. Fix A: every entry is checked against the invalidation, not the average")
# ═══════════════════════════════════════════════════════════════

def _warnings(levels, direction, current_price=0):
    return recalculate_entry_levels(copy.deepcopy(levels), direction,
                                    current_price)["warnings"]

_w = _warnings(SPX_0914_LEVELS, "SHORT", 7656.98)
check("SPX 14 Sep: entry 7690.12 above the invalidation 7681.19 is named "
      "(the average 7670.57 hid it)",
      any("entry 7690.12 is at or above the wave invalidation 7681.19" in w for w in _w), _w)
_w = _warnings(_spx_lv, "SHORT", SPX_0827_PRICE)
check("SPX 27 Aug: both recalculated entries beyond the invalidation are named",
      any("entries 7727.85, 7778.67 are at or above the wave invalidation 7717.25" in w
          for w in _w), _w)
_long_lv = {"wave_invalidation_price": 100.0, "active_wave_start_price": 100.0,
            "active_wave_end_price": 200.0,
            "entry_levels": [{"price": 150.0, "fib_ratio": "0.5", "size_pct": 0.5},
                             {"price": 100.0, "fib_ratio": "1.0", "size_pct": 0.5}]}
_w = _warnings(_long_lv, "LONG")
check("LONG mirrored: an entry at the invalidation (a 100% retrace) is named",
      any("LONG entry 100.0 is at or below the wave invalidation 100.0" in w for w in _w), _w)
_ok_lv = dict(_long_lv, entry_levels=[{"price": 161.8, "fib_ratio": "0.382", "size_pct": 1.0}])
check("an entry on the safe side raises no invalidation warning",
      not any("wave invalidation" in w for w in _warnings(_ok_lv, "LONG")),
      _warnings(_ok_lv, "LONG"))


# ═══════════════════════════════════════════════════════════════
print("\n4. Fix A: the order of stop, entry zone and targets (check_trade_geometry)")
# ═══════════════════════════════════════════════════════════════

check("check_trade_geometry exists", check_trade_geometry is not None)


def _geo(direction, zone, stop, targets):
    if check_trade_geometry is None:
        return None
    return check_trade_geometry({"direction": direction, "entry_zone": zone,
                                 "stop_loss": stop, "targets": targets})

check("LONG in order: stop < zone < targets", _geo("LONG", [100, 110], 90, [130, 150]) == [])
check("SHORT in order: stop > zone > targets", _geo("SHORT", [190, 200], 210, [170, 150]) == [])
check("a one-price zone is fine", _geo("LONG", [100, 100], 90, [130]) == [])
check("zone order in the list does not matter", _geo("LONG", [110, 100], 90, [130]) == [])
check("targets as {price, ext_ratio} objects are read",
      _geo("SHORT", [190, 200], 210, [{"price": 170.0, "ext_ratio": "1.0"}]) == [])
_p = _geo("LONG", [100, 110], 105, [130])
check("LONG stop inside the zone is a problem", bool(_p) and "stop 105" in _p[0], _p)
check("LONG stop exactly at the zone low is a problem", bool(_geo("LONG", [100, 110], 100, [130])))
_p = _geo("SHORT", [190, 200], 195, [170])
check("SHORT stop inside the zone is a problem", bool(_p) and "stop 195" in _p[0], _p)
check("SHORT stop below the whole zone is a problem", bool(_geo("SHORT", [190, 200], 180, [170])))
check("LONG target inside the zone is a problem", bool(_geo("LONG", [100, 110], 90, [105, 130])))
check("LONG target exactly at the zone high is a problem", bool(_geo("LONG", [100, 110], 90, [110])))
check("SHORT target above the zone low is a problem", bool(_geo("SHORT", [190, 200], 210, [195])))
check("a target without a usable price is a problem", bool(_geo("LONG", [100, 110], 90, [130, 0])))
check("a direction other than LONG/SHORT is a problem", bool(_geo("FLAT", [100, 110], 90, [130])))
_p = _geo("SHORT", [7706.89, 7778.67], 7728.86, [7519.42, 7409.61, 7314.01])
check("the stored SPX 27 Aug prices fail, in words a trader can read",
      _p == ["SHORT stop 7728.86 is not above the entry zone 7706.89-7778.67"], _p)


# ═══════════════════════════════════════════════════════════════
print("\n5. Fix A: the three live signals are rejected after all corrections")
# ═══════════════════════════════════════════════════════════════

for _name, _sig, _price, _stop, _zone, _moved in [
        ("SPX 27 Aug swing short", SPX_0827_SWING, SPX_0827_PRICE,
         "7728.86", "7706.89-7778.67", "7692.32 → 7778.67"),
        ("XAU 27 Aug intraday short", XAU_0827_INTRADAY, XAU_0827_PRICE,
         "4704.7", "4682.82-4716.11", "4677.5 → 4716.11"),
        ("XAU 21 Sep swing short", XAU_0921_SWING, XAU_0921_PRICE,
         "4446.4", "4413.1-4495.85", None)]:
    _out, _err = run_pipeline([_sig], _price)
    check(f"{_name}: post_process_signals runs", _err is None, _err)
    _s = _out["signals"][0]
    check(f"{_name}: rejected (NO_TRADE)", _s.get("signal_type") == "NO_TRADE",
          _s.get("signal_type"))
    check(f"{_name}: rejected by the trade geometry check",
          _s.get("rejected_by") == "trade_geometry", _s.get("rejected_by"))
    _notes = _s.get("notes") or ""
    check(f"{_name}: the reason names the stop and the final zone",
          _notes.startswith("Rejected: ") and
          f"stop {_stop} is not above the entry zone {_zone}" in _notes, _notes)
    if _moved:
        check(f"{_name}: ...and how the recalculation moved the entries",
              _moved in _notes, _notes)
    else:
        check(f"{_name}: ...and no recalculation note (the zone is the model's own)",
              "recalculation" not in _notes, _notes)

_out, _err = run_pipeline([XAU_0827_SWING], XAU_0827_PRICE)
_s = _out["signals"][0]
check("control: XAU 27 Aug swing short (same wave, consistent) stays a NEW trade",
      _err is None and _s.get("signal_type") == "NEW", _err or _s.get("notes"))
check("control: ...its recalculated zone 4682.82-4730.0 sits below its stop 4762.1",
      _s.get("entry_zone") == [4682.82, 4730.0] and _s.get("stop_loss") == 4762.1,
      (_s.get("entry_zone"), _s.get("stop_loss")))

_inv = copy.deepcopy(SPX_0827_SWING)
_inv["signal_type"] = "INVALIDATED"
_out, _err = run_pipeline([_inv], SPX_0827_PRICE)
check("an INVALIDATED signal is a withdrawal, not a trade: never rejected",
      _err is None and _out["signals"][0].get("signal_type") == "INVALIDATED",
      _err or _out["signals"][0].get("signal_type"))


# ═══════════════════════════════════════════════════════════════
print("\n6. Fix B: the measure, from the middle of the zone to the average target")
# ═══════════════════════════════════════════════════════════════

def _plain(direction, zone, stop, targets, stated=None, signal_type="NEW"):
    """A non-Elliott (SMC) signal: no recalculation touches its prices."""
    return {"signal_id": "plain", "signal_type": signal_type, "trade_horizon": "swing",
            "direction": direction, "entry_zone": zone, "stop_loss": stop,
            "targets": targets, "risk_reward": stated,
            "entry_trigger": {"type": "confirmation", "description": "test",
                              "entry_model": "model_1_poi_mss_fvg",
                              "entry_zone_reference": "test demand zone",
                              "confirmation_levels": {}}}

_rr = validate_rr(_plain("LONG", [100.0, 110.0], 95.0, [130.0, 150.0]))
check("LONG: middle 105, stop 95 (risk 10), average target 140 (reward 35) -> 3.5",
      _rr.get("blended_rr") == 3.5 and _rr.get("risk_points") == 10.0
      and _rr.get("mid_entry") == 105.0, _rr)
check("...best case: lowest entry 100 to the farthest target 150 over risk 5 -> 10.0",
      _rr.get("best_rr") == 10.0, _rr)
_rr = validate_rr(_plain("SHORT", [190.0, 200.0], 205.0, [170.0, 150.0]))
check("SHORT mirrored: middle 195, stop 205, average target 160 -> 3.5; best case 10.0",
      _rr.get("blended_rr") == 3.5 and _rr.get("best_rr") == 10.0, _rr)
_rr = validate_rr(_plain("SHORT", [7706.89, 7778.67], 7728.86, [7519.42, 7409.61, 7314.01]))
check("the stored SPX 27 Aug prices: the stop below the zone middle gives no R:R "
      "(it used to read 23.59, better than the 9.33 best case)",
      _rr.get("blended_rr") is None and _rr.get("meets_minimum") is False, _rr)
check("the minimum each result was checked against is recorded",
      validate_rr(_plain("LONG", [100.0, 110.0], 95.0, [130.0])).get("min_rr") == 3.0)


# ═══════════════════════════════════════════════════════════════
print("\n7. Fix B: below 3.0 is rejected; best_rr is information only")
# ═══════════════════════════════════════════════════════════════

def _one(sig, price=105.0):
    out, err = run_pipeline([sig], price)
    return out["signals"][0], err

_s, _err = _one(_plain("LONG", [100.0, 110.0], 95.0, [120.0, 140.0]))
check("measured 2.5 with a best case of 8.0: rejected",
      _err is None and _s.get("signal_type") == "NO_TRADE"
      and _s.get("rejected_by") == "reward_to_risk", _err or (_s.get("signal_type"), _s.get("notes")))
check("...and the reason gives the measure, the minimum and the best case",
      "reward to risk 2.5 from the middle of the entry zone to the average target is "
      "below the minimum 3.0" in (_s.get("notes") or "") and "best case 8.0" in (_s.get("notes") or ""),
      _s.get("notes"))
_s, _err = _one(_plain("LONG", [100.0, 110.0], 95.0, [135.0]))
check("exactly 3.0 passes", _err is None and _s.get("signal_type") == "NEW", _err or _s.get("notes"))
_s, _err = _one(_plain("LONG", [100.0, 110.0], 95.0, [134.9]))
check("2.99 is rejected", _err is None and _s.get("signal_type") == "NO_TRADE", _err or _s.get("notes"))
_s, _err = _one(_plain("LONG", [100.0, 110.0], 95.0, [130.0, 150.0], stated=8.0))
check("a stated R:R that is off is replaced by the measured 3.5, not the best case 10.0",
      _err is None and _s.get("risk_reward") == 3.5 and _s.get("rr_corrected") is True,
      _err or (_s.get("risk_reward"), _s.get("rr_corrected")))
check("...and the model's own figure is kept in the record",
      _s.get("rr_validation", {}).get("stated_rr") == 8.0, _s.get("rr_validation"))
_s, _err = _one(_plain("LONG", [100.0, 100.0], 95.0, [107.0], signal_type="INVALIDATED"))
check("an INVALIDATED signal with a poor R:R stays INVALIDATED (a withdrawal, not a trade)",
      _err is None and _s.get("signal_type") == "INVALIDATED", _err or _s.get("signal_type"))


# ═══════════════════════════════════════════════════════════════
print("\n8. Fix B: R:R is measured on the final stop, after the recalculation")
# ═══════════════════════════════════════════════════════════════
# SPXUSD run 20260928T0444, intraday short. The model's stop was its raw
# invalidation 7749.3; ew_math moved it to 7760.92 (invalidation + 0.15 %).
# That move never set ew_math_corrected, so the old code kept the R:R measured
# on the model's stop (6.91, stored in trades.jsonl) while the trade carried the
# wider stop, which measures 2.42.
SPX_0928_PRICE = 7743.41
SPX_0928_INTRADAY = _ew_signal(
    "SPXUSD_intraday_SHORT_20260928_A", "intraday", "SHORT",
    [7740.56, 7745.55], 7749.3,
    [{"price": 7721.0, "ext_ratio": "1.618"}, {"price": 7703.51, "ext_ratio": "2.618"},
     {"price": 7675.21, "ext_ratio": "4.236"}],
    4.06,
    {"wave_invalidation_price": 7749.3,
     "wave_invalidation_rule": "count_invalidation_new_high",
     "active_wave_start_price": 7749.3, "active_wave_end_price": 7731.81,
     "active_wave_projection_origin_price": 7749.3,
     "entry_levels": [{"price": 7740.56, "fib_ratio": "0.5", "size_pct": 0.5},
                      {"price": 7745.55, "fib_ratio": "0.786", "size_pct": 0.5}]},
    "30m sell into the 0.5-0.786 retrace of 7749.3→7731.81")

_s, _err = _one(SPX_0928_INTRADAY, SPX_0928_PRICE)
check("post_process_signals runs", _err is None, _err)
check("the stop is the invalidation plus the 0.15 % buffer: 7760.92",
      _s.get("stop_loss") == 7760.92, _s.get("stop_loss"))
_rr = _s.get("rr_validation", {})
check("the recorded R:R is measured on that stop: risk 17.86, R:R 2.42 (was 6.91 on 7749.3)",
      _rr.get("risk_points") == 17.86 and _rr.get("blended_rr") == 2.42, _rr)
check("...so the signal is rejected as below 3.0",
      _s.get("signal_type") == "NO_TRADE" and _s.get("rejected_by") == "reward_to_risk",
      (_s.get("signal_type"), _s.get("notes")))


# ═══════════════════════════════════════════════════════════════
print("\n9. Fix B: one minimum, and the model is told the same number")
# ═══════════════════════════════════════════════════════════════

_min = getattr(config, "MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET", None)
check("MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET is 3.0", _min == 3.0, _min)
check("MIN_RR, which the model instructions quote, is that same setting",
      _min is not None and config.MIN_RR == _min, (config.MIN_RR, _min))


# ═══════════════════════════════════════════════════════════════
print("\n10. No entry at or beyond the wave invalidation (a hard rule with a switch)")
# ═══════════════════════════════════════════════════════════════
# The SPX 14 Sep swing short passed every other check: stop 7692.71 above its
# zone 7651.02-7690.12, targets below it, reward to risk 27.28. But its second
# entry, 7690.12, is above its own invalidation 7681.19, where the count is
# already broken, and src/ew_math.py only warned. These are the final prices
# of the stored row (_history/SPXUSD/trades.jsonl, row 5).

from unittest import mock

try:
    from src.engine.validation import final_check
except ImportError:
    final_check = None

SPX_0914_ROW = {
    "direction": "SHORT", "entry_zone": [7651.02, 7690.12], "stop_loss": 7692.71,
    "targets": [7243.19, 7066.81, 6889.68],
    "confirmation_levels": {
        "wave_invalidation_price": 7681.19,
        "entry_levels": [{"price": 7651.02, "fib_ratio": "0.5", "size_pct": 0.5},
                         {"price": 7690.12, "fib_ratio": "0.618", "size_pct": 0.5}]}}


def _final(sig):
    return final_check(sig) if final_check else (None, ["final_check missing"])


def _with(row, **kw):
    out = copy.deepcopy(row)
    out.update(kw)
    return out


check("final_check exists", final_check is not None)
check("the switch exists and is on",
      getattr(config, "REJECT_ENTRY_BEYOND_INVALIDATION", None) is True,
      getattr(config, "REJECT_ENTRY_BEYOND_INVALIDATION", None))
_name, _why = _final(SPX_0914_ROW)
check("SPX 14 Sep: rejected by the invalidation rule, naming the entry and the level",
      _name == "wave_invalidation"
      and _why == ["SHORT entry 7690.12 is at or above the wave invalidation 7681.19, "
                   "where the count is already broken"], (_name, _why))
check("control: it passes the other two checks (geometry in order, R:R 27.28)",
      check_trade_geometry is not None and check_trade_geometry(SPX_0914_ROW) == []
      and validate_rr(SPX_0914_ROW)["blended_rr"] == 27.28,
      validate_rr(SPX_0914_ROW).get("blended_rr"))
check("the zone alone is enough: without entry levels, its top 7690.12 still fails",
      _final(_with(SPX_0914_ROW, confirmation_levels={"wave_invalidation_price": 7681.19}))[0]
      == "wave_invalidation")
_lv_only = _with(SPX_0914_ROW, entry_zone=[7600.0, 7650.0], confirmation_levels=dict(
    SPX_0914_ROW["confirmation_levels"],
    entry_levels=[{"price": 7600.0, "size_pct": 0.5}, {"price": 7685.0, "size_pct": 0.5}]))
check("so is one entry level alone: 7685 above 7681.19, with the zone below it",
      _final(_lv_only)[0] == "wave_invalidation", _final(_lv_only))
check("an entry exactly at the invalidation counts as beyond",
      _final(_with(SPX_0914_ROW, entry_zone=[7651.02, 7681.19],
                   confirmation_levels={"wave_invalidation_price": 7681.19}))[0]
      == "wave_invalidation")
_long = {"direction": "LONG", "entry_zone": [99.0, 110.0], "stop_loss": 95.0,
         "targets": [150.0, 160.0], "confirmation_levels": {"wave_invalidation_price": 100.0}}
_name, _why = _final(_long)
check("LONG mirrored: entry 99 below the invalidation 100 fails",
      _name == "wave_invalidation" and "LONG entry 99 is at or below the wave invalidation 100"
      in (_why or [""])[0], (_name, _why))
_safe = _with(SPX_0914_ROW, entry_zone=[7600.0, 7650.0], confirmation_levels={
    "wave_invalidation_price": 7681.19,
    "entry_levels": [{"price": 7600.0, "size_pct": 0.5}, {"price": 7650.0, "size_pct": 0.5}]})
check("entries on the safe side pass (R:R 8.25)", _final(_safe) == (None, []), _final(_safe))
check("a signal that names no invalidation is not checked against one",
      _final(_with(SPX_0914_ROW, confirmation_levels={}))[0] is None)
check("an invalidation of 0 is no level: not checked",
      _final(_with(SPX_0914_ROW, confirmation_levels={"wave_invalidation_price": 0}))[0] is None)
with mock.patch.object(config, "REJECT_ENTRY_BEYOND_INVALIDATION", False, create=True):
    check("switched off, SPX 14 Sep passes again (it is only warned about)",
          _final(SPX_0914_ROW) == (None, []), _final(SPX_0914_ROW))

_run = _plain("SHORT", [7651.02, 7690.12], 7692.71, [7243.19, 7066.81, 6889.68])
_run["entry_trigger"]["confirmation_levels"] = copy.deepcopy(SPX_0914_ROW["confirmation_levels"])
_s, _err = _one(_run, 7656.98)
check("a run rejects such a signal on its final prices, and keeps its type",
      _err is None and _s.get("signal_type") == "NO_TRADE"
      and _s.get("rejected_by") == "wave_invalidation" and _s.get("proposed_signal_type") == "NEW",
      _err or (_s.get("signal_type"), _s.get("rejected_by"), _s.get("notes")))
with mock.patch.object(config, "REJECT_ENTRY_BEYOND_INVALIDATION", False, create=True):
    _s, _err = _one(_run, 7656.98)
check("...and with the switch off the run issues it",
      _err is None and _s.get("signal_type") == "NEW", _err or _s.get("notes"))


# ═══════════════════════════════════════════════════════════════
print("\n11. The trader is shown the reward to risk the checks apply")
# ═══════════════════════════════════════════════════════════════
# The Telegram message showed best_rr (best end of the zone to the farthest
# target) as the signal's R:R: 10.0 for a trade the checks measure at 3.5.

from src.engine.telegram import generate_telegram_message

_out, _err = run_pipeline([_plain("LONG", [100.0, 110.0], 95.0, [130.0, 150.0])], 105.0)
check("the signal passes the checks (control)",
      _err is None and _out["signals"][0].get("signal_type") == "NEW", _err)
_text = generate_telegram_message(_out).get("text", "")
check("the message shows 3.5:1, from the zone middle to the average target, "
      "with the best case 10.0 after it",
      "RR 3.5:1 (best case 10.0:1)" in _text, _text)
check("...never the best case as the signal's R:R", "RR 10.0:1" not in _text, _text)


# ═══════════════════════════════════════════════════════════════
print("\n12. The structure checks judge the prices as they will be traded")
# ═══════════════════════════════════════════════════════════════
# The entry, stop, target and confirmation checks ran on the model's prices,
# before the Elliott wave recalculation moved them, so what they recorded
# could describe prices that were never traded. The stop check also looked
# for structure on the wrong side of the stop: below a LONG stop, above a
# SHORT one. And the first pass could reject an INVALIDATED signal (a
# withdrawal of an earlier signal), which the final checks never do.

from src.smc_conditions import validate_stop_structural

_levels = {"swing_lows": [{"price": 100.0, "type": "swing_low"},
                          {"price": 90.0, "type": "swing_low"}],
           "swing_highs": [{"price": 200.0, "type": "swing_high"},
                           {"price": 220.0, "type": "swing_high"}]}
_st = validate_stop_structural(99.85, "LONG", _levels)
check("a LONG stop 0.15% under the swing low 100 it protects is near structure",
      _st.get("valid") is True and "swing_low at 100.0" in _st.get("reason", ""), _st)
_st = validate_stop_structural(200.3, "SHORT", _levels)
check("a SHORT stop 0.15% over the swing high 200 it protects is near structure",
      _st.get("valid") is True and "swing_high at 200.0" in _st.get("reason", ""), _st)
_st = validate_stop_structural(100.1, "LONG", {"swing_lows": [{"price": 100.0, "type": "swing_low"}]})
check("a LONG stop above the swing low protects nothing: no level on its side",
      _st.get("valid") is False, _st)
_st = validate_stop_structural(99.85, "LONG", {})
check("a stop with no structural level at all is flagged (control)",
      _st.get("valid") is False, _st)

# XAUUSD 27 Aug swing short with the model's stop at 4790: the recalculation
# puts it at 4762.13, 0.15% over the invalidation 4755.0, a 4H swing high.
_wide = copy.deepcopy(XAU_0827_SWING)
_wide["stop_loss"] = 4790.0
_out, _err = run_pipeline([_wide], XAU_0827_PRICE,
                          {"swing_highs": [{"price": 4755.0, "type": "swing_high",
                                            "timeframe": "4H"}]})
_s = _out["signals"][0]
check("the stop is moved to 4762.13 and the trade is issued (control)",
      _err is None and _s.get("stop_loss") == 4762.13 and _s.get("signal_type") == "NEW",
      _err or (_s.get("stop_loss"), _s.get("signal_type"), _s.get("notes")))
_st = _s.get("stop_validation") or {}
check("the stop check judged the final stop 4762.13, 0.15% over the swing high it protects",
      _st.get("valid") is True and "Stop 4762.13" in _st.get("reason", ""), _st)
check("...so the signal carries no stop warning (the model's 4790 was 0.73% away)",
      "stop_warning" not in _s, _s.get("stop_warning"))
_ez = _s.get("entry_validation") or {}
_mid = sum(_s.get("entry_zone") or [0]) / 2
check("the entry check measured the final zone 4682.82-4730.0, its middle 1.18% from price",
      _s.get("entry_zone") == [4682.82, 4730.0]
      and _ez.get("distance_from_price_pct") == 1.18
      and _ez.get("distance_from_price_pct")
      == round(abs(_mid - XAU_0827_PRICE) / XAU_0827_PRICE * 100, 2),
      (_s.get("entry_zone"), _ez.get("distance_from_price_pct")))
_v = (_out.get("_validations") or [{}])[-1]
check("the run's validation list holds the same results as the signal",
      _v.get("stop") == _st and _v.get("entry") == _ez, _v)


def _ew_long(stated_entry, signal_type="NEW", ref="", targets=(350.0,)):
    """An Elliott wave LONG buying the 0.5 retracement of the wave 100 → 200,
    which is 150; the model states it as stated_entry. Stop 99.85 is 0.15%
    under the invalidation 100, so the recalculation leaves it."""
    return {"signal_id": "ewlong", "signal_type": signal_type, "trade_horizon": "swing",
            "direction": "LONG", "entry_zone": [stated_entry, stated_entry],
            "stop_loss": 99.85, "targets": list(targets), "risk_reward": 4.0,
            "entry_trigger": {"type": "ew_count", "description": "test",
                              "entry_model": "ew_count_fib_retrace",
                              "entry_zone_reference": ref,
                              "confirmation_levels": {
                                  "wave_invalidation_price": 100.0,
                                  "wave_invalidation_rule":
                                      "wave_ii_cannot_retrace_beyond_wave_i_origin",
                                  "active_wave_start_price": 100.0,
                                  "active_wave_end_price": 200.0,
                                  "entry_levels": [{"price": stated_entry, "fib_ratio": "0.5",
                                                    "size_pct": 1.0}]}}}

_s, _err = _one(_ew_long(151.0), 150.1)
check("the recalculation moves the model's entry 151 to 150, at the price 150.1 (control)",
      _err is None and _s.get("entry_zone") == [150.0, 150.0], _err or _s.get("entry_zone"))
check("an entry at the current price with no structural reference is rejected on the "
      "final prices",
      _s.get("signal_type") == "NO_TRADE" and _s.get("rejected_by") == "entry_zone",
      (_s.get("signal_type"), _s.get("rejected_by"), _s.get("notes")))
check("...and the reason says the recalculation moved the model's entry there",
      "recalculation moved the model's entries 151.0 → 150.0" in (_s.get("notes") or ""),
      _s.get("notes"))
_s, _err = _one(_ew_long(151.0, ref="4H demand 149-151"), 150.1)
check("the same entry with a structural reference is issued (control)",
      _err is None and _s.get("signal_type") == "NEW", _err or _s.get("notes"))

_inv = _plain("LONG", [105.0, 105.0], 95.0, [140.0], signal_type="INVALIDATED")
_inv["entry_trigger"]["entry_zone_reference"] = ""
_s, _err = _one(_inv, 105.0)
check("a withdrawal (INVALIDATED) at the current price with no structural reference "
      "stays a withdrawal",
      _err is None and _s.get("signal_type") == "INVALIDATED" and not _s.get("rejected_by"),
      _err or (_s.get("signal_type"), _s.get("notes")))
_s, _err = _one(_with(_inv, signal_type="NEW"), 105.0)
check("...while the same NEW signal is rejected for its entry zone (control)",
      _err is None and _s.get("signal_type") == "NO_TRADE"
      and _s.get("rejected_by") == "entry_zone", _err or (_s.get("signal_type"), _s.get("notes")))
_s, _err = _one(_plain("LONG", [100.0, 110.0], 95.0, [], signal_type="INVALIDATED"), 105.0)
check("a withdrawal without targets stays a withdrawal",
      _err is None and _s.get("signal_type") == "INVALIDATED" and not _s.get("rejected_by"),
      _err or (_s.get("signal_type"), _s.get("notes")))
_s, _err = _one(_ew_long(151.0, signal_type="INVALIDATED", targets=()), 150.1)
check("an Elliott wave withdrawal without targets goes through the recalculation and "
      "stays a withdrawal",
      _err is None and _s.get("signal_type") == "INVALIDATED" and not _s.get("rejected_by"),
      _err or (_s.get("signal_type"), _s.get("notes")))
_s, _err = _one(_plain("LONG", [100.0, 110.0], 95.0, [], signal_type="NEW"), 105.0)
check("...while a NEW signal without targets is rejected for missing prices (control)",
      _err is None and _s.get("signal_type") == "NO_TRADE"
      and _s.get("rejected_by") == "incomplete_prices", _err or (_s.get("signal_type"), _s.get("notes")))


print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
