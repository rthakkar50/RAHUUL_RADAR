"""
Safety regression tests for legacy DailyRiskTracker.register_order_executed().
==============================================================================
Verifies deprecation warning, BUY overwrite prevention, partial/full SELL
accounting, product mismatch protection, pending SELL reservation checks,
transaction rollback safety, and documents the legacy idempotency limitation.
"""

import os
import sqlite3
import sys
import tempfile
import unittest
import warnings
from unittest.mock import patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from core.live_risk_engine import (
    DailyRiskTracker,
    DuplicatePendingOrderError,
    InsufficientPositionError,
)


class TestRegisterOrderExecutedSafety(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_legacy_reg.db")
        self.tracker = DailyRiskTracker(db_path=self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_1_deprecation_warning_emitted(self):
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            self.tracker.register_order_executed("RELIANCE", "BUY", 5, 2500.0, sl=2450.0, sector="ENERGY", product="I")
        self.assertTrue(any(issubclass(x.category, DeprecationWarning) for x in w))

    def test_2_17_valid_buy_on_empty_symbol_and_unrelated_positions_unchanged(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, sl=2450.0, sector="ENERGY", product="I")
            self.tracker.register_order_executed("TCS", "BUY", 5, 3500.0, sl=3400.0, sector="IT", product="C")
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["product"], "I")
        self.assertEqual(self.tracker.open_positions["TCS"]["qty"], 5)
        self.assertEqual(self.tracker.open_positions["TCS"]["product"], "C")

    def test_3_4_buy_cannot_overwrite_existing_position_or_product(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, sl=2450.0, sector="ENERGY", product="I")
            with self.assertRaises(DuplicatePendingOrderError):
                self.tracker.register_order_executed("RELIANCE", "BUY", 2, 2600.0, sl=2550.0, sector="OTHER", product="C")
        pos = self.tracker.open_positions["RELIANCE"]
        self.assertEqual(pos["qty"], 10)
        self.assertEqual(pos["entry_price"], 2500.0)
        self.assertEqual(pos["stop_loss"], 2450.0)
        self.assertEqual(pos["sector"], "ENERGY")
        self.assertEqual(pos["product"], "I")

    def test_5_buy_blocked_when_active_pending_order_exists(self):
        self.tracker.reserve_order_intent("INFY", "BUY", 10, 1500.0, product="I", exchange="NSE")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            with self.assertRaises(DuplicatePendingOrderError):
                self.tracker.register_order_executed("INFY", "BUY", 10, 1500.0, product="I")
        self.assertNotIn("INFY", self.tracker.open_positions)

    def test_6_sell_requires_existing_position(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            with self.assertRaises(InsufficientPositionError):
                self.tracker.register_order_executed("RELIANCE", "SELL", 5, 2500.0, product="I")

    def test_7_8_partial_sell_reduces_quantity_and_pnl_correctly(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, sl=2450.0, sector="ENERGY", product="I")
            self.tracker.register_order_executed("TCS", "BUY", 5, 3500.0, sl=3400.0, sector="IT", product="C")
            self.tracker.register_order_executed("RELIANCE", "SELL", 4, 2550.0, product="I")

        pos = self.tracker.open_positions["RELIANCE"]
        self.assertEqual(pos["qty"], 6)
        self.assertEqual(pos["entry_price"], 2500.0)
        self.assertEqual(pos["stop_loss"], 2450.0)
        self.assertEqual(pos["sector"], "ENERGY")
        self.assertEqual(pos["product"], "I")
        self.assertAlmostEqual(self.tracker.daily_realized_pnl, 200.0)  # 4 * (2550 - 2500)
        # Unrelated position untouched
        self.assertEqual(self.tracker.open_positions["TCS"]["qty"], 5)

    def test_9_full_sell_closes_confirmed_position(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, product="I")
            self.tracker.register_order_executed("RELIANCE", "SELL", 10, 2480.0, product="I")
        self.assertNotIn("RELIANCE", self.tracker.open_positions)
        self.assertAlmostEqual(self.tracker.daily_realized_pnl, -200.0)
        self.assertEqual(self.tracker.consecutive_losses, 1)

    def test_10_sell_exceeding_available_quantity_rejected(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, product="I")
            with self.assertRaises(InsufficientPositionError):
                self.tracker.register_order_executed("RELIANCE", "SELL", 11, 2510.0, product="I")
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)

    def test_11_pending_sell_reservation_respected(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, product="I")
        self.tracker.reserve_order_intent("RELIANCE", "SELL", 6, 2510.0, product="I", exchange="NSE")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            with self.assertRaises(InsufficientPositionError):
                self.tracker.register_order_executed("RELIANCE", "SELL", 5, 2510.0, product="I")
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)

    def test_12_sell_product_mismatch_rejected(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, product="C")
            with self.assertRaises(ValueError):
                self.tracker.register_order_executed("RELIANCE", "SELL", 4, 2510.0, product="I")
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["product"], "C")

    def test_13_missing_position_product_fails_safely(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, product="I")
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE open_positions SET product = NULL WHERE symbol = 'RELIANCE'")
        conn.commit()
        conn.close()

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            with self.assertRaises(ValueError):
                self.tracker.register_order_executed("RELIANCE", "SELL", 4, 2510.0, product="I")
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)

    def test_14_missing_sell_product_fails_safely(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, product="I")
            for bad_prod in (None, "", "CNC"):
                with self.subTest(product=bad_prod):
                    with self.assertRaises(ValueError):
                        self.tracker.register_order_executed("RELIANCE", "SELL", 4, 2510.0, product=bad_prod)
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)

    def test_15_invalid_quantity_and_price_fail_safely(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            for bad_qty in (0, -5, True, 1.5, None):
                with self.subTest(qty=bad_qty):
                    with self.assertRaises(ValueError):
                        self.tracker.register_order_executed("RELIANCE", "BUY", bad_qty, 2500.0)
            for bad_price in (0.0, -10.0, float("nan"), float("inf"), True, None):
                with self.subTest(price=bad_price):
                    with self.assertRaises(ValueError):
                        self.tracker.register_order_executed("RELIANCE", "BUY", 5, bad_price)

    def test_16_sqlite_rollback_leaves_in_memory_state_unchanged(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, product="I")

        orig_get_conn = self.tracker._get_connection

        class _FailingCommitConn:
            def __init__(self, real_conn):
                object.__setattr__(self, "_c", real_conn)

            def __getattr__(self, name):
                return getattr(object.__getattribute__(self, "_c"), name)

            def __setattr__(self, name, value):
                setattr(object.__getattribute__(self, "_c"), name, value)

            def cursor(self):
                real_cur = object.__getattribute__(self, "_c").cursor()

                class _Cur:
                    def __getattr__(self, name):
                        return getattr(real_cur, name)

                    def execute(self, sql, *args):
                        if sql.strip().upper() == "COMMIT":
                            raise sqlite3.OperationalError("simulated commit failure")
                        return real_cur.execute(sql, *args)

                return _Cur()

        with patch.object(self.tracker, "_get_connection", side_effect=lambda *a, **kw: _FailingCommitConn(orig_get_conn(*a, **kw))):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                with self.assertRaises(sqlite3.OperationalError):
                    self.tracker.register_order_executed("RELIANCE", "SELL", 4, 2550.0, product="I")

        # In-memory state must remain untouched after SQLite rollback
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 10)
        self.assertEqual(self.tracker.daily_realized_pnl, 0.0)

    def test_19_repeated_partial_sell_idempotency_limitation(self):
        """
        Documents actual limitation: without a unique fill_id/order_intent_id,
        two identical partial SELL calls reduce the position twice (4 + 4 = 8).
        """
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.tracker.register_order_executed("RELIANCE", "BUY", 10, 2500.0, product="I")
            self.tracker.register_order_executed("RELIANCE", "SELL", 4, 2510.0, product="I")
            self.tracker.register_order_executed("RELIANCE", "SELL", 4, 2510.0, product="I")
        self.assertEqual(self.tracker.open_positions["RELIANCE"]["qty"], 2)


if __name__ == "__main__":
    unittest.main()
