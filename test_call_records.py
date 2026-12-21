#!/usr/bin/env python3
"""
test_call_records.py — every Claude call in a run leaves a complete record

Plain assertions, no test framework, no model call: a fake `claude` placed
first on PATH answers --version, logs its arguments and plays back scripted
answers. Every file goes to a temporary folder.

Usage:
    python test_call_records.py
"""

import json
import os
import stat
import sys
import tempfile
import traceback
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import src.config as config
import src.engine.cli_client as cli_client
from src.engine import call_records
from src.engine.cascade_store import merge_step_into_progress, apply_signals_step

FAILURES = []
TMP = Path(tempfile.mkdtemp(prefix="callrec_"))
BIN = TMP / "bin"
PLAN = TMP / "plan.json"
ARGV_LOG = TMP / "argv.jsonl"
VERSION = "9.9.9 (Fake Claude Code)"
MODEL_SEEN = "claude-opus-5-5[1m]"


def check(name, condition, detail=""):
    print(f"  {'✓' if condition else '✗'} {name}" + ("" if condition else f"  {str(detail)[:300]}"))
    if not condition:
        FAILURES.append(name)


def section(title):
    def wrap(fn):
        print(f"\n{title}")
        try:
            fn()
        except Exception as e:  # noqa: BLE001 — report and carry on
            print(f"  ✗ section raised {type(e).__name__}: {e}")
            traceback.print_exc(limit=3)
            FAILURES.append(f"{title}: {type(e).__name__}")
        return fn
    return wrap


# ── the fake CLI ──
BIN.mkdir()
(BIN / "claude").write_text(f"""#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
if args == ["--version"]:
    print({VERSION!r}); sys.exit(0)
with open({str(ARGV_LOG)!r}, "a") as f:
    f.write(json.dumps(args) + "\\n")
steps = json.load(open({str(PLAN)!r}))
step = steps.pop(0) if len(steps) > 1 else steps[0]
json.dump(steps, open({str(PLAN)!r}, "w"))
sys.stdout.write(step.get("stdout", "")); sys.stderr.write(step.get("stderr", ""))
sys.exit(step.get("exit", 0))
""")
(BIN / "claude").chmod(0o755)
os.environ["PATH"] = f"{BIN}{os.pathsep}{os.environ['PATH']}"


