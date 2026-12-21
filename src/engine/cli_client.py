"""
src/engine/cli_client.py — Claude Code CLI wrapper

Production runs exclusively through the `claude` CLI on a Pro/Max subscription
(via `claude setup-token` for headless Docker auth — see docs/claude_cli_auth.md),
never the pay-per-token API. This module is the single place that shells out to
`claude -p`, so retry/backoff and envelope parsing aren't duplicated across
claude.py / confirm.py / historical_analysis.py / test_signals.py.

Subscription plans have a shared, rolling usage cap (unlike metered API billing),
so transient "rate limit" style errors are expected in normal operation, not
exceptional — they get a much longer backoff than a plain transient failure.
"""

import json
import subprocess
import time

from . import call_records
from ..config import (
    CLAUDE_CLI_EFFORT, CLI_TIMEOUT_SECONDS,
    CLI_MAX_RETRIES, CLI_RETRY_BASE_DELAY, CLI_RATE_LIMIT_BACKOFF_MULTIPLIER,
)


class ClaudeCLIError(Exception):
    pass


def _looks_like_rate_limit(text: str) -> bool:
    text = text.lower()
    return any(kw in text for kw in ("rate limit", "usage limit", "usage cap", "quota", "429", "overloaded", "529"))


def _text(x) -> str | None:
    if x is None or isinstance(x, str):
        return x
    return x.decode("utf-8", errors="replace")


def _argv_for_record(cmd: list, sent_system: str | None) -> list:
    """The command line, with the two long texts replaced by placeholders
    (the record keeps them in full in its own fields)."""
    argv = list(cmd)
    argv[2] = "<prompt: see the record's 'prompt'>"
    if sent_system is not None and "--system-prompt" in argv:
        argv[argv.index("--system-prompt") + 1] = "<system prompt: see the record's 'system_prompt'>"
    return argv


def _run_cli(prompt: str, system_prompt: str | None, max_turns: int,
             resume_session_id: str | None, model: str | None,
             record_label: str | None = None) -> dict:
    cmd = ["claude", "-p", prompt]
    if model is not None:
        cmd += ["--model", model]
    cmd += [
        "--effort", CLAUDE_CLI_EFFORT,
        "--output-format", "json",
        "--tools", "",
        "--strict-mcp-config",
        "--max-turns", str(max_turns),
    ]
    if resume_session_id:
        cmd += ["--resume", resume_session_id]
    elif system_prompt is not None:
        cmd += ["--system-prompt", system_prompt]

    # Inside a run, every attempt is recorded (src/engine/call_records.py).
    call_no = call_records.next_call()
    sent_system = None if resume_session_id else system_prompt

    def record(attempt, started, outcome, error=None, proc=None, envelope=None,
               stdout=None, stderr=None):
        if call_no is None:
            return
        env = envelope if isinstance(envelope, dict) else {}
        call_records.record_attempt({
            "call": call_no, "attempt": attempt, "label": record_label or "call",
            "kind": "resume" if resume_session_id else "complete",
            "started_at": started, "ended_at": call_records.now_iso(),
            "model_requested": model, "effort": CLAUDE_CLI_EFFORT,
            "argv": _argv_for_record(cmd, sent_system),
            "resume_session_id": resume_session_id,
            "exit_code": proc.returncode if proc is not None else None,
            "outcome": outcome, "error": error,
            "stdout": stdout if proc is None else proc.stdout,
            "stderr": stderr if proc is None else proc.stderr,
            "session_id": env.get("session_id"),
            "models_reported": sorted((env.get("modelUsage") or {}).keys()),
            "usage": env.get("usage"),
            "total_cost_usd": env.get("total_cost_usd"),
        }, prompt=prompt, system_prompt=sent_system)

    last_error = ""
    for attempt in range(1, CLI_MAX_RETRIES + 1):
        started = call_records.now_iso()
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=CLI_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as e:
            last_error = f"claude CLI timed out after {CLI_TIMEOUT_SECONDS}s"
            record(attempt, started, "timeout", last_error, stdout=_text(e.stdout), stderr=_text(e.stderr))
            print(f"  ⏳ {last_error} (attempt {attempt}/{CLI_MAX_RETRIES})")
            if attempt < CLI_MAX_RETRIES:
                time.sleep(CLI_RETRY_BASE_DELAY * attempt)
                continue
            raise ClaudeCLIError(last_error)

        stdout = proc.stdout.strip()
        if proc.returncode != 0 and not stdout:
            last_error = f"claude CLI exited {proc.returncode}: {proc.stderr[:300]}"
            record(attempt, started, "exit_error", last_error, proc)
            print(f"  ⏳ {last_error} (attempt {attempt}/{CLI_MAX_RETRIES})")
            if attempt < CLI_MAX_RETRIES:
                time.sleep(CLI_RETRY_BASE_DELAY * attempt)
                continue
            raise ClaudeCLIError(last_error)

        try:
            envelope = json.loads(stdout)
        except json.JSONDecodeError:
            last_error = f"claude CLI produced non-JSON output: {stdout[:300]}"
            record(attempt, started, "non_json", last_error, proc)
            print(f"  ⏳ {last_error} (attempt {attempt}/{CLI_MAX_RETRIES})")
            if attempt < CLI_MAX_RETRIES:
                time.sleep(CLI_RETRY_BASE_DELAY * attempt)
                continue
            raise ClaudeCLIError(last_error)

        if envelope.get("is_error"):
            reason = str(envelope.get("result") or envelope.get("errors") or "unknown CLI error")
            is_rate_limit = _looks_like_rate_limit(reason)
            last_error = reason
            record(attempt, started, "rate_limit" if is_rate_limit else "cli_error", reason, proc,
                   envelope)
            if attempt < CLI_MAX_RETRIES:
                multiplier = CLI_RATE_LIMIT_BACKOFF_MULTIPLIER if is_rate_limit else 1
                delay = CLI_RETRY_BASE_DELAY * attempt * multiplier
                kind = "rate-limit" if is_rate_limit else "error"
                print(f"  ⏳ CLI {kind} (attempt {attempt}/{CLI_MAX_RETRIES}): {reason[:200]} — retrying in {delay}s...")
                time.sleep(delay)
                continue
            raise ClaudeCLIError(f"claude CLI error: {reason}")

        # Defensive check for the truncated-capture bug observed empirically:
        # a "successful" envelope whose result is missing the expected JSON opening.
        result_text = (envelope.get("result") or "").strip()
        stripped = result_text
        if stripped.startswith("```"):
            stripped = stripped.split("\n", 1)[1] if "\n" in stripped else ""
        if stripped and not stripped.lstrip().startswith("{"):
            last_error = "claude CLI result did not start with valid JSON (suspected capture truncation)"
            record(attempt, started, "truncated", last_error, proc, envelope)
            print(f"  ⏳ {last_error} (attempt {attempt}/{CLI_MAX_RETRIES})")
            if attempt < CLI_MAX_RETRIES:
                time.sleep(CLI_RETRY_BASE_DELAY * attempt)
                continue
            raise ClaudeCLIError(last_error)

        record(attempt, started, "ok", None, proc, envelope)
        return envelope

    raise ClaudeCLIError(f"claude CLI retries exhausted: {last_error}")


