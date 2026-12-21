"""
src/engine/display.py — Console output formatting
"""

from ..config import SUPPRESS_SIGNALS_CONTRADICTING_LEAD

SEP = "─" * 60


def _tp(t) -> float:
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, dict):
        return float(t.get("price", t.get("level", t.get("value", 0))))
    try:
        return float(t)
    except (ValueError, TypeError):
        return 0.0


def display(output: dict):
    run_mode = output.get("run_mode", "full")
    mode_tag = " [DELTA]" if run_mode == "delta" else ""

    print(f"\n{'═' * 60}")
    print(f"  {output.get('asset', '?')}  |  {output.get('current_price', '?')}  |  {output.get('analyzed_at', '')}{mode_tag}")
    print(f"  Run: {output.get('run_id', '?')}  |  Trigger: {output.get('run_trigger', '?')}")
    print(f"{'═' * 60}")

    _display_structural_levels(output.get("structural_levels", {}))
    _display_market_structure(output)
    _display_scenarios(output.get("scenarios", []))
    _display_signals(output.get("signals", []))
    _display_validations(output.get("_validations", []))
    _display_telegram(output.get("telegram_message", {}))

    print(f"\n{'═' * 60}\n")


def _display_structural_levels(sl: dict):
    if not sl:
        return

    print(f"\n🏗  STRUCTURAL LEVELS")
    print(SEP)

    for zone_type, label, icon in [("demand_zones", "DEMAND", "🟩"), ("supply_zones", "SUPPLY", "🟥")]:
        zones = sl.get(zone_type, [])
        if zones:
            print(f"\n  {icon} {label} ZONES ({len(zones)})")
            for z in zones:
                lo, hi = z.get("price_low", "?"), z.get("price_high", "?")
                tf, src = z.get("timeframe", "?"), z.get("source", "?")
                dt = z.get("formed_date", "")[:10]
                tests = z.get("tested_count", 0)
                lo_s = f"${lo:,.2f}" if isinstance(lo, (int, float)) else str(lo)
                hi_s = f"${hi:,.2f}" if isinstance(hi, (int, float)) else str(hi)
                test_s = f"  ({tests}× tested)" if tests else ""
                print(f"    {lo_s}–{hi_s}  [{tf}]  {src}  {dt}{test_s}")

    for fvg_type, label, icon in [("fvg_bullish", "BULLISH FVG", "🔵"), ("fvg_bearish", "BEARISH FVG", "🔴")]:
        fvgs = sl.get(fvg_type, [])
        if fvgs:
            print(f"\n  {icon} {label} ({len(fvgs)})")
            for f in fvgs:
                lo, hi = f.get("price_low", "?"), f.get("price_high", "?")
                tf = f.get("timeframe", "?")
                dt = f.get("formed_date", "")[:10]
                filled = " (filled)" if f.get("filled") else " (unfilled)"
                lo_s = f"${lo:,.2f}" if isinstance(lo, (int, float)) else str(lo)
                hi_s = f"${hi:,.2f}" if isinstance(hi, (int, float)) else str(hi)
                print(f"    {lo_s}–{hi_s}  [{tf}]  {dt}{filled}")

    for swing_type, label in [("swing_highs", "SWING HIGHS"), ("swing_lows", "SWING LOWS")]:
        swings = sl.get(swing_type, [])
        if swings:
            print(f"\n  📍 {label} ({len(swings)})")
            for s in swings:
                p = s.get("price", "?")
                p_s = f"${p:,.2f}" if isinstance(p, (int, float)) else str(p)
                print(f"    {p_s}  [{s.get('timeframe', '?')}]  {s.get('date', '')[:10]}  {s.get('significance', '')}")

    fibs = sl.get("fib_levels", [])
    if fibs:
        print(f"\n  📐 FIB LEVELS ({len(fibs)})")
        for f in fibs:
            p = f.get("price", "?")
            p_s = f"${p:,.2f}" if isinstance(p, (int, float)) else str(p)
            print(f"    {f.get('ratio', '?')} ({f.get('direction', '?')}) → {p_s}  of {f.get('of_move', '?')}")

    for rng_type, label in [("consolidation_ranges", "CONSOLIDATION RANGES"),
                             ("equal_highs", "EQUAL HIGHS"), ("equal_lows", "EQUAL LOWS")]:
        items = sl.get(rng_type, [])
        if items:
            print(f"\n  📦 {label} ({len(items)})")
            for item in items:
                if "price_low" in item:
                    lo_s = f"${item['price_low']:,.2f}" if isinstance(item['price_low'], (int, float)) else str(item['price_low'])
                    hi_s = f"${item['price_high']:,.2f}" if isinstance(item['price_high'], (int, float)) else str(item['price_high'])
                    print(f"    {lo_s}–{hi_s}  [{item.get('timeframe', '?')}]  {item.get('description', '')}")
                else:
                    p = item.get("price", "?")
                    p_s = f"${p:,.2f}" if isinstance(p, (int, float)) else str(p)
                    print(f"    {p_s}  [{item.get('timeframe', '?')}]  {item.get('description', '')}")


def _display_market_structure(output: dict):
    ms = output.get("market_structure_read", {})
    if ms:
        print(f"\n📊 MARKET STRUCTURE")
        print(SEP)
        for key in ("highest_tf_wave_read", "mid_tf_wave_read", "lowest_tf_wave_read"):
            val = ms.get(key)
            if val:
                label = key.replace("_", " ").title()
                print(f"  {label}:")
                for line in val.replace("\n", ". ").split(". "):
                    line = line.strip()
                    if line:
                        print(f"    {line}")
        coh = ms.get("cross_tf_coherence")
        if coh:
            print(f"  Coherence: {coh}")
        fw = ms.get("dominant_frameworks_used", [])
        if fw:
            print(f"  Frameworks: {', '.join(fw)}")

    su = output.get("structure_update")
    if su:
        print(f"\n📊 STRUCTURE UPDATE")
        print(SEP)
        for line in su.replace("\n", ". ").split(". "):
            line = line.strip()
            if line:
                print(f"  {line}")


def _display_scenarios(scenarios: list):
    if not scenarios:
        return

    print(f"\n🎯 SCENARIOS")
    print(SEP)

    for s in scenarios:
        sid = s.get("scenario_id", "?")
        pct = s.get("probability_pct", "?")
        label = s.get("label", "")
        bias = s.get("direction_bias", "")
        status = s.get("status", "")

        if status == "UNCHANGED":
            delta_note = s.get("delta_note", "")
            note_str = f" — {delta_note}" if delta_note else ""
            print(f"\n  [{sid}] {label or '(unchanged)'}")
            print(f"      Probability: {pct}%  |  UNCHANGED{note_str}")
            continue

        stale = s.get("timeframes_since_refined")
        if stale:
            print(f"      ⧗ last refined on {s.get('last_refined_timeframe')} — "
                  f"{stale} finer timeframe(s) added nothing to this count")

        inv = s.get("key_levels", {}).get("invalidation", "—")
        conf_level = s.get("key_levels", {}).get("confirmation", "")
        conf_str = f"  |  Confirmation: {conf_level}" if conf_level else ""
        print(f"\n  [{sid}] {label}")
        print(f"      Probability: {pct}%  |  Bias: {bias}  |  Invalidation: {inv}{conf_str}")
        print(f"      Timeframes: {', '.join(s.get('supporting_timeframes', []))}")
        print(f"      Frameworks: {', '.join(s.get('frameworks_used', []))}")

        wc = s.get("wave_count", {})
        if wc:
            pos = wc.get("wave_position_detail", wc.get("current_wave", "?"))
            pat = wc.get("pattern_type", "?")
            comp = wc.get("wave_completion_pct", "?")
            deg = wc.get("degree", "?")
            print(f"      🌊 EW: {pos}  |  {pat}  |  {deg} degree  |  ~{comp}% complete")

            for ft in wc.get("fibonacci_targets", []):
                if isinstance(ft, str):
                    print(f"      Fib: {ft}")
                elif isinstance(ft, dict):
                    ratio = ft.get("ratio", "?")
                    fprice = ft.get("price", "?")
                    status_ft = ft.get("status", "")
                    status_str = f" ← {status_ft.upper()}" if status_ft else ""
                    if isinstance(fprice, (int, float)):
                        print(f"      Fib: {ratio} → ${fprice:,.0f}{status_str}")
                    else:
                        print(f"      Fib: {ratio} → {fprice}{status_str}")

            violations = wc.get("ew_rule_violations", "none")
            if violations and violations != "none":
                print(f"      ⚠ EW violations: {violations}")

        reasoning = s.get("reasoning", "")
        if reasoning:
            _print_wrapped(reasoning, indent=6, width=120)


