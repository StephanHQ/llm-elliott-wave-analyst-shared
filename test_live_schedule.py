#!/usr/bin/env python3
"""
test_live_schedule.py — the weekly live run catches up, retries and stops

Plain assertions, no test framework. Nothing is run for real: the clock, the
analysis runs, the import and the network are fakes, and all state goes to a
temporary folder. Monday 21 Dec 2026 is the week used throughout.

Usage:
    python test_live_schedule.py
"""

import contextlib
import fcntl
import importlib.util
import io
import json
import os
import plistlib
import tempfile
import traceback
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GATE = ROOT / "deploy" / "live_schedule.py"
ls = None
if GATE.exists():
    spec = importlib.util.spec_from_file_location("live_schedule", GATE)
    ls = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ls)

FAILURES = []


def check(name, condition, detail=""):
    print(f"  {'✓' if condition else '✗'} {name}" + ("" if condition else f"  {detail}"))
    if not condition:
        FAILURES.append(name)


def section(title, needs_gate=True):
    def wrap(fn):
        print(f"\n{title}")
        try:
            if needs_gate and ls is None:
                raise RuntimeError("deploy/live_schedule.py does not exist")
            fn()
        except Exception as e:  # noqa: BLE001 — report and carry on
            print(f"  ✗ section raised {type(e).__name__}: {e}")
            traceback.print_exc(limit=2)
            FAILURES.append(f"{title}: {type(e).__name__}")
        return fn
    return wrap


class World:
    """A temporary project folder, a settable clock, scripted runs."""

    def __init__(self, exits=None, import_exits=None, network=True, minutes_per_run=50):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.now = datetime(2026, 12, 21, 7, 30)
        self.exits = exits or {}                 # {symbol: [exit codes in turn]}
        self.import_exits = import_exits or [0]
        self.net = network
        self.calls, self.imports, self.lines = [], 0, []
        self.minutes_per_run = minutes_per_run
        self.gate = ls.Gate(root=self.root, clock=lambda: self.now, run_symbol=self.run,
                            run_import=self.do_import, network=lambda: self.net,
                            echo=self.lines.append)

    @staticmethod
    def _next(seq):
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def run(self, sym, log_path):
        self.calls.append((sym, self.now))
        self.now += timedelta(minutes=self.minutes_per_run)
        return self._next(self.exits.get(sym, [0]))

    def do_import(self, log_path):
        self.imports += 1
        return self._next(self.import_exits)

    def at(self, day, hh, mm):
        self.now = datetime(2026, 12, day, hh, mm)
        return self.gate.tick()

    def ran(self):
        return [c[0] for c in self.calls]

    def state(self):
        return json.loads((self.root / "_backtest_history/_accumulate_logs/live_weeks/2026-12-21.json").read_text())

    def saved_run(self, sym, saved, name, profile=None, analyzed_at=None, touched=None):
        """A run output as src/engine/history.py writes it; saved and touched
        are local times (touched = the file's modification time)."""
        d = self.root / "_history" / sym
        d.mkdir(parents=True, exist_ok=True)
        meta = {"run_mode": "delta", "saved_at": saved.astimezone().isoformat()}
        if profile:
            meta["profile"] = profile
        p = d / f"{name}.json"
        p.write_text(json.dumps({"analyzed_at": (analyzed_at or saved).astimezone().isoformat(),
                                 "_meta": meta}))
        t = (touched or saved).timestamp()
        os.utime(p, (t, t))


@section("1. Monday on time: each market once, then the import")
def _on_time():
    w = World()
    w.at(21, 7, 0)
    check("before 07:30 nothing runs and nothing is printed", (w.calls, w.lines) == ([], []),
          (w.calls, w.lines))
    w.at(21, 7, 30)
    check("at 07:30 all three markets run, once each", w.ran() == ["BTCUSD", "SPXUSD", "XAUUSD"],
          w.calls)
    check("...and the import runs once", w.imports == 1, w.imports)
    n = len(w.lines)
    w.at(21, 9, 45)
    check("a later start that day does nothing and prints nothing",
          (len(w.calls), len(w.lines)) == (3, n), (w.calls, w.lines[n:]))


@section("2. Asleep or off at 07:30: the run catches up")
def _catch_up():
    w = World()
    w.at(21, 13, 54)               # first awake at 13:54
    check("a Mac first awake at 13:54 runs all three then",
          w.ran() == ["BTCUSD", "SPXUSD", "XAUUSD"], w.calls)
    w = World()
    w.at(22, 9, 0)                 # Tuesday
    check("on Tuesday the week is over: nothing runs", w.calls == [], w.calls)
    check("...and the missed week is logged once", sum("missed" in l for l in w.lines) == 1, w.lines)
    w.at(22, 9, 15)
    check("...not again a quarter of an hour later", sum("missed" in l for l in w.lines) == 1, w.lines)


@section("3. A failed market is retried after an hour, at most 6 times")
def _retry():
    w = World(exits={"SPXUSD": [1, 0]}, minutes_per_run=1)
    w.at(21, 7, 30)                # SPX fails at about 07:31
    w.at(21, 8, 0)
    check("half an hour later SPX is not retried yet", w.ran().count("SPXUSD") == 1, w.calls)
    w.at(21, 8, 35)
    check("an hour after its failure it is tried again, and succeeds",
          w.ran().count("SPXUSD") == 2 and w.state()["symbols"]["SPXUSD"]["status"] == "done",
          w.state()["symbols"]["SPXUSD"])
    check("...the others are not run again", w.ran().count("BTCUSD") == 1, w.calls)
    check("...and the new run is imported as well", w.imports == 2, w.imports)

    w = World(exits={"XAUUSD": [1]}, minutes_per_run=1)
    for h in range(7, 24):
        w.at(21, h, 45)
    check("a market that keeps failing is tried 6 times, no more",
          w.ran().count("XAUUSD") == 6, [c for c in w.calls if c[0] == "XAUUSD"])
    w.at(22, 0, 15)
    check("...and is logged as missed after the cutoff",
          any("missed" in l and "XAUUSD" in l for l in w.lines), w.lines[-2:])


