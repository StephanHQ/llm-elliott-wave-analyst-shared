#!/usr/bin/env bash
# deploy/create_droplet.sh — Provision $4/mo droplet with cloud-init
# ──────────────────────────────────────────────────────────────────
# Prerequisites: doctl auth init
# Usage:
#   ./deploy/create_droplet.sh
#   ./deploy/create_droplet.sh --region fra1 --name my-bot
set -euo pipefail

DROPLET_NAME="trading-bot"
REGION="fra1"
SIZE="s-1vcpu-512mb-10gb"    # $4/mo
IMAGE="ubuntu-24-04-x64"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --region) REGION="$2"; shift 2 ;;
        --name)   DROPLET_NAME="$2"; shift 2 ;;
        *) echo "Unknown: $1"; exit 1 ;;
    esac
done

# Verify doctl
command -v doctl &>/dev/null || { echo "❌ Install doctl first"; exit 1; }

# Get SSH keys
SSH_KEYS=$(doctl compute ssh-key list --format ID --no-header | head -3 | tr '\n' ',' | sed 's/,$//')
[ -z "$SSH_KEYS" ] && { echo "❌ No SSH keys. Run: doctl compute ssh-key import"; exit 1; }

echo "Creating: $DROPLET_NAME ($SIZE) in $REGION..."

doctl compute droplet create "$DROPLET_NAME" \
    --size "$SIZE" \
    --image "$IMAGE" \
    --region "$REGION" \
    --ssh-keys "$SSH_KEYS" \
    --user-data-file "$SCRIPT_DIR/cloud-init.yml" \
    --enable-monitoring \
    --tag-names "trading,production" \
    --wait

sleep 5
IP=$(doctl compute droplet list --format Name,PublicIPv4 --no-header | grep "$DROPLET_NAME" | awk '{print $2}')
echo "✓ Droplet: $IP"

# Wait for cloud-init
echo "Waiting for cloud-init (2-3 min)..."
for i in $(seq 1 60); do
    if ssh -o StrictHostKeyChecking=no "root@$IP" "test -f /opt/trading/.cloud-init-done" 2>/dev/null; then
        echo "✓ Cloud-init done"
        break
    fi
    if [ "$i" -eq 60 ]; then
        echo "⚠ Cloud-init taking long — check: ssh root@$IP 'tail /var/log/cloud-init-output.log'"
    fi
    sleep 5
done

# Upload project
echo "Uploading project..."
rsync -az --exclude='venv' --exclude='__pycache__' --exclude='_cache/*.png' \
    --exclude='.env' --exclude='deploy/.droplet' --exclude='.git' \
    -e "ssh -o StrictHostKeyChecking=no" \
    "$PROJECT_DIR/" "root@$IP:/opt/trading/"

ssh "root@$IP" "chown -R trader:trader /opt/trading"

# Make deploy scripts executable
ssh "root@$IP" "chmod +x /opt/trading/deploy/*.sh"

# Save connection info
cat > "$SCRIPT_DIR/.droplet" << EOF
DROPLET_NAME=$DROPLET_NAME
DROPLET_IP=$IP
REGION=$REGION
SIZE=$SIZE
CREATED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF

echo ""
echo "═══════════════════════════════════════════"
echo "  ✓ Droplet ready: $IP"
echo "═══════════════════════════════════════════"
echo ""
echo "  SETUP STEPS:"
echo ""
echo "  1. SSH in:"
echo "     ssh root@$IP"
echo ""
echo "  2. Create .env from template:"
echo "     cp /opt/trading/.env.template /opt/trading/.env"
echo "     chmod 600 /opt/trading/.env"
echo "     nano /opt/trading/.env"
echo ""
echo "  3. Build & start:"
echo "     cd /opt/trading && docker compose up -d --build"
echo ""
echo "  4. Verify:"
echo "     docker compose logs -f"
echo "     curl -s localhost:8080/health | jq"
echo ""
echo "  5. (Optional) Create DO Space for backups:"
echo "     doctl serverless namespaces create trading-backups"
echo "     # Add DO_SPACES_* vars to .env"
echo ""
echo "  ONGOING:"
echo "     ./deploy/update.sh          # push code updates"
echo "     ./deploy/backup.sh --list   # check backups"
echo "     ssh root@$IP 'curl -s localhost:8080/health | jq'"
echo ""