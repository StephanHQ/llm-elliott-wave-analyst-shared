"""
src/health.py — Lightweight HTTP health endpoint for Docker healthcheck
────────────────────────────────────────────────────────────────────────

Runs on a daemon thread. Exposes GET /health returning JSON with:
  - scheduler status, last activity, error count
  - per-asset last analysis time
  - active signal count
  - 200 if healthy, 503 if degraded

Docker healthcheck hits this instead of checking file mtime.
"""

import json
import threading
from datetime import datetime, timezone
from http.server import HTTPServer, BaseHTTPRequestHandler

# ═══════════════════════════════════════════════════════════════
# SHARED STATE (thread-safe via lock)
# ═══════════════════════════════════════════════════════════════

_state = {
    "started_at": None,
    "last_activity": None,
    "last_analysis": {},
    "last_confirm_cycle": None,
    "consecutive_errors": 0,
    "per_asset_errors": {},
    "active_signals": 0,
    "status": "starting",
    "uptime_seconds": 0,
}
_lock = threading.Lock()


def update_health(**kwargs):
    """Update one or more health state fields (thread-safe)."""
    with _lock:
        _state.update(kwargs)
        _state["last_activity"] = datetime.now(timezone.utc).isoformat()


def get_health() -> dict:
    """Return a snapshot of current health state."""
    with _lock:
        snap = dict(_state)

    now = datetime.now(timezone.utc)

    # Compute uptime
    started = snap.get("started_at")
    if started:
        try:
            started_dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
            snap["uptime_seconds"] = round((now - started_dt).total_seconds())
        except (ValueError, TypeError):
            pass

    # Determine health
    healthy = True
    checks = {}

    # Error count check
    errs = snap.get("consecutive_errors", 0)
    if errs >= 3:
        healthy = False
        checks["consecutive_errors"] = errs

    # Idle time check
    last = snap.get("last_activity")
    if last:
        try:
            last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
            idle_min = (now - last_dt).total_seconds() / 60
            checks["idle_minutes"] = round(idle_min, 1)
            if idle_min > 30:
                healthy = False
                checks["idle_warning"] = "No activity for 30+ minutes"
        except (ValueError, TypeError):
            pass
    elif snap.get("started_at"):
        # Never had activity after start — might be normal during first cycle
        try:
            started_dt = datetime.fromisoformat(snap["started_at"].replace("Z", "+00:00"))
            since_start = (now - started_dt).total_seconds() / 60
            if since_start > 10:
                healthy = False
                checks["idle_warning"] = "No activity since startup"
        except (ValueError, TypeError):
            pass

    # Per-asset circuit breaker check
    per_asset = snap.get("per_asset_errors", {})
    tripped = {k: v for k, v in per_asset.items() if v >= 3}
    if tripped:
        checks["tripped_breakers"] = tripped

    snap["healthy"] = healthy
    snap["checks"] = checks
    snap["checked_at"] = now.isoformat()

    return snap


# ═══════════════════════════════════════════════════════════════
# HTTP SERVER
# ═══════════════════════════════════════════════════════════════

class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            health = get_health()
            status = 200 if health["healthy"] else 503
            body = json.dumps(health, indent=2).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif self.path == "/ready":
            # Simple readiness probe
            health = get_health()
            status = 200 if health.get("status") == "running" else 503
            self.send_response(status)
            self.end_headers()

        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *args):
        pass  # Suppress default request logging


def start_health_server(port: int = 8080):
    """Start the health HTTP server on a daemon thread. Returns the server instance."""
    server = HTTPServer(("0.0.0.0", port), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="health-http")
    thread.start()

    update_health(
        started_at=datetime.now(timezone.utc).isoformat(),
        status="running",
    )
    print(f"  ✓ Health server listening on :{port}")
    return server