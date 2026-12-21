"""
src/smc_conditions.py — SMC entry model condition checks + structural level helpers
                        + Elliott Wave count-based evaluation
═══════════════════════════════════════════════════════════════════════════════════

Pure OHLCV math. No LLM calls.

Sections:
  1. Individual condition checks (liquidity grab, MSS, FVG, etc.)
  2. Outcome tracking (stop/target hits, trailing stop)
  3. Structural level matching helpers
  4. SMC entry model evaluator
  5. Elliott Wave count-based entry evaluation
"""

import pandas as pd
from .config import (
    STOP_STRUCTURAL_TOLERANCE_PCT,
    TARGET_STRUCTURAL_TOLERANCE_PCT,
    CONFIRM_LEVEL_TOLERANCE_PCT,
)

# ═══════════════════════════════════════════════════════════════
# 1. INDIVIDUAL CONDITION CHECKS
# ═══════════════════════════════════════════════════════════════

def check_liquidity_grab(df: pd.DataFrame, level: float,
                          direction: str, lookback: int = 8) -> dict:
    if df is None or df.empty or len(df) < 2:
        return {"met": False, "weight": 0, "note": "No data"}

    current_met = False
    historical_met = False
    grab_bar_idx = None
    scan_start = max(0, len(df) - lookback)

    for i in range(len(df) - 1, scan_start - 1, -1):
        bar = df.iloc[i]
        low, high, close = float(bar["Low"]), float(bar["High"]), float(bar["Close"])
        if direction == "bullish":
            grabbed = low < level
            reclaimed = close > level
        else:
            grabbed = high > level
            reclaimed = close < level
        if grabbed and reclaimed:
            if i == len(df) - 1:
                current_met = True
            else:
                historical_met = True
            grab_bar_idx = i
            break

    met = current_met or historical_met
    bars_ago = (len(df) - 1 - grab_bar_idx) if grab_bar_idx is not None else None

    return {
        "met": met,
        "current_bar": current_met,
        "historical": historical_met,
        "bars_ago": bars_ago,
        "level": level,
        "note": f"{'Grabbed' if met else 'No grab at'} {level:.2f}"
              + (f" ({bars_ago}b ago)" if bars_ago and bars_ago > 0 else ""),
    }

def check_mss(df: pd.DataFrame, level: float, direction: str) -> dict:
    if df is None or df.empty:
        return {"met": False, "weight": 0, "note": "No data"}

    last_close = float(df["Close"].iloc[-1])
    met = last_close > level if direction == "bullish" else last_close < level

    confirmed_bars = 0
    for i in range(max(-5, -len(df)), 0):
        c = float(df["Close"].iloc[i])
        if direction == "bullish" and c > level:
            confirmed_bars += 1
        elif direction == "bearish" and c < level:
            confirmed_bars += 1
        else:
            confirmed_bars = 0

    op = ">" if direction == "bullish" else "<"
    return {
        "met": met, "close": round(last_close, 2), "level": level,
        "bars_confirmed": confirmed_bars, "strong": confirmed_bars >= 2,
        "note": f"Close {last_close:.2f} {op} {level:.2f}"
              + (f" (held {confirmed_bars}b)" if confirmed_bars > 1 else ""),
    }

def check_fvg(df: pd.DataFrame, direction: str, lookback: int = 8) -> dict:
    if df is None or df.empty or len(df) < 3:
        return {"met": False, "note": "Insufficient data"}

    end = len(df)
    start = max(2, end - lookback)
    for i in range(end - 1, start - 1, -1):
        c1h = float(df["High"].iloc[i - 2])
        c1l = float(df["Low"].iloc[i - 2])
        c3h = float(df["High"].iloc[i])
        c3l = float(df["Low"].iloc[i])

        if direction == "bullish" and c3l > c1h:
            return {
                "met": True, "gap_top": c3l, "gap_bottom": c1h,
                "midpoint": round((c3l + c1h) / 2, 2),
                "gap_size": round(c3l - c1h, 2),
                "bars_ago": end - 1 - i,
                "note": f"Bullish FVG {c1h:.2f}–{c3l:.2f} ({end-1-i}b ago)",
            }
        elif direction == "bearish" and c3h < c1l:
            return {
                "met": True, "gap_top": c1l, "gap_bottom": c3h,
                "midpoint": round((c1l + c3h) / 2, 2),
                "gap_size": round(c1l - c3h, 2),
                "bars_ago": end - 1 - i,
                "note": f"Bearish FVG {c3h:.2f}–{c1l:.2f} ({end-1-i}b ago)",
            }
    return {"met": False, "note": f"No {direction} FVG in last {lookback} bars"}

