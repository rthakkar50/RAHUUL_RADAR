import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.telegram_service import TelegramService


DUMMY_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
DUMMY_CHAT_ID = "999888777"


def _create_retry_db(db_file):
    conn = sqlite3.connect(db_file)
    conn.execute(
        "CREATE TABLE telegram_retry_queue (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL, message TEXT NOT NULL, parse_mode TEXT DEFAULT 'Markdown', retries INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.commit()
    conn.close()


def test_p4101_retry_fresh_record_sent(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    db_file = tmp_path / "retry_fresh.db"
    _create_retry_db(db_file)
    now = datetime(2026, 11, 29, 14, 0, 0, tzinfo=timezone.utc)
    fresh_ts = (now - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_file)
    conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries, created_at) VALUES (?, ?, ?, ?)", (DUMMY_CHAT_ID, "fresh", 1, fresh_ts))
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.__enter__.return_value = mock_resp

    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen", return_value=mock_resp) as mock_urlopen:
        svc.process_retry_queue(DUMMY_TOKEN, max_age_seconds=3600, now_utc=now)
        assert mock_urlopen.call_count == 1

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 0
    conn.close()


def _create_sched_db(db_file):
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.commit()
    conn.close()


def test_p4101_schedule_windows_and_no_missed_burst(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "true")
    db_file = tmp_path / "sched_win.db"
    _create_sched_db(db_file)
    svc = TelegramService.get_instance()
    ist = ZoneInfo("Asia/Kolkata")
    builders = {"morning": lambda: "M", "midday": lambda: "MD", "eod": lambda: "E", "weekly": lambda: "W"}

    with patch.object(svc, "send_message", return_value=True):
        # 19:00 IST on Saturday: all slots expired -> zero burst!
        late_sat = datetime(2026, 11, 28, 19, 0, tzinfo=ist)
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=late_sat, report_builders=builders, db_path=db_file) == []

        # Morning inside window (08:30..09:14) -> fires once; at 09:15 -> expired; at 12:35 -> only midday fires
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 8, 30, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-23:morning"]
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 8, 45, tzinfo=ist), report_builders=builders, db_path=db_file) == []
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 12, 35, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-23:midday"]
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 15, 50, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-23:eod"]
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 28, 10, 10, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-W48:weekly"]

        # Exact expiry boundary (09:30:00 for 08:30 + 60m) does not fire on next day
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 24, 9, 30, tzinfo=ist), report_builders=builders, db_path=db_file) == []
        # Next day rollover inside window fires
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 24, 8, 31, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-24:morning"]


def test_p4101_schedule_suppressed_does_not_mark_db(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    db_file = tmp_path / "sched_sup.db"
    _create_sched_db(db_file)
    svc = TelegramService.get_instance()
    ist = ZoneInfo("Asia/Kolkata")
    builders = {"morning": lambda: "M"}
    assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 8, 35, tzinfo=ist), report_builders=builders, db_path=db_file) == []
    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_scheduled_runs").fetchone()[0] == 0
    conn.close()


def test_p4101_markdown_escaping_and_double_escape_prevention():
    esc = TelegramService.escape_markdown
    assert esc("") == ""
    assert esc(None) == ""
    assert esc("M_M.NS") == r"M\_M.NS"
    assert esc("a*b[c](d)`e`\\f") == r"a\*b\[c](d)\`e\`\f"
    # Double-escape prevention
    once = esc("M_M*TEST[1]`x`")
    assert esc(once) == once
    # Unicode / Gujarati preserved
    guj = "ગુજરાતી_ટેસ્ટ"
    assert esc(guj) == r"ગુજરાતી\_ટેસ્ટ"
    # Long content preserved
    long_txt = "SYM_" * 500
    assert len(esc(long_txt)) == len(long_txt) + 500


def test_p4101_ws_alert_preserves_static_markdown_and_escapes_dynamic():
    svc = TelegramService.get_instance()
    msg = svc.format_ws_alert({
        "event_type": "trade_alert",
        "symbol": "M_M.NS",
        "signal": "STRONG_BUY",
        "price": 2500.0,
    })
    assert "*LIVE TRADE\\_ALERT: M\\_M.NS*" in msg
    assert "• *Signal*: `STRONG\\_BUY`" in msg


def test_p4101_send_message_plain_text_fallback_on_400(monkeypatch):
    import urllib.error
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    svc = TelegramService.get_instance()

    ok_resp = MagicMock()
    ok_resp.status = 200
    ok_resp.__enter__.return_value = ok_resp

    err_400 = urllib.error.HTTPError("https://api.telegram.org/botx/sendMessage", 400, "Bad Request", {}, None)
    calls = []

    def fake_urlopen(req, timeout=10):
        calls.append(req.data.decode("utf-8"))
        if len(calls) == 1:
            raise err_400
        return ok_resp

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "broken_markdown_[text") is True
    assert len(calls) == 2
    assert "parse_mode=Markdown" in calls[0]
    assert "parse_mode=" not in calls[1]


def test_p4103_retry_future_timestamp_and_ttl_boundaries_and_formats(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    db_file = tmp_path / "retry_future.db"
    _create_retry_db(db_file)
    now = datetime(2026, 11, 29, 14, 0, 0, tzinfo=timezone.utc)

    future_ts = (now + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    below_ttl = (now - timedelta(seconds=3599)).strftime("%Y-%m-%d %H:%M:%S")
    above_ttl = (now - timedelta(seconds=3601)).strftime("%Y-%m-%d %H:%M:%S")
    utc_z = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    iso_offset = (now - timedelta(minutes=5)).astimezone(ZoneInfo("Asia/Kolkata")).isoformat()

    conn = sqlite3.connect(db_file)
    for msg, ts in [("future", future_ts), ("above", above_ttl), ("below", below_ttl), ("utcz", utc_z), ("iso", iso_offset)]:
        conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries, created_at) VALUES (?, ?, ?, ?)", (DUMMY_CHAT_ID, msg, 0, ts))
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    ok_resp = MagicMock()
    ok_resp.status = 200
    ok_resp.__enter__.return_value = ok_resp
    sent_payloads = []

    def fake_urlopen(req, timeout=10):
        sent_payloads.append(req.data.decode("utf-8"))
        return ok_resp

    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen", side_effect=fake_urlopen):
        svc.process_retry_queue(DUMMY_TOKEN, max_age_seconds=3600, now_utc=now)

    # Only below_ttl, utc_z, and iso_offset are sent; future and above_ttl are dropped without sending
    assert len(sent_payloads) == 3
    joined = " ".join(sent_payloads)
    assert "future" not in joined
    assert "above" not in joined

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 0
    conn.close()


def test_p4103_retry_invalid_zero_negative_max_age_defaults_to_3600(monkeypatch):
    for bad in ("abc", "0", "-10", ""):
        monkeypatch.setenv("TELEGRAM_RETRY_MAX_AGE_SECONDS", bad)
        assert TelegramService.get_retry_max_age_seconds() == 3600
    monkeypatch.setenv("TELEGRAM_RETRY_MAX_AGE_SECONDS", "900")
    assert TelegramService.get_retry_max_age_seconds() == 900


def test_p4103_send_message_non_400_and_failed_fallback_enqueue_once(monkeypatch, tmp_path):
    import urllib.error
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    db_file = tmp_path / "retry_fb.db"
    _create_retry_db(db_file)
    svc = TelegramService.get_instance()

    # Non-400 (500) -> no fallback, 1 retry enqueued
    err_500 = urllib.error.HTTPError("https://api.telegram.org/botx/sendMessage", 500, "Server Error", {}, None)
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen", side_effect=err_500) as m_open:
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "msg1") is False
        assert m_open.call_count == 1

    # Failed 400 + failed fallback -> 2 HTTP calls, still only 1 retry row added
    err_400 = urllib.error.HTTPError("https://api.telegram.org/botx/sendMessage", 400, "Bad Request", {}, None)
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen", side_effect=[err_400, RuntimeError("net down")]) as m_open:
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "msg2") is False
        assert m_open.call_count == 2

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 2
    conn.close()


def test_p4101_retry_expired_and_exact_boundary_never_sent(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    db_file = tmp_path / "retry_exp.db"
    _create_retry_db(db_file)
    now = datetime(2026, 11, 29, 14, 0, 0, tzinfo=timezone.utc)
    expired_ts = "2026-08-03 15:16:39"
    boundary_ts = (now - timedelta(seconds=3600)).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_file)
    conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries, created_at) VALUES (?, ?, ?, ?)", (DUMMY_CHAT_ID, "old", 1, expired_ts))
    conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries, created_at) VALUES (?, ?, ?, ?)", (DUMMY_CHAT_ID, "boundary", 1, boundary_ts))
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen") as mock_urlopen:
        svc.process_retry_queue(DUMMY_TOKEN, max_age_seconds=3600, now_utc=now)
        mock_urlopen.assert_not_called()

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 0
    conn.close()


def _create_sched_db(db_file):
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.commit()
    conn.close()


def test_p4101_schedule_windows_and_no_missed_burst(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "true")
    db_file = tmp_path / "sched_win.db"
    _create_sched_db(db_file)
    svc = TelegramService.get_instance()
    ist = ZoneInfo("Asia/Kolkata")
    builders = {"morning": lambda: "M", "midday": lambda: "MD", "eod": lambda: "E", "weekly": lambda: "W"}

    with patch.object(svc, "send_message", return_value=True):
        # 19:00 IST on Saturday: all slots expired -> zero burst!
        late_sat = datetime(2026, 11, 28, 19, 0, tzinfo=ist)
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=late_sat, report_builders=builders, db_path=db_file) == []

        # Morning inside window (08:30..09:14) -> fires once; at 09:15 -> expired; at 12:35 -> only midday fires
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 8, 30, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-23:morning"]
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 8, 45, tzinfo=ist), report_builders=builders, db_path=db_file) == []
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 12, 35, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-23:midday"]
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 15, 50, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-23:eod"]
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 28, 10, 10, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-W48:weekly"]

        # Exact expiry boundary (09:30:00 for 08:30 + 60m) does not fire on next day
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 24, 9, 30, tzinfo=ist), report_builders=builders, db_path=db_file) == []
        # Next day rollover inside window fires
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 24, 8, 31, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-24:morning"]


def test_p4101_schedule_suppressed_does_not_mark_db(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    db_file = tmp_path / "sched_sup.db"
    _create_sched_db(db_file)
    svc = TelegramService.get_instance()
    ist = ZoneInfo("Asia/Kolkata")
    builders = {"morning": lambda: "M"}
    assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 8, 35, tzinfo=ist), report_builders=builders, db_path=db_file) == []
    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_scheduled_runs").fetchone()[0] == 0
    conn.close()


def test_p4101_markdown_escaping_and_double_escape_prevention():
    esc = TelegramService.escape_markdown
    assert esc("") == ""
    assert esc(None) == ""
    assert esc("M_M.NS") == r"M\_M.NS"
    assert esc("a*b[c](d)`e`\\f") == r"a\*b\[c](d)\`e\`\f"
    # Double-escape prevention
    once = esc("M_M*TEST[1]`x`")
    assert esc(once) == once
    # Unicode / Gujarati preserved
    guj = "ગુજરાતી_ટેસ્ટ"
    assert esc(guj) == r"ગુજરાતી\_ટેસ્ટ"
    # Long content preserved
    long_txt = "SYM_" * 500
    assert len(esc(long_txt)) == len(long_txt) + 500


def test_p4101_ws_alert_preserves_static_markdown_and_escapes_dynamic():
    svc = TelegramService.get_instance()
    msg = svc.format_ws_alert({
        "event_type": "trade_alert",
        "symbol": "M_M.NS",
        "signal": "STRONG_BUY",
        "price": 2500.0,
    })
    assert "*LIVE TRADE\\_ALERT: M\\_M.NS*" in msg
    assert "• *Signal*: `STRONG\\_BUY`" in msg


def test_p4101_send_message_plain_text_fallback_on_400(monkeypatch):
    import urllib.error
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    svc = TelegramService.get_instance()

    ok_resp = MagicMock()
    ok_resp.status = 200
    ok_resp.__enter__.return_value = ok_resp

    err_400 = urllib.error.HTTPError("https://api.telegram.org/botx/sendMessage", 400, "Bad Request", {}, None)
    calls = []

    def fake_urlopen(req, timeout=10):
        calls.append(req.data.decode("utf-8"))
        if len(calls) == 1:
            raise err_400
        return ok_resp

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "broken_markdown_[text") is True
    assert len(calls) == 2
    assert "parse_mode=Markdown" in calls[0]
    assert "parse_mode=" not in calls[1]


def test_p4103_retry_future_timestamp_and_ttl_boundaries_and_formats(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    db_file = tmp_path / "retry_future.db"
    _create_retry_db(db_file)
    now = datetime(2026, 11, 29, 14, 0, 0, tzinfo=timezone.utc)

    future_ts = (now + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    below_ttl = (now - timedelta(seconds=3599)).strftime("%Y-%m-%d %H:%M:%S")
    above_ttl = (now - timedelta(seconds=3601)).strftime("%Y-%m-%d %H:%M:%S")
    utc_z = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    iso_offset = (now - timedelta(minutes=5)).astimezone(ZoneInfo("Asia/Kolkata")).isoformat()

    conn = sqlite3.connect(db_file)
    for msg, ts in [("future", future_ts), ("above", above_ttl), ("below", below_ttl), ("utcz", utc_z), ("iso", iso_offset)]:
        conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries, created_at) VALUES (?, ?, ?, ?)", (DUMMY_CHAT_ID, msg, 0, ts))
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    ok_resp = MagicMock()
    ok_resp.status = 200
    ok_resp.__enter__.return_value = ok_resp
    sent_payloads = []

    def fake_urlopen(req, timeout=10):
        sent_payloads.append(req.data.decode("utf-8"))
        return ok_resp

    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen", side_effect=fake_urlopen):
        svc.process_retry_queue(DUMMY_TOKEN, max_age_seconds=3600, now_utc=now)

    # Only below_ttl, utc_z, and iso_offset are sent; future and above_ttl are dropped without sending
    assert len(sent_payloads) == 3
    joined = " ".join(sent_payloads)
    assert "future" not in joined
    assert "above" not in joined

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 0
    conn.close()


def test_p4103_retry_invalid_zero_negative_max_age_defaults_to_3600(monkeypatch):
    for bad in ("abc", "0", "-10", ""):
        monkeypatch.setenv("TELEGRAM_RETRY_MAX_AGE_SECONDS", bad)
        assert TelegramService.get_retry_max_age_seconds() == 3600
    monkeypatch.setenv("TELEGRAM_RETRY_MAX_AGE_SECONDS", "900")
    assert TelegramService.get_retry_max_age_seconds() == 900


def test_p4103_send_message_non_400_and_failed_fallback_enqueue_once(monkeypatch, tmp_path):
    import urllib.error
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    db_file = tmp_path / "retry_fb.db"
    _create_retry_db(db_file)
    svc = TelegramService.get_instance()

    # Non-400 (500) -> no fallback, 1 retry enqueued
    err_500 = urllib.error.HTTPError("https://api.telegram.org/botx/sendMessage", 500, "Server Error", {}, None)
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen", side_effect=err_500) as m_open:
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "msg1") is False
        assert m_open.call_count == 1

    # Failed 400 + failed fallback -> 2 HTTP calls, still only 1 retry row added
    err_400 = urllib.error.HTTPError("https://api.telegram.org/botx/sendMessage", 400, "Bad Request", {}, None)
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen", side_effect=[err_400, RuntimeError("net down")]) as m_open:
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "msg2") is False
        assert m_open.call_count == 2

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 2
    conn.close()


def test_p4101_retry_missing_and_invalid_timestamp_never_sent(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    db_file = tmp_path / "retry_badts.db"
    _create_retry_db(db_file)
    conn = sqlite3.connect(db_file)
    conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries, created_at) VALUES (?, ?, ?, ?)", (DUMMY_CHAT_ID, "no_ts", 0, None))
    conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries, created_at) VALUES (?, ?, ?, ?)", (DUMMY_CHAT_ID, "bad_ts", 0, "not-a-timestamp"))
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen") as mock_urlopen:
        svc.process_retry_queue(DUMMY_TOKEN, max_age_seconds=3600)
        mock_urlopen.assert_not_called()


def test_p4101_retry_max_retries_and_suppressed_preserve(monkeypatch, tmp_path):
    db_file = tmp_path / "retry_max.db"
    _create_retry_db(db_file)
    now = datetime(2026, 11, 29, 14, 0, 0, tzinfo=timezone.utc)
    fresh_ts = (now - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_file)
    conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries, created_at) VALUES (?, ?, ?, ?)", (DUMMY_CHAT_ID, "maxed", 5, fresh_ts))
    conn.commit()
    conn.close()

    # Suppressed mode does not mutate anything
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    svc = TelegramService.get_instance()
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen") as mock_urlopen:
        svc.process_retry_queue(DUMMY_TOKEN, max_age_seconds=3600, now_utc=now)
        mock_urlopen.assert_not_called()
    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 1
    conn.close()

    # Enabled mode drops retries >= 5 without sending
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen") as mock_urlopen:
        svc.process_retry_queue(DUMMY_TOKEN, max_age_seconds=3600, now_utc=now)
        mock_urlopen.assert_not_called()
    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 0
    conn.close()


def _create_sched_db(db_file):
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE telegram_scheduled_runs (report_key TEXT PRIMARY KEY, sent_at REAL NOT NULL)")
    conn.commit()
    conn.close()


def test_p4101_schedule_windows_and_no_missed_burst(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_SCHEDULED_REPORTS_ENABLED", "true")
    db_file = tmp_path / "sched_win.db"
    _create_sched_db(db_file)
    svc = TelegramService.get_instance()
    ist = ZoneInfo("Asia/Kolkata")
    builders = {"morning": lambda: "M", "midday": lambda: "MD", "eod": lambda: "E", "weekly": lambda: "W"}

    with patch.object(svc, "send_message", return_value=True):
        # 19:00 IST on Saturday: all slots expired -> zero burst!
        late_sat = datetime(2026, 11, 28, 19, 0, tzinfo=ist)
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=late_sat, report_builders=builders, db_path=db_file) == []

        # Morning inside window (08:30..09:14) -> fires once; at 09:15 -> expired; at 12:35 -> only midday fires
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 8, 30, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-23:morning"]
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 8, 45, tzinfo=ist), report_builders=builders, db_path=db_file) == []
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 12, 35, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-23:midday"]
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 15, 50, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-23:eod"]
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 28, 10, 10, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-W48:weekly"]

        # Exact expiry boundary (09:30:00 for 08:30 + 60m) does not fire on next day
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 24, 9, 30, tzinfo=ist), report_builders=builders, db_path=db_file) == []
        # Next day rollover inside window fires
        assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 24, 8, 31, tzinfo=ist), report_builders=builders, db_path=db_file) == ["2026-11-24:morning"]


def test_p4101_schedule_suppressed_does_not_mark_db(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "false")
    db_file = tmp_path / "sched_sup.db"
    _create_sched_db(db_file)
    svc = TelegramService.get_instance()
    ist = ZoneInfo("Asia/Kolkata")
    builders = {"morning": lambda: "M"}
    assert svc.run_scheduled_reports_tick(DUMMY_TOKEN, DUMMY_CHAT_ID, now_dt=datetime(2026, 11, 23, 8, 35, tzinfo=ist), report_builders=builders, db_path=db_file) == []
    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_scheduled_runs").fetchone()[0] == 0
    conn.close()


def test_p4101_markdown_escaping_and_double_escape_prevention():
    esc = TelegramService.escape_markdown
    assert esc("") == ""
    assert esc(None) == ""
    assert esc("M_M.NS") == r"M\_M.NS"
    assert esc("a*b[c](d)`e`\\f") == r"a\*b\[c](d)\`e\`\f"
    # Double-escape prevention
    once = esc("M_M*TEST[1]`x`")
    assert esc(once) == once
    # Unicode / Gujarati preserved
    guj = "ગુજરાતી_ટેસ્ટ"
    assert esc(guj) == r"ગુજરાતી\_ટેસ્ટ"
    # Long content preserved
    long_txt = "SYM_" * 500
    assert len(esc(long_txt)) == len(long_txt) + 500


def test_p4101_ws_alert_preserves_static_markdown_and_escapes_dynamic():
    svc = TelegramService.get_instance()
    msg = svc.format_ws_alert({
        "event_type": "trade_alert",
        "symbol": "M_M.NS",
        "signal": "STRONG_BUY",
        "price": 2500.0,
    })
    assert "*LIVE TRADE\\_ALERT: M\\_M.NS*" in msg
    assert "• *Signal*: `STRONG\\_BUY`" in msg


def test_p4101_send_message_plain_text_fallback_on_400(monkeypatch):
    import urllib.error
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    svc = TelegramService.get_instance()

    ok_resp = MagicMock()
    ok_resp.status = 200
    ok_resp.__enter__.return_value = ok_resp

    err_400 = urllib.error.HTTPError("https://api.telegram.org/botx/sendMessage", 400, "Bad Request", {}, None)
    calls = []

    def fake_urlopen(req, timeout=10):
        calls.append(req.data.decode("utf-8"))
        if len(calls) == 1:
            raise err_400
        return ok_resp

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "broken_markdown_[text") is True
    assert len(calls) == 2
    assert "parse_mode=Markdown" in calls[0]
    assert "parse_mode=" not in calls[1]


def test_p4103_retry_future_timestamp_and_ttl_boundaries_and_formats(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    db_file = tmp_path / "retry_future.db"
    _create_retry_db(db_file)
    now = datetime(2026, 11, 29, 14, 0, 0, tzinfo=timezone.utc)

    future_ts = (now + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    below_ttl = (now - timedelta(seconds=3599)).strftime("%Y-%m-%d %H:%M:%S")
    above_ttl = (now - timedelta(seconds=3601)).strftime("%Y-%m-%d %H:%M:%S")
    utc_z = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    iso_offset = (now - timedelta(minutes=5)).astimezone(ZoneInfo("Asia/Kolkata")).isoformat()

    conn = sqlite3.connect(db_file)
    for msg, ts in [("future", future_ts), ("above", above_ttl), ("below", below_ttl), ("utcz", utc_z), ("iso", iso_offset)]:
        conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries, created_at) VALUES (?, ?, ?, ?)", (DUMMY_CHAT_ID, msg, 0, ts))
    conn.commit()
    conn.close()

    svc = TelegramService.get_instance()
    ok_resp = MagicMock()
    ok_resp.status = 200
    ok_resp.__enter__.return_value = ok_resp
    sent_payloads = []

    def fake_urlopen(req, timeout=10):
        sent_payloads.append(req.data.decode("utf-8"))
        return ok_resp

    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen", side_effect=fake_urlopen):
        svc.process_retry_queue(DUMMY_TOKEN, max_age_seconds=3600, now_utc=now)

    # Only below_ttl, utc_z, and iso_offset are sent; future and above_ttl are dropped without sending
    assert len(sent_payloads) == 3
    joined = " ".join(sent_payloads)
    assert "future" not in joined
    assert "above" not in joined

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 0
    conn.close()


def test_p4103_retry_invalid_zero_negative_max_age_defaults_to_3600(monkeypatch):
    for bad in ("abc", "0", "-10", ""):
        monkeypatch.setenv("TELEGRAM_RETRY_MAX_AGE_SECONDS", bad)
        assert TelegramService.get_retry_max_age_seconds() == 3600
    monkeypatch.setenv("TELEGRAM_RETRY_MAX_AGE_SECONDS", "900")
    assert TelegramService.get_retry_max_age_seconds() == 900


def test_p4103_send_message_non_400_and_failed_fallback_enqueue_once(monkeypatch, tmp_path):
    import urllib.error
    monkeypatch.setenv("TELEGRAM_OUTBOUND_ENABLED", "true")
    db_file = tmp_path / "retry_fb.db"
    _create_retry_db(db_file)
    svc = TelegramService.get_instance()

    # Non-400 (500) -> no fallback, 1 retry enqueued
    err_500 = urllib.error.HTTPError("https://api.telegram.org/botx/sendMessage", 500, "Server Error", {}, None)
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen", side_effect=err_500) as m_open:
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "msg1") is False
        assert m_open.call_count == 1

    # Failed 400 + failed fallback -> 2 HTTP calls, still only 1 retry row added
    err_400 = urllib.error.HTTPError("https://api.telegram.org/botx/sendMessage", 400, "Bad Request", {}, None)
    with patch("core.telegram_service.DB_PATH", db_file), \
         patch("urllib.request.urlopen", side_effect=[err_400, RuntimeError("net down")]) as m_open:
        assert svc.send_message(DUMMY_TOKEN, DUMMY_CHAT_ID, "msg2") is False
        assert m_open.call_count == 2

    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0] == 2
    conn.close()
