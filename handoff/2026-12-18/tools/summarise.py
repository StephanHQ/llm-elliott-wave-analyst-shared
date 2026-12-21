"""One compact summary of a backtest_signals.py --out file."""
import json, sys
d = json.load(open(sys.argv[1]))
s = d.get("summary") or {}
label = sys.argv[2] if len(sys.argv) > 2 else ""
acc = s.get("accounting", {})
def line(name, st):
    if not st or not st.get("trades"):
        return f"{name} 0"
    g, n = st.get("gross", {}), st.get("net", {})
    return (f"{name} {st['trades']} trades, {g.get('won')} won, total {g.get('total_r'):+.2f}R gross"
            f" / {n.get('total_r'):+.2f}R net, mean {g.get('mean_r'):+.2f}, median {g.get('median_r'):+.2f}")
print(f"[{label}] rows: " + ", ".join(f"{k} {v}" for k, v in acc.items()))
for m in ("total", "BTCUSD", "SPXUSD", "XAUUSD"):
    print("   " + line(m, s.get(m)))