def check_displacement(df: pd.DataFrame, direction: str,
                        min_body_pct: float = 0.70,
                        vol_multiplier: float = 1.5,
                        lookback: int = 5) -> dict:
    if df is None or df.empty or len(df) < 12:
        return {"met": False, "note": "Insufficient data"}

    avg_vol = float(df["Volume"].iloc[-11:-1].mean()) if len(df) >= 12 else float(df["Volume"].mean())
    scan_start = max(0, len(df) - lookback)

    for i in range(len(df) - 1, scan_start - 1, -1):
        bar = df.iloc[i]
        o, h, l, c, v = (float(bar["Open"]), float(bar["High"]),
                          float(bar["Low"]), float(bar["Close"]), float(bar["Volume"]))
        full_range = h - l
        if full_range == 0:
            continue
        body = abs(c - o)
        body_ratio = body / full_range
        vol_ratio = v / avg_vol if avg_vol > 0 else 0
        correct_dir = (c > o) if direction == "bullish" else (c < o)

        if correct_dir and body_ratio >= min_body_pct and vol_ratio >= vol_multiplier:
            return {
                "met": True, "body_pct": round(body_ratio, 2),
                "vol_ratio": round(vol_ratio, 2), "bar_close": round(c, 2),
                "bars_ago": len(df) - 1 - i,
                "note": f"Displacement: body {body_ratio:.0%}, vol {vol_ratio:.1f}×",
            }
    return {"met": False, "note": f"No {direction} displacement in last {lookback} bars"}

def check_ote(df: pd.DataFrame, swing_low: float,
               swing_high: float, direction: str) -> dict:
    if df is None or df.empty:
        return {"met": False, "note": "No data"}
    move = swing_high - swing_low
    if move <= 0:
        return {"met": False, "note": f"Invalid swing range"}

    if direction == "bullish":
        ote_top = swing_high - (move * 0.62)
        ote_bottom = swing_high - (move * 0.79)
        last_low = float(df["Low"].iloc[-1])
        last_close = float(df["Close"].iloc[-1])
        in_zone = ote_bottom <= last_low <= ote_top or ote_bottom <= last_close <= ote_top
    else:
        ote_bottom = swing_low + (move * 0.62)
        ote_top = swing_low + (move * 0.79)
        last_high = float(df["High"].iloc[-1])
        last_close = float(df["Close"].iloc[-1])
        in_zone = ote_bottom <= last_high <= ote_top or ote_bottom <= last_close <= ote_top

    return {
        "met": in_zone,
        "ote_zone": [round(ote_bottom, 2), round(ote_top, 2)],
        "note": f"OTE {ote_bottom:.2f}–{ote_top:.2f}" + (" (in zone)" if in_zone else ""),
    }

def check_consolidation_break(df: pd.DataFrame, cons_high: float,
                                cons_low: float, direction: str,
                                lookback: int = 20) -> dict:
    if df is None or df.empty or len(df) < 5:
        return {"met": False, "note": "Insufficient data"}

    last_close = float(df["Close"].iloc[-1])
    range_size = cons_high - cons_low
    if range_size <= 0:
        return {"met": False, "note": "Invalid range"}

    broke_out = False
    scan_start = max(0, len(df) - lookback)
    for i in range(scan_start, len(df) - 1):
        c = float(df["Close"].iloc[i])
        if direction == "bullish" and c > cons_high:
            broke_out = True
            break
        elif direction == "bearish" and c < cons_low:
            broke_out = True
            break

    retest_buffer = range_size * 0.15
    if direction == "bullish":
        retesting = (cons_high - retest_buffer) <= last_close <= (cons_high + retest_buffer)
    else:
        retesting = (cons_low - retest_buffer) <= last_close <= (cons_low + retest_buffer)

    return {
        "met": broke_out and retesting,
        "broke_out": broke_out, "retesting": retesting,
        "note": f"Range {cons_low:.2f}–{cons_high:.2f}, broke={'y' if broke_out else 'n'}, retest={'y' if retesting else 'n'}",
    }

