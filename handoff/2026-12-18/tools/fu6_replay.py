"""Follow-up 6 replay: the stored runs through post_process_signals on the new code.

Run from a worktree: PYTHONPATH=$PWD python -B <this file>. Reads _history/<SYM>/
run files and trades.jsonl, calls no model, writes nothing.

The stored signals hold the final prices, which the Elliott wave recalculation
reproduces, so this shows what the new checks record and reject on them.
"""
import contextlib
import copy
import glob
import io
import json
from collections import Counter

from src.engine.validation import post_process_signals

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

tally = Counter()
errors = []
for run_id, d in sorted(runs.items()):
    out = copy.deepcopy(d)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            post_process_signals(out, current_price=out.get("current_price") or 0)
    except Exception as e:  # noqa: BLE001
        errors.append(f"{run_id}: {type(e).__name__}: {e}")
        continue
    for before, after in zip(d.get("signals", []), out.get("signals", [])):
        key = (run_id, before.get("signal_id"))
        if key not in rows or before.get("signal_type") not in ("NEW", "UPDATE"):
            continue
        tally["rows replayed"] += 1
        for field in ("entry_zone", "stop_loss", "targets"):
            if before.get(field) != after.get(field):
                tally[f"{field} changed by the replay"] += 1
        ez = after.get("entry_validation") or {}
        tally[f"entry {ez.get('flag')}"] += 1
        st = after.get("stop_validation")
        tally["stop near structure" if st and st.get("valid") else
              "stop not checked" if st is None else "stop flagged"] += 1
        if st and not st.get("valid"):
            m, n, r = rows[key]
            print(f"  stop flagged: {m} row {n} {r['trade_horizon']} {r['direction']}: {st.get('reason')}")
        tg = after.get("target_validation")
        tally["targets match" if tg and tg.get("valid") else
              "targets not checked" if tg is None else "targets flagged"] += 1
        if after.get("rejected_by"):
            tally[f"rejected by {after['rejected_by']}"] += 1
        else:
            tally["issued"] += 1

for k in sorted(tally):
    print(f"{k}: {tally[k]}")
print("errors:", errors or "none")
