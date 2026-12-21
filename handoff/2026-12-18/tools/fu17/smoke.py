"""Smoke run of src/baseline.py on the snapshot (run from the worktree)."""
import json, time, sys
from src.backtest import score_signals, load_signals
from src.config import HISTORY_DIR
from src.scoring_data import load_snapshot, snapshot_as_of
from src.baseline import coin_flip_baseline
SNAP = "/Volumes/ATM_project/claude-scratch/elliott-public-repo/data_snapshot"
syms = ["BTCUSD", "SPXUSD", "XAUUSD"]
sigs = [s for m in syms for s in load_signals(HISTORY_DIR, m)]
prices = load_snapshot(SNAP, syms); as_of = snapshot_as_of(SNAP)
res = score_signals(sigs, prices, as_of_utc=as_of)
t0 = time.time()
rep = coin_flip_baseline(sigs, res, prices, as_of)
print(f"{time.time()-t0:.1f}s  twins: {rep['twin_accounting']}  left out {rep['left_out_without_price']}")
for k, g in rep["groups"].items():
    print(f"{k:<28} signals {g['signals']:>2} days {g['market_days']:>2} trades {g['trades']:>2}/{g['twin_trades']:>2} "
          f"real {g['real_total_r']:+7.2f} twins {g['all_twins_total_r']:+7.2f}" + (f" | out {g['left_out']['r_net']}" if g.get('left_out') else ""))
    for unit in ("per_signal", "per_day"):
        e, d = g[unit]["exact"], g[unit]["draws"]
        print(f"   {unit:<10} coins {g[unit]['coins']:>2} exact mean {e['mean_r']:+6.2f} sd {e['sd_r']:5.2f} "
              f"p5 {e['p5_r']:+6.2f} p50 {e['p50_r']:+6.2f} p95 {e['p95_r']:+6.2f} share {e['share_at_or_above_real']:.4f} "
              f"| draws mean {d['mean_r']:+6.2f} p5 {d['p5_r']:+6.2f} p95 {d['p95_r']:+6.2f} share {d['share_at_or_above_real']:.4f}")
if len(sys.argv) > 1:
    json.dump(rep, open(sys.argv[1], "w"), indent=1, default=str)
