import os
import unittest
import tempfile
import sqlite3
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch, MagicMock

from alerts.alert_manager import AlertManager, VALID_DELIVERY_STATUSES, PERMITTED_TRANSITIONS


class TestStep181AlertTransitionHardening(unittest.TestCase):
    """
    STEP 181 Regression Test Suite:
    Strict Telegram Delivery Transitions & Atomic Concurrency in alerts/alert_manager.py.
    """

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_step181_")
        self.db_path = os.path.join(self.test_dir, "test_alerts.db")
        self.am = AlertManager(db_path=self.db_path)

    def tearDown(self):
        if os.path.exists(self.test_dir):
            shutil.rmtree(self.test_dir, ignore_errors=True)

    def _get_persisted_status(self, alert_id: str) -> str:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        row = conn.execute("SELECT delivery_status FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        conn.close()
        return row[0] if row else None

    def test_01_pending_to_queued_succeeds(self):
        """1. PENDING -> QUEUED succeeds when credentials become available."""
        alert = self.am.create_alert("RELIANCE", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="PENDING")
        self.assertEqual(alert["delivery_status"], "PENDING")

        success = self.am.update_delivery_status(alert["id"], "QUEUED")
        self.assertTrue(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "QUEUED")

    def test_02_pending_to_sent_is_rejected(self):
        """2. Direct PENDING -> SENT is strictly rejected (Step 181 Part A)."""
        alert = self.am.create_alert("TCS", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="PENDING")
        self.assertEqual(alert["delivery_status"], "PENDING")

        success = self.am.update_delivery_status(alert["id"], "SENT")
        self.assertFalse(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "PENDING")

    def test_03_queued_to_sending_succeeds(self):
        """3. QUEUED -> SENDING succeeds when worker claims the alert."""
        alert = self.am.create_alert("INFY", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertEqual(alert["delivery_status"], "QUEUED")

        success = self.am.update_delivery_status(alert["id"], "SENDING")
        self.assertTrue(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "SENDING")

    def test_04_queued_to_sent_is_rejected(self):
        """4. Direct QUEUED -> SENT without SENDING is strictly rejected."""
        alert = self.am.create_alert("SBIN", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertEqual(alert["delivery_status"], "QUEUED")

        success = self.am.update_delivery_status(alert["id"], "SENT")
        self.assertFalse(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "QUEUED")

    def test_05_sending_to_sent_succeeds(self):
        """5. SENDING -> SENT succeeds upon confirmed message dispatch."""
        alert = self.am.create_alert("HDFCBANK", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertTrue(self.am.update_delivery_status(alert["id"], "SENDING"))

        success = self.am.update_delivery_status(alert["id"], "SENT")
        self.assertTrue(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "SENT")

    def test_06_sending_to_failed_succeeds(self):
        """6. SENDING -> FAILED succeeds upon network or dispatch failure."""
        alert = self.am.create_alert("ICICIBANK", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertTrue(self.am.update_delivery_status(alert["id"], "SENDING"))

        success = self.am.update_delivery_status(alert["id"], "FAILED")
        self.assertTrue(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "FAILED")

    def test_07_failed_to_queued_succeeds(self):
        """7. FAILED -> QUEUED succeeds for explicit retry/requeue."""
        alert = self.am.create_alert("BHARTIARTL", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertTrue(self.am.update_delivery_status(alert["id"], "SENDING"))
        self.assertTrue(self.am.update_delivery_status(alert["id"], "FAILED"))

        success = self.am.update_delivery_status(alert["id"], "QUEUED")
        self.assertTrue(success)
        self.assertEqual(self._get_persisted_status(alert["id"]), "QUEUED")

    def test_08_stored_and_sent_remain_terminal(self):
        """8. STORED and SENT are strictly terminal and reject all modifications."""
        # STORED terminal
        in_app = self.am.create_alert("ITC", "BREAKOUT", "In-app", channel="IN_APP")
        self.assertEqual(in_app["delivery_status"], "STORED")
        for target in ["PENDING", "QUEUED", "SENDING", "SENT", "FAILED"]:
            self.assertFalse(self.am.update_delivery_status(in_app["id"], target))
            self.assertEqual(self._get_persisted_status(in_app["id"]), "STORED")

        # SENT terminal
        tg = self.am.create_alert("KOTAKBANK", "SIGNAL", "Tg", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertTrue(self.am.update_delivery_status(tg["id"], "SENDING"))
        self.assertTrue(self.am.update_delivery_status(tg["id"], "SENT"))
        self.assertEqual(self._get_persisted_status(tg["id"]), "SENT")
        for target in ["PENDING", "QUEUED", "SENDING", "FAILED", "STORED"]:
            self.assertFalse(self.am.update_delivery_status(tg["id"], target))
            self.assertEqual(self._get_persisted_status(tg["id"]), "SENT")

    def test_09_invalid_statuses_remain_rejected(self):
        """9. Arbitrary strings and DELIVERED remain rejected."""
        alert = self.am.create_alert("LT", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        for bad in ["DELIVERED", "COMPLETED", "UNKNOWN", "FOOBAR", "", "123"]:
            self.assertFalse(self.am.update_delivery_status(alert["id"], bad))
            self.assertEqual(self._get_persisted_status(alert["id"]), "QUEUED")

    def test_10_nonexistent_ids_remain_rejected(self):
        """10. Nonexistent alert IDs return False."""
        self.assertFalse(self.am.update_delivery_status("alt_99999999_fake", "SENDING"))
        self.assertFalse(self.am.update_delivery_status("alt_99999999_fake", "QUEUED"))

    def test_11_rejected_transitions_leave_rows_unchanged(self):
        """11. Rejected transitions leave database rows completely intact."""
        alert = self.am.create_alert("MARUTI", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        self.assertFalse(self.am.update_delivery_status(alert["id"], "SENT"))
        self.assertFalse(self.am.update_delivery_status(alert["id"], "FAILED"))
        self.assertFalse(self.am.update_delivery_status(alert["id"], "DELIVERED"))
        self.assertEqual(self._get_persisted_status(alert["id"]), "QUEUED")

    def test_12_concurrent_worker_claim_atomicity(self):
        """
        12. Atomic Claim: When multiple concurrent workers attempt to claim the SAME
        QUEUED alert (QUEUED -> SENDING), EXACTLY ONE worker succeeds.
        """
        alert = self.am.create_alert("TATAMOTORS", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")
        alert_id = alert["id"]
        self.assertEqual(self._get_persisted_status(alert_id), "QUEUED")

        worker_count = 8
        results = []

        def _worker_claim():
            # Each worker uses an independent AlertManager connection instance
            worker_am = AlertManager(db_path=self.db_path)
            res = worker_am.update_delivery_status(alert_id, "SENDING")
            results.append(res)

        threads = [threading.Thread(target=_worker_claim) for _ in range(worker_count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # Exactly 1 worker must succeed
        success_count = sum(1 for r in results if r is True)
        failure_count = sum(1 for r in results if r is False)
        self.assertEqual(success_count, 1, f"Expected exactly 1 claim success, got {success_count}")
        self.assertEqual(failure_count, worker_count - 1)
        self.assertEqual(self._get_persisted_status(alert_id), "SENDING")

    def test_13_sqlite_rollback_and_connection_cleanup(self):
        """13. SQLite rollback and connection cleanup on exception."""
        alert = self.am.create_alert("SUNPHARMA", "SIGNAL", "Msg", channel="TELEGRAM", delivery_status="QUEUED")

        # Mock connection to simulate commit failure and verify rollback & close
        real_conn = self.am._get_connection()
        mock_conn = MagicMock(wraps=real_conn)
        mock_conn.commit.side_effect = sqlite3.OperationalError("Simulated write lock")

        with patch.object(self.am, "_get_connection", return_value=mock_conn):
            success = self.am.update_delivery_status(alert["id"], "SENDING")
            self.assertFalse(success)
            mock_conn.rollback.assert_called()
            mock_conn.close.assert_called()

        # Confirm connection cleanup and row status preserved
        self.assertEqual(self._get_persisted_status(alert["id"]), "QUEUED")

    def test_14_existing_alert_crud_and_api_compatibility(self):
        """14. Existing alert CRUD and API compatibility remain intact."""
        a1 = self.am.create_alert("WIPRO", "MOMENTUM", "Bullish", channel="IN_APP")
        a2 = self.am.create_alert("TECHM", "BREAKDOWN", "Bearish", channel="IN_APP")

        # Fetch
        alerts = self.am.get_alerts()
        self.assertGreaterEqual(len(alerts), 2)
        ids = [a["id"] for a in alerts]
        self.assertIn(a1["id"], ids)
        self.assertIn(a2["id"], ids)

        # Unread & Acknowledge
        unread = self.am.get_unread_alerts()
        self.assertIn(a1["id"], [a["id"] for a in unread])
        self.assertTrue(self.am.acknowledge_alert(a1["id"]))

        unread_after = self.am.get_unread_alerts()
        self.assertNotIn(a1["id"], [a["id"] for a in unread_after])

        # Clear history
        cleared = self.am.clear_alert_history()
        self.assertGreaterEqual(cleared, 1)


if __name__ == "__main__":
    unittest.main()