# ═══════════════════════════════════════════════════════════════
# 2. OUTCOME TRACKING
# ═══════════════════════════════════════════════════════════════

def check_stop_hit(df: pd.DataFrame, stop_level: float, direction: str) -> dict:
    if df is None or df.empty:
        return {"hit": False}
    last = df.iloc[-1]
    if direction == "LONG":
        hit = float(last["Low"]) <= stop_level
    else:
        hit = float(last["High"]) >= stop_level
    return {"hit": hit, "level": stop_level,
            "bar_low": round(float(last["Low"]), 2),
            "bar_high": round(float(last["High"]), 2)}

def check_target_hit(df: pd.DataFrame, targets: list, direction: str) -> dict:
    if df is None or df.empty or not targets:
        return {"targets_hit": [], "highest_hit": None}
    last = df.iloc[-1]
    hit = []
    for i, t in enumerate(targets):
        t_val = _extract_target_price(t)
        if t_val <= 0:
            continue
        if direction == "LONG" and float(last["High"]) >= t_val:
            hit.append({"index": i, "price": t_val})
        elif direction == "SHORT" and float(last["Low"]) <= t_val:
            hit.append({"index": i, "price": t_val})
    return {"targets_hit": hit, "highest_hit": hit[-1] if hit else None}

def calculate_trailing_stop(df: pd.DataFrame, multiplier: float = 1.5,
                              atr_period: int = 14) -> float:
    if df is None or df.empty or len(df) < atr_period + 1:
        return 0.0
    highs = df["High"].astype(float)
    lows = df["Low"].astype(float)
    closes = df["Close"].astype(float).shift(1)
    tr = pd.concat([highs - lows, (highs - closes).abs(), (lows - closes).abs()], axis=1).max(axis=1)
    return round(float(tr.iloc[-atr_period:].mean()) * multiplier, 2)

def _extract_target_price(t) -> float:
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, dict):
        return float(t.get("price", t.get("level", t.get("value", 0))))
    try:
        return float(t)
    except (ValueError, TypeError):
        return 0.0

# ═══════════════════════════════════════════════════════════════
# 3. STRUCTURAL LEVEL MATCHING
# ═══════════════════════════════════════════════════════════════

def _all_structural_prices(structural_levels: dict) -> list[dict]:
    all_lvls = []

    for zone_type in ("demand_zones", "supply_zones", "consolidation_ranges", "breaker_blocks"):
        for z in structural_levels.get(zone_type, []):
            all_lvls.append({
                "price_low": z.get("price_low", z.get("price", 0)),
                "price_high": z.get("price_high", z.get("price", 0)),
                "type": z.get("type", zone_type.rstrip("s")),
                "timeframe": z.get("timeframe", "?"),
                "source": z.get("source", ""),
            })

    for fvg_type in ("fvg_bullish", "fvg_bearish"):
        for f in structural_levels.get(fvg_type, []):
            all_lvls.append({
                "price_low": f.get("price_low", 0),
                "price_high": f.get("price_high", 0),
                "type": fvg_type,
                "timeframe": f.get("timeframe", "?"),
            })

    for pt_type in ("swing_highs", "swing_lows", "equal_highs", "equal_lows"):
        for s in structural_levels.get(pt_type, []):
            p = s.get("price", 0)
            all_lvls.append({
                "price_low": p, "price_high": p,
                "type": s.get("type", pt_type.rstrip("s")),
                "timeframe": s.get("timeframe", "?"),
                "significance": s.get("significance", ""),
            })

    for f in structural_levels.get("fib_levels", []):
        p = f.get("price", 0)
        all_lvls.append({
            "price_low": p, "price_high": p,
            "type": "fib_level",
            "ratio": f.get("ratio", "?"),
            "direction": f.get("direction", "?"),
        })

    return all_lvls

