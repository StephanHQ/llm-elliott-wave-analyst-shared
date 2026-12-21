"""
src/log_rotation.py — rotate the store's operational logs
──────────────────────────────────────────────────────────

Called by the production loop (main.py start, scheduler.py) on startup and
every 6 hours. It keeps the store's two operational logs, _cost_log.jsonl and
_confirm_log.jsonl, from growing without end: past MAX_LOG_SIZE_MB a log is
compressed, and the oldest of MAX_ROTATED_FILES copies is deleted.

The record is never touched: the run outputs and archived cascade files in
_history/<SYMBOL>/, and each market's trades.jsonl. The scorer reads every
signal from trades.jsonl and the issue time of older rows from the run
outputs, and a run output holds what its run produced. Until 18 Dec 2026
this module deleted run outputs older than 90 days and rotated a market's
trades.jsonl away past 10 MB (test_log_rotation.py).
"""

import gzip
import shutil
from pathlib import Path

from .config import STORE_DIR

# ── Tunables ──
MAX_LOG_SIZE_MB = 5         # Rotate an operational log when it exceeds this
MAX_ROTATED_FILES = 3       # Keep N compressed rotations per log


def rotate_jsonl(path: Path, max_mb: float = MAX_LOG_SIZE_MB):
    """Rotate a JSONL file: current → .1.gz → .2.gz → .3.gz (then delete)."""
    if not path.exists():
        return

    size_mb = path.stat().st_size / (1024 * 1024)
    if size_mb < max_mb:
        return

    # Shift existing rotations up
    for i in range(MAX_ROTATED_FILES, 0, -1):
        src = path.parent / f"{path.stem}.{i}.gz"
        if not src.exists():
            continue
        if i >= MAX_ROTATED_FILES:
            src.unlink()
        else:
            dst = path.parent / f"{path.stem}.{i + 1}.gz"
            shutil.move(str(src), str(dst))

    # Compress current → .1.gz
    gz_path = path.parent / f"{path.stem}.1.gz"
    with open(path, "rb") as f_in, gzip.open(gz_path, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)

    # Truncate current file (keep the path alive for appenders)
    path.write_text("")
    print(f"  📦 Rotated {path.name} ({size_mb:.1f} MB → compressed)")


def run_maintenance():
    """
    Rotate the store's operational logs, never the record (see above).
    Safe to call often: nothing happens until a log passes its size.
    """
    print(f"\n🔧 Running log maintenance...")

    for name in ("_cost_log.jsonl", "_confirm_log.jsonl"):
        rotate_jsonl(STORE_DIR / name)

    print(f"  ✓ Maintenance complete")
