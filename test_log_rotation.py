#!/usr/bin/env python3
"""
test_log_rotation.py — maintenance never deletes or truncates the record

Plain assertions, no test framework, no network. Everything happens in a
temporary folder: STORE_DIR and HISTORY_DIR are replaced for the test.

The production loop (main.py start, scheduler.py) runs src/log_rotation.py's
run_maintenance every 6 hours. Until 18 Dec 2026 it deleted every run output
in _history/<SYMBOL>/ older than 90 days, and rotated a market's trades.jsonl
away (truncated, the old rows compressed, the oldest copy deleted) once it
passed 10 MB. Those files are the record: the scorer reads every signal from
trades.jsonl and the issue time of older rows from the run outputs, and each
run output holds the run's own results. Only the operational logs in the
store (_cost_log.jsonl, _confirm_log.jsonl) may still be rotated.

Usage:
    python test_log_rotation.py
"""

import io
import os
import tempfile
import time
import traceback
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import src.log_rotation as rot

FAILURES = []


def check(name, condition, detail=""):
    print(f"  {'✓' if condition else '✗'} {name}" + ("" if condition else f"  {detail}"))
    if not condition:
        FAILURES.append(name)


def section(title):
    def wrap(fn):
        print(f"\n{title}")
        try:
            fn()
        except Exception as e:  # noqa: BLE001 — report and carry on
            print(f"  ✗ section raised {type(e).__name__}: {e}")
            traceback.print_exc(limit=2)
            FAILURES.append(f"{title}: {type(e).__name__}")
        return fn
    return wrap


def _old(path: Path, days: int = 200):
    """Set a file's modification time `days` ago."""
    t = time.time() - days * 86400
    os.utime(path, (t, t))


def _big(path: Path, mb: float) -> int:
    """Write about `mb` megabytes of JSON lines; return the number of lines."""
    line = '{"signal_id": "X", "direction": "LONG", "entry_zone": [1, 2], "pad": "' + "x" * 200 + '"}\n'
    n = int(mb * 1024 * 1024 / len(line)) + 1
    path.write_text(line * n)
    return n


@section("1. run_maintenance keeps the record and still rotates the operational logs")
def _():
    with tempfile.TemporaryDirectory() as d:
        store, history = Path(d) / "_store", Path(d) / "_history"
        btc = history / "BTCUSD"
        btc.mkdir(parents=True)
        store.mkdir()

        run_output = btc / "2026-05-01T07-30-00.000000_00-00.json"
        run_output.write_text('{"run_id": "BTCUSD-20260501T0730", "_meta": {"saved_at": "2026-05-01T07:30:00+00:00"}}')
        _old(run_output)
        cascade = btc / "BTCUSD-20260501T0730_cascade.json"
        cascade.write_text('{"run_id": "BTCUSD-20260501T0730", "steps": []}')
        _old(cascade)
        trades = btc / "trades.jsonl"
        rows = _big(trades, 11)                      # past the old 10 MB rotation size
        size_before = trades.stat().st_size
        cost_log = store / "_cost_log.jsonl"
        _big(cost_log, 6)                            # past the 5 MB size of the store logs

        # HISTORY_DIR: the code before 18 Dec read it; create=True patches it either way.
        with patch.object(rot, "STORE_DIR", store), \
                patch.object(rot, "HISTORY_DIR", history, create=True), \
                patch("src.config.HISTORY_DIR", history), redirect_stdout(io.StringIO()):
            rot.run_maintenance()

        check("a run output older than 90 days is kept", run_output.exists())
        check("an archived cascade file older than 90 days is kept", cascade.exists())
        check("a market's trades.jsonl over 10 MB keeps every row",
              trades.exists() and trades.stat().st_size == size_before
              and len(trades.read_text().splitlines()) == rows,
              f"size {trades.stat().st_size if trades.exists() else None} of {size_before}")
        check("no compressed copy of trades.jsonl is made", not (btc / "trades.1.gz").exists(),
              sorted(p.name for p in btc.iterdir()))
        check("control: the store's cost log over 5 MB is still rotated",
              (store / "_cost_log.1.gz").exists() and cost_log.stat().st_size == 0,
              sorted(p.name for p in store.iterdir()))


if __name__ == "__main__":
    print(f"\n{'═' * 60}")
    if FAILURES:
        print(f"  ✗ {len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        raise SystemExit(1)
    print("  ✓ all checks passed")
