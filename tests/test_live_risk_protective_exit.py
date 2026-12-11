"""
Permanent regression tests for Phase 1 Protective Exit Authorization Foundation
in core/live_risk_engine.py.
"""

import json
import os
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    OrderDispatchBlockedError,
    OrderRiskRequest,
    RiskDecision,
)


def _make_engine(tmp_dir: str) -> LiveRiskEngine:
    LiveRiskEngine._instance = None
    DailyRiskTracker._instance = None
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
    eng = LiveRiskEngine(config_path=cfg_path)
    eng.tracker = DailyRiskTracker(db_path=os.path.join(tmp_dir, "risk.db"))
    return eng


class TestLiveRiskProtectiveExit(unittest.TestCase):
    """Validates authorize_protective_exit() and protective_exit_dispatch_guard()."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="rahuul_prot_exit_")
        self.engine = _make_engine(self.tmp_dir.name)
        self.account_id = "PAYTM:TEST_PROT_01"
        self.engine.tracker._account_open_positions[self.account_id] = {
            "RELIANCE": {
                "qty": 10,
                "entry_price": 2500.0,
                "stop_loss": 2450.0,
                "sector": "ENERGY",
                "product": "I",
            }
        }

    def tearDown(self):
        LiveRiskEngine._instance = None
        DailyRiskTracker._instance = None
        self.tmp_dir.cleanup()

    def test_1_partial_sell_reduction_permitted(self):
        req = OrderRiskRequest(symbol="RELIANCE", action="SELL", quantity=4, price=2480.0, account_id=self.account_id)
        res = self.engine.authorize_protective_exit(req)
        self.assertTrue(res.is_approved)
        self.assertEqual(res.approved_quantity, 4)

    def test_2_sell_exceeding_confirmed_long_qty_rejected(self):
        req = OrderRiskRequest(symbol="RELIANCE", action="SELL", quantity=11, price=2480.0, account_id=self.account_id)
        res = self.engine.authorize_protective_exit(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertEqual(res.approved_quantity, 0)
        self.assertTrue(any("overselling" in r.lower() for r in res.reasons))

    def test_3_pending_sell_reservation_prevents_duplicate_reduction(self):
        # Reserve 7 shares via durable pending order intent
        self.engine.reserve_order_intent(
            symbol="RELIANCE",
            action="SELL",
            quantity=7,
            price=2480.0,
            order_type="MARKET",
            product="I",
            account_id=self.account_id,
        )
        # Only 3 shares remain available; requesting 4 must be rejected
        req = OrderRiskRequest(symbol="RELIANCE", action="SELL", quantity=4, price=2480.0, account_id=self.account_id)
        res = self.engine.authorize_protective_exit(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertTrue(any("available 3" in r for r in res.reasons))

        # Requesting 3 shares succeeds
        req_ok = OrderRiskRequest(symbol="RELIANCE", action="SELL", quantity=3, price=2480.0, account_id=self.account_id)
        res_ok = self.engine.authorize_protective_exit(req_ok)
        self.assertTrue(res_ok.is_approved)

    def test_4_5_6_kill_switch_blocks_new_exposure_but_permits_protective_exit_without_reenabling_auto(self):
        self.engine.activate_kill_switch()
        self.assertTrue(self.engine.tracker.kill_switch)
        self.assertFalse(self.engine.tracker.auto_trading)

        # New BUY remains blocked
        res_buy = self.engine.validate_order(
            OrderRiskRequest(symbol="TCS", action="BUY", quantity=5, price=3500.0, stop_loss=3450.0, account_id=self.account_id)
        )
        self.assertEqual(res_buy.decision, RiskDecision.REJECTED)

        # New unheld SELL remains blocked
        res_unheld_sell = self.engine.authorize_protective_exit(
            OrderRiskRequest(symbol="TCS", action="SELL", quantity=5, price=3500.0, account_id=self.account_id)
        )
        self.assertEqual(res_unheld_sell.decision, RiskDecision.REJECTED)

        # Valid protective SELL reduction on RELIANCE is authorized during Kill Switch
        res_exit = self.engine.authorize_protective_exit(
            OrderRiskRequest(symbol="RELIANCE", action="SELL", quantity=10, price=2440.0, account_id=self.account_id)
        )
        self.assertTrue(res_exit.is_approved)
        self.assertEqual(res_exit.approved_quantity, 10)

        # Dispatch guard permits protective exit while regular order_dispatch_guard still blocks
        lock_token = self.engine.tracker.lock_order("RELIANCE", "SELL", 10, 2440.0, account_id=self.account_id)
        try:
            with self.assertRaises(OrderDispatchBlockedError):
                with self.engine.order_dispatch_guard(lock_token):
                    pass

            dispatched = []
            with self.engine.protective_exit_dispatch_guard(lock_token, "RELIANCE", 10):
                dispatched.append("RELIANCE")
            self.assertEqual(dispatched, ["RELIANCE"])
        finally:
            self.engine.tracker.release_order_lock(lock_token)

        # Kill switch remains active and auto_trading remains disabled
        self.assertTrue(self.engine.tracker.kill_switch)
        self.assertFalse(self.engine.tracker.auto_trading)

    def test_7_missing_position_rejected(self):
        req = OrderRiskRequest(symbol="INFY", action="SELL", quantity=5, price=1500.0, account_id=self.account_id)
        res = self.engine.authorize_protective_exit(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertTrue(any("no confirmed long position" in r.lower() for r in res.reasons))

    def test_8_9_buy_not_treated_as_short_cover_protective_exit(self):
        req = OrderRiskRequest(symbol="INFY", action="BUY", quantity=5, price=1500.0, account_id=self.account_id)
        res = self.engine.authorize_protective_exit(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertTrue(any("not a supported risk-reducing exit" in r.lower() for r in res.reasons))

    def test_10_concurrent_kill_switch_activation_serialized_with_protective_exit_guard(self):
        lock_token = self.engine.tracker.lock_order("RELIANCE", "SELL", 5, 2440.0, account_id=self.account_id)
        entered = threading.Event()
        release = threading.Event()
        ks_done = threading.Event()

        def _dispatch_worker():
            with self.engine.protective_exit_dispatch_guard(lock_token, "RELIANCE", 5):
                entered.set()
                release.wait(timeout=2.0)

        def _ks_worker():
            self.engine.activate_kill_switch()
            ks_done.set()

        t_disp = threading.Thread(target=_dispatch_worker)
        t_disp.start()
        self.assertTrue(entered.wait(timeout=2.0))

        t_ks = threading.Thread(target=_ks_worker)
        t_ks.start()
        # While protective_exit_dispatch_guard holds _dispatch_gate, activate_kill_switch must block
        self.assertFalse(ks_done.wait(timeout=0.1))

        release.set()
        t_disp.join(timeout=2.0)
        t_ks.join(timeout=2.0)
        self.assertTrue(ks_done.is_set())
        self.assertTrue(self.engine.tracker.kill_switch)
        self.engine.tracker.release_order_lock(lock_token)


if __name__ == "__main__":
    unittest.main()
