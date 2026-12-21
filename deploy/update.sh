#!/usr/bin/env bash
# deploy/update.sh — Push code, build, rolling restart
# ─────────────────────────────────────────────────────
# Builds the new image BEFORE stopping the old container
# so downtime is just the container restart (~5s).
#
# Usage:
#   ./deploy/update.sh              # standard deploy
#   ./deploy/update.sh --no-cache   # force full rebuild
#   ./deploy/update.sh --logs       # deploy then tail logs
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
source "$SCRIPT_DIR/.droplet" 2>/dev/null || { echo "❌ Run create_droplet.sh first"; exit 1; }

NO_CACHE=""
TAIL_LOGS=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        --no-cache) NO_CACHE="--no-cache"; shift ;;
        --logs)     TAIL_LOGS=true; shift ;;
        *) echo "Unknown: $1"; exit 1 ;;
    esac
done

SSH="ssh -o StrictHostKeyChecking=no"

echo "═══════════════════════════════════════════"
echo "  Deploying to $DROPLET_IP"
echo "═══════════════════════════════════════════"

# ── 1. Sync code ──
echo "→ Syncing code..."
rsync -az --delete \
    --exclude='venv' --exclude='__pycache__' --exclude='_cache/*.png' \
    --exclude='_store' --exclude='_history' --exclude='.env' \
    --exclude='deploy/.droplet' --exclude='.git' \
    -e "$SSH" \
    "$PROJECT_DIR/" "root@$DROPLET_IP:/opt/trading/"

$SSH "root@$DROPLET_IP" "chown -R trader:trader /opt/trading"

# ── 2. Build new image (container stays running during build) ──
echo "→ Building new image${NO_CACHE:+ (no cache)}..."
$SSH "root@$DROPLET_IP" "cd /opt/trading && docker compose build $NO_CACHE"

# ── 3. Rolling restart (new container replaces old) ──
echo "→ Restarting container..."
$SSH "root@$DROPLET_IP" "cd /opt/trading && docker compose up -d --force-recreate --remove-orphans"

# ── 4. Wait for health ──
echo "→ Waiting for health check..."
for i in $(seq 1 20); do
    if $SSH "root@$DROPLET_IP" "curl -sf http://localhost:8080/health >/dev/null 2>&1"; then
        echo "  ✓ Container healthy"
        break
    fi
    if [ "$i" -eq 20 ]; then
        echo "  ⚠ Health check didn't pass in 60s — check logs"
        $SSH "root@$DROPLET_IP" "cd /opt/trading && docker compose logs --tail 20"
        exit 1
    fi
    sleep 3
done

# ── 5. Cleanup dangling images ──
echo "→ Cleaning up old images..."
$SSH "root@$DROPLET_IP" "docker image prune -f --filter 'until=24h' 2>/dev/null || true"

echo ""
echo "═══════════════════════════════════════════"
echo "  ✓ Deploy complete"
echo "═══════════════════════════════════════════"

if $TAIL_LOGS; then
    echo "→ Tailing logs (Ctrl+C to stop)..."
    $SSH "root@$DROPLET_IP" "cd /opt/trading && docker compose logs -f --tail 30"
fi