#!/usr/bin/env python3
"""
test_prompt_version.py — the model instructions carry a version, and a change needs a new one

Plain assertions, no test framework, no network, no model calls.

What the model is told lives in prompts/system_prompt.md and in the
instructions src/engine/payload.py builds. Every run file records
PROMPT_VERSION (src/config.py), so a run says which instructions made it.
This test pins the fingerprint of those two files to the version: edit either
file and it fails until the version gets a new date and its fingerprint is
added to PINNED below. Version 2026-12-18 tells the model the 3:1 rule as the
checks measure it (from the middle of the entry zone to the average target),
the order of stop, zone and targets, and no entry beyond the wave invalidation.

Usage:
    python test_prompt_version.py
"""

import contextlib
import hashlib
import io
import json
import re
import tempfile
import traceback
from pathlib import Path
from unittest import mock

from src import config

ROOT = Path(__file__).resolve().parent
INSTRUCTION_FILES = ("prompts/system_prompt.md", "src/engine/payload.py")

# The fingerprint of INSTRUCTION_FILES for each version (fingerprint()).
PINNED = {
    "2026-12-18": "cc9d51ec55d9629fa83879a5561f2d26e25d14e09805e2ecacf59afb4eb6f44a",
}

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


def fingerprint() -> str:
    """SHA-256 over the instruction files, each preceded by its path."""
    h = hashlib.sha256()
    for rel in INSTRUCTION_FILES:
        h.update(rel.encode() + b"\0" + (ROOT / rel).read_bytes() + b"\0")
    return h.hexdigest()


# ═══════════════════════════════════════════════════════════════
@section("1. The instructions have a version, pinned to their text")
def _version():
    version = getattr(config, "PROMPT_VERSION", None)
    check("src/config.py has PROMPT_VERSION, a date", isinstance(version, str)
          and re.fullmatch(r"\d{4}-\d{2}-\d{2}", version) is not None, version)
    check(f"the version {version} has a pinned fingerprint", version in PINNED, sorted(PINNED))
    now = fingerprint()
    check("the instruction files are the text pinned for this version",
          PINNED.get(version) == now,
          f"\n      the model instructions changed ({', '.join(INSTRUCTION_FILES)}): give "
          f"PROMPT_VERSION in src/config.py a new date and pin its fingerprint here:\n"
          f"      \"<new date>\": \"{now}\",")


# ═══════════════════════════════════════════════════════════════
@section("2. Version 2026-12-18 tells the model the rule the checks apply")
def _wording():
    from src.engine import payload
    rule_fn = getattr(payload, "_risk_reward_rule", None)
    check("payload.py builds the rule in one place (_risk_reward_rule)", callable(rule_fn))
    # Without it (older code), judge the rule the full analysis is given.
    rule = (rule_fn() if callable(rule_fn)
            else payload._build_output_instructions("full").get("risk_reward_rule", {}))
    text = rule.get("instruction", "")
    check("the minimum it quotes is the one the checks use (3.0)",
          rule.get("minimum_rr") == config.MIN_RR_ZONE_MIDDLE_TO_AVERAGE_TARGET == 3.0
          and ">= 3.0" in text, rule.get("minimum_rr"))
    check("it says how the checks measure it: from the middle of the entry zone, "
          "to the average of the targets",
          "measured from the middle of the entry zone" in text
          and "distance from the zone middle to the stop" in text
          and "average of the targets" in text, text)
    check("it no longer says 'below 1.5 = auto-rejected' (the old rule)",
          "1.5" not in text and "auto-rejected" not in text, text)
    order = rule.get("price_order", "")
    check("it gives the order of stop, zone and targets, and the invalidation",
          "LONG: stop < entry zone low <= entry zone high < every target" in order
          and "SHORT: stop > entry zone high >= entry zone low > every target" in order
          and "at or beyond the wave invalidation" in order, order)
    full = payload._build_output_instructions("full").get("risk_reward_rule")
    signals = payload._build_signals_only_instructions().get("risk_reward_rule")
    check("the full analysis and the cascade's signals step are told the same rule",
          full == signals == rule, (full, signals))

    prompt = (ROOT / "prompts" / "system_prompt.md").read_text()
    check("system_prompt.md, signals: 3:1 from the middle of the entry zone to the average target",
          "**minimum 3:1, no exceptions**, measured from the middle of the entry zone" in prompt
          and "average of the targets. Below 3:1 → NO_TRADE." in prompt)
    check("system_prompt.md, hard rule 6 says the same",
          "6. **Minimum 3:1 risk:reward** on every signal: from the middle of the entry zone "
          "to the average target" in prompt)
    check("system_prompt.md, hard rule 12: prices in order, no entry beyond the invalidation",
          "12. **Prices in order.**" in prompt
          and "No entry at or beyond the signal's wave invalidation." in prompt)
    check("the old constants RR_REJECT_BELOW and RR_WARN_BELOW are gone",
          not hasattr(config, "RR_REJECT_BELOW") and not hasattr(config, "RR_WARN_BELOW"))


# ═══════════════════════════════════════════════════════════════
@section("3. Every run file records the version")
def _recorded():
    import src.engine.history as hist
    import historical_analysis as ha
    out = {"run_id": "TEST-20260131T1030", "analyzed_at": "2026-01-31T10:30:00+00:00",
           "current_price": 100.0, "signals": [], "scenarios": []}
    with tempfile.TemporaryDirectory() as d, \
            mock.patch.object(hist, "HISTORY_DIR", Path(d) / "_history"), \
            mock.patch.object(ha, "BACKTEST_STORE", Path(d) / "_backtest_store"), \
            mock.patch.object(ha, "BACKTEST_HISTORY", Path(d) / "_backtest_history"):
        with contextlib.redirect_stdout(io.StringIO()):
            hist.save_history("TEST", json.loads(json.dumps(out)), 0.0, "full")
            ha.save_backtest_run("TEST", "2026-01-31", json.loads(json.dumps(out)), 0.0)
        live = [f for f in (Path(d) / "_history" / "TEST").glob("*.json")]
        meta = json.loads(live[0].read_text()).get("_meta", {}) if live else {}
        check("a live run's _meta.prompt_version",
              meta.get("prompt_version") == getattr(config, "PROMPT_VERSION", "?"), meta)
        past = list((Path(d) / "_backtest_store" / "TEST").glob("*.json"))
        bmeta = json.loads(past[0].read_text()).get("_backtest_meta", {}) if past else {}
        check("a past-data run's _backtest_meta.prompt_version",
              bmeta.get("prompt_version") == getattr(config, "PROMPT_VERSION", "?"), bmeta)


print(f"\n{'═' * 60}")
if FAILURES:
    print(f"  {len(FAILURES)} check(s) FAILED")
    for f in FAILURES:
        print(f"   - {f}")
    raise SystemExit(1)
print("  All checks passed")
