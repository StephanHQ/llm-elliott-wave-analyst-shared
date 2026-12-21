"""
src/engine/cost.py — Cost logging and summary
"""

import json
from datetime import datetime, timezone

from ..config import STORE_DIR, COST_LOG, MODEL, CLAUDE_CLI_EFFORT


def log_cost(symbol: str, profile: str, in_tok: int, out_tok: int,
             cost: float, cached_tfs: list[str], run_mode: str = "full"):
    STORE_DIR.mkdir(exist_ok=True)
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "symbol": symbol,
        "profile": profile,
        "model": MODEL,
        "effort": CLAUDE_CLI_EFFORT,
        "run_mode": run_mode,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cost_usd": round(cost, 6),
        "cached_timeframes": cached_tfs,
    }
    with open(COST_LOG, "a") as f:
        f.write(json.dumps(entry) + "\n")


def print_cost_summary():
    if not COST_LOG.exists():
        return
    total = 0.0
    count = 0
    by_symbol: dict[str, float] = {}
    by_type: dict[str, float] = {}
    with open(COST_LOG) as f:
        for line in f:
            if not line.strip():
                continue
            e = json.loads(line)
            c = e.get("cost_usd", 0)
            total += c
            count += 1
            a = e.get("symbol", e.get("asset", "?"))
            by_symbol[a] = by_symbol.get(a, 0) + c
            t = e.get("type", e.get("run_mode", "analysis"))
            by_type[t] = by_type.get(t, 0) + c

    print(f"\n💰 COST SUMMARY")
    print(f"{'─' * 60}")
    print(f"  History: {count} calls  |  Total: ${total:.4f}")
    for a, c in sorted(by_symbol.items()):
        print(f"    {a}: ${c:.4f}")
    if by_type:
        print(f"\n  By type:")
        for t, c in sorted(by_type.items()):
            print(f"    {t}: ${c:.4f}")