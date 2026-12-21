import json, sys
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path.cwd()))
from backtest_scenarios import load_bars_snapshot
bars = load_bars_snapshot("/Volumes/ATM_project/claude-scratch/elliott-public-repo/data_snapshot/test1/BTCUSD_1d.parquet")
store = sys.argv[1] if len(sys.argv) > 1 else "_backtest_store/BTCUSD"
as_of_max = sys.argv[2] if len(sys.argv) > 2 else "2026-01-31"
def first_touch(win, level):
    m = (win.Low <= level) & (win.High >= level)
    if not m.any(): return None
    return int((m.idxmax() - win.index[0]).days) + 1
for f in sorted(Path(store).glob("2*.json")):
    o = json.loads(f.read_text()); a = o["_backtest_meta"]["as_of_date"]
    if a > as_of_max: continue
    spot = o["current_price"]
    s = pd.Timestamp(a)
    win = bars[(bars.index > s) & (bars.index <= s + pd.Timedelta(days=180))]
    print(f"\n{a} spot {spot:,.0f}  window hi {win.High.max():,.0f} ({(win.High.max()/spot-1)*100:+.1f}%) lo {win.Low.min():,.0f} ({(win.Low.min()/spot-1)*100:+.1f}%)")
    for sc in sorted(o["scenarios"], key=lambda x: -x["probability_pct"]):
        kl = sc.get("key_levels") or {}
        c, i = kl.get("confirmation"), kl.get("invalidation")
        tc, ti = first_touch(win, c), first_touch(win, i)
        print(f"  {sc['scenario_id']} {sc['probability_pct']:>3}% {sc.get('direction_bias','')[:4]:4} conf {c:>10,.0f} ({(c/spot-1)*100:+6.1f}%) d{str(tc):>4}   inval {i:>10,.0f} ({(i/spot-1)*100:+6.1f}%) d{str(ti):>4}   | {sc.get('label','')[:90]}")