@section("4. No network: wait, and use no try")
def _network():
    w = World(network=False)
    w.at(21, 7, 30)
    check("with the network down nothing runs", w.calls == [], w.calls)
    st = w.state()
    check("...no try is used, and the wait is recorded",
          all(not s["attempts"] for s in st["symbols"].values())
          and st.get("last_deferred") == "2026-12-21T07:30:00", st)
    w.net = True
    w.at(21, 7, 45)
    check("a quarter of an hour later, with the network up, all three run", len(w.calls) == 3, w.calls)


@section("5. Runs saved outside the gate")
def _outside():
    w = World()
    monday = datetime(2026, 12, 21)
    # BTC: a delta run by hand this Monday at 06:00. Its analysis time is last
    # week's (a delta run carries it over), so _store's last_run_at would say
    # last week; the save time says this week.
    w.saved_run("BTCUSD", monday.replace(hour=6), "btc_by_hand",
                analyzed_at=datetime(2026, 12, 14, 8, 0))
    # SPX: run by hand this Monday, but with the intraday profile.
    w.saved_run("SPXUSD", monday.replace(hour=6, minute=30), "spx_intraday", profile="intraday")
    # XAU: last week's run, in a file touched this week.
    w.saved_run("XAUUSD", datetime(2026, 12, 14, 8, 0), "xau_old", touched=monday.replace(hour=5))
    w.at(21, 9, 0)
    check("a swing run saved this week is not run again (even with an old analysis time)",
          "BTCUSD" not in w.ran(), w.calls)
    check("...and the log says so once",
          sum("BTCUSD" in l and "already saved" in l for l in w.lines) == 1, w.lines)
    check("an intraday run this week does not count: the swing run still runs",
          "SPXUSD" in w.ran(), w.calls)
    check("last week's run does not count, even in a file touched this week",
          "XAUUSD" in w.ran(), w.calls)


@section("6. Interrupted runs, failed imports, the lock, the cutoff, --now")
def _edges():
    w = World()
    state_dir = w.root / "_backtest_history/_accumulate_logs/live_weeks"
    state_dir.mkdir(parents=True)
    st = w.gate.load(datetime(2026, 12, 21))
    st["symbols"]["BTCUSD"]["attempts"] = [{"started": "2026-12-21T07:30:00", "ended": None, "exit": None}]
    (state_dir / "2026-12-21.json").write_text(json.dumps(st))
    w.at(21, 8, 0)
    check("a try that died with the Mac (no end recorded) counts as a try; retried after an hour",
          w.ran() == ["SPXUSD", "XAUUSD"]
          and w.state()["symbols"]["BTCUSD"]["attempts"][0]["exit"] == "interrupted", w.calls)
    w.at(21, 8, 31)
    check("...and an hour later it runs", w.ran()[-1] == "BTCUSD", w.calls)

    w = World(exits={"SPXUSD": [1, 0]}, import_exits=[1, 0], minutes_per_run=1)
    w.at(21, 7, 30)
    check("a failed import is logged and stops nothing",
          any("import failed" in l for l in w.lines) and w.ran() == ["BTCUSD", "SPXUSD", "XAUUSD"],
          w.lines)
    w.at(21, 8, 35)
    check("...the next round with a success imports again", w.imports == 2
          and w.state()["last_import"]["exit"] == 0, (w.imports, w.state().get("last_import")))

    w = World()
    state_dir = w.root / "_backtest_history/_accumulate_logs/live_weeks"
    state_dir.mkdir(parents=True)
    with open(state_dir / ".lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        w.now = datetime(2026, 12, 21, 7, 30)
        result = ls.run_locked(w.gate)
    check("while another gate holds the lock, a second one runs nothing",
          (result, w.calls) == ("another gate is running", []), (result, w.calls))

    w = World(minutes_per_run=40)
    w.at(21, 23, 0)                # BTC 23:00-23:40, SPX 23:40-00:20, XAU would start after 23:59
    check("the cutoff passing during the runs stops the next market from starting",
          w.ran() == ["BTCUSD", "SPXUSD"], w.calls)

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            ls.main(["--now", "2026-12-21T09:00"])
            refused = False
        except SystemExit as e:
            refused = e.code == 2
    check("--now without --dry-run is refused (a real run uses the real clock)",
          refused and "--now works only" in err.getvalue(), err.getvalue()[-200:])


@section("7. The launchd template starts the gate often, not once", needs_gate=False)
def _plist():
    p = plistlib.loads((ROOT / "deploy" / "com.llmstockanalyst.live.plist").read_bytes())
    check("it starts at login (RunAtLoad)", p.get("RunAtLoad") is True, p.get("RunAtLoad"))
    check("...and every 15 minutes (StartInterval 900)", p.get("StartInterval") == 900, p.get("StartInterval"))
    check("...and still at Monday 07:30", p.get("StartCalendarInterval") ==
          {"Weekday": 1, "Hour": 7, "Minute": 30}, p.get("StartCalendarInterval"))
    sh = (ROOT / "deploy" / "live_runs.sh").read_text()
    check("live_runs.sh hands over to the gate", "exec" in sh and "live_schedule.py" in sh, sh[-300:])


print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
