import os
from contextlib import closing
import sys
import json
import time
import re
import sqlite3
import logging
import threading
import urllib.error
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Dict, Any, Union, Tuple, Callable
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).parent.parent.absolute()
LOGS_DIR = BASE_DIR / "logs"
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = BASE_DIR / "config.json"
DB_PATH = DATA_DIR / "radar.db"

class TelegramService:
    _instance = None
    _lock = threading.Lock()

    @classmethod
    def get_instance(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        os.makedirs(LOGS_DIR, exist_ok=True)
        os.makedirs(DATA_DIR, exist_ok=True)

        self._init_loggers()
        self._init_db()

        self._is_running = False
        self._stop_event = threading.Event()
        self._heartbeat_thread = None
        self._ws_thread = None
        self._retry_thread = None
        self.ws_connected = False
        self.ws_last_event_ts: Optional[str] = None
        self.ws_reconnect_count = 0
        self._ws_seen_keys: set = set()

        self.last_heartbeat_status = {"api": None, "db": None, "scanner": None, "paper": None, "ts": ""}
        self._last_subsystem_states = {name: None for name in ("api", "db", "scanner", "paper")}
        self._heartbeat_failures = {name: 0 for name in self._last_subsystem_states}

        self.notification_settings = {
            "scanner_alerts": True,
            "paper_alerts": True,
            "portfolio_alerts": True,
            "risk_alerts": True,
            "news_alerts": True,
            "token_alerts": True,
        }

    def _init_loggers(self):
        formatter = logging.Formatter('[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s')

        self.logger = logging.getLogger("telegram_main")
        self.logger.setLevel(logging.INFO)
        if not self.logger.handlers:
            fh = logging.FileHandler(LOGS_DIR / "telegram.log", encoding="utf-8")
            fh.setFormatter(formatter)
            self.logger.addHandler(fh)

        self.error_logger = logging.getLogger("telegram_error")
        self.error_logger.setLevel(logging.ERROR)
        if not self.error_logger.handlers:
            fh = logging.FileHandler(LOGS_DIR / "telegram_error.log", encoding="utf-8")
            fh.setFormatter(formatter)
            self.error_logger.addHandler(fh)

        self.cmd_logger = logging.getLogger("telegram_commands")
        self.cmd_logger.setLevel(logging.INFO)
        if not self.cmd_logger.handlers:
            fh = logging.FileHandler(LOGS_DIR / "telegram_commands.log", encoding="utf-8")
            fh.setFormatter(formatter)
            self.cmd_logger.addHandler(fh)

        self.notif_logger = logging.getLogger("telegram_notifications")
        self.notif_logger.setLevel(logging.INFO)
        if not self.notif_logger.handlers:
            fh = logging.FileHandler(LOGS_DIR / "telegram_notifications.log", encoding="utf-8")
            fh.setFormatter(formatter)
            self.notif_logger.addHandler(fh)

    @staticmethod
    def connect_db(db_path: Union[str, Path] = DB_PATH, timeout: float = 15.0) -> sqlite3.Connection:
        """Open a SQLite connection with explicit timeout and busy_timeout pragma."""
        conn = sqlite3.connect(db_path, timeout=timeout)
        conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
        return conn

    def _init_db(self):
        try:
            conn = self.connect_db(DB_PATH)
            c = conn.cursor()
            c.execute("""
                CREATE TABLE IF NOT EXISTS telegram_retry_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    message TEXT NOT NULL,
                    parse_mode TEXT DEFAULT 'Markdown',
                    retries INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS telegram_command_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    command TEXT NOT NULL,
                    exec_time_ms REAL NOT NULL,
                    success INTEGER NOT NULL,
                    exception TEXT,
                    reply_length INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS telegram_watchlist (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT UNIQUE NOT NULL,
                    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS telegram_ws_dedup (
                    event_key TEXT PRIMARY KEY,
                    seen_at REAL NOT NULL
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS telegram_scheduled_runs (
                    report_key TEXT PRIMARY KEY,
                    sent_at REAL NOT NULL
                )
            """)
            conn.commit()
            conn.close()
        except Exception as e:
            self.error_logger.error(f"Failed to initialize Telegram DB tables: {e}", exc_info=True)

    @staticmethod
    def sanitize_text(text: str) -> str:
        if not text:
            return ""
        # 1. Redact JWT tokens
        sanitized = re.sub(r'eyJ[A-Za-z0-9-_=]+\.[A-Za-z0-9-_=]+\.?[A-Za-z0-9-_.+/=]*', '*************', text)
        # 2. Redact labeled sensitive keys and credentials
        sanitized = re.sub(
            r'(access_token|refresh_token|api_secret|apiSecretKey|telegram_bot_token|telegram_token|bot_token|token|password)\s*[:=]\s*["\']?[A-Za-z0-9-_=:\.]{8,}["\']?',
            r'\1: *************',
            sanitized,
            flags=re.IGNORECASE
        )
        # 3. Redact standalone Telegram Bot tokens (including in /bot<TOKEN>/ URLs)
        sanitized = re.sub(r'(?:(?<=bot)|(?<=/bot)|\b)\d{6,14}:[A-Za-z0-9_-]{20,}\b', '*************', sanitized)
        return sanitized

    @staticmethod
    def is_valid_bot_token(token: Any) -> bool:
        """
        Validate whether a token is non-empty, non-placeholder, and conforms to
        Telegram Bot API token specifications (e.g., '123456789:ABCdefGHIjkl...').
        """
        if not token or not isinstance(token, str):
            return False
        token_str = token.strip()
        if not token_str:
            return False
        # Strictly reject placeholder, example, and obsolete test tokens
        placeholder_pattern = r"(your_|dummy|placeholder|example|test_token|mock_|<.*>)"
        if re.search(placeholder_pattern, token_str, re.IGNORECASE):
            return False
        # Standard Telegram Bot token pattern: <bot_id>:<token_hash>
        if not re.match(r"^\d{6,14}:[A-Za-z0-9_-]{20,}$", token_str):
            return False
        return True

    @staticmethod
    def is_valid_chat_id(chat_id: Any) -> bool:
        """
        Validate whether a chat ID is non-empty, non-placeholder, and conforms to
        Telegram Chat ID specifications (numeric user/group/channel ID or @channel).
        """
        if chat_id is None:
            return False
        if isinstance(chat_id, (int, float)):
            try:
                if isinstance(chat_id, bool) or int(chat_id) == 0:
                    return False
                cid_str = str(int(chat_id))
            except (ValueError, OverflowError):
                return False
        elif isinstance(chat_id, str):
            cid_str = chat_id.strip()
        else:
            return False

        if not cid_str:
            return False
        # Strictly reject placeholder patterns
        placeholder_pattern = r"(your_|dummy|placeholder|example|test_chat|mock_|<.*>)"
        if re.search(placeholder_pattern, cid_str, re.IGNORECASE):
            return False
        # Valid formats: Numeric IDs (positive for user, negative for group/channel) or @channel
        if re.match(r"^-?\d{5,20}$", cid_str) or re.match(r"^@[A-Za-z0-9_]{4,32}$", cid_str):
            return True
        return False

    @classmethod
    def _read_raw_config(cls) -> dict:
        """Internal helper to safely read raw configuration from config.json."""
        if not CONFIG_PATH.exists():
            return {}
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception as e:
            logger = logging.getLogger("telegram_error")
            logger.error(f"Error reading config from {CONFIG_PATH}: {e}")
            return {}

    @classmethod
    def resolve_bot_token(cls, config: Optional[dict] = None) -> Optional[str]:
        """
        Safely resolves the Telegram Bot token according to precedence:
        1. config 'telegram_bot_token'
        2. config 'telegram_token'
        3. Environment variable 'TELEGRAM_BOT_TOKEN'
        4. Environment variable 'TELEGRAM_TOKEN'

        Returns None if missing, placeholder, or invalid. Never uses hardcoded fallback credentials.
        """
        if config is None:
            config = cls._read_raw_config()
        if not isinstance(config, dict):
            config = {}

        candidates = [
            config.get("telegram_bot_token"),
            config.get("telegram_token"),
            os.environ.get("TELEGRAM_BOT_TOKEN"),
            os.environ.get("TELEGRAM_TOKEN"),
        ]

        for candidate in candidates:
            if candidate and cls.is_valid_bot_token(candidate):
                return str(candidate).strip()

        return None

    @classmethod
    def resolve_chat_id(cls, config: Optional[dict] = None) -> Optional[str]:
        """
        Safely resolves the Telegram Chat ID according to precedence:
        1. config 'telegram_authorized_chat_id'
        2. config 'telegram_chat_id'
        3. Environment variable 'TELEGRAM_CHAT_ID'
        4. Environment variable 'AUTHORIZED_CHAT_ID'

        Returns None if missing, placeholder, or invalid.
        """
        if config is None:
            config = cls._read_raw_config()
        if not isinstance(config, dict):
            config = {}

        candidates = [
            config.get("telegram_authorized_chat_id"),
            config.get("telegram_chat_id"),
            os.environ.get("TELEGRAM_CHAT_ID"),
            os.environ.get("AUTHORIZED_CHAT_ID"),
        ]

        for candidate in candidates:
            if candidate is not None and cls.is_valid_chat_id(candidate):
                return str(candidate).strip()

        return None

    @classmethod
    def resolve_credentials(cls, config: Optional[dict] = None) -> Dict[str, Optional[str]]:
        """
        Resolves both bot token and chat ID, returning a dict {'bot_token': ..., 'chat_id': ...}.
        """
        return {
            "bot_token": cls.resolve_bot_token(config),
            "chat_id": cls.resolve_chat_id(config)
        }

    def get_resolved_credentials(self) -> Dict[str, Optional[str]]:
        """Convenience method on service instance returning currently resolved credentials."""
        return self.resolve_credentials(self._read_raw_config())

    def get_config(self) -> dict:
        """
        Reads application configuration and normalizes Telegram credentials,
        ensuring callers get validated credentials regardless of key convention or source.
        """
        raw_config = self._read_raw_config()
        config = dict(raw_config)

        resolved_token = self.resolve_bot_token(raw_config)
        resolved_chat_id = self.resolve_chat_id(raw_config)

        if resolved_token:
            config["telegram_bot_token"] = resolved_token
            config["telegram_token"] = resolved_token
        else:
            if "telegram_bot_token" in config and not self.is_valid_bot_token(config.get("telegram_bot_token")):
                config["telegram_bot_token"] = None
            if "telegram_token" in config and not self.is_valid_bot_token(config.get("telegram_token")):
                config["telegram_token"] = None

        if resolved_chat_id:
            config["telegram_authorized_chat_id"] = resolved_chat_id
            config["telegram_chat_id"] = resolved_chat_id
        else:
            if "telegram_authorized_chat_id" in config and not self.is_valid_chat_id(config.get("telegram_authorized_chat_id")):
                config["telegram_authorized_chat_id"] = None
            if "telegram_chat_id" in config and not self.is_valid_chat_id(config.get("telegram_chat_id")):
                config["telegram_chat_id"] = None

        return config

    def audit_command(self, user_id: str, command: str, exec_time_ms: float, success: bool, exception: str = "", reply_len: int = 0):
        log_msg = f"USER: {user_id} | CMD: {command} | TIME: {exec_time_ms:.2f}ms | SUCCESS: {success} | REPLY_LEN: {reply_len}"
        if exception:
            log_msg += f" | ERROR: {exception}"
        self.cmd_logger.info(log_msg)

        try:
            conn = self.connect_db(DB_PATH)
            c = conn.cursor()
            c.execute(
                "INSERT INTO telegram_command_audit (user_id, command, exec_time_ms, success, exception, reply_length) VALUES (?, ?, ?, ?, ?, ?)",
                (str(user_id), command, exec_time_ms, 1 if success else 0, exception, reply_len)
            )
            conn.commit()
            conn.close()
        except Exception as e:
            self.error_logger.error(f"Failed to record command audit to DB: {e}")

    def enqueue_retry_message(self, chat_id: str, message: str, parse_mode: str = "Markdown"):
        try:
            conn = self.connect_db(DB_PATH)
            c = conn.cursor()
            c.execute(
                "INSERT INTO telegram_retry_queue (chat_id, message, parse_mode) VALUES (?, ?, ?)",
                (str(chat_id), self.sanitize_text(message), parse_mode)
            )
            conn.commit()
            conn.close()
            self.logger.info(f"Enqueued message for retry to CHAT_ID: {chat_id}")
        except Exception as e:
            self.error_logger.error(f"Failed to enqueue retry message: {e}")

    @classmethod
    def is_outbound_enabled(cls, config: Optional[dict] = None) -> bool:
        """
        Fail-closed outbound Telegram delivery guard.
        Returns True ONLY when TELEGRAM_OUTBOUND_ENABLED is explicitly 'true'
        (or config['telegram_outbound_enabled'] is explicitly True/'true' when env is unset).
        """
        env_val = os.environ.get("TELEGRAM_OUTBOUND_ENABLED")
        if env_val is not None and env_val.strip() != "":
            return env_val.strip().lower() == "true"
        if config is None:
            config = cls._read_raw_config()
        if isinstance(config, dict) and "telegram_outbound_enabled" in config:
            cfg_val = config.get("telegram_outbound_enabled")
            if isinstance(cfg_val, bool):
                return cfg_val
            if isinstance(cfg_val, str):
                return cfg_val.strip().lower() == "true"
        return False

    @classmethod
    def is_scheduled_reports_enabled(cls, config: Optional[Dict[str, Any]] = None) -> bool:
        """
        Fail-closed scheduled reports delivery guard.
        If TELEGRAM_SCHEDULED_REPORTS_ENABLED is present in os.environ, only trimmed
        case-insensitive 'true' enables scheduled reports (empty/invalid values fail closed).
        Falls back to config['telegram_scheduled_reports_enabled'] only when env key is absent.
        """
        if "TELEGRAM_SCHEDULED_REPORTS_ENABLED" in os.environ:
            env_val = os.environ.get("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "")
            return isinstance(env_val, str) and env_val.strip().lower() == "true"
        if config is None:
            config = cls._read_raw_config()
        if isinstance(config, dict) and "telegram_scheduled_reports_enabled" in config:
            cfg_val = config.get("telegram_scheduled_reports_enabled")
            if isinstance(cfg_val, bool):
                return cfg_val
            if isinstance(cfg_val, str):
                return cfg_val.strip().lower() == "true"
        return False

    @staticmethod
    def escape_markdown(text: Any) -> str:
        """Escape legacy Telegram Markdown delimiters in dynamic text without double-escaping."""
        if text is None:
            return ""
        s = str(text)
        if not s:
            return ""
        return re.sub(r"(?<!\\)([_*`\[])", r"\\\1", s)

    def _log_suppressed(self, operation: str, reason: Optional[str] = None) -> None:
        if reason is None:
            if operation == "scheduled_reports_disabled":
                reason = "TELEGRAM_SCHEDULED_REPORTS_ENABLED=false"
            else:
                reason = "TELEGRAM_OUTBOUND_ENABLED=false"
        self.logger.info(f"Outbound Telegram {operation} suppressed ({reason}).")

    def send_message(self, token: str, chat_id: str, text: str, parse_mode: str = "Markdown", reply_markup: dict = None) -> bool:
        if not self.is_outbound_enabled():
            self._log_suppressed("sendMessage")
            return False
        if not token or not chat_id:
            self.error_logger.error("send_message failed: Missing bot token or chat_id")
            return False

        clean_text = self.sanitize_text(text)
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = {
            "chat_id": str(chat_id),
            "text": clean_text,
            "parse_mode": parse_mode
        }
        if reply_markup:
            payload["reply_markup"] = json.dumps(reply_markup)

        data = urllib.parse.urlencode(payload).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=data)
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    self.notif_logger.info(f"Notification sent to CHAT_ID {chat_id} (Length: {len(clean_text)})")
                    return True
        except urllib.error.HTTPError as he:
            if he.code == 400 and parse_mode:
                try:
                    plain_payload = {"chat_id": str(chat_id), "text": clean_text}
                    if reply_markup:
                        plain_payload["reply_markup"] = json.dumps(reply_markup)
                    plain_data = urllib.parse.urlencode(plain_payload).encode("utf-8")
                    plain_req = urllib.request.Request(url, data=plain_data)
                    with urllib.request.urlopen(plain_req, timeout=10) as resp:
                        if resp.status == 200:
                            self.notif_logger.info(f"Notification sent as plain-text fallback to CHAT_ID {chat_id} (Length: {len(clean_text)})")
                            return True
                except Exception as fallback_err:
                    self.error_logger.error(f"Plain-text fallback failed for {chat_id}: {fallback_err}")
            self.error_logger.error(f"Failed to send Telegram message to {chat_id}: {he}")
            self.enqueue_retry_message(chat_id, clean_text, parse_mode)
            return False
        except Exception as e:
            self.error_logger.error(f"Failed to send Telegram message to {chat_id}: {e}")
            self.enqueue_retry_message(chat_id, clean_text, parse_mode)
            return False

    def send_document(self, token: str, chat_id: str, file_path: str, caption: str = "") -> bool:
        if not self.is_outbound_enabled():
            self._log_suppressed("sendDocument")
            return False
        if not os.path.exists(file_path):
            self.error_logger.error(f"send_document failed: File not found at {file_path}")
            return False

        url = f"https://api.telegram.org/bot{token}/sendDocument"
        boundary = "----WebKitFormBoundary7MA4YWxkTrZu0gW"
        filename = os.path.basename(file_path)

        with open(file_path, "rb") as f:
            file_bytes = f.read()

        body = []
        body.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n".encode("utf-8"))
        if caption:
            body.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{self.sanitize_text(caption)}\r\n".encode("utf-8"))
        body.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode("utf-8"))
        body.append(file_bytes)
        body.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

        data = b"".join(body)
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}

        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status == 200:
                    self.notif_logger.info(f"Document {filename} sent successfully to {chat_id}")
                    return True
        except Exception as e:
            self.error_logger.error(f"Failed to send document {file_path}: {e}")
            return False

    DEFAULT_RETRY_MAX_AGE_SECONDS = 3600

    @classmethod
    def get_retry_max_age_seconds(cls) -> int:
        raw = os.environ.get("TELEGRAM_RETRY_MAX_AGE_SECONDS", "").strip()
        if raw:
            try:
                val = int(raw)
                if val > 0:
                    return val
            except ValueError:
                pass
        return cls.DEFAULT_RETRY_MAX_AGE_SECONDS

    @staticmethod
    def _parse_utc_timestamp(raw_ts: Any) -> Optional[datetime]:
        if not raw_ts or not isinstance(raw_ts, str):
            return None
        s = raw_ts.strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
            try:
                return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None

    def process_retry_queue(
        self,
        token: str,
        max_age_seconds: Optional[int] = None,
        now_utc: Optional[datetime] = None,
    ):
        if not self.is_outbound_enabled():
            self._log_suppressed("process_retry_queue")
            return
        if not token:
            return
        ttl_seconds = max_age_seconds if (max_age_seconds is not None and max_age_seconds > 0) else self.get_retry_max_age_seconds()
        current_utc = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        try:
            conn = self.connect_db(DB_PATH)
            c = conn.cursor()
            c.execute("SELECT id, chat_id, message, parse_mode, retries, created_at FROM telegram_retry_queue ORDER BY id ASC LIMIT 10")
            rows = c.fetchall()

            for row in rows:
                msg_id, chat_id, msg, parse_mode, retries, created_at = row
                if retries >= 5:
                    c.execute("DELETE FROM telegram_retry_queue WHERE id = ?", (msg_id,))
                    self.error_logger.warning(f"Dropped retry message {msg_id} after 5 failed attempts")
                    continue

                created_dt = self._parse_utc_timestamp(created_at)
                if created_dt is None:
                    c.execute("DELETE FROM telegram_retry_queue WHERE id = ?", (msg_id,))
                    self.error_logger.warning(f"Dropped retry message {msg_id}: missing or invalid timestamp")
                    continue

                age_seconds = (current_utc - created_dt).total_seconds()
                if age_seconds < 0:
                    c.execute("DELETE FROM telegram_retry_queue WHERE id = ?", (msg_id,))
                    self.error_logger.warning(f"Dropped future-dated retry message {msg_id} (age={int(age_seconds)}s)")
                    continue
                if age_seconds >= ttl_seconds:
                    c.execute("DELETE FROM telegram_retry_queue WHERE id = ?", (msg_id,))
                    self.error_logger.warning(f"Dropped expired retry message {msg_id} (age={int(age_seconds)}s >= {ttl_seconds}s)")
                    continue

                url = f"https://api.telegram.org/bot{token}/sendMessage"
                payload = {"chat_id": chat_id, "text": msg}
                if parse_mode:
                    payload["parse_mode"] = parse_mode
                data = urllib.parse.urlencode(payload).encode("utf-8")

                try:
                    req = urllib.request.Request(url, data=data)
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        if resp.status == 200:
                            c.execute("DELETE FROM telegram_retry_queue WHERE id = ?", (msg_id,))
                            self.logger.info(f"Successfully processed retried message {msg_id}")
                except urllib.error.HTTPError as he:
                    sent_plain = False
                    if he.code == 400 and parse_mode:
                        try:
                            plain_data = urllib.parse.urlencode({"chat_id": chat_id, "text": msg}).encode("utf-8")
                            with urllib.request.urlopen(urllib.request.Request(url, data=plain_data), timeout=10) as resp:
                                if resp.status == 200:
                                    c.execute("DELETE FROM telegram_retry_queue WHERE id = ?", (msg_id,))
                                    self.logger.info(f"Processed retried message {msg_id} as plain-text fallback")
                                    sent_plain = True
                        except Exception as fallback_err:
                            self.error_logger.error(f"Retry plain-text fallback failed for {msg_id}: {fallback_err}")
                    if not sent_plain:
                        c.execute("UPDATE telegram_retry_queue SET retries = retries + 1 WHERE id = ?", (msg_id,))
                        self.error_logger.error(f"Retry attempt failed for message {msg_id}: {he}")
                except Exception as e:
                    c.execute("UPDATE telegram_retry_queue SET retries = retries + 1 WHERE id = ?", (msg_id,))
                    self.error_logger.error(f"Retry attempt failed for message {msg_id}: {e}")

            conn.commit()
            conn.close()
        except Exception as e:
            self.error_logger.error(f"Error processing retry queue: {e}")

    HEARTBEAT_FAILURE_THRESHOLD = 3

    @staticmethod
    def _heartbeat_component_state(value):
        # UNKNOWN/STALE and unrecognized states are not proof of an outage.
        if value is True or (isinstance(value, str) and value.upper() in ("ONLINE", "HEALTHY", "SCANNING")):
            return True
        if value is False or (isinstance(value, str) and value.upper() in ("OFFLINE", "UNHEALTHY", "FAILED", "ERROR", "DOWN")):
            return False
        return None

    def run_heartbeat_check(self, token: str = None) -> dict:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        observed = {name: None for name in ("api", "db", "scanner", "paper")}
        reasons = {}
        started = time.monotonic()
        try:
            from core.backend_url_resolver import BackendUrlResolver
            res = BackendUrlResolver.get_instance().fetch_api_with_retry("/api/v1/health")
            if not isinstance(res, dict):
                observed["api"] = False
                reasons["api"] = "invalid health response"
            else:
                observed["api"] = self._heartbeat_component_state(res.get("status"))
                if observed["api"] is None:
                    observed["api"] = False
                    reasons["api"] = "missing or unrecognized API status"
                elif observed["api"] is False:
                    reasons["api"] = "API reported offline"
                for name, field in (("scanner", "scanner_health"), ("paper", "paper_trading_health")):
                    observed[name] = self._heartbeat_component_state(res.get(field))
                    if observed[name] is None:
                        reasons[name] = "health field missing or inconclusive"
                    elif observed[name] is False:
                        reasons[name] = "component reported unhealthy"
        except Exception as exc:
            observed["api"] = False
            reasons["api"] = type(exc).__name__
            reasons["scanner"] = reasons["paper"] = "API probe unavailable; component state unverified"
        latency_ms = round((time.monotonic() - started) * 1000)

        try:
            if not os.path.exists(DB_PATH):
                observed["db"] = False
                reasons["db"] = "database path missing"
            else:
                with closing(self.connect_db(DB_PATH)) as conn:
                    conn.execute("SELECT 1").fetchone()
                observed["db"] = True
        except Exception as exc:
            observed["db"] = False
            reasons["db"] = type(exc).__name__

        for name, current in observed.items():
            previous = self._last_subsystem_states[name]
            if current is None:
                # An unknown observation breaks the consecutive-failure streak,
                # but does not erase a previously confirmed outage.
                self._heartbeat_failures[name] = 0
                continue
            if current:
                self._heartbeat_failures[name] = 0
                self._last_subsystem_states[name] = True
                changed = previous is False
            else:
                self._heartbeat_failures[name] += 1
                changed = previous is not False and self._heartbeat_failures[name] == self.HEARTBEAT_FAILURE_THRESHOLD
                if changed:
                    self._last_subsystem_states[name] = False
            if changed and token:
                alert_msg = f"⚠️ *SYSTEM STATE CHANGE DETECTED*\n-------------------------------------\nSubsystem `{self.escape_markdown(name.upper())}` changed state: `{'🟢 ONLINE' if current else '🔴 OFFLINE'}`"
                config = self.get_config()
                chat_id = config.get("telegram_authorized_chat_id")
                if chat_id:
                    self.send_message(token, chat_id, alert_msg)

        status = {**observed, "ts": ts}
        self.last_heartbeat_status = status
        self.logger.info(
            f"Heartbeat Check [{ts}] -> observed={observed} "
            f"confirmed={self._last_subsystem_states} failures={self._heartbeat_failures} "
            f"api_probe_ms={latency_ms} reasons={reasons}"
        )
        return status

    IST_ZONE = ZoneInfo("Asia/Kolkata")
    SCHEDULE_SLOTS = (
        ("morning", 8, 30, None),
        ("midday", 12, 30, None),
        ("eod", 15, 45, None),
        ("weekly", 10, 0, 5),  # Saturday (weekday == 5) 10:00 IST
    )
    WS_ALLOWED_EVENTS = frozenset({"trade_alert", "scanner_signal", "risk_alert"})

    def is_ws_event_duplicate(self, event_key: str, db_path: Optional[Path] = None) -> bool:
        """Persistent + bounded in-memory deduplication for WebSocket alert events."""
        if not event_key:
            return False
        if event_key in self._ws_seen_keys:
            return True
        target_db = Path(db_path) if db_path is not None else DB_PATH
        try:
            conn = self.connect_db(target_db)
            row = conn.execute(
                "SELECT 1 FROM telegram_ws_dedup WHERE event_key = ?", (event_key,)
            ).fetchone()
            conn.close()
            if row:
                if len(self._ws_seen_keys) >= 512:
                    self._ws_seen_keys.clear()
                self._ws_seen_keys.add(event_key)
                return True
        except Exception:
            pass
        return False

    def mark_ws_event_seen(self, event_key: str, db_path: Optional[Path] = None) -> None:
        if not event_key:
            return
        if len(self._ws_seen_keys) >= 512:
            self._ws_seen_keys.clear()
        self._ws_seen_keys.add(event_key)
        target_db = Path(db_path) if db_path is not None else DB_PATH
        try:
            conn = self.connect_db(target_db)
            conn.execute(
                "INSERT OR IGNORE INTO telegram_ws_dedup (event_key, seen_at) VALUES (?, ?)",
                (event_key, time.time()),
            )
            conn.commit()
            conn.close()
        except Exception as e:
            self.error_logger.error(f"mark_ws_event_seen error: {e}")

    def format_ws_alert(self, event: Dict[str, Any]) -> Optional[str]:
        """Format a verified WebSocket event into a safe Telegram alert without inventing missing fields."""
        if not isinstance(event, dict):
            return None
        ev_type = str(event.get("event_type", "")).strip().lower()
        if ev_type not in self.WS_ALLOWED_EVENTS:
            return None
        symbol = event.get("symbol")
        if not symbol:
            return None
        lines = [
            f"⚡ *LIVE {self.escape_markdown(ev_type.upper())}: {self.escape_markdown(symbol)}*",
            "-------------------------------------",
        ]
        approved_post_market_label = "POST-MARKET — FOR NEXT SESSION"
        alert_class = str(event.get("alert_class") or "").strip().upper()
        freshness_val = str(event.get("freshness") or "").strip().upper()
        raw_label = event.get("notification_label")
        label_matches = raw_label is None or str(raw_label).strip() == approved_post_market_label
        if (
            ev_type in ("trade_alert", "scanner_signal")
            and alert_class == "INFORMATIONAL_ALERT"
            and freshness_val == "POST_MARKET_INFO"
            and label_matches
        ):
            lines.append(f"📌 *{self.escape_markdown(approved_post_market_label)}*")
        if event.get("signal") is not None:
            lines.append(f"• *Signal*: `{self.escape_markdown(event['signal'])}`")
        if event.get("price") is not None:
            lines.append(f"• *Price*: `₹{self.escape_markdown(event['price'])}`")
        if event.get("confidence") is not None:
            lines.append(f"• *Confidence*: `{self.escape_markdown(event['confidence'])}%`")
        if event.get("risk_reward") is not None:
            lines.append(f"• *Risk/Reward*: `{self.escape_markdown(event['risk_reward'])}`")
        if event.get("timestamp") is not None:
            lines.append(f"• *Timestamp*: `{self.escape_markdown(event['timestamp'])}`")
        if event.get("freshness") is not None:
            lines.append(f"• *Freshness*: `{self.escape_markdown(event['freshness'])}`")
        return self.sanitize_text("\n".join(lines))

    def process_ws_event(
        self,
        event: Dict[str, Any],
        token: str,
        chat_id: str,
        intel: Any = None,
        db_path: Optional[Path] = None,
    ) -> bool:
        """Process one inbound WebSocket event with deduplication, rate limiting, and zero order execution."""
        if not isinstance(event, dict):
            return False
        ev_type = str(event.get("event_type", "")).strip().lower()
        if ev_type not in self.WS_ALLOWED_EVENTS:
            return False
        if not self.is_outbound_enabled():
            self._log_suppressed(f"ws_event:{ev_type}")
            return False
        event_key = str(
            event.get("event_id")
            or f"{ev_type}:{event.get('symbol', '')}:{event.get('signal', '')}:{event.get('timestamp', '')}"
        )
        if self.is_ws_event_duplicate(event_key, db_path=db_path):
            return False

        msg = self.format_ws_alert(event)
        if not msg:
            return False

        if intel is not None and hasattr(intel, "try_acquire_trade_alert_slot"):
            if not intel.try_acquire_trade_alert_slot(
                symbol=str(event.get("symbol", "")),
                setup_key=event_key,
            ):
                return False

        self.mark_ws_event_seen(event_key, db_path=db_path)
        self.ws_last_event_ts = str(event.get("timestamp") or datetime.now(self.IST_ZONE).isoformat())
        return self.send_message(token, chat_id, msg)

    def _has_scheduled_run(self, report_key: str, db_path: Optional[Path] = None) -> bool:
        target_db = Path(db_path) if db_path is not None else DB_PATH
        try:
            conn = self.connect_db(target_db)
            row = conn.execute(
                "SELECT 1 FROM telegram_scheduled_runs WHERE report_key = ?", (report_key,)
            ).fetchone()
            conn.close()
            return bool(row)
        except Exception:
            return False

    def _mark_scheduled_run(self, report_key: str, db_path: Optional[Path] = None) -> None:
        target_db = Path(db_path) if db_path is not None else DB_PATH
        try:
            conn = self.connect_db(target_db)
            conn.execute(
                "INSERT OR IGNORE INTO telegram_scheduled_runs (report_key, sent_at) VALUES (?, ?)",
                (report_key, time.time()),
            )
            conn.commit()
            conn.close()
        except Exception as e:
            self.error_logger.error(f"_mark_scheduled_run error: {e}")

    SCHEDULE_WINDOW_MINUTES = 60

    def run_scheduled_reports_tick(
        self,
        token: str,
        chat_id: str,
        now_dt: Optional[datetime] = None,
        report_builders: Optional[Dict[str, Callable[[], str]]] = None,
        db_path: Optional[Path] = None,
        window_minutes: Optional[int] = None,
    ) -> list:
        """Check Asia/Kolkata schedule slots within a bounded delivery window and send at most once per day/week."""
        if not self.is_outbound_enabled():
            self._log_suppressed("scheduled_reports", reason="TELEGRAM_OUTBOUND_ENABLED=false")
            return []
        if not self.is_scheduled_reports_enabled():
            self._log_suppressed("scheduled_reports_disabled", reason="TELEGRAM_SCHEDULED_REPORTS_ENABLED=false")
            return []
        if not self.is_valid_bot_token(token) or not self.is_valid_chat_id(chat_id):
            return []

        now_ist = (now_dt or datetime.now(self.IST_ZONE)).astimezone(self.IST_ZONE)
        win_mins = window_minutes if (window_minutes is not None and window_minutes > 0) else self.SCHEDULE_WINDOW_MINUTES
        sent_keys = []

        if report_builders is None:
            from core.telegram_intelligence import TelegramIntelligence
            intel = TelegramIntelligence.get_instance()
            report_builders = {
                "morning": intel.generate_morning_report,
                "midday": intel.generate_midday_report,
                "eod": intel.generate_eod_report,
                "weekly": intel.generate_weekly_report,
            }

        for slot_name, hour, minute, target_weekday in self.SCHEDULE_SLOTS:
            if target_weekday is not None and now_ist.weekday() != target_weekday:
                continue
            slot_start = now_ist.replace(hour=hour, minute=minute, second=0, microsecond=0)
            slot_end = slot_start + timedelta(minutes=win_mins)
            if not (slot_start <= now_ist < slot_end):
                continue

            if slot_name == "weekly":
                iso_year, iso_week, _ = now_ist.isocalendar()
                report_key = f"{iso_year}-W{iso_week:02d}:weekly"
            else:
                report_key = f"{now_ist.strftime('%Y-%m-%d')}:{slot_name}"

            if self._has_scheduled_run(report_key, db_path=db_path):
                continue

            builder = report_builders.get(slot_name)
            if not builder:
                continue
            body = builder()
            if body and self.send_message(token, chat_id, body):
                self._mark_scheduled_run(report_key, db_path=db_path)
                sent_keys.append(report_key)

        return sent_keys

    def start_background_tasks(self, token: str):
        if self._is_running:
            return
        self._is_running = True
        self._stop_event.clear()

        def _heartbeat_loop():
            while not self._stop_event.is_set():
                self.run_heartbeat_check(token)
                self.process_retry_queue(token)
                creds = self.resolve_credentials()
                cid = creds.get("chat_id")
                if cid:
                    self.run_scheduled_reports_tick(token, cid)
                self._stop_event.wait(60)

        def _ws_loop():
            import asyncio
            api_key = (os.environ.get("RADAR_API_KEY") or "").strip()
            if not api_key:
                self.logger.warning("Telegram WebSocket listener disabled: RADAR_API_KEY not configured.")
                return
            ws_url = os.environ.get("RADAR_WS_URL", "ws://127.0.0.1:8000/api/v1/ws")
            backoff = 1
            while not self._stop_event.is_set():
                try:
                    import websockets

                    async def _consume():
                        nonlocal backoff
                        async with websockets.connect(
                            ws_url, additional_headers={"X-Api-Key": api_key}
                        ) as ws:
                            self.ws_connected = True
                            backoff = 1
                            backoff_reset = True
                            from core.telegram_intelligence import TelegramIntelligence
                            intel = TelegramIntelligence.get_instance()
                            creds = self.resolve_credentials()
                            cid = creds.get("chat_id")
                            while not self._stop_event.is_set():
                                try:
                                    raw = await asyncio.wait_for(ws.recv(), timeout=30.0)
                                except asyncio.TimeoutError:
                                    if self._stop_event.is_set():
                                        break
                                    if hasattr(ws, "send"):
                                        await ws.send(json.dumps({"action": "ping"}))
                                    continue
                                try:
                                    ev = json.loads(raw)
                                except (TypeError, ValueError):
                                    continue
                                if cid and isinstance(ev, dict):
                                    self.process_ws_event(ev, token, cid, intel=intel)
                            return backoff_reset

                    if asyncio.run(_consume()):
                        backoff = 1
                except Exception:
                    self.ws_connected = False
                    self.ws_reconnect_count += 1
                    self._stop_event.wait(backoff)
                    backoff = min(backoff * 2, 60)

        self._heartbeat_thread = threading.Thread(target=_heartbeat_loop, daemon=True)
        self._heartbeat_thread.start()
        self._ws_thread = threading.Thread(target=_ws_loop, daemon=True)
        self._ws_thread.start()
        self.logger.info("Enterprise Telegram Service background threads started successfully.")

    def stop_background_tasks(self, join_timeout: float = 3.0):
        with self._lock:
            already_stopped = not self._is_running and self._stop_event.is_set()
            self._is_running = False
            self._stop_event.set()
            self.ws_connected = False
            threads = [self._heartbeat_thread, self._ws_thread, self._retry_thread]
        if not already_stopped:
            self.logger.info("Enterprise Telegram Service stopping background threads.")
        if join_timeout > 0:
            current = threading.current_thread()
            for t in threads:
                if t is not None and t.is_alive() and t is not current:
                    t.join(timeout=join_timeout)
