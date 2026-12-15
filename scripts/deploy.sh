#!/usr/bin/env bash
# ==============================================================================
# RAHUUL_RADAR — Legacy deploy.sh (Fail-Closed Wrapper, Stage-12C)
# ==============================================================================
# Legacy Docker Compose + origin/main deployment is disabled and incompatible
# with the systemd + venv + SQLite Production topology.
# Use: bash scripts/deploy_approved.sh <40-char-approved-sha>
# ==============================================================================
set -euo pipefail

echo "[ERROR] scripts/deploy.sh (Docker / origin/main) is disabled." >&2
echo "Use the approved manual deployment script instead:" >&2
echo "  bash scripts/deploy_approved.sh <40-char-approved-sha>" >&2
exit 1
