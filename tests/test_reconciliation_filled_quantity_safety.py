"""
Regression tests for Paytm FILLED status without verified fill quantity safety.
================================================================================
Verifies that a broker order reported as FILLED/COMPLETE with missing or zero
filled_qty never transitions the local pending order to terminal FILLED, never
releases its unfilled SELL reservation, and never reduces open_positions without
verified fill evidence.
"""

import os
import sys
import unittest
import tempfile
from datetime import datetime
from unittest.mock import MagicMock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from core.live_risk_engine import DailyRiskTracker, LiveRiskEngine, InsufficientPositionError
from core.execution_reconciliation_service import ExecutionReconciliationService
from broker.models.order import Order, OrderStatus, OrderType


class TestReconciliationFilledQuantitySafety(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_filled_qty_safety.db")
        self.tracker = DailyRiskTracker(db_path=self.db_path)
        self.broker = MagicMock()
        self.broker.is_connected = True
        self.broker.expected_client_id = "PM_TEST_001"
        self.broker.access_token = "tok_test_123"
        self.service = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=self.broker,
            expected_client_id="PM_TEST_001",
            enforce_identity=True,
        )

        # Seed a confirmed long position of 10 shares via verified BUY fill
        buy_intent = self.tracker.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0, product="I", exchange="NSE")
        self.tracker.confirm_order_submitted(buy_intent, "ORD-BUY-1")
        buy_fill = self.tracker.record_fill(
            order_identifier=buy_intent,
            cumulative_filled_qty=10,
            cumulative_avg_price=2500.0,
            order_no="ORD-BUY-1",
            broker_client_id="PM_TEST_001",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.tracker.apply_fill_to_position(buy_fill.fill_id)

        # Reserve and submit a protective SELL exit for all 10 shares
        self.sell_intent = self.tracker.reserve_order_intent("RELIANCE", "SELL", 10, 2490.0, product="I", exchange="NSE")
        self.tracker.confirm_order_submitted(self.sell_intent, "ORD-SELL-1")

    def tearDown(self):
        self.tmpdir.cleanup()

    def _broker_dict(self, status="COMPLETE", filled_qty=None, pending_qty=None, avg_price=2490.0):
        item = {
            "order_no": "ORD-SELL-1",
            "symbol": "RELIANCE",
            "txn_type": "S",
            "display_status": status,
            "quantity": 10,
            "product": "I",
            "exchange": "NSE",
            "client_id": "PM_TEST_001",
            "avg_traded_price": avg_price,
        }
        if filled_qty is not None:
            item["filled_qty"] = filled_qty
        if pending_qty is not None:
            item["pending_qty"] = pending_qty
        return item

    def test_1_filled_status_missing_filled_qty_zero_prior_fill(self):
        res = self.service.run_reconciliation_cycle(
            broker_orders=[self._broker_dict(status="COMPLETE", filled_qty=None)]
        )
        self.assertFalse(res.success)
        self.assertEqual(len(res.discrepancies), 1)
        self.assertEqual(res.new_fills_count, 0)

        po = self.tracker.get_pending_order("ORD-SELL-1")
        self.assertEqual(po["status"], "SUBMITTED")
        self.assertEqual(po["reconciliation_state"], "DISCREPANCY")
        self.assertEqual(po["filled_qty"], 0)
        self.assertEqual(po["remaining_qty"], 10)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)

        # Unfilled SELL quantity must remain reserved
        with self.assertRaises(InsufficientPositionError):
            self.tracker.reserve_order_intent("RELIANCE", "SELL", 1, 2490.0, product="I", exchange="NSE")

    def test_2_filled_status_zero_filled_qty_zero_prior_fill(self):
        res = self.service.run_reconciliation_cycle(
            broker_orders=[self._broker_dict(status="FILLED", filled_qty=0)]
        )
        self.assertFalse(res.success)
        self.assertEqual(len(res.discrepancies), 1)
        self.assertEqual(res.new_fills_count, 0)

        po = self.tracker.get_pending_order("ORD-SELL-1")
        self.assertEqual(po["status"], "SUBMITTED")
        self.assertEqual(po["reconciliation_state"], "DISCREPANCY")
        self.assertEqual(po["filled_qty"], 0)
        self.assertEqual(po["remaining_qty"], 10)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)

        with self.assertRaises(InsufficientPositionError):
            self.tracker.reserve_order_intent("RELIANCE", "SELL", 1, 2490.0, product="I", exchange="NSE")

    def test_3_4_5_6_7_partial_fill_then_filled_with_missing_qty_preserves_partial_and_reservation(self):
        # Step 1: Verified partial fill of 4 shares
        res1 = self.service.run_reconciliation_cycle(
            broker_orders=[self._broker_dict(status="PARTIALLY_FILLED", filled_qty=4, pending_qty=6)]
        )
        self.assertTrue(res1.success)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 6)

        # Step 2: Broker reports COMPLETE/FILLED with missing filled_qty
        res2 = self.service.run_reconciliation_cycle(
            broker_orders=[self._broker_dict(status="COMPLETE", filled_qty=None)]
        )
        self.assertFalse(res2.success)
        self.assertEqual(len(res2.discrepancies), 1)

        po = self.tracker.get_pending_order("ORD-SELL-1")
        self.assertEqual(po["status"], "PARTIALLY_FILLED")
        self.assertEqual(po["reconciliation_state"], "DISCREPANCY")
        self.assertEqual(po["filled_qty"], 4)
        self.assertEqual(po["remaining_qty"], 6)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 6)

        # Unfilled 6 shares must remain reserved
        with self.assertRaises(InsufficientPositionError):
            self.tracker.reserve_order_intent("RELIANCE", "SELL", 1, 2490.0, product="I", exchange="NSE")

    def test_8_verified_full_fill_succeeds_and_closes_position(self):
        res = self.service.run_reconciliation_cycle(
            broker_orders=[self._broker_dict(status="COMPLETE", filled_qty=10, pending_qty=0, avg_price=2492.0)]
        )
        self.assertTrue(res.success)
        self.assertEqual(res.new_fills_count, 1)
        self.assertEqual(res.applied_fills_count, 1)

        po = self.tracker.get_pending_order("ORD-SELL-1")
        self.assertEqual(po["status"], "FILLED")
        self.assertEqual(po["reconciliation_state"], "SYNCHRONIZED")
        self.assertEqual(po["filled_qty"], 10)
        self.assertEqual(po["remaining_qty"], 0)
        self.assertNotIn("RELIANCE", self.tracker.open_positions)

    def test_9_repeated_unresolved_snapshots_do_not_mutate_position(self):
        snap = [self._broker_dict(status="COMPLETE", filled_qty=None)]
        for _ in range(3):
            res = self.service.run_reconciliation_cycle(broker_orders=snap)
            self.assertFalse(res.success)
            self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
            po = self.tracker.get_pending_order("ORD-SELL-1")
            self.assertEqual(po["status"], "SUBMITTED")
            self.assertEqual(po["remaining_qty"], 10)

    def test_10_recovery_remains_possible_after_later_verified_fill_update(self):
        # First unresolved snapshot
        res1 = self.service.run_reconciliation_cycle(
            broker_orders=[self._broker_dict(status="COMPLETE", filled_qty=0)]
        )
        self.assertFalse(res1.success)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)

        # Subsequent verified full-fill snapshot
        res2 = self.service.run_reconciliation_cycle(
            broker_orders=[self._broker_dict(status="COMPLETE", filled_qty=10, pending_qty=0, avg_price=2495.0)]
        )
        self.assertTrue(res2.success)
        self.assertEqual(res2.new_fills_count, 1)
        self.assertEqual(res2.applied_fills_count, 1)
        po = self.tracker.get_pending_order("ORD-SELL-1")
        self.assertEqual(po["status"], "FILLED")
        self.assertEqual(po["reconciliation_state"], "SYNCHRONIZED")
        self.assertNotIn("RELIANCE", self.tracker.open_positions)


if __name__ == "__main__":
    unittest.main()
