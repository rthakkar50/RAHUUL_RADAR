#!/usr/bin/env bash
# ==============================================================================
# RAHUUL_RADAR — Stage-12C Safe Manual Approved Deployment Script
# ==============================================================================
# Topology: Ubuntu VPS | systemd (rahuul_radar.service) | venv | SQLite | dev
# Usage:    bash scripts/deploy_approved.sh <40-char-sha> [--allow-deps]
# ==============================================================================
set -eo pipefail

WORK_DIR="${WORK_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$WORK_DIR"

mkdir -p "$WORK_DIR/logs"
LOG_FILE="${DEPLOY_LOG_FILE:-$WORK_DIR/logs/deploy_approved.log}"
LOCK_FILE="${DEPLOY_LOCK_FILE:-/tmp/rahuul_radar_deploy.lock}"
INTERVENTION_FILE="$WORK_DIR/logs/deploy_intervention_required"

log_msg() {
    local msg="[$(date -u +%Y-%m-%dT%H:%M:%SZ)] $1"
    echo "$msg"
    echo "$msg" >> "$LOG_FILE"
}

# 0. Fail closed if prior failed deployment requires manual intervention
if [ -f "$INTERVENTION_FILE" ]; then
    log_msg "[ERROR] Manual intervention flag exists ($INTERVENTION_FILE). Resolve and remove it before deploying."
    exit 1
fi

# 1. Parse and validate explicit 40-character commit SHA
TARGET_SHA="${1:-}"
ALLOW_DEPS=0
if [ "${2:-}" = "--allow-deps" ]; then
    ALLOW_DEPS=1
elif [ -n "${2:-}" ]; then
    log_msg "[ERROR] Unknown argument: $2"
    exit 1
fi

if ! echo "$TARGET_SHA" | grep -Eq '^[0-9a-fA-F]{40}$'; then
    log_msg "[ERROR] Explicit 40-character commit SHA is required. Usage: $0 <40-char-sha> [--allow-deps]"
    exit 1
fi
TARGET_SHA=$(echo "$TARGET_SHA" | tr '[:upper:]' '[:lower:]')

# 2. Prevent concurrent deployments
if command -v flock >/dev/null 2>&1; then
    exec 201>"$LOCK_FILE"
    if ! flock -n 201; then
        log_msg "[ERROR] Another deployment is already in progress. Aborting."
        exit 1
    fi
else
    LOCK_DIR="${LOCK_FILE}.lockdir"
    if ! mkdir "$LOCK_DIR" 2>/dev/null; then
        log_msg "[ERROR] Another deployment is already in progress (lockdir). Aborting."
        exit 1
    fi
    trap 'rmdir "$LOCK_DIR" 2>/dev/null' EXIT INT TERM
fi

# 3. Verify branch is 'dev' (never detached HEAD or main)
CURRENT_BRANCH=$(git symbolic-ref --short -q HEAD || echo "")
if [ "$CURRENT_BRANCH" != "dev" ]; then
    log_msg "[ERROR] Active branch is '$CURRENT_BRANCH', expected 'dev'. Aborting."
    exit 1
fi

# 4. Detect Python venv
VENV_DIR="$WORK_DIR/venv"
if [ ! -d "$VENV_DIR" ] && [ -d "$WORK_DIR/.venv" ]; then
    VENV_DIR="$WORK_DIR/.venv"
fi
VENV_PYTHON="${VENV_PYTHON:-$VENV_DIR/bin/python}"
if [ ! -x "$VENV_PYTHON" ]; then
    log_msg "[ERROR] Python virtual environment not found at '$VENV_PYTHON'. Aborting."
    exit 1
fi

# 5. Fetch origin/dev and verify approved SHA matches remote target
if ! git fetch origin dev >> "$LOG_FILE" 2>&1; then
    log_msg "[ERROR] git fetch origin dev failed. Aborting."
    exit 1
fi

LOCAL_HASH=$(git rev-parse HEAD)
REMOTE_HASH=$(git rev-parse origin/dev)

if [ "$TARGET_SHA" != "$REMOTE_HASH" ]; then
    log_msg "[ERROR] Approved SHA ($TARGET_SHA) does not match origin/dev ($REMOTE_HASH). Aborting."
    exit 1
fi

if [ "$LOCAL_HASH" = "$TARGET_SHA" ]; then
    log_msg "[INFO] Repository is already at approved SHA $TARGET_SHA. Nothing to deploy."
    exit 0
fi

# 6. Verify fast-forward ancestry
if ! git merge-base --is-ancestor "$LOCAL_HASH" "$TARGET_SHA"; then
    log_msg "[ERROR] Remote target $TARGET_SHA is not a fast-forward descendant of $LOCAL_HASH (diverged). Aborting."
    exit 1
fi

# 7. Conflict detection against local modified/untracked files
INCOMING_FILES=$(git diff --name-only "$LOCAL_HASH" "$TARGET_SHA")
LOCAL_MODIFIED=$(git diff --name-only)
LOCAL_UNTRACKED=$(git ls-files --others --exclude-standard)

for f in $INCOMING_FILES; do
    if echo "$LOCAL_MODIFIED" | grep -qx "$f" || echo "$LOCAL_UNTRACKED" | grep -qx "$f"; then
        log_msg "[ERROR] Incoming file '$f' conflicts with local modified/untracked file. Aborting."
        exit 1
    fi
done

# 8. Classify incoming changes (backend restart vs non-backend vs deps vs unknown)
NEEDS_BACKEND_RESTART=0
CHANGED_PY_FILES=""

for f in $INCOMING_FILES; do
    case "$f" in
        requirements_server.txt|requirements.txt)
            if [ "$ALLOW_DEPS" -ne 1 ]; then
                log_msg "[ERROR] Dependency file '$f' changed. Separate approval (--allow-deps) required. Never running pip automatically."
                exit 1
            fi
            NEEDS_BACKEND_RESTART=1
            ;;
        mobile/*|tests/*|docs/*|*.md|scripts/auto_update_cron.sh|scripts/deploy.sh|scripts/rollback.sh|scripts/deploy_approved.sh|.gitignore)
            ;;
        api/*|application/*|core/*|broker/*|config/*|data_pipeline/*|database/*|execution/*|journal/*|live_trading/*|market/*|option_chain/*|options/*|paper_trading/*|portfolio/*|providers/*|ranking/*|risk/*|scanner/*|sectors/*|strategy/*|telegram/*|utils/*|main.py|telegram_controller.py)
            NEEDS_BACKEND_RESTART=1
            if echo "$f" | grep -Eq '\.py$'; then
                CHANGED_PY_FILES="$CHANGED_PY_FILES $f"
            fi
            ;;
        *)
            log_msg "[ERROR] Unknown or ambiguous path '$f' in incoming diff. Stopping for manual review."
            exit 1
            ;;
    esac
done

# 9. Pre-deployment verified SQLite backups (no cp, read-only source, integrity + manifest)
BACKUP_BASE="${BACKUP_BASE:-$WORK_DIR/backups}"
mkdir -p "$BACKUP_BASE"
TS=$(date -u +%Y%m%dT%H%M%SZ)
BACKUP_DIR="$BACKUP_BASE/deploy_${TS}_$$"
if [ -e "$BACKUP_DIR" ]; then
    log_msg "[ERROR] Backup directory already exists: $BACKUP_DIR. Aborting."
    exit 1
fi
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

log_msg "[INFO] Creating verified SQLite backups in $BACKUP_DIR..."
set +e
BACKUP_OUTPUT=$(WORK_DIR="$WORK_DIR" BACKUP_DIR="$BACKUP_DIR" TS="$TS" "$VENV_PYTHON" - << 'PYEOF' 2>&1
import hashlib
import os
import sqlite3
import sys

work_dir = os.environ["WORK_DIR"]
backup_dir = os.environ["BACKUP_DIR"]
ts = os.environ["TS"]
targets = ["data/radar.db", "data/paper_trading.db", "data/risk_state.db"]
manifest = [f"Stage-12C Pre-Deploy Backup Manifest", f"Timestamp (UTC): {ts}", ""]

for rel in targets:
    src = os.path.join(work_dir, rel)
    if not os.path.exists(src):
        sys.exit(f"Missing required database: {src}")
    name = os.path.basename(rel)
    dst = os.path.join(backup_dir, name)
    if os.path.exists(dst):
        sys.exit(f"Refusing to overwrite existing backup: {dst}")

    src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(dst)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    os.chmod(dst, 0o600)

    ro = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
    try:
        integrity = ro.execute("PRAGMA integrity_check;").fetchone()[0]
        if integrity != "ok":
            sys.exit(f"Backup integrity check failed for {dst}: {integrity}")
        tables = ro.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        pages = ro.execute("PRAGMA page_count;").fetchone()[0]
    finally:
        ro.close()

    size = os.path.getsize(dst)
    h = hashlib.sha256()
    with open(dst, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    digest = h.hexdigest()

    manifest.extend([
        f"Source: {src}",
        f"Backup: {name}",
        f"Size: {size}",
        f"SHA-256: {digest}",
        f"Integrity: {integrity}",
        f"Tables: {tables}",
        f"Pages: {pages}",
        "",
    ])

manifest_path = os.path.join(backup_dir, "BACKUP_MANIFEST.txt")
with open(manifest_path, "w", encoding="utf-8") as mf:
    mf.write("\n".join(manifest))
os.chmod(manifest_path, 0o600)
print(f"BACKUP_VERIFIED:{len(targets)}")
PYEOF
)
BACKUP_RC=$?
set -e

if [ "$BACKUP_RC" -ne 0 ]; then
    log_msg "[ERROR] Pre-deployment SQLite backup failed ($BACKUP_OUTPUT). Deployment aborted before git merge."
    exit 1
fi
log_msg "[INFO] SQLite backup verified ($BACKUP_OUTPUT)."

# 10. Perform approved fast-forward merge
if ! git merge --ff-only "$TARGET_SHA" >> "$LOG_FILE" 2>&1; then
    log_msg "[ERROR] git merge --ff-only $TARGET_SHA failed. Aborting."
    exit 1
fi
log_msg "[INFO] Fast-forwarded dev: $LOCAL_HASH -> $TARGET_SHA"

# 11. Skip restart if no backend runtime files changed
if [ "$NEEDS_BACKEND_RESTART" -eq 0 ]; then
    log_msg "[INFO] Mobile/docs/test-only update. Skipping rahuul_radar.service restart."
    exit 0
fi

# 12. Syntax check changed backend Python files
for pyf in $CHANGED_PY_FILES; do
    if [ -f "$pyf" ]; then
        if ! "$VENV_PYTHON" -m py_compile "$pyf" >> "$LOG_FILE" 2>&1; then
            log_msg "[ERROR] py_compile failed for $pyf. Manual intervention required (prev=$LOCAL_HASH, backup=$BACKUP_DIR)."
            printf "PREV_SHA=%s\nFAILED_SHA=%s\nBACKUP_DIR=%s\nREASON=py_compile_failed\n" "$LOCAL_HASH" "$TARGET_SHA" "$BACKUP_DIR" > "$INTERVENTION_FILE"
            exit 1
        fi
    fi
done

# 13. Restart only rahuul_radar.service (never Nginx)
SYSTEMCTL_CMD="${SYSTEMCTL_CMD:-sudo -n systemctl}"
SERVICE_NAME="${SERVICE_NAME:-rahuul_radar.service}"

log_msg "[INFO] Restarting $SERVICE_NAME..."
if ! $SYSTEMCTL_CMD restart "$SERVICE_NAME" >> "$LOG_FILE" 2>&1; then
    log_msg "[ERROR] Failed to restart $SERVICE_NAME. Manual intervention required (prev=$LOCAL_HASH, backup=$BACKUP_DIR)."
    printf "PREV_SHA=%s\nFAILED_SHA=%s\nBACKUP_DIR=%s\nREASON=restart_failed\n" "$LOCAL_HASH" "$TARGET_SHA" "$BACKUP_DIR" > "$INTERVENTION_FILE"
    exit 1
fi

if ! $SYSTEMCTL_CMD is-active --quiet "$SERVICE_NAME" >> "$LOG_FILE" 2>&1; then
    log_msg "[ERROR] $SERVICE_NAME not active after restart. Manual intervention required (prev=$LOCAL_HASH)."
    printf "PREV_SHA=%s\nFAILED_SHA=%s\nBACKUP_DIR=%s\nREASON=service_inactive\n" "$LOCAL_HASH" "$TARGET_SHA" "$BACKUP_DIR" > "$INTERVENTION_FILE"
    exit 1
fi

# 14. Verify local (and optional public) health endpoints
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8000/api/v1/health}"
PUBLIC_HEALTH_URL="${PUBLIC_HEALTH_URL:-}"
HEALTH_POLL_ATTEMPTS="${HEALTH_POLL_ATTEMPTS:-6}"
HEALTH_POLL_INTERVAL="${HEALTH_POLL_INTERVAL:-2}"
HEALTH_PASSED=0

for i in $(seq 1 "$HEALTH_POLL_ATTEMPTS"); do
    sleep "$HEALTH_POLL_INTERVAL"
    HEALTH_RESP=$(curl -s -m 5 "$HEALTH_URL" || echo "")
    if echo "$HEALTH_RESP" | grep -q '"status":"online"'; then
        HEALTH_PASSED=1
        break
    fi
done

if [ "$HEALTH_PASSED" -ne 1 ]; then
    log_msg "[ERROR] Local health check failed on $HEALTH_URL. Databases preserved; manual intervention required (prev=$LOCAL_HASH, backup=$BACKUP_DIR)."
    printf "PREV_SHA=%s\nFAILED_SHA=%s\nBACKUP_DIR=%s\nREASON=health_check_failed\n" "$LOCAL_HASH" "$TARGET_SHA" "$BACKUP_DIR" > "$INTERVENTION_FILE"
    exit 1
fi

if [ -n "$PUBLIC_HEALTH_URL" ]; then
    PUB_RESP=$(curl -s -m 5 "$PUBLIC_HEALTH_URL" || echo "")
    if ! echo "$PUB_RESP" | grep -q '"status":"online"'; then
        log_msg "[ERROR] Public health check failed on $PUBLIC_HEALTH_URL. Manual intervention required (prev=$LOCAL_HASH)."
        printf "PREV_SHA=%s\nFAILED_SHA=%s\nBACKUP_DIR=%s\nREASON=public_health_failed\n" "$LOCAL_HASH" "$TARGET_SHA" "$BACKUP_DIR" > "$INTERVENTION_FILE"
        exit 1
    fi
fi

# 15. Inspect recent service logs (non-fatal)
JOURNALCTL_CMD="${JOURNALCTL_CMD:-journalctl}"
if command -v "$JOURNALCTL_CMD" >/dev/null 2>&1; then
    $JOURNALCTL_CMD -u "$SERVICE_NAME" -n 20 --no-pager >> "$LOG_FILE" 2>&1 || true
fi

log_msg "[SUCCESS] Approved deployment of $TARGET_SHA completed and verified healthy."
exit 0