def answer(result='{"ok": true}', session="sess-1"):
    return {"stdout": json.dumps({
        "type": "result", "is_error": False, "result": result, "session_id": session,
        "usage": {"input_tokens": 10, "output_tokens": 20, "cache_creation_input_tokens": 300,
                  "cache_read_input_tokens": 400,
                  "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 300}},
        "modelUsage": {MODEL_SEEN: {"inputTokens": 10}}, "total_cost_usd": 0.0123})}


def plan(*steps):
    PLAN.write_text(json.dumps(list(steps)))


PRICES = dict(price_input=config.PRICE_INPUT, price_output=config.PRICE_OUTPUT,
              price_cache_write=config.PRICE_CACHE_WRITE, price_cache_read=config.PRICE_CACHE_READ)


def records(run_dir):
    return sorted((Path(run_dir) / "calls").glob("[0-9][0-9][0-9]_*.json"))


def load(p):
    return json.loads(Path(p).read_text())


@call_records.scoped
def in_run(run_dir, fn):
    call_records.bind(run_dir, "TEST-RUN")
    fn()
    return call_records.summary()


SYSTEM = "You are an Elliott wave analyst. " * 20
PROMPT = json.dumps({"symbol": "BTCUSD", "current_price": 86543.21, "bars": [1, 2, 3]})


@section("1. One call: one complete record, the system prompt stored once")
def _one():
    run = TMP / "run1"
    plan(answer())
    summary = in_run(run, lambda: cli_client.cli_complete(
        PROMPT, SYSTEM, model=config.MODEL, record_label="3M", **PRICES))
    recs = records(run)
    check("one record, named 001_3M.json", [p.name for p in recs] == ["001_3M.json"], recs)
    r = load(recs[0]) if recs else {}
    check("it holds the exact prompt", r.get("prompt") == PROMPT, r.get("prompt"))
    sys_file = run / "calls" / (r.get("system_prompt") or {}).get("file", "-")
    check("the system prompt is stored once, as written, and named by its hash",
          sys_file.exists() and sys_file.read_text() == SYSTEM
          and r["system_prompt"]["sha256"].startswith(sys_file.name[7:19]), r.get("system_prompt"))
    argv = r.get("argv") or []
    check("the command line shows --model claude-opus-5-5[1m] and --effort low",
          argv[argv.index("--model") + 1] == "claude-opus-5-5[1m]" and argv[argv.index("--effort") + 1] == "low",
          argv)
    check("...with placeholders for the two long texts", PROMPT not in argv and SYSTEM not in argv, argv)
    check("model asked for, model that answered, effort",
          (r.get("model_requested"), r.get("models_reported"), r.get("effort"))
          == ("claude-opus-5-5[1m]", [MODEL_SEEN], "low"), r)
    check("the CLI's path and version", r.get("cli", {}).get("version") == VERSION
          and r["cli"].get("path", "").startswith(str(BIN)), r.get("cli"))
    check("the raw answer, exit code, outcome, usage and the CLI's cost",
          json.loads(r.get("stdout") or "{}").get("result") == '{"ok": true}' and r.get("exit_code") == 0
          and r.get("outcome") == "ok" and r.get("usage", {}).get("output_tokens") == 20
          and r.get("total_cost_usd") == 0.0123, r)
    check("start and end times, call 1, attempt 1, kind complete",
          r.get("started_at") and r.get("ended_at") and (r.get("call"), r.get("attempt"), r.get("kind"))
          == (1, 1, "complete"), r)
    check("the run's summary counts it",
          summary and (summary["calls"], summary["attempts"], summary["models_reported"],
                       summary["cli_versions"]) == (1, 1, [MODEL_SEEN], [VERSION]), summary)


@section("2. A correction round, a retry, and a resumed run's numbering")
def _rounds():
    run = TMP / "run2"
    plan(answer(), answer(session="sess-1"), {"stdout": "this is not JSON"}, answer())

    def calls():
        cli_client.cli_complete(PROMPT, SYSTEM, model=config.MODEL, record_label="1W", **PRICES)
        cli_client.cli_resume("sess-1", "Fix the missing field.", model=config.MODEL,
                              record_label="1W", **PRICES)
        cli_client.cli_complete(PROMPT, SYSTEM, model=config.MODEL, record_label="1D", **PRICES)

    with patch.object(cli_client, "CLI_RETRY_BASE_DELAY", 0):
        summary = in_run(run, calls)
    recs = [load(p) for p in records(run)]
    names = [p.name for p in records(run)]
    check("four records: the call, its correction round, a failed try and its retry",
          names == ["001_1W.json", "002_1W.json", "003_1D.json", "004_1D.json"], names)
    if len(recs) == 4:
        check("the correction round is a resume of the session, with no system prompt",
              (recs[1]["kind"], recs[1]["resume_session_id"], recs[1]["system_prompt"])
              == ("resume", "sess-1", None) and "--resume" in recs[1]["argv"], recs[1])
        check("the failed try is kept, with its raw output and outcome",
              (recs[2]["outcome"], recs[2]["stdout"], recs[2]["attempt"]) == ("non_json", "this is not JSON", 1),
              recs[2])
        check("...and the retry is the same call, attempt 2",
              (recs[3]["call"], recs[3]["attempt"], recs[3]["outcome"]) == (recs[2]["call"], 2, "ok"), recs[3])
    check("the summary: 3 calls, 4 attempts", summary and (summary["calls"], summary["attempts"]) == (3, 4),
          summary)
    check("one system prompt file for the whole run",
          len(list((run / "calls").glob("system_*.txt"))) == 1, list((run / "calls").iterdir()))

    plan(answer())
    in_run(run, lambda: cli_client.cli_complete(PROMPT, SYSTEM, model=config.MODEL,
                                                record_label="signals", **PRICES))
    check("a resumed run continues the numbering: 005_signals.json",
          [p.name for p in records(run)][-1] == "005_signals.json", [p.name for p in records(run)])


@section("3. Secrets never reach a record")
def _secrets():
    run = TMP / "run3"
    token = "123456789:" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456"
    key = "sk-ant-api03-" + "x" * 40
    plan(answer(result='{"note": "' + key + '"}'))
    with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": token, "ANTHROPIC_API_KEY": key,
                                 "TELEGRAM_CHAT_ID": "86543"}):
        summary = in_run(run, lambda: cli_client.cli_complete(
            PROMPT + " token=" + token, SYSTEM, model=config.MODEL, record_label="4H", **PRICES))
    text = "".join(p.read_text() for p in (run / "calls").iterdir())
    check("the bot token and the API key appear nowhere in the run's records",
          token not in text and key not in text, text[:200])
    r = load(records(run)[0])
    check("they are replaced by [REDACTED], and counted",
          "[REDACTED]" in r["prompt"] and "[REDACTED]" in r["stdout"] and r["redactions"] >= 2
          and summary["redactions"] >= 2, (r["prompt"][-40:], r["redactions"]))
    check("numbers are never blanked out (a chat id that is also a price)", "86543.21" in r["prompt"],
          r["prompt"][:80])


