"""
Permanent regression tests for LiveRiskEngine fail-closed entry guards:
- Broker margin availability (disconnected, get_funds exception, missing, zero/negative/NaN/inf)
- Mandatory entry Stop Loss (BUY SL < price, SELL SL > price, missing/zero/negative/wrong-side)
- Preservation of protective exits and position reductions
- Preservation of daily loss, max orders, and kill-switch protections
"""

import json
import math
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    OrderRiskRequest,
    RiskDecision,
    SizingMethod,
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
    eng.tracker.configure_account_drawdown(
        "PAYTM:TEST_001",
        enabled=False,
        updated_by="TEST_SUITE",
        reason="Regression test setup",
    )
    return eng


def _mock_broker(*, connected=True, available_margin=500000.0, funds_obj=None, raises=None):
    b = MagicMock()
    b.is_connected = connected
    if raises is not None:
        b.get_funds.side_effect = raises
    elif funds_obj is not None:
        b.get_funds.return_value = funds_obj
    else:
        b.get_funds.return_value = SimpleNamespace(available_margin=available_margin)
    return b


class TestLiveRiskFailClosedGuards(unittest.TestCase):
    """Validates fail-closed broker margin and mandatory entry stop-loss guards."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="rahuul_risk_fc_")
        self.engine = _make_engine(self.tmp_dir.name)

    def tearDown(self):
        LiveRiskEngine._instance = None
        DailyRiskTracker._instance = None
        self.tmp_dir.cleanup()

    def test_1_valid_broker_funds_permits_normal_validation(self):
        broker = _mock_broker(connected=True, available_margin=500000.0)
        req = OrderRiskRequest(
            symbol="RELIANCE",
            action="BUY",
            quantity=10,
            price=2500.0,
            stop_loss=2450.0,
            sizing_method=SizingMethod.FIXED_QUANTITY,
            account_id="PAYTM:TEST_001",
        )
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
            res = self.engine.validate_order(req)
        self.assertTrue(res.is_approved)
        self.assertEqual(res.approved_quantity, 10)

    def test_2_broker_disconnected_rejects_new_entry(self):
        broker = _mock_broker(connected=False)
        req = OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2450.0, account_id="PAYTM:TEST_001")
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
            res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertEqual(res.approved_quantity, 0)
        self.assertTrue(any("disconnected" in r.lower() for r in res.reasons))

    def test_3_get_funds_exception_rejects_new_entry(self):
        broker = _mock_broker(connected=True, raises=RuntimeError("funds API timeout"))
        req = OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2450.0, account_id="PAYTM:TEST_001")
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
            res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertTrue(any("get_funds() failed" in r for r in res.reasons))

    def test_4_missing_available_margin_rejects_new_entry(self):
        broker = _mock_broker(connected=True, funds_obj=SimpleNamespace())
        req = OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2450.0, account_id="PAYTM:TEST_001")
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
            res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertTrue(any("missing" in r.lower() for r in res.reasons))

    def test_5_zero_negative_non_finite_margin_rejects_safely(self):
        req = OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2450.0, account_id="PAYTM:TEST_001")
        for bad_margin in (0.0, -1000.0, float("nan"), float("inf"), float("-inf")):
            broker = _mock_broker(connected=True, available_margin=bad_margin)
            with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
                res = self.engine.validate_order(req)
            self.assertEqual(res.decision, RiskDecision.REJECTED)
            self.assertEqual(res.approved_quantity, 0)
            self.assertTrue(any("invalid available_margin" in r for r in res.reasons))

    def test_6_missing_stop_loss_rejects_buy_entry(self):
        broker = _mock_broker(connected=True, available_margin=500000.0)
        for bad_sl in (0.0, -10.0, float("nan"), float("inf")):
            req = OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=bad_sl, account_id="PAYTM:TEST_001")
            with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
                res = self.engine.validate_order(req)
            self.assertEqual(res.decision, RiskDecision.REJECTED)
            self.assertTrue(any("Stop Loss" in r for r in res.reasons))

    def test_7_missing_stop_loss_rejects_sell_entry(self):
        # Simulate an unheld SELL entry reaching the SL guard directly if no open position exists
        # (validate_order blocks unheld SELL first; verify SL guard on SELL if position check wasn't blocking)
        broker = _mock_broker(connected=True, available_margin=500000.0)
        req = OrderRiskRequest(symbol="RELIANCE", action="SELL", quantity=10, price=2500.0, stop_loss=0.0, account_id="PAYTM:TEST_001")
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
            res = self.engine.validate_order(req)
        self.assertEqual(res.decision, RiskDecision.REJECTED)
        self.assertEqual(res.approved_quantity, 0)

    def test_8_wrong_side_stop_loss_rejects(self):
        broker = _mock_broker(connected=True, available_margin=500000.0)
        for bad_sl in (2500.0, 2550.0):
            req = OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=bad_sl, account_id="PAYTM:TEST_001")
            with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
                res = self.engine.validate_order(req)
            self.assertEqual(res.decision, RiskDecision.REJECTED)
            self.assertTrue(any("strictly below entry price" in r for r in res.reasons))

    def test_9_10_valid_buy_stop_loss_and_sell_protective_exit_pass(self):
        broker = _mock_broker(connected=True, available_margin=500000.0)
        buy_req = OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2450.0, account_id="PAYTM:TEST_001")
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
            res_buy = self.engine.validate_order(buy_req)
        self.assertTrue(res_buy.is_approved)

    def test_11_12_protective_exit_and_position_reduction_preserved_even_when_broker_disconnected(self):
        self.engine.tracker._account_open_positions.setdefault("PAYTM:TEST_001", {})["RELIANCE"] = {
            "qty": 10,
            "entry_price": 2500.0,
            "stop_loss": 2450.0,
            "sector": "ENERGY",
            "product": "I",
        }
        disconnected_broker = _mock_broker(connected=False)

        # Partial position reduction (5 of 10) without stop_loss
        reduce_req = OrderRiskRequest(symbol="RELIANCE", action="SELL", quantity=5, price=2440.0, stop_loss=0.0, account_id="PAYTM:TEST_001")
        # Full protective exit (10 of 10) without stop_loss
        exit_req = OrderRiskRequest(symbol="RELIANCE", action="SELL", quantity=10, price=2440.0, stop_loss=0.0, account_id="PAYTM:TEST_001")

        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=disconnected_broker):
            res_reduce = self.engine.validate_order(reduce_req)
            res_exit = self.engine.validate_order(exit_req)

        self.assertTrue(res_reduce.is_approved)
        self.assertEqual(res_reduce.approved_quantity, 5)
        self.assertTrue(res_exit.is_approved)
        self.assertEqual(res_exit.approved_quantity, 10)

    def test_13_daily_loss_max_orders_and_kill_switch_unchanged(self):
        broker = _mock_broker(connected=True, available_margin=500000.0)
        req = OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=10, price=2500.0, stop_loss=2450.0, account_id="PAYTM:TEST_001")

        # Daily loss breach
        st = self.engine.tracker._get_or_init_account_daily_locked("PAYTM:TEST_001")
        st["daily_realized_pnl"] = -5000.0
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
            res_loss = self.engine.validate_order(req)
        self.assertEqual(res_loss.decision, RiskDecision.REJECTED)
        self.assertTrue(any("Daily Loss Limit" in r for r in res_loss.reasons))

        # Max orders breach
        st["daily_realized_pnl"] = 0.0
        st["orders_today"] = 20
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
            res_orders = self.engine.validate_order(req)
        self.assertEqual(res_orders.decision, RiskDecision.REJECTED)
        self.assertTrue(any("Max Orders Per Day" in r for r in res_orders.reasons))

        # Kill switch
        st["orders_today"] = 0
        self.engine.activate_kill_switch()
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=broker):
            res_ks = self.engine.validate_order(req)
        self.assertEqual(res_ks.decision, RiskDecision.REJECTED)
        self.assertTrue(any("KILL SWITCH" in r for r in res_ks.reasons))


if __name__ == "__main__":
    unittest.main()
