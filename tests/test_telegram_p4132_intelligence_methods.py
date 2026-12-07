import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BASE_DIR = Path(__file__).parent.parent.absolute()
sys.path.insert(0, str(BASE_DIR))

from core.telegram_intelligence import TelegramIntelligence
from core.telegram_service import TelegramService
import telegram_controller as tc


class TestP4132TelegramIntelligenceMethods(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_p4132.db"
        self.rl_path = Path(self.tmpdir.name) / "test_rl.json"
        self.intel = TelegramIntelligence(rate_limit_file=self.rl_path, db_path=self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    # --- Market News Tests ---

    def test_01_market_news_valid_data(self):
        payload = {
            "status": "ok",
            "provider": "RAHUUL_RADAR",
            "timestamp": "2026-11-30T16:00:00+05:30",
            "news": [
                {
                    "title": "AI Scanner Signals Breakout in RELIANCE",
                    "source": "RAHUUL_RADAR Market Engine",
                    "timeAgo": "Just now",
                    "sentiment": "VERY BULLISH",
                    "affectedSymbol": "RELIANCE.NS",
                    "summary": "Confirmed breakout above resistance.",
                }
            ],
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_market_news()
        self.assertIn("MARKET NEWS", out)
        self.assertIn("RAHUUL\\_RADAR", out)
        self.assertIn("2026-11-30T16:00:00+05:30", out)
        self.assertIn("AI Scanner Signals Breakout in RELIANCE", out)
        self.assertIn("VERY BULLISH", out)
        self.assertIn("Confirmed breakout above resistance.", out)

    def test_02_market_news_empty_response(self):
        with patch.object(self.intel, "_fetch_api", return_value={"status": "ok", "news": []}):
            out = self.intel.get_market_news()
        self.assertIn("No market news events available", out)
        self.assertNotIn("RELIANCE", out)

    def test_03_market_news_provider_unavailable(self):
        for empty in ({}, None):
            with patch.object(self.intel, "_fetch_api", return_value=empty):
                out = self.intel.get_market_news()
            self.assertIn("Market news unavailable", out)

    def test_04_market_news_provider_timeout(self):
        with patch.object(self.intel, "_fetch_api", side_effect=TimeoutError("timed out")):
            out = self.intel.get_market_news()
        self.assertIn("Market news unavailable", out)

    def test_05_market_news_malformed_payload(self):
        for bad in ("not-a-dict", {"news": "not-a-list"}, {"news": [123, {"no_title_or_summary": True}]}):
            with patch.object(self.intel, "_fetch_api", return_value=bad):
                out = self.intel.get_market_news()
            low = out.lower()
            self.assertTrue("unavailable" in low or "no valid" in low or "no market news" in low)

    def test_06_market_news_missing_timestamp(self):
        payload = {"news": [{"title": "Headline Without TS", "summary": "Short summary"}]}
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_market_news()
        self.assertIn("Headline Without TS", out)
        self.assertNotIn("Timestamp", out)

    def test_07_market_news_stale_flag(self):
        payload = {
            "stale": True,
            "news": [{"title": "Old Headline", "summary": "Stale summary"}],
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_market_news()
        self.assertIn("Stale", out)

    def test_08_market_news_markdown_escaping(self):
        payload = {
            "provider": "TEST_SRC*1`",
            "news": [{"title": "SYM_A*B`C", "summary": "Check _under_ and *star* and `tick`"}],
        }
        with patch.object(self.intel, "_fetch_api", return_value=payload):
            out = self.intel.get_market_news()
        self.assertIn("TEST\\_SRC\\*1\\`", out)
        self.assertIn("SYM\\_A\\*B\\`C", out)
        self.assertIn("\\_under\\_", out)

    def test_09_market_news_length_limit(self):
        items = [{"title": f"Item {i} " + ("X" * 800), "summary": "S" * 800} for i in range(10)]
        with patch.object(self.intel, "_fetch_api", return_value={"news": items}):
            out = self.intel.get_market_news()
        self.assertLessEqual(len(out), 3500)

    # --- Notification Settings Tests ---

    def test_10_notif_settings_all_enabled(self):
        svc = self.intel.service
        with patch.object(svc, "is_outbound_enabled", return_value=True), \
             patch.object(svc, "is_scheduled_reports_enabled", return_value=True), \
             patch.object(svc, "get_resolved_credentials", return_value={"bot_token": "123456:SECRET_TOK_ABCDEFGH1234", "chat_id": "987654321"}), \
             patch.object(svc, "ws_connected", True), \
             patch.object(svc, "notification_settings", {"scanner_alerts": True, "risk_alerts": True}):
            out = self.intel.get_notification_settings_report()
        self.assertIn("Outbound Gate*: `ENABLED`", out)
        self.assertIn("Scheduled Reports*: `ENABLED`", out)
        self.assertIn("WebSocket Listener*: `CONNECTED`", out)
        self.assertIn("scanner\\_alerts*: `ENABLED`", out)

    def test_11_notif_settings_all_disabled(self):
        svc = self.intel.service
        with patch.object(svc, "is_outbound_enabled", return_value=False), \
             patch.object(svc, "is_scheduled_reports_enabled", return_value=False), \
             patch.object(svc, "get_resolved_credentials", return_value={"bot_token": None, "chat_id": None}), \
             patch.object(svc, "ws_connected", False), \
             patch.object(svc, "notification_settings", {"scanner_alerts": False}):
            out = self.intel.get_notification_settings_report()
        self.assertIn("Outbound Gate*: `DISABLED`", out)
        self.assertIn("Scheduled Reports*: `DISABLED`", out)
        self.assertIn("WebSocket Listener*: `DISCONNECTED`", out)
        self.assertIn("Bot Token*: `Missing`", out)
        self.assertIn("Authorized Recipient*: `Missing`", out)

    def test_12_notif_settings_mixed_ws_only_mode(self):
        svc = self.intel.service
        with patch.object(svc, "is_outbound_enabled", return_value=True), \
             patch.object(svc, "is_scheduled_reports_enabled", return_value=False), \
             patch.object(svc, "get_resolved_credentials", return_value={"bot_token": "123456:TOK_XYZ123456789012345", "chat_id": "999888777"}), \
             patch.object(svc, "ws_connected", True):
            out = self.intel.get_notification_settings_report()
        self.assertIn("Outbound Gate*: `ENABLED`", out)
        self.assertIn("Scheduled Reports*: `DISABLED`", out)
        self.assertIn("risk\\_alert, scanner\\_signal, trade\\_alert", out)
        self.assertIn("10/day | 3/min | 900s cooldown", out)

    def test_13_notif_settings_missing_and_invalid_config(self):
        svc = self.intel.service
        with patch.object(svc, "is_outbound_enabled", side_effect=RuntimeError("bad")), \
             patch.object(svc, "is_scheduled_reports_enabled", side_effect=RuntimeError("bad")), \
             patch.object(svc, "get_resolved_credentials", side_effect=RuntimeError("bad")), \
             patch.object(svc, "ws_connected", None), \
             patch.object(svc, "notification_settings", "invalid"):
            out = self.intel.get_notification_settings_report()
        self.assertIn("Outbound Gate*: `Unavailable`", out)
        self.assertIn("Scheduled Reports*: `Unavailable`", out)
        self.assertIn("WebSocket Listener*: `Unavailable`", out)
        self.assertIn("Category Preferences*: `Unavailable`", out)

    def test_14_notif_settings_secret_redaction_and_readonly(self):
        svc = self.intel.service
        dummy_tok = "1122334455:AAZZ_SECRET_DUMMY_TOKEN_999"
        dummy_cid = "987654321"
        before_prefs = copy.deepcopy(svc.notification_settings)
        with patch.object(svc, "get_resolved_credentials", return_value={"bot_token": dummy_tok, "chat_id": dummy_cid}):
            out = self.intel.get_notification_settings_report()
        self.assertNotIn(dummy_tok, out)
        self.assertNotIn("AAZZ_SECRET_DUMMY_TOKEN_999", out)
        self.assertNotIn(dummy_cid, out)
        self.assertEqual(svc.notification_settings, before_prefs)

    # --- Integration Tests (Controller) ---

    def test_15_controller_news_and_notifications_authorized(self):
        with patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc, "send_message", return_value=True) as mock_send, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "get_market_news", return_value="NEWS_OK") as mock_news, \
             patch.object(tc.intel, "get_notification_settings_report", return_value="NOTIF_OK") as mock_notif:
            tc.handle_text_command("/news", "123456:DUMMY_TOKEN_1234567890123", "987654321")
            mock_news.assert_called_once()
            mock_send.assert_called_with("123456:DUMMY_TOKEN_1234567890123", "987654321", "NEWS_OK")

            tc.handle_text_command("/notifications", "123456:DUMMY_TOKEN_1234567890123", "987654321")
            mock_notif.assert_called_once()
            mock_send.assert_called_with("123456:DUMMY_TOKEN_1234567890123", "987654321", "NOTIF_OK")

    def test_16_controller_menu_notifications_callback(self):
        with patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc, "answer_callback"), \
             patch.object(tc, "edit_message", return_value=True) as mock_edit, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "get_notification_settings_report", return_value="NOTIF_CB_OK") as mock_notif:
            tc.handle_callback("menu_notifications", "cb1", 987654321, 42, "123456:DUMMY_TOKEN_1234567890123")
            mock_notif.assert_called_once()
            self.assertTrue(mock_edit.called)
            self.assertIn("NOTIF_CB_OK", mock_edit.call_args[0][3])

    def test_17_unauthorized_command_and_callback_rejected(self):
        with patch.object(tc, "is_authorized", return_value=False), \
             patch.object(tc, "send_message") as mock_send, \
             patch.object(tc, "edit_message") as mock_edit, \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "get_market_news") as mock_news, \
             patch.object(tc.intel, "get_notification_settings_report") as mock_notif:
            tc.handle_text_command("/news", "tok", "111")
            tc.handle_text_command("/notifications", "tok", "111")
            tc.handle_callback("menu_notifications", "cb1", 111, 10, "tok")
            mock_news.assert_not_called()
            mock_notif.assert_not_called()
            mock_edit.assert_not_called()
            mock_send.assert_not_called()

    def test_18_outbound_disabled_suppresses_delivery(self):
        with patch.dict(os.environ, {"TELEGRAM_OUTBOUND_ENABLED": "false"}), \
             patch("urllib.request.urlopen") as mock_urlopen, \
             patch.object(tc, "is_authorized", return_value=True), \
             patch.object(tc.service, "audit_command"), \
             patch.object(tc.intel, "_fetch_api", return_value={"news": []}):
            tc.handle_text_command("/news", "123456:DUMMY_TOKEN_1234567890123", "987654321")
            tc.handle_callback("menu_notifications", "cb1", 987654321, 42, "123456:DUMMY_TOKEN_1234567890123")
            mock_urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
