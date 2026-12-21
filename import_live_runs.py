#!/usr/bin/env python3
"""
import_live_runs.py — count live runs as backtest sample points
═══════════════════════════════════════════════════════════════

A live run is the cleanest blind observation this project produces: its as-of
date is *now*, so its outcome window is entirely in the future and no training
data can leak into it. It is also stronger than what historical_analysis.py
reconstructs, because the sentiment it saw was real rather than rebuilt from
cache.

Those runs were being thrown away for scoring purposes. They land in
`_history/<SYMBOL>/`, while backtest_scenarios.py reads `_backtest_store/`, and
nothing bridged the two. This does.

What it does NOT do is pretend repeat runs are independent. Several runs on one
day (2026-08-26 has four) share the same input data and the same forward window
— they are one observation measured repeatedly, which is an *ensemble*, not four
samples. Each import is tagged with its run_id and as-of date so the scorer can
tell the difference; `backtest_scenarios.py` reports run count and distinct-day
count separately for exactly this reason.

Usage:
    python import_live_runs.py                 # every symbol found in _history/
    python import_live_runs.py BTCUSD XAUUSD   # named symbols only
    python import_live_runs.py --dry-run
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from src.config import PROJECT_ROOT, HISTORY_DIR, resolve_symbol

BACKTEST_STORE = PROJECT_ROOT / "_backtest_store"


def _as_of_of(output: dict, path: Path) -> str | None:
    """The date the run SAW, which is what a backtest cutoff means."""
    ts = output.get("analyzed_at")
    if isinstance(ts, str) and len(ts) >= 10:
        return ts[:10]
    rid = output.get("run_id") or ""
    # run ids look like BTCUSD-20260827T0348
    if "-" in rid:
        stamp = rid.rsplit("-", 1)[-1]
        if len(stamp) >= 8 and stamp[:8].isdigit():
            d = stamp[:8]
            return f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    return None


def _is_full_run(output: dict) -> bool:
    return bool(output.get("scenarios")) and isinstance(
        output.get("current_price"), (int, float))


def _scoreable(output: dict) -> int:
    """Scenarios the level-race scorer can actually resolve.

    Older runs use a different key_levels schema — support/resistance lists plus
    a bare invalidation, with no `confirmation` (see _history/BTC/, 2026-03-27).
    score_runs skips those silently, so count them here instead of reporting an
    import that adds nothing scoreable.
    """
    n = 0
    for sc in output.get("scenarios", []):
        kl = sc.get("key_levels") or {}
        if isinstance(kl.get("confirmation"), (int, float)) and \
           isinstance(kl.get("invalidation"), (int, float)):
            n += 1
    return n


def discover(symbol_dir: Path) -> list[tuple[Path, dict, str, str]]:
    """(path, output, as_of, run_id) for every scoreable live run."""
    found = []
    for f in sorted(symbol_dir.glob("*.json")):
        # *_cascade.json is archive_cascade_progress' per-step record, not the
        # run's final output — and it carries the SAME run_id, so importing both
        # would file one observation twice. Three of BTCUSD's runs have both.
        # (Excluded explicitly: the final output only won before because its
        # timestamp filename happens to sort first.)
        if f.name.endswith("_cascade.json"):
            continue
        try:
            o = json.loads(f.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(o, dict) or not _is_full_run(o):
            continue
        as_of = _as_of_of(o, f)
        if not as_of:
            continue
        run_id = o.get("run_id") or f"{symbol_dir.name}-{f.stem}"
        found.append((f, o, as_of, run_id))
    return found


def import_symbol(symbol: str, dry_run: bool = False) -> dict:
    src = HISTORY_DIR / symbol
    dest_dir = BACKTEST_STORE / symbol
    runs = discover(src)
    stats = {"found": len(runs), "imported": 0, "skipped": 0,
             "days": sorted({r[2] for r in runs}), "collisions": [],
             "unscoreable": sum(1 for _, o, _, _ in runs if _scoreable(o) == 0)}
    if not runs:
        return stats

    if not dry_run:
        dest_dir.mkdir(parents=True, exist_ok=True)

    for path, output, as_of, run_id in runs:
        dest = dest_dir / f"live_{run_id}.json"
        if dest.exists():
            stats["skipped"] += 1
            continue
        # A reconstructed run already covering this date is the SAME observation
        # measured a second way. Not an error — but they must not be pooled as
        # two independent samples, so say so.
        recon = dest_dir / f"{as_of.replace('-', '')}.json"
        if recon.exists():
            stats["collisions"].append(as_of)
        if dry_run:
            stats["imported"] += 1
            continue
        payload = dict(output)
        payload["_backtest_meta"] = {
            "as_of_date": as_of,
            "source": "live",
            "run_id": run_id,
            "origin_path": str(path.relative_to(PROJECT_ROOT)),
            "imported_at": datetime.now(timezone.utc).isoformat(),
        }
        dest.write_text(json.dumps(payload, indent=2))
        stats["imported"] += 1
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("symbols", nargs="*", help="Symbols (default: all in _history/)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.symbols:
        candidates = [s.upper() for s in args.symbols]
    else:
        candidates = sorted(d.name for d in HISTORY_DIR.iterdir()
                            if d.is_dir() and not d.name.startswith("_")) \
            if HISTORY_DIR.exists() else []

    # The store is keyed by the canonical symbol because the scorer resolves it
    # to a yfinance ticker. A legacy directory like _history/BTC/ would import
    # into an unscoreable _backtest_store/BTC/.
    symbols = []
    for c in candidates:
        try:
            symbols.append(resolve_symbol(c)["symbol"])
        except Exception as e:
            print(f"  ⚠ skipping _history/{c}/ — {e}")

    if not symbols:
        print("No symbols found under _history/")
        return

    total_runs = total_days = 0
    print(f"\n{'symbol':10} {'runs':>5} {'new':>5} {'known':>6} {'distinct days':>14}")
    print("─" * 46)
    for sym in symbols:
        st = import_symbol(sym, args.dry_run)
        if not st["found"]:
            continue
        total_runs += st["imported"]
        total_days += len(st["days"])
        print(f"{sym:10} {st['found']:>5} {st['imported']:>5} {st['skipped']:>6} "
              f"{len(st['days']):>14}")
        if st["collisions"]:
            print(f"           ⚠ {len(st['collisions'])} date(s) also have a "
                  f"reconstructed run: {', '.join(sorted(set(st['collisions'])))}")
            print( "             same observation measured twice — do not pool them")
        # Repeat runs in a day are an ensemble, not extra samples. Surfacing the
        # ratio here stops the sample looking larger than it is.
        if st["unscoreable"]:
            print(f"           ⚠ {st['unscoreable']} run(s) have no scoreable "
                  f"confirmation/invalidation pair (older key_levels schema) —")
            print( "             imported for the record, but the level race skips them")
        if st["found"] > len(st["days"]):
            per = st["found"] / len(st["days"])
            print(f"           ℹ {st['found']} runs across {len(st['days'])} day(s) "
                  f"({per:.1f}/day) — repeat runs share their forward window and")
            print( "             are ONE observation ensembled, not several")

    verb = "would import" if args.dry_run else "imported"
    print(f"\n{verb} {total_runs} run(s) spanning {total_days} distinct day(s)")
    if not args.dry_run and total_runs:
        print("score with:  python backtest_scenarios.py <SYMBOL>")
        print("note: a run needs ~30d of forward bars before most scenarios resolve "
              "(median 13d, p90 101d)")


if __name__ == "__main__":
    main()
