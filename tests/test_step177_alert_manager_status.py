import os
import unittest
import tempfile
import sqlite3
import shutil
from pathlib import Path
from unittest.mock import patch

from alerts.alert_manager import AlertManager
from core.telegram_service import TelegramService

VALID_BOT_TOKEN = "123456789:ABCdefGHIjklmnOPQRstuvwXYZ_123456"
VALID_CHAT_ID = "987654321"
VALID_GROUP_CHAT_ID = "-1001234567890"


class TestStep177AlertManagerStatus(unittest.TestCase):
    """
    STEP 177 Regression Test Suite
    Tests Central Telegram Credential Resolution and Truthful Delivery Status
    in alerts/alert_manager.py.
    """

    def setUp(self):
        # Create an isolated temporary directory for test databases
        self.test_dir = tempfile.mkdtemp(prefix="test_step177_")
        self.db_path = os.path.join(self.test_dir, "test_alerts.db")
        
        # Save and scrub relevant environment variables
        self.original_env = {}
        for var in [
            "TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN",
            "TELEGRAM_CHAT_ID", "AUTHORIZED_CHAT_ID"
        ]:
            if var in os.environ:
                self.original_env[var] = os.environ[var]
                del os.environ[var]

    def tearDown(self):
        # Restore environment variables
        for var in [
            "TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN",
            "TELEGRAM_CHAT_ID", "AUTHORIZED_CHAT_ID"
        ]:
            if var in self.original_env:
                os.environ[var] = self.original_env[var]
            elif var in os.environ:
                del os.environ[var]
                
        # Clean up temporary database directory
        if os.path.exists(self.test_dir):
            shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_01_primary_config_keys_detection(self):
        """Verify AlertManager detects credentials via primary config keys."""
        config = {
            "telegram_bot_token": VALID_BOT_TOKEN,
            "telegram_authorized_chat_id": VALID_CHAT_ID
        }
        am = AlertManager(db_path=self.db_path, config=config)
        self.assertTrue(am.has_telegram_configured())
        creds = am.get_telegram_credentials()
        self.assertEqual(creds["bot_token"], VALID_BOT_TOKEN)
        self.assertEqual(creds["chat_id"], VALID_CHAT_ID)

    def test_02_legacy_config_keys_detection(self):
        """Verify AlertManager detects credentials via legacy config keys."""
        config = {
            "telegram_token": VALID_BOT_TOKEN,
            "telegram_chat_id": VALID_GROUP_CHAT_ID
        }
        am = AlertManager(db_path=self.db_path, config=config)
        self.assertTrue(am.has_telegram_configured())
        creds = am.get_telegram_credentials()
        self.assertEqual(creds["bot_token"], VALID_BOT_TOKEN)
        self.assertEqual(creds["chat_id"], VALID_GROUP_CHAT_ID)

    def test_03_env_vars_detection(self):
        """Verify AlertManager detects credentials via environment variables."""
        os.environ["TELEGRAM_BOT_TOKEN"] = VALID_BOT_TOKEN
        os.environ["TELEGRAM_CHAT_ID"] = VALID_CHAT_ID
        
        am = AlertManager(db_path=self.db_path, config={})
        self.assertTrue(am.has_telegram_configured())
        creds = am.get_telegram_credentials()
        self.assertEqual(creds["bot_token"], VALID_BOT_TOKEN)
        self.assertEqual(creds["chat_id"], VALID_CHAT_ID)

    def test_04_legacy_env_vars_detection(self):
        """Verify AlertManager detects credentials via legacy env variable names."""
        os.environ["TELEGRAM_TOKEN"] = VALID_BOT_TOKEN
        os.environ["AUTHORIZED_CHAT_ID"] = VALID_GROUP_CHAT_ID
        
        am = AlertManager(db_path=self.db_path, config={})
        self.assertTrue(am.has_telegram_configured())
        creds = am.get_telegram_credentials()
        self.assertEqual(creds["bot_token"], VALID_BOT_TOKEN)
        self.assertEqual(creds["chat_id"], VALID_GROUP_CHAT_ID)

    def test_05_placeholder_rejection(self):
        """Verify dummy and placeholder credentials are strictly rejected."""
        placeholders = [
            {"telegram_bot_token": "YOUR_BOT_TOKEN", "telegram_authorized_chat_id": "YOUR_CHAT_ID"},
            {"telegram_bot_token": "dummy_token_value", "telegram_authorized_chat_id": "dummy_chat"},
            {"telegram_bot_token": "example_token", "telegram_authorized_chat_id": "example_chat"},
            {"telegram_bot_token": "<BOT_TOKEN>", "telegram_authorized_chat_id": "<CHAT_ID>"},
        ]
        for cfg in placeholders:
            am = AlertManager(db_path=self.db_path, config=cfg)
            self.assertFalse(am.has_telegram_configured(), f"Failed to reject placeholder: {cfg}")
            creds = am.get_telegram_credentials()
            self.assertIsNone(creds["bot_token"])
            self.assertIsNone(creds["chat_id"])

    def test_06_invalid_format_rejection(self):
        """Verify malformed tokens and chat IDs are rejected."""
        invalid_configs = [
            {"telegram_bot_token": "12345", "telegram_authorized_chat_id": "abc"},
            {"telegram_bot_token": "not_a_valid_token", "telegram_authorized_chat_id": ""},
            {"telegram_bot_token": "", "telegram_authorized_chat_id": "987654321"},
            {"telegram_bot_token": None, "telegram_authorized_chat_id": None},
        ]
        for cfg in invalid_configs:
            am = AlertManager(db_path=self.db_path, config=cfg)
            self.assertFalse(am.has_telegram_configured(), f"Should reject invalid: {cfg}")

    def test_07_truthful_delivery_status_in_app(self):
        """
        Verify IN_APP alerts are saved with status 'STORED',
        and are NEVER falsely marked 'SENT' or 'DELIVERED'.
        """
        am = AlertManager(db_path=self.db_path)
        alert = am.create_alert(
            symbol="INFY",
            category="BREAKOUT",
            message="Test IN_APP alert",
            channel="IN_APP"
        )
        self.assertEqual(alert["delivery_status"], "STORED")
        self.assertNotEqual(alert["delivery_status"], "SENT")
        self.assertNotEqual(alert["delivery_status"], "DELIVERED")

        # Verify persisted status in SQLite
        conn = sqlite3.connect(self.db_path)
        row = conn.execute("SELECT delivery_status FROM alerts WHERE id = ?", (alert["id"],)).fetchone()
        conn.close()
        self.assertEqual(row[0], "STORED")

    def test_08_truthful_delivery_status_telegram_configured(self):
        """
        Verify that having Telegram credentials configured does NOT mark the alert as 'SENT' or 'DELIVERED'.
        It must be marked 'QUEUED' because AlertManager only persists to SQLite without sending.
        """
        config = {
            "telegram_bot_token": VALID_BOT_TOKEN,
            "telegram_authorized_chat_id": VALID_CHAT_ID
        }
        am = AlertManager(db_path=self.db_path, config=config)
        self.assertTrue(am.has_telegram_configured())

        alert = am.create_alert(
            symbol="TCS",
            category="SIGNAL",
            message="Test Telegram alert with valid credentials",
            channel="TELEGRAM"
        )
        
        # Must be QUEUED, never falsely SENT or DELIVERED
        self.assertEqual(alert["delivery_status"], "QUEUED")
        self.assertNotEqual(alert["delivery_status"], "SENT")
        self.assertNotEqual(alert["delivery_status"], "DELIVERED")

        # Check DB persistence
        conn = sqlite3.connect(self.db_path)
        row = conn.execute("SELECT delivery_status FROM alerts WHERE id = ?", (alert["id"],)).fetchone()
        conn.close()
        self.assertEqual(row[0], "QUEUED")

    def test_09_truthful_delivery_status_telegram_unconfigured(self):
        """
        Verify that when Telegram is NOT configured, alerts are marked 'PENDING',
        and are NEVER marked 'SENT' or 'DELIVERED'.
        """
        am = AlertManager(db_path=self.db_path, config={})
        self.assertFalse(am.has_telegram_configured())

        alert = am.create_alert(
            symbol="RELIANCE",
            category="SIGNAL",
            message="Test Telegram alert without credentials",
            channel="TELEGRAM"
        )
        
        # Must be PENDING, never falsely SENT or DELIVERED
        self.assertEqual(alert["delivery_status"], "PENDING")
        self.assertNotEqual(alert["delivery_status"], "SENT")
        self.assertNotEqual(alert["delivery_status"], "DELIVERED")

        # Check DB persistence
        conn = sqlite3.connect(self.db_path)
        row = conn.execute("SELECT delivery_status FROM alerts WHERE id = ?", (alert["id"],)).fetchone()
        conn.close()
        self.assertEqual(row[0], "PENDING")

    def test_10_update_delivery_status(self):
        """Verify update_delivery_status correctly updates SQLite through valid transitions."""
        am = AlertManager(db_path=self.db_path)
        alert = am.create_alert(
            symbol="SBIN",
            category="BREAKOUT",
            message="Initial alert",
            channel="TELEGRAM"
        )
        self.assertEqual(alert["delivery_status"], "PENDING")

        # Step 181 strict state machine: PENDING -> QUEUED -> SENDING -> SENT
        self.assertTrue(am.update_delivery_status(alert["id"], "QUEUED"))
        self.assertTrue(am.update_delivery_status(alert["id"], "SENDING"))
        success = am.update_delivery_status(alert["id"], "SENT")
        self.assertTrue(success)

        conn = sqlite3.connect(self.db_path)
        row = conn.execute("SELECT delivery_status FROM alerts WHERE id = ?", (alert["id"],)).fetchone()
        conn.close()
        self.assertEqual(row[0], "SENT")

    def test_11_alert_lifecycle_and_backwards_compatibility(self):
        """
        Verify complete alert lifecycle (create, fetch, unread, acknowledge, clear)
        preserves exact schema contract and backwards compatibility.
        """
        am = AlertManager(db_path=self.db_path)
        
        # 1. Create alerts
        a1 = am.create_alert("HDFCBANK", "MOMENTUM", "Bullish momentum", priority="HIGH", severity="INFO", channel="IN_APP")
        a2 = am.create_alert("ICICIBANK", "BREAKDOWN", "Bearish breakdown", priority="CRITICAL", severity="WARNING", channel="IN_APP")
        
        # Verify dictionary schema contract
        expected_keys = {
            "id", "timestamp", "symbol", "category", "priority",
            "severity", "message", "delivery_status", "channel", "acknowledged"
        }
        self.assertEqual(set(a1.keys()), expected_keys)
        self.assertEqual(set(a2.keys()), expected_keys)
        self.assertFalse(a1["acknowledged"])
        self.assertFalse(a2["acknowledged"])

        # 2. Fetch unread alerts
        unread = am.get_unread_alerts()
        unread_ids = [a["id"] for a in unread]
        self.assertIn(a1["id"], unread_ids)
        self.assertIn(a2["id"], unread_ids)

        # 3. Acknowledge an alert
        ack_success = am.acknowledge_alert(a1["id"])
        self.assertTrue(ack_success)

        unread_after_ack = am.get_unread_alerts()
        unread_after_ids = [a["id"] for a in unread_after_ack]
        self.assertNotIn(a1["id"], unread_after_ids)
        self.assertIn(a2["id"], unread_after_ids)

        # 4. Clear alert history (deletes acknowledged alerts)
        cleared_count = am.clear_alert_history()
        self.assertGreaterEqual(cleared_count, 1)

        all_alerts = am.get_alerts()
        all_ids = [a["id"] for a in all_alerts]
        self.assertNotIn(a1["id"], all_ids)
        self.assertIn(a2["id"], all_ids)

    def test_12_per_call_config_override(self):
        """Verify create_alert and credential methods accept per-call config overrides."""
        am = AlertManager(db_path=self.db_path, config={})
        self.assertFalse(am.has_telegram_configured())

        call_config = {
            "telegram_bot_token": VALID_BOT_TOKEN,
            "telegram_authorized_chat_id": VALID_CHAT_ID
        }
        # Pass call-specific config
        self.assertTrue(am.has_telegram_configured(config=call_config))
        alert = am.create_alert(
            symbol="TATAMOTORS",
            category="VOLUME",
            message="Per-call config test",
            channel="TELEGRAM",
            config=call_config
        )
        self.assertEqual(alert["delivery_status"], "QUEUED")


if __name__ == "__main__":
    unittest.main()
