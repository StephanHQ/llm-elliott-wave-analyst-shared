"""
src/validate_env.py — Validate required env vars before entering main loop
──────────────────────────────────────────────────────────────────────────

Fail fast on startup rather than hitting a cryptic error mid-cycle. No API
key is required — every LLM call goes through the `claude` CLI subscription
(see src/engine/cli_client.py, docs/claude_cli_auth.md), not the API.
"""

import os
import shutil
import sys


REQUIRED: list[str] = []

OPTIONAL_GROUPS = {
    "telegram": {
        "vars": ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"],
        "warning": "Telegram notifications will be disabled",
    },
    "backup": {
        "vars": ["DO_SPACES_KEY", "DO_SPACES_SECRET", "DO_SPACES_BUCKET", "DO_SPACES_REGION"],
        "warning": "Automated backups to DO Spaces will be disabled",
    },
}


def validate_env(require_telegram: bool = False) -> dict:
    """
    Check environment variables. Exits with code 1 if required vars are missing.

    Returns a dict of feature flags:
        {"telegram": True/False, "backup": True/False}
    """
    print(f"\n🔐 Validating environment...")

    # ── Required ──
    missing = [k for k in REQUIRED if not os.getenv(k)]

    if require_telegram:
        for k in OPTIONAL_GROUPS["telegram"]["vars"]:
            if not os.getenv(k):
                missing.append(k)

    if missing:
        print(f"\n  ❌ FATAL: Missing required environment variables:")
        for k in missing:
            print(f"     - {k}")
        print(f"\n  Set them in .env or export before starting.\n")
        sys.exit(1)

    # ── Sanity checks ──
    if shutil.which("claude") is None:
        print(f"\n  ❌ FATAL: `claude` CLI not found on PATH.")
        print(f"  This project calls Claude exclusively through the CLI — see docs/claude_cli_auth.md.\n")
        sys.exit(1)
    if not os.getenv("CLAUDE_CODE_OAUTH_TOKEN") and not os.getenv("HOME"):
        print(f"  ⚠ No CLAUDE_CODE_OAUTH_TOKEN set and no HOME dir detected — "
              f"the CLI may not be authenticated (see docs/claude_cli_auth.md)")

    # ── Optional groups ──
    features = {}
    for group, cfg in OPTIONAL_GROUPS.items():
        present = all(os.getenv(k) for k in cfg["vars"])
        features[group] = present
        if not present:
            print(f"  ⚠ {cfg['warning']}")

    # ── .env file permissions (Linux only) ──
    env_path = os.path.join(os.getcwd(), ".env")
    if os.path.exists(env_path):
        try:
            mode = oct(os.stat(env_path).st_mode)[-3:]
            if mode not in ("600", "400"):
                print(f"  ⚠ .env has permissions {mode} — recommend 600 (chmod 600 .env)")
        except OSError:
            pass

    print(f"  ✓ Environment validated")
    return features