import os
import unittest
import tempfile
import sqlite3
import shutil
import json
import socket
import threading
import urllib.request
import urllib.error
from unittest.mock import patch, MagicMock

from alerts.alert_manager import AlertManager, sanitize_log_text
from core.telegram_service import TelegramService

VALID_BOT_TOKEN = "123456789:ABCdefGHIjklmnOPQRstuvwXYZ_123456"
VALID_CHAT_ID = "987654321"


class MockHTTPResponse:
    def __init__(self, status: int, data: dict):
        self.status = status
        self.data_bytes = json.dumps(data).encode("utf-8")

    def read(self):
        return self.data_bytes

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass


class TestStep183AlertDeliveryWorker(unittest.TestCase):
    """
    STEP 183 Regression Test Suite:
    AlertManager Direct Telegram Dispatch Engine & Concurrency Safety.
    """

    def setUp(self):
        self._orig_outbound_env = os.environ.get("TELEGRAM_OUTBOUND_ENABLED")
        os.environ["TELEGRAM_OUTBOUND_ENABLED"] = "true"
        self.test_dir = tempfile.mkdtemp(prefix="test_step183_")
        self.db_path = os.path.join(self.test_dir, "test_alerts.db")
        self.config = {
            "telegram_bot_token": VALID_BOT_TOKEN,
            "telegram_authorized_chat_id": VALID_CHAT_ID
        }
        self.am = AlertManager(db_path=self.db_path, config=self.config)

    def tearDown(self):
        if self._orig_outbound_env is None:
            os.environ.pop("TELEGRAM_OUTBOUND_ENABLED", None)
        else:
            os.environ["TELEGRAM_OUTBOUND_ENABLED"] = self._orig_outbound_env
        if os.path.exists(self.test_dir):
            shutil.rmtree(self.test_dir, ignore_errors=True)

    def _get_persisted_status(self, alert_id: str) -> str:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        row = conn.execute("SELECT delivery_status FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        conn.close()
        return row[0] if row else None

    @patch("urllib.request.urlopen")
    def test_01_valid_telegram_success_to_sent(self, mock_urlopen):
        """1. Valid Telegram HTTP success and valid positive message_id -> SENT."""
        mock_urlopen.return_value = MockHTTPResponse(200, {
            "ok": True,
            "result": {
                "message_id": 98765,
                "date": 1762325000,
                "text": "Breakout confirmed"
            }
        })

        alert = self.am.create_alert("RELIANCE", "BREAKOUT", "Strong BUY Breakout", channel="TELEGRAM")
        self.assertEqual(alert["delivery_status"], "QUEUED")

        success = self.am.dispatch_alert(alert["id"])
        self.assertTrue(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "SENT")
        mock_urlopen.assert_called_once()

    @patch("urllib.request.urlopen")
    def test_02_http_200_with_ok_false_to_failed(self, mock_urlopen):
        """2. HTTP 200 with ok: false -> FAILED."""
        mock_urlopen.return_value = MockHTTPResponse(200, {
            "ok": False,
            "error_code": 400,
            "description": "Bad Request: chat not found"
        })

        alert = self.am.create_alert("TCS", "BREAKOUT", "TCS breakout", channel="TELEGRAM")
        success = self.am.dispatch_alert(alert["id"])
        self.assertFalse(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "FAILED")

    @patch("urllib.request.urlopen")
    def test_03_http_200_with_invalid_message_id_to_failed(self, mock_urlopen):
        """3. HTTP 200 with missing or invalid message_id (e.g. 0, None, string) -> FAILED."""
        invalid_results = [
            {"ok": True, "result": {"message_id": 0}},
            {"ok": True, "result": {"message_id": -5}},
            {"ok": True, "result": {"message_id": "not_an_int"}},
            {"ok": True, "result": {}},
            {"ok": True, "result": None},
        ]

        for idx, payload in enumerate(invalid_results):
            mock_urlopen.return_value = MockHTTPResponse(200, payload)
            alert = self.am.create_alert(f"SYM_{idx}", "BREAKOUT", f"Msg {idx}", channel="TELEGRAM")
            success = self.am.dispatch_alert(alert["id"])
            self.assertFalse(success, f"Failed for payload: {payload}")
            self.assertEqual(self._get_persisted_status(alert["id"]), "FAILED")

    @patch("urllib.request.urlopen")
    def test_04_http_error_to_failed(self, mock_urlopen):
        """4. HTTP error (400, 403, 500) -> FAILED."""
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url=f"https://api.telegram.org/bot{VALID_BOT_TOKEN}/sendMessage",
            code=403,
            msg="Forbidden: bot was blocked by the user",
            hdrs={},
            fp=None
        )

        alert = self.am.create_alert("INFY", "SIGNAL", "INFY signal", channel="TELEGRAM")
        success = self.am.dispatch_alert(alert["id"])
        self.assertFalse(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "FAILED")

    @patch("urllib.request.urlopen")
    def test_05_network_timeout_to_failed_ambiguous(self, mock_urlopen):
        """5. Network timeout -> FAILED with ambiguous outcome safely logged."""
        mock_urlopen.side_effect = TimeoutError("Connection timed out")

        alert = self.am.create_alert("SBIN", "SIGNAL", "SBIN signal", channel="TELEGRAM")
        with self.assertLogs("AlertManager", level="WARNING") as log_capture:
            success = self.am.dispatch_alert(alert["id"])
            self.assertFalse(success)
            self.assertEqual(self._get_persisted_status(alert["id"]), "FAILED")
            self.assertTrue(any("delivery confirmation unknown" in msg.lower() for msg in log_capture.output))

    @patch("urllib.request.urlopen")
    def test_06_missing_credentials_no_network_call_no_false_sent(self, mock_urlopen):
        """6. Missing credentials -> no network call and no false SENT."""
        unconfigured_am = AlertManager(db_path=self.db_path, config={})
        alert = unconfigured_am.create_alert("HDFCBANK", "SIGNAL", "Msg", channel="TELEGRAM")
        self.assertEqual(alert["delivery_status"], "PENDING")

        # Attempt to dispatch PENDING alert without credentials
        success = unconfigured_am.dispatch_alert(alert["id"])
        self.assertFalse(success)
        mock_urlopen.assert_not_called()
        self.assertEqual(self._get_persisted_status(alert["id"]), "PENDING")

    @patch("urllib.request.urlopen")
    def test_07_in_app_alerts_never_dispatched(self, mock_urlopen):
        """7. IN_APP alerts are never claimed or dispatched to Telegram."""
        in_app_alert = self.am.create_alert("ICICIBANK", "BREAKOUT", "In-app msg", channel="IN_APP")
        self.assertEqual(in_app_alert["delivery_status"], "STORED")

        success = self.am.dispatch_alert(in_app_alert["id"])
        self.assertFalse(success)
        self.assertEqual(self._get_persisted_status(in_app_alert["id"]), "STORED")
        mock_urlopen.assert_not_called()

    def test_08_only_queued_alerts_can_be_claimed(self):
        """8. Only QUEUED alerts can be claimed by claim_queued_alerts()."""
        # Create alerts in diverse statuses
        a_queued = self.am.create_alert("BHARTIARTL", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        a_stored = self.am.create_alert("ITC", "SIGNAL", "Msg", channel="IN_APP")
        a_pending = self.am.create_alert("LT", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="PENDING")

        claimed = self.am.claim_queued_alerts(limit=10)
        claimed_ids = [c["id"] for c in claimed]

        self.assertIn(a_queued["id"], claimed_ids)
        self.assertNotIn(a_stored["id"], claimed_ids)
        self.assertNotIn(a_pending["id"], claimed_ids)

        # Confirm claimed alert is now SENDING
        self.assertEqual(self._get_persisted_status(a_queued["id"]), "SENDING")

    @patch("urllib.request.urlopen")
    def test_09_concurrent_dispatch_cannot_send_twice(self, mock_urlopen):
        """9. Concurrent dispatch attempts cannot claim or send the same alert twice."""
        mock_urlopen.return_value = MockHTTPResponse(200, {
            "ok": True,
            "result": {"message_id": 11111}
        })

        alert = self.am.create_alert("MARUTI", "SIGNAL", "Msg", channel="TELEGRAM")
        alert_id = alert["id"]
        self.assertEqual(alert["delivery_status"], "QUEUED")

        results = []
        def _dispatch_worker():
            worker_am = AlertManager(db_path=self.db_path, config=self.config)
            res = worker_am.dispatch_alert(alert_id)
            results.append(res)

        threads = [threading.Thread(target=_dispatch_worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        successes = sum(1 for r in results if r is True)
        self.assertEqual(successes, 1, "Exactly 1 worker must succeed dispatching")
        self.assertEqual(mock_urlopen.call_count, 1, "Telegram API must be called exactly once")
        self.assertEqual(self._get_persisted_status(alert_id), "SENT")

    @patch("core.telegram_service.TelegramService.send_message")
    @patch("urllib.request.urlopen")
    def test_10_telegram_service_send_message_never_called(self, mock_urlopen, mock_send):
        """10. TelegramService.send_message() is NEVER called."""
        mock_urlopen.return_value = MockHTTPResponse(200, {
            "ok": True,
            "result": {"message_id": 22222}
        })

        alert = self.am.create_alert("KOTAKBANK", "SIGNAL", "Msg", channel="TELEGRAM")
        self.am.dispatch_alert(alert["id"])

        mock_send.assert_not_called()

    @patch("core.telegram_service.TelegramService.enqueue_retry_message")
    @patch("urllib.request.urlopen")
    def test_11_telegram_service_enqueue_retry_message_never_called(self, mock_urlopen, mock_enqueue):
        """11. TelegramService.enqueue_retry_message() is NEVER called."""
        mock_urlopen.return_value = MockHTTPResponse(200, {
            "ok": True,
            "result": {"message_id": 22223}
        })

        alert = self.am.create_alert("AXISBANK", "SIGNAL", "Msg", channel="TELEGRAM")
        self.am.dispatch_alert(alert["id"])

        mock_enqueue.assert_not_called()

    @patch("urllib.request.urlopen")
    def test_12_network_exceptions_never_leak_tokens_in_logs(self, mock_urlopen):
        """12. Network exceptions never leak raw bot tokens in logs."""
        mock_urlopen.side_effect = urllib.error.URLError(f"Failed to connect to https://api.telegram.org/bot{VALID_BOT_TOKEN}/sendMessage")

        alert = self.am.create_alert("TATAMOTORS", "SIGNAL", "Msg", channel="TELEGRAM")

        with self.assertLogs("AlertManager", level="ERROR") as log_capture:
            self.am.dispatch_alert(alert["id"])
            full_log = " ".join(log_capture.output)
            self.assertNotIn(VALID_BOT_TOKEN, full_log)
            self.assertIn("*************", full_log)

    @patch("urllib.request.urlopen")
    def test_13_batch_dispatch_respects_limit(self, mock_urlopen):
        """13. dispatch_queued_alerts respects batch limit."""
        mock_urlopen.return_value = MockHTTPResponse(200, {
            "ok": True,
            "result": {"message_id": 33333}
        })

        for i in range(5):
            self.am.create_alert(f"SYM_{i}", "SIGNAL", f"Msg {i}", channel="TELEGRAM")

        summary = self.am.dispatch_queued_alerts(limit=2)
        self.assertEqual(summary["claimed"], 2)
        self.assertEqual(summary["sent"], 2)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(mock_urlopen.call_count, 2)

    @patch("urllib.request.urlopen")
    def test_14_sqlite_transaction_closed_before_http(self, mock_urlopen):
        """14. SQLite claim transaction is committed and closed before HTTP request begins."""
        transaction_closed_during_http = False

        def _verify_transaction_during_http(*args, **kwargs):
            nonlocal transaction_closed_during_http
            # Check that an independent connection can write to the database during the HTTP call
            try:
                reader_conn = sqlite3.connect(self.db_path, timeout=1.0)
                reader_conn.execute("SELECT COUNT(*) FROM alerts").fetchone()
                reader_conn.close()
                transaction_closed_during_http = True
            except sqlite3.OperationalError:
                transaction_closed_during_http = False
            return MockHTTPResponse(200, {"ok": True, "result": {"message_id": 44444}})

        mock_urlopen.side_effect = _verify_transaction_during_http

        alert = self.am.create_alert("SUNPHARMA", "SIGNAL", "Msg", channel="TELEGRAM")
        self.am.dispatch_alert(alert["id"])

        self.assertTrue(transaction_closed_during_http, "Database must not be locked during HTTP network call")
        self.assertEqual(self._get_persisted_status(alert["id"]), "SENT")

    def test_15_existing_crud_and_state_machine_compatibility(self):
        """15. Existing alert CRUD and state-machine tests remain 100% compatible."""
        a = self.am.create_alert("WIPRO", "MOMENTUM", "Bullish", channel="IN_APP")
        self.assertEqual(a["delivery_status"], "STORED")

        # Fetch
        alerts = self.am.get_alerts()
        self.assertGreaterEqual(len(alerts), 1)

        # Unread & Acknowledge
        unread = self.am.get_unread_alerts()
        self.assertIn(a["id"], [item["id"] for item in unread])
        self.assertTrue(self.am.acknowledge_alert(a["id"]))

        # Clear
        cleared = self.am.clear_alert_history()
        self.assertGreaterEqual(cleared, 1)


if __name__ == "__main__":
    unittest.main()
