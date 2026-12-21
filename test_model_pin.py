#!/usr/bin/env python3
"""
test_model_pin.py — the model and effort are pinned, priced right and recorded

Plain assertions, no test framework, no model call: the CLI is replaced by a
fake that returns a canned answer, and every file goes to a temporary folder.

Usage:
    python test_model_pin.py
"""

import inspect
import json
import subprocess
import tempfile
import traceback
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import src.config as config
import src.engine.cli_client as cli_client
import src.engine.cost as cost_mod
import src.engine.history as hist_mod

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


USAGE = {"input_tokens": 1000, "output_tokens": 2000, "cache_creation_input_tokens": 10000,
         "cache_read_input_tokens": 50000,
         "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 10000}}


def envelope(usage=USAGE):
    return {"type": "result", "is_error": False, "result": '{"ok": true}', "session_id": "sess-1",
            "usage": usage, "modelUsage": {"claude-opus-5-5[1m]": {"inputTokens": 1000}},
            "total_cost_usd": 0.134}


def run_output(run_id):
    return {"run_id": run_id, "analyzed_at": "2026-12-14T07:30:00+00:00", "current_price": 100.0,
            "signals": [], "scenarios": []}


def complete(usage=USAGE):
    """cli_complete as claude.py calls it, against a fake CLI; returns the
    usage and the command line the CLI was given."""
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(envelope(usage)), stderr="")

    kw = dict(price_input=config.PRICE_INPUT, price_output=config.PRICE_OUTPUT,
              price_cache_write=config.PRICE_CACHE_WRITE, price_cache_read=config.PRICE_CACHE_READ)
    if "price_cache_write_1h" in inspect.signature(cli_client.cli_complete).parameters:
        kw["price_cache_write_1h"] = config.PRICE_CACHE_WRITE_1H
    with patch.object(cli_client.subprocess, "run", fake_run):
        _, u, _ = cli_client.cli_complete("payload", "system", model=config.MODEL, **kw)
    return u, seen["cmd"]


@section("1. The model and the effort are pinned and reach the CLI")
def _pinned():
    check("the model is pinned to what ran on 30 Nov: claude-opus-5-5[1m]",
          config.MODEL == "claude-opus-5-5[1m]", config.MODEL)
    check("the effort is pinned to low", config.CLAUDE_CLI_EFFORT == "low", config.CLAUDE_CLI_EFFORT)
    _, cmd = complete()
    pairs = {cmd[i]: cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i].startswith("--")}
    check("the CLI is called with --model claude-opus-5-5[1m]",
          pairs.get("--model") == "claude-opus-5-5[1m]", cmd)
    check("...and --effort low", pairs.get("--effort") == "low", cmd)


@section("2. Costs at Claude Opus 5.5 prices, cache writes by lifetime")
def _prices():
    check("input $4 and output $20 per million tokens",
          (config.PRICE_INPUT, config.PRICE_OUTPUT) == (4.0, 20.0),
          (config.PRICE_INPUT, config.PRICE_OUTPUT))
    cache = (config.PRICE_CACHE_READ, config.PRICE_CACHE_WRITE, getattr(config, "PRICE_CACHE_WRITE_1H", None))
    check("cache read $0.20, 5-minute write $5, 1-hour write $8", cache == (0.20, 5.0, 8.0), cache)
    u, _ = complete()
    # 1,000 x $4 + 2,000 x $20 + 10,000 x $8 (1-hour writes) + 50,000 x $0.20
    check("1-hour cache writes cost $8: $0.134 for the sample call", abs(u["cost"] - 0.134) < 1e-9, u)
    no_split = {k: v for k, v in USAGE.items() if k != "cache_creation"}
    u2, _ = complete(no_split)
    check("without the lifetime split, writes are priced as 1-hour ones (what the CLI writes)",
          abs(u2["cost"] - 0.134) < 1e-9, u2)
    five_min = dict(USAGE, cache_creation={"ephemeral_5m_input_tokens": 10000,
                                           "ephemeral_1h_input_tokens": 0})
    u3, _ = complete(five_min)
    check("5-minute writes cost $5: $0.104", abs(u3["cost"] - 0.104) < 1e-9, u3)
    check("the model the CLI reports and its own cost figure are kept",
          u.get("models_reported") == ["claude-opus-5-5[1m]"] and u.get("cli_cost_usd") == 0.134, u)


@section("3a. A live run file records the model, the effort and the profile")
def _recorded_live():
    with tempfile.TemporaryDirectory() as d, patch.object(hist_mod, "HISTORY_DIR", Path(d)):
        hist_mod.save_history("TEST", run_output("TEST-1"), 1.0, "full", profile="swing")
        files = [p for p in (Path(d) / "TEST").glob("*.json")]
        meta = json.loads(files[0].read_text())["_meta"] if files else {}
    check("a live run's _meta has model, effort and profile",
          (meta.get("model"), meta.get("effort"), meta.get("profile"))
          == ("claude-opus-5-5[1m]", "low", "swing"), meta)


@section("3b. So does an as-of run")
def _recorded_as_of():
    import historical_analysis as ha
    with tempfile.TemporaryDirectory() as d, \
            patch.object(ha, "BACKTEST_STORE", Path(d) / "store"), \
            patch.object(ha, "BACKTEST_HISTORY", Path(d) / "hist"):
        ha.save_backtest_run("TEST", "2026-09-01", run_output("TEST-2"), 2.0, profile="swing")
        files = list((Path(d) / "store").rglob("*.json"))
        bmeta = json.loads(files[0].read_text())["_backtest_meta"] if files else {}
    check("an as-of run's _backtest_meta has them too",
          (bmeta.get("model"), bmeta.get("effort"), bmeta.get("profile"))
          == ("claude-opus-5-5[1m]", "low", "swing"), bmeta)


@section("3c. And the cost log")
def _recorded_cost():
    with tempfile.TemporaryDirectory() as d, patch.object(cost_mod, "COST_LOG", Path(d) / "costs.jsonl"), \
            patch.object(cost_mod, "STORE_DIR", Path(d)):
        cost_mod.log_cost("TEST", "swing", 1000, 2000, 0.134, [], "full")
        entry = json.loads((Path(d) / "costs.jsonl").read_text().splitlines()[0])
    check("the cost log names the model and the effort",
          (entry.get("model"), entry.get("effort")) == ("claude-opus-5-5[1m]", "low"), entry)


@section("4. The weekly gate counts a saved run only when it is a swing run")
def _gate():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "live_schedule", Path(__file__).resolve().parent / "deploy" / "live_schedule.py")
    ls = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ls)
    monday = ls.monday_of(datetime.now())
    for label, profile, counts in (("an intraday run", "intraday", False), ("a swing run", "swing", True)):
        with tempfile.TemporaryDirectory() as d, patch.object(hist_mod, "HISTORY_DIR", Path(d) / "_history"):
            hist_mod.save_history("SPXUSD", run_output("SPX-1"), 1.0, "full", profile=profile)
            seen = ls.Gate(root=Path(d)).saved_this_week("SPXUSD", monday)
        check(f"{label} saved now {'counts' if counts else 'does not count'} for this week",
              (seen is not None) == counts, seen)


print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
