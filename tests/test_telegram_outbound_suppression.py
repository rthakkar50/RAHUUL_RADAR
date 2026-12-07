import json
import os
import sqlite3
import sys
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import telegram_controller as tc
from core.telegram_service import TelegramService


DUMMY_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
DUMMY_CHAT_ID = "999888777"


def test_p44_missing_config_disables_outbound(monkeypatch):
    monkeypatch.delenv("TELEGRAM_OUTBOUND_ENABLED", raising=False)
    with patch.object(TelegramService, "_read_raw_config", return_value={}):
        assert TelegramService.is_outbound_enabled() is False


def test_p44_invalid_config_disables_outbound(monkeypatch):
    for bad_val in ("1", "yes", "on", "invalid", "   "):
        monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", bad_val)
        assert TelegramService.is_outbound_enabled() is False


def test_p44_explicit_false_disables_all_outbound_methods(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    svc = TelegramService.get_instance()
    doc_file = tmp_path / "export.csv"
    doc_file.write_text("col\n1\n", encoding="utf-8")

    with patch("urllib.request.urlopen") as mock_urlopen:
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "hello") is False
        assert svc.send_document(DUMMY_TOKEN, DUMMY_CHAT_ID, str(doc_file)) is False
        assert tc.edit_message(DUMMY_TOKEN, DUMMY_CHAT_ID, 1, "updated") is False
        assert tc.answer_callback(DUMMY_TOKEN, "cb-1", "ok") is False
        assert tc.register_bot_commands(DUMMY_TOKEN) is False
        mock_urlopen.assert_not_called()


def test_p44_explicit_true_preserves_outbound_under_mock(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    svc = TelegramService.get_instance()
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp) as mock_urlopen:
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "hello") is True
        assert tc.edit_message(DUMMY_TOKEN, DUMMY_CHAT_ID, 1, "updated") is True
        assert tc.register_bot_commands(DUMMY_TOKEN) is True
        assert mock_urlopen.call_count == 3


def test_p44_retry_queue_not_deleted_or_incremented_when_suppressed(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    db_file = tmp_path / "retry_suppressed.db"
    conn = sqlite3.connect(db_file)
    conn.execute(
        "CREATE TABLE telegram_retry_queue (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL, message TEXT NOT NULL, parse_mode TEXT DEFAULT 'Markdown', retries INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries) VALUES (?, ?, ?)", (DUMMY_CHAT_ID, "pending msg", 2))
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen") as mock_urlopen:
        svc.process_retry_queue(DUMMY_TOKEN)
        mock_urlopen.assert_not_called()

    conn = sqlite3.connect(db_file)
    rows = conn.execute("SELECT id, retries FROM telegram_retry_queue").fetchall()
    conn.close()
    assert len(rows) == 1
    assert rows[0][1] == 2


def test_p44_scheduled_reports_not_marked_delivered_when_suppressed(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    db_file = tmp_path / "sched_suppressed.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    builders = {"morning": lambda: "MORNING", "midday": lambda: "MIDDAY", "eod": lambda: "EOD", "weekly": lambda: "WEEKLY"}
    sat_16_ist = datetime(2026, 11, 28, 16, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

    with patch("urllib.request.urlopen") as mock_urlopen:
        sent = svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=sat_16_ist, report_builders=builders, db_path=db_file)
        assert sent == []
        mock_urlopen.assert_not_called()

    conn = sqlite3.connect(db_file)
    count = conn.execute("SELECT COUNT(*) FROM telegram_scheduled_runs").fetchone()[0]
    conn.close()
    assert count == 0


def test_p44_command_and_callback_cannot_bypass_suppression(monkeypatch):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    with patch("telegram_controller.get_config", return_value={"telegram_authorized_chat_id": DUMMY_CHAT_ID}), \
         patch("urllib.request.urlopen") as mock_urlopen:
        tc.handle_text_command("/start", DUMMY_TOKEN, DUMMY_CHAT_ID)
        tc.handle_callback("menu_home", "cb-1", DUMMY_CHAT_ID, 42, DUMMY_TOKEN)
        mock_urlopen.assert_not_called()


def test_p44_polling_getupdates_works_while_outbound_suppressed(monkeypatch):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    tc.reset_shutdown()
    svc = TelegramService.get_instance()
    svc.stop_background_tasks(join_timeout=1.0)
    called_urls = []

    class FakeResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return json.dumps({
                "ok": True,
                "result": [{"update_id": 10, "message": {"chat": {"id": int(DUMMY_CHAT_ID)}, "text": "/start"}}],
            }).encode("utf-8")

    def fake_urlopen(req, timeout=35):
        called_urls.append(req.full_url)
        return FakeResp()

    with patch("telegram_controller.get_config", return_value={"telegram_authorized_chat_id": DUMMY_CHAT_ID}), \
         patch("telegram_controller.urllib.request.urlopen", side_effect=fake_urlopen), \
         patch.object(svc, "start_background_tasks"), \
         patch.object(svc, "stop_background_tasks"):
        assert tc.telegram_polling(token=DUMMY_TOKEN, max_polls=1) is True

    # Only getUpdates was called; no sendMessage / setMyCommands
    assert len(called_urls) == 1
    assert "/getUpdates" in called_urls[0]


def test_p491_ws_event_suppressed_no_rate_limit_or_dedup_mutation(monkeypatch, tmp_path):
    from core.telegram_intelligence import TelegramIntelligence

    db_file = tmp_path / "ws_low02.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE IF NOT EXISTS telegram_ws_dedup (event_key TEXT PRIMARY KEY, seen_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS telegram_retry_queue (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL, message TEXT NOT NULL, parse_mode TEXT DEFAULT 'Markdown', retries INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    svc._ws_seen_keys.clear()
    intel = TelegramIntelligence(db_path=db_file, clock=lambda: 1_700_000_000.0)
    ev = {
        "event_type": "trade_alert",
        "event_id": "evt-low02-1",
        "symbol": "TCS.NS",
        "signal": "STRONG BUY",
        "price": 4100.0,
        "confidence": 91.0,
        "risk_reward": 2.4,
        "timestamp": "2026-11-29T10:00:00+05:30",
    }

    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    with patch.object(intel, "try_acquire_trade_alert_slot", wraps=intel.try_acquire_trade_alert_slot) as mock_slot, \
         patch.object(svc, "send_message") as mock_send:
        assert svc.process_ws_event(ev, DUMMY_TOKEN, DUMMY_CHAT_ID, intel=intel, db_path=db_file) is False
        mock_slot.assert_not_called()
        mock_send.assert_not_called()

    assert "evt-low02-1" not in svc._ws_seen_keys
    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_ws_dedup").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 0
    conn.close()

    # Once outbound is explicitly enabled, the same event was NOT consumed and can now be processed
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    with patch.object(svc, "send_message", return_value=True) as mock_send:
        assert svc.process_ws_event(ev, DUMMY_TOKEN, DUMMY_CHAT_ID, intel=intel, db_path=db_file) is True
        assert mock_send.call_count == 1
        # Second attempt is deduplicated
        assert svc.process_ws_event(ev, DUMMY_TOKEN, DUMMY_CHAT_ID, intel=intel, db_path=db_file) is False
        assert mock_send.call_count == 1


def test_p4121_scheduled_reports_disabled_while_outbound_enabled(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "false")
    db_file = tmp_path / "p4121_sched_off.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.execute("CREATE TABLE telegram_retry_queue (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL, message TEXT NOT NULL, parse_mode TEXT DEFAULT 'Markdown', retries INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    builder_calls = []
    builders = {
        "morning": lambda: builder_calls.append("morning") or "M",
        "midday": lambda: builder_calls.append("midday") or "MD",
        "eod": lambda: builder_calls.append("eod") or "E",
        "weekly": lambda: builder_calls.append("weekly") or "W",
    }
    mon_0835_ist = datetime(2026, 11, 23, 8, 35, tzinfo=ZoneInfo("Asia/Kolkata"))

    with patch.object(svc, "send_message") as mock_send:
        sent = svc.run_scheduled_reports_tick(
            DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=mon_0835_ist, report_builders=builders, db_path=db_file
        )
        assert sent == []
        mock_send.assert_not_called()
        assert builder_calls == []

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_scheduled_runs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 0
    conn.close()


def test_p4121_scheduled_reports_flag_strict_parsing(monkeypatch):
    # Missing variable -> False
    monkeypatch.delenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", raising=False)
    assert TelegramService.is_scheduled_reports_enabled(config={}) is False

    # Empty, false, 0, 1, yes, on, arbitrary text -> False
    for bad in ("", "   ", "false", "FALSE", "0", "1", "yes", "on", "arbitrary"):
        monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", bad)
        assert TelegramService.is_scheduled_reports_enabled(config={}) is False

    # Only true (case-insensitive, trimmed) -> True
    for good in ("true", "TRUE", " True "):
        monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", good)
        assert TelegramService.is_scheduled_reports_enabled(config={}) is True


def test_p4121_outbound_disabled_overrides_scheduled_enabled(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "true")
    db_file = tmp_path / "p4121_ob_off.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    builder_calls = []
    builders = {"morning": lambda: builder_calls.append("morning") or "M"}
    mon_0835_ist = datetime(2026, 11, 23, 8, 35, tzinfo=ZoneInfo("Asia/Kolkata"))

    with patch.object(svc, "send_message") as mock_send:
        assert svc.run_scheduled_reports_tick(
            DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=mon_0835_ist, report_builders=builders, db_path=db_file
        ) == []
        mock_send.assert_not_called()
        assert builder_calls == []

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_scheduled_runs").fetchone()[0] == 0
    conn.close()


def test_p4121_ws_alerts_work_while_scheduled_reports_disabled(monkeypatch, tmp_path):
    from core.telegram_intelligence import TelegramIntelligence

    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "false")
    db_file = tmp_path / "p4121_ws_ok.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE IF NOT EXISTS telegram_ws_dedup (event_key TEXT PRIMARY KEY, seen_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    svc._ws_seen_keys.clear()
    intel = TelegramIntelligence(db_path=db_file, clock=lambda: 1_700_000_000.0)
    ev = {
        "event_type": "trade_alert",
        "event_id": "evt-p4121-ws-1",
        "symbol": "SYNTH.NS",
        "signal": "STRONG BUY",
        "price": 100.0,
        "confidence": 90.0,
        "risk_reward": 2.5,
        "timestamp": "2026-11-29T10:00:00+05:30",
    }

    with patch.object(svc, "send_message", return_value=True) as mock_send:
        assert svc.process_ws_event(ev, DUMMY_TOKEN, DUMMY_CHAT_ID, intel=intel, db_path=db_file) is True
        assert mock_send.call_count == 1

        # Scheduled report in active window must still remain suppressed
        mon_0835_ist = datetime(2026, 11, 23, 8, 35, tzinfo=ZoneInfo("Asia/Kolkata"))
        assert svc.run_scheduled_reports_tick(
            DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=mon_0835_ist, report_builders={"morning": lambda: "M"}, db_path=db_file
        ) == []
        assert mock_send.call_count == 1


def test_p4123_scheduled_reports_env_precedence_and_config_fallback(monkeypatch):
    # 1-4: Missing environment key falls back to config
    monkeypatch.delenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", raising=False)
    assert TelegramService.is_scheduled_reports_enabled(config={"telegram_scheduled_reports_enabled": True}) is True
    assert TelegramService.is_scheduled_reports_enabled(config={"telegram_scheduled_reports_enabled": " TRUE "}) is True
    assert TelegramService.is_scheduled_reports_enabled(config={"telegram_scheduled_reports_enabled": False}) is False
    for invalid_cfg in ("", "1", "yes", "on", "invalid", 1, None, []):
        assert TelegramService.is_scheduled_reports_enabled(config={"telegram_scheduled_reports_enabled": invalid_cfg}) is False

    # 5: Present env 'true' overrides config False
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "true")
    assert TelegramService.is_scheduled_reports_enabled(config={"telegram_scheduled_reports_enabled": False}) is True

    # 6: Present env 'false' overrides config True
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "false")
    assert TelegramService.is_scheduled_reports_enabled(config={"telegram_scheduled_reports_enabled": True}) is False

    # 7-9: Present empty, whitespace-only, or invalid env MUST fail closed even if config is True
    for bad_env in ("", "   ", "\t\n", "1", "0", "yes", "on", "invalid"):
        monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", bad_env)
        assert TelegramService.is_scheduled_reports_enabled(config={"telegram_scheduled_reports_enabled": True}) is False

    # 10: Case and whitespace normalization for 'true'
    for good_env in ("true", "TRUE", " True ", "\tTrUe\n"):
        monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", good_env)
        assert TelegramService.is_scheduled_reports_enabled(config={"telegram_scheduled_reports_enabled": False}) is True


def test_t55520a_scheduled_reports_suppression_log_identifies_scheduled_flag(monkeypatch, tmp_path, caplog):
    import logging

    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "false")
    db_file = tmp_path / "t55520a_sched_log.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    mon_0835_ist = datetime(2026, 11, 23, 8, 35, tzinfo=ZoneInfo("Asia/Kolkata"))

    with caplog.at_level(logging.INFO, logger=svc.logger.name):
        sent = svc.run_scheduled_reports_tick(
            DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=mon_0835_ist, report_builders={"morning": lambda: "M"}, db_path=db_file
        )
    assert sent == []
    messages = [r.getMessage() for r in caplog.records if "suppressed" in r.getMessage()]
    assert any("scheduled_reports_disabled" in m and "TELEGRAM_SCHEDULED_REPORTS_ENABLED=false" in m for m in messages)
    assert not any("TELEGRAM_OUTBOUND_ENABLED" in m for m in messages)
    assert not any(DUMMY_TOKEN in m or DUMMY_CHAT_ID in m for m in messages)


def test_t55520a_global_outbound_suppression_log_identifies_outbound_flag(monkeypatch, tmp_path, caplog):
    import logging

    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "true")
    db_file = tmp_path / "t55520a_ob_log.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    mon_0835_ist = datetime(2026, 11, 23, 8, 35, tzinfo=ZoneInfo("Asia/Kolkata"))

    with caplog.at_level(logging.INFO, logger=svc.logger.name):
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "hello") is False
        assert svc.run_scheduled_reports_tick(
            DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=mon_0835_ist, report_builders={"morning": lambda: "M"}, db_path=db_file
        ) == []

    messages = [r.getMessage() for r in caplog.records if "suppressed" in r.getMessage()]
    assert any("sendMessage" in m and "TELEGRAM_OUTBOUND_ENABLED=false" in m for m in messages)
    assert any("scheduled_reports" in m and "TELEGRAM_OUTBOUND_ENABLED=false" in m for m in messages)
    assert not any("TELEGRAM_SCHEDULED_REPORTS_ENABLED" in m for m in messages)
    assert not any(DUMMY_TOKEN in m or DUMMY_CHAT_ID in m for m in messages)


def test_t55520a_scanner_signal_allowed_when_scheduled_reports_disabled(monkeypatch, tmp_path):
    from core.telegram_intelligence import TelegramIntelligence

    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "false")
    db_file = tmp_path / "t55520a_scanner_ok.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE IF NOT EXISTS telegram_ws_dedup (event_key TEXT PRIMARY KEY, seen_at REAL NOT NULL)")
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    svc._ws_seen_keys.clear()
    intel = TelegramIntelligence(db_path=db_file, clock=lambda: 1_700_000_000.0)
    ev = {
        "event_type": "scanner_signal",
        "event_id": "evt-t55520a-scan-1",
        "symbol": "SYNTH.NS",
        "signal": "BUY",
        "price": 100.0,
        "confidence": 85.0,
        "timestamp": "2026-12-02T10:00:00+05:30",
    }

    with patch.object(svc, "send_message", return_value=True) as mock_send:
        assert svc.process_ws_event(ev, DUMMY_TOKEN, DUMMY_CHAT_ID, intel=intel, db_path=db_file) is True
        assert mock_send.call_count == 1