def find_nearest_structural_level(price: float, structural_levels: dict,
                                    direction: str = "any") -> dict | None:
    all_lvls = _all_structural_prices(structural_levels)
    if not all_lvls:
        return None

    best = None
    best_dist = float("inf")

    for lvl in all_lvls:
        lo = lvl.get("price_low", 0)
        hi = lvl.get("price_high", 0)
        if lo == 0 and hi == 0:
            continue
        mid = (lo + hi) / 2 if lo != hi else lo
        dist = abs(price - mid)

        if direction == "below" and mid > price:
            continue
        if direction == "above" and mid < price:
            continue

        if dist < best_dist:
            best_dist = dist
            best = {**lvl, "distance": round(dist, 2),
                    "distance_pct": round(dist / price * 100, 3) if price else 0}

    return best

def price_matches_structural_level(price: float, structural_levels: dict,
                                     tolerance_pct: float) -> dict | None:
    all_lvls = _all_structural_prices(structural_levels)

    for lvl in all_lvls:
        lo = lvl.get("price_low", 0)
        hi = lvl.get("price_high", 0)
        if lo == 0 and hi == 0:
            continue
        tol = price * tolerance_pct / 100
        if (lo - tol) <= price <= (hi + tol):
            return lvl

    return None

def validate_stop_structural(stop: float, direction: str,
                               structural_levels: dict) -> dict:
    """Whether a stop sits just beyond a structural level. A warning, never a rejection.

    A stop protects a level: a LONG stop sits just below a swing low, a demand
    zone or another level, a SHORT stop just above one. So the level is looked
    for on the trade's side of the stop (above a LONG stop, below a SHORT stop),
    and the stop is near structure when that level, or a zone's middle, is
    within STOP_STRUCTURAL_TOLERANCE_PCT of it.

    Until 18 Dec 2026 the search looked on the far side (below a LONG stop), so
    a stop just under the swing low it protects was measured to the next level
    beneath it and often flagged as far from structure.
    """
    search_dir = "above" if direction in ("LONG", "bullish") else "below"
    nearest = find_nearest_structural_level(stop, structural_levels, search_dir)

    if not nearest:
        return {"valid": False, "reason": "No structural level found near stop",
                "nearest": None}

    dist_pct = nearest.get("distance_pct", 99)
    valid = dist_pct <= STOP_STRUCTURAL_TOLERANCE_PCT
    lo, hi = nearest.get("price_low", "?"), nearest.get("price_high", "?")
    where = f"at {lo}" if lo == hi else f"{lo}-{hi} (measured to its middle)"

    return {
        "valid": valid,
        "nearest_level": nearest,
        "distance_pct": dist_pct,
        "reason": (f"Stop {stop:.2f} is {dist_pct:.2f}% from "
                   f"{nearest.get('type', '?')} {where}"
                   + (" (OK)" if valid else f" (>{STOP_STRUCTURAL_TOLERANCE_PCT}%)")),
    }

def validate_targets_structural(targets: list, direction: str,
                                  structural_levels: dict) -> dict:
    results = []
    any_match = False

    for i, t in enumerate(targets):
        t_val = _extract_target_price(t)
        if t_val <= 0:
            results.append({"index": i, "price": t_val, "matched": False, "reason": "Invalid price"})
            continue

        matched = price_matches_structural_level(t_val, structural_levels, TARGET_STRUCTURAL_TOLERANCE_PCT)
        if matched:
            any_match = True
            results.append({
                "index": i, "price": t_val, "matched": True,
                "level_type": matched.get("type", "?"),
                "reason": f"Target ${t_val:.0f} matches {matched.get('type', '?')}",
            })
        else:
            nearest = find_nearest_structural_level(t_val, structural_levels)
            dist = nearest.get("distance_pct", 99) if nearest else 99
            results.append({
                "index": i, "price": t_val, "matched": False,
                "nearest_type": nearest.get("type", "?") if nearest else "none",
                "nearest_dist_pct": dist,
                "reason": f"Target ${t_val:.0f} no match (nearest {dist:.1f}% away)",
            })

    return {
        "valid": any_match,
        "any_target_matched": any_match,
        "target_results": results,
        "reason": ("At least 1 target matches structure" if any_match
                   else "No targets align with structural levels"),
    }

def validate_confirmation_levels(confirmation_levels: dict,
                                   structural_levels: dict) -> dict:
    issues = []
    valid_count = 0
    total_checked = 0

    price_keys = ["liquidity_grab_level", "mss_level", "ote_swing_low",
                  "ote_swing_high", "consolidation_high", "consolidation_low"]

    for key in price_keys:
        val = confirmation_levels.get(key)
        if val is None:
            continue
        try:
            price = float(val)
        except (ValueError, TypeError):
            continue

        total_checked += 1
        matched = price_matches_structural_level(price, structural_levels, CONFIRM_LEVEL_TOLERANCE_PCT)

        if matched:
            valid_count += 1
        else:
            nearest = find_nearest_structural_level(price, structural_levels)
            dist = nearest.get("distance_pct", 99) if nearest else 99
            issues.append({
                "key": key, "price": price,
                "nearest_type": nearest.get("type", "none") if nearest else "none",
                "nearest_dist_pct": dist,
                "issue": f"{key}={price:.2f} doesn't match any structural level (nearest {dist:.1f}% away)",
            })

    lg = confirmation_levels.get("liquidity_grab_level")
    mss = confirmation_levels.get("mss_level")
    if lg is not None and mss is not None and lg == mss:
        issues.append({
            "key": "duplicate", "price": lg,
            "issue": f"liquidity_grab_level == mss_level ({lg}) — these should be different structural features",
        })

    return {
        "valid": len(issues) == 0,
        "checked": total_checked,
        "matched": valid_count,
        "issues": issues,
        "reason": (f"{valid_count}/{total_checked} confirmation levels match structure"
                   + (f", {len(issues)} issues" if issues else "")),
    }

# ═══════════════════════════════════════════════════════════════
# 4. SMC ENTRY MODEL EVALUATOR
# ═══════════════════════════════════════════════════════════════

SCORE_CONFIRMED = 0.80
SCORE_DEVELOPING = 0.50

_MODEL_WEIGHTS = {
    "model_1_poi_mss_fvg": {
        "liquidity_grab": 0.20, "mss": 0.35,
        "fvg_or_displacement": 0.25, "volume_confirm": 0.20,
    },
    "model_3_poi_mss_fvg_ote": {
        "liquidity_grab": 0.15, "mss": 0.30,
        "fvg_or_displacement": 0.20, "ote": 0.20, "volume_confirm": 0.15,
    },
    "model_4_box": {
        "consolidation_break": 0.40, "liquidity_grab": 0.25, "mss": 0.35,
    },
}

def _check_volume_confirm(df: pd.DataFrame, lookback: int = 10,
                           multiplier: float = 1.3) -> dict:
    if df is None or df.empty or len(df) < lookback + 1:
        return {"met": False, "note": "Insufficient data"}
    last_vol = float(df["Volume"].iloc[-1])
    avg_vol = float(df["Volume"].iloc[-(lookback + 1):-1].mean())
    ratio = last_vol / avg_vol if avg_vol > 0 else 0
    return {"met": ratio >= multiplier, "vol_ratio": round(ratio, 2),
            "note": f"Volume {ratio:.1f}× avg" + (" (OK)" if ratio >= multiplier else "")}