def _display_signals(signals: list):
    # Same suppression as the telegram message: a signal opposing its own run's
    # lead scenario is hidden from the tradeable list but still recorded and
    # scored. Announced rather than silently dropped, so it reads as withheld.
    if SUPPRESS_SIGNALS_CONTRADICTING_LEAD:
        hidden = [s for s in signals
                  if s.get("contradicts_lead_scenario")
                  and s.get("signal_type") in ("NEW", "UPDATE")]
        if hidden:
            signals = [s for s in signals if not (
                s.get("contradicts_lead_scenario")
                and s.get("signal_type") in ("NEW", "UPDATE"))]
            print(f"  ⚠ {len(hidden)} signal(s) withheld — they oppose this run's lead "
                  f"scenario (still recorded and backtested)")
    if not signals:
        return

    swing = [s for s in signals if s.get("trade_horizon", "swing") == "swing"]
    intra = [s for s in signals if s.get("trade_horizon") == "intraday"]
    other = [s for s in signals if s.get("trade_horizon") not in ("swing", "intraday")]

    for label, sigs in [("SWING", swing), ("INTRADAY", intra), ("OTHER", other)]:
        if not sigs:
            continue
        print(f"\n📡 SIGNALS — {label}")
        print(SEP)
        for sig in sigs:
            _display_signal(sig)


