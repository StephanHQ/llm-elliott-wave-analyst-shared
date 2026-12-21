"""Re-run the NEW post_process_signals on deep copies of every stored live run.

Stored signals already carry the final prices (after the Elliott wave
recalculation), so re-running is a cross-check of the final checks through the
whole pipeline, not a replay of the model's raw output.
"""
import contextlib, copy, glob, io, json, os
from src.engine.validation import post_process_signals

trade_keys = set()
for m in ["BTCUSD", "SPXUSD", "XAUUSD"]:
    for line in open(f"_history/{m}/trades.jsonl"):
        r = json.loads(line); trade_keys.add((r["run_id"], r["signal_id"]))

runs = {}
for f in sorted(glob.glob("_history/*USD/*_cascade.json")) + sorted(glob.glob("_history/*USD/2026-*.json")):
    d = json.load(open(f))
    runs.setdefault(d.get("run_id"), (f, d))          # cascade file first, if there is one

outcome = {}
moved = []
for run_id, (f, d) in sorted(runs.items()):
    out = copy.deepcopy(d)
    before = {s.get("signal_id"): (s.get("signal_type"), s.get("entry_zone"), s.get("stop_loss"),
                                   json.dumps(s.get("targets"))) for s in d.get("signals", [])}
    with contextlib.redirect_stdout(io.StringIO()):
        post_process_signals(out, current_price=d.get("current_price") or 0)
    for s in out.get("signals", []):
        b = before[s.get("signal_id")]
        if b[0] not in ("NEW", "UPDATE"):
            continue
        key = (run_id, s.get("signal_id"))
        outcome[key] = (s.get("signal_type"), s.get("rejected_by"), s.get("notes"))
        if (s.get("entry_zone"), s.get("stop_loss"), json.dumps(s.get("targets"))) != b[1:]:
            moved.append(key)

print("NEW/UPDATE signals in run files:", len(outcome), "| in trades.jsonl:", len(trade_keys),
      "| in both:", len(trade_keys & set(outcome)))
print("only in trades.jsonl:", sorted(trade_keys - set(outcome)))
print("only in run files:", sorted(set(outcome) - trade_keys))
print("prices changed by the re-run (should be none):", moved)
rej = {k: v for k, v in outcome.items() if v[0] == "NO_TRADE"}
from collections import Counter
print("rejected:", len(rej), Counter(v[1] for v in rej.values()))
for k, v in sorted(rej.items(), key=lambda kv: (kv[1][1], kv[0])):
    print(f"  {v[1]:15s} {k[0]:22s} {k[1]}")
