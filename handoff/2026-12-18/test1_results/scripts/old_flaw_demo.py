"""On the UNMODIFIED scorer: the legacy test ranks a clairvoyant forecaster below a constant."""
import importlib.util, sys
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path.cwd()))
spec = importlib.util.spec_from_file_location("old_bs", sys.argv[1])
old = importlib.util.module_from_spec(spec); spec.loader.exec_module(old)

def bars(*rows, start=100.0):
    opens, prev = [], start
    for r in rows:
        opens.append(prev); prev = r[3]
    return pd.DataFrame({"Open": opens, "High": [r[2] for r in rows], "Low": [r[1] for r in rows],
                         "Close": [r[3] for r in rows], "Volume": [1] * len(rows)},
                        index=pd.to_datetime([r[0] for r in rows]))
RUN = {"_backtest_meta": {"as_of_date": "2026-01-10"}, "current_price": 100.0, "scenarios": [
    {"scenario_id": "A", "probability_pct": 100, "key_levels": {"confirmation": 105, "invalidation": 90}},
    {"scenario_id": "B", "probability_pct": 0, "key_levels": {"confirmation": 90, "invalidation": 105}},
    {"scenario_id": "C", "probability_pct": 0, "key_levels": {"confirmation": 120, "invalidation": 80}},
    {"scenario_id": "E", "probability_pct": 0, "key_levels": {"confirmation": 115, "invalidation": 85}}]}
UP = bars(("2026-01-11", 99, 106, 105), ("2026-01-12", 104, 121, 120))
rows = old.score_runs([RUN], UP, 180)
for r in rows:
    print(r["scenario_id"], r["probability_pct"], r["outcome"], "day", r["days"], "primary" if r["coupled_primary"] else "coupled")
scored = [r for r in rows if r["outcome"] in (old.CONFIRMED, old.INVALIDATED) and r["coupled_primary"]]
obs = [1.0 if r["outcome"] == old.CONFIRMED else 0.0 for r in scored]
model = [r["probability_pct"] / 100 for r in scored]
b = sum(obs) / len(obs)
print(f"legacy-scored counts: {[r['scenario_id'] for r in scored]}  outcomes {obs} (sum {sum(obs):g} for one run)")
print(f"legacy Brier, forecaster with 100% on A (the count confirmed first): "
      f"{sum((p - o) ** 2 for p, o in zip(model, obs)) / len(obs):.3f}")
print(f"legacy Brier, constant 'always {b*100:.0f}%': {sum((b - o) ** 2 for o in obs) / len(obs):.3f}")
