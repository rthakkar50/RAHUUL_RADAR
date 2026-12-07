"""
Regression tests for Paytm partial fill followed by REJECTED status reconciliation.
===================================================================================
Verifies Scenarios A, B, C, and D:
  A. Partial fill 4/10 followed by REJECTED with filled_qty=4.
  B. Partial fill 4/10 followed by REJECTED with cumulative filled_qty=6.
  C. REJECTED with zero filled_qty.
  D. Repeated REJECTED snapshots (idempotency, no duplicate fills/reductions).
  Also verifies reservation release, no false FILLED status, and restart recovery.
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from core.live_risk_engine import DailyRiskTracker
from core.execution_reconciliation_service import ExecutionReconciliationService


class TestReconciliationRejectedPartialFill(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_rejected_partial.db")
        self.tracker = DailyRiskTracker(db_path=self.db_path)
        self.broker = MagicMock()
        self.broker.is_connected = True
        self.broker.expected_client_id = "PM_REJ_001"
        self.broker.access_token = "tok_rej_123"
        self.service = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=self.broker,
            expected_client_id="PM_REJ_001",
            enforce_identity=True,
        )

        # Seed a confirmed long position of 10 shares via verified BUY fill
        buy_intent = self.tracker.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0, product="I", exchange="NSE")
        self.tracker.confirm_order_submitted(buy_intent, "ORD-BUY-R1")
        buy_fill = self.tracker.record_fill(
            order_identifier=buy_intent,
            cumulative_filled_qty=10,
            cumulative_avg_price=2500.0,
            order_no="ORD-BUY-R1",
            broker_client_id="PM_REJ_001",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.tracker.apply_fill_to_position(buy_fill.fill_id)

        # Reserve and submit a protective SELL exit for 10 shares
        self.sell_intent = self.tracker.reserve_order_intent("RELIANCE", "SELL", 10, 2490.0, product="I", exchange="NSE")
        self.tracker.confirm_order_submitted(self.sell_intent, "ORD-SELL-R1")

    def tearDown(self):
        self.tmpdir.cleanup()

    def _snap(self, status, filled_qty, pending_qty=None, avg_price=2490.0):
        item = {
            "order_no": "ORD-SELL-R1",
            "symbol": "RELIANCE",
            "txn_type": "S",
            "display_status": status,
            "quantity": 10,
            "filled_qty": filled_qty,
            "product": "I",
            "exchange": "NSE",
            "client_id": "PM_REJ_001",
            "avg_traded_price": avg_price,
        }
        if pending_qty is not None:
            item["pending_qty"] = pending_qty
        return item

    def test_1_5_6_7_8_partial_fill_4_then_rejected_with_filled_4(self):
        # Step 1: Verified partial fill 4/10
        res1 = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap("PARTIALLY_FILLED", filled_qty=4, pending_qty=6)]
        )
        self.assertTrue(res1.success)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 6)

        # Step 2: Broker reports REJECTED with filled_qty=4
        res2 = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap("REJECTED", filled_qty=4, pending_qty=6)]
        )
        self.assertTrue(res2.success)
        self.assertEqual(res2.new_fills_count, 0)

        po = self.tracker.get_pending_order("ORD-SELL-R1")
        self.assertEqual(po["status"], "REJECTED")
        self.assertNotEqual(po["status"], "FILLED")
        self.assertEqual(po["filled_qty"], 4)
        self.assertEqual(po["remaining_qty"], 6)
        self.assertEqual(po["reconciliation_state"], "SYNCHRONIZED")
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 6)
        self.assertEqual(len(self.tracker.get_order_fills("ORD-SELL-R1")), 1)

        # Reservation released: remaining 6 shares are now available to reserve for a new exit
        self.assertEqual(self.tracker.get_active_pending_orders("RELIANCE"), [])
        new_intent = self.tracker.reserve_order_intent("RELIANCE", "SELL", 6, 2488.0, product="I", exchange="NSE")
        self.assertTrue(new_intent.startswith("INT-"))

    def test_2_5_6_7_8_9_partial_fill_4_then_rejected_with_cumulative_filled_6(self):
        # Step 1: Verified partial fill 4/10
        res1 = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap("PARTIALLY_FILLED", filled_qty=4, pending_qty=6)]
        )
        self.assertTrue(res1.success)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 6)

        # Step 2: Broker reports REJECTED with cumulative filled_qty=6 (delta=2)
        res2 = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap("REJECTED", filled_qty=6, pending_qty=4, avg_price=2491.0)]
        )
        self.assertTrue(res2.success)
        self.assertEqual(res2.new_fills_count, 1)
        self.assertEqual(res2.applied_fills_count, 1)

        po = self.tracker.get_pending_order("ORD-SELL-R1")
        self.assertEqual(po["status"], "REJECTED")
        self.assertNotEqual(po["status"], "FILLED")
        self.assertEqual(po["filled_qty"], 6)
        self.assertEqual(po["remaining_qty"], 4)
        self.assertEqual(po["reconciliation_state"], "SYNCHRONIZED")
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 4)

        fills = self.tracker.get_order_fills("ORD-SELL-R1")
        self.assertEqual(len(fills), 2)
        self.assertEqual([f["delta_qty"] for f in fills], [4, 2])

        # Unfilled 4 shares released from active SELL reservation
        self.assertEqual(self.tracker.get_active_pending_orders("RELIANCE"), [])
        new_intent = self.tracker.reserve_order_intent("RELIANCE", "SELL", 4, 2485.0, product="I", exchange="NSE")
        self.assertTrue(new_intent.startswith("INT-"))

    def test_3_rejected_with_zero_filled_quantity(self):
        res = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap("REJECTED", filled_qty=0, pending_qty=10)]
        )
        self.assertTrue(res.success)
        self.assertEqual(res.new_fills_count, 0)

        po = self.tracker.get_pending_order("ORD-SELL-R1")
        self.assertEqual(po["status"], "REJECTED")
        self.assertEqual(po["filled_qty"], 0)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
        self.assertEqual(self.tracker.get_order_fills("ORD-SELL-R1"), [])
        self.assertEqual(self.tracker.get_active_pending_orders("RELIANCE"), [])

    def test_4_9_repeated_rejected_snapshots_idempotent(self):
        # Partial 4 -> Rejected 6 -> Repeated Rejected 6
        self.service.run_reconciliation_cycle(
            broker_orders=[self._snap("PARTIALLY_FILLED", filled_qty=4, pending_qty=6)]
        )
        snap_rej = [self._snap("REJECTED", filled_qty=6, pending_qty=4)]
        res1 = self.service.run_reconciliation_cycle(broker_orders=snap_rej)
        res2 = self.service.run_reconciliation_cycle(broker_orders=snap_rej)
        res3 = self.service.run_reconciliation_cycle(broker_orders=snap_rej)

        self.assertTrue(res1.success)
        self.assertTrue(res2.success)
        self.assertTrue(res3.success)
        self.assertEqual(res2.new_fills_count, 0)
        self.assertEqual(res3.new_fills_count, 0)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 4)
        self.assertEqual(len(self.tracker.get_order_fills("ORD-SELL-R1")), 2)

    def test_10_restart_recovery_consistency_after_rejected_partial_fill(self):
        self.service.run_reconciliation_cycle(
            broker_orders=[self._snap("PARTIALLY_FILLED", filled_qty=4, pending_qty=6)]
        )
        self.service.run_reconciliation_cycle(
            broker_orders=[self._snap("REJECTED", filled_qty=6, pending_qty=4)]
        )

        # Simulate process restart with a new tracker and service on the same SQLite DB
        tracker2 = DailyRiskTracker(db_path=self.db_path)
        svc2 = ExecutionReconciliationService(
            tracker=tracker2,
            broker=self.broker,
            expected_client_id="PM_REJ_001",
            enforce_identity=True,
        )
        rec_res = svc2.run_reconciliation_cycle(broker_orders=[])
        self.assertTrue(rec_res.success)
        self.assertEqual(rec_res.recovered_fills_count, 0)
        self.assertEqual(tracker2.open_positions["RELIANCE"]["qty"], 4)
        po2 = tracker2.get_pending_order("ORD-SELL-R1")
        self.assertEqual(po2["status"], "REJECTED")
        self.assertEqual(po2["filled_qty"], 6)
        self.assertEqual(tracker2.get_active_pending_orders("RELIANCE"), [])


if __name__ == "__main__":
    unittest.main()
