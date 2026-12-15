#!/usr/bin/env bash
# ==============================================================================
# RAHUUL_RADAR — Safe Rollback Runbook Command (Stage-12C)
# ==============================================================================
# Never uses git reset --hard, git clean, docker compose, or automatic DB restore.
# Usage: bash scripts/rollback.sh <40-char-previous-sha>
# ==============================================================================
set -euo pipefail

TARGET_SHA="${1:-}"

echo "====================================================="
echo "  RAHUUL_RADAR SAFE ROLLBACK RUNBOOK (FAIL-CLOSED)"
echo "====================================================="
echo "Automatic code/DB rollback is disabled to prevent destructive Git or"
echo "unverified SQLite state overwrites."
echo ""
if [ -n "$TARGET_SHA" ]; then
    echo "Requested target SHA: $TARGET_SHA"
fi
echo "Manual recovery steps (preserve data/*.db and backups/):"
echo "  1. Inspect logs/deploy_intervention_required and journalctl -u rahuul_radar -n 50"
echo "  2. Verify target commit: git show --stat <previous-sha>"
echo "  3. Restore code without touching data/: git checkout <previous-sha> -- api application core ..."
echo "     (or create a revert commit on dev: git revert <bad-sha>)"
echo "  4. Restart only backend service: sudo systemctl restart rahuul_radar.service"
echo "  5. Verify health: curl -s http://127.0.0.1:8000/api/v1/health"
echo "  6. Only restore SQLite backups from backups/ after separate DB diagnosis & approval."
exit 1
