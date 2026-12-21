#!/usr/bin/env python3
"""
deploy/live_schedule.py — the weekly live run, with catch-up and retries
════════════════════════════════════════════════════════════════════════
launchd used to start deploy/live_runs.sh once, Monday 07:30. From 7 Sep to
14 Dec 2026 that lost 7 of 15 Mondays:
  - 4 runs started late, when the Mac woke from sleep, and failed within
    seconds: the first price download returned nothing (most likely the
    network was not up yet) and nothing tried again (26 Oct, 2 Nov, 9 Nov,
    23 Nov). src/data.py now retries downloads as well;
  - 3 Mondays never started, because the Mac was asleep or off at 07:30 and
    launchd has no catch-up after a power-off (5 Oct, 7 Dec, 14 Dec).

So launchd now starts this gate often (every 15 minutes, and at login), and
the gate decides:
  - before Monday 07:30 (local time) it does nothing;
  - from then until Monday 23:59 it runs each market once, retrying a failed
    one at most once an hour and at most 6 times;
  - a market also counts as done when a live run of it was saved this week
    outside the gate, for example one started by hand: a run output in
    _history/<SYM>/ whose _meta.saved_at is this Monday or later (and whose
    profile is swing, where the file records one);
  - without a network it waits up to 2 minutes, then defers the markets
    without using up a try;
  - after a round with a successful market it runs import_live_runs.py once;
    the import skips runs it already has, so a failed import is caught up by
    the next one;
  - after the cutoff, a market still not done is logged once as missed.
It prints nothing when there is nothing to do. State per week:
_backtest_history/_accumulate_logs/live_weeks/<Monday>.json.

Usage:
    python deploy/live_schedule.py              # what launchd runs
    python deploy/live_schedule.py --status     # this week's state
    python deploy/live_schedule.py --dry-run    # what it would do now
    python deploy/live_schedule.py --dry-run --now 2026-12-21T09:10   # as if at that local time
"""

import argparse
import fcntl
import json
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
SYMBOLS = ("BTCUSD", "SPXUSD", "XAUUSD")
PROFILE = "swing"
SLOT = (7, 30)                      # Monday 07:30, local time
CUTOFF = (23, 59)                   # catch-up ends Monday 23:59, local time
RETRY_AFTER = timedelta(minutes=60)
MAX_ATTEMPTS = 6
HOSTS = ("query2.finance.yahoo.com", "api.anthropic.com")
NETWORK_WAIT_S = 120


def monday_of(now: datetime) -> datetime:
    return (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def network_ok(hosts=HOSTS, wait_s: float = NETWORK_WAIT_S) -> bool:
    """True once every host resolves; tries for up to wait_s seconds."""
    deadline = time.monotonic() + wait_s
    while True:
        if all(_resolves(h) for h in hosts):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(10)


def _resolves(host: str, timeout: float = 5.0) -> bool:
    ok: list = []

    def probe():
        try:
            socket.getaddrinfo(host, 443)
            ok.append(True)
        except OSError:
            pass

    t = threading.Thread(target=probe, daemon=True)
    t.start()
    t.join(timeout)
    return bool(ok)


def _close_interrupted(attempts: list):
    """A try with no end died with its gate (the Mac shut down, the user
    logged out). It counts as a try. Only called under the lock, so no gate
    is still running it."""
    for a in attempts:
        if a.get("ended") is None:
            a["ended"], a["exit"] = a["started"], "interrupted"


def _due(attempts: list, now: datetime) -> bool:
    """Never tried, or tried fewer than MAX_ATTEMPTS times with the last try
    ended at least RETRY_AFTER ago."""
    if len(attempts) >= MAX_ATTEMPTS:
        return False
    return not attempts or now - datetime.fromisoformat(attempts[-1]["ended"]) >= RETRY_AFTER


class Gate:
    """One decision about this week's live run. clock() gives local time;
    run_symbol(sym, log_path) and run_import(log_path) return exit codes;
    network() says whether the network is up. Tests replace all four."""

    def __init__(self, root: Path = PROJECT_DIR, clock=datetime.now, run_symbol=None,
                 run_import=None, network=network_ok, symbols=SYMBOLS, echo=print):
        self.root = Path(root)
        self.clock = clock
        self.run_symbol = run_symbol or self._run_symbol
        self.run_import = run_import or self._run_import
        self.network = network
        self.symbols = symbols
        self.echo = echo
        self.log_dir = self.root / "_backtest_history" / "_accumulate_logs"
        self.state_dir = self.log_dir / "live_weeks"
        self._saved = None

    # ── state ──
    def _state_path(self, monday: datetime) -> Path:
        return self.state_dir / f"{monday:%Y-%m-%d}.json"

    def load(self, monday: datetime) -> dict:
        p = self._state_path(monday)
        state = json.loads(p.read_text()) if p.exists() else {
            "week": f"{monday:%Y-%m-%d}", "missed_logged": False, "symbols": {}}
        for s in self.symbols:
            state["symbols"].setdefault(s, {"status": "pending", "attempts": []})
        self._saved = json.dumps(state, sort_keys=True)
        return state

    def save(self, state: dict, monday: datetime):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        p = self._state_path(monday)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2))
        tmp.replace(p)
        self._saved = json.dumps(state, sort_keys=True)

    def _save_if_changed(self, state: dict, monday: datetime):
        if json.dumps(state, sort_keys=True) != self._saved:
            self.save(state, monday)

    def log(self, msg: str):
        now = self.clock()
        line = f"[{_iso(now)}] {msg}"
        self.echo(line)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_dir / f"{now:%Y-%m-%d}-live.log", "a") as f:
            f.write(line + "\n")

    def saved_this_week(self, sym: str, monday: datetime) -> str | None:
        """When a live run of sym was last saved this week, by this gate or
        not. A run output's _meta.saved_at is the Mac's clock when the run
        finished; its analyzed_at (and so _store's last_run_at) can be older
        on a delta run. A file whose profile is not swing does not count."""
        start = monday.timestamp()
        latest = None
        for p in (self.root / "_history" / sym).glob("*.json"):
            if p.name.endswith("_cascade.json"):
                continue
            try:
                if p.stat().st_mtime < start - 86400:     # older files: not even read
                    continue
                meta = json.loads(p.read_text()).get("_meta") or {}
                when = datetime.fromisoformat(meta["saved_at"]).astimezone().replace(tzinfo=None)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            if when >= monday and meta.get("profile", PROFILE) == PROFILE \
                    and (latest is None or when > latest):
                latest = when
        return _iso(latest) if latest else None

    # ── the decision ──
    def tick(self, dry_run: bool = False) -> str:
        now = self.clock()
        monday = monday_of(now)
        slot = monday.replace(hour=SLOT[0], minute=SLOT[1])
        cutoff = monday.replace(hour=CUTOFF[0], minute=CUTOFF[1])
        if now < slot:
            return "before the slot"
        state = self.load(monday)
        if now > cutoff and state["missed_logged"]:
            return "after the cutoff"

        for sym in self.symbols:
            st = state["symbols"][sym]
            _close_interrupted(st["attempts"])
            if st["status"] != "done":
                saved = self.saved_this_week(sym, monday)
                if saved:
                    st["status"], st["note"] = "done", f"a live run was saved this week ({saved})"
                    if not dry_run:
                        self.log(f"✓ {sym}: a live run was already saved this week ({saved}); "
                                 f"not run again")
        pending = [s for s in self.symbols if state["symbols"][s]["status"] != "done"]

        if now > cutoff:
            if not dry_run:
                if pending:
                    self.log(f"✗ missed this week: {', '.join(pending)} (no successful run by "
                             f"{CUTOFF[0]:02d}:{CUTOFF[1]:02d} on Monday)")
                    state["missed_logged"] = True
                self._save_if_changed(state, monday)
            return "missed" if pending else "after the cutoff"

        to_run = [s for s in pending if _due(state["symbols"][s]["attempts"], now)]
        if not to_run:
            if not dry_run:
                self._save_if_changed(state, monday)
            return "nothing to do"
        if dry_run:
            self.echo(f"would run: {', '.join(to_run)}")
            return "dry run"
        if not self.network():
            self.log(f"… network not up; deferring {', '.join(to_run)} (no try used)")
            state["last_deferred"] = _iso(now)
            self.save(state, monday)
            return "deferred"

        log_path = self.log_dir / f"{now:%Y-%m-%d}-live.log"
        succeeded = 0
        for sym in to_run:
            if self.clock() > cutoff:
                self.log(f"cutoff passed; {sym} not started")
                break
            st = state["symbols"][sym]
            attempt = {"started": _iso(self.clock()), "ended": None, "exit": None}
            st["attempts"].append(attempt)
            self.save(state, monday)
            self.log(f"→ {sym} (try {len(st['attempts'])} of {MAX_ATTEMPTS})")
            code = self.run_symbol(sym, log_path)
            attempt["ended"], attempt["exit"] = _iso(self.clock()), code
            if code == 0:
                st["status"] = "done"
                succeeded += 1
                self.log(f"  ✓ {sym} analysed")
            else:
                st["status"] = "failed"
                left = MAX_ATTEMPTS - len(st["attempts"])
                self.log(f"  ✗ {sym} failed (exit {code}); " + (
                    f"next try in {int(RETRY_AFTER.total_seconds() // 60)} min at the earliest "
                    f"({left} left this week)" if left else "no tries left this week"))
            self.save(state, monday)

        if succeeded:
            code = self.run_import(log_path)
            state["last_import"] = {"at": _iso(self.clock()), "exit": code}
            self.log("  ✓ live runs imported" if code == 0 else
                     f"  ⚠ live-run import failed (exit {code}); the next import catches up")
            self.save(state, monday)
        return "ran"

    # ── the real runners ──
    def _python(self) -> str:
        return str(self.root / ".venv" / "bin" / "python")

    def _run_symbol(self, sym: str, log_path: Path) -> int:
        with open(log_path, "a") as out:
            return subprocess.run(
                ["/usr/bin/caffeinate", "-i", "-s", self._python(), "main.py", "run", sym,
                 "--profile", PROFILE], cwd=self.root, stdout=out, stderr=subprocess.STDOUT).returncode

    def _run_import(self, log_path: Path) -> int:
        with open(log_path, "a") as out:
            return subprocess.run([self._python(), "import_live_runs.py"], cwd=self.root,
                                  stdout=out, stderr=subprocess.STDOUT).returncode


def run_locked(gate: Gate, dry_run: bool = False) -> str:
    """gate.tick() under an exclusive lock: a gate started by hand may meet
    one started by launchd while it is still running a market (a run takes
    about an hour). The second one leaves at once; the first decides."""
    gate.state_dir.mkdir(parents=True, exist_ok=True)
    with open(gate.state_dir / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "another gate is running"
        return gate.tick(dry_run=dry_run)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", action="store_true", help="show this week's state and exit")
    ap.add_argument("--dry-run", action="store_true", help="say what would run now; change nothing")
    ap.add_argument("--now", default=None,
                    help="with --dry-run or --status: act as if it were this local time (ISO)")
    args = ap.parse_args(argv)
    if args.now and not (args.dry_run or args.status):
        ap.error("--now works only with --dry-run or --status; a real run uses the real clock")
    clock = (lambda: datetime.fromisoformat(args.now)) if args.now else datetime.now
    gate = Gate(clock=clock)
    if args.status:
        print(json.dumps(gate.load(monday_of(clock())), indent=2))
        return 0
    result = run_locked(gate, dry_run=args.dry_run)
    if args.dry_run:
        print(f"gate: {result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
