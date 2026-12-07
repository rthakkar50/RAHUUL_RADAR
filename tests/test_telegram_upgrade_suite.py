import os
import sqlite3
import sys
import threading
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import telegram_controller as tc
from core.telegram_intelligence import TelegramIntelligence
from core.telegram_service import TelegramService


def test_t2_rate_limiting_cooldown_per_minute_and_persistence(tmp_path):
    now = [1_700_000_000.0]
    db_file = tmp_path / "radar.db"

    intel1 = TelegramIntelligence(
        db_path=db_file,
        clock=lambda: now[0],
        max_alerts_per_day=10,
        max_alerts_per_minute=2,
        symbol_cooldown_seconds=900,
    )

    assert intel1.try_acquire_trade_alert_slot(symbol="TCS.NS", setup_key="k1") is True
    # Same symbol within 900s cooldown is blocked
    assert intel1.try_acquire_trade_alert_slot(symbol="TCS.NS", setup_key="k2") is False

    # Different symbol allowed up to per-minute cap (2)
    assert intel1.try_acquire_trade_alert_slot(symbol="INFY.NS", setup_key="k3") is True
    assert intel1.try_acquire_trade_alert_slot(symbol="HDFCBANK.NS", setup_key="k4") is False

    # Advance 61s -> per-minute cap resets, persistence across new instance works
    now[0] += 61.0
    intel2 = TelegramIntelligence(
        db_path=db_file,
        clock=lambda: now[0],
        max_alerts_per_day=10,
        max_alerts_per_minute=2,
        symbol_cooldown_seconds=900,
    )
    assert intel2.try_acquire_trade_alert_slot(symbol="TCS.NS", setup_key="k2") is False
    assert intel2.try_acquire_trade_alert_slot(symbol="HDFCBANK.NS", setup_key="k4") is True


def test_t2_rate_limiting_concurrency(tmp_path):
    db_file = tmp_path / "radar_conc.db"
    intel = TelegramIntelligence(
        db_path=db_file,
        clock=lambda: 1_700_000_000.0,
        max_alerts_per_day=10,
        max_alerts_per_minute=3,
        symbol_cooldown_seconds=900,
    )
    results = []
    lock = threading.Lock()

    def worker(idx):
        ok = intel.try_acquire_trade_alert_slot(symbol=f"SYM{idx}.NS", setup_key=f"s{idx}")
        with lock:
            results.append(ok)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(True) == 3
    assert results.count(False) == 3


def test_t2_strict_eligibility_and_no_mock_fallbacks(tmp_path):
    intel = TelegramIntelligence(db_path=tmp_path / "empty.db")

    # Strict thresholds & missing fields rejected
    assert intel.evaluate_trade_alert_eligibility({"signal": "BUY", "score": 90, "confidence": 90, "risk_reward": 3.0})[0] is False
    assert intel.evaluate_trade_alert_eligibility({"signal": "STRONG BUY", "score": 90})[0] is False
    assert intel.evaluate_trade_alert_eligibility({"signal": "STRONG BUY", "score": 90, "confidence": 79.9, "risk_reward": 2.5})[0] is False
    assert intel.evaluate_trade_alert_eligibility({"signal": "STRONG SELL", "score": 60, "confidence": 85, "risk_reward": 2.1})[0] is True

    # Empty DB / unreachable API must never emit RELIANCE.NS / ₹100,000 mock values
    assert "No watchlist stocks configured" in intel.get_watchlist()
    assert "No watchlist stocks configured" in intel.get_watchlist_report()
    assert "No verified AI decisions available" in intel.get_copilot_analysis("XYZ")
    assert "88.5%" not in intel.get_copilot_analysis("XYZ")

    with patch.object(intel, "_fetch_api", return_value={}):
        assert "Market data unavailable" in intel.generate_morning_report()
        assert "Market data unavailable" in intel.generate_midday_report()
        assert "Market data unavailable" in intel.generate_eod_report()
        assert "Weekly market data unavailable" in intel.generate_weekly_report()


def test_t3_new_commands_and_scanner_filter_validation():
    token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    chat_id = "999888777"

    with patch("telegram_controller.get_config", return_value={"telegram_authorized_chat_id": chat_id}), \
         patch("telegram_controller.send_message") as mock_send, \
         patch.object(tc.intel, "_fetch_api") as mock_api:
        mock_api.return_value = {"status": "HEALTHY", "regime": "BULLISH", "suggestions": ["Hold"]}

        tc.handle_text_command("/start", token, chat_id)
        assert "COMMAND CENTER" in mock_send.call_args[0][2]

        tc.handle_text_command("/sentinel", token, chat_id)
        assert "AI SENTINEL" in mock_send.call_args[0][2]

        tc.handle_text_command("/optimizer", token, chat_id)
        assert "PORTFOLIO OPTIMIZER" in mock_send.call_args[0][2]

        tc.handle_text_command("/macro", token, chat_id)
        assert "GLOBAL MACRO BRIEF" in mock_send.call_args[0][2]

        tc.handle_text_command("/swing min_score=bad", token, chat_id)
        assert "Invalid scanner filter" in mock_send.call_args[0][2]

        mock_api.return_value = {
            "universe_size": 200,
            "total_scanned": 200,
            "qualified_results": [
                {"symbol": "LOW.NS", "signal": "WATCH", "score": 40},
                {"symbol": "HIGH.NS", "signal": "STRONG_BUY", "score": 88},
            ],
        }
        tc.handle_text_command("/swing min_score=80", token, chat_id)
        out = mock_send.call_args[0][2]
        assert "HIGH.NS" in out
        assert "LOW.NS" not in out


