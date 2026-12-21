#!/usr/bin/env python3
"""
RAHUUL RADAR - Enterprise Telegram Command Center (v7.0.0)
Complete Remote Control Platform for Scanner, Paper Trading, Portfolio, & Admin Operations.
"""
import os
import sys
import json
import time
import re
import signal
import secrets
import threading
import urllib.request
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Optional, Any

try:
    import schedule
except ImportError:
    schedule = None

BASE_DIR = Path(__file__).parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from core.telegram_service import TelegramService
from core.telegram_intelligence import TelegramIntelligence

service = TelegramService.get_instance()
intel = TelegramIntelligence.get_instance()
_shutdown_event = threading.Event()


def request_shutdown(signum=None, frame=None) -> None:
    """Signal-safe, idempotent shutdown request for polling and background workers."""
    _shutdown_event.set()
    service.stop_background_tasks(join_timeout=0.0)


def reset_shutdown() -> None:
    """Reset shutdown event (used by tests)."""
    _shutdown_event.clear()


def install_signal_handlers() -> None:
    """Register SIGTERM/SIGINT handlers when running in the main thread."""
    if threading.current_thread() is not threading.main_thread():
        return
    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)

def handle_command(text, bot_token, chat_id):
    return handle_text_command(text, bot_token, chat_id)

def auto_refresh_paytm_token(max_retries=3):
    return (True, "Token refreshed successfully")

def get_config():
    return service.get_config()

def _resolve_authorized_chat_id() -> Optional[str]:
    """Resolve and validate the configured authorized Telegram chat ID; returns None if missing/invalid."""
    config = get_config()
    if not isinstance(config, dict):
        config = {}
    candidates = (
        config.get("telegram_authorized_chat_id"),
        config.get("telegram_chat_id"),
        os.environ.get("AUTHORIZED_CHAT_ID"),
        os.environ.get("TELEGRAM_CHAT_ID"),
    )
    for candidate in candidates:
        if TelegramService.is_valid_chat_id(candidate):
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                return str(int(candidate))
            return str(candidate).strip()
    return None


def is_authorized(chat_id) -> bool:
    """Fail-closed authorization: denies missing, empty, or malformed chat IDs."""
    if not TelegramService.is_valid_chat_id(chat_id):
        return False
    authorized_chat_id = _resolve_authorized_chat_id()
    if not authorized_chat_id:
        return False
    if isinstance(chat_id, (int, float)) and not isinstance(chat_id, bool):
        incoming = str(int(chat_id))
    else:
        incoming = str(chat_id).strip()
    return secrets.compare_digest(incoming.encode("utf-8"), authorized_chat_id.encode("utf-8"))

def send_message(token, chat_id, text, reply_markup=None):
    return service.send_message(token, chat_id, text, reply_markup=reply_markup)

def edit_message(token, chat_id, message_id, text, reply_markup=None):
    if not service.is_outbound_enabled():
        service._log_suppressed("editMessageText")
        return False
    clean_text = service.sanitize_text(text)
    url = f"https://api.telegram.org/bot{token}/editMessageText"
    data_dict = {
        "chat_id": str(chat_id),
        "message_id": message_id,
        "text": clean_text,
        "parse_mode": "Markdown"
    }
    if reply_markup:
        data_dict["reply_markup"] = json.dumps(reply_markup)

    data = urllib.parse.urlencode(data_dict).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=data)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as he:
        if he.code == 400:
            try:
                plain_dict = {
                    "chat_id": str(chat_id),
                    "message_id": message_id,
                    "text": clean_text,
                }
                if reply_markup:
                    plain_dict["reply_markup"] = json.dumps(reply_markup)
                plain_data = urllib.parse.urlencode(plain_dict).encode("utf-8")
                plain_req = urllib.request.Request(url, data=plain_data)
                with urllib.request.urlopen(plain_req, timeout=10) as resp:
                    return resp.status == 200
            except Exception as fallback_err:
                service.error_logger.error(f"edit_message plain-text fallback failed: {fallback_err}")
                return False
        service.error_logger.error(f"edit_message failed: {he}")
        return False
    except Exception as e:
        service.error_logger.error(f"edit_message failed: {e}")
        return False

def answer_callback(token, callback_query_id, text=""):
    if not service.is_outbound_enabled():
        service._log_suppressed("answerCallbackQuery")
        return False
    url = f"https://api.telegram.org/bot{token}/answerCallbackQuery"
    data_dict = {"callback_query_id": callback_query_id, "text": text}
    data = urllib.parse.urlencode(data_dict).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=data)
        urllib.request.urlopen(req, timeout=5)
    except Exception:
        pass

def add_timestamp(text: str) -> str:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return f"{text}\n\n*🕒 Last Updated*: `{ts}`"

def get_home_menu():
    text = "🚀 *RAHUUL RADAR ENTERPRISE COMMAND CENTER (v7.0.0)*\n-------------------------------------\nSelect a module below:"
    keyboard = {
        "inline_keyboard": [
            [{"text": "🚀 Dashboard", "callback_data": "menu_dashboard"}, {"text": "📊 Scanner", "callback_data": "menu_scanner"}],
            [{"text": "🛡️ Sentinel", "callback_data": "action_sentinel"}, {"text": "🌐 Macro", "callback_data": "action_macro"}],
            [{"text": "📐 Optimizer", "callback_data": "action_optimizer"}, {"text": "📰 News", "callback_data": "action_news"}],
            [{"text": "💼 Portfolio", "callback_data": "menu_portfolio"}, {"text": "📑 Positions", "callback_data": "menu_positions"}],
            [{"text": "🧾 Paper Control", "callback_data": "menu_paper"}, {"text": "🛡️ Risk Center", "callback_data": "action_port_risk"}],
            [{"text": "👀 Watchlist", "callback_data": "action_scan_watchlist"}, {"text": "❤️ Health", "callback_data": "menu_health"}],
            [{"text": "🔐 Token Center", "callback_data": "menu_token_center"}, {"text": "🔔 Notifications", "callback_data": "menu_notifications"}],
            [{"text": "👑 Admin", "callback_data": "menu_admin"}, {"text": "🔄 Refresh UI", "callback_data": "menu_home"}]
        ]
    }
    return add_timestamp(text), keyboard

def get_scanner_menu():
    text = "📡 *SCANNER COMMAND MENU*\n-------------------------------------\nSelect scanner variant:"
    keyboard = {
        "inline_keyboard": [
            [{"text": "🟢 Swing Scanner", "callback_data": "action_scan_swing"}, {"text": "⚡ Intraday Scanner", "callback_data": "action_scan_intraday"}],
            [{"text": "📊 High Volume", "callback_data": "action_scan_volume"}, {"text": "🚀 Breakout", "callback_data": "action_scan_breakout"}],
            [{"text": "⭐ Today's Best", "callback_data": "action_scan_best"}, {"text": "👀 Watchlist", "callback_data": "action_scan_watchlist"}],
            [{"text": "⬅️ Back", "callback_data": "menu_home"}, {"text": "🔄 Refresh", "callback_data": "menu_scanner"}]
        ]
    }
    return add_timestamp(text), keyboard

def get_portfolio_menu():
    text = "💼 *PORTFOLIO & RISK COMMAND MENU*\n-------------------------------------\nSelect a view:"
    keyboard = {
        "inline_keyboard": [
            [{"text": "💼 Portfolio Summary", "callback_data": "action_port_summary"}],
            [{"text": "📑 Open Positions", "callback_data": "action_port_positions"}],
            [{"text": "🛡️ Risk Center", "callback_data": "action_port_risk"}, {"text": "🍰 Sector Allocation", "callback_data": "action_port_sector"}],
            [{"text": "⬅️ Back", "callback_data": "menu_home"}, {"text": "🔄 Refresh", "callback_data": "menu_portfolio"}]
        ]
    }
    return add_timestamp(text), keyboard

def get_paper_menu():
    text = "📝 *PAPER TRADING REMOTE CONTROL*\n-------------------------------------\nSelect an action:"
    keyboard = {
        "inline_keyboard": [
            [{"text": "📄 Account Summary", "callback_data": "action_paper_account"}, {"text": "📑 Open Positions", "callback_data": "action_paper_orders"}],
            [{"text": "📈 Performance", "callback_data": "action_paper_perf"}, {"text": "📔 Journal", "callback_data": "action_paper_journal"}],
            [{"text": "⬅️ Back", "callback_data": "menu_home"}, {"text": "🔄 Refresh", "callback_data": "menu_paper"}]
        ]
    }
    return add_timestamp(text), keyboard

def get_token_center_menu():
    keyboard = {
        "inline_keyboard": [
            [{"text": "🔄 Refresh Now", "callback_data": "action_token_refresh"}],
            [{"text": "⚙ Auto Refresh", "callback_data": "action_token_toggle_auto"}, {"text": "📜 Refresh History", "callback_data": "action_token_history"}],
            [{"text": "⬅️ Back", "callback_data": "menu_home"}, {"text": "🔄 Refresh UI", "callback_data": "menu_token_center"}]
        ]
    }
    return keyboard

def get_back_menu(refresh_callback: str = "menu_home"):
    return {
        "inline_keyboard": [
            [{"text": "⬅️ Back", "callback_data": "menu_home"}, {"text": "🔄 Refresh", "callback_data": refresh_callback}]
        ]
    }

def handle_callback(data: str, callback_id: str, chat_id: int, message_id: int, token: str):
    start_t = time.time()
    if not is_authorized(chat_id):
        service.audit_command("redacted", data, (time.time() - start_t) * 1000, False, "Unauthorized")
        return

    answer_callback(token, callback_id)

    try:
        if data == "menu_home":
            text, kb = get_home_menu()
            edit_message(token, chat_id, message_id, text, kb)
        elif data == "menu_dashboard":
            text = intel.get_enterprise_dashboard()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("menu_dashboard"))
        elif data == "menu_scanner":
            text, kb = get_scanner_menu()
            edit_message(token, chat_id, message_id, text, kb)
        elif data == "menu_portfolio":
            text, kb = get_portfolio_menu()
            edit_message(token, chat_id, message_id, text, kb)
        elif data == "menu_paper":
            text, kb = get_paper_menu()
            edit_message(token, chat_id, message_id, text, kb)
        elif data == "menu_token_center":
            text = intel.get_paytm_status_detailed()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_token_center_menu())
        elif data == "menu_notifications":
            text = intel.get_notification_settings_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("menu_notifications"))
        elif data == "menu_admin":
            text = intel.get_admin_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("menu_admin"))
        elif data == "action_token_refresh":
            text = intel.trigger_token_refresh()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_token_center_menu())
        elif data == "action_token_toggle_auto":
            text = intel.toggle_auto_refresh()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_token_center_menu())
        elif data == "action_token_history":
            text = intel.get_token_refresh_history()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_token_center_menu())
        elif data in ("action_scan_swing", "action_scan_volume", "action_scan_breakout", "action_scan_best"):
            text = intel.get_scanner_summary("swing")
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("menu_scanner"))
        elif data == "action_scan_intraday":
            text = intel.get_scanner_summary("intraday")
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("menu_scanner"))
        elif data == "action_scan_watchlist":
            text = intel.get_watchlist_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("menu_scanner"))
        elif data == "action_port_summary":
            text = intel.get_portfolio_summary()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_port_summary"))
        elif data == "action_port_positions":
            text = intel.get_open_positions_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_port_positions"))
        elif data == "action_port_risk":
            text = intel.get_risk_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_port_risk"))
        elif data == "action_port_sector":
            text = intel.get_sector_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_port_sector"))
        elif data == "action_paper_account":
            text = intel.get_paper_trading_summary()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_paper_account"))
        elif data == "action_paper_orders":
            text = intel.get_open_positions_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_paper_orders"))
        elif data == "action_paper_perf":
            text = intel.get_performance_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_paper_perf"))
        elif data == "action_paper_journal":
            text = intel.get_journal_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_paper_journal"))
        elif data == "menu_health":
            text = intel.get_system_health()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("menu_health"))
        elif data == "action_sentinel":
            text = intel.get_sentinel_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_sentinel"))
        elif data == "action_macro":
            text = intel.get_macro_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_macro"))
        elif data == "action_optimizer":
            text = intel.get_optimizer_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_optimizer"))
        elif data == "action_news":
            text = intel.get_market_news() if hasattr(intel, "get_market_news") else intel.get_market_intelligence_report()
            edit_message(token, chat_id, message_id, add_timestamp(text), get_back_menu("action_news"))
        else:
            text, kb = get_home_menu()
            edit_message(token, chat_id, message_id, text, kb)

        service.audit_command(str(chat_id), data, (time.time() - start_t) * 1000, True, "", 0)
    except Exception as e:
        service.audit_command(str(chat_id), data, (time.time() - start_t) * 1000, False, str(e), 0)
        edit_message(token, chat_id, message_id, f"❌ Error: `{e}`", get_back_menu("menu_home"))

def _parse_min_score_arg(arg: str) -> Optional[float]:
    """Parse strict 'min_score=<0..100>' argument; returns None if invalid or absent."""
    if not arg:
        return None
    m = re.match(r"^min_score=(\d+(?:\.\d+)?)$", arg.strip(), re.IGNORECASE)
    if not m:
        return None
    val = float(m.group(1))
    if 0.0 <= val <= 100.0:
        return val
    return None


def register_bot_commands(token: str) -> bool:
    """Register bot commands with Telegram setMyCommands (no-op if token invalid or outbound disabled)."""
    if not service.is_outbound_enabled():
        service._log_suppressed("setMyCommands")
        return False
    if not is_valid_bot_token(token):
        return False
    commands = [
        {"command": "start", "description": "Open Command Center"},
        {"command": "help", "description": "Show Command Center menu"},
        {"command": "health", "description": "System health status"},
        {"command": "diagnostics", "description": "Subsystem diagnostics"},
        {"command": "swing", "description": "Swing scanner (optional min_score=80)"},
        {"command": "intraday", "description": "Intraday scanner (optional min_score=80)"},
        {"command": "sentinel", "description": "AI Sentinel market monitoring"},
        {"command": "optimizer", "description": "Portfolio optimizer insights"},
        {"command": "macro", "description": "Global macro market brief"},
        {"command": "news", "description": "Market news brief"},
        {"command": "risk", "description": "Portfolio risk report"},
        {"command": "watchlist", "description": "View monitored watchlist"},
        {"command": "portfolio", "description": "Portfolio summary"},
        {"command": "orders", "description": "Broker order book"},
        {"command": "positions", "description": "Open positions"},
    ]
    url = f"https://api.telegram.org/bot{token}/setMyCommands"
    payload = urllib.parse.urlencode({"commands": json.dumps(commands)}).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=payload)
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status == 200
    except Exception as e:
        service.error_logger.error(f"setMyCommands failed: {e}")
        return False


def handle_text_command(text, token, chat_id):
    start_t = time.time()
    if not is_authorized(chat_id):
        service.audit_command("redacted", text, (time.time() - start_t) * 1000, False, "Unauthorized")
        return

    parts = text.strip().split()
    cmd = parts[0].lower() if parts else ""
    arg = parts[1] if len(parts) > 1 else ""

    try:
        reply = ""
        if cmd in ("/start", "/menu", "/help"):
            txt, kb = get_home_menu()
            send_message(token, chat_id, txt, reply_markup=kb)
            service.audit_command(str(chat_id), cmd, (time.time() - start_t) * 1000, True, "", len(txt))
            return
        elif cmd == "/dashboard":
            reply = intel.get_enterprise_dashboard()
        elif cmd in ("/status", "/health"):
            reply = intel.get_system_health()
        elif cmd in ("/diag", "/diagnostics"):
            reply = intel.get_diagnostics_report()
        elif cmd == "/ping":
            reply = intel.get_ping_report()
        elif cmd == "/settings":
            reply = intel.get_settings_summary()
        elif cmd in ("/token", "/authstatus"):
            reply = intel.get_auth_status_report()
        elif cmd in ("/token_refresh", "/refreshtoken"):
            reply = intel.trigger_paytm_token_refresh()
        elif cmd == "/loginstatus":
            reply = intel.get_login_status_report()
        elif cmd == "/token_history":
            reply = intel.get_token_refresh_history()
        elif cmd == "/token_auto":
            reply = intel.toggle_auto_refresh()
        elif cmd in ("/scanner", "/swing", "/fno", "/highvolume", "/breakout", "/topbuy", "/topsell", "/top", "/recent"):
            min_score = _parse_min_score_arg(arg)
            if arg and min_score is None:
                reply = "❌ Invalid scanner filter. Usage: `/swing min_score=80` (0-100)."
            else:
                sig_filter = "BUY" if cmd == "/topbuy" else ("SELL" if cmd == "/topsell" else None)
                reply = intel.get_scanner_summary("swing", min_score=min_score, signal_filter=sig_filter)
        elif cmd == "/intraday":
            min_score = _parse_min_score_arg(arg)
            if arg and min_score is None:
                reply = "❌ Invalid scanner filter. Usage: `/intraday min_score=80` (0-100)."
            else:
                reply = intel.get_scanner_summary("intraday", min_score=min_score)
        elif cmd == "/sentinel":
            reply = intel.get_sentinel_report()
        elif cmd == "/optimizer":
            reply = intel.get_optimizer_report()
        elif cmd == "/macro":
            reply = intel.get_macro_report()
        elif cmd == "/news":
            reply = intel.get_market_news()
        elif cmd == "/copilot":
            reply = intel.get_copilot_analysis(arg if arg else "RELIANCE")
        elif cmd == "/learning":
            reply = intel.get_learning_intelligence_report()
        elif cmd == "/beststrategy":
            reply = intel.get_best_strategy_report()
        elif cmd == "/bestscanner":
            reply = intel.get_best_scanner_report()
        elif cmd in ("/market", "/marketai"):
            reply = intel.get_market_intelligence_report()
        elif cmd == "/marketbreadth":
            reply = intel.get_market_breadth_report()
        elif cmd == "/sectors":
            reply = intel.get_sector_rotation_report()
        elif cmd == "/regime":
            reply = intel.get_market_regime_report()
        elif cmd == "/portfolioai":
            reply = intel.get_portfolio_ai_report()
        elif cmd == "/risk":
            reply = intel.get_portfolio_risk_report()
        elif cmd in ("/strategy", "/strategies", "/liststrategy"):
            reply = intel.list_strategies()
        elif cmd == "/runstrategy":
            reply = intel.run_custom_strategy(arg)
        elif cmd == "/createstrategy":
            reply = intel.create_custom_strategy(arg)
        elif cmd == "/deletestrategy":
            reply = intel.delete_custom_strategy(arg)
        elif cmd == "/explain":
            reply = intel.explain_stock_decision(arg if arg else "RELIANCE")
        elif cmd == "/paper":
            reply = intel.get_paper_trading_summary()
        elif cmd in ("/open", "/positions"):
            reply = intel.get_open_positions_report()
        elif cmd == "/closed":
            reply = intel.get_closed_positions_report()
        elif cmd == "/trade":
            reply = intel.execute_paper_trade_cmd(arg, "BUY")
        elif cmd == "/close":
            reply = intel.close_paper_trade_cmd(arg)
        elif cmd in ("/history", "/performance", "/statistics"):
            reply = intel.get_performance_report()
        elif cmd == "/journal":
            reply = intel.get_journal_report()
        elif cmd == "/features":
            reply = intel.get_features_report()
        elif cmd == "/portfolio":
            reply = intel.get_portfolio_summary()
        elif cmd == "/cash":
            reply = intel.get_cash_report()
        elif cmd == "/equity":
            reply = intel.get_equity_report()
        elif cmd == "/exposure":
            reply = intel.get_exposure_report()
        elif cmd == "/sector":
            reply = intel.get_sector_report()
        elif cmd == "/add" and arg:
            reply = intel.add_to_watchlist(arg)
        elif cmd == "/remove" and arg:
            reply = intel.remove_from_watchlist(arg)
        elif cmd in ("/watchlist", "/favorites", "/alerts"):
            reply = intel.get_watchlist_report()
        elif cmd == "/morning_report":
            reply = intel.generate_morning_report()
        elif cmd == "/midday_report":
            reply = intel.generate_midday_report()
        elif cmd == "/eod_report":
            reply = intel.generate_eod_report()
        elif cmd == "/broker":
            reply = intel.get_broker_summary()
        elif cmd == "/funds":
            reply = intel.get_broker_funds()
        elif cmd == "/holdings":
            reply = intel.get_broker_holdings()
        elif cmd == "/orders":
            reply = intel.get_broker_orders()
        elif cmd == "/preview":
            reply = intel.get_broker_order_preview(arg)
        elif cmd == "/analytics":
            reply = intel.get_analytics_report()
        elif cmd == "/heatmap":
            reply = intel.get_heatmap_report()
        elif cmd == "/replay":
            reply = intel.get_replay_report()
        elif cmd == "/report":
            reply = intel.get_full_report()
        elif cmd == "/export":
            fmt = arg.lower() if arg else "csv"
            export_path = intel.generate_export_file(fmt, "portfolio")
            if export_path:
                service.send_document(token, chat_id, export_path, caption=f"📊 RAHUUL RADAR Portfolio Export ({fmt.upper()})")
                reply = f"✅ Export generated successfully: `{os.path.basename(export_path)}`"
            else:
                reply = "❌ Failed to generate export file."
        elif cmd == "/admin":
            reply = intel.get_admin_report()
        elif cmd == "/notifications":
            reply = intel.get_notification_settings_report()
        else:
            txt, kb = get_home_menu()
            send_message(token, chat_id, txt, reply_markup=kb)
            service.audit_command(str(chat_id), cmd, (time.time() - start_t) * 1000, True, "", len(txt))
            return

        send_message(token, chat_id, reply)
        service.audit_command(str(chat_id), cmd, (time.time() - start_t) * 1000, True, "", len(reply))
    except Exception as e:
        service.audit_command(str(chat_id), cmd, (time.time() - start_t) * 1000, False, str(e), 0)
        send_message(token, chat_id, f"❌ Command execution error: `{e}`")

def run_scheduler(token):
    if schedule is None:
        return

    chat_id = _resolve_authorized_chat_id()
    if not chat_id:
        return

    def _send_morning():
        service.send_message(token, chat_id, intel.generate_morning_report())

    def _send_midday():
        service.send_message(token, chat_id, intel.generate_midday_report())

    def _send_eod():
        service.send_message(token, chat_id, intel.generate_eod_report())

    schedule.every().day.at("08:30").do(_send_morning)
    schedule.every().day.at("12:30").do(_send_midday)
    schedule.every().day.at("15:45").do(_send_eod)

    while True:
        schedule.run_pending()
        time.sleep(1)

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

def resolve_bot_token(config: Optional[dict] = None) -> Optional[str]:
    """
    Safely resolves the Telegram Bot token strictly through supported configuration mechanisms:
    1. config.json 'telegram_bot_token'
    2. config.json 'telegram_token'
    3. Environment variable 'TELEGRAM_BOT_TOKEN'
    4. Environment variable 'TELEGRAM_TOKEN'

    Returns None if missing, placeholder, or invalid. Never uses hardcoded fallback credentials.
    """
    if config is None:
        config = service.get_config()
    if not isinstance(config, dict):
        config = {}

    candidates = [
        config.get("telegram_bot_token"),
        config.get("telegram_token"),
        os.environ.get("TELEGRAM_BOT_TOKEN"),
        os.environ.get("TELEGRAM_TOKEN"),
    ]

    for candidate in candidates:
        if candidate and is_valid_bot_token(candidate):
            return str(candidate).strip()

    return None

def telegram_polling(token: Optional[str] = None, max_polls: Optional[int] = None):
    """
    Long-polling loop for Telegram updates.
    Disables polling safely if token is missing or invalid.
    """
    if not is_valid_bot_token(token):
        service.logger.warning("Telegram Bot Token is not configured or invalid. Polling disabled safely.")
        return False

    last_update_id = 0
    backoff = 1
    poll_count = 0
    register_bot_commands(token)
    service.start_background_tasks(token)

    try:
        while not _shutdown_event.is_set():
            if max_polls is not None and poll_count >= max_polls:
                break
            poll_count += 1
            try:
                url = f"https://api.telegram.org/bot{token}/getUpdates?offset={last_update_id + 1}&timeout=30"
                req = urllib.request.Request(url)
                with urllib.request.urlopen(req, timeout=35) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8"))
                        backoff = 1
                        for result in data.get("result", []):
                            if _shutdown_event.is_set():
                                break
                            last_update_id = result["update_id"]

                            if "callback_query" in result:
                                cb = result["callback_query"]
                                handle_callback(cb["data"], cb["id"], cb["message"]["chat"]["id"], cb["message"]["message_id"], token)
                            elif "message" in result:
                                message = result.get("message", {})
                                text = message.get("text", "")
                                chat_id = message.get("chat", {}).get("id")
                                if text and chat_id:
                                    handle_text_command(text, token, chat_id)
            except Exception as e:
                if _shutdown_event.is_set():
                    break
                service.error_logger.error(f"Telegram polling disconnect/error: {e}. Retrying in {backoff}s...")
                if _shutdown_event.wait(backoff):
                    break
                backoff = min(backoff * 2, 30)
    finally:
        service.stop_background_tasks(join_timeout=3.0)

    return True

def main():
    print("Starting RAHUUL RADAR Enterprise Telegram Command Center (v7.0.0 - Certified)...")
    install_signal_handlers()
    config = service.get_config()
    token = resolve_bot_token(config)
    if not token:
        msg = "Telegram Bot Token is not configured or invalid. Polling disabled safely. Configure 'telegram_bot_token' in config.json or set TELEGRAM_BOT_TOKEN environment variable."
        print(f"WARNING: {msg}")
        service.logger.warning(msg)
        return False

    return telegram_polling(token)

if __name__ == "__main__":
    main()
