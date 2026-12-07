"""
Regression tests for Paytm SELL product identity reconciliation in DailyRiskTracker.
==================================================================================
Verifies that apply_fill_to_position() enforces symmetrical product identity
validation for SELL fills against open_positions.product, failing closed on
mismatches (I vs C, C vs I) and missing product metadata without modifying
open_positions or creating position_fill_applications records.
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

from core.live_risk_engine import DailyRiskTracker
from core.execution_reconciliation_service import ExecutionReconciliationService


class TestReconciliationSellProductIdentity(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_sell_prod.db")
        self.tracker = DailyRiskTracker(db_path=self.db_path)
        self.broker = MagicMock()
        self.broker.is_connected = True
        self.broker.expected_client_id = "PM_PROD_001"
        self.broker.access_token = "tok_prod_123"
        self.service = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=self.broker,
            expected_client_id="PM_PROD_001",
            enforce_identity=True,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def _seed_position(self, symbol="RELIANCE", qty=10, product="I", exchange="NSE"):
        buy_intent = self.tracker.reserve_order_intent(
            symbol, "BUY", qty, 2500.0, product=product, exchange=exchange
        )
        self.tracker.confirm_order_submitted(buy_intent, f"ORD-BUY-{symbol}")
        fill_res = self.tracker.record_fill(
            order_identifier=buy_intent,
            cumulative_filled_qty=qty,
            cumulative_avg_price=2500.0,
            order_no=f"ORD-BUY-{symbol}",
            broker_client_id="PM_PROD_001",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        app_res = self.tracker.apply_fill_to_position(fill_res.fill_id)
        self.assertTrue(app_res.success)

    def _seed_sell_fill(self, symbol="RELIANCE", qty=10, product="I", order_no="ORD-SELL-P1"):
        sell_intent = self.tracker.reserve_order_intent(
            symbol, "SELL", qty, 2490.0, product=product, exchange="NSE"
        )
        self.tracker.confirm_order_submitted(sell_intent, order_no)
        fill_res = self.tracker.record_fill(
            order_identifier=sell_intent,
            cumulative_filled_qty=qty,
            cumulative_avg_price=2490.0,
            order_no=order_no,
            broker_client_id="PM_PROD_001",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertTrue(fill_res.success)
        return sell_intent, fill_res.fill_id

    def test_1_12_matching_nse_product_i_partial_and_full_sell_apply(self):
        self._seed_position("RELIANCE", qty=10, product="I")
        sell_intent = self.tracker.reserve_order_intent("RELIANCE", "SELL", 10, 2490.0, product="I", exchange="NSE")
        self.tracker.confirm_order_submitted(sell_intent, "ORD-SELL-I")

        # Partial fill 4/10
        res1 = self.service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-SELL-I", "symbol": "RELIANCE", "txn_type": "S",
            "display_status": "PARTIALLY_FILLED", "quantity": 10, "filled_qty": 4,
            "pending_qty": 6, "avg_traded_price": 2491.0, "product": "I",
            "exchange": "NSE", "client_id": "PM_PROD_001",
        }])
        self.assertTrue(res1.success)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 6)

        # Full fill 10/10
        res2 = self.service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-SELL-I", "symbol": "RELIANCE", "txn_type": "S",
            "display_status": "COMPLETE", "quantity": 10, "filled_qty": 10,
            "pending_qty": 0, "avg_traded_price": 2492.0, "product": "I",
            "exchange": "NSE", "client_id": "PM_PROD_001",
        }])
        self.assertTrue(res2.success)
        self.assertNotIn("RELIANCE", self.tracker.open_positions)

    def test_2_13_matching_delivery_product_c_applies(self):
        self._seed_position("TCS", qty=5, product="C")
        sell_intent = self.tracker.reserve_order_intent("TCS", "SELL", 5, 3550.0, product="C", exchange="NSE")
        self.tracker.confirm_order_submitted(sell_intent, "ORD-SELL-C")
        res = self.service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-SELL-C", "symbol": "TCS", "txn_type": "S",
            "display_status": "COMPLETE", "quantity": 5, "filled_qty": 5,
            "pending_qty": 0, "avg_traded_price": 3550.0, "product": "C",
            "exchange": "NSE", "client_id": "PM_PROD_001",
        }])
        self.assertTrue(res.success)
        self.assertNotIn("TCS", self.tracker.open_positions)

    def test_3_7_8_9_10_existing_c_vs_sell_i_discrepancy_and_idempotent(self):
        self._seed_position("RELIANCE", qty=10, product="C")
        _, fill_id = self._seed_sell_fill("RELIANCE", qty=4, product="I", order_no="ORD-MISMATCH-CI")

        for _ in range(3):
            app_res = self.tracker.apply_fill_to_position(fill_id)
            self.assertFalse(app_res.success)
            self.assertEqual(app_res.status, "DISCREPANCY")
            self.assertIn("Product type mismatch", app_res.discrepancy_reason)
            self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
            self.assertEqual(self.tracker.open_positions["RELIANCE"]["product"], "C")
            self.assertEqual(self.tracker.get_position_fill_applications(identifier="ORD-MISMATCH-CI"), [])
            self.assertEqual(len(self.tracker.get_order_fills("ORD-MISMATCH-CI")), 1)

    def test_4_7_8_9_10_existing_i_vs_sell_c_discrepancy_and_idempotent(self):
        self._seed_position("INFY", qty=10, product="I")
        _, fill_id = self._seed_sell_fill("INFY", qty=4, product="C", order_no="ORD-MISMATCH-IC")

        for _ in range(3):
            app_res = self.tracker.apply_fill_to_position(fill_id)
            self.assertFalse(app_res.success)
            self.assertEqual(app_res.status, "DISCREPANCY")
            self.assertIn("Product type mismatch", app_res.discrepancy_reason)
            self.assertEqual(self.tracker.open_positions["INFY"]["qty"], 10)
            self.assertEqual(self.tracker.open_positions["INFY"]["product"], "I")
            self.assertEqual(self.tracker.get_position_fill_applications(identifier="ORD-MISMATCH-IC"), [])
            self.assertEqual(len(self.tracker.get_order_fills("ORD-MISMATCH-IC")), 1)

    def test_5_missing_pending_order_product_fails_safely(self):
        self._seed_position("RELIANCE", qty=10, product="I")
        _, fill_id = self._seed_sell_fill("RELIANCE", qty=4, product="I", order_no="ORD-NO-POPROD")

        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE pending_orders SET product = '' WHERE order_no = 'ORD-NO-POPROD'")
        conn.commit()
        conn.close()

        app_res = self.tracker.apply_fill_to_position(fill_id)
        self.assertFalse(app_res.success)
        self.assertEqual(app_res.status, "DISCREPANCY")
        self.assertIn("Missing pending-order product metadata", app_res.discrepancy_reason)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
        self.assertEqual(self.tracker.get_position_fill_applications(identifier="ORD-NO-POPROD"), [])

    def test_6_missing_position_product_fails_safely(self):
        self._seed_position("RELIANCE", qty=10, product="I")
        _, fill_id = self._seed_sell_fill("RELIANCE", qty=4, product="I", order_no="ORD-NO-POSPROD")

        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE open_positions SET product = NULL WHERE symbol = 'RELIANCE'")
        conn.commit()
        conn.close()

        app_res = self.tracker.apply_fill_to_position(fill_id)
        self.assertFalse(app_res.success)
        self.assertEqual(app_res.status, "DISCREPANCY")
        self.assertIn("Missing existing position product metadata", app_res.discrepancy_reason)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
        self.assertEqual(self.tracker.get_position_fill_applications(identifier="ORD-NO-POSPROD"), [])

    def test_11_existing_buy_product_mismatch_remains_intact(self):
        self._seed_position("SBIN", qty=10, product="I")
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, avg_fill_price, trigger_price, status,
                reconciliation_state, error_message, stop_loss, sector,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            "INT-BUY-C-001", "ORD-BUY-C-001", "PRIMARY", "SBIN", "NSE", "C",
            "BUY", "MARKET", 5, 0, 5, 800.0, None, 0.0, "SUBMITTED",
            "SYNCHRONIZED", None, 780.0, "BANK",
            "2026-11-27T10:00:00", "2026-11-27T10:00:00",
        ))
        conn.commit()
        conn.close()

        fill_res = self.tracker.record_fill(
            order_identifier="INT-BUY-C-001",
            cumulative_filled_qty=5,
            cumulative_avg_price=800.0,
            order_no="ORD-BUY-C-001",
            broker_client_id="PM_PROD_001",
            identity_verified=True,
            identity_evidence_source="PAYTM_API_ORDER_BOOK",
        )
        self.assertTrue(fill_res.success)
        app_res = self.tracker.apply_fill_to_position(fill_res.fill_id)
        self.assertFalse(app_res.success)
        self.assertEqual(app_res.status, "DISCREPANCY")
        self.assertIn("Product type mismatch", app_res.discrepancy_reason)
        self.assertEqual(self.tracker.open_positions["SBIN"]["qty"], 10)

    def test_14_exchange_identity_reconciliation_remains_unchanged(self):
        self._seed_position("RELIANCE", qty=10, product="I", exchange="NSE")
        sell_intent = self.tracker.reserve_order_intent("RELIANCE", "SELL", 10, 2490.0, product="I", exchange="NSE")
        self.tracker.confirm_order_submitted(sell_intent, "ORD-EX-CHK")
        res = self.service.run_reconciliation_cycle(broker_orders=[{
            "order_no": "ORD-EX-CHK", "symbol": "RELIANCE", "txn_type": "S",
            "display_status": "COMPLETE", "quantity": 10, "filled_qty": 10,
            "pending_qty": 0, "avg_traded_price": 2490.0, "product": "I",
            "exchange": "BSE", "client_id": "PM_PROD_001",
        }])
        self.assertFalse(res.success)
        self.assertIn("EXCHANGE_IDENTITY_MISMATCH", res.discrepancies[0]["reason"])
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)


if __name__ == "__main__":
    unittest.main()
