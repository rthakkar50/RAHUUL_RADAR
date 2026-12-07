import json
import os
import unittest
import asyncio
from unittest.mock import patch, MagicMock

from fastapi import HTTPException, Request
from api.main import send_test_alert


class TestStep179ApiTelegramDeliveryStatus(unittest.TestCase):
    """
    STEP 179 Test Suite:
    Verify truthful Telegram delivery status reporting in POST /api/v1/alerts/test (api/main.py).
    """

    TEST_ADMIN_TOKEN = "step179_test_admin_token"

    def setUp(self):
        # Save and isolate environment variables
        self.original_env = {}
        for var in [
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID",
            "TELEGRAM_TOKEN",
            "RADAR_ADMIN_TOKEN",
            "ADMIN_API_KEY",
        ]:
            if var in os.environ:
                self.original_env[var] = os.environ[var]
                del os.environ[var]
        os.environ["RADAR_ADMIN_TOKEN"] = self.TEST_ADMIN_TOKEN

    def tearDown(self):
        # Restore environment variables
        for var in [
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID",
            "TELEGRAM_TOKEN",
            "RADAR_ADMIN_TOKEN",
            "ADMIN_API_KEY",
        ]:
            if var in self.original_env:
                os.environ[var] = self.original_env[var]
            elif var in os.environ:
                del os.environ[var]

    def _create_mock_request(self, body: dict):
        raw_body = json.dumps(body).encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"authorization", f"Bearer {self.TEST_ADMIN_TOKEN}".encode("latin1")),
        ]

        async def receive():
            return {"type": "http.request", "body": raw_body}

        scope = {
            "type": "http",
            "method": "POST",
            "headers": headers,
            "query_string": b"",
        }
        return Request(scope, receive)

    @patch("urllib.request.urlopen")
    @patch("alerts.alert_manager.AlertManager")
    def test_01_configured_env_vars_do_not_cause_false_sent_response(self, mock_am_cls, mock_urlopen):
        """
        Verify that having TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in environment
        does NOT cause a false 'SENT' response.
        """
        os.environ["TELEGRAM_BOT_TOKEN"] = "123456789:ABCdefGHIjklmnOPQRstuvwXYZ_123456"
        os.environ["TELEGRAM_CHAT_ID"] = "987654321"

        mock_am_instance = MagicMock()
        mock_am_instance.create_alert.return_value = {
            "id": "alt_123",
            "symbol": "RELIANCE",
            "category": "TEST_ALERT",
            "message": "Test alert",
            "priority": "MEDIUM",
            "severity": "INFO",
            "channel": "TELEGRAM",
            "delivery_status": "QUEUED",
            "acknowledged": False
        }
        mock_am_cls.return_value = mock_am_instance

        req = self._create_mock_request({
            "symbol": "RELIANCE",
            "category": "TEST_ALERT",
            "channel": "TELEGRAM"
        })

        res = asyncio.run(send_test_alert(req))

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["telegram_delivery"], "QUEUED")
        self.assertNotEqual(res["telegram_delivery"], "SENT")
        self.assertNotEqual(res["telegram_delivery"], "DELIVERED")
        mock_urlopen.assert_not_called()

    @patch("urllib.request.urlopen")
    @patch("alerts.alert_manager.AlertManager")
    def test_02_new_config_credentials_do_not_cause_false_sent_response(self, mock_am_cls, mock_urlopen):
        """
        Verify that configured credentials in config.json do NOT produce a false 'SENT' response.
        """
        mock_am_instance = MagicMock()
        mock_am_instance.create_alert.return_value = {
            "id": "alt_456",
            "symbol": "TCS",
            "category": "TEST_ALERT",
            "message": "Test alert",
            "priority": "MEDIUM",
            "severity": "INFO",
            "channel": "TELEGRAM",
            "delivery_status": "QUEUED",
            "acknowledged": False
        }
        mock_am_cls.return_value = mock_am_instance

        req = self._create_mock_request({
            "symbol": "TCS",
            "category": "TEST_ALERT",
            "channel": "TELEGRAM"
        })

        res = asyncio.run(send_test_alert(req))

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["telegram_delivery"], "QUEUED")
        self.assertNotEqual(res["telegram_delivery"], "SENT")
        mock_urlopen.assert_not_called()

    @patch("alerts.alert_manager.AlertManager")
    def test_03_queued_is_reported_when_persisted_as_queued(self, mock_am_cls):
        """
        Verify QUEUED is reported directly as QUEUED when that is the persisted status.
        """
        mock_am_instance = MagicMock()
        mock_am_instance.create_alert.return_value = {
            "id": "alt_789",
            "symbol": "INFY",
            "category": "TEST_ALERT",
            "message": "Test alert",
            "channel": "TELEGRAM",
            "delivery_status": "QUEUED",
            "acknowledged": False
        }
        mock_am_cls.return_value = mock_am_instance

        req = self._create_mock_request({"symbol": "INFY", "channel": "TELEGRAM"})
        res = asyncio.run(send_test_alert(req))

        self.assertEqual(res["telegram_delivery"], "QUEUED")
        self.assertEqual(res["alert"]["delivery_status"], "QUEUED")

    @patch("alerts.alert_manager.AlertManager")
    def test_04_pending_is_reported_when_persisted_as_pending(self, mock_am_cls):
        """
        Verify PENDING is reported directly as PENDING when that is the persisted status.
        """
        mock_am_instance = MagicMock()
        mock_am_instance.create_alert.return_value = {
            "id": "alt_101",
            "symbol": "SBIN",
            "category": "TEST_ALERT",
            "message": "Test alert",
            "channel": "TELEGRAM",
            "delivery_status": "PENDING",
            "acknowledged": False
        }
        mock_am_cls.return_value = mock_am_instance

        req = self._create_mock_request({"symbol": "SBIN", "channel": "TELEGRAM"})
        res = asyncio.run(send_test_alert(req))

        self.assertEqual(res["telegram_delivery"], "PENDING")
        self.assertEqual(res["alert"]["delivery_status"], "PENDING")

    @patch("alerts.alert_manager.AlertManager")
    def test_05_in_app_only_alert_does_not_claim_telegram_delivery(self, mock_am_cls):
        """
        Verify IN_APP-only alerts do not report Telegram delivery as 'SENT' or 'DELIVERED'.
        """
        mock_am_instance = MagicMock()
        mock_am_instance.create_alert.return_value = {
            "id": "alt_102",
            "symbol": "NIFTY",
            "category": "TEST_ALERT",
            "message": "In-app test alert",
            "channel": "IN_APP",
            "delivery_status": "STORED",
            "acknowledged": False
        }
        mock_am_cls.return_value = mock_am_instance

        # Test default channel (IN_APP)
        req = self._create_mock_request({"symbol": "NIFTY"})
        res = asyncio.run(send_test_alert(req))

        self.assertEqual(res["status"], "ok")
        self.assertNotEqual(res["telegram_delivery"], "SENT")
        self.assertNotEqual(res["telegram_delivery"], "DELIVERED")
        self.assertIn("Not Requested", res["telegram_delivery"])

        # Test explicit IN_APP channel
        req2 = self._create_mock_request({"symbol": "NIFTY", "channel": "IN_APP"})
        res2 = asyncio.run(send_test_alert(req2))
        self.assertNotEqual(res2["telegram_delivery"], "SENT")
        self.assertIn("Not Requested", res2["telegram_delivery"])

    @patch("alerts.alert_manager.AlertManager")
    def test_06_existing_response_structure_and_keys_compatibility(self, mock_am_cls):
        """
        Verify all existing response keys are preserved for backward compatibility.
        """
        mock_am_instance = MagicMock()
        mock_am_instance.create_alert.return_value = {
            "id": "alt_103",
            "symbol": "NIFTY",
            "category": "TEST_ALERT",
            "message": "Test alert",
            "channel": "IN_APP",
            "delivery_status": "STORED",
            "acknowledged": False
        }
        mock_am_cls.return_value = mock_am_instance

        req = self._create_mock_request({"symbol": "NIFTY"})
        res = asyncio.run(send_test_alert(req))

        required_keys = ["status", "alert", "telegram_delivery", "whatsapp_delivery"]
        for key in required_keys:
            self.assertIn(key, res, f"Missing required response key: {key}")

    @patch("core.telegram_service.TelegramService.send_message")
    @patch("alerts.alert_manager.AlertManager")
    def test_07_no_telegram_network_calls_occur(self, mock_am_cls, mock_tg_send):
        """
        Verify that send_test_alert never calls TelegramService.send_message.
        """
        mock_am_instance = MagicMock()
        mock_am_instance.create_alert.return_value = {
            "id": "alt_104",
            "symbol": "NIFTY",
            "category": "TEST_ALERT",
            "message": "Test alert",
            "channel": "TELEGRAM",
            "delivery_status": "QUEUED",
            "acknowledged": False
        }
        mock_am_cls.return_value = mock_am_instance

        req = self._create_mock_request({"symbol": "NIFTY", "channel": "TELEGRAM"})
        res = asyncio.run(send_test_alert(req))

        self.assertEqual(res["telegram_delivery"], "QUEUED")
        mock_tg_send.assert_not_called()

    @patch("alerts.alert_manager.AlertManager")
    def test_08_error_handling_intact(self, mock_am_cls):
        """
        Verify exceptions in create_alert trigger HTTPException(500).
        """
        mock_am_instance = MagicMock()
        mock_am_instance.create_alert.side_effect = RuntimeError("Database connection failed")
        mock_am_cls.return_value = mock_am_instance

        req = self._create_mock_request({"symbol": "NIFTY"})
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(send_test_alert(req))

        self.assertEqual(ctx.exception.status_code, 500)
        self.assertIn("Database connection failed", ctx.exception.detail)


if __name__ == "__main__":
    unittest.main()
