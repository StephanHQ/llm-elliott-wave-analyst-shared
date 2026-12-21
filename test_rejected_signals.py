#!/usr/bin/env python3
"""
test_rejected_signals.py — rejected signals are recorded and scored as shadow trades

Plain assertions, no test framework, no network, no model calls.

Before this change a signal the checks rejected became NO_TRADE and vanished:
src/engine/history.py wrote only NEW and UPDATE rows to trades.jsonl, so what
the checks remove could not be measured. Now:
  - the runs record a rejected trade too, marked issued false, with the check
    it failed and why (live runs and past-data runs alike);
  - the scorer checks every issued row again on its own prices, with the same
    final_check the runs use, never with the reward to risk stored in the row;
  - the totals come three ways: all issued signals, the issued ones that pass
    today's checks, and the ones that fail them (shadow trades, never counted
    as issued).

Usage:
    python test_rejected_signals.py
"""

import contextlib
import copy
import io
import json
import tempfile
import traceback
from pathlib import Path
from unittest import mock

import pandas as pd

import src.backtest as bt
from src.engine import validation

FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}  {detail}")
        FAILURES.append(name)


def section(title):
    """Run one section; an exception fails it instead of stopping the file."""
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


def quiet(fn, *args, **kw):
    """Call fn with its printing captured; returns (result, printed text)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        res = fn(*args, **kw)
    return res, buf.getvalue()


# ── Building blocks ──────────────────────────────────────────────

def model_signal(targets, signal_type="NEW", sid="sig"):
    """A signal as a run's model gives it: LONG, zone 100-110, stop 95.
    Zone middle 105, risk 10: targets averaging 135 give exactly 3.0."""
    return {"signal_id": sid, "signal_type": signal_type, "trade_horizon": "swing",
            "direction": "LONG", "entry_zone": [100.0, 110.0], "stop_loss": 95.0,
            "targets": targets, "validity": "14d",
            "entry_trigger": {"type": "confirmation", "description": "test",
                              "entry_model": "model_1_poi_mss_fvg",
                              "entry_zone_reference": "test demand zone",
                              "confirmation_levels": {}}}


def run_checks(signals, price=105.0):
    """post_process_signals on a run output holding these signals."""
    output = {"run_id": "TEST-20260131T1030", "analyzed_at": "2026-01-31T10:30:00+00:00",
              "current_price": price, "scenarios": [], "structural_levels": {},
              "signals": copy.deepcopy(signals)}
    quiet(validation.post_process_signals, output, current_price=price)
    return output


def row(sid, targets, time="2026-01-31T10:30:00+00:00", **kw):
    """A trades.jsonl row of market TEST: LONG, zone 100-110, stop 95."""
    r = {"market": "TEST", "timestamp": time, "issued_at": time,
         "run_id": f"TEST-{sid}", "signal_id": sid, "signal_type": "NEW",
         "trade_horizon": "swing", "direction": "LONG",
         "entry_zone": [100.0, 110.0], "stop_loss": 95.0, "targets": targets,
         "validity": "14d", "entry_model": "ew_count_fib_retrace", "price_at_signal": 116.0}
    r.update(kw)
    return r


def rejected(sid, targets, time="2026-01-31T10:30:00+00:00", check="entry_zone"):
    """A row the checks rejected when its run made it."""
    return row(sid, targets, time, signal_type="NO_TRADE", issued=False,
               proposed_signal_type="NEW", rejected_by=check,
               rejection_reasons=[f"rejected by the {check} check when the run made it"])


def t(s):
    return pd.Timestamp(s, tz="UTC")


def price_path():
    """Hourly bars of TEST: at 116 until 31 Jan 13:00, which dips to 104 (every
    LONG limit at the zone middle 105 fills), 14:00 rallies to 151 (every
    target), then 150 until 1 Feb 00:00, which falls to 99 (any runner's
    trailing stop)."""
    idx = pd.date_range(t("2026-01-01 00:00"), t("2026-02-05 00:00"), freq="1h")
    df = pd.DataFrame([(116.0, 116.5, 115.5, 116.0)] * len(idx), index=idx,
                      columns=["Open", "High", "Low", "Close"])
    df.loc[idx > t("2026-01-31 14:00"), ["Open", "High", "Low", "Close"]] = [150.0, 150.5, 149.5, 150.0]
    df.loc[t("2026-01-31 13:00")] = [116.0, 116.0, 104.0, 106.0]
    df.loc[t("2026-01-31 14:00")] = [106.0, 151.0, 106.0, 150.0]
    df.loc[t("2026-02-01 00:00")] = [150.0, 150.0, 99.0, 100.0]
    df.loc[idx > t("2026-02-01 00:00"), ["Open", "High", "Low", "Close"]] = [100.0, 100.5, 99.5, 100.0]
    df["Volume"] = 1000.0
    df.index.name = "timestamp_utc"
    return df


AS_OF = t("2026-02-05 00:00")


# ═══════════════════════════════════════════════════════════════
@section("1. One final check, shared by the runs and the scorer")
def _final_check():
    final_check = getattr(validation, "final_check", None)
    check("src/engine/validation.py has final_check", callable(final_check))
    # Stop inside the zone AND a low reward to risk: the geometry is named first.
    geo = {"direction": "LONG", "entry_zone": [100.0, 110.0], "stop_loss": 105.0,
           "targets": [112.0]}
    name, reasons = final_check(geo)
    check("geometry is checked first: a stop inside the zone fails trade_geometry",
          name == "trade_geometry" and any("not below the entry zone" in r for r in reasons),
          (name, reasons))
    name, reasons = final_check(model_signal([120.0, 140.0]))
    check("average target 130 from the zone middle 105 over risk 10 = 2.5 fails reward_to_risk",
          name == "reward_to_risk" and "reward to risk 2.5" in reasons[0]
          and "below the minimum 3.0" in reasons[0], (name, reasons))
    check("exactly 3.0 passes: (None, [])", final_check(model_signal([135.0])) == (None, []))

    out = run_checks([model_signal([120.0, 140.0], sid="low"),
                      model_signal([120.0, 140.0], signal_type="UPDATE", sid="upd")])
    low, upd = out["signals"]
    check("a run rejects it on the same check, with the same reason",
          low.get("signal_type") == "NO_TRADE" and low.get("rejected_by") == "reward_to_risk"
          and low.get("rejection_reasons") == final_check(model_signal([120.0, 140.0]))[1],
          (low.get("signal_type"), low.get("rejected_by"), low.get("rejection_reasons")))
    check("...and keeps the type the model gave it: NEW",
          low.get("proposed_signal_type") == "NEW", low.get("proposed_signal_type"))
    check("...an UPDATE stays an UPDATE in proposed_signal_type",
          upd.get("proposed_signal_type") == "UPDATE", upd.get("proposed_signal_type"))


# ═══════════════════════════════════════════════════════════════
@section("2. A live run records its rejected trades in trades.jsonl, never issued")
def _save_history():
    import src.engine.history as hist
    out = run_checks([model_signal([135.0], sid="pass"),
                      model_signal([120.0, 140.0], sid="low"),
                      model_signal([], sid="bare"),            # no targets: incomplete_prices
                      {"signal_id": "flat", "signal_type": "NO_TRADE", "trade_horizon": "intraday",
                       "notes": "no setup"},
                      dict(model_signal([135.0], sid="gone"), signal_type="INVALIDATED")])
    with tempfile.TemporaryDirectory() as d, mock.patch.object(hist, "HISTORY_DIR", Path(d)):
        quiet(hist.save_history, "TEST", out, 0.0, "full")
        rows = [json.loads(x) for x in (Path(d) / "TEST" / "trades.jsonl").read_text().splitlines()]
        by_id = {r["signal_id"]: r for r in rows}
        check("three rows: the issued trade and the two rejected ones; the model's own "
              "NO_TRADE and the INVALIDATED signal hold no trade",
              sorted(by_id) == ["bare", "low", "pass"], sorted(by_id))
        check("the one without targets is recorded as rejected for incomplete prices",
              by_id.get("bare", {}).get("issued") is False
              and by_id.get("bare", {}).get("rejected_by") == "incomplete_prices", by_id.get("bare"))
        p, low = by_id.get("pass", {}), by_id.get("low", {})
        check("the issued trade: signal_type NEW, issued true, no rejection",
              p.get("signal_type") == "NEW" and p.get("issued") is True
              and "rejected_by" not in p, p)
        check("the rejected one: signal_type NO_TRADE, issued false, proposed NEW",
              low.get("signal_type") == "NO_TRADE" and low.get("issued") is False
              and low.get("proposed_signal_type") == "NEW", low)
        check("...with the check it failed and why",
              low.get("rejected_by") == "reward_to_risk"
              and "reward to risk 2.5" in (low.get("rejection_reasons") or [""])[0],
              (low.get("rejected_by"), low.get("rejection_reasons")))
        check("...and the prices it would have traded",
              low.get("entry_zone") == [100.0, 110.0] and low.get("stop_loss") == 95.0
              and low.get("targets") == [120.0, 140.0], low)
        _, shown = quiet(hist.print_trade_history, "TEST")
        check("the history printout shows all three, the two rejected ones marked REJECT, "
              "the one without prices too",
              sum("REJECT" in x for x in shown.splitlines()) == 2
              and sum(" NEW " in x for x in shown.splitlines()) == 1, shown[-600:])


# ═══════════════════════════════════════════════════════════════
@section("3. A past-data run records them the same way")
def _save_backtest_run():
    import historical_analysis as ha
    out = run_checks([model_signal([135.0], sid="pass"), model_signal([120.0, 140.0], sid="low")])
    with tempfile.TemporaryDirectory() as d, \
            mock.patch.object(ha, "BACKTEST_STORE", Path(d) / "_backtest_store"), \
            mock.patch.object(ha, "BACKTEST_HISTORY", Path(d) / "_backtest_history"):
        quiet(ha.save_backtest_run, "TEST", "2026-01-31", out, 0.0)
        path = Path(d) / "_backtest_history" / "TEST" / "trades.jsonl"
        rows = {r["signal_id"]: r for r in map(json.loads, path.read_text().splitlines())}
        check("both rows are written", sorted(rows) == ["low", "pass"], sorted(rows))
        check("the issued one says issued true",
              rows.get("pass", {}).get("issued") is True, rows.get("pass"))
        check("the rejected one says issued false, with its check",
              rows.get("low", {}).get("issued") is False
              and rows.get("low", {}).get("rejected_by") == "reward_to_risk", rows.get("low"))


# ═══════════════════════════════════════════════════════════════
@section("4. The scorer checks every issued row again, on its own prices")
def _checks_of():
    good = row("good", [135.0], risk_reward_blended=1.0)       # stored value wrong: 3.0 real
    low = row("low", [120.0, 140.0], risk_reward_blended=5.0)  # stored value wrong: 2.5 real
    geo = row("geo", [135.0], stop_loss=105.0)
    c = bt.checks_of(good)
    check("a row from before the checks (no issued mark) counts as issued", c["issued"] is True, c)
    check("its reward to risk is measured from its prices (3.0), not the stored 1.0: passes",
          c["passes_checks"] is True and c["rr_zone_middle"] == 3.0 and c["failed_check"] is None, c)
    check("...checked again, and the result says so",
          c["check_source"] == "checked again on the row's prices", c["check_source"])
    c = bt.checks_of(low)
    check("the stored 5.0 does not save a row whose prices give 2.5: fails reward_to_risk",
          c["passes_checks"] is False and c["failed_check"] == "reward_to_risk"
          and c["rr_zone_middle"] == 2.5, c)
    c = bt.checks_of(geo)
    check("a stop inside the zone fails trade_geometry",
          c["passes_checks"] is False and c["failed_check"] == "trade_geometry", c)
    rej = rejected("rej", [135.0])
    c = bt.checks_of(rej)
    check("a row rejected when made is not issued, and fails on the check recorded then "
          "(entry_zone, which the row's prices alone cannot repeat)",
          c["issued"] is False and c["passes_checks"] is False and c["failed_check"] == "entry_zone"
          and c["check_source"] == "recorded when the run made it"
          and c["check_reasons"] == rej["rejection_reasons"], c)
    inv = row("inv", [135.0], confirmation_levels={"wave_invalidation_price": 101.0})
    c = bt.checks_of(inv)
    check("the row's own confirmation levels are read: a zone reaching below its "
          "invalidation 101 fails wave_invalidation",
          c["passes_checks"] is False and c["failed_check"] == "wave_invalidation", c)
    no_mark = dict(row("nm", [135.0]), rejected_by="reward_to_risk")
    check("rejected_by alone (no issued mark) also means never issued",
          bt.is_issued(no_mark) is False and bt.is_issued(row("x", [135.0])) is True)


# ═══════════════════════════════════════════════════════════════
@section("5. Shadow trades are scored, never counted as issued")
def _summary():
    rows = [
        row("A", [135.0]),                                         # issued, passes
        row("B", [120.0, 140.0], issued=True),                     # issued, fails R:R
        rejected("C", [125.0, 145.0]),                             # never issued
        rejected("D", [135.0], time="2026-01-31T11:30:00+00:00"),  # = A, 1 h later
        row("E", [125.0, 145.0], time="2026-01-31T11:30:00+00:00", issued=True),  # = C
    ]
    res = bt.score_signals(rows, {"TEST": price_path()}, as_of_utc=AS_OF)
    by = {r["signal_id"]: r for r in res}
    check("A, B, C and E are played to a close",
          all(by[k]["status"] == "filled" for k in "ABCE"),
          {k: by[k]["status"] for k in "ABCE"})
    check("D, rejected an hour after the issued A with the same levels, is a repeat of A",
          by["D"]["status"] == "repeat" and by["D"]["duplicate_of"] == by["A"]["ref"],
          (by["D"]["status"], by["D"]["duplicate_of"]))
    check("E, issued an hour after the rejected C with the same levels, is NOT a repeat: "
          "no trader saw C", by["E"]["status"] == "filled", by["E"]["status"])

    s = bt.summarize(res)
    acc = s["accounting"]
    check("accounting: 5 rows, 3 issued, 2 never issued; statuses of the issued rows",
          acc.get("rows") == 5 and acc.get("issued") == 3 and acc.get("not_issued") == 2
          and acc.get("filled") == 3 and "repeat" not in acc, acc)
    net = lambda *ks: round(sum(by[k]["r_net"] for k in ks), 2)
    check("all issued signals: A, B and E (3 trades), C's R is not in it",
          s["total"]["trades"] == 3 and s["total"]["net"]["total_r"] == net("A", "B", "E"),
          (s["total"]["trades"], s["total"].get("net", {}).get("total_r"), net("A", "B", "E")))
    check("...per market too", s.get("TEST", {}).get("trades") == 3, s.get("TEST"))
    p = s.get("pass_checks", {})
    check("pass today's checks: A and E",
          p.get("accounting", {}).get("rows") == 2 and p.get("total", {}).get("trades") == 2
          and p["total"]["net"]["total_r"] == net("A", "E"), p)
    f = s.get("fail_checks", {})
    check("fail them (shadow trades): B and C scored, D a repeat",
          f.get("accounting", {}).get("rows") == 3 and f.get("total", {}).get("trades") == 2
          and f["total"]["net"]["total_r"] == net("B", "C"), f)
    check("...with the checks they failed, and how many were never issued",
          f.get("accounting", {}).get("by_check") == {"reward_to_risk": 1, "entry_zone": 2}
          and f.get("accounting", {}).get("not_issued") == 2, f.get("accounting"))
    check("every result carries its checks",
          all(k in by["B"] for k in ("issued", "passes_checks", "failed_check", "check_reasons",
                                      "check_source", "rr_zone_middle", "rr_best")), sorted(by["B"]))

    import backtest_signals as cli
    cells = {k: cli._checks_cell(by[k]) for k in "ABCE"}
    check("the Checks column: pass, fail R:R 2.50, rejected entry_zone, pass",
          cells == {"A": "pass", "B": "fail R:R 2.50", "C": "rejected entry_zone", "E": "pass"},
          cells)
    _, shown = quiet(cli._print_summary, res, s)
    for words in ("5 row(s): 3 issued as trades", "2 rejected by the checks when made, never issued",
                  "Today's checks: 2 issued row(s) pass, 3 row(s) fail",
                  "ISSUED SIGNALS THAT PASS TODAY'S CHECKS",
                  "SIGNALS THAT FAIL THE CHECKS: shadow trades",
                  "Failed check: R:R 1, entry_zone 2; 2 of them rejected when made, never issued"):
        check(f"the printout says: {words}", words in shown, shown[-600:])


# ═══════════════════════════════════════════════════════════════
@section("6. End to end: a run's rejected signal reaches the scorer as a shadow trade")
def _end_to_end():
    import src.engine.history as hist
    out = run_checks([model_signal([135.0], sid="pass"), model_signal([120.0, 140.0], sid="low")])
    with tempfile.TemporaryDirectory() as d, mock.patch.object(hist, "HISTORY_DIR", Path(d)):
        quiet(hist.save_history, "TEST", out, 0.0, "full")
        sigs = bt.load_signals(Path(d), "TEST")
    check("both rows load", sorted(s["signal_id"] for s in sigs) == ["low", "pass"],
          [s["signal_id"] for s in sigs])
    for s in sigs:      # the run saved them now; play them on the January price path
        s["issued_at"] = s["timestamp"] = "2026-01-31T10:30:00+00:00"
    res = {r["signal_id"]: r for r in bt.score_signals(sigs, {"TEST": price_path()}, as_of_utc=AS_OF)}
    check("the issued one is issued and passes", res["pass"]["issued"] and res["pass"]["passes_checks"],
          res["pass"])
    check("the rejected one is scored as a trade that was never issued, on the check its run recorded",
          res["low"]["status"] == "filled" and res["low"]["issued"] is False
          and res["low"]["failed_check"] == "reward_to_risk"
          and res["low"]["check_source"] == "recorded when the run made it", res["low"])
    s = bt.summarize(list(res.values()))
    check("the totals count the issued trade only; the rejected one is a shadow trade",
          s["total"]["trades"] == 1 and s["fail_checks"]["total"]["trades"] == 1,
          (s["total"], s.get("fail_checks", {}).get("total")))


# ═══════════════════════════════════════════════════════════════
@section("7. The stop-placement study uses the issued trades only")
def _stop_placement():
    import test_stop_placement as tsp
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "TEST").mkdir()
        (Path(d) / "TEST" / "trades.jsonl").write_text(
            json.dumps(row("A", [135.0])) + "\n" + json.dumps(rejected("C", [125.0, 145.0])) + "\n")
        got = [s["signal_id"] for s in tsp.issued_signals("TEST", Path(d))]
    check("a rejected row never reaches it", got == ["A"], got)


print(f"\n{'═' * 60}")
if FAILURES:
    print(f"  {len(FAILURES)} check(s) FAILED")
    for f in FAILURES:
        print(f"   - {f}")
    raise SystemExit(1)
print("  All checks passed")
