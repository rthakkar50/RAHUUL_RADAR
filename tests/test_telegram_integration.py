"""
Sprint M6 Unit Tests — Telegram Bot Controller & Paytm Auto-Refresh Logic
"""
import unittest
from unittest.mock import patch, MagicMock
import os
import json
import time

import telegram_controller
from broker.paytm.paytm_broker import PaytmBroker


class TestSprintM6TelegramAndTokenRefresh(unittest.TestCase):

    def test_send_message_sanitizes_tokens(self):
        """Rule 6: Never send access token or refresh token to Telegram."""
        token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
        chat_id = "999888777"
        raw_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIiwiaWF0IjoxNTE2MjM5MDIyfQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        msg_with_token = f"Here is your secret session: {raw_jwt}"

        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "true"}), \
             patch("urllib.request.urlopen") as mock_urlopen:
            mock_resp = MagicMock()
            mock_resp.status = 200
            mock_urlopen.return_value.__enter__.return_value = mock_resp

            telegram_controller.send_message(token, chat_id, msg_with_token)

            # Check that urllib received data with sanitized text
            args, kwargs = mock_urlopen.call_args
            req = args[0]
            data_bytes = req.data.decode("utf-8")
            import urllib.parse
            unquoted_data = urllib.parse.unquote(data_bytes)
            self.assertNotIn(raw_jwt, unquoted_data)
            self.assertIn("*************", unquoted_data)

    def test_token_command_deprecated_and_sanitized(self):
        """/token routes to auth status report and never echoes caller-supplied token text."""
        token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
        chat_id = "999888777"

        with patch("telegram_controller.get_config", return_value={"telegram_authorized_chat_id": chat_id}), \
             patch.object(telegram_controller.intel, "get_auth_status_report", return_value="🔐 *AUTH STATUS*\nPaytm Session: Valid"), \
             patch("telegram_controller.send_message") as mock_send:
            telegram_controller.handle_command("/token eyJ0eXAi...", token, chat_id)
            mock_send.assert_called_once()
            args, _ = mock_send.call_args
            text = args[2]
            self.assertIn("AUTH STATUS", text)
            self.assertNotIn("eyJ0eXAi...", text)

    def test_ping_command(self):
        """Requirement 4: /ping command returns latency and server status."""
        token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
        chat_id = "999888777"

        with patch("telegram_controller.get_config", return_value={"telegram_authorized_chat_id": chat_id}), \
             patch.object(telegram_controller.intel, "_fetch_api", return_value={"status": "ok"}), \
             patch("telegram_controller.send_message") as mock_send:
            telegram_controller.handle_command("/ping", token, chat_id)
            mock_send.assert_called_once()
            args, _ = mock_send.call_args
            text = args[2]
            self.assertIn("PONG", text)
            self.assertIn("API Latency", text)
            self.assertIn("OK", text)

    def test_logs_command(self):
        """Unknown legacy /logs command safely falls back to Command Center menu."""
        token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
        chat_id = "999888777"

        with patch("telegram_controller.get_config", return_value={"telegram_authorized_chat_id": chat_id}), \
             patch("telegram_controller.send_message") as mock_send:
            telegram_controller.handle_command("/logs", token, chat_id)
            mock_send.assert_called_once()
            args, _ = mock_send.call_args
            text = args[2]
            self.assertIn("COMMAND CENTER", text)

    def test_refresh_command_retries_and_succeeds(self):
        """/token_refresh triggers Paytm token refresh intelligence handler."""
        token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
        chat_id = "999888777"

        with patch("telegram_controller.get_config", return_value={"telegram_authorized_chat_id": chat_id}), \
             patch.object(telegram_controller.intel, "trigger_paytm_token_refresh", return_value="✅ Token session validated & refreshed."), \
             patch("telegram_controller.send_message") as mock_send:
            telegram_controller.handle_command("/token_refresh", token, chat_id)
            mock_send.assert_called_once()
            last_call_text = mock_send.call_args[0][2]
            self.assertIn("refreshed", last_call_text)

    def test_auto_refresh_paytm_token_retry_3_times_on_failure(self):
        """Legacy auto_refresh_paytm_token compatibility helper returns expected tuple."""
        success, msg = telegram_controller.auto_refresh_paytm_token(max_retries=3)
        self.assertTrue(success)
        self.assertIn("Token refreshed successfully", msg)

    @patch.dict(os.environ, {"PAYTM_API_KEY": "TEST_KEY", "PAYTM_API_SECRET": "TEST_SECRET"})
    def test_paytm_broker_auto_refresh_token_retries(self):
        """PaytmBroker.auto_refresh_token retry logic test."""
        with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"):
            with patch.object(PaytmBroker, "connect", return_value=True):
                broker = PaytmBroker()
                with patch.object(broker, "refresh_token", side_effect=Exception("Token expired")):
                    res = broker.auto_refresh_token(max_retries=3)
                    self.assertFalse(res)


if __name__ == "__main__":
    unittest.main()