@section("4. A record that cannot be written never stops the call; outside a run nothing is written")
def _robust():
    ro = TMP / "readonly"
    ro.mkdir()
    ro.chmod(stat.S_IRUSR | stat.S_IXUSR)
    plan(answer())
    out = {}

    def call():
        out["raw"] = cli_client.cli_complete(PROMPT, SYSTEM, model=config.MODEL, record_label="1M", **PRICES)[0]

    summary = in_run(ro / "run", call)
    ro.chmod(stat.S_IRWXU)
    check("the call still returns its answer", out.get("raw") == '{"ok": true}', out)
    check("...and the lost record is counted", summary and summary["write_errors"] == 1, summary)

    before = sorted(str(p) for p in TMP.rglob("*"))
    plan(answer())
    raw = cli_client.cli_complete(PROMPT, SYSTEM, model=config.MODEL, record_label="x", **PRICES)[0]
    after = sorted(str(p) for p in TMP.rglob("*") if "plan.json" not in str(p) and "argv.jsonl" not in str(p))
    check("outside a run the call works and writes no record",
          raw == '{"ok": true}' and not call_records.bound()
          and after == [p for p in before if "plan.json" not in p and "argv.jsonl" not in p], set(after) - set(before))


SCEN_A = {"scenario_id": "A", "label": "Bull", "probability_pct": 60, "direction_bias": "BULLISH",
          "wave_count": {"pattern_type": "impulse", "degree": "Minor", "ew_rule_violations": "none"},
          "reasoning": "r1"}
SCEN_B = {"scenario_id": "B", "label": "Bear", "probability_pct": 40, "direction_bias": "BEARISH",
          "wave_count": {"pattern_type": "zigzag", "degree": "Minor", "ew_rule_violations": "none"},
          "reasoning": "r2"}


def step_output(tf, is_first):
    return {"tier_narrative": f"narrative {tf}", "dominant_frameworks_used": ["Elliott Wave"],
            "structural_levels": {"demand_zones": [
                {"price_low": 99, "price_high": 100, "type": "demand_zone", "timeframe": tf,
                 "formed_date": "2026-01-01"}]},
            "scenarios": [SCEN_A, SCEN_B] if is_first else
            [{"scenario_id": "A", "status": "UNCHANGED", "probability_pct": 55}]}


def ask(label):
    cli_client.cli_complete(f"payload {label}", SYSTEM, model=config.MODEL, record_label=label, **PRICES)


