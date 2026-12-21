"""
src/filelock.py — File locking for concurrent JSON read/write
─────────────────────────────────────────────────────────────

Prevents corruption when the analysis loop and confirmation loop
both read/write the same JSON files (BTC.json, _confirm_state.json).

Uses fcntl.flock (POSIX) — works on Linux/macOS, not Windows.
"""

import fcntl
import json
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def locked_read_write(path: Path):
    """
    Exclusive lock: read JSON, mutate, write back.

    Usage:
        with locked_read_write(some_path) as (data, save):
            data["key"] = "value"
            save(data)
    """
    path.parent.mkdir(parents=True, exist_ok=True)

    if not path.exists():
        path.write_text("{}")

    with open(path, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            content = f.read()
            data = json.loads(content) if content.strip() else {}

            def save(new_data):
                f.seek(0)
                f.truncate()
                json.dump(new_data, f, indent=2)
                f.flush()

            yield data, save
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


@contextmanager
def locked_read(path: Path):
    """
    Shared lock: read-only access, blocks exclusive writers.

    Usage:
        with locked_read(some_path) as data:
            print(data)
    """
    if not path.exists():
        yield {}
        return

    with open(path, "r") as f:
        fcntl.flock(f, fcntl.LOCK_SH)
        try:
            content = f.read()
            yield json.loads(content) if content.strip() else {}
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def locked_append_jsonl(path: Path, entry: dict):
    """Append a single JSON line with exclusive lock (for log files)."""
    path.parent.mkdir(parents=True, exist_ok=True)

    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(json.dumps(entry) + "\n")
            f.flush()
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def locked_write_json(path: Path, data: dict):
    """Atomic-ish JSON write with exclusive lock."""
    path.parent.mkdir(parents=True, exist_ok=True)

    # Write to temp, then rename (atomic on same filesystem)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            json.dump(data, f, indent=2)
            f.flush()
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)

    tmp.rename(path)