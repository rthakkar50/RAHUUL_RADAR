import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from core.telegram_service import TelegramService


class _FakeWS:
    def __init__(self, actions):
        self._actions = list(actions)
        self.sent = []

    async def recv(self):
        if not self._actions:
            await asyncio.sleep(0.05)
            raise asyncio.CancelledError()
        act = self._actions.pop(0)
        if isinstance(act, BaseException):
            raise act
        if callable(act):
            return act()
        return act

    async def send(self, msg):
        self.sent.append(msg)


class _FakeConnectCtx:
    def __init__(self, ws_or_exc):
        self._ws_or_exc = ws_or_exc

    async def __aenter__(self):
        if isinstance(self._ws_or_exc, BaseException):
            raise self._ws_or_exc
        return self._ws_or_exc

    async def __aexit__(self, exc_type, exc, tb):
        return False


class TestP41312WebSocketReliability(unittest.TestCase):
    def _new_isolated_service(self):
        svc = TelegramService()
        svc._is_running = False
        svc._stop_event = threading.Event()
        return svc

    def test_01_idle_timeout_sends_ping_without_reconnecting(self):
        svc = self._new_isolated_service()
        events_handled = []

        def _stop_after_pong():
            svc._stop_event.set()
            return json.dumps({"event_type": "pong", "timestamp": "2026-11-30T10:00:00Z"})

        ws = _FakeWS([
            json.dumps({"event_type": "connected", "client_id": "c1"}),
            asyncio.TimeoutError(),
            asyncio.TimeoutError(),
            "not-json-frame",
            _stop_after_pong,
        ])
        connect_calls = []

        def fake_connect(url, additional_headers=None):
            connect_calls.append((url, additional_headers))
            return _FakeConnectCtx(ws)

        fake_websockets = types.SimpleNamespace(connect=fake_connect)
        with patch.dict(os.environ, {"RADAR_API_KEY": "test_api_key_123456", "RADAR_WS_URL": "ws://127.0.0.1:8000/api/v1/ws"}), \
             patch.dict(sys.modules, {"websockets": fake_websockets}), \
             patch.object(svc, "run_heartbeat_check", return_value={"api": True, "db": True}), \
             patch.object(svc, "process_retry_queue"), \
             patch.object(svc, "run_scheduled_reports_tick"), \
             patch.object(svc, "resolve_credentials", return_value={"bot_token": "123456:DUMMY_TOKEN_1234567890123", "chat_id": "987654321"}), \
             patch.object(svc, "process_ws_event", side_effect=lambda ev, *a, **kw: events_handled.append(ev) or False):
            svc.start_background_tasks("123456:DUMMY_TOKEN_1234567890123")
            svc._ws_thread.join(timeout=5.0)
            svc.stop_background_tasks(join_timeout=2.0)

        self.assertEqual(len(connect_calls), 1)
        self.assertEqual(connect_calls[0][1], {"X-Api-Key": "test_api_key_123456"})
        self.assertEqual(svc.ws_reconnect_count, 0)
        self.assertEqual(len(ws.sent), 2)
        self.assertEqual(json.loads(ws.sent[0]), {"action": "ping"})
        self.assertEqual(len(events_handled), 2)
        self.assertFalse(svc.ws_connected)

    def test_02_reconnect_exponential_backoff_and_graceful_shutdown(self):
        svc = self._new_isolated_service()
        waits = []
        attempt = {"n": 0}

        def fake_wait(timeout=None):
            if timeout == 60:
                return True
            waits.append(timeout)
            if len(waits) >= 3:
                svc._stop_event.set()
                return True
            return False

        def fake_connect(url, additional_headers=None):
            attempt["n"] += 1
            if attempt["n"] <= 2:
                return _FakeConnectCtx(ConnectionError("temporary disconnect"))
            return _FakeConnectCtx(PermissionError("403 unauthorized"))

        fake_websockets = types.SimpleNamespace(connect=fake_connect)
        with patch.dict(os.environ, {"RADAR_API_KEY": "test_api_key_123456"}), \
             patch.dict(sys.modules, {"websockets": fake_websockets}), \
             patch.object(svc, "run_heartbeat_check", return_value={"api": True, "db": True}), \
             patch.object(svc, "process_retry_queue"), \
             patch.object(svc, "run_scheduled_reports_tick"), \
             patch.object(svc, "resolve_credentials", return_value={"bot_token": "123456:DUMMY_TOKEN_1234567890123", "chat_id": "987654321"}), \
             patch.object(svc._stop_event, "wait", side_effect=fake_wait):
            # Run only _ws_loop via start_background_tasks
            with patch("threading.Thread") as mock_thread:
                # Start only real _ws_loop by letting Thread run normally
                pass
            svc.start_background_tasks("123456:DUMMY_TOKEN_1234567890123")
            svc._ws_thread.join(timeout=5.0)
            svc.stop_background_tasks(join_timeout=2.0)

        # Backoff sequence for 3 consecutive failures: 1, 2, 4
        ws_waits = [w for w in waits if w in (1, 2, 4)]
        self.assertEqual(ws_waits[:3], [1, 2, 4])
        self.assertGreaterEqual(svc.ws_reconnect_count, 3)
        self.assertFalse(svc.ws_connected)

    def test_03_no_duplicate_listener_and_event_filtering_dedup_outbound(self):
        svc = self._new_isolated_service()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "ws_test.db"
            conn = TelegramService.connect_db(db_path)
            conn.execute("CREATE TABLE IF NOT EXISTS telegram_ws_dedup (event_key TEXT PRIMARY KEY, seen_at REAL NOT NULL)")
            conn.commit()
            conn.close()

            # Reject unknown event
            self.assertFalse(
                svc.process_ws_event(
                    {"event_type": "pong", "symbol": "RELIANCE"},
                    "123456:DUMMY_TOKEN_1234567890123",
                    "987654321",
                    db_path=db_path,
                )
            )

            # Outbound disabled blocks valid event
            with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
                 patch("urllib.request.urlopen") as mock_urlopen:
                self.assertFalse(
                    svc.process_ws_event(
                        {"event_type": "trade_alert", "symbol": "RELIANCE", "signal": "BUY", "event_id": "ev1"},
                        "123456:DUMMY_TOKEN_1234567890123",
                        "987654321",
                        db_path=db_path,
                    )
                )
                mock_urlopen.assert_not_called()

            # Outbound enabled sends once, then deduplicates second identical event
            resp_ctx = MagicMock()
            resp_ctx.__enter__.return_value.status = 200
            with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
                 patch("urllib.request.urlopen", return_value=resp_ctx) as mock_urlopen:
                ev = {"event_type": "trade_alert", "symbol": "RELIANCE", "signal": "BUY", "event_id": "ev_dup_1"}
                self.assertTrue(svc.process_ws_event(ev, "123456:DUMMY_TOKEN_1234567890123", "987654321", db_path=db_path))
                self.assertFalse(svc.process_ws_event(ev, "123456:DUMMY_TOKEN_1234567890123", "987654321", db_path=db_path))
                mock_urlopen.assert_called_once()

        # Idempotent start_background_tasks (no duplicate listener)
        svc._is_running = True
        t_before = svc._ws_thread
        svc.start_background_tasks("123456:DUMMY_TOKEN_1234567890123")
        self.assertIs(svc._ws_thread, t_before)


if __name__ == "__main__":
    unittest.main()