def evaluate_entry_model(model_name: str, direction: str,
                          levels: dict, df_confirm: pd.DataFrame) -> dict:
    results = {}
    weights = _MODEL_WEIGHTS.get(model_name, _MODEL_WEIGHTS["model_1_poi_mss_fvg"])

    dir_label = "bullish" if direction.lower() in ("long", "bullish", "bull") else "bearish"

    if model_name in ("model_1_poi_mss_fvg", "model_3_poi_mss_fvg_ote"):
        lg_level = levels.get("liquidity_grab_level")
        lg = check_liquidity_grab(df_confirm, float(lg_level), dir_label) if lg_level else {"met": False, "note": "No level"}
        results["liquidity_grab"] = {**lg, "weight": weights["liquidity_grab"]}

        mss_level = levels.get("mss_level")
        mss = check_mss(df_confirm, float(mss_level), dir_label) if mss_level else {"met": False, "note": "No level"}
        results["mss"] = {**mss, "weight": weights["mss"]}

        fvg = check_fvg(df_confirm, dir_label, lookback=int(levels.get("fvg_lookback_bars", 8)))
        if not fvg["met"] and levels.get("displacement_fallback", True):
            disp = check_displacement(df_confirm, dir_label)
            results["fvg_or_displacement"] = {**(disp if disp["met"] else fvg), "weight": weights["fvg_or_displacement"], "source": "displacement" if disp["met"] else "fvg_strict"}
        else:
            results["fvg_or_displacement"] = {**fvg, "weight": weights["fvg_or_displacement"], "source": "fvg_strict"}

        vol = _check_volume_confirm(df_confirm)
        results["volume_confirm"] = {**vol, "weight": weights.get("volume_confirm", 0.20)}

        if model_name == "model_3_poi_mss_fvg_ote":
            sw_lo, sw_hi = levels.get("ote_swing_low"), levels.get("ote_swing_high")
            ote = check_ote(df_confirm, float(sw_lo), float(sw_hi), dir_label) if sw_lo and sw_hi else {"met": False, "note": "No OTE points"}
            results["ote"] = {**ote, "weight": weights.get("ote", 0.20)}

    elif model_name == "model_4_box":
        ch, cl = levels.get("consolidation_high"), levels.get("consolidation_low")
        cb = check_consolidation_break(df_confirm, float(ch), float(cl), dir_label) if ch and cl else {"met": False, "note": "No range"}
        results["consolidation_break"] = {**cb, "weight": weights["consolidation_break"]}

        lg_level = levels.get("liquidity_grab_level")
        lg = check_liquidity_grab(df_confirm, float(lg_level), dir_label) if lg_level else {"met": False, "note": "No level"}
        results["liquidity_grab"] = {**lg, "weight": weights["liquidity_grab"]}

        mss_level = levels.get("mss_level", ch if dir_label == "bullish" else cl)
        mss = check_mss(df_confirm, float(mss_level), dir_label) if mss_level else {"met": False, "note": "No level"}
        results["mss"] = {**mss, "weight": weights["mss"]}
    else:
        return evaluate_entry_model("model_1_poi_mss_fvg", direction, levels, df_confirm)

    score = sum(r["weight"] for r in results.values() if r.get("met"))
    max_score = sum(r["weight"] for r in results.values())
    pct = score / max_score if max_score > 0 else 0

    mss_met = results.get("mss", {}).get("met", False)
    confirmed = pct >= SCORE_CONFIRMED and mss_met
    developing = pct >= SCORE_DEVELOPING

    met_names = [k for k, v in results.items() if v.get("met")]
    pending_names = [k for k, v in results.items() if not v.get("met")]

    return {
        "model": model_name, "direction": dir_label,
        "score": round(pct, 3), "score_pct": round(pct * 100),
        "mss_met": mss_met, "mss_strong": results.get("mss", {}).get("strong", False),
        "confirmed": confirmed, "developing": developing,
        "met_count": len(met_names), "total_count": len(results),
        "results": results,
        "summary": f"{'CONFIRMED' if confirmed else 'DEVELOPING' if developing else 'NOT READY'} ({pct:.0%}) | met=[{', '.join(met_names)}] | pending=[{', '.join(pending_names)}]",
    }