def test_t4_ws_event_dedup_and_rate_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    db_file = tmp_path / "ws.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE IF NOT EXISTS telegram_ws_dedup (event_key TEXT PRIMARY KEY, seen_at REAL NOT NULL)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    svc._ws_seen_keys.clear()
    intel = TelegramIntelligence(db_path=db_file, clock=lambda: 1_700_000_000.0)
    ev = {
        "event_type": "trade_alert",
        "event_id": "evt-001",
        "symbol": "TCS.NS",
        "signal": "STRONG BUY",
        "price": 4100.0,
        "confidence": 91.0,
        "risk_reward": 2.4,
        "timestamp": "2026-11-28T10:00:00+05:30",
    }

    with patch.object(svc, "send_message", return_value=True) as mock_send:
        assert svc.process_ws_event(ev, "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", "999888777", intel=intel, db_path=db_file) is True
        assert mock_send.call_count == 1
        # Duplicate event suppressed
        assert svc.process_ws_event(ev, "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", "999888777", intel=intel, db_path=db_file) is False
        assert mock_send.call_count == 1


def test_t5_ist_scheduled_reports_and_restart_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "true")
    db_file = tmp_path / "sched.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE IF NOT EXISTS telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    builders = {
        "morning": lambda: "MORNING",
        "midday": lambda: "MIDDAY",
        "eod": lambda: "EOD",
        "weekly": lambda: "WEEKLY",
    }
    ist = ZoneInfo("Asia/Kolkata")
    tok = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    slot_times = [
        datetime(2026, 11, 28, 8, 35, tzinfo=ist),
        datetime(2026, 11, 28, 10, 5, tzinfo=ist),
        datetime(2026, 11, 28, 12, 35, tzinfo=ist),
        datetime(2026, 11, 28, 15, 50, tzinfo=ist),
    ]

    with patch.object(svc, "send_message", return_value=True) as mock_send:
        sent1 = []
        for dt in slot_times:
            sent1.extend(svc.run_scheduled_reports_tick(tok, "999888777", now_dt=dt, report_builders=builders, db_path=db_file))
        assert len(sent1) == 4
        assert mock_send.call_count == 4

        # Second tick (simulating restart) must NOT resend any already-delivered report
        sent2 = []
        for dt in slot_times:
            sent2.extend(svc.run_scheduled_reports_tick(tok, "999888777", now_dt=dt, report_builders=builders, db_path=db_file))
        assert sent2 == []
        assert mock_send.call_count == 4


def test_r4_rate_limit_3_per_min_and_10_per_day(tmp_path):
    now = [1_700_000_000.0]
    db_file = tmp_path / "rl_r4.db"
    intel = TelegramIntelligence(
        db_path=db_file,
        clock=lambda: now[0],
        max_alerts_per_day=10,
        max_alerts_per_minute=3,
        symbol_cooldown_seconds=900,
    )

    # 3 alerts within 1 minute accepted, 4th denied
    for i in range(3):
        assert intel.try_acquire_trade_alert_slot(symbol=f"S{i}.NS", setup_key=f"k{i}") is True
    assert intel.try_acquire_trade_alert_slot(symbol="S3.NS", setup_key="k3") is False

    # Advance >60s -> 4th accepted; continue in batches of 3 until daily cap 10
    now[0] += 61.0
    assert intel.try_acquire_trade_alert_slot(symbol="S3.NS", setup_key="k3") is True
    for i in range(4, 10):
        if (i - 3) % 3 == 0:
            now[0] += 61.0
        assert intel.try_acquire_trade_alert_slot(symbol=f"S{i}.NS", setup_key=f"k{i}") is True

    # Even after >60s, daily cap of 10 blocks the 11th alert
    now[0] += 61.0
    assert intel.try_acquire_trade_alert_slot(symbol="S10.NS", setup_key="k10") is False


def test_r4_ws_missing_api_key_and_graceful_shutdown(monkeypatch):
    svc = TelegramService.get_instance()
    svc.stop_background_tasks()
    monkeypatch.delenv("RADAR_API_KEY", raising=False)

    with patch.object(svc, "run_heartbeat_check", return_value={"api": True}), \
         patch.object(svc, "process_retry_queue"), \
         patch.object(svc, "resolve_credentials", return_value={"token": "", "chat_id": ""}):
        svc.start_background_tasks("123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11")
        svc._ws_thread.join(timeout=1.0)
        assert not svc._ws_thread.is_alive()
        assert svc.ws_connected is False
        svc.stop_background_tasks()
        assert svc._is_running is False
        assert svc._stop_event.is_set()


def test_r4_scheduler_retries_when_send_fails_and_no_duplicates(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "true")
    db_file = tmp_path / "sched_retry.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE IF NOT EXISTS telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    builders = {
        "morning": lambda: "MORNING",
        "midday": lambda: "MIDDAY",
        "eod": lambda: "EOD",
        "weekly": lambda: "WEEKLY",
    }
    mon_09_ist = datetime(2026, 11, 23, 9, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
    tok = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"

    with patch.object(svc, "send_message", return_value=False):
        assert svc.run_scheduled_reports_tick(tok, "999888777", now_dt=mon_09_ist, report_builders=builders, db_path=db_file) == []

    with patch.object(svc, "send_message", return_value=True) as mock_send:
        sent = svc.run_scheduled_reports_tick(tok, "999888777", now_dt=mon_09_ist, report_builders=builders, db_path=db_file)
        assert len(sent) == 1
        assert mock_send.call_count == 1
        # Repeat tick does not duplicate
        assert svc.run_scheduled_reports_tick(tok, "999888777", now_dt=mon_09_ist, report_builders=builders, db_path=db_file) == []
