"""
Priority 3 Stage 12: Isolated tests for account-wise risk state isolation in
LiveRiskEngine and DailyRiskTracker.
Uses temporary SQLite databases only; never touches production databases.
"""

import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    OrderRiskRequest,
    RiskDecision,
)


def _make_isolated_engine(tmp_dir: str) -> LiveRiskEngine:
    cfg_path = os.path.join(tmp_dir, "config.json")
    with open(cfg_path, "w") as f:
        json.dump(
            {
                "capital": 1000000.0,
                "risk_pct": 1.0,
                "daily_loss_limit": 5000.0,
                "daily_profit_target": 15000.0,
                "max_consecutive_losses": 3,
                "max_open_trades": 5,
                "max_orders_per_day": 20,
                "total_exposure_limit_pct": 80.0,
                "sector_exposure_limit_pct": 30.0,
                "intraday_margin_pct": 20.0,
                "delivery_margin_pct": 100.0,
                "max_position_size_pct": 10.0,
                "kill_switch_active": False,
                "auto_trading_enabled": True,
            },
            f,
        )
    eng = LiveRiskEngine.__new__(LiveRiskEngine)
    from core.live_risk_engine import PositionSizer, RiskConfig
    import logging

    eng.config = RiskConfig(cfg_path)
    eng.tracker = DailyRiskTracker(db_path=os.path.join(tmp_dir, "risk.db"))
    for acc in ("PAYTM:CLIENT_A", "PAYTM:CLIENT_B"):
        eng.tracker.configure_account_drawdown(
            acc, enabled=False, updated_by="TEST_FIXTURE", reason="Stage 12 isolation fixture"
        )
    eng.sizer = PositionSizer(eng.config)
    eng.logger = logging.getLogger("TestLiveRiskEngineStage12")
    eng._get_available_margin_checked = MagicMock(return_value=(500000.0, None))
    return eng


class TestAccountRiskIsolationStage12(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="rahuul_stage12_")
        self._orig_live_inst = LiveRiskEngine._instance
        self._orig_tracker_inst = DailyRiskTracker._instance
        self.engine = _make_isolated_engine(self._tmpdir.name)
        self.tracker = self.engine.tracker
        self.acc_a = "PAYTM:CLIENT_A"
        self.acc_b = "PAYTM:CLIENT_B"

    def tearDown(self):
        LiveRiskEngine._instance = self._orig_live_inst
        DailyRiskTracker._instance = self._orig_tracker_inst
        self._tmpdir.cleanup()

    def test_01_02_03_independent_daily_pnl_and_open_positions_same_symbol(self):
        # Account A buys RELIANCE and closes with -5500 loss -> Account A halted, Account B unaffected
        intent_a1 = self.tracker.reserve_order_intent(
            "RELIANCE", "BUY", 10, 2500.0, product="I", account_id=self.acc_a, stop_loss=2450.0
        )
        self.tracker.confirm_order_submitted(intent_a1, "ORD_A1")
        fill_a1 = self.tracker.record_fill(intent_a1, 10, 2500.0)
        self.assertTrue(fill_a1.success)
        res_a1 = self.tracker.apply_fill_to_position(fill_a1.fill_id)
        self.assertTrue(res_a1.success)

        # Account B can simultaneously buy the SAME symbol RELIANCE without collision
        intent_b1 = self.tracker.reserve_order_intent(
            "RELIANCE", "BUY", 5, 2500.0, product="I", account_id=self.acc_b, stop_loss=2450.0
        )
        self.tracker.confirm_order_submitted(intent_b1, "ORD_B1")
        fill_b1 = self.tracker.record_fill(intent_b1, 5, 2500.0)
        self.assertTrue(fill_b1.success)
        res_b1 = self.tracker.apply_fill_to_position(fill_b1.fill_id)
        self.assertTrue(res_b1.success)

        # Verify independent open positions
        pos_a = self.tracker.get_account_open_positions(self.acc_a)
        pos_b = self.tracker.get_account_open_positions(self.acc_b)
        self.assertEqual(pos_a["RELIANCE"]["qty"], 10)
        self.assertEqual(pos_b["RELIANCE"]["qty"], 5)

        # Account A sells RELIANCE at 1950 (-5500 realized loss)
        intent_a2 = self.tracker.reserve_order_intent("RELIANCE", "SELL", 10, 1950.0, product="I", account_id=self.acc_a)
        self.tracker.confirm_order_submitted(intent_a2, "ORD_A2")
        fill_a2 = self.tracker.record_fill(intent_a2, 10, 1950.0)
        self.assertTrue(fill_a2.success)
        res_a2 = self.tracker.apply_fill_to_position(fill_a2.fill_id)
        self.assertTrue(res_a2.success)
        self.assertEqual(res_a2.realized_pnl, -5500.0)

        snap_a = self.tracker.get_snapshot(account_id=self.acc_a)
        snap_b = self.tracker.get_snapshot(account_id=self.acc_b)
        self.assertEqual(snap_a["daily_realized_pnl"], -5500.0)
        self.assertEqual(snap_b["daily_realized_pnl"], 0.0)
        self.assertEqual(snap_a["open_trade_count"], 0)
        self.assertEqual(snap_b["open_trade_count"], 1)

        # Account A blocked by daily loss limit; Account B still allowed to buy TCS
        res_a_buy = self.engine.validate_order(
            OrderRiskRequest(symbol="TCS", action="BUY", quantity=2, price=3500.0, stop_loss=3450.0, account_id=self.acc_a)
        )
        self.assertEqual(res_a_buy.decision, RiskDecision.REJECTED)
        self.assertTrue(any("Daily Loss Limit" in r for r in res_a_buy.reasons))

        res_b_buy = self.engine.validate_order(
            OrderRiskRequest(symbol="TCS", action="BUY", quantity=2, price=3500.0, stop_loss=3450.0, account_id=self.acc_b)
        )
        self.assertTrue(res_b_buy.is_approved)

    def test_04_daily_rollover_is_account_specific(self):
        with self.tracker._lock:
            st_a = self.tracker._get_or_init_account_daily_locked(self.acc_a)
            st_a["trade_date"] = "2026-12-10"
            st_a["daily_realized_pnl"] = -3000.0
            st_b = self.tracker._get_or_init_account_daily_locked(self.acc_b)
            st_b["trade_date"] = self.tracker._get_current_ist_date()
            st_b["daily_realized_pnl"] = 1200.0

        # Rolling over Account A resets ONLY Account A, leaving Account B untouched
        snap_a = self.tracker.get_snapshot(account_id=self.acc_a)
        snap_b = self.tracker.get_snapshot(account_id=self.acc_b)
        self.assertEqual(snap_a["daily_realized_pnl"], 0.0)
        self.assertEqual(snap_b["daily_realized_pnl"], 1200.0)

    def test_05_06_14_missing_or_primary_or_spoofed_account_id_fails_closed(self):
        for bad_acc in (None, "", "   ", "PRIMARY", "primary", "UNKNOWN"):
            with self.subTest(bad_acc=bad_acc):
                req = OrderRiskRequest(
                    symbol="RELIANCE", action="BUY", quantity=5, price=2500.0, stop_loss=2450.0, account_id=bad_acc
                )
                res = self.engine.validate_order(req)
                self.assertEqual(res.decision, RiskDecision.REJECTED)
                self.assertEqual(res.approved_quantity, 0)

        # Spoofed account_id when authenticated PaytmBroker is active must be rejected
        mock_bm = MagicMock()
        mock_broker = MagicMock()
        mock_broker.is_connected = True
        mock_broker.expected_client_id = "CLIENT_A"
        mock_bm.get_broker.return_value = mock_broker
        with patch("broker.broker_manager.BrokerManager", return_value=mock_bm):
            res_spoof = self.engine.validate_order(
                OrderRiskRequest(
                    symbol="RELIANCE", action="BUY", quantity=5, price=2500.0, stop_loss=2450.0, account_id=self.acc_b
                )
            )
            self.assertEqual(res_spoof.decision, RiskDecision.REJECTED)
            self.assertTrue(any("mismatch" in r.lower() for r in res_spoof.reasons))

    def test_07_legacy_primary_data_preserved_and_blocks_new_entries_until_reconciled(self):
        # Insert legacy unassigned PRIMARY open position directly into legacy table
        conn = self.tracker._get_connection()
        conn.execute(
            "INSERT INTO open_positions (symbol, trade_date, qty, entry_price, stop_loss, sector, product) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("SBIN", "2026-12-10", 10, 750.0, 730.0, "BANK", "I"),
        )
        conn.commit()
        conn.close()

        reloaded = DailyRiskTracker(db_path=self.tracker.db_path)
        self.engine.tracker = reloaded

        # Legacy SBIN is preserved in legacy open_positions, NOT assigned to Account A
        self.assertIn("SBIN", reloaded.open_positions)
        self.assertNotIn("SBIN", reloaded.get_account_open_positions(self.acc_a))

        # New entry for Account A is blocked until legacy PRIMARY position is reconciled
        res_new = self.engine.validate_order(
            OrderRiskRequest(symbol="TCS", action="BUY", quantity=2, price=3500.0, stop_loss=3450.0, account_id=self.acc_a)
        )
        self.assertEqual(res_new.decision, RiskDecision.REJECTED)
        self.assertTrue(any("PRIMARY" in r and "reconciliation" in r.lower() for r in res_new.reasons))

        # Verified protective exit on Account A's own position remains permitted
        reloaded._account_open_positions[self.acc_a] = {
            "INFY": {"qty": 10, "entry_price": 1500.0, "stop_loss": 1450.0, "sector": "IT", "product": "I"}
        }
        res_exit = self.engine.authorize_protective_exit(
            OrderRiskRequest(symbol="INFY", action="SELL", quantity=5, price=1480.0, account_id=self.acc_a)
        )
        self.assertTrue(res_exit.is_approved)

    def test_08_account_risk_state_survives_restart(self):
        intent_a = self.tracker.reserve_order_intent(
            "HDFCBANK", "BUY", 10, 1600.0, product="I", account_id=self.acc_a, stop_loss=1560.0
        )
        self.tracker.confirm_order_submitted(intent_a, "ORD_RST_1")
        fill_a = self.tracker.record_fill(intent_a, 10, 1600.0)
        self.assertTrue(fill_a.success)
        self.tracker.apply_fill_to_position(fill_a.fill_id)

        # Simulate restart by creating a new DailyRiskTracker on the same SQLite DB
        restarted = DailyRiskTracker(db_path=self.tracker.db_path)
        pos_a = restarted.get_account_open_positions(self.acc_a)
        pos_b = restarted.get_account_open_positions(self.acc_b)
        self.assertEqual(pos_a["HDFCBANK"]["qty"], 10)
        self.assertEqual(pos_b, {})

    def test_09_10_11_concurrent_account_reservations_and_account_scoped_locks(self):
        # Account A lock does not block Account B for identical symbol/action/qty/price
        tok_a = self.tracker.lock_order("RELIANCE", "BUY", 10, 2500.0, account_id=self.acc_a)
        self.assertTrue(self.tracker.is_duplicate("RELIANCE", "BUY", 10, 2500.0, account_id=self.acc_a))
        self.assertFalse(self.tracker.is_duplicate("RELIANCE", "BUY", 10, 2500.0, account_id=self.acc_b))
        tok_b = self.tracker.lock_order("RELIANCE", "BUY", 10, 2500.0, account_id=self.acc_b)
        self.tracker.release_order_lock(tok_a)
        self.tracker.release_order_lock(tok_b)

        # Concurrent durable reservations across two accounts for the same symbol succeed independently
        results = {}
        errors = []

        def _reserve(acc, sym):
            try:
                results[acc] = self.tracker.reserve_order_intent(sym, "BUY", 5, 1500.0, account_id=acc)
            except Exception as exc:
                errors.append((acc, exc))

        t1 = threading.Thread(target=_reserve, args=(self.acc_a, "INFY"))
        t2 = threading.Thread(target=_reserve, args=(self.acc_b, "INFY"))
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertIn(self.acc_a, results)
        self.assertIn(self.acc_b, results)
        self.assertEqual(self.tracker.get_pending_order(results[self.acc_a])["account_id"], self.acc_a)
        self.assertEqual(self.tracker.get_pending_order(results[self.acc_b])["account_id"], self.acc_b)


if __name__ == "__main__":
    unittest.main()