# ═══════════════════════════════════════════════════════════════
# 5. ELLIOTT WAVE COUNT-BASED ENTRY EVALUATION
# ═══════════════════════════════════════════════════════════════

def evaluate_ew_entry(
    model_name: str,
    direction: str,
    levels: dict,
    current_price: float,
) -> dict:
    """
    Evaluate an EW count-based entry model.

    Unlike SMC evaluation which scans OHLCV for patterns, this is pure
    price-level math.  The count was determined by the analysis LLM;
    we just check if price is at entry levels or if invalidation hit.
    """
    invalidation = levels.get("wave_invalidation_price")
    entry_levels = levels.get("entry_levels", [])
    alt_caution = levels.get("alternate_count_caution_price")
    wave_label = levels.get("active_wave_label", "unknown")
    wave_rule = levels.get("wave_invalidation_rule", "unknown")

    dir_upper = direction.upper()
    is_short = dir_upper in ("SHORT", "BEARISH", "BEAR")

    result = {
        "model": model_name,
        "direction": direction,
        "wave_label": wave_label,
        "wave_rule": wave_rule,
        "current_price": current_price,
        "invalidation_price": invalidation,
        "invalidated": False,
        "confirmed": False,
        "filled_entries": [],
        "pending_entries": [],
        "total_fill_pct": 0.0,
        "risk_points": 0,
        "alternate_caution": False,
        "summary": "",
    }

    # ── Check invalidation ──
    if invalidation is not None:
        inv = float(invalidation)
        if is_short and current_price >= inv:
            result["invalidated"] = True
            result["summary"] = (
                f"INVALIDATED — price {current_price:.2f} >= "
                f"invalidation {inv:.2f} ({wave_rule})"
            )
            return result
        elif not is_short and current_price <= inv:
            result["invalidated"] = True
            result["summary"] = (
                f"INVALIDATED — price {current_price:.2f} <= "
                f"invalidation {inv:.2f} ({wave_rule})"
            )
            return result
        result["risk_points"] = round(abs(current_price - inv), 2)

    # ── Check alternate count caution ──
    if alt_caution is not None:
        alt = float(alt_caution)
        dist_to_alt = abs(current_price - alt)
        dist_to_inv = abs(current_price - float(invalidation)) if invalidation else 999999
        if dist_to_alt < dist_to_inv * 0.5:
            result["alternate_caution"] = True

    # ── Model-specific logic ──
    if model_name == "ew_count_fib_retrace":
        result = _eval_fib_retrace_entries(result, entry_levels, current_price, is_short)
    elif model_name == "ew_count_at_market":
        result["confirmed"] = True
        result["filled_entries"] = [{
            "price": current_price, "fib_ratio": "at_market",
            "size_pct": 1.0, "status": "filled",
        }]
        result["total_fill_pct"] = 1.0
        result["summary"] = (
            f"AT MARKET — {wave_label} | "
            f"risk {result['risk_points']}pts to {invalidation}"
        )
    elif model_name == "ew_count_break_confirm":
        result = _eval_break_confirm(result, levels, current_price, is_short)
    else:
        result = _eval_fib_retrace_entries(result, entry_levels, current_price, is_short)

    return result


