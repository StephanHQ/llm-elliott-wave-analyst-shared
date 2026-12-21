"""
src/engine/call_records.py — a record of every Claude CLI call in a run
═══════════════════════════════════════════════════════════════════════
A run's signals come from the model's answers, so a run keeps what it asked
and what came back. Each CLI attempt inside a run writes one file,
<run dir>/calls/NNN_<label>.json, holding:
  - the exact prompt, and the system prompt by its sha256 (its text is
    stored once per run, as system_<sha12>.txt next to the records);
  - the command line, with the two long texts replaced by placeholders;
  - the model asked for, the model(s) that answered (the CLI's modelUsage),
    the effort, and the CLI's path and --version;
  - the raw answer (stdout and stderr), the exit code and the outcome;
  - the token use and the CLI's own cost figure;
  - for a correction round, the session it resumed;
  - start and end times.
Secret values are replaced by [REDACTED] before anything is written: the
values of environment variables whose names contain KEY, TOKEN, SECRET or
PASSWORD, and anything shaped like an Anthropic key or a Telegram bot token.

A run binds its directory with bind() inside a function wrapped by @scoped,
so the binding ends when that function returns. Calls outside a run (the
confirmation loop, scripts) are not recorded. Nothing is created until the
first record is written, and writing never raises: a failed write costs the
record, not the run.
"""

import contextvars
import copy
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REDACTED = "[REDACTED]"
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD", re.IGNORECASE)
_SECRET_PATTERNS = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_\-]{30,}\b"),      # Telegram bot token
)
_RUN = contextvars.ContextVar("call_records_run", default=None)
_CLI_INFO: dict = {}


class _Run:
    def __init__(self, run_dir, run_id):
        self.calls_dir = Path(run_dir) / "calls"
        self.run_id = run_id
        self.next_n = None            # found at the first write: a resumed run continues
        self.calls = 0
        self.system_files: set[str] = set()
        self.summary = {"calls_dir": _display_path(self.calls_dir), "calls": 0, "attempts": 0,
                        "models_requested": [], "models_reported": [], "efforts": [],
                        "cli_versions": [], "redactions": 0, "write_errors": 0}


def _display_path(p: Path) -> str:
    try:
        from ..config import PROJECT_ROOT
        return str(Path(p).resolve().relative_to(PROJECT_ROOT.resolve()))
    except (ValueError, ImportError, OSError):
        return str(p)


def scoped(fn):
    """Run fn in a context of its own, so a bind() inside it ends when it returns."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return contextvars.copy_context().run(fn, *args, **kwargs)
    return wrapper


def bind(run_dir, run_id: str | None = None):
    """From here on (in this scope), record each CLI attempt into <run_dir>/calls/."""
    _RUN.set(_Run(run_dir, run_id))


def bound() -> bool:
    return _RUN.get() is not None


def summary() -> dict | None:
    """What this run's records hold, for the run file's metadata; None outside a run."""
    run = _RUN.get()
    return copy.deepcopy(run.summary) if run else None


def next_call() -> int | None:
    """Number the next CLI call (one call can take several attempts)."""
    run = _RUN.get()
    if run is None:
        return None
    run.calls += 1
    run.summary["calls"] = run.calls
    return run.calls


def cli_info() -> dict:
    """Where the claude CLI is, and its --version: looked up once per process."""
    if not _CLI_INFO:
        path = shutil.which("claude")
        info = {"path": path, "resolved": str(Path(path).resolve()) if path else None, "version": None}
        if path:
            try:
                out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30)
                info["version"] = ((out.stdout or "").strip() or (out.stderr or "").strip())[:120] or None
            except Exception as e:  # noqa: BLE001 — a missing version is recorded, not fatal
                info["version"] = f"unknown ({type(e).__name__})"
        _CLI_INFO.update(info)
    return dict(_CLI_INFO)


def _secret_values() -> list[str]:
    vals = {v for name, v in os.environ.items()
            if _SECRET_NAME.search(name) and v and len(v) >= 8
            and not re.fullmatch(r"[\d.,:+\-]+", v)}      # never blank out numbers (prices)
    return sorted(vals, key=len, reverse=True)


def redact(text, values=None) -> tuple:
    """(text with secrets replaced, how many were replaced)."""
    if not isinstance(text, str) or not text:
        return text, 0
    n = 0
    for v in (_secret_values() if values is None else values):
        k = text.count(v)
        if k:
            n += k
            text = text.replace(v, REDACTED)
    for pat in _SECRET_PATTERNS:
        text, k = pat.subn(REDACTED, text)
        n += k
    return text, n


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _first_free_n(calls_dir: Path) -> int:
    used = [int(p.name[:3]) for p in calls_dir.glob("[0-9][0-9][0-9]_*.json")]
    return max(used) + 1 if used else 1


def _write_new(calls_dir: Path, n: int, label: str, text: str) -> tuple[Path, int]:
    """Write text as NNN_<label>.json, never over an existing file."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", label)[:40] or "call"
    fd, tmp = tempfile.mkstemp(dir=calls_dir, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        while True:
            target = calls_dir / f"{n:03d}_{safe}.json"
            try:
                os.link(tmp, target)
                return target, n
            except FileExistsError:
                n += 1
    finally:
        os.unlink(tmp)


def _add(lst: list, value):
    if value and value not in lst:
        lst.append(value)


def record_attempt(record: dict, prompt: str, system_prompt: str | None) -> Path | None:
    """Write one attempt's record into the bound run's calls/ folder.
    Returns its path; None outside a run or when the write failed."""
    run = _RUN.get()
    if run is None:
        return None
    try:
        values = _secret_values()
        found = 0

        def clean(text):
            nonlocal found
            text, k = redact(text, values)
            found += k
            return text

        run.calls_dir.mkdir(parents=True, exist_ok=True)
        rec = dict(record)
        rec["run_id"] = run.run_id
        rec["cli"] = cli_info()
        if system_prompt is not None:
            text = clean(system_prompt)
            digest = _sha256(text)
            name = f"system_{digest[:12]}.txt"
            if name not in run.system_files:
                target = run.calls_dir / name
                if not target.exists():
                    tmp = target.with_name(f".tmp_{name}")
                    tmp.write_text(text, encoding="utf-8")
                    tmp.replace(target)
                run.system_files.add(name)
            rec["system_prompt"] = {"file": name, "sha256": digest, "chars": len(text)}
        else:
            rec["system_prompt"] = None
        rec["prompt"] = clean(prompt)
        rec["prompt_sha256"] = _sha256(rec["prompt"])
        rec["stdout"] = clean(rec.get("stdout"))
        rec["stderr"] = clean(rec.get("stderr"))
        rec["redactions"] = found

        n = run.next_n or _first_free_n(run.calls_dir)
        path, n = _write_new(run.calls_dir, n, rec.get("label") or "call",
                             json.dumps(rec, indent=1, ensure_ascii=False))
        run.next_n = n + 1

        s = run.summary
        s["attempts"] += 1
        s["redactions"] += found
        _add(s["models_requested"], rec.get("model_requested"))
        for m in rec.get("models_reported") or []:
            _add(s["models_reported"], m)
        _add(s["efforts"], rec.get("effort"))
        _add(s["cli_versions"], rec["cli"].get("version"))
        return path
    except Exception as e:  # noqa: BLE001 — a lost record must never stop the run
        run.summary["write_errors"] += 1
        if run.summary["write_errors"] == 1:
            print(f"  ⚠ call record not written (the run goes on): {type(e).__name__}: {e}")
        return None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
