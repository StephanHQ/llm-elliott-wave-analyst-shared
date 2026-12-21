"""Reproduce the Aug 2026 Test 1 numbers with the UNMODIFIED scorer (release-fixes copy).

Usage (from the worktree root, so `src` imports from it):
  python run_old.py <old_module_path> <snapshot_parquet> <store_dir> [as_of_max]
"""
import importlib.util, json, sys
from pathlib import Path
import pandas as pd

sys.path.insert(0, str(Path.cwd()))
mod_path, bars_path, store_dir = sys.argv[1], sys.argv[2], sys.argv[3]
as_of_max = sys.argv[4] if len(sys.argv) > 4 else "9999-12-31"
spec = importlib.util.spec_from_file_location("old_bs", mod_path)
old = importlib.util.module_from_spec(spec); spec.loader.exec_module(old)

bars = pd.read_parquet(bars_path)
bars.index = bars.index.tz_convert("UTC").tz_localize(None)
runs = []
for f in sorted(Path(store_dir).glob("*.json")):
    o = json.loads(f.read_text())
    m = o.get("_backtest_meta") or {}
    if m.get("as_of_date") and o.get("scenarios") and m.get("source") != "live" \
            and m["as_of_date"] <= as_of_max:
        runs.append(o)
print(f"{len(runs)} runs: {[o['_backtest_meta']['as_of_date'] for o in runs]}")
rows = old.score_runs(runs, bars, 180)
old.report(rows, 1.5)
old.report_targets(old.score_targets(runs, bars, 180))
