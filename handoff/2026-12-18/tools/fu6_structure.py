"""Follow-up 6: what the structure checks say on the final prices, against what was recorded.

Run from a worktree: python -B <this file>. Reads _history/<SYM>/ run files and
trades.jsonl, calls no model, writes nothing.

At run time validate_entry_zone / validate_stop_structural / validate_targets_structural
saw the model's prices, before the Elliott wave recalculation. The stored signals hold
the final prices, so running the same checks on them shows what changes.
"""
import glob
import json
from collections import Counter

from src.engine.validation import validate_entry_zone
from src.smc_conditions import validate_stop_structural, validate_targets_structural

rows = {}
for m in ["BTCUSD", "SPXUSD", "XAUUSD"]:
    for n, line in enumerate(open(f"_history/{m}/trades.jsonl"), 1):
        r = json.loads(line)
        rows[(r["run_id"], r["signal_id"])] = (m, n, r)

runs = {}
for f in sorted(glob.glob("_history/*USD/*_cascade.json")) + sorted(glob.glob("_history/*USD/2026-*.json")):
    d = json.load(open(f))
    if isinstance(d, dict) and d.get("run_id"):
        runs.setdefault(d["run_id"], d)

changes = Counter()
seen = 0
for key, (m, n, r) in sorted(rows.items(), key=lambda kv: (kv[1][0], kv[1][1])):
    d = runs.get(key[0])
    if not d:
        print("no run file for", key)
        continue
    sig = next((s for s in d.get("signals", []) if s.get("signal_id") == key[1]), None)
    if sig is None:
        print("signal not in its run file", key)
        continue
    seen += 1
    structural = d.get("structural_levels", {}) or {}
    price = d.get("current_price") or 0
    moved = [c for c in sig.get("ew_corrections") or []]
    old_ez = sig.get("entry_validation") or {}
    new_ez = validate_entry_zone(sig, structural, price)
    old_st = sig.get("stop_validation") or {}
    new_st = (validate_stop_structural(sig["stop_loss"], sig["direction"], structural)
              if sig.get("stop_loss") and structural else None) or {}
    old_tg = sig.get("target_validation") or {}
    new_tg = (validate_targets_structural(sig["targets"], sig["direction"], structural)
              if sig.get("targets") and structural else None) or {}
    diffs = []
    if old_ez.get("flag") != new_ez.get("flag"):
        diffs.append(f"entry flag {old_ez.get('flag')} -> {new_ez.get('flag')}")
        changes[f"entry {old_ez.get('flag')}->{new_ez.get('flag')}"] += 1
    om = (old_ez.get("matched_level") or {}).get("type")
    nm = (new_ez.get("matched_level") or {}).get("type")
    if om != nm:
        diffs.append(f"entry level {om} -> {nm}")
        changes["entry matched level"] += 1
    if old_ez.get("is_at_current_price") != new_ez.get("is_at_current_price"):
        diffs.append(f"at price {old_ez.get('is_at_current_price')} -> {new_ez.get('is_at_current_price')}")
        changes["entry at price"] += 1
    if old_st.get("valid") != new_st.get("valid"):
        diffs.append(f"stop near structure {old_st.get('valid')} -> {new_st.get('valid')}")
        changes[f"stop {old_st.get('valid')}->{new_st.get('valid')}"] += 1
    if old_tg.get("valid") != new_tg.get("valid"):
        diffs.append(f"targets match {old_tg.get('valid')} -> {new_tg.get('valid')}")
        changes[f"targets {old_tg.get('valid')}->{new_tg.get('valid')}"] += 1
    if diffs:
        print(f"{m} row {n:>2} {r['timestamp'][:16]} {r['trade_horizon']:<8} {r['direction']:<5} "
              f"recalculated: {'yes' if moved else 'no '} | " + "; ".join(diffs))
    if new_ez.get("flag") == "REJECT":
        print(f"   -> REJECT on final prices: {new_ez.get('reason')}")

print(f"\nrows checked: {seen} of {len(rows)}")
print("changes:", dict(changes) or "none")
