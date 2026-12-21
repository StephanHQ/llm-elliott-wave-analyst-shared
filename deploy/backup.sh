#!/usr/bin/env bash
# deploy/backup.sh — Backup Docker volumes to DigitalOcean Spaces
# ────────────────────────────────────────────────────────────────
# Runs via cron every 6 hours (see cloud-init.yml).
# Requires: DO_SPACES_KEY, DO_SPACES_SECRET, DO_SPACES_BUCKET, DO_SPACES_REGION
# in /opt/trading/.env
#
# Usage:
#   ./deploy/backup.sh              # full backup
#   ./deploy/backup.sh --restore    # restore latest backup
#   ./deploy/backup.sh --list       # list available backups
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
TIMESTAMP="$(date -u +%Y%m%d_%H%M%S)"
TMP_DIR="/tmp/trading-backup-${TIMESTAMP}"
MAX_BACKUPS=28  # Keep ~7 days at 4 backups/day

# ── Load env ──
if [ -f "$PROJECT_DIR/.env" ]; then
    set -a
    source "$PROJECT_DIR/.env"
    set +a
fi

SPACES_KEY="${DO_SPACES_KEY:-}"
SPACES_SECRET="${DO_SPACES_SECRET:-}"
BUCKET="${DO_SPACES_BUCKET:-trading-bot-backups}"
REGION="${DO_SPACES_REGION:-fra1}"
ENDPOINT="https://${REGION}.digitaloceanspaces.com"

# ── Validate ──
if [ -z "$SPACES_KEY" ] || [ -z "$SPACES_SECRET" ]; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ⚠ DO_SPACES_KEY/SECRET not set — skipping backup"
    exit 0
fi

# ── Configure s3cmd (ephemeral config) ──
S3CFG=$(mktemp)
trap "rm -f '$S3CFG' && rm -rf '$TMP_DIR'" EXIT

cat > "$S3CFG" <<EOF
[default]
access_key = ${SPACES_KEY}
secret_key = ${SPACES_SECRET}
host_base = ${REGION}.digitaloceanspaces.com
host_bucket = %(bucket)s.${REGION}.digitaloceanspaces.com
use_https = True
EOF

s3() { s3cmd -c "$S3CFG" "$@"; }

# ── Commands ──
case "${1:-backup}" in
    --list)
        echo "Available backups in s3://${BUCKET}/backups/:"
        s3 ls "s3://${BUCKET}/backups/" | sort
        exit 0
        ;;

    --restore)
        echo "Finding latest backup..."
        LATEST=$(s3 ls "s3://${BUCKET}/backups/" | sort | tail -1 | awk '{print $NF}')
        if [ -z "$LATEST" ]; then
            echo "❌ No backups found"
            exit 1
        fi
        echo "Restoring: $LATEST"

        mkdir -p "$TMP_DIR"
        s3 get "s3://${BUCKET}/backups/$LATEST" "$TMP_DIR/backup.tar.gz"

        echo "Stopping container..."
        cd "$PROJECT_DIR" && docker compose stop

        echo "Extracting..."
        tar xzf "$TMP_DIR/backup.tar.gz" -C /

        echo "Restarting..."
        cd "$PROJECT_DIR" && docker compose start
        echo "✓ Restore complete from $LATEST"
        exit 0
        ;;

    backup|*)
        ;;
esac

# ═══════════════════════════════════════════════════════════════
# BACKUP
# ═══════════════════════════════════════════════════════════════

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Starting backup..."
mkdir -p "$TMP_DIR"

# ── Export Docker volumes via temp container ──
ARCHIVE="trading-backup-${TIMESTAMP}.tar.gz"

docker run --rm \
    -v trading_store_data:/data/store:ro \
    -v trading_cache_data:/data/cache:ro \
    -v trading_history_data:/data/history:ro \
    -v "$TMP_DIR":/backup \
    alpine sh -c "tar czf /backup/${ARCHIVE} /data"

FILESIZE=$(du -h "$TMP_DIR/$ARCHIVE" | cut -f1)
echo "  Archive: $ARCHIVE ($FILESIZE)"

# ── Upload to Spaces ──
s3 put "$TMP_DIR/$ARCHIVE" "s3://${BUCKET}/backups/$ARCHIVE"
echo "  ✓ Uploaded to s3://${BUCKET}/backups/$ARCHIVE"

# ── Prune old backups ──
BACKUP_COUNT=$(s3 ls "s3://${BUCKET}/backups/" | wc -l)
if [ "$BACKUP_COUNT" -gt "$MAX_BACKUPS" ]; then
    DELETE_COUNT=$((BACKUP_COUNT - MAX_BACKUPS))
    echo "  Pruning $DELETE_COUNT old backup(s)..."
    s3 ls "s3://${BUCKET}/backups/" | sort | head -n "$DELETE_COUNT" | while read -r line; do
        FILE=$(echo "$line" | awk '{print $NF}')
        s3 del "s3://${BUCKET}/backups/$FILE"
        echo "    Deleted: $FILE"
    done
fi

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ✓ Backup complete ($FILESIZE)"