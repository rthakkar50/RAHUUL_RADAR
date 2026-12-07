import os
import unittest
import tempfile
import sqlite3
import shutil

from alerts.alert_manager import AlertManager, VALID_DELIVERY_STATUSES, PERMITTED_TRANSITIONS


class TestStep180AlertStatusStateMachine(unittest.TestCase):
    """
    STEP 180 Test Suite:
    Alert Delivery Status State-Machine Validation in alerts/alert_manager.py.
    """

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_step180_")
        self.db_path = os.path.join(self.test_dir, "test_alerts.db")
        self.am = AlertManager(db_path=self.db_path)

    def tearDown(self):
        if os.path.exists(self.test_dir):
            shutil.rmtree(self.test_dir, ignore_errors=True)

    def _get_persisted_status(self, alert_id: str) -> str:
        conn = sqlite3.connect(self.db_path)
        row = conn.execute("SELECT delivery_status FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        conn.close()
        return row[0] if row else None

    def test_01_valid_queued_to_sending_transition(self):
        """Verify QUEUED -> SENDING transition succeeds."""
        alert = self.am.create_alert("RELIANCE", "SIGNAL", "Test alert", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertEqual(alert["delivery_status"], "QUEUED")

        success = self.am.update_delivery_status(alert["id"], "SENDING")
        self.assertTrue(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "SENDING")

    def test_02_valid_sending_to_sent_transition(self):
        """Verify SENDING -> SENT transition succeeds."""
        alert = self.am.create_alert("TCS", "SIGNAL", "Test alert", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertTrue(self.am.update_delivery_status(alert["id"], "SENDING"))

        success = self.am.update_delivery_status(alert["id"], "SENT")
        self.assertTrue(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "SENT")

    def test_03_valid_sending_to_failed_transition(self):
        """Verify SENDING -> FAILED transition succeeds."""
        alert = self.am.create_alert("INFY", "SIGNAL", "Test alert", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertTrue(self.am.update_delivery_status(alert["id"], "SENDING"))

        success = self.am.update_delivery_status(alert["id"], "FAILED")
        self.assertTrue(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "FAILED")

    def test_04_valid_failed_to_queued_retry_transition(self):
        """Verify FAILED -> QUEUED retry transition succeeds."""
        alert = self.am.create_alert("HDFCBANK", "SIGNAL", "Test alert", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertTrue(self.am.update_delivery_status(alert["id"], "SENDING"))
        self.assertTrue(self.am.update_delivery_status(alert["id"], "FAILED"))
        self.assertEqual(self._get_persisted_status(alert["id"]), "FAILED")

        success = self.am.update_delivery_status(alert["id"], "QUEUED")
        self.assertTrue(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "QUEUED")

    def test_05_reject_direct_queued_to_sent(self):
        """Verify direct QUEUED -> SENT transition without SENDING is rejected."""
        alert = self.am.create_alert("SBIN", "SIGNAL", "Test alert", channel="TELEGRAM", delivery_status="QUEUED")
        
        success = self.am.update_delivery_status(alert["id"], "SENT")
        self.assertFalse(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "QUEUED")

    def test_06_reject_arbitrary_status_strings(self):
        """Verify arbitrary/unknown status strings are strictly rejected."""
        alert = self.am.create_alert("WIPRO", "SIGNAL", "Test alert", channel="TELEGRAM", delivery_status="QUEUED")

        invalid_statuses = ["FOOBAR", "UNKNOWN", "COMPLETED", "PROCESSED", "SUCCESS", "ERROR", "123", ""]
        for bad_status in invalid_statuses:
            success = self.am.update_delivery_status(alert["id"], bad_status)
            self.assertFalse(success, f"Expected rejection for arbitrary status: {bad_status}")
            self.assertEqual(self._get_persisted_status(alert["id"]), "QUEUED")

    def test_07_reject_delivered_status(self):
        """
        Verify DELIVERED is rejected from all states because Telegram Bot API
        does not provide device-level delivery receipts.
        """
        # Test rejection from QUEUED
        a1 = self.am.create_alert("ITC", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertFalse(self.am.update_delivery_status(a1["id"], "DELIVERED"))
        self.assertEqual(self._get_persisted_status(a1["id"]), "QUEUED")

        # Test rejection from SENDING
        self.assertTrue(self.am.update_delivery_status(a1["id"], "SENDING"))
        self.assertFalse(self.am.update_delivery_status(a1["id"], "DELIVERED"))
        self.assertEqual(self._get_persisted_status(a1["id"]), "SENDING")

        # Test rejection from PENDING
        a2 = self.am.create_alert("LT", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="PENDING")
        self.assertFalse(self.am.update_delivery_status(a2["id"], "DELIVERED"))
        self.assertEqual(self._get_persisted_status(a2["id"]), "PENDING")

        # Test create_alert rejects DELIVERED fallback to truthful status
        a3 = self.am.create_alert("BHARTIARTL", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="DELIVERED")
        self.assertNotEqual(a3["delivery_status"], "DELIVERED")

    def test_08_reject_updates_for_nonexistent_alert_ids(self):
        """Verify update_delivery_status returns False when alert ID does not exist."""
        success = self.am.update_delivery_status("alt_nonexistent_id_9999", "SENDING")
        self.assertFalse(success)

    def test_09_reject_changes_to_terminal_stored_and_sent_statuses(self):
        """Verify STORED and SENT are terminal states that cannot be modified."""
        # 1. STORED terminal state
        in_app_alert = self.am.create_alert("ASIANPAINT", "BREAKOUT", "In-app msg", channel="IN_APP")
        self.assertEqual(in_app_alert["delivery_status"], "STORED")

        for target in ["QUEUED", "SENDING", "SENT", "FAILED", "PENDING"]:
            success = self.am.update_delivery_status(in_app_alert["id"], target)
            self.assertFalse(success, f"STORED must not transition to {target}")
            self.assertEqual(self._get_persisted_status(in_app_alert["id"]), "STORED")

        # 2. SENT terminal state
        tg_alert = self.am.create_alert("MARUTI", "SIGNAL", "Tg msg", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertTrue(self.am.update_delivery_status(tg_alert["id"], "SENDING"))
        self.assertTrue(self.am.update_delivery_status(tg_alert["id"], "SENT"))
        self.assertEqual(self._get_persisted_status(tg_alert["id"]), "SENT")

        for target in ["QUEUED", "SENDING", "FAILED", "PENDING", "STORED"]:
            success = self.am.update_delivery_status(tg_alert["id"], target)
            self.assertFalse(success, f"SENT must not transition to {target}")
            self.assertEqual(self._get_persisted_status(tg_alert["id"]), "SENT")

    def test_10_rejected_transitions_leave_database_unchanged(self):
        """Verify SQLite database row is not corrupted or altered upon rejected transitions."""
        alert = self.am.create_alert("KOTAKBANK", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        original_status = self._get_persisted_status(alert["id"])

        # Attempt multiple invalid transitions
        self.assertFalse(self.am.update_delivery_status(alert["id"], "SENT"))
        self.assertFalse(self.am.update_delivery_status(alert["id"], "FAILED"))
        self.assertFalse(self.am.update_delivery_status(alert["id"], "INVALID_XYZ"))
        self.assertFalse(self.am.update_delivery_status(alert["id"], "DELIVERED"))

        # Confirm original status remains intact
        self.assertEqual(self._get_persisted_status(alert["id"]), original_status)

    def test_11_preserve_existing_alert_crud_behavior(self):
        """Verify full alert CRUD behavior remains operational."""
        # Create
        a1 = self.am.create_alert("AXISBANK", "MOMENTUM", "Bullish", channel="IN_APP")
        a2 = self.am.create_alert("SUNPHARMA", "BREAKDOWN", "Bearish", channel="IN_APP")

        # Fetch
        all_alerts = self.am.get_alerts(limit=10)
        self.assertGreaterEqual(len(all_alerts), 2)
        ids = [a["id"] for a in all_alerts]
        self.assertIn(a1["id"], ids)
        self.assertIn(a2["id"], ids)

        # Unread
        unread = self.am.get_unread_alerts()
        unread_ids = [a["id"] for a in unread]
        self.assertIn(a1["id"], unread_ids)

        # Acknowledge
        self.assertTrue(self.am.acknowledge_alert(a1["id"]))
        unread_after = self.am.get_unread_alerts()
        self.assertNotIn(a1["id"], [a["id"] for a in unread_after])

        # Clear history
        cleared = self.am.clear_alert_history()
        self.assertGreaterEqual(cleared, 1)

    def test_12_strict_pending_transitions(self):
        """
        Verify strict PENDING transitions (Step 181 Part A):
        - PENDING -> QUEUED is valid (when credentials become available).
        - PENDING -> SENT is strictly rejected (no direct skip to SENT).
        """
        # PENDING -> QUEUED
        a1 = self.am.create_alert("TITAN", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="PENDING")
        self.assertTrue(self.am.update_delivery_status(a1["id"], "QUEUED"))
        self.assertEqual(self._get_persisted_status(a1["id"]), "QUEUED")

        # PENDING -> SENT is strictly rejected (Step 181 Part A)
        a2 = self.am.create_alert("BAJFINANCE", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="PENDING")
        self.assertFalse(self.am.update_delivery_status(a2["id"], "SENT"))
        self.assertEqual(self._get_persisted_status(a2["id"]), "PENDING")

    def test_13_case_normalization_and_whitespace_tolerance(self):
        """Verify case normalization and leading/trailing whitespace tolerance."""
        alert = self.am.create_alert("ULTRACEMCO", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")

        self.assertTrue(self.am.update_delivery_status(alert["id"], "  sending  "))
        self.assertEqual(self._get_persisted_status(alert["id"]), "SENDING")

        self.assertTrue(self.am.update_delivery_status(alert["id"], "sent"))
        self.assertEqual(self._get_persisted_status(alert["id"]), "SENT")

    def test_14_non_string_and_empty_status_handling(self):
        """Verify None, non-string, or empty alert IDs/statuses safely return False."""
        alert = self.am.create_alert("NESTLEIND", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")

        self.assertFalse(self.am.update_delivery_status(alert["id"], None))
        self.assertFalse(self.am.update_delivery_status(alert["id"], 123))
        self.assertFalse(self.am.update_delivery_status(alert["id"], ""))
        self.assertFalse(self.am.update_delivery_status(None, "SENDING"))
        self.assertFalse(self.am.update_delivery_status("", "SENDING"))


if __name__ == "__main__":
    unittest.main()