def _display_signal(sig: dict):
    stype = sig.get("signal_type", "?")
    direction = sig.get("direction", "?")
    conf = sig.get("confidence", 0)
    horizon = sig.get("trade_horizon", "?")
    context = sig.get("trade_context", "")
    icon = {"LONG": "🟢", "SHORT": "🔴"}.get(direction, "⚪")
    type_icon = {"NEW": "🆕", "UPDATE": "🔄", "INVALIDATED": "❌", "NO_TRADE": "⏸ "}.get(stype, "•")
    ctx_str = f"  |  {context.upper()}" if context else ""

    print(f"\n  {type_icon} {icon} {direction}  |  {stype}  |  {horizon.upper()}{ctx_str}  |  Confidence: {conf}%")
    wl = sig.get("wave_label", "")
    if wl:
        print(f"    🌊 Wave context: {wl}")

    if stype == "NO_TRADE":
        print(f"    {sig.get('notes', 'No actionable setup on this horizon')}")
        return

    entry = sig.get("entry_zone", [])
    stop = sig.get("stop_loss", "—")
    targets = sig.get("targets", [])

    rr_val = sig.get("rr_validation", {})
    if rr_val:
        blended = rr_val.get("blended_rr", "?")
        best = rr_val.get("best_rr", "?")
        risk_pts = rr_val.get("risk_points", "?")
        corrected = " ⚠ CORRECTED" if sig.get("rr_corrected") else ""
        rr_str = (f"R:R {blended} zone middle to average target / best case {best}"
                  f"  |  Risk: {risk_pts}pts{corrected}")
    else:
        rr_str = f"R:R {sig.get('risk_reward', '—')}"

    if entry:
        print(f"    Entry: {entry[0]}–{entry[-1]}" if len(entry) > 1 else f"    Entry: {entry[0]}")

    ez_val = sig.get("entry_validation", {})
    matched = ez_val.get("matched_level")
    if matched:
        print(f"    📌 Based on: {matched.get('type', '?')} [{matched.get('timeframe', '?')}] "
              f"formed {matched.get('formed_date', matched.get('date', '?'))}")
    ez_ref = sig.get("entry_trigger", {}).get("entry_zone_reference", "")
    if ez_ref and not matched:
        print(f"    📌 Ref: {ez_ref}")
    if ez_val.get("flag") == "WARN":
        print(f"    ⚠ {ez_val.get('reason', '')}")

    targets_str = ", ".join(f"${_tp(t):,.0f}" for t in targets[:4]) if targets else "—"
    print(f"    Stop: {stop}  |  Targets: [{targets_str}]")
    print(f"    {rr_str}")

    trigger = sig.get("entry_trigger", {})
    if trigger:
        model = trigger.get("entry_model", "")
        if model:
            print(f"    📐 Entry model: {model}")
        ttype = trigger.get("type", "")
        desc = trigger.get("description", "")
        tf = trigger.get("confirmation_timeframe", "")
        if ttype or desc:
            print(f"    🎯 Trigger ({ttype}): {desc}")
        if tf:
            print(f"       Confirm TF: {tf}")

        levels = trigger.get("confirmation_levels", {})
        if levels:
            for lk, lv in levels.items():
                if isinstance(lv, bool):
                    lv_str = "yes" if lv else "no"
                elif isinstance(lv, (int, float)):
                    lv_str = f"${lv:,.2f}" if lv > 100 else str(lv)
                else:
                    lv_str = str(lv)
                print(f"       📏 {lk}: {lv_str}")

        pre_inv = trigger.get("invalidation_before_entry", {})
        if isinstance(pre_inv, dict) and pre_inv.get("price"):
            print(f"       ✗ Setup dies if: {pre_inv.get('condition', '?')} "
                  f"${pre_inv['price']:,.0f}  — {pre_inv.get('description', '')}")
        elif isinstance(pre_inv, str) and pre_inv:
            print(f"       ✗ Setup dies if: {pre_inv}")

    validity = sig.get("validity", "")
    if validity:
        print(f"    Valid: {validity}")
    mgmt = sig.get("trade_management", "")
    if mgmt:
        print(f"    Management: {mgmt}")


def _display_validations(validations: list):
    flagged = [v for v in validations
               if v.get("rr", {}).get("rr_mismatch")
               or v.get("entry", {}).get("flag") in ("WARN", "REJECT")
               or (v.get("stop") and not v["stop"].get("valid"))
               or (v.get("targets") and not v["targets"].get("valid"))
               or (v.get("confirm") and v["confirm"].get("issues"))]

    if not flagged:
        return

    print(f"\n⚠  VALIDATION FLAGS")
    print(SEP)
    for v in flagged:
        sid = v.get("signal_id", "?")
        rr = v.get("rr", {})
        ez = v.get("entry", {})
        st = v.get("stop", {})
        tg = v.get("targets", {})
        cf = v.get("confirm", {})

        if rr.get("rr_mismatch"):
            print(f"  {sid}: R:R stated {rr['stated_rr']} → blended {rr['blended_rr']}, best {rr['best_rr']}")
        if ez and ez.get("flag") in ("WARN", "REJECT"):
            print(f"  {sid}: Entry — {ez['reason']}")
        if st and not st.get("valid"):
            print(f"  {sid}: Stop — {st.get('reason', '?')}")
        if tg and not tg.get("valid"):
            print(f"  {sid}: Targets — {tg.get('reason', '?')}")
        if cf and cf.get("issues"):
            for iss in cf["issues"]:
                print(f"  {sid}: Confirm — {iss.get('issue', '?')}")


def _display_telegram(tg: dict):
    if tg.get("send"):
        print(f"\n💬 TELEGRAM")
        print(SEP)
        print(f"  {tg.get('text', '')}")


def _print_wrapped(text: str, indent: int = 6, width: int = 120):
    prefix = " " * indent
    words = text.split()
    line = prefix
    for w in words:
        if len(line) + len(w) + 1 > width:
            print(line)
            line = prefix + w
        else:
            line += " " + w if line.strip() else prefix + w
    if line.strip():
        print(line)