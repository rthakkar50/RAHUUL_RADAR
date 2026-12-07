import io
import json
import os
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import telegram_controller as tc
from core.telegram_intelligence import TelegramIntelligence
from core.telegram_service import TelegramService


def test_p2_sigterm_and_sigint_idempotent_shutdown():
    tc.reset_shutdown()
    svc = TelegramService.get_instance()
    svc.stop_background_tasks(join_timeout=1.0)

    # Simulate SIGTERM and repeated SIGINT calls
    tc.request_shutdown(signal.SIGTERM, None)
    assert tc._shutdown_event.is_set() is True
    assert svc._stop_event.is_set() is True

    # Repeated signals must not raise or deadlock
    tc.request_shutdown(signal.SIGINT, None)
    tc.request_shutdown(signal.SIGTERM, None)
    assert tc._shutdown_event.is_set() is True
    tc.reset_shutdown()


def test_p2_install_signal_handlers_in_main_thread():
    with patch("telegram_controller.signal.signal") as mock_sig:
        tc.install_signal_handlers()
        registered = {c.args[0] for c in mock_sig.call_args_list}
        assert signal.SIGTERM in registered
        assert signal.SIGINT in registered


def test_p2_polling_and_workers_exit_cleanly_on_shutdown(monkeypatch):
    tc.reset_shutdown()
    monkeypatch.delenv("RADAR_API_KEY", raising=False)
    svc = TelegramService.get_instance()
    svc.stop_background_tasks(join_timeout=1.0)

    token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    poll_calls = [0]

    class FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"ok": True, "result": []}).encode("utf-8")

    def fake_urlopen(req, timeout=35):
        poll_calls[0] += 1
        tc.request_shutdown(signal.SIGTERM, None)
        return FakeResp()

    with patch("telegram_controller.register_bot_commands", return_value=True), \
         patch("telegram_controller.urllib.request.urlopen", side_effect=fake_urlopen), \
         patch.object(svc, "run_heartbeat_check", return_value={"api": True}), \
         patch.object(svc, "process_retry_queue"), \
         patch.object(svc, "resolve_credentials", return_value={"token": "", "chat_id": ""}):
        ok = tc.telegram_polling(token=token)
        assert ok is True
        assert poll_calls[0] == 1
        assert svc._is_running is False
        assert svc._stop_event.is_set() is True
        if svc._heartbeat_thread is not None:
            assert not svc._heartbeat_thread.is_alive()
        if svc._ws_thread is not None:
            assert not svc._ws_thread.is_alive()

    tc.reset_shutdown()


def test_p2_stop_background_tasks_never_joins_current_thread():
    svc = TelegramService.get_instance()
    svc._is_running = True
    svc._stop_event.clear()
    svc._heartbeat_thread = threading.current_thread()
    try:
        # Must not raise RuntimeError("cannot join current thread")
        svc.stop_background_tasks(join_timeout=1.0)
        assert svc._is_running is False
    finally:
        svc._heartbeat_thread = None


def test_p2_command_handling_unaffected_by_shutdown_support():
    tc.reset_shutdown()
    token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    chat_id = "999888777"
    with patch("telegram_controller.get_config", return_value={"telegram_authorized_chat_id": chat_id}), \
         patch("telegram_controller.send_message") as mock_send:
        tc.handle_text_command("/start", token, chat_id)
        mock_send.assert_called_once()
        assert "COMMAND CENTER" in mock_send.call_args[0][2]


def test_p2_sqlite_busy_timeout_rollback_and_concurrent_writes(tmp_path):
    db_file = tmp_path / "isolated_conc.db"
    conn = TelegramService.connect_db(db_file, timeout=15.0)
    busy_ms = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert busy_ms >= 15000
    conn.execute("CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, val TEXT)")
    conn.commit()

    # Verify transaction rollback leaves state clean
    try:
        conn.execute("INSERT INTO items (val) VALUES (?)", ("rolled_back",))
        raise RuntimeError("simulated error")
    except RuntimeError:
        conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
    conn.close()

    # Concurrent multi-thread writes + rate-limit persistence on isolated DB
    intel = TelegramIntelligence(db_path=db_file, clock=lambda: 1_700_000_000.0, max_alerts_per_day=10, max_alerts_per_minute=10)
    errors = []
    results = []
    lock = threading.Lock()

    def writer(i):
        try:
            ok = intel.try_acquire_trade_alert_slot(symbol=f"SYM{i}.NS", setup_key=f"k{i}")
            with lock:
                results.append(ok)
        except Exception as e:
            with lock:
                errors.append(e)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert results.count(True) == 10


def test_p2_sqlite_isolated_wal_concurrency_and_backup_restore(tmp_path):
    db_file = tmp_path / "isolated_wal.db"
    backup_file = tmp_path / "isolated_wal_backup.db"

    conn = TelegramService.connect_db(db_file, timeout=15.0)
    mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    assert mode.lower() == "wal"
    conn.execute("CREATE TABLE IF NOT EXISTS telegram_retry_queue (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, message TEXT, retries INTEGER)")
    conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries) VALUES (?, ?, ?)", ("999", "hello", 1))
    conn.commit()

    # Concurrent reader + writer under WAL
    read_counts = []
    def reader():
        rc = TelegramService.connect_db(db_file, timeout=15.0)
        read_counts.append(rc.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0])
        rc.close()

    t = threading.Thread(target=reader)
    t.start()
    conn.execute("INSERT INTO telegram_retry_queue (chat_id, message, retries) VALUES (?, ?, ?)", ("999", "world", 0))
    conn.commit()
    t.join()
    assert read_counts and read_counts[0] in (1, 2)

    # Online SQLite backup + restore verification
    bconn = sqlite3.connect(backup_file)
    conn.backup(bconn)
    bconn.close()
    conn.close()

    rconn = TelegramService.connect_db(backup_file, timeout=15.0)
    restored_rows = rconn.execute("SELECT COUNT(*) FROM telegram_retry_queue").fetchone()[0]
    rconn.close()
    assert restored_rows == 2
