import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from alerts.alert_manager import AlertManager
from alerts.channels.telegram_channel import TelegramChannel
from core.telegram_service import TelegramService
from utils.telegram_bot import TelegramBot
import telegram_controller as tc


class TestP41311OutboundGuardAndUnauthorizedSilence(unittest.TestCase):
    def test_01_telegram_channel_respects_outbound_guard(self):
        TelegramChannel.clear_dedup_cache()
        ch = TelegramChannel()
        ch.bot_token = "123456:DUMMY_TOKEN_1234567890123"
        ch.chat_id = "987654321"
        ev = SimpleNamespace(
            symbol="RELIANCE.NS",
            alert_type=SimpleNamespace(value="PRICE"),
            message="Breakout",
            price=2500.0,
            timestamp=datetime(2026, 11, 30, 10, 0, 0),
        )

        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
             patch("requests.post") as mock_post:
            ch.send(ev)
            mock_post.assert_not_called()

        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
             patch("requests.post", return_value=SimpleNamespace(status_code=200)) as mock_post:
            ch.send(ev)
            mock_post.assert_called_once()

    def test_02_telegram_bot_respects_outbound_guard(self):
        TelegramBot.clear_dedup_cache()
        bot = TelegramBot()
        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
             patch("urllib.request.urlopen") as mock_urlopen:
            res = bot._send("123456:DUMMY_TOKEN_1234567890123", "987654321", "hello", dedupe_key="k1")
            self.assertFalse(res)
            mock_urlopen.assert_not_called()

        resp_ctx = MagicMock()
        resp_ctx.__enter__.return_value = SimpleNamespace(status=200)
        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
             patch("urllib.request.urlopen", return_value=resp_ctx) as mock_urlopen:
            res = bot._send("123456:DUMMY_TOKEN_1234567890123", "987654321", "hello", dedupe_key="k2")
            self.assertTrue(res)
            mock_urlopen.assert_called_once()

    def test_03_alert_manager_http_respects_outbound_guard(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            am = AlertManager(db_path=str(Path(tmpdir) / "am.db"))
            with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
                 patch("urllib.request.urlopen") as mock_urlopen:
                ok, msg_id, err = am._send_telegram_http("123456:DUMMY_TOKEN_1234567890123", "987654321", "test")
                self.assertFalse(ok)
                self.assertIsNone(msg_id)
                self.assertIn("suppressed", err.lower())
                mock_urlopen.assert_not_called()

    def test_04_service_direct_http_and_retry_queue_suppressed(self):
        svc = TelegramService.get_instance()
        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
             patch("urllib.request.urlopen") as mock_urlopen:
            self.assertFalse(svc.send_message("123456:DUMMY_TOKEN_1234567890123", "987654321", "msg"))
            self.assertFalse(tc.edit_message("123456:DUMMY_TOKEN_1234567890123", "987654321", 1, "msg"))
            self.assertFalse(tc.answer_callback("123456:DUMMY_TOKEN_1234567890123", "cb1"))
            self.assertFalse(tc.register_bot_commands("123456:DUMMY_TOKEN_1234567890123"))
            svc.process_retry_queue("123456:DUMMY_TOKEN_1234567890123")
            mock_urlopen.assert_not_called()

    def test_05_unauthorized_text_and_callback_silent_even_when_outbound_enabled(self):
        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true", "TELEGRAM_SCHEDULED_REPORTS_ENABLED": "false"}), \
             patch("urllib.request.urlopen") as mock_urlopen, \
             patch.object(tc, "is_authorized", return_value=False), \
             patch.object(tc.service, "audit_command") as mock_audit, \
             patch.object(tc.intel, "get_system_health") as mock_health:
            tc.handle_text_command("/health", "123456:DUMMY_TOKEN_1234567890123", "999999999")
            tc.handle_callback("menu_health", "cb1", 999999999, 42, "123456:DUMMY_TOKEN_1234567890123")
            mock_urlopen.assert_not_called()
            mock_health.assert_not_called()
            self.assertEqual(mock_audit.call_count, 2)
            self.assertFalse(tc.service.is_scheduled_reports_enabled())

    def test_06_authorized_owner_command_succeeds_when_outbound_enabled(self):
        resp_ctx = MagicMock()
        resp_ctx.__enter__.return_value = SimpleNamespace(status=200)
        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true", "TELEGRAM_SCHEDULED_REPORTS_ENABLED": "false"}), \
             patch("urllib.request.urlopen", return_value=resp_ctx) as mock_urlopen, \
             patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "get_ping_report", return_value="PONG_OK"):
            tc.handle_text_command("/ping", "123456:DUMMY_TOKEN_1234567890123", "987654321")
            mock_urlopen.assert_called_once()
            self.assertFalse(tc.service.is_scheduled_reports_enabled())


if __name__ == "__main__":
    unittest.main()