def _eval_fib_retrace_entries(
    result: dict, entry_levels: list,
    current_price: float, is_short: bool,
) -> dict:
    """Check which Fib retrace entry levels have been reached."""
    filled, pending = [], []
    total_fill_pct = 0.0

    for entry in entry_levels:
        if isinstance(entry, dict):
            price = float(entry.get("price", 0))
            fib = entry.get("fib_ratio", "?")
            size_pct = float(entry.get("size_pct", 1.0 / max(len(entry_levels), 1)))
        elif isinstance(entry, (int, float)):
            price = float(entry)
            fib = "?"
            size_pct = 1.0 / max(len(entry_levels), 1)
        else:
            continue

        if price <= 0:
            continue

        buffer = price * 0.0005
        if is_short:
            reached = current_price >= (price - buffer)
        else:
            reached = current_price <= (price + buffer)

        info = {"price": price, "fib_ratio": fib, "size_pct": size_pct,
                "status": "filled" if reached else "pending"}

        if reached:
            filled.append(info)
            total_fill_pct += size_pct
        else:
            pending.append(info)

    result["filled_entries"] = filled
    result["pending_entries"] = pending
    result["total_fill_pct"] = round(min(total_fill_pct, 1.0), 2)
    result["confirmed"] = len(filled) > 0

    n_filled = len(filled)
    n_total = n_filled + len(pending)
    wave_label = result.get("wave_label", "?")
    risk = result.get("risk_points", 0)
    inv = result.get("invalidation_price", "?")

    if filled:
        fill_prices = ", ".join(f"{e['price']:.2f}" for e in filled)
        result["summary"] = (
            f"FILLED {n_filled}/{n_total} entries ({total_fill_pct:.0%} size) | "
            f"at [{fill_prices}] | {wave_label} | risk {risk}pts to {inv}"
        )
    else:
        next_price = pending[0]["price"] if pending else "?"
        result["summary"] = (
            f"WAITING — 0/{n_total} filled | "
            f"next entry at {next_price} | {wave_label}"
        )
    return result


def _eval_break_confirm(
    result: dict, levels: dict,
    current_price: float, is_short: bool,
) -> dict:
    """Check if price has broken the confirmation level."""
    break_level = levels.get("break_level")
    break_dir = levels.get("break_direction", "below" if is_short else "above")

    if break_level is None:
        result["summary"] = "NO BREAK LEVEL — cannot evaluate"
        return result

    bl = float(break_level)
    broken = current_price > bl if break_dir == "above" else current_price < bl

    result["confirmed"] = broken
    if broken:
        result["filled_entries"] = [{
            "price": current_price, "fib_ratio": "break_confirm",
            "size_pct": 1.0, "status": "filled",
        }]
        result["total_fill_pct"] = 1.0

    wave_label = result.get("wave_label", "?")
    risk = result.get("risk_points", 0)
    op = ">" if break_dir == "above" else "<"
    result["summary"] = (
        f"{'CONFIRMED' if broken else 'WAITING'} — "
        f"price {current_price:.2f} {op} {bl:.2f} = "
        f"{'YES' if broken else 'NO'} | {wave_label} | risk {risk}pts"
    )
    return result


def check_ew_invalidation(
    current_price: float, invalidation_price: float, direction: str,
) -> dict:
    """Simple invalidation check — called every cycle. Free."""
    is_short = direction.upper() in ("SHORT", "BEARISH")
    hit = current_price >= invalidation_price if is_short else current_price <= invalidation_price
    return {
        "invalidated": hit,
        "current_price": current_price,
        "invalidation_price": invalidation_price,
        "distance_pts": round(abs(current_price - invalidation_price), 2),
        "distance_pct": round(
            abs(current_price - invalidation_price) / current_price * 100, 3
        ) if current_price else 0,
    }


def check_ew_alternate_caution(
    current_price: float, caution_price: float,
    invalidation_price: float, direction: str,
) -> dict:
    """
    Check if price is approaching the level where the alternate
    count becomes more probable than the primary.
    """
    is_short = direction.upper() in ("SHORT", "BEARISH")
    dist_to_caution = abs(current_price - caution_price)
    dist_to_inv = abs(current_price - invalidation_price)

    approaching = (current_price >= caution_price) if is_short else (current_price <= caution_price)

    severity = "none"
    if approaching:
        if dist_to_inv > 0:
            pct_through = 1.0 - (dist_to_inv / (dist_to_caution + dist_to_inv))
            if pct_through > 0.7:
                severity = "high"
            elif pct_through > 0.4:
                severity = "medium"
            else:
                severity = "low"
        else:
            severity = "high"

    return {
        "caution": approaching, "severity": severity,
        "price": current_price, "caution_level": caution_price,
        "distance_to_caution_pts": round(dist_to_caution, 2),
        "distance_to_invalidation_pts": round(dist_to_inv, 2),
    }