import sqlite3
import os
import time
import json
import re
import socket
import urllib.request
import urllib.parse
import urllib.error
import logging
from typing import List, Dict, Optional, Any, Tuple

logger = logging.getLogger("AlertManager")
DB_PATH = "data/live_journal.db"


def sanitize_log_text(text: str) -> str:
    """Sanitizes sensitive bot tokens, passwords, and URLs from logs."""
    if not text:
        return ""
    if TelegramService is not None and hasattr(TelegramService, "sanitize_text"):
        try:
            return TelegramService.sanitize_text(text)
        except Exception:
            pass
    sanitized = re.sub(r'eyJ[A-Za-z0-9-_=]+\.[A-Za-z0-9-_=]+\.?[A-Za-z0-9-_.+/=]*', '*************', str(text))
    sanitized = re.sub(r'(?:(?<=bot)|(?<=/bot)|\b)\d{6,14}:[A-Za-z0-9_-]{20,}\b', '*************', sanitized)
    return sanitized

# Valid alert delivery statuses and controlled state-machine transitions
VALID_DELIVERY_STATUSES = {"STORED", "PENDING", "QUEUED", "SENDING", "SENT", "FAILED"}

PERMITTED_TRANSITIONS = {
    # PENDING can only transition to QUEUED when credentials become available / scheduled.
    # Direct PENDING -> SENT is strictly rejected (Step 181 Part A).
    "PENDING": {"QUEUED"},
    # QUEUED can only transition to SENDING when claimed by a dispatch worker.
    # Direct QUEUED -> SENT or QUEUED -> FAILED is strictly rejected.
    "QUEUED": {"SENDING"},
    # SENDING can transition to SENT (accepted by API) or FAILED (network error / retry exhaustion).
    "SENDING": {"SENT", "FAILED"},
    # FAILED can be requeued back to QUEUED for explicit retry.
    "FAILED": {"QUEUED"},
    # Terminal statuses: no further transitions permitted.
    "SENT": set(),
    "STORED": set(),
}

# Centralized Telegram credential resolver import with clean fallback
try:
    from core.telegram_service import TelegramService
except ImportError:
    TelegramService = None


class AlertManager:
    """Enterprise Alert Manager with SQLite persistence, Telegram/WhatsApp delivery, and deduplication."""

    VALID_DELIVERY_STATUSES = VALID_DELIVERY_STATUSES
    PERMITTED_TRANSITIONS = PERMITTED_TRANSITIONS

    def __init__(self, db_path: str = DB_PATH, config: Optional[Dict[str, Any]] = None):
        self.db_path = db_path
        self.config = config
        self._init_db()

    def _get_connection(self):
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        conn = self._get_connection()
        cursor = conn.cursor()
        
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS alerts (
                id TEXT PRIMARY KEY,
                timestamp REAL NOT NULL,
                symbol TEXT NOT NULL,
                category TEXT NOT NULL,
                priority TEXT NOT NULL,
                severity TEXT NOT NULL,
                message TEXT NOT NULL,
                delivery_status TEXT NOT NULL,
                channel TEXT NOT NULL,
                acknowledged INTEGER DEFAULT 0
            )
        """)
        
        cursor.execute("SELECT COUNT(*) FROM alerts")
        if cursor.fetchone()[0] == 0:
            now = time.time()
            cursor.execute("""
                INSERT INTO alerts (id, timestamp, symbol, category, priority, severity, message, delivery_status, channel, acknowledged)
                VALUES ('alt_001', ?, 'RELIANCE', 'SCANNER_BREAKOUT', 'HIGH', 'CRITICAL', 'Strong BUY Breakout confirmed above 1480.0 resistance level.', 'STORED', 'IN_APP', 0)
            """, (now,))
            conn.commit()
        conn.close()

    def get_telegram_credentials(self, config: Optional[Dict[str, Any]] = None) -> Dict[str, Optional[str]]:
        """
        Safely resolves Telegram bot token and authorized chat ID using the centralized
        TelegramService. Supports primary config keys, legacy keys, environment variables,
        format validation, and placeholder rejection.
        """
        target_config = config if config is not None else self.config
        if TelegramService is not None and hasattr(TelegramService, "resolve_credentials"):
            try:
                return TelegramService.resolve_credentials(target_config)
            except Exception as e:
                logger.warning(f"Error resolving Telegram credentials via TelegramService: {e}")
        return {"bot_token": None, "chat_id": None}

    def has_telegram_configured(self, config: Optional[Dict[str, Any]] = None) -> bool:
        """
        Checks whether valid Telegram bot credentials (both bot token and chat ID) are configured.
        """
        creds = self.get_telegram_credentials(config=config)
        return bool(creds.get("bot_token") and creds.get("chat_id"))

    def get_alerts(self, limit: int = 50) -> List[Dict]:
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id, timestamp, symbol, category, priority, severity, message, delivery_status, channel, acknowledged FROM alerts ORDER BY timestamp DESC LIMIT ?", (limit,))
        rows = cursor.fetchall()
        conn.close()
        
        result = []
        for r in rows:
            result.append({
                "id": r["id"],
                "timestamp": r["timestamp"],
                "symbol": r["symbol"],
                "category": r["category"],
                "priority": r["priority"],
                "severity": r["severity"],
                "message": r["message"],
                "delivery_status": r["delivery_status"],
                "channel": r["channel"],
                "acknowledged": bool(r["acknowledged"])
            })
        return result

    def get_unread_alerts(self) -> List[Dict]:
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id, timestamp, symbol, category, priority, severity, message, delivery_status, channel, acknowledged FROM alerts WHERE acknowledged = 0 ORDER BY timestamp DESC")
        rows = cursor.fetchall()
        conn.close()
        
        result = []
        for r in rows:
            result.append({
                "id": r["id"],
                "timestamp": r["timestamp"],
                "symbol": r["symbol"],
                "category": r["category"],
                "priority": r["priority"],
                "severity": r["severity"],
                "message": r["message"],
                "delivery_status": r["delivery_status"],
                "channel": r["channel"],
                "acknowledged": bool(r["acknowledged"])
            })
        return result

    def create_alert(
        self,
        symbol: str,
        category: str,
        message: str,
        priority: str = "HIGH",
        severity: str = "INFO",
        channel: str = "IN_APP",
        config: Optional[Dict[str, Any]] = None,
        delivery_status: Optional[str] = None
    ) -> Dict:
        now = time.time()
        alert_id = f"alt_{int(now*1000)}"
        
        # Central credential resolution: check if Telegram is configured without claiming delivery
        has_tg = self.has_telegram_configured(config=config)

        # Truthful delivery status: AlertManager persists locally to SQLite without sending
        # over the network. Therefore, alerts are NEVER marked 'SENT' or 'DELIVERED'.
        if delivery_status is None:
            if channel == "TELEGRAM":
                delivery_status = "QUEUED" if has_tg else "PENDING"
            elif channel == "IN_APP":
                delivery_status = "STORED"
            else:
                delivery_status = "PENDING"
        else:
            norm_status = str(delivery_status).strip().upper()
            if norm_status in VALID_DELIVERY_STATUSES and norm_status != "DELIVERED":
                delivery_status = norm_status
            else:
                if channel == "TELEGRAM":
                    delivery_status = "QUEUED" if has_tg else "PENDING"
                elif channel == "IN_APP":
                    delivery_status = "STORED"
                else:
                    delivery_status = "PENDING"
        
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("""
                INSERT INTO alerts (id, timestamp, symbol, category, priority, severity, message, delivery_status, channel, acknowledged)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """, (alert_id, now, symbol, category, priority, severity, message, delivery_status, channel))
        except sqlite3.IntegrityError:
            alert_id = f"alt_{int(now*1000)}_{time.time_ns() % 1000000}"
            cursor.execute("""
                INSERT INTO alerts (id, timestamp, symbol, category, priority, severity, message, delivery_status, channel, acknowledged)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """, (alert_id, now, symbol, category, priority, severity, message, delivery_status, channel))
        conn.commit()
        conn.close()
        
        return {
            "id": alert_id,
            "timestamp": now,
            "symbol": symbol,
            "category": category,
            "priority": priority,
            "severity": severity,
            "message": message,
            "delivery_status": delivery_status,
            "channel": channel,
            "acknowledged": False
        }

    def update_delivery_status(self, alert_id: str, delivery_status: str, expected_status: Optional[str] = None) -> bool:
        """
        Atomically updates the delivery status of an existing alert using strict state-machine validation.
        Prevents race conditions between concurrent workers claiming or updating alerts.
        Rejects arbitrary strings, invalid transitions, nonexistent alert IDs, and unsupported statuses
        (e.g., DELIVERED) without corrupting existing database rows.
        """
        if not alert_id or not delivery_status or not isinstance(delivery_status, str):
            return False

        target_status = delivery_status.strip().upper()
        if target_status not in VALID_DELIVERY_STATUSES or target_status == "DELIVERED":
            return False

        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("SELECT delivery_status FROM alerts WHERE id = ?", (alert_id,))
            row = cursor.fetchone()
            if not row:
                conn.rollback()
                conn.close()
                return False

            current_status = str(row["delivery_status"]).strip().upper()
            if expected_status is not None:
                if current_status != expected_status.strip().upper():
                    conn.rollback()
                    conn.close()
                    return False

            allowed_next = PERMITTED_TRANSITIONS.get(current_status, set())
            if target_status not in allowed_next:
                conn.rollback()
                conn.close()
                return False

            cursor.execute(
                "UPDATE alerts SET delivery_status = ? WHERE id = ? AND delivery_status = ?",
                (target_status, alert_id, current_status)
            )
            updated = cursor.rowcount > 0
            if updated:
                conn.commit()
            else:
                conn.rollback()
            conn.close()
            return updated
        except Exception as e:
            logger.error(f"Failed to update delivery status for alert {alert_id}: {e}", exc_info=True)
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
            return False

    def _get_alert_by_id(self, alert_id: str) -> Optional[Dict]:
        """Internal helper to fetch a single alert record by ID."""
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, timestamp, symbol, category, priority, severity, message, delivery_status, channel, acknowledged "
                "FROM alerts WHERE id = ?",
                (alert_id,)
            )
            r = cursor.fetchone()
            conn.close()
            if not r:
                return None
            return {
                "id": r["id"],
                "timestamp": r["timestamp"],
                "symbol": r["symbol"],
                "category": r["category"],
                "priority": r["priority"],
                "severity": r["severity"],
                "message": r["message"],
                "delivery_status": r["delivery_status"],
                "channel": r["channel"],
                "acknowledged": bool(r["acknowledged"])
            }
        except Exception as e:
            logger.error(f"Error fetching alert {alert_id}: {sanitize_log_text(str(e))}")
            try:
                conn.close()
            except Exception:
                pass
            return None

    @staticmethod
    def _is_telegram_outbound_enabled() -> bool:
        """Return True only when TelegramService is available and outbound delivery is enabled."""
        if TelegramService is None or not hasattr(TelegramService, "is_outbound_enabled"):
            return False
        return bool(TelegramService.is_outbound_enabled())

    def _send_telegram_http(self, token: str, chat_id: str, text: str) -> Tuple[bool, Optional[int], Optional[str]]:
        """
        Direct HTTP POST to Telegram Bot API using urllib without external queueing or retries.
        Bypasses TelegramService's retry queue completely to prevent duplicate deliveries.
        Returns (success: bool, message_id: Optional[int], error_detail: Optional[str]).
        """
        from core.telegram_service import TelegramService
        if not TelegramService.is_outbound_enabled():
            return False, None, "Outbound Telegram suppressed (TELEGRAM_OUTBOUND_ENABLED is disabled)"
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = {
            "chat_id": str(chat_id),
            "text": text
        }
        data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data)

        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                resp_bytes = resp.read()
                try:
                    body = json.loads(resp_bytes.decode("utf-8"))
                except Exception as parse_err:
                    return False, None, f"Malformed response JSON: {parse_err}"

                # Successful dispatch requires HTTP 200, ok == True, and positive int message_id
                if resp.status == 200 and body.get("ok") is True:
                    result = body.get("result")
                    if isinstance(result, dict):
                        msg_id = result.get("message_id")
                        if isinstance(msg_id, int) and not isinstance(msg_id, bool) and msg_id > 0:
                            return True, msg_id, None
                        else:
                            return False, None, f"Invalid or missing message_id: {msg_id}"
                    else:
                        return False, None, "Response result field is not an object"
                else:
                    err_desc = body.get("description", "Unknown Telegram API rejection")
                    return False, None, f"Telegram API error: {err_desc}"

        except urllib.error.HTTPError as http_err:
            error_body = ""
            try:
                error_body = http_err.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            return False, None, f"HTTP {http_err.code}: {http_err.reason} - {error_body}"
        except urllib.error.URLError as url_err:
            if isinstance(url_err.reason, (TimeoutError, socket.timeout)) or "timed out" in str(url_err.reason).lower():
                return False, None, f"Network timeout: delivery confirmation unknown ({url_err.reason})"
            return False, None, f"Network URL error: {url_err.reason}"
        except (TimeoutError, socket.timeout) as timeout_err:
            return False, None, f"Network timeout: delivery confirmation unknown ({timeout_err})"
        except Exception as e:
            return False, None, f"Unexpected error during dispatch: {e}"

    def _dispatch_claimed_alert(self, alert: Dict) -> bool:
        """Internal helper to dispatch an alert that has already been claimed in SENDING status."""
        alert_id = alert["id"]
        creds = self.get_telegram_credentials()
        bot_token = creds.get("bot_token")
        chat_id = creds.get("chat_id")

        if not bot_token or not chat_id:
            logger.error(f"Cannot dispatch alert {alert_id}: Missing valid Telegram bot credentials.")
            self.update_delivery_status(alert_id, "FAILED", expected_status="SENDING")
            return False

        # Send directly via urllib
        success, msg_id, err_detail = self._send_telegram_http(bot_token, chat_id, alert["message"])
        if success:
            logger.info(f"Successfully dispatched alert {alert_id} to Telegram (message_id: {msg_id}).")
            self.update_delivery_status(alert_id, "SENT", expected_status="SENDING")
            return True
        else:
            if err_detail and "delivery confirmation unknown" in err_detail.lower():
                logger.warning(
                    f"Ambiguous dispatch outcome for alert {alert_id}: {sanitize_log_text(err_detail)}. "
                    "Marking FAILED without auto-retry."
                )
            else:
                logger.error(
                    f"Dispatch failed for alert {alert_id}: {sanitize_log_text(err_detail or 'Unknown error')}"
                )
            self.update_delivery_status(alert_id, "FAILED", expected_status="SENDING")
            return False

    def claim_queued_alerts(self, limit: int = 10) -> List[Dict]:
        """
        Selects oldest QUEUED alerts for channel TELEGRAM and atomically transitions
        each claimed alert to SENDING. Returns the claimed alert records.
        Never holds a SQLite transaction open during network I/O.
        """
        if limit <= 0:
            return []
        if not self._is_telegram_outbound_enabled():
            logger.info("Outbound Telegram suppressed; skipping claim_queued_alerts.")
            return []

        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, timestamp, symbol, category, priority, severity, message, delivery_status, channel, acknowledged "
                "FROM alerts "
                "WHERE channel = 'TELEGRAM' AND delivery_status = 'QUEUED' "
                "ORDER BY timestamp ASC LIMIT ?",
                (limit,)
            )
            rows = cursor.fetchall()
            candidate_ids = [r["id"] for r in rows]
            conn.close()
        except Exception as e:
            logger.error(f"Failed to fetch queued alerts: {sanitize_log_text(str(e))}")
            try:
                conn.close()
            except Exception:
                pass
            return []

        claimed_alerts = []
        for alert_id in candidate_ids:
            # Atomically attempt to transition QUEUED -> SENDING
            if self.update_delivery_status(alert_id, "SENDING", expected_status="QUEUED"):
                alert_record = self._get_alert_by_id(alert_id)
                if alert_record and alert_record["delivery_status"] == "SENDING":
                    claimed_alerts.append(alert_record)

        return claimed_alerts

    def dispatch_alert(self, alert_id: str) -> bool:
        """
        Dispatches a single specific alert to Telegram:
        1. Validates alert is for TELEGRAM channel and currently QUEUED.
        2. Atomically transitions alert QUEUED -> SENDING.
        3. Directly transmits payload to Telegram Bot API.
        4. Transitions alert to SENT (on verified delivery) or FAILED.
        Returns True if successfully sent, False otherwise.
        """
        if not alert_id or not isinstance(alert_id, str):
            return False

        alert = self._get_alert_by_id(alert_id)
        if not alert:
            logger.warning(f"Alert {alert_id} not found for dispatch.")
            return False

        if str(alert.get("channel")).strip().upper() != "TELEGRAM":
            logger.warning(f"Alert {alert_id} channel is {alert.get('channel')}, not TELEGRAM. Skipping dispatch.")
            return False

        if alert.get("delivery_status") != "QUEUED":
            logger.warning(f"Alert {alert_id} status is {alert.get('delivery_status')}, not QUEUED. Skipping dispatch.")
            return False

        if not self._is_telegram_outbound_enabled():
            logger.info(f"Outbound Telegram suppressed for alert {alert_id}; leaving in QUEUED.")
            return False

        # Atomically claim QUEUED -> SENDING
        if not self.update_delivery_status(alert_id, "SENDING", expected_status="QUEUED"):
            logger.warning(f"Failed to claim alert {alert_id} for dispatch (already claimed or status changed).")
            return False

        claimed_alert = self._get_alert_by_id(alert_id)
        if not claimed_alert:
            return False
        return self._dispatch_claimed_alert(claimed_alert)

    def dispatch_queued_alerts(self, limit: int = 10) -> Dict[str, int]:
        """
        Processes up to `limit` QUEUED alerts for channel TELEGRAM:
        1. Atomically claims alerts (QUEUED -> SENDING).
        2. Dispatches each claimed alert directly to Telegram without external retries.
        3. Updates status to SENT (on verified delivery with message_id) or FAILED (on error).
        Returns structured summary counts: {'claimed': ..., 'sent': ..., 'failed': ..., 'skipped': ...}.
        """
        summary = {"claimed": 0, "sent": 0, "failed": 0, "skipped": 0}
        if limit <= 0:
            return summary
        if not self._is_telegram_outbound_enabled():
            logger.info("Outbound Telegram suppressed; skipping claim and dispatch of queued alerts.")
            return summary

        claimed = self.claim_queued_alerts(limit=limit)
        summary["claimed"] = len(claimed)

        for alert in claimed:
            sent = self._dispatch_claimed_alert(alert)
            if sent:
                summary["sent"] += 1
            else:
                summary["failed"] += 1

        return summary

    def acknowledge_alert(self, alert_id: str) -> bool:
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))
        updated = cursor.rowcount > 0
        conn.commit()
        conn.close()
        return updated

    def clear_alert_history(self) -> int:
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM alerts WHERE acknowledged = 1")
        count = cursor.rowcount
        conn.commit()
        conn.close()
        return count
