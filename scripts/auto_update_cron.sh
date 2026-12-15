#!/usr/bin/env bash
# ==============================================================================
# RAHUUL_RADAR — Disabled Auto-Update Cron Wrapper (Stage-12C)
# ==============================================================================
# Automatic deployment is permanently disabled and fails closed.
# Even if restored in crontab, this script will NOT fetch, merge, install
# packages, restart services, or deploy anything.
# Use manual approval instead:
#   bash scripts/deploy_approved.sh <40-char-approved-sha>
# ==============================================================================
set -euo pipefail

WORK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "$WORK_DIR/logs"
LOG_FILE="$WORK_DIR/logs/auto_update.log"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [DISABLED] Automatic deployment is disabled (Stage-12C fail-closed). Use scripts/deploy_approved.sh <40-char-sha> manually." | tee -a "$LOG_FILE" >&2
exit 1
