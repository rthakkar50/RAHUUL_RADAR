# RAHUUL_RADAR — Telegram Bot Production Deployment Runbook

> **Status:** Local preparation document only. Do NOT execute production steps without explicit owner authorization. Never store secrets in this file or in Git.

---

## 1. Pre-Deployment Code Backup (Phase P4 — Production)
*Requires owner authorization on `rahuul-radar` (`/var/www/RAHUUL_RADAR`):*
```bash
mkdir -p /var/www/RAHUUL_RADAR/backups/telegram_pre_deploy
cp -a /var/www/RAHUUL_RADAR/telegram_controller.py /var/www/RAHUUL_RADAR/backups/telegram_pre_deploy/
cp -a /var/www/RAHUUL_RADAR/core/telegram_service.py /var/www/RAHUUL_RADAR/backups/telegram_pre_deploy/
cp -a /var/www/RAHUUL_RADAR/core/telegram_intelligence.py /var/www/RAHUUL_RADAR/backups/telegram_pre_deploy/
```

## 2. P3.3 Authoritative Fail-Closed Backup & `.env` Permissions (Owner-Only on `rahuul-radar`)
> **Boundary:** Local tests do **not** constitute production verification. Completing P3.3 configures credentials only and **does not authorize P4 deployment automatically**.

### Stop Conditions
Stop immediately without modifying `.env` or permissions if:
- `BACKUP_DIR` already exists (inspect and obtain explicit owner approval first).
- Source `.env` or `config.json` is missing or a symlink.
- Either backup fails regular/non-symlink/non-empty/`opc:opc`/`0600` checks.
- `getMe` or `getWebhookInfo` fails, or a webhook URL is configured (`YES`).

```bash
set -euo pipefail
umask 077

ENV_FILE="/var/www/RAHUUL_RADAR/.env"
CFG_FILE="/var/www/RAHUUL_RADAR/config.json"
BACKUP_DIR="/var/www/RAHUUL_RADAR/backups/telegram_pre_deploy"

if [ -e "$BACKUP_DIR" ] || [ -L "$BACKUP_DIR" ]; then
  echo "BACKUP_DIR ALREADY EXISTS: $BACKUP_DIR — not modifying ownership or permissions."
  [ -e "$BACKUP_DIR/.env.bak" ] || [ -L "$BACKUP_DIR/.env.bak" ] && echo "Found existing .env.bak" || echo "No .env.bak present"
  [ -e "$BACKUP_DIR/config.json.bak" ] || [ -L "$BACKUP_DIR/config.json.bak" ] && echo "Found existing config.json.bak" || echo "No config.json.bak present"
  echo "Stopping: explicit owner approval required before any modification."
  exit 1
fi

mkdir "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
chown opc:opc "$BACKUP_DIR"

[ -d "$BACKUP_DIR" ] && [ ! -L "$BACKUP_DIR" ] || { echo "BACKUP DIR CHECK FAILED"; exit 1; }
[ "$(stat -c '%U:%G' "$BACKUP_DIR")" = "opc:opc" ] || { echo "BACKUP DIR OWNER CHECK FAILED"; exit 1; }
[ "$(stat -c '%a' "$BACKUP_DIR")" = "700" ] || { echo "BACKUP DIR MODE CHECK FAILED"; exit 1; }

[ -f "$ENV_FILE" ] && [ ! -L "$ENV_FILE" ] && [ -r "$ENV_FILE" ] || { echo "SOURCE CHECK FAILED: .env"; exit 1; }
[ -f "$CFG_FILE" ] && [ ! -L "$CFG_FILE" ] && [ -r "$CFG_FILE" ] || { echo "SOURCE CHECK FAILED: config.json"; exit 1; }

cp -p "$ENV_FILE" "$BACKUP_DIR/.env.bak"
cp -p "$CFG_FILE" "$BACKUP_DIR/config.json.bak"
chmod 600 "$BACKUP_DIR/.env.bak" "$BACKUP_DIR/config.json.bak"
chown opc:opc "$BACKUP_DIR/.env.bak" "$BACKUP_DIR/config.json.bak"

for bf in "$BACKUP_DIR/.env.bak" "$BACKUP_DIR/config.json.bak"; do
  [ -f "$bf" ] && [ ! -L "$bf" ] && [ -s "$bf" ] || { echo "BACKUP FILE CHECK FAILED: $bf"; exit 1; }
  [ "$(stat -c '%U:%G' "$bf")" = "opc:opc" ] || { echo "BACKUP OWNER CHECK FAILED: $bf"; exit 1; }
  [ "$(stat -c '%a' "$bf")" = "600" ] || { echo "BACKUP MODE CHECK FAILED: $bf"; exit 1; }
done
echo "Backup directory (opc:opc, 0700) and backups (regular, non-symlink, non-empty, opc:opc, 0600) verified."

chmod 600 "$ENV_FILE"
chown opc:opc "$ENV_FILE"
stat -c "%a %U:%G %n" "$ENV_FILE"
```

## 3. P3.3 Authoritative Hidden Credential Entry & Pre-Verification (Owner-Only on `rahuul-radar`)
*Uses hidden `getpass` input, preserves unrelated `.env` entries in `/var/www/RAHUUL_RADAR/.env`, keeps `RADAR_API_KEY` in `/etc/rahuul-radar/ws.env`, and verifies `getMe` + empty `getWebhookInfo` before touching `.env`. `rahuul_telegram.service` loads `/var/www/RAHUUL_RADAR/.env` directly as a required `EnvironmentFile` (no manual secret copy to `/etc/rahuul-radar/telegram.env` is required), and requires `opc:opc` ownership with `0600` permissions. Note: Chat ID format validation checks syntax only and does NOT prove owner authorization. Verify the exact Production directory casing (`/var/www/RAHUUL_RADAR` vs. `/var/www/rahuul_radar` in `rahuul_radar.service`) on the target host before any deployment.*
```bash
/var/www/RAHUUL_RADAR/venv/bin/python /var/www/RAHUUL_RADAR/scripts/p33_owner_telegram_config.py
```

### Expected Sanitized Output
```text
TELEGRAM_BOT_TOKEN: VALID FORMAT
TELEGRAM_CHAT_ID: VALID FORMAT
getMe: PASS
getWebhookInfo: PASS
Webhook configured: NO
.env backup: VERIFIED
.env update: PASS
.env owner: opc:opc
.env permission: 0600
```

### Manual Owner-Approved Recovery (Never Automatic)
If `.env` update or post-replacement verification fails, restore manually with explicit owner approval:
```bash
cp -p /var/www/RAHUUL_RADAR/backups/telegram_pre_deploy/.env.bak /var/www/RAHUUL_RADAR/.env
chmod 600 /var/www/RAHUUL_RADAR/.env
chown opc:opc /var/www/RAHUUL_RADAR/.env
stat -c "%a %U:%G %n" /var/www/RAHUUL_RADAR/.env
```

## 4. Code Deployment Order
*Safe local pre-check (run locally first):*
```bash
.venv/bin/python -m py_compile telegram_controller.py core/telegram_service.py core/telegram_intelligence.py
PYTHONPATH=. .venv/bin/pytest tests/test_telegram_*.py tests/test_step172_*.py tests/test_step174_*.py tests/test_step179_*.py -q
```
*Production copy (owner-authorized):*
Deploy:
1. `core/telegram_service.py`
2. `core/telegram_intelligence.py`
3. `telegram_controller.py`
4. `ops/systemd/rahuul_telegram.service`
5. `ops/logrotate/rahuul_telegram`

## 5. Database Backup & Verification
*Requires owner authorization (production):*
```bash
/var/www/RAHUUL_RADAR/venv/bin/python -c "
import sqlite3
src = sqlite3.connect('/var/www/RAHUUL_RADAR/data/radar.db', timeout=15)
dst = sqlite3.connect('/var/www/RAHUUL_RADAR/backups/telegram_pre_deploy/radar.db.bak')
src.backup(dst)
dst.close(); src.close()
"
```
Verify `PRAGMA integrity_check;` on the backup before starting the service. (Missing tables `telegram_alert_rate_limits`, `telegram_ws_dedup`, `telegram_scheduled_runs` auto-create on startup.)

## 6. Systemd Unit & Logrotate Installation
*Requires owner/sudo authorization (production):*
```bash
sudo cp /var/www/RAHUUL_RADAR/ops/systemd/rahuul_telegram.service /etc/systemd/system/rahuul_telegram.service
sudo cp /var/www/RAHUUL_RADAR/ops/logrotate/rahuul_telegram /etc/logrotate.d/rahuul_telegram
sudo chmod 644 /etc/systemd/system/rahuul_telegram.service /etc/logrotate.d/rahuul_telegram
```

## 7. `daemon-reload`
```bash
sudo systemctl daemon-reload
```

## 8. Service Enable & Start Sequence
```bash
sudo systemctl is-active rahuul_radar.service   # Must be active
sudo systemctl enable rahuul_telegram.service
sudo systemctl start rahuul_telegram.service
```

## 9. Health Verification
```bash
sudo systemctl status rahuul_telegram.service --no-pager
sudo systemctl is-active rahuul_telegram.service
```

## 10. Log Verification
```bash
tail -n 30 /var/www/RAHUUL_RADAR/logs/telegram.log
tail -n 30 /var/www/RAHUUL_RADAR/logs/telegram_error.log
tail -n 30 /var/www/RAHUUL_RADAR/logs/telegram_commands.log
tail -n 30 /var/www/RAHUUL_RADAR/logs/telegram_notifications.log
```
Confirm zero leaked tokens/keys and clean startup.

## 11. Polling Conflict Verification
- Owner-only check: verify `getWebhookInfo` returns empty `url` (`""`) and only one `telegram_controller.py` process is running (`ps aux | grep telegram_controller.py`).
- Confirm no `409 Conflict` errors in `telegram_error.log`.

## 12. WebSocket Verification
- Confirm `telegram.log` does **not** report `RADAR_API_KEY not configured` and `ws_connected` connects cleanly to `ws://127.0.0.1:8000/api/v1/ws`.

## 13. Scheduler Verification
- Verify `telegram_scheduled_runs` table exists in `data/radar.db` and respects `Asia/Kolkata` (`08:30`, `12:30`, `15:45`, Sat `10:00`) without duplicate sends across restarts.

## 14. Rollback Procedure
*Requires owner/sudo authorization (production). Keep code rollback separate from configuration rollback, and never print token or chat ID values during recovery:*
```bash
# 1. Stop and disable Telegram service (code rollback)
sudo systemctl stop rahuul_telegram.service
sudo systemctl disable rahuul_telegram.service
cp -a /var/www/RAHUUL_RADAR/backups/telegram_pre_deploy/telegram_controller.py /var/www/RAHUUL_RADAR/
cp -a /var/www/RAHUUL_RADAR/backups/telegram_pre_deploy/telegram_service.py /var/www/RAHUUL_RADAR/core/
cp -a /var/www/RAHUUL_RADAR/backups/telegram_pre_deploy/telegram_intelligence.py /var/www/RAHUUL_RADAR/core/

# 2. Optional configuration rollback (only if .env must be reverted; preserves opc:opc and 0600 without displaying secrets)
cp -p /var/www/RAHUUL_RADAR/backups/telegram_pre_deploy/.env.bak /var/www/RAHUUL_RADAR/.env
chmod 600 /var/www/RAHUUL_RADAR/.env
chown opc:opc /var/www/RAHUUL_RADAR/.env
stat -c "%a %U:%G %n" /var/www/RAHUUL_RADAR/.env
```
If database rollback is also required, restore manually only from the verified Section 5 `radar.db.bak` with explicit owner approval after confirming `PRAGMA integrity_check;`. Validate `.env` permissions (`0600`, `opc:opc`) and service unit status before any owner-approved restart. `rahuul_radar.service` remains unaffected throughout.
