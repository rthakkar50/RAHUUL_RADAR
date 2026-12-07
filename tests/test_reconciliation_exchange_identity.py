"""
Tests for Paytm order exchange identity reconciliation in ExecutionReconciliationService.
=======================================================================================
Verifies that broker order-book exchange identity ('NSE' / 'BSE') is extracted,
normalized, and strictly verified against pending_orders.exchange before recording
fills or updating open_positions.
"""

import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from core.live_risk_engine import DailyRiskTracker, InsufficientPositionError
from core.execution_reconciliation_service import ExecutionReconciliationService


class TestReconciliationExchangeIdentity(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_exch_id.db")
        self.tracker = DailyRiskTracker(db_path=self.db_path)
        self.broker = MagicMock()
        self.broker.is_connected = True
        self.broker.expected_client_id = "PM_EXCH_001"
        self.broker.access_token = "tok_exch_123"
        self.service = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=self.broker,
            expected_client_id="PM_EXCH_001",
            enforce_identity=True,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def _seed_long_and_sell(self, symbol="RELIANCE", qty=10, exchange="NSE", order_no="ORD-SELL-E1"):
        buy_intent = self.tracker.reserve_order_intent(
            symbol, "BUY", qty, 2500.0, product="I", exchange=exchange
        )
        self.tracker.confirm_order_submitted(buy_intent, f"ORD-BUY-{order_no}")
        buy_fill = self.tracker.record_fill(
            order_identifier=buy_intent,
            cumulative_filled_qty=qty,
            cumulative_avg_price=2500.0,
            order_no=f"ORD-BUY-{order_no}",
            broker_client_id="PM_EXCH_001",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.tracker.apply_fill_to_position(buy_fill.fill_id)

        sell_intent = self.tracker.reserve_order_intent(
            symbol, "SELL", qty, 2490.0, product="I", exchange=exchange
        )
        self.tracker.confirm_order_submitted(sell_intent, order_no)
        return sell_intent

    def _snap(self, order_no="ORD-SELL-E1", symbol="RELIANCE", exchange="NSE", status="COMPLETE", filled_qty=10):
        item = {
            "order_no": order_no,
            "symbol": symbol,
            "txn_type": "S",
            "display_status": status,
            "quantity": 10,
            "filled_qty": filled_qty,
            "pending_qty": 10 - filled_qty,
            "avg_traded_price": 2492.0,
            "product": "I",
            "client_id": "PM_EXCH_001",
        }
        if exchange is not None:
            item["exchange"] = exchange
        return item

    def test_1_12_matching_nse_exchange_permits_full_fill_reconciliation(self):
        self._seed_long_and_sell(symbol="RELIANCE", exchange="NSE", order_no="ORD-NSE-1")
        res = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap(order_no="ORD-NSE-1", symbol="RELIANCE", exchange=" nse ")]
        )
        self.assertTrue(res.success)
        self.assertEqual(res.new_fills_count, 1)
        self.assertEqual(res.applied_fills_count, 1)
        po = self.tracker.get_pending_order("ORD-NSE-1")
        self.assertEqual(po["status"], "FILLED")
        self.assertNotIn("RELIANCE", self.tracker.open_positions)

    def test_2_12_matching_bse_exchange_permits_full_fill_reconciliation(self):
        self._seed_long_and_sell(symbol="INFY", exchange="BSE", order_no="ORD-BSE-1")
        res = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap(order_no="ORD-BSE-1", symbol="INFY", exchange="BSE")]
        )
        self.assertTrue(res.success)
        self.assertEqual(res.new_fills_count, 1)
        self.assertEqual(res.applied_fills_count, 1)
        po = self.tracker.get_pending_order("ORD-BSE-1")
        self.assertEqual(po["status"], "FILLED")
        self.assertNotIn("INFY", self.tracker.open_positions)

    def test_3_7_8_9_nse_pending_vs_bse_broker_rejects_and_preserves_reservation(self):
        self._seed_long_and_sell(symbol="RELIANCE", exchange="NSE", order_no="ORD-MISMATCH-1")
        res = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap(order_no="ORD-MISMATCH-1", symbol="RELIANCE", exchange="BSE")]
        )
        self.assertFalse(res.success)
        self.assertEqual(res.new_fills_count, 0)
        self.assertIn("EXCHANGE_IDENTITY_MISMATCH", res.discrepancies[0]["reason"])
        self.assertEqual(self.tracker.get_order_fills("ORD-MISMATCH-1"), [])
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
        po = self.tracker.get_pending_order("ORD-MISMATCH-1")
        self.assertEqual(po["status"], "SUBMITTED")
        self.assertEqual(po["reconciliation_state"], "DISCREPANCY")
        with self.assertRaises(InsufficientPositionError):
            self.tracker.reserve_order_intent("RELIANCE", "SELL", 1, 2490.0, product="I", exchange="NSE")

    def test_4_7_8_9_bse_pending_vs_nse_broker_rejects_and_preserves_reservation(self):
        self._seed_long_and_sell(symbol="INFY", exchange="BSE", order_no="ORD-MISMATCH-2")
        res = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap(order_no="ORD-MISMATCH-2", symbol="INFY", exchange="NSE")]
        )
        self.assertFalse(res.success)
        self.assertEqual(res.new_fills_count, 0)
        self.assertIn("EXCHANGE_IDENTITY_MISMATCH", res.discrepancies[0]["reason"])
        self.assertEqual(self.tracker.get_order_fills("ORD-MISMATCH-2"), [])
        self.assertEqual(self.tracker.open_positions["INFY"]["qty"], 10)
        with self.assertRaises(InsufficientPositionError):
            self.tracker.reserve_order_intent("INFY", "SELL", 1, 2490.0, product="I", exchange="BSE")

    def test_5_missing_broker_exchange_with_known_pending_exchange_rejected(self):
        self._seed_long_and_sell(symbol="RELIANCE", exchange="NSE", order_no="ORD-NO-BEX")
        res = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap(order_no="ORD-NO-BEX", symbol="RELIANCE", exchange=None)]
        )
        self.assertFalse(res.success)
        self.assertEqual(res.new_fills_count, 0)
        self.assertIn("EXCHANGE_IDENTITY_UNAVAILABLE", res.discrepancies[0]["reason"])
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
        self.assertEqual(self.tracker.get_order_fills("ORD-NO-BEX"), [])
        with self.assertRaises(InsufficientPositionError):
            self.tracker.reserve_order_intent("RELIANCE", "SELL", 1, 2490.0, product="I", exchange="NSE")

    def test_6_missing_legacy_pending_exchange_rejected_in_identity_mode(self):
        self._seed_long_and_sell(symbol="RELIANCE", exchange="NSE", order_no="ORD-LEG-EX")
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE pending_orders SET exchange = '' WHERE order_no = 'ORD-LEG-EX'")
        conn.commit()
        conn.close()

        res = self.service.run_reconciliation_cycle(
            broker_orders=[self._snap(order_no="ORD-LEG-EX", symbol="RELIANCE", exchange="NSE")]
        )
        self.assertFalse(res.success)
        self.assertEqual(res.new_fills_count, 0)
        self.assertIn("EXCHANGE_IDENTITY_UNAVAILABLE", res.discrepancies[0]["reason"])
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)

    def test_10_repeated_mismatched_snapshots_remain_idempotent(self):
        self._seed_long_and_sell(symbol="RELIANCE", exchange="NSE", order_no="ORD-IDEM-1")
        snap = [self._snap(order_no="ORD-IDEM-1", symbol="RELIANCE", exchange="BSE")]
        for _ in range(3):
            res = self.service.run_reconciliation_cycle(broker_orders=snap)
            self.assertFalse(res.success)
            self.assertEqual(res.new_fills_count, 0)
            self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
            self.assertEqual(self.tracker.get_order_fills("ORD-IDEM-1"), [])

    def test_11_existing_symbol_action_product_client_checks_remain_effective(self):
        self._seed_long_and_sell(symbol="RELIANCE", exchange="NSE", order_no="ORD-CTX-1")
        bad_client = self._snap(order_no="ORD-CTX-1", symbol="RELIANCE", exchange="NSE")
        bad_client["client_id"] = "WRONG_CLIENT"
        res = self.service.run_reconciliation_cycle(broker_orders=[bad_client])
        self.assertFalse(res.success)
        self.assertIn("ACCOUNT_IDENTITY_MISMATCH", res.discrepancies[0]["reason"])
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)


if __name__ == "__main__":
    unittest.main()