@section("5. A live run records its calls under _history/<SYM>/<run_id>/calls/")
def _live_run():
    root = TMP / "live"
    (root / "_store").mkdir(parents=True)
    plan(answer())

    def tier_step(payload, sym, profile_name, tf, is_first, is_cached, running_scenarios):
        ask(tf)
        return step_output(tf, is_first), 0.03

    def signals_call(payload, sym, profile_name, cached_tfs, run_mode, schema=None):
        ask("signals")
        return {"signals": [{"signal_id": "s", "signal_type": "NO_TRADE", "trade_horizon": "swing",
                             "direction": "LONG"}], "cross_tf_coherence": "aligned"}, 0.05

    idx = pd.date_range("2026-01-01", periods=30, freq="D")
    df = pd.DataFrame({"Open": 100.0, "High": 105.0, "Low": 95.0, "Close": 102.0, "Volume": 1000.0}, index=idx)
    O = "src.engine.orchestrate"
    with patch(f"{O}.fetch_all", return_value={tf: df.copy() for tf, *_ in config.PROFILES["swing"]}), \
            patch(f"{O}.get_current_price", return_value=100.0), \
            patch(f"{O}.fetch_sentiment", return_value={}), \
            patch(f"{O}.fetch_crypto_derivatives", return_value={}), \
            patch(f"{O}.load_prior", return_value={"last_run_id": None, "last_run_at": None,
                                                   "theses": [], "active_signals": []}), \
            patch(f"{O}.load_last_output", return_value=None), \
            patch(f"{O}.save_run"), patch(f"{O}.save_history") as save_history, \
            patch(f"{O}.display"), patch(f"{O}.update_health"), \
            patch(f"{O}.generate_cascade_charts"), patch(f"{O}.generate_per_scenario_charts"), \
            patch(f"{O}.generate_per_degree_charts"), patch(f"{O}.generate_interactive_chart"), \
            patch(f"{O}.export_wave_count_tree"), patch(f"{O}.archive_cascade_progress"), \
            patch(f"{O}.call_claude", side_effect=signals_call), \
            patch(f"{O}.call_claude_tier_step", side_effect=tier_step), \
            patch(f"{O}.HISTORY_DIR", root / "_history"), \
            patch("src.engine.cascade_store.STORE_DIR", root / "_store"):
        from src.engine.orchestrate import run_analysis_cascade
        cost = run_analysis_cascade("BTCUSD", profile_name="swing", trigger="manual", send_telegram=False)
    run_dirs = list((root / "_history" / "BTCUSD").glob("BTCUSD-*"))
    names = [p.name for p in records(run_dirs[0])] if run_dirs else []
    check("the run succeeds, with one run folder", cost is not None and len(run_dirs) == 1, (cost, run_dirs))
    check("its 7 calls are recorded in order: 6 timeframes, then signals",
          names == ["001_3M.json", "002_1M.json", "003_1W.json", "004_1D.json", "005_4H.json",
                    "006_30m.json", "007_signals.json"], names)
    llm = save_history.call_args.kwargs.get("llm") if save_history.call_args else None
    check("save_history gets the summary: 7 calls, the model that answered, the CLI version",
          llm and (llm["calls"], llm["models_reported"], llm["cli_versions"]) == (7, [MODEL_SEEN], [VERSION])
          and llm["calls_dir"].endswith("calls"), llm)
    check("the binding ends with the run", not call_records.bound(), call_records.summary())


@section("6. An as-of run records its calls under _backtest_store/<SYM>/<run_id>/calls/")
def _as_of_run():
    import historical_analysis as ha
    root = TMP / "asof"
    plan(answer())

    def cascade_steps(symbol, asset_info, steps, frames, price, sentiment, prior, run_mode, chart_style,
                      trigger, profile_name, tf_cache, period_key_fn, progress, on_step_complete=None,
                      with_signals=True):
        for i, (tf, *_r) in enumerate(steps):
            ask(tf)
            progress = merge_step_into_progress(progress, tf, config.TF_TIER.get(tf, "mid"),
                                                step_output(tf, i == 0), f"h_{tf}", f"pk_{tf}", False, 0.01)
        ask("signals")
        progress = apply_signals_step(progress, {"signals": [], "cross_tf_coherence": "aligned"}, 0.02)
        return progress, 0.08, {}, {}

    def ohlcv(ticker, period, interval):
        idx = pd.date_range("2020-01-01", periods=2000, freq="D")
        return pd.DataFrame({"Open": 100.0, "High": 105.0, "Low": 95.0, "Close": 102.0,
                             "Volume": 1000.0}, index=idx)

    with patch("historical_analysis.fetch_ohlcv", side_effect=ohlcv), \
            patch("historical_analysis.fetch_sentiment", return_value={}), \
            patch("historical_analysis.run_cascade_steps", side_effect=cascade_steps), \
            patch("historical_analysis.save_backtest_run") as save_run, \
            patch("historical_analysis.display"), \
            patch("historical_analysis.generate_telegram_message", return_value={"send": False}), \
            patch("historical_analysis.BACKTEST_STORE", root):
        ha.run_historical_analysis("BTCUSD", "2024-06-15", profile_name="swing", show_output=False,
                                   sweep_cache={})
    names = [p.name for p in records(root / "BTCUSD" / "BTCUSD-BT-2024-06-15")]
    check("its 7 calls are recorded under BTCUSD-BT-2024-06-15/calls/",
          len(names) == 7 and names[-1] == "007_signals.json", names)
    llm = save_run.call_args.kwargs.get("llm") if save_run.call_args else None
    check("save_backtest_run gets the summary", llm and llm["calls"] == 7, llm)


print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    raise SystemExit(1)
print("✓ All checks passed")