def _extract_usage(envelope: dict, price_input: float, price_output: float,
                    price_cache_write: float, price_cache_read: float,
                    price_cache_write_1h: float | None = None) -> dict:
    """Token counts, and their cost at the given prices (USD per million
    tokens). A cache write is priced by its lifetime when the CLI reports it
    (usage.cache_creation: ephemeral_5m / ephemeral_1h input tokens); without
    that breakdown every write is priced as a 1-hour one, which is what the
    CLI has been seen to write. price_cache_write is the 5-minute price, and
    price_cache_write_1h defaults to it for callers that pass one write price."""
    usage = envelope.get("usage") or {}
    in_tok = usage.get("input_tokens", 0) or 0
    out_tok = usage.get("output_tokens", 0) or 0
    cache_write = usage.get("cache_creation_input_tokens", 0) or 0
    cache_read = usage.get("cache_read_input_tokens", 0) or 0
    by_ttl = usage.get("cache_creation") or {}
    write_5m = by_ttl.get("ephemeral_5m_input_tokens")
    write_1h = by_ttl.get("ephemeral_1h_input_tokens")
    if write_5m is None and write_1h is None:
        write_5m, write_1h = 0, cache_write
    if price_cache_write_1h is None:
        price_cache_write_1h = price_cache_write
    cost = (
        in_tok * price_input + out_tok * price_output
        + (write_5m or 0) * price_cache_write + (write_1h or 0) * price_cache_write_1h
        + cache_read * price_cache_read
    ) / 1_000_000
    return {
        "input_tokens": in_tok, "output_tokens": out_tok,
        "cache_write_tokens": cache_write, "cache_read_tokens": cache_read,
        "cost": cost,
        # What the CLI itself reports, next to our own figure: the model(s)
        # that answered, and its cost estimate.
        "models_reported": sorted((envelope.get("modelUsage") or {}).keys()),
        "cli_cost_usd": envelope.get("total_cost_usd"),
    }


def cli_complete(prompt: str, system_prompt: str, model: str | None,
                  price_input: float, price_output: float,
                  price_cache_write: float = 0.0, price_cache_read: float = 0.0,
                  max_turns: int = 1,
                  price_cache_write_1h: float | None = None,
                  record_label: str | None = None) -> tuple[str, dict, str]:
    """Fresh (non-resumed) call. Returns (raw_result_text, usage_dict, session_id)."""
    envelope = _run_cli(prompt, system_prompt, max_turns, resume_session_id=None, model=model,
                        record_label=record_label)
    raw = (envelope.get("result") or "").strip()
    usage = _extract_usage(envelope, price_input, price_output, price_cache_write, price_cache_read,
                           price_cache_write_1h)
    return raw, usage, envelope.get("session_id", "")


def cli_resume(session_id: str, prompt: str, model: str | None,
               price_input: float, price_output: float,
               price_cache_write: float = 0.0, price_cache_read: float = 0.0,
               max_turns: int = 1,
               price_cache_write_1h: float | None = None,
               record_label: str | None = None) -> tuple[str, dict, str]:
    """Continue an existing session (used for schema-correction rounds) — no system
    prompt re-sent, no payload re-sent, just the follow-up message."""
    envelope = _run_cli(prompt, None, max_turns, resume_session_id=session_id, model=model,
                        record_label=record_label)
    raw = (envelope.get("result") or "").strip()
    usage = _extract_usage(envelope, price_input, price_output, price_cache_write, price_cache_read,
                           price_cache_write_1h)
    return raw, usage, envelope.get("session_id", session_id)


def strip_json_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else ""
    if raw.endswith("```"):
        raw = raw[:-3]
    return raw.strip()
