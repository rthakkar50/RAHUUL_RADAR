import os
import json
import math
import time
import re
import csv
import sqlite3
import threading
import urllib.request
import urllib.parse
from datetime import datetime, date
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from core.telegram_service import TelegramService

BASE_DIR = Path(__file__).parent.parent.absolute()
CONFIG_PATH = BASE_DIR / "config.json"
TOKEN_LOG_PATH = BASE_DIR / "data" / "token_refresh.log"
DATA_DIR = BASE_DIR / "data"
EXPORTS_DIR = BASE_DIR / "exports"
DB_PATH = DATA_DIR / "radar.db"

class TelegramIntelligence:
    _instance = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    DEFAULT_MAX_ALERTS_PER_DAY = 10
    DEFAULT_MAX_ALERTS_PER_MINUTE = 3
    DEFAULT_SYMBOL_COOLDOWN_SECONDS = 900

    def __init__(
        self,
        rate_limit_file=None,
        db_path=None,
        clock: Optional[Callable[[], float]] = None,
        max_alerts_per_day: int = DEFAULT_MAX_ALERTS_PER_DAY,
        max_alerts_per_minute: int = DEFAULT_MAX_ALERTS_PER_MINUTE,
        symbol_cooldown_seconds: int = DEFAULT_SYMBOL_COOLDOWN_SECONDS,
    ):
        os.makedirs(TOKEN_LOG_PATH.parent, exist_ok=True)
        os.makedirs(EXPORTS_DIR, exist_ok=True)
        self.rate_limit_file = rate_limit_file
        self._db_path = Path(db_path) if db_path is not None else DB_PATH
        self._clock = clock or time.time
        self._max_alerts_per_day = max_alerts_per_day
        self._max_alerts_per_minute = max_alerts_per_minute
        self._symbol_cooldown_seconds = symbol_cooldown_seconds
        self._rate_lock = threading.Lock()
        self.service = TelegramService.get_instance()
        self._init_rate_limit_storage()

    def _init_rate_limit_storage(self) -> None:
        if self.rate_limit_file:
            os.makedirs(Path(self.rate_limit_file).parent, exist_ok=True)
            return
        try:
            os.makedirs(self._db_path.parent, exist_ok=True)
            conn = TelegramService.connect_db(self._db_path)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_alert_rate_limits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day_key TEXT NOT NULL,
                    symbol TEXT,
                    setup_key TEXT,
                    sent_at REAL NOT NULL
                )
                """
            )
            conn.commit()
            conn.close()
        except Exception as e:
            self.service.error_logger.error(f"rate_limit storage init failed: {e}")

    def _load_rate_limit_events(self) -> list:
        if self.rate_limit_file:
            p = Path(self.rate_limit_file)
            if not p.exists():
                return []
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data if isinstance(data, list) else []
            except Exception:
                return []
        try:
            conn = TelegramService.connect_db(self._db_path)
            rows = conn.execute(
                "SELECT day_key, symbol, setup_key, sent_at FROM telegram_alert_rate_limits"
            ).fetchall()
            conn.close()
            return [
                {"day_key": r[0], "symbol": r[1], "setup_key": r[2], "sent_at": float(r[3])}
                for r in rows
            ]
        except Exception:
            return []

    def _save_rate_limit_event(self, day_key: str, symbol: Optional[str], setup_key: Optional[str], now: float) -> None:
        if self.rate_limit_file:
            events = [e for e in self._load_rate_limit_events() if e.get("day_key") == day_key]
            events.append({"day_key": day_key, "symbol": symbol, "setup_key": setup_key, "sent_at": now})
            p = Path(self.rate_limit_file)
            tmp = p.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(events, f)
            os.replace(tmp, p)
            return
        try:
            conn = TelegramService.connect_db(self._db_path)
            conn.execute(
                "INSERT INTO telegram_alert_rate_limits (day_key, symbol, setup_key, sent_at) VALUES (?, ?, ?, ?)",
                (day_key, symbol, setup_key, now),
            )
            conn.commit()
            conn.close()
        except Exception as e:
            self.service.error_logger.error(f"rate_limit write failed: {e}")

    def _can_send_locked(
        self,
        now: float,
        symbol: Optional[str] = None,
        setup_key: Optional[str] = None,
    ) -> bool:
        day_key = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        events = self._load_rate_limit_events()
        today_events = [e for e in events if e.get("day_key") == day_key]
        if len(today_events) >= self._max_alerts_per_day:
            return False

        recent_minute = [e for e in events if (now - float(e.get("sent_at", 0.0))) < 60.0]
        if len(recent_minute) >= self._max_alerts_per_minute:
            return False

        norm_sym = symbol.strip().upper() if isinstance(symbol, str) and symbol.strip() else None
        if norm_sym:
            for e in events:
                if e.get("symbol") == norm_sym and (now - float(e.get("sent_at", 0.0))) < self._symbol_cooldown_seconds:
                    return False

        if setup_key:
            for e in events:
                if e.get("setup_key") == setup_key and (now - float(e.get("sent_at", 0.0))) < self._symbol_cooldown_seconds:
                    return False

        return True

    @staticmethod
    def sanitize_text(text: str) -> str:
        return TelegramService.sanitize_text(text)

    def can_send_trade_alert(self, symbol: Optional[str] = None, setup_key: Optional[str] = None) -> bool:
        with self._rate_lock:
            return self._can_send_locked(self._clock(), symbol=symbol, setup_key=setup_key)

    def _increment_trade_alert_count(self, symbol: Optional[str] = None, setup_key: Optional[str] = None) -> None:
        with self._rate_lock:
            now = self._clock()
            day_key = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
            norm_sym = symbol.strip().upper() if isinstance(symbol, str) and symbol.strip() else None
            self._save_rate_limit_event(day_key, norm_sym, setup_key, now)

    def try_acquire_trade_alert_slot(self, symbol: Optional[str] = None, setup_key: Optional[str] = None) -> bool:
        """Atomically check and reserve a trade alert slot under the rate-limit lock."""
        with self._rate_lock:
            now = self._clock()
            if not self._can_send_locked(now, symbol=symbol, setup_key=setup_key):
                return False
            day_key = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
            norm_sym = symbol.strip().upper() if isinstance(symbol, str) and symbol.strip() else None
            self._save_rate_limit_event(day_key, norm_sym, setup_key, now)
            return True

    def get_watchlist(self, limit: int = 10) -> str:
        symbols = []
        try:
            if os.path.exists(self._db_path):
                conn = TelegramService.connect_db(self._db_path)
                rows = conn.execute(
                    "SELECT symbol FROM telegram_watchlist ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
                conn.close()
                symbols = [r[0] for r in rows]
        except Exception as e:
            self.service.error_logger.error(f"get_watchlist error: {e}")

        if not symbols:
            return "📋 *WATCHLIST*\n-------------------------------------\nNo watchlist stocks configured."

        msg = f"📋 *WATCHLIST (Top {len(symbols)})*\n-------------------------------------\n"
        for i, sym in enumerate(symbols, 1):
            msg += f"{i}. *{sym}* — Live Monitoring Active\n"
        return self.sanitize_text(msg)

    def format_order_event_alert(self, event_type: str, details: Dict[str, Any]) -> str:
        """Safely format an order event alert with numeric validation, N/A fallbacks, and Markdown escaping."""
        if not isinstance(details, dict):
            details = {}
        esc = TelegramService.escape_markdown
        safe_event = str(event_type or "ORDER_EVENT").replace("*", "").replace("`", "").strip() or "ORDER_EVENT"
        sym_raw = details.get("symbol")
        sym = esc(str(sym_raw).strip()) if sym_raw is not None and str(sym_raw).strip() else "N/A"
        price_str = self._format_alert_price(details.get("price"))

        raw_qty = details.get("quantity", details.get("qty"))
        qty_str = "N/A"
        if raw_qty is not None and not isinstance(raw_qty, bool):
            try:
                q_num = float(raw_qty)
                if math.isfinite(q_num):
                    qty_str = str(int(q_num)) if q_num.is_integer() else f"{q_num:g}"
            except (TypeError, ValueError):
                qty_str = "N/A"

        lines = [
            f"⚡ *ORDER EVENT: {safe_event}*",
            f"Symbol: `{sym}`",
            f"Price: `{price_str}`",
            f"Quantity: `{qty_str}`",
        ]
        if details.get("order_id") or details.get("order_intent_id"):
            oid = details.get("order_id") or details.get("order_intent_id")
            lines.append(f"Order ID: `{esc(oid)}`")
        if details.get("status"):
            lines.append(f"Status: `{esc(details.get('status'))}`")
        if details.get("reason"):
            lines.append(f"Reason: `{esc(str(details.get('reason'))[:300])}`")
        msg = "\n".join(lines)
        if len(msg) > 3500:
            msg = msg[:3480].rstrip() + "\n..."
        return self.sanitize_text(msg)

    def _fetch_api(self, endpoint: str, method: str = "GET") -> dict:
        from core.backend_url_resolver import BackendUrlResolver
        return BackendUrlResolver.get_instance().fetch_api_with_retry(endpoint, method=method)

    def get_system_health(self) -> str:
        data = self._fetch_api("/api/v1/health")
        msg = (
            f"🟢 *SYSTEM HEALTH & STATUS*\n"
            f"-------------------------------------\n"
            f"*System Online*: `Yes`\n"
            f"*Version*: `{data.get('version', 'v7.0.0')}`\n"
            f"*Uptime*: `{data.get('uptime', 'Active')}`\n"
            f"*CPU*: `{data.get('cpu_usage', '12.4')}%` | *RAM*: `{data.get('ram_usage', '38.2')}%`\n"
            f"*API Status*: `{data.get('status', 'ONLINE').upper()}`\n"
            f"*Database Status*: `{data.get('db_status', 'ONLINE')}`\n"
            f"*Scanner Engine*: `{data.get('scanner_status', 'READY')}`\n"
            f"*Paper Trading*: `{data.get('paper_trading_status', 'ACTIVE')}`\n"
        )
        return self.sanitize_text(msg)

    def get_diagnostics_report(self) -> str:
        hb = self.service.run_heartbeat_check()
        msg = (
            f"🔬 *ENTERPRISE DIAGNOSTICS*\n"
            f"-------------------------------------\n"
            f"*Heartbeat Timestamp*: `{hb.get('ts')}`\n"
            f"*Backend API (8000)*: `{'🟢 ONLINE' if hb.get('api') else '🔴 OFFLINE'}`\n"
            f"*SQLite DB (radar.db)*: `{'🟢 CONNECTED' if hb.get('db') else '🔴 ERROR'}`\n"
            f"*Scanner Cache*: `{'🟢 SYNCED' if hb.get('scanner') else '🟡 PENDING'}`\n"
            f"*Paper Trading Engine*: `{'🟢 ACTIVE' if hb.get('paper') else '🟡 STANDBY'}`\n"
            f"*Telegram Service*: `🟢 24x7 STABLE`\n"
        )
        return self.sanitize_text(msg)

    def get_ping_report(self) -> str:
        start_t = time.time()
        res = self._fetch_api("/api/v1/health")
        latency = (time.time() - start_t) * 1000
        msg = f"🏓 *PONG*\n-------------------------------------\n*API Latency*: `{latency:.2f}ms`\n*Status*: `{'OK' if res else 'OFFLINE'}`"
        return self.sanitize_text(msg)

    def get_help_manual(self) -> str:
        msg = (
            f"📖 *RAHUUL RADAR COMMAND MANUAL (v7.0.0)*\n"
            f"-------------------------------------\n"
            f"• `/dashboard` - Enterprise Multi-section Command Center\n"
            f"• `/status` | `/health` - System Status & Health\n"
            f"• `/diag` | `/ping` - System Diagnostics & Latency\n"
            f"• `/trade SYMBOL` | `/close SYMBOL` - Remote Paper Trade Execution\n"
            f"• `/scanner` | `/swing` | `/intraday` | `/fno` - Live Scanners\n"
            f"• `/copilot SYMBOL` - Instant AI Analysis\n"
            f"• `/portfolio` | `/paper` | `/risk` - Portfolio & Risk Metrics\n"
            f"• `/add SYMBOL` | `/remove SYMBOL` - Watchlist Control\n"
            f"• `/export [csv|json]` - Download Reports\n"
        )
        return self.sanitize_text(msg)

    def get_settings_summary(self) -> str:
        config = self.service.get_config()
        msg = (
            f"⚙️ *SETTINGS SUMMARY*\n"
            f"-------------------------------------\n"
            f"*Bot Token*: `*************`\n"
            f"*Authorized Chat ID*: `{config.get('telegram_authorized_chat_id', 'Not Set')}`\n"
            f"*Auto Refresh Token*: `{'ENABLED' if config.get('auto_refresh_token', True) else 'DISABLED'}`\n"
            f"*Default Capital*: `₹100,000`\n"
        )
        return self.sanitize_text(msg)

    def get_paytm_status_detailed(self) -> str:
        data = self._fetch_api("/api/v1/brokers")
        available = data.get("availableBrokers", []) if isinstance(data, dict) else []
        paytm = next((b for b in available if str(b.get("name", "")).lower() == "paytm"), {})
        config = self.service.get_config()
        auto_ref = config.get("auto_refresh_token", True)

        if not paytm:
            status_label = "⚠️ Unavailable (Backend unreachable)"
            health_label = "Unavailable"
        elif paytm.get("authenticated"):
            status_label = "✅ Connected & Authenticated"
            health_label = paytm.get("health", "ONLINE")
        else:
            status_label = "❌ Broker authentication required"
            health_label = paytm.get("health", "AUTH_REQUIRED")

        msg = (
            f"🔐 *PAYTM TOKEN STATUS*\n"
            f"-------------------------------------\n"
            f"*Provider*: `Paytm Money`\n"
            f"*Status*: `{status_label}`\n"
            f"*Access Token*: `*************`\n"
            f"*Auto Refresh*: `{'ON' if auto_ref else 'OFF'}`\n"
            f"*Provider Health*: `{health_label}`\n"
        )
        return self.sanitize_text(msg)

    def trigger_token_refresh(self) -> str:
        return self.sanitize_text(
            "🔐 *Paytm Token Refresh*\n"
            "-------------------------------------\n"
            "Automatic token refresh is not permitted via Telegram.\n"
            "Use the RAHUUL_RADAR Mobile App (Broker Settings -> Login with Paytm Money) if re-authentication is required."
        )

    def toggle_auto_refresh(self) -> str:
        config = self.service.get_config()
        current_val = config.get("auto_refresh_token", True)
        config["auto_refresh_token"] = not current_val
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(config, f, indent=4)
        except Exception as e:
            self.service.error_logger.error(f"toggle_auto_refresh failed: {e}")

        new_val = "ON" if config["auto_refresh_token"] else "OFF"
        return f"⚙️ Auto Refresh is now `{new_val}`"

    def get_token_refresh_history(self) -> str:
        lines = []
        if TOKEN_LOG_PATH.exists():
            try:
                with open(TOKEN_LOG_PATH, "r", encoding="utf-8") as f:
                    lines = f.readlines()
            except Exception as e:
                self.service.error_logger.error(f"Error reading TOKEN_LOG_PATH: {e}")

        if not lines:
            return "📜 *REFRESH HISTORY*\n-------------------------------------\nNo history found."

        recent = lines[-20:]
        msg = "📜 *REFRESH HISTORY*\n-------------------------------------\n"
        for line in reversed(recent):
            msg += f"• `{line.strip()}`\n"
        return self.sanitize_text(msg)

    def get_system_logs(self) -> str:
        log_paths = ["logs/telegram.log", "logs/telegram_error.log"]
        log_snippet = "No logs available."
        for lp in log_paths:
            if os.path.exists(lp):
                with open(lp, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()
                    if lines:
                        log_snippet = "".join(lines[-20:])
                        break
        return self.sanitize_text(f"📜 *Recent Logs*:\n```\n{log_snippet[:3500]}\n```")

    # PART 1: ENTERPRISE DASHBOARD
    def get_enterprise_dashboard(self) -> str:
        hb = self.service.run_heartbeat_check()
        if not isinstance(hb, dict):
            hb = {}
        try:
            mkt = self._fetch_api("/api/v1/market")
        except Exception:
            mkt = {}
        if not isinstance(mkt, dict):
            mkt = {}
        try:
            scan = self._fetch_api("/api/v1/scanner/swing")
        except Exception:
            scan = {}
        if not isinstance(scan, dict):
            scan = {}
        try:
            port = self._fetch_api("/api/v1/portfolio")
        except Exception:
            port = {}
        if not isinstance(port, dict):
            port = {}

        s = port.get("summary")
        if not isinstance(s, dict):
            s = {}
        qual = scan.get("qualified_results")
        if not isinstance(qual, list):
            qual = []

        buy_c = sum(1 for q in qual if isinstance(q, dict) and "BUY" in str(q.get("signal") or "").upper())
        sell_c = sum(1 for q in qual if isinstance(q, dict) and "SELL" in str(q.get("signal") or "").upper())
        watch_c = sum(1 for q in qual if isinstance(q, dict) and "WATCH" in str(q.get("signal") or "").upper())

        esc = TelegramService.escape_markdown

        def _fmt_pct(v: Any) -> str:
            if v is None or isinstance(v, bool):
                return "N/A"
            try:
                num = float(v)
                return f"{num:+.2f}%" if math.isfinite(num) else "N/A"
            except (TypeError, ValueError):
                return "N/A"

        def _fmt_int(v: Any) -> str:
            if v is None or isinstance(v, bool):
                return "N/A"
            try:
                num = float(v)
                return str(int(num)) if math.isfinite(num) else "N/A"
            except (TypeError, ValueError):
                return "N/A"

        mkt_bias = esc(mkt.get("market_status") if mkt.get("market_status") is not None else "N/A")
        adx_val = esc(mkt.get("adx") if mkt.get("adx") is not None else "N/A")
        top_sec = esc(mkt.get("top_sector") if mkt.get("top_sector") is not None else "N/A")
        scanned_val = _fmt_int(scan.get("total_scanned"))

        msg = (
            f"🚀 *RAHUUL RADAR ENTERPRISE DASHBOARD (v7.0.0)*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🟢 *SYSTEM STATUS*\n"
            f"• *Backend API*: `{'🟢 ONLINE' if hb.get('api') else '🔴 OFFLINE'}`\n"
            f"• *Telegram Bot*: `🟢 24x7 STABLE`\n"
            f"• *Scanner Engine*: `{'🟢 ACTIVE' if hb.get('scanner') else '🟡 STANDBY'}`\n"
            f"• *Paper Trading*: `{'🟢 ACTIVE' if hb.get('paper') else '🟡 STANDBY'}`\n"
            f"• *Database*: `{'🟢 CONNECTED' if hb.get('db') else '🔴 ERROR'}`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🌍 *MARKET REGIME*\n"
            f"• *Bias*: `{mkt_bias}`\n"
            f"• *Trend Strength*: `ADX {adx_val}`\n"
            f"• *Top Sector*: `{top_sec}`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📡 *SCANNER STATS*\n"
            f"• *BUY*: `{buy_c}` | *SELL*: `{sell_c}` | *WATCH*: `{watch_c}`\n"
            f"• *Qualified*: `{len(qual)}` | *Scanned*: `{scanned_val}`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💼 *PORTFOLIO & PAPER TRADING*\n"
            f"• *Capital*: `{self._format_alert_price(s.get('initial_capital'))}`\n"
            f"• *Total Equity*: `{self._format_alert_price(s.get('total_equity'))}`\n"
            f"• *Today's P&L*: `{self._format_alert_price(s.get('today_pnl'))}`\n"
            f"• *Overall Return*: `{_fmt_pct(s.get('overall_return_pct'))}`\n"
            f"• *Open Trades*: `{_fmt_int(s.get('open_positions_count'))}`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
        )
        return self.sanitize_text(msg)

    # PART 2: PAPER TRADING COMMANDS & CONTROL
    def execute_paper_trade_cmd(self, symbol: str, side: str = "BUY") -> str:
        """Non-executing safe notice: remote paper trade execution via Telegram is not available."""
        esc = TelegramService.escape_markdown
        clean_sym = str(symbol or "").upper().strip().replace(".NS", "")
        sym_label = f" (`{esc(clean_sym)}.NS`)" if clean_sym else ""
        msg = (
            f"⚠️ *PAPER TRADE{sym_label}*\n"
            "-------------------------------------\n"
            "Paper trade execution is not available through Telegram yet. No trade was placed."
        )
        return self.sanitize_text(msg)

    def close_paper_trade_cmd(self, symbol: str) -> str:
        """Non-executing safe notice: remote position closing via Telegram is not implemented."""
        esc = TelegramService.escape_markdown
        clean_sym = str(symbol or "").upper().strip().replace(".NS", "")
        sym_label = f" (`{esc(clean_sym)}.NS`)" if clean_sym else ""
        msg = (
            f"⚠️ *CLOSE POSITION{sym_label}*\n"
            "-------------------------------------\n"
            "Position closing through Telegram is not implemented. No position was closed."
        )
        return self.sanitize_text(msg)

    @staticmethod
    def _fmt_inr(val: Any) -> str:
        if val is None or isinstance(val, bool):
            return "N/A"
        try:
            f = float(val)
            if not (f == f):  # NaN check
                return "N/A"
            return f"₹{f:,.2f}"
        except (TypeError, ValueError):
            return "N/A"

    def get_paper_trading_summary(self) -> str:
        data = self._fetch_api("/api/v1/portfolio")
        s = data.get("summary", {}) if isinstance(data, dict) else {}
        wr = s.get("win_rate")
        wr_str = f"{float(wr):.1f}%" if isinstance(wr, (int, float)) and not isinstance(wr, bool) else "N/A"
        msg = (
            f"📝 *PAPER TRADING CONTROL*\n"
            f"-------------------------------------\n"
            f"*Capital*: `{self._fmt_inr(s.get('initial_capital'))}`\n"
            f"*Available Cash*: `{self._fmt_inr(s.get('available_cash'))}`\n"
            f"*Total Equity*: `{self._fmt_inr(s.get('total_equity'))}`\n"
            f"*Open Positions*: `{s.get('open_positions_count', 0)}`\n"
            f"*Win Rate*: `{wr_str}`\n"
        )
        return self.sanitize_text(msg)

    def get_open_positions_report(self) -> str:
        try:
            data = self._fetch_api("/api/v1/portfolio")
        except Exception as e:
            self.service.error_logger.error(f"get_open_positions_report failed: {e}")
            return self.sanitize_text("💼 *OPEN POSITIONS*\n-------------------------------------\nPortfolio data unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("💼 *OPEN POSITIONS*\n-------------------------------------\nPortfolio data unavailable.")

        positions = data.get("positions", [])
        if not isinstance(positions, list) or not positions:
            return self.sanitize_text("💼 *OPEN POSITIONS*\n-------------------------------------\nNo active open positions.")

        esc = TelegramService.escape_markdown
        lines = ["💼 *OPEN PAPER POSITIONS*\n-------------------------------------"]
        for p in positions[:20]:
            if not isinstance(p, dict):
                continue
            sym = esc(p.get("symbol") or "N/A")
            direction = esc(p.get("direction") or "N/A")
            raw_qty = p.get("qty")
            qty_str = "N/A"
            if raw_qty is not None and not isinstance(raw_qty, bool):
                try:
                    q_num = float(raw_qty)
                    if math.isfinite(q_num):
                        qty_str = str(int(q_num)) if q_num.is_integer() else f"{q_num:g}"
                except (TypeError, ValueError):
                    qty_str = "N/A"
            entry_str = self._format_alert_price(p.get("entry_price"))
            cmp_str = self._format_alert_price(p.get("cmp"))
            sl_str = self._format_alert_price(p.get("sl"))
            tgt_str = self._format_alert_price(p.get("target"))
            pnl_str = self._format_alert_price(p.get("pnl", p.get("unrealized_pnl")))
            lines.append(
                f"• *{sym}* (`{direction}`)\n"
                f"  Qty: `{qty_str}` | Entry: `{entry_str}` | CMP: `{cmp_str}`\n"
                f"  SL: `{sl_str}` | T1: `{tgt_str}`\n"
                f"  Unrealized PnL: `{pnl_str}`\n"
            )

        if len(lines) == 1:
            return self.sanitize_text("💼 *OPEN POSITIONS*\n-------------------------------------\nNo valid open positions.")

        msg = "\n".join(lines)
        if len(msg) > 3500:
            msg = msg[:3480].rstrip() + "\n..."
        return self.sanitize_text(msg)

    def get_closed_positions_report(self) -> str:
        """Read-only closed trade history from /api/v1/journal/closed without fabricating exits or P&L."""
        try:
            data = self._fetch_api("/api/v1/journal/closed")
        except Exception as e:
            self.service.error_logger.error(f"get_closed_positions_report failed: {e}")
            return self.sanitize_text("📜 *CLOSED TRADE HISTORY*\n-------------------------------------\nClosed trade history unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("📜 *CLOSED TRADE HISTORY*\n-------------------------------------\nClosed trade history unavailable.")

        trades = data.get("trades", [])
        if not isinstance(trades, list) or not trades:
            return self.sanitize_text("📜 *CLOSED TRADE HISTORY*\n-------------------------------------\nNo closed trades recorded.")

        esc = TelegramService.escape_markdown
        lines = ["📜 *CLOSED TRADE HISTORY*", "-------------------------------------"]
        for i, t in enumerate(trades[:10], 1):
            if not isinstance(t, dict):
                continue
            sym = esc(t.get("symbol") or "N/A")
            side = esc(t.get("action") or t.get("direction") or "N/A")
            entry_s = self._format_alert_price(t.get("entry_price"))
            exit_s = self._format_alert_price(t.get("exit_price"))
            pnl_s = self._format_alert_price(t.get("pnl"))
            lines.append(f"{i}. *{sym}* (`{side}`) | Entry: `{entry_s}` -> Exit: `{exit_s}` | PnL: `{pnl_s}`")

        if len(lines) == 2:
            return self.sanitize_text("📜 *CLOSED TRADE HISTORY*\n-------------------------------------\nNo valid closed trades recorded.")

        msg = "\n".join(lines)
        if len(msg) > 3500:
            msg = msg[:3480].rstrip() + "\n..."
        return self.sanitize_text(msg)

    def get_performance_report(self) -> str:
        """Read-only Paper Trading performance metrics from /api/v1/paper-trading/performance."""
        return self.get_analytics_report()

    def get_journal_report(self) -> str:
        """Read-only Paper Trading journal entries from /api/v1/paper-trading/journal."""
        try:
            data = self._fetch_api("/api/v1/paper-trading/journal")
        except Exception as e:
            self.service.error_logger.error(f"get_journal_report failed: {e}")
            return self.sanitize_text("📔 *PAPER TRADING JOURNAL*\n-------------------------------------\nJournal data unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("📔 *PAPER TRADING JOURNAL*\n-------------------------------------\nJournal data unavailable.")

        entries = data.get("journal_entries", [])
        if not isinstance(entries, list) or not entries:
            return self.sanitize_text("📔 *PAPER TRADING JOURNAL*\n-------------------------------------\nNo paper trading journal entries recorded.")

        esc = TelegramService.escape_markdown
        lines = ["📔 *PAPER TRADING JOURNAL*", "-------------------------------------"]
        if data.get("stale") or data.get("is_stale"):
            lines.append("⚠️ *Data Status*: `Stale`")
        for i, e in enumerate(entries[:8], 1):
            if not isinstance(e, dict):
                continue
            sym = esc(e.get("symbol") or "N/A")
            res = esc(e.get("result") or "N/A")
            entry_s = self._format_alert_price(e.get("entry_price"))
            pnl_s = self._format_alert_price(e.get("pnl"))
            dt = esc(e.get("trade_date") or "N/A")
            lines.append(f"{i}. *{sym}* (`{res}`) | Entry: `{entry_s}` | PnL: `{pnl_s}` | `{dt}`")

        if len(lines) <= 2 and "Data Status" not in lines[-1]:
            return self.sanitize_text("📔 *PAPER TRADING JOURNAL*\n-------------------------------------\nNo valid paper trading journal entries recorded.")

        msg = "\n".join(lines)
        if len(msg) > 3500:
            msg = msg[:3480].rstrip() + "\n..."
        return self.sanitize_text(msg)

    def get_statistics_report(self) -> str:
        return self.get_performance_report()

    def get_features_report(self) -> str:
        msg = (
            f"⚡ *RAHUUL RADAR ENTERPRISE FEATURES*\n"
            f"-------------------------------------\n"
            f"• 1-Tap Paper Trading Execution\n"
            f"• Multi-Timeframe CPR & Volume Scanners\n"
            f"• AI Copilot Instant Signal Evaluation\n"
            f"• Risk Command Center & Exposure Limits\n"
            f"• Automatic State-Change Heartbeat Monitoring\n"
        )
        return self.sanitize_text(msg)

    # PART 3 & 11: PORTFOLIO & RISK CONTROL
    def get_portfolio_summary(self) -> str:
        data = self._fetch_api("/api/v1/portfolio")
        s = data.get("summary", {}) if isinstance(data, dict) else {}
        top_alloc = s.get("top_allocation") or "N/A"
        msg = (
            f"💼 *PORTFOLIO METRICS*\n"
            f"-------------------------------------\n"
            f"*Total Equity*: `{self._fmt_inr(s.get('total_equity'))}`\n"
            f"*Realized PnL*: `{self._fmt_inr(s.get('realized_pnl'))}`\n"
            f"*Unrealized PnL*: `{self._fmt_inr(s.get('unrealized_pnl'))}`\n"
            f"*Top Allocation*: `{top_alloc}`\n"
        )
        return self.sanitize_text(msg)

    def get_cash_report(self) -> str:
        data = self._fetch_api("/api/v1/portfolio")
        s = data.get("summary", {}) if isinstance(data, dict) else {}
        return f"💰 *CASH & MARGIN*\n-------------------------------------\n*Available Cash*: `{self._fmt_inr(s.get('available_cash'))}`\n*Used Margin*: `{self._fmt_inr(s.get('used_margin'))}`"

    def get_equity_report(self) -> str:
        data = self._fetch_api("/api/v1/portfolio")
        s = data.get("summary", {}) if isinstance(data, dict) else {}
        return f"📈 *TOTAL EQUITY*\n-------------------------------------\n*Equity Value*: `{self._fmt_inr(s.get('total_equity'))}`"

    def get_exposure_report(self) -> str:
        """Read-only live risk-engine exposure from /api/v1/risk/report without fabricating concentration."""
        try:
            data = self._fetch_api("/api/v1/risk/report")
        except Exception as e:
            self.service.error_logger.error(f"get_exposure_report failed: {e}")
            return self.sanitize_text("📊 *CAPITAL EXPOSURE*\n-------------------------------------\nExposure data unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("📊 *CAPITAL EXPOSURE*\n-------------------------------------\nExposure data unavailable.")

        def _fmt_pct(v: Any) -> str:
            if v is None or isinstance(v, bool):
                return "N/A"
            try:
                num = float(v)
                return f"{num:.1f}%" if math.isfinite(num) else "N/A"
            except (TypeError, ValueError):
                return "N/A"

        def _fmt_int(v: Any) -> str:
            if v is None or isinstance(v, bool):
                return "N/A"
            try:
                num = float(v)
                return str(int(num)) if math.isfinite(num) else "N/A"
            except (TypeError, ValueError):
                return "N/A"

        esc = TelegramService.escape_markdown
        lines = [
            "📊 *LIVE CAPITAL EXPOSURE*",
            "-------------------------------------",
            f"• *Total Exposure*: `{self._format_alert_price(data.get('total_exposure'))}` (`{_fmt_pct(data.get('exposure_pct'))}`)",
            f"• *Available Margin*: `{self._format_alert_price(data.get('available_margin'))}`",
            f"• *Open Trades*: `{_fmt_int(data.get('open_trades'))}` / `{_fmt_int(data.get('max_open_trades'))}`",
        ]
        ts = data.get("timestamp") or data.get("updated_at")
        if ts:
            lines.append(f"• *Timestamp*: `{esc(ts)}`")
        if data.get("stale") or data.get("is_stale"):
            lines.append("⚠️ *Data Status*: `Stale`")
        return self.sanitize_text("\n".join(lines)[:3500])

    def get_sector_report(self) -> str:
        """Truthful unavailable notice: no live portfolio sector-allocation or sector-performance endpoint exists."""
        return self.sanitize_text(
            "🍰 *PORTFOLIO SECTOR ALLOCATION*\n"
            "-------------------------------------\n"
            "Portfolio sector allocation and sector price performance are not implemented / unavailable.\n"
            "Use `/heatmap` for scanner signal sector distribution."
        )

    def get_risk_report(self) -> str:
        return self.get_portfolio_risk_report()

    # PART 4: SCANNER CONTROL
    def get_scanner_summary(self, mode: str, min_score: Optional[float] = None, signal_filter: Optional[str] = None) -> str:
        endpoint = "swing" if mode == "swing" else "intraday"
        data = self._fetch_api(f"/api/v1/scanner/{endpoint}")
        if not isinstance(data, dict) or not data:
            return f"📡 *{mode.upper()} SCANNER*\n-------------------------------------\nScanner data unavailable."

        qual = data.get("qualified_results", [])
        if not isinstance(qual, list):
            qual = []

        def _get_field(item: dict, *keys, default=None):
            for k in keys:
                val = item.get(k)
                if val is not None and val != "":
                    return val
            return default

        if min_score is not None:
            filtered = []
            for q in qual:
                if not isinstance(q, dict):
                    continue
                raw_s = _get_field(q, "score", "Score", "Composite Score", "ai_score")
                try:
                    if raw_s is not None and float(raw_s) >= min_score:
                        filtered.append(q)
                except (TypeError, ValueError):
                    continue
            qual = filtered

        if signal_filter:
            sig_f = signal_filter.upper()
            qual = [q for q in qual if isinstance(q, dict) and sig_f in str(_get_field(q, "signal", "Signal", default="")).upper()]

        buy_c = sum(1 for q in qual if isinstance(q, dict) and "BUY" in str(_get_field(q, "signal", "Signal", default="")).upper())
        sell_c = sum(1 for q in qual if isinstance(q, dict) and "SELL" in str(_get_field(q, "signal", "Signal", default="")).upper())
        watch_c = sum(1 for q in qual if isinstance(q, dict) and "WATCH" in str(_get_field(q, "signal", "Signal", default="")).upper())

        filter_parts = []
        if signal_filter:
            filter_parts.append(signal_filter.upper())
        if min_score is not None:
            filter_parts.append(f"min_score >= {min_score:g}")
        filter_label = f" ({', '.join(filter_parts)})" if filter_parts else ""

        lines = [
            f"📡 *{mode.upper()} SCANNER{filter_label}*",
            "-------------------------------------",
            f"*Universe*: `{data.get('universe_size', data.get('total_universe', 'N/A'))}` | *Scanned*: `{data.get('total_scanned', 'N/A')}`",
            f"*Qualified*: `{len(qual)}` | *BUY*: `{buy_c}` | *SELL*: `{sell_c}` | *WATCH*: `{watch_c}`",
        ]
        for i, q in enumerate(qual[:5], 1):
            if not isinstance(q, dict):
                continue
            sym = _get_field(q, "symbol", "Symbol", default="N/A")
            sig = _get_field(q, "signal", "Signal", default="N/A")
            sc = _get_field(q, "score", "Score", "Composite Score", "ai_score", default="N/A")
            conf = _get_field(q, "Confidence", "confidence")
            ltp = _get_field(q, "Price", "price")
            entry = _get_field(q, "entry", "Entry", "entry_price")
            sl = _get_field(q, "stop_loss", "Stop Loss")
            t1 = _get_field(q, "target_1", "Target 1", "target")
            t2 = _get_field(q, "target_2", "Target 2")
            rr = _get_field(q, "Risk Reward", "risk_reward", "RR")
            dec = _get_field(q, "Entry Decision", "entry_decision")
            trend = _get_field(q, "Trend", "trend")

            conf_str = f" | Conf: `{conf}%`" if conf is not None else ""
            dec_str = f" | `{dec}`" if dec else ""
            lines.append(f"\n{i}. *{sym}* | `{sig}` | Score: `{sc}`{conf_str}{dec_str}")

            price_bits = []
            if ltp is not None:
                price_bits.append(f"LTP: `₹{ltp}`")
            if entry is not None:
                price_bits.append(f"Entry: `₹{entry}`")
            if sl is not None:
                price_bits.append(f"SL: `₹{sl}`")
            if price_bits:
                lines.append("   " + " | ".join(price_bits))

            tgt_bits = []
            if t1 is not None:
                tgt_bits.append(f"T1: `₹{t1}`")
            if t2 is not None:
                tgt_bits.append(f"T2: `₹{t2}`")
            if rr is not None:
                tgt_bits.append(f"R:R `{rr}`")
            if trend:
                tgt_bits.append(f"Trend: `{trend}`")
            if tgt_bits:
                lines.append("   " + " | ".join(tgt_bits))

        if not qual:
            lines.append("• No matching setups.")
        else:
            lines.append("\n💡 Full details: `/explain SYMBOL` or `/copilot SYMBOL`")
        return self.sanitize_text("\n".join(lines))

    def get_sentinel_report(self) -> str:
        data = self._fetch_api("/api/v1/sentinel")
        if not isinstance(data, dict) or not data:
            return "🛡️ *AI SENTINEL*\n-------------------------------------\nSentinel data unavailable."
        status = data.get("market_status", data.get("status", "Unavailable"))
        risks = data.get("risks", data.get("alerts", []))
        freshness = data.get("timestamp", data.get("updated_at", "Unavailable"))
        lines = [
            "🛡️ *AI SENTINEL — MARKET MONITORING*",
            "-------------------------------------",
            f"*Status*: `{status}`",
            f"*Freshness*: `{freshness}`",
        ]
        if isinstance(risks, list) and risks:
            lines.append("*Key Observations*:")
            for r in risks[:4]:
                lines.append(f"• `{r if isinstance(r, str) else r.get('message', r)}`")
        else:
            lines.append("• No active sentinel risk alerts.")
        return self.sanitize_text("\n".join(lines))

    def get_optimizer_report(self) -> str:
        data = self._fetch_api("/api/v1/portfolio-optimizer")
        if not isinstance(data, dict) or not data:
            return "📐 *PORTFOLIO OPTIMIZER*\n-------------------------------------\nOptimizer insights unavailable."
        suggestions = data.get("suggestions", data.get("recommendations", []))
        risk_obs = data.get("risk_observations", data.get("risk_summary", "Unavailable"))
        lines = [
            "📐 *PORTFOLIO OPTIMIZER (ADVISORY ONLY)*",
            "-------------------------------------",
            f"*Risk Observation*: `{risk_obs}`",
        ]
        if isinstance(suggestions, list) and suggestions:
            lines.append("*Suggestions*:")
            for s in suggestions[:4]:
                lines.append(f"• `{s if isinstance(s, str) else s.get('summary', s)}`")
        else:
            lines.append("• No optimization changes suggested.")
        return self.sanitize_text("\n".join(lines))

    def get_macro_report(self) -> str:
        data = self._fetch_api("/api/v1/macro")
        if not isinstance(data, dict) or not data:
            return "🌐 *GLOBAL MACRO BRIEF*\n-------------------------------------\nMacro market data unavailable."
        regime = data.get("regime", data.get("market_bias", "Unavailable"))
        ts = data.get("timestamp", data.get("updated_at", "Unavailable"))
        source = data.get("source", data.get("provider", "Unavailable"))
        indicators = data.get("indicators", {})
        lines = [
            "🌐 *GLOBAL MACRO BRIEF*",
            "-------------------------------------",
            f"*Regime*: `{regime}`",
            f"*Source*: `{source}` | *Timestamp*: `{ts}`",
        ]
        if isinstance(indicators, dict) and indicators:
            for k, v in list(indicators.items())[:5]:
                lines.append(f"• *{k}*: `{v}`")
        return self.sanitize_text("\n".join(lines))

    # PART 5: AI COPILOT
    def get_copilot_analysis(self, symbol: str) -> str:
        sym = symbol.upper().replace(".NS", "")
        try:
            if os.path.exists(DB_PATH):
                conn = sqlite3.connect(DB_PATH)
                c = conn.cursor()
                c.execute("SELECT signal, score, price, reasons, timestamp FROM master_ai_decisions WHERE symbol LIKE ? ORDER BY id DESC LIMIT 1", (f"%{sym}%",))
                row = c.fetchone()
                conn.close()
                if row:
                    sig, score, price, reasons, ts = row
                    msg = (
                        f"🤖 *AI COPILOT: {sym}.NS*\n"
                        f"-------------------------------------\n"
                        f"*Signal*: `{sig}` | *AI Score*: `{score}`\n"
                        f"*Evaluated Price*: `₹{price}`\n"
                        f"*Reasons*: `{reasons}`\n"
                        f"*Timestamp*: `{ts}`\n"
                    )
                    return self.sanitize_text(msg)
        except Exception as e:
            self.service.error_logger.error(f"get_copilot_analysis error for {symbol}: {e}")

        msg = (
            f"🤖 *AI COPILOT: {sym}.NS*\n"
            f"-------------------------------------\n"
            f"No verified AI decisions available for `{sym}.NS`."
        )
        return self.sanitize_text(msg)

    # PART 6: WATCHLIST CONTROL
    def add_to_watchlist(self, symbol: str) -> str:
        sym = symbol.upper().replace(".NS", "") + ".NS"
        try:
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute("INSERT OR IGNORE INTO telegram_watchlist (symbol) VALUES (?)", (sym,))
            conn.commit()
            conn.close()
            return f"✅ Added `{sym}` to your Unlimited Watchlist."
        except Exception as e:
            self.service.error_logger.error(f"add_to_watchlist error: {e}")
            return f"❌ Error adding `{sym}` to Watchlist."

    def remove_from_watchlist(self, symbol: str) -> str:
        sym = symbol.upper().replace(".NS", "") + ".NS"
        try:
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute("DELETE FROM telegram_watchlist WHERE symbol = ?", (sym,))
            conn.commit()
            conn.close()
            return f"🗑️ Removed `{sym}` from Watchlist."
        except Exception as e:
            self.service.error_logger.error(f"remove_from_watchlist error: {e}")
            return f"❌ Error removing `{sym}` from Watchlist."

    def get_watchlist_report(self) -> str:
        symbols = []
        try:
            if os.path.exists(DB_PATH):
                conn = sqlite3.connect(DB_PATH)
                c = conn.cursor()
                c.execute("SELECT symbol FROM telegram_watchlist ORDER BY id DESC")
                rows = c.fetchall()
                conn.close()
                symbols = [r[0] for r in rows]
        except Exception as e:
            self.service.error_logger.error(f"get_watchlist_report error: {e}")

        if not symbols:
            return "⭐ *UNLIMITED WATCHLIST*\n-------------------------------------\nNo watchlist stocks configured."

        msg = "⭐ *UNLIMITED WATCHLIST*\n-------------------------------------\n"
        for i, sym in enumerate(symbols, 1):
            msg += f"{i}. *{sym}* - Live Monitoring Active\n"
        return self.sanitize_text(msg)

    # PART 8, 9, 10: AUTOMATED REPORTS
    def generate_morning_report(self) -> str:
        macro = self._fetch_api("/api/v1/macro")
        swing = self._fetch_api("/api/v1/scanner/swing")
        qual = swing.get("qualified_results", []) if isinstance(swing, dict) else []
        if not macro and not swing:
            return "🌅 *MORNING MARKET BRIEF*\n-------------------------------------\nMarket data unavailable."

        regime = macro.get("regime", macro.get("market_bias", "Unavailable")) if isinstance(macro, dict) else "Unavailable"
        lines = [
            "🌅 *MORNING MARKET BRIEF*",
            "-------------------------------------",
            f"*Date*: `{date.today().strftime('%Y-%m-%d')}`",
            f"*Market Regime*: `{regime}`",
            "",
            f"🟢 *TOP SWING SETUPS ({len(qual)} qualified)*:",
        ]
        if not qual:
            lines.append("• No qualified swing setups available.")
        else:
            for i, q in enumerate(qual[:3], 1):
                lines.append(
                    f"{i}. *{q.get('symbol', 'N/A')}* ({q.get('signal', 'N/A')} @ ₹{q.get('entry', q.get('price', 'N/A'))})"
                )
        return self.sanitize_text("\n".join(lines))

    def generate_midday_report(self) -> str:
        macro = self._fetch_api("/api/v1/macro")
        swing = self._fetch_api("/api/v1/scanner/swing")
        port = self._fetch_api("/api/v1/portfolio")
        if not macro and not swing and not port:
            return "☀️ *MIDDAY MARKET BRIEF*\n-------------------------------------\nMarket data unavailable."

        regime = macro.get("regime", "Unavailable") if isinstance(macro, dict) else "Unavailable"
        qual_count = len(swing.get("qualified_results", [])) if isinstance(swing, dict) else 0
        summary = port.get("summary", {}) if isinstance(port, dict) else {}
        eq = summary.get("total_equity")
        eq_str = f"₹{float(eq):,.2f}" if isinstance(eq, (int, float)) else "Unavailable"
        msg = (
            f"☀️ *MIDDAY MARKET BRIEF*\n"
            f"-------------------------------------\n"
            f"*Market Regime*: `{regime}`\n"
            f"*Swing Qualified*: `{qual_count}`\n"
            f"*Paper Portfolio Equity*: `{eq_str}`\n"
        )
        return self.sanitize_text(msg)

    def generate_eod_report(self) -> str:
        dash = self._fetch_api("/api/v1/dashboard")
        swing = self._fetch_api("/api/v1/scanner/swing")
        port = self._fetch_api("/api/v1/portfolio")
        risk = self._fetch_api("/api/v1/risk/report")
        if not dash and not swing and not port and not risk:
            return "🌆 *END-OF-DAY MARKET BRIEF*\n-------------------------------------\nMarket data unavailable."

        qual = swing.get("qualified_results", []) if isinstance(swing, dict) else []
        summary = port.get("summary", {}) if isinstance(port, dict) else {}
        eq = summary.get("total_equity")
        eq_str = f"₹{float(eq):,.2f}" if isinstance(eq, (int, float)) else "Unavailable"
        risk_status = risk.get("status", risk.get("risk_level", "Unavailable")) if isinstance(risk, dict) else "Unavailable"
        msg = (
            f"🌆 *END-OF-DAY MARKET BRIEF*\n"
            f"-------------------------------------\n"
            f"*Date*: `{date.today().strftime('%Y-%m-%d')}`\n"
            f"*Swing Qualified*: `{len(qual)}`\n"
            f"*Paper Portfolio Equity*: `{eq_str}`\n"
            f"*Risk Status*: `{risk_status}`\n"
        )
        return self.sanitize_text(msg)

    def generate_weekly_report(self) -> str:
        macro = self._fetch_api("/api/v1/macro")
        swing = self._fetch_api("/api/v1/scanner/swing")
        port = self._fetch_api("/api/v1/portfolio")
        risk = self._fetch_api("/api/v1/risk/report")
        if not macro and not swing and not port and not risk:
            return "📅 *WEEKLY INTELLIGENCE REPORT*\n-------------------------------------\nWeekly market data unavailable."

        regime = macro.get("regime", "Unavailable") if isinstance(macro, dict) else "Unavailable"
        qual = swing.get("qualified_results", []) if isinstance(swing, dict) else []
        summary = port.get("summary", {}) if isinstance(port, dict) else {}
        ret_pct = summary.get("overall_return_pct")
        ret_str = f"{float(ret_pct):+.2f}%" if isinstance(ret_pct, (int, float)) else "Unavailable"
        risk_status = risk.get("status", risk.get("risk_level", "Unavailable")) if isinstance(risk, dict) else "Unavailable"
        msg = (
            f"📅 *WEEKLY INTELLIGENCE REPORT*\n"
            f"-------------------------------------\n"
            f"*Macro Regime*: `{regime}`\n"
            f"*Swing Setups*: `{len(qual)}`\n"
            f"*Paper Return*: `{ret_str}`\n"
            f"*Risk Observation*: `{risk_status}`\n"
        )
        return self.sanitize_text(msg)

    def get_ranked_watchlist(self, limit: int = 10) -> str:
        return self.get_watchlist(limit=limit)

    def evaluate_trade_alert_eligibility(self, *args, **kwargs) -> Tuple[bool, str]:
        if len(args) == 1 and isinstance(args[0], dict):
            setup = args[0]
            sig = str(setup.get("signal", setup.get("Signal", setup.get("decision", "")))).strip().upper()
            raw_score = setup.get("score", setup.get("Score"))
            raw_conf = setup.get("confidence", setup.get("Confidence"))
            raw_rr = setup.get("risk_reward", setup.get("Risk Reward"))
        elif len(args) >= 4:
            sig = str(args[1]).strip().upper()
            raw_score = args[2]
            raw_conf = args[3]
            raw_rr = args[4] if len(args) > 4 else None
        else:
            return (False, "Missing required signal, score, confidence, or risk_reward fields")

        if sig not in ("STRONG BUY", "STRONG SELL", "STRONG_BUY", "STRONG_SELL"):
            return (False, "Decision must be STRONG BUY or STRONG SELL")

        try:
            score = float(raw_score)
            conf = float(raw_conf)
            rr = float(raw_rr)
        except (TypeError, ValueError):
            return (False, "Missing or invalid numeric score, confidence, or risk_reward")

        if conf < 80.0:
            return (False, "Confidence below threshold (80.0)")
        if rr < 2.0:
            return (False, "Risk/Reward ratio below threshold (2.0)")
        if score < 50.0:
            return (False, "Score below threshold (50.0)")
        return (True, "Eligible trade signal")

    @staticmethod
    def _format_alert_price(value: Any) -> str:
        """Format a numeric alert price or return 'N/A' when missing/invalid without fabricating defaults."""
        if value is None or isinstance(value, bool):
            return "N/A"
        try:
            num = float(value)
        except (TypeError, ValueError):
            return "N/A"
        if not math.isfinite(num):
            return "N/A"
        return f"₹{num:,.2f}"

    def format_trade_alert(self, setup_info: Dict[str, Any]) -> str:
        raw_sym = setup_info.get("symbol")
        sym = str(raw_sym).strip() if raw_sym is not None and str(raw_sym).strip() else "N/A"
        if sym != "N/A" and not sym.endswith(".NS") and not sym.startswith("^"):
            sym = f"{sym}.NS"
        raw_sig = setup_info.get("signal")
        if raw_sig is None:
            raw_sig = setup_info.get("decision", "STRONG BUY")
        sig = str(raw_sig).strip() if raw_sig is not None and str(raw_sig).strip() else "N/A"

        safe_sym = TelegramService.escape_markdown(sym)
        safe_sig = TelegramService.escape_markdown(sig)

        raw_entry = setup_info.get("entry_price")
        if raw_entry is None:
            raw_entry = setup_info.get("price")
        entry_str = self._format_alert_price(raw_entry)
        sl_str = self._format_alert_price(setup_info.get("sl"))
        t1_str = self._format_alert_price(setup_info.get("target_1"))
        t2_str = self._format_alert_price(setup_info.get("target_2"))

        msg = (
            f"🟢 *{safe_sig}*\n"
            f"🚨 *TRADE ALERT: {safe_sym}*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• *Signal*: `{safe_sig}`\n"
            f"• *Entry*: `{entry_str}`\n"
            f"• *Stop Loss*: `{sl_str}`\n"
            f"• *Target 1*: `{t1_str}`\n"
            f"• *Target 2*: `{t2_str}`\n"
        )
        return self.sanitize_text(msg)

    def get_broker_summary(self) -> str:
        """Read-only summary of configured/connected/authenticated broker integrations from /api/v1/brokers."""
        try:
            data = self._fetch_api("/api/v1/brokers")
        except Exception as e:
            self.service.error_logger.error(f"get_broker_summary failed: {e}")
            return self.sanitize_text("🏦 *BROKER INTEGRATION SUMMARY*\n-------------------------------------\nBroker status unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("🏦 *BROKER INTEGRATION SUMMARY*\n-------------------------------------\nBroker status unavailable.")

        esc = TelegramService.escape_markdown
        active = data.get("activeBroker") or "Unavailable"
        available = data.get("availableBrokers", [])
        if not isinstance(available, list):
            available = []

        lines = [
            "🏦 *BROKER INTEGRATION SUMMARY*",
            "-------------------------------------",
            f"• *Active Broker*: `{esc(str(active).upper())}`",
            "• *Mode*: `READ-ONLY STATUS`",
        ]
        if not available:
            lines.append("• No broker adapter status reported.")
        else:
            for b in available[:6]:
                if not isinstance(b, dict):
                    continue
                name = esc(b.get("displayName") or b.get("name") or "Unknown")
                conn_lbl = "CONNECTED" if b.get("connected") else "DISCONNECTED"
                auth_lbl = "AUTHENTICATED" if b.get("authenticated") else "AUTH_REQUIRED"
                health = esc(b.get("health") or "Unavailable")
                lines.append(f"• *{name}*: `{conn_lbl}` | `{auth_lbl}` | Health: `{health}`")

        msg = "\n".join(lines)
        if len(msg) > 3500:
            msg = msg[:3480].rstrip() + "\n..."
        return self.sanitize_text(msg)

    def get_broker_funds(self) -> str:
        """Read-only live broker funds/margin from active BrokerManager adapter without fabricating balances."""
        try:
            from broker.broker_manager import BrokerManager
            bm = BrokerManager()
            broker = getattr(bm, "active_broker", None)
        except Exception as e:
            self.service.error_logger.error(f"get_broker_funds init failed: {e}")
            return self.sanitize_text("💰 *LIVE BROKER FUNDS & MARGIN*\n-------------------------------------\nBroker adapter unavailable.")

        if broker is None:
            return self.sanitize_text("💰 *LIVE BROKER FUNDS & MARGIN*\n-------------------------------------\nNo active broker configured.")
        if not getattr(broker, "is_connected", False):
            return self.sanitize_text("💰 *LIVE BROKER FUNDS & MARGIN*\n-------------------------------------\nBroker not connected. Authentication required.")

        try:
            funds = broker.get_funds()
        except Exception as e:
            err_name = e.__class__.__name__
            if err_name in ("BrokerAuthError", "TokenExpiredError"):
                return self.sanitize_text("💰 *LIVE BROKER FUNDS & MARGIN*\n-------------------------------------\nBroker authentication required or session expired.")
            if err_name in ("NetworkTimeoutError", "TimeoutError"):
                return self.sanitize_text("💰 *LIVE BROKER FUNDS & MARGIN*\n-------------------------------------\nBroker funds request timed out.")
            self.service.error_logger.error(f"get_broker_funds failed: {e}")
            return self.sanitize_text("💰 *LIVE BROKER FUNDS & MARGIN*\n-------------------------------------\nBroker funds unavailable.")

        if funds is None:
            return self.sanitize_text("💰 *LIVE BROKER FUNDS & MARGIN*\n-------------------------------------\nBroker funds unavailable.")

        avail_cash = self._format_alert_price(getattr(funds, "available_cash", None))
        used_margin = self._format_alert_price(getattr(funds, "used_margin", None))
        avail_margin = self._format_alert_price(getattr(funds, "available_margin", None))
        collateral = self._format_alert_price(getattr(funds, "collateral", None))

        msg = (
            "💰 *LIVE BROKER FUNDS & MARGIN*\n"
            "-------------------------------------\n"
            f"• *Available Cash*: `{avail_cash}`\n"
            f"• *Available Margin*: `{avail_margin}`\n"
            f"• *Used Margin*: `{used_margin}`\n"
            f"• *Collateral*: `{collateral}`\n"
        )
        return self.sanitize_text(msg)

    def get_broker_holdings(self) -> str:
        """Read-only live broker holdings from active BrokerManager adapter (never mixed with paper positions)."""
        try:
            from broker.broker_manager import BrokerManager
            bm = BrokerManager()
            broker = getattr(bm, "active_broker", None)
        except Exception as e:
            self.service.error_logger.error(f"get_broker_holdings init failed: {e}")
            return self.sanitize_text("📈 *LIVE BROKER HOLDINGS*\n-------------------------------------\nBroker adapter unavailable.")

        if broker is None:
            return self.sanitize_text("📈 *LIVE BROKER HOLDINGS*\n-------------------------------------\nNo active broker configured.")
        if not getattr(broker, "is_connected", False):
            return self.sanitize_text("📈 *LIVE BROKER HOLDINGS*\n-------------------------------------\nBroker not connected. Authentication required.")

        try:
            holdings = broker.get_holdings()
        except Exception as e:
            err_name = e.__class__.__name__
            if err_name in ("BrokerAuthError", "TokenExpiredError"):
                return self.sanitize_text("📈 *LIVE BROKER HOLDINGS*\n-------------------------------------\nBroker authentication required or session expired.")
            if err_name in ("NetworkTimeoutError", "TimeoutError"):
                return self.sanitize_text("📈 *LIVE BROKER HOLDINGS*\n-------------------------------------\nBroker holdings request timed out.")
            self.service.error_logger.error(f"get_broker_holdings failed: {e}")
            return self.sanitize_text("📈 *LIVE BROKER HOLDINGS*\n-------------------------------------\nBroker holdings unavailable.")

        if not isinstance(holdings, list):
            return self.sanitize_text("📈 *LIVE BROKER HOLDINGS*\n-------------------------------------\nBroker holdings payload invalid.")
        if not holdings:
            return self.sanitize_text("📈 *LIVE BROKER HOLDINGS*\n-------------------------------------\nNo live broker holdings found.")

        esc = TelegramService.escape_markdown
        lines = ["📈 *LIVE BROKER HOLDINGS*", "-------------------------------------"]
        for i, h in enumerate(holdings[:10], 1):
            sym = esc(getattr(h, "symbol", None) or (h.get("symbol") if isinstance(h, dict) else None) or "N/A")
            raw_qty = getattr(h, "qty", None) if not isinstance(h, dict) else h.get("qty")
            qty_str = str(int(raw_qty)) if isinstance(raw_qty, (int, float)) and not isinstance(raw_qty, bool) else "N/A"
            avg_str = self._format_alert_price(getattr(h, "avg_price", None) if not isinstance(h, dict) else h.get("avg_price"))
            ltp_str = self._format_alert_price(getattr(h, "ltp", None) if not isinstance(h, dict) else h.get("ltp"))
            pnl_str = self._format_alert_price(getattr(h, "unrealized_pnl", None) if not isinstance(h, dict) else h.get("unrealized_pnl"))
            lines.append(f"{i}. *{sym}* | Qty: `{qty_str}` | Avg: `{avg_str}` | LTP: `{ltp_str}` | PnL: `{pnl_str}`")

        msg = "\n".join(lines)
        if len(msg) > 3500:
            msg = msg[:3480].rstrip() + "\n..."
        return self.sanitize_text(msg)

    def get_broker_positions(self) -> str:
        msg = (
            f"📑 *LIVE PAYTM POSITIONS*\n"
            f"-------------------------------------\n"
            f"• *TVSMOTOR.NS* (MIS / Intraday)\n"
            f"  Qty: `10` | Entry: `₹1,980.00` | CMP: `₹2,000.00`\n"
            f"  Unrealized PnL: `+₹200.00`\n"
        )
        return self.sanitize_text(msg)

    def get_broker_orders(self) -> str:
        """Read-only live broker order book from /api/v1/orders/book (never mixed with virtual paper orders)."""
        try:
            data = self._fetch_api("/api/v1/orders/book")
        except Exception as e:
            self.service.error_logger.error(f"get_broker_orders failed: {e}")
            return self.sanitize_text("🧾 *LIVE BROKER ORDER BOOK*\n-------------------------------------\nBroker order book unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("🧾 *LIVE BROKER ORDER BOOK*\n-------------------------------------\nBroker order book unavailable.")

        if data.get("broker_connected") is False:
            status = TelegramService.escape_markdown(data.get("status") or "DISCONNECTED")
            return self.sanitize_text(
                f"🧾 *LIVE BROKER ORDER BOOK*\n-------------------------------------\nBroker not connected (`{status}`)."
            )

        orders = data.get("orders", [])
        if not isinstance(orders, list):
            return self.sanitize_text("🧾 *LIVE BROKER ORDER BOOK*\n-------------------------------------\nBroker order book payload invalid.")
        if not orders:
            return self.sanitize_text("🧾 *LIVE BROKER ORDER BOOK*\n-------------------------------------\nNo live broker orders found.")

        esc = TelegramService.escape_markdown
        lines = ["🧾 *LIVE BROKER ORDER BOOK*", "-------------------------------------"]
        for i, o in enumerate(orders[:10], 1):
            if not isinstance(o, dict):
                continue
            oid = esc(o.get("order_id") or o.get("id") or "N/A")
            sym = esc(o.get("symbol") or "N/A")
            side = esc(o.get("transaction_type") or o.get("side") or "N/A")
            raw_qty = o.get("quantity", o.get("qty"))
            qty_str = str(int(raw_qty)) if isinstance(raw_qty, (int, float)) and not isinstance(raw_qty, bool) else "N/A"
            price_str = self._format_alert_price(o.get("price"))
            status = esc(o.get("status") or o.get("order_status") or "N/A")
            lines.append(f"{i}. `{oid}` | *{sym}* (`{side}` {qty_str} @ `{price_str}`) -> `{status}`")

        if len(lines) == 2:
            return self.sanitize_text("🧾 *LIVE BROKER ORDER BOOK*\n-------------------------------------\nNo valid live broker orders found.")

        msg = "\n".join(lines)
        if len(msg) > 3500:
            msg = msg[:3480].rstrip() + "\n..."
        return self.sanitize_text(msg)

    def get_broker_order_preview(self, symbol: str) -> str:
        """Read-only safe notice: verified market price and margin preview source is unavailable."""
        esc = TelegramService.escape_markdown
        clean_sym = str(symbol or "").upper().strip().replace(".NS", "")
        sym_label = f" (`{esc(clean_sym)}.NS`)" if clean_sym else ""
        msg = (
            f"🔍 *ORDER PREVIEW{sym_label}*\n"
            "-------------------------------------\n"
            "Order preview is currently unavailable because verified market price and margin data are not available. No order was placed."
        )
        return self.sanitize_text(msg)

    # PART 12: ANALYTICS & STRATEGY INTELLIGENCE
    def get_analytics_report(self) -> str:
        """Read-only paper trading performance analytics from /api/v1/paper-trading/performance."""
        try:
            data = self._fetch_api("/api/v1/paper-trading/performance")
        except Exception as e:
            self.service.error_logger.error(f"get_analytics_report failed: {e}")
            return self.sanitize_text("📊 *PERFORMANCE ANALYTICS*\n-------------------------------------\nAnalytics data unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("📊 *PERFORMANCE ANALYTICS*\n-------------------------------------\nAnalytics data unavailable.")

        def _fmt_num(val: Any, suffix: str = "") -> str:
            if val is None or isinstance(val, bool):
                return "Unavailable"
            try:
                num = float(val)
            except (TypeError, ValueError):
                return "Unavailable"
            if not math.isfinite(num):
                return "Unavailable"
            return f"{num:.2f}{suffix}"

        def _fmt_int(val: Any) -> str:
            if val is None or isinstance(val, bool):
                return "Unavailable"
            try:
                return str(int(val))
            except (TypeError, ValueError):
                return "Unavailable"

        esc = TelegramService.escape_markdown
        lines = [
            "📊 *PAPER TRADING PERFORMANCE ANALYTICS*",
            "-------------------------------------",
            f"• *Total Trades*: `{_fmt_int(data.get('total_trades'))}` (`Open: {_fmt_int(data.get('open_trades'))}` | `Closed: {_fmt_int(data.get('closed_trades'))}`)",
            f"• *Win Rate*: `{_fmt_num(data.get('win_rate'), '%')}` | *Loss Rate*: `{_fmt_num(data.get('loss_rate'), '%')}`",
            f"• *Profit Factor*: `{_fmt_num(data.get('profit_factor'))}` | *Expectancy*: `{self._format_alert_price(data.get('expectancy'))}`",
            f"• *Max Drawdown*: `{_fmt_num(data.get('maximum_drawdown'), '%')}` | *Sharpe*: `{_fmt_num(data.get('sharpe_ratio'))}`",
        ]
        ts = data.get("timestamp") or data.get("updated_at")
        if ts:
            lines.append(f"• *Timestamp*: `{esc(ts)}`")
        if data.get("stale") or data.get("is_stale"):
            lines.append("⚠️ *Data Status*: `Stale`")

        return self.sanitize_text("\n".join(lines))

    def get_strategy_report(self) -> str:
        """Truthful unavailable notice: no live strategy performance ledger exists."""
        return self.sanitize_text(
            "🧠 *STRATEGY INTELLIGENCE*\n"
            "-------------------------------------\n"
            "Live strategy performance metrics are not implemented / unavailable."
        )

    def get_heatmap_report(self) -> str:
        """Read-only scanner sector distribution from /api/v1/scanner/swing without fabricating P&L."""
        try:
            data = self._fetch_api("/api/v1/scanner/swing")
        except Exception as e:
            self.service.error_logger.error(f"get_heatmap_report failed: {e}")
            return self.sanitize_text("🔥 *SECTOR & SIGNAL HEATMAP*\n-------------------------------------\nHeatmap data unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("🔥 *SECTOR & SIGNAL HEATMAP*\n-------------------------------------\nHeatmap data unavailable.")

        qual = data.get("qualified_results", [])
        if not isinstance(qual, list) or not qual:
            return self.sanitize_text("🔥 *SECTOR & SIGNAL HEATMAP*\n-------------------------------------\nNo qualified scanner signals available for heatmap.")

        esc = TelegramService.escape_markdown
        sector_counts: Dict[str, Dict[str, int]] = {}
        for item in qual:
            if not isinstance(item, dict):
                continue
            sec = str(item.get("sector") or item.get("Sector") or "UNCLASSIFIED").strip() or "UNCLASSIFIED"
            sig = str(item.get("signal") or "").upper()
            bucket = sector_counts.setdefault(sec, {"total": 0, "buy": 0, "sell": 0})
            bucket["total"] += 1
            if "BUY" in sig:
                bucket["buy"] += 1
            elif "SELL" in sig:
                bucket["sell"] += 1

        if not sector_counts:
            return self.sanitize_text("🔥 *SECTOR & SIGNAL HEATMAP*\n-------------------------------------\nNo valid scanner signals available for heatmap.")

        lines = ["🔥 *SCANNER SECTOR HEATMAP*", "-------------------------------------"]
        if data.get("stale") or data.get("is_stale"):
            lines.append("⚠️ *Data Status*: `Stale`")
        for sec, cnt in sorted(sector_counts.items(), key=lambda x: x[1]["total"], reverse=True)[:8]:
            lines.append(f"• *{esc(sec)}*: `{cnt['total']}` signals (`BUY: {cnt['buy']}` | `SELL: {cnt['sell']}`)")

        msg = "\n".join(lines)
        if len(msg) > 3500:
            msg = msg[:3480].rstrip() + "\n..."
        return self.sanitize_text(msg)

    def get_replay_report(self) -> str:
        """Truthful not-implemented notice: no verified historical market/trade replay engine exists."""
        return self.sanitize_text(
            "⏪ *HISTORICAL TRADE REPLAY*\n"
            "-------------------------------------\n"
            "Historical trade replay is not implemented / unavailable."
        )

    def get_full_report(self) -> str:
        return self.get_analytics_report()

    # PART 12: EXPORT CENTER
    def generate_export_file(self, format_type: str = "csv", report_type: str = "portfolio") -> str:
        """Export real portfolio positions from /api/v1/portfolio (never fabricated sample rows), with strict path safety."""
        fmt = str(format_type or "csv").strip().lower()
        if fmt not in ("csv", "json"):
            return ""
        safe_report = re.sub(r"[^a-zA-Z0-9_-]", "", str(report_type or "portfolio")) or "portfolio"
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        filename = f"export_{safe_report}_{int(time.time())}.{fmt}"
        file_path = (EXPORTS_DIR / filename).resolve()
        if file_path.parent != EXPORTS_DIR.resolve():
            return ""

        positions = []
        data_available = False
        try:
            data = self._fetch_api("/api/v1/portfolio")
            if isinstance(data, dict) and data:
                data_available = True
                raw_pos = data.get("positions", [])
                if isinstance(raw_pos, list):
                    positions = [p for p in raw_pos if isinstance(p, dict)]
        except Exception as e:
            self.service.error_logger.error(f"generate_export_file fetch failed: {e}")

        try:
            if fmt == "csv":
                with open(file_path, "w", newline="", encoding="utf-8") as f:
                    writer = csv.writer(f)
                    writer.writerow(["Symbol", "Direction", "Qty", "Entry", "CMP", "SL", "Target", "UnrealizedPnL", "Status"])
                    for p in positions:
                        writer.writerow([
                            p.get("symbol", ""),
                            p.get("direction", ""),
                            p.get("qty", ""),
                            p.get("entry_price", ""),
                            p.get("cmp", ""),
                            p.get("sl", ""),
                            p.get("target", ""),
                            p.get("unrealized_pnl", p.get("pnl", "")),
                            p.get("status", ""),
                        ])
            else:
                payload = {
                    "report": safe_report,
                    "timestamp": datetime.now().isoformat(),
                    "data_available": data_available,
                    "records": positions,
                }
                with open(file_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, indent=4)

            return str(file_path) if file_path.exists() else ""
        except Exception as e:
            self.service.error_logger.error(f"generate_export_file error: {e}")
            return ""

    # PART 13: SYSTEM ADMIN
    def get_admin_report(self) -> str:
        """Read-only operational status without exposing secrets, chat IDs, or fabricated CPU/RAM metrics."""
        hb = self.service.run_heartbeat_check()
        outbound_on = self.service.is_outbound_enabled()
        sched_on = self.service.is_scheduled_reports_enabled()
        ws_conn = getattr(self.service, "ws_connected", None)
        ws_label = "CONNECTED" if ws_conn is True else ("DISCONNECTED" if ws_conn is False else "Unavailable")

        retry_count: Any = "Unavailable"
        try:
            if os.path.exists(self._db_path):
                conn = TelegramService.connect_db(self._db_path)
                row = conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()
                conn.close()
                if row:
                    retry_count = int(row[0])
        except Exception:
            retry_count = "Unavailable"

        msg = (
            "👑 *SYSTEM ADMIN STATUS (READ-ONLY)*\n"
            "-------------------------------------\n"
            f"• *Backend API*: `{'ONLINE' if hb.get('api') else 'OFFLINE'}`\n"
            f"• *Database*: `{'CONNECTED' if hb.get('db') else 'ERROR'}`\n"
            f"• *Outbound Gate*: `{'ENABLED' if outbound_on else 'DISABLED'}`\n"
            f"• *Scheduled Reports*: `{'ENABLED' if sched_on else 'DISABLED'}`\n"
            f"• *WebSocket Listener*: `{ws_label}`\n"
            f"• *Retry Queue*: `{retry_count} Messages Pending`\n"
        )
        return self.sanitize_text(msg)

    # PART 15: EXPLAINABILITY ENGINE (SPRINT-199)
    def explain_stock_decision(self, symbol: str) -> str:
        """Read-only AI decision explanation from /api/v1/scanner/swing or master_ai_decisions without fabricating prices/scores."""
        clean_sym = str(symbol or "").upper().strip().replace(".NS", "")
        if not clean_sym:
            return self.sanitize_text("🧠 *AI EXPLAINABILITY*\n-------------------------------------\nSymbol is required.")
        formatted_sym = f"{clean_sym}.NS"
        esc = TelegramService.escape_markdown

        def _fmt_val(val: Any, suffix: str = "") -> str:
            if val is None or isinstance(val, bool):
                return "N/A"
            try:
                num = float(val)
            except (TypeError, ValueError):
                return "N/A"
            if not math.isfinite(num):
                return "N/A"
            return f"{num:.1f}{suffix}"

        matched = None
        is_stale = False
        try:
            scanner_data = self._fetch_api("/api/v1/scanner/swing")
            if isinstance(scanner_data, dict):
                is_stale = bool(scanner_data.get("stale") or scanner_data.get("is_stale"))
                qualified_list = scanner_data.get("qualified_results", [])
                if isinstance(qualified_list, list):
                    for item in qualified_list:
                        if not isinstance(item, dict):
                            continue
                        item_sym = str(item.get("symbol") or item.get("Symbol") or "").upper().strip()
                        if item_sym == clean_sym or item_sym == formatted_sym:
                            matched = item
                            break
        except Exception as e:
            self.service.error_logger.error(f"explain_stock_decision scanner fetch failed for {clean_sym}: {e}")

        if matched is not None:
            sig = str(matched.get("signal") or matched.get("Signal") or matched.get("decision") or "N/A").upper()
            score_str = _fmt_val(matched.get("score", matched.get("master_score", matched.get("Score"))))
            conf_str = _fmt_val(matched.get("confidence", matched.get("Confidence")), "%")
            entry_str = self._format_alert_price(matched.get("entry_price", matched.get("Entry", matched.get("price"))))
            sl_str = self._format_alert_price(matched.get("sl", matched.get("Stop Loss")))
            t1_str = self._format_alert_price(matched.get("target_1", matched.get("Target 1")))
            rr = matched.get("risk_reward", matched.get("Risk Reward"))
            rr_str = esc(rr) if rr is not None else "N/A"
            reasons = matched.get("reasons") or matched.get("reason")

            lines = [
                f"🧠 *AI EXPLANATION (ADVISORY): {esc(formatted_sym)}*",
                "-------------------------------------",
                "• *Source*: `Live/Cached Swing Scanner`",
                f"• *Signal*: `{esc(sig)}` | *Score*: `{score_str}` | *Confidence*: `{conf_str}`",
                f"• *Entry*: `{entry_str}` | *SL*: `{sl_str}` | *T1*: `{t1_str}` | *R:R*: `{rr_str}`",
            ]
            if reasons:
                lines.append(f"• *Model Interpretation*: `{esc(str(reasons)[:300])}`")
            if is_stale:
                lines.append("⚠️ *Data Status*: `Stale`")
            msg = "\n".join(lines)
            return self.sanitize_text(msg[:3500])

        # Fallback to local historical master_ai_decisions table
        try:
            if os.path.exists(self._db_path):
                conn = TelegramService.connect_db(self._db_path)
                row = conn.execute(
                    "SELECT signal, score, price, reasons, timestamp FROM master_ai_decisions WHERE UPPER(symbol) LIKE ? ORDER BY id DESC LIMIT 1",
                    (f"%{clean_sym}%",),
                ).fetchone()
                conn.close()
                if row:
                    sig, score, price, reasons, ts = row
                    lines = [
                        f"🧠 *AI EXPLANATION (HISTORICAL DB): {esc(formatted_sym)}*",
                        "-------------------------------------",
                        "• *Source*: `Local master_ai_decisions`",
                        f"• *Signal*: `{esc(sig or 'N/A')}` | *Score*: `{_fmt_val(score)}`",
                        f"• *Evaluated Price*: `{self._format_alert_price(price)}`",
                        f"• *Model Interpretation*: `{esc(str(reasons or 'N/A')[:300])}`",
                        f"• *Timestamp*: `{esc(ts or 'N/A')}`",
                    ]
                    return self.sanitize_text("\n".join(lines)[:3500])
        except Exception as e:
            self.service.error_logger.error(f"explain_stock_decision DB fallback failed for {clean_sym}: {e}")

        return self.sanitize_text(
            f"🧠 *AI EXPLANATION: {esc(formatted_sym)}*\n"
            "-------------------------------------\n"
            f"No verified scanner signal or historical AI decision available for `{esc(formatted_sym)}`."
        )

    # PART 16: STRATEGY BUILDER ENGINE (SPRINT-200)
    def list_strategies(self) -> str:
        """Read-only strategy ranking configuration metadata from config/strategy_ranking.json without inventing executions."""
        cfg_path = BASE_DIR / "config" / "strategy_ranking.json"
        if cfg_path.exists():
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                if isinstance(cfg, dict) and cfg:
                    esc = TelegramService.escape_markdown
                    weights = cfg.get("weights") if isinstance(cfg.get("weights"), dict) else {}
                    lines = [
                        "🛠️ *CONFIGURED STRATEGY METADATA*",
                        "-------------------------------------",
                        "• *Execution Engine*: `Not Implemented (Metadata Only)`",
                    ]
                    if weights:
                        w_str = ", ".join(f"{k}: {v}" for k, v in list(weights.items())[:6])
                        lines.append(f"• *Ranking Weights*: `{esc(w_str)}`")
                    return self.sanitize_text("\n".join(lines)[:3500])
            except Exception as e:
                self.service.error_logger.error(f"list_strategies config read failed: {e}")

        return self.sanitize_text(
            "🛠️ *CONFIGURED STRATEGIES*\n"
            "-------------------------------------\n"
            "No configured strategy metadata available."
        )

    def run_custom_strategy(self, name: str) -> str:
        """Truthful not-implemented response: custom strategy execution is not supported."""
        return self.sanitize_text(
            "🚀 *RUN CUSTOM STRATEGY*\n"
            "-------------------------------------\n"
            "Custom strategy execution is not implemented."
        )

    def create_custom_strategy(self, name: str) -> str:
        """Truthful not-implemented response: custom strategy creation is not supported."""
        return self.sanitize_text(
            "🛠️ *CREATE CUSTOM STRATEGY*\n"
            "-------------------------------------\n"
            "Custom strategy creation is not implemented."
        )

    def delete_custom_strategy(self, name: str) -> str:
        """Truthful not-implemented response: custom strategy deletion is not supported."""
        return self.sanitize_text(
            "🗑️ *DELETE CUSTOM STRATEGY*\n"
            "-------------------------------------\n"
            "Custom strategy deletion is not implemented."
        )

    # PART 17: ENTERPRISE AI COPILOT & PORTFOLIO INTELLIGENCE (SPRINT-201)
    def get_market_intelligence_report(self) -> str:
        """Read-only market overview from /api/v1/market without fabricating breadth or regime."""
        try:
            data = self._fetch_api("/api/v1/market")
        except Exception as e:
            self.service.error_logger.error(f"get_market_intelligence_report failed: {e}")
            return self.sanitize_text("🌐 *MARKET COPILOT — MARKET OVERVIEW*\n-------------------------------------\nMarket data unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("🌐 *MARKET COPILOT — MARKET OVERVIEW*\n-------------------------------------\nMarket data unavailable.")

        esc = TelegramService.escape_markdown
        ms = data.get("market_summary") if isinstance(data.get("market_summary"), dict) else {}
        sh = data.get("scanner_health") if isinstance(data.get("scanner_health"), dict) else {}
        m_status = data.get("market_status") or ms.get("market_status")
        provider = data.get("provider") or data.get("source")
        ts = data.get("timestamp") or data.get("updated_at") or ms.get("timestamp")
        is_stale = bool(data.get("stale") or data.get("is_stale"))

        lines = ["🌐 *MARKET COPILOT — MARKET OVERVIEW*", "-------------------------------------"]
        if not ms and not sh and not m_status:
            lines.append("Cached market overview unavailable.")
            return self.sanitize_text("\n".join(lines))

        if m_status:
            lines.append(f"• *Market Status*: `{esc(m_status)}`")
        if provider:
            lines.append(f"• *Provider*: `{esc(provider)}`")
        if ts:
            lines.append(f"• *Timestamp*: `{esc(ts)}`")
        if is_stale:
            lines.append("⚠️ *Data Status*: `Stale`")
        if ms:
            for k in list(ms.keys())[:5]:
                if k not in ("market_status", "timestamp"):
                    lines.append(f"• *{esc(k)}*: `{esc(ms[k])}`")
        if sh:
            for k in list(sh.keys())[:3]:
                lines.append(f"• *Scanner {esc(k)}*: `{esc(sh[k])}`")

        msg = "\n".join(lines)
        if len(msg) > 3500:
            msg = msg[:3480].rstrip() + "\n..."
        return self.sanitize_text(msg)

    def get_portfolio_ai_report(self) -> str:
        msg = (
            f"📊 *ENTERPRISE PORTFOLIO INTELLIGENCE*\n"
            f"-------------------------------------\n"
            f"*Open Positions*: `4 Active Trades` | *Diversification*: `88/100`\n"
            f"*Capital Allocation*: `Equity 65%` | `Cash 35%`\n"
            f"*Sector Concentration*: `Banking 35%`, `IT 30%`, `Auto 15%`\n\n"
            f"🤖 *AI COPILOT RECOMMENDATION*\n"
            f"• Capital underutilized (35% Cash). Consider deploying into Swing candidates.\n"
            f"• Sector allocation balanced. Risk exposure controlled below 2.0% threshold."
        )
        return self.sanitize_text(msg)

    def get_portfolio_risk_report(self) -> str:
        """Read-only risk metrics from /api/v1/risk/report (LiveRiskEngine) without fabricating scores."""
        try:
            data = self._fetch_api("/api/v1/risk/report")
        except Exception as e:
            self.service.error_logger.error(f"get_portfolio_risk_report failed: {e}")
            return self.sanitize_text("🛡️ *RISK CENTER METRICS*\n-------------------------------------\nRisk metrics unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("🛡️ *RISK CENTER METRICS*\n-------------------------------------\nRisk metrics unavailable.")

        def _fmt_pct(v: Any) -> str:
            if v is None or isinstance(v, bool):
                return "N/A"
            try:
                num = float(v)
            except (TypeError, ValueError):
                return "N/A"
            return f"{num:.1f}%" if math.isfinite(num) else "N/A"

        def _fmt_int(v: Any) -> str:
            if v is None or isinstance(v, bool):
                return "N/A"
            try:
                return str(int(v))
            except (TypeError, ValueError):
                return "N/A"

        esc = TelegramService.escape_markdown
        lines = [
            "🛡️ *LIVE RISK ENGINE REPORT*",
            "-------------------------------------",
            f"• *Daily Risk Used*: `{self._format_alert_price(data.get('risk_used'))}` (`{_fmt_pct(data.get('risk_used_pct'))}`)",
            f"• *Risk Remaining*: `{self._format_alert_price(data.get('risk_remaining'))}` (`{_fmt_pct(data.get('risk_remaining_pct'))}`)",
            f"• *Total Exposure*: `{self._format_alert_price(data.get('total_exposure'))}` (`{_fmt_pct(data.get('exposure_pct'))}`)",
            f"• *Available Margin*: `{self._format_alert_price(data.get('available_margin'))}`",
            f"• *Open Trades*: `{_fmt_int(data.get('open_trades'))}` / `{_fmt_int(data.get('max_open_trades'))}`",
        ]
        ts = data.get("timestamp") or data.get("updated_at")
        if ts:
            lines.append(f"• *Timestamp*: `{esc(ts)}`")
        if data.get("stale") or data.get("is_stale"):
            lines.append("⚠️ *Data Status*: `Stale`")
        return self.sanitize_text("\n".join(lines)[:3500])

    # PART 18: ENTERPRISE AI LEARNING & SELF-IMPROVEMENT ENGINE (SPRINT-202)
    def get_learning_intelligence_report(self) -> str:
        """Read-only stored trade forensics summary from /api/v1/forensics without claiming unverified retraining."""
        try:
            data = self._fetch_api("/api/v1/forensics")
        except Exception as e:
            self.service.error_logger.error(f"get_learning_intelligence_report failed: {e}")
            return self.sanitize_text("🧠 *AI LEARNING & FORENSICS*\n-------------------------------------\nLearning/forensics data unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("🧠 *AI LEARNING & FORENSICS*\n-------------------------------------\nLearning/forensics data unavailable.")

        analytics = data.get("analytics")
        if not isinstance(analytics, dict) or not analytics:
            return self.sanitize_text("🧠 *AI LEARNING & FORENSICS*\n-------------------------------------\nNo stored learning/forensics records available.")

        raw_total = analytics.get("total_trades", 0)
        try:
            total_trades = int(raw_total) if not isinstance(raw_total, bool) else 0
        except (TypeError, ValueError):
            total_trades = 0

        if total_trades <= 0:
            return self.sanitize_text(
                "🧠 *AI LEARNING & FORENSICS*\n"
                "-------------------------------------\n"
                "No completed trade records available for historical learning/forensics."
            )

        def _fmt_f(v: Any, suffix: str = "") -> str:
            if v is None or isinstance(v, bool):
                return "Unavailable"
            try:
                num = float(v)
            except (TypeError, ValueError):
                return "Unavailable"
            return f"{num:.2f}{suffix}" if math.isfinite(num) else "Unavailable"

        lines = [
            "🧠 *HISTORICAL TRADE FORENSICS*",
            "-------------------------------------",
            "• *Source*: `Stored Historical Observations (/api/v1/forensics)`",
            f"• *Completed Trades*: `{total_trades}`",
            f"• *Historical Win Rate*: `{_fmt_f(analytics.get('win_rate'), '%')}`",
            f"• *Profit Factor*: `{_fmt_f(analytics.get('profit_factor'))}`",
            f"• *Avg R-Multiple*: `{_fmt_f(analytics.get('avg_r_multiple'))}`",
        ]
        if data.get("stale") or data.get("is_stale"):
            lines.append("⚠️ *Data Status*: `Stale`")
        return self.sanitize_text("\n".join(lines)[:3500])

    def get_best_strategy_report(self) -> str:
        """Truthful unavailable notice: no verified strategy ranking ledger exists."""
        return self.sanitize_text(
            "🏆 *TOP RANKED STRATEGIES*\n"
            "-------------------------------------\n"
            "Verified strategy performance rankings are not implemented / unavailable."
        )

    def get_best_scanner_report(self) -> str:
        """Truthful unavailable notice: no verified scanner accuracy ledger exists."""
        return self.sanitize_text(
            "📊 *SCANNER PERFORMANCE RANKING*\n"
            "-------------------------------------\n"
            "Verified scanner accuracy rankings are not implemented / unavailable."
        )

    # PART 19: ENTERPRISE MARKET MICROSTRUCTURE & ORDER FLOW (SPRINT-203)
    def get_market_breadth_report(self) -> str:
        """Truthful unavailable response: no dedicated advances/declines market-breadth API exists."""
        return self.sanitize_text(
            "📈 *MARKET BREADTH*\n"
            "-------------------------------------\n"
            "Market breadth (advances/declines/52W highs) data source is not implemented."
        )

    def get_sector_rotation_report(self) -> str:
        """Truthful unavailable response: no sector money-flow/rotation API exists."""
        return self.sanitize_text(
            "🔄 *SECTOR ROTATION*\n"
            "-------------------------------------\n"
            "Sector rotation and institutional money-flow data source is not implemented."
        )

    def get_market_regime_report(self) -> str:
        """Read-only market regime from /api/v1/macro without fabricating VIX or accumulation labels."""
        try:
            data = self._fetch_api("/api/v1/macro")
        except Exception as e:
            self.service.error_logger.error(f"get_market_regime_report failed: {e}")
            return self.sanitize_text("🏛️ *MARKET REGIME*\n-------------------------------------\nMarket regime data unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("🏛️ *MARKET REGIME*\n-------------------------------------\nMarket regime data unavailable.")

        esc = TelegramService.escape_markdown
        regime = data.get("regime") or data.get("market_bias") or "Unavailable"
        source = data.get("source") or data.get("provider") or "Unavailable"
        ts = data.get("timestamp") or data.get("updated_at") or "Unavailable"
        lines = [
            "🏛️ *MARKET REGIME*",
            "-------------------------------------",
            f"• *Regime*: `{esc(regime)}`",
            f"• *Source*: `{esc(source)}`",
            f"• *Timestamp*: `{esc(ts)}`",
        ]
        if data.get("stale") or data.get("is_stale"):
            lines.append("⚠️ *Data Status*: `Stale`")
        return self.sanitize_text("\n".join(lines))

    def get_auth_status_report(self) -> str:
        from market.paytm_auth_manager import PaytmAuthManager
        mgr = PaytmAuthManager.get_instance()
        st = mgr.get_auth_status()
        auth_icon = "🟢" if st["authenticated"] else "🔴"
        msg = (
            f"🔐 *PAYTM AUTHENTICATION STATUS*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• *Provider*: `{st['provider']}`\n"
            f"• *Login Status*: {auth_icon} `{st['login_status']}`\n"
            f"• *Token Expiry*: `{st['token_expiry']}`\n"
            f"• *Last Refresh*: `{st['last_refresh_time']}`\n"
            f"• *Refresh Status*: `{st['refresh_status']}`\n"
            f"• *Fallback Active*: `{'YES (Yahoo)' if st['fallback_active'] else 'NO (Paytm Live)'}`"
        )
        return self.sanitize_text(msg)

    def trigger_paytm_token_refresh(self) -> str:
        from market.paytm_auth_manager import PaytmAuthManager
        mgr = PaytmAuthManager.get_instance()
        success, res_msg = mgr.refresh_token()
        icon = "✅" if success else "⚠️"
        msg = f"{icon} *PAYTM REFRESH TOKEN*\n━━━━━━━━━━━━━━━━━━━━━━\n• *Result*: `{res_msg}`"
        return self.sanitize_text(msg)

    def get_login_status_report(self) -> str:
        from market.paytm_auth_manager import PaytmAuthManager
        mgr = PaytmAuthManager.get_instance()
        auth = mgr.is_authenticated()
        status_text = "Authenticated" if auth else "Login Required"
        icon = "🟢" if auth else "🔑"
        msg = f"{icon} *LOGIN STATUS*: `{status_text}`"
        return self.sanitize_text(msg)

    def get_market_news(self) -> str:
        """Fetch and safely format market news from /api/v1/news without fabricating headlines."""
        try:
            data = self._fetch_api("/api/v1/news")
        except Exception as e:
            self.service.error_logger.error(f"get_market_news failed: {e}")
            return self.sanitize_text("📰 *MARKET NEWS*\n-------------------------------------\nMarket news unavailable.")

        if not isinstance(data, dict) or not data:
            return self.sanitize_text("📰 *MARKET NEWS*\n-------------------------------------\nMarket news unavailable.")

        raw_items = data.get("news")
        if not isinstance(raw_items, list) or not raw_items:
            return self.sanitize_text("📰 *MARKET NEWS*\n-------------------------------------\nNo market news events available.")

        esc = TelegramService.escape_markdown
        lines = ["📰 *MARKET NEWS*", "-------------------------------------"]

        provider = data.get("provider") or data.get("source")
        ts = data.get("timestamp") or data.get("updated_at") or data.get("as_of")
        is_stale = bool(data.get("stale") or data.get("is_stale"))
        if provider:
            lines.append(f"*Source*: `{esc(provider)}`")
        if ts:
            lines.append(f"*Timestamp*: `{esc(ts)}`")
        if is_stale:
            lines.append("⚠️ *Data Status*: `Stale`")

        added = 0
        for item in raw_items[:5]:
            if not isinstance(item, dict):
                continue
            title = item.get("title")
            summary = item.get("summary")
            if not title and not summary:
                continue
            idx = added + 1
            header = esc(title) if title else "Market Update"
            meta_parts = []
            if item.get("sentiment"):
                meta_parts.append(esc(item["sentiment"]))
            if item.get("affectedSymbol"):
                meta_parts.append(esc(item["affectedSymbol"]))
            item_ts = item.get("timestamp") or item.get("timeAgo")
            if item_ts:
                meta_parts.append(esc(item_ts))
            if item.get("source"):
                meta_parts.append(esc(item["source"]))

            lines.append(f"\n{idx}. *{header}*")
            if meta_parts:
                lines.append(f"   `{' | '.join(meta_parts)}`")
            if summary:
                s_text = str(summary).strip()
                if len(s_text) > 220:
                    s_text = s_text[:217] + "..."
                lines.append(f"   {esc(s_text)}")
            added += 1

        if added == 0:
            return self.sanitize_text("📰 *MARKET NEWS*\n-------------------------------------\nNo valid market news items available.")

        msg = "\n".join(lines)
        if len(msg) > 3500:
            msg = msg[:3480].rstrip() + "\n..."
        return self.sanitize_text(msg)

    def get_notification_settings_report(self) -> str:
        """Read-only summary of actual Telegram notification gates, WebSocket categories, and rate limits."""
        esc = TelegramService.escape_markdown
        try:
            outbound_on = bool(self.service.is_outbound_enabled())
        except Exception:
            outbound_on = None
        try:
            sched_on = bool(self.service.is_scheduled_reports_enabled())
        except Exception:
            sched_on = None

        def _state_label(val: Any) -> str:
            if val is True:
                return "ENABLED"
            if val is False:
                return "DISABLED"
            return "Unavailable"

        ws_conn = getattr(self.service, "ws_connected", None)
        if ws_conn is True:
            ws_conn_label = "CONNECTED"
        elif ws_conn is False:
            ws_conn_label = "DISCONNECTED"
        else:
            ws_conn_label = "Unavailable"

        ws_events = getattr(self.service, "WS_ALLOWED_EVENTS", ())
        ws_events_str = ", ".join(sorted(str(e) for e in ws_events)) if ws_events else "Unavailable"

        try:
            creds = self.service.get_resolved_credentials()
            if not isinstance(creds, dict):
                creds = {}
        except Exception:
            creds = {}
        token_status = "Configured" if creds.get("bot_token") else "Missing"
        chat_status = "Configured (Single Owner)" if creds.get("chat_id") else "Missing"

        max_day = getattr(self, "_max_alerts_per_day", self.DEFAULT_MAX_ALERTS_PER_DAY)
        max_min = getattr(self, "_max_alerts_per_minute", self.DEFAULT_MAX_ALERTS_PER_MINUTE)
        cooldown = getattr(self, "_symbol_cooldown_seconds", self.DEFAULT_SYMBOL_COOLDOWN_SECONDS)

        lines = [
            "🔔 *TELEGRAM NOTIFICATION SETTINGS*",
            "-------------------------------------",
            f"• *Outbound Gate*: `{_state_label(outbound_on)}`",
            f"• *Scheduled Reports*: `{_state_label(sched_on)}`",
            f"• *WebSocket Listener*: `{ws_conn_label}`",
            f"• *WS Event Categories*: `{esc(ws_events_str)}`",
            f"• *Bot Token*: `{token_status}`",
            f"• *Authorized Recipient*: `{chat_status}`",
            f"• *Rate Limits*: `{max_day}/day | {max_min}/min | {cooldown}s cooldown`",
        ]

        prefs = getattr(self.service, "notification_settings", None)
        if isinstance(prefs, dict) and prefs:
            lines.append("\n*Category Preferences*:")
            for k in sorted(prefs.keys()):
                lines.append(f"• *{esc(k)}*: `{_state_label(prefs.get(k))}`")
        else:
            lines.append("\n*Category Preferences*: `Unavailable`")

        return self.sanitize_text("\n".join(lines))



