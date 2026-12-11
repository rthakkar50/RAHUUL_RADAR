"""
Permanent regression tests for Phase 2 PaytmOrderEngine.execute_protective_exit().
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

from broker.base.base_broker import OrderType
from broker.paytm.paytm_broker import BrokerQuote, OrderPlacementError, PaytmBroker
from core.live_risk_engine import DailyRiskTracker, LiveRiskEngine
from core.paytm_order_engine import PaytmOrderEngine


class TestPaytmOrderEngineProtectiveExit(unittest.TestCase):
    """Validates guarded protective exit execution, atomic reservation, and Kill Switch safety."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="rahuul_poe_exit_")
        self._orig_re = LiveRiskEngine._instance
        self._orig_tr = DailyRiskTracker._instance

        LiveRiskEngine._instance = None
        DailyRiskTracker._instance = None

        cfg_path = os.path.join(self.tmp_dir.name, "config.json")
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

        self.risk_engine = LiveRiskEngine(config_path=cfg_path)
        self.risk_engine.tracker = DailyRiskTracker(db_path=os.path.join(self.tmp_dir.name, "risk.db"))
        self.risk_engine.tracker.configure_account_drawdown(
            "PAYTM:TEST_CLIENT_01", enabled=False, updated_by="TEST_FIXTURE", reason="Non-drawdown unit test fixture"
        )
        LiveRiskEngine._instance = self.risk_engine
        DailyRiskTracker._instance = self.risk_engine.tracker

        # Seed confirmed long position (10 shares RELIANCE)
        self.risk_engine.tracker._account_open_positions["PAYTM:TEST_CLIENT_01"] = {
            "RELIANCE": {
                "qty": 10,
                "entry_price": 2500.0,
                "stop_loss": 2450.0,
                "sector": "ENERGY",
                "product": "I",
            }
        }

        self.mock_broker = MagicMock(spec=PaytmBroker)
        self.mock_broker.is_connected = True
        self.mock_broker.expected_client_id = "TEST_CLIENT_01"
        self.mock_broker.get_funds.return_value = SimpleNamespace(available_margin=500000.0)
        self.mock_broker.get_verified_quote.return_value = BrokerQuote(
            price=2480.0,
            source="LIVE",
            timestamp="2026-11-27T11:00:00+05:30",
            is_stale=False,
            staleness_seconds=1.0,
            is_live_verified=True,
            reason="Fresh live quote",
        )
        self.mock_broker.place_order.return_value = "ORD-EXIT-1001"

        from broker.broker_manager import BrokerManager
        self._orig_broker = BrokerManager().active_broker
        BrokerManager().active_broker = self.mock_broker

        self.engine = PaytmOrderEngine(
            broker=self.mock_broker,
            db_path=os.path.join(self.tmp_dir.name, "audit.db"),
        )

    def tearDown(self):
        from broker.broker_manager import BrokerManager
        BrokerManager().active_broker = self._orig_broker
        LiveRiskEngine._instance = self._orig_re
        DailyRiskTracker._instance = self._orig_tr
        self.tmp_dir.cleanup()

    def test_1_valid_partial_long_sell_exit(self):
        res = self.engine.execute_protective_exit("RELIANCE", 4, "MARKET", product="I", exchange="NSE")
        self.assertTrue(res["success"])
        self.assertEqual(res["order_id"], "ORD-EXIT-1001")
        self.assertEqual(res["status"], "SUBMITTED")
        self.assertEqual(res["quantity"], 4)
        self.assertEqual(res["action"], "SELL")
        self.assertEqual(res["product"], "I")
        self.assertEqual(res["exchange"], "NSE")
        self.mock_broker.place_order.assert_called_once_with(
            symbol="RELIANCE",
            qty=4,
            order_type=OrderType.MARKET,
            price=0.0,
            trigger_price=0.0,
            action="SELL",
            product="I",
            exchange="NSE",
        )
        intent = self.risk_engine.get_pending_order(res["order_intent_id"])
        self.assertEqual(intent["status"], "SUBMITTED")
        self.assertEqual(intent["order_no"], "ORD-EXIT-1001")
        self.assertEqual(intent["exchange"], "NSE")

    def test_2_valid_full_long_sell_exit(self):
        res = self.engine.execute_protective_exit("RELIANCE", 10, "LIMIT", price=2485.0, product="C", exchange="BSE")
        self.assertTrue(res["success"])
        self.assertEqual(res["quantity"], 10)
        self.assertEqual(res["product"], "C")
        self.assertEqual(res["exchange"], "BSE")
        self.mock_broker.place_order.assert_called_once_with(
            symbol="RELIANCE",
            qty=10,
            order_type=OrderType.LIMIT,
            price=2485.0,
            trigger_price=0.0,
            action="SELL",
            product="C",
            exchange="BSE",
        )
        intent = self.risk_engine.get_pending_order(res["order_intent_id"])
        self.assertEqual(intent["exchange"], "BSE")

    def test_3_exit_exceeding_available_quantity_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self.engine.execute_protective_exit("RELIANCE", 11, "MARKET")
        self.assertIn("RISK_REJECTED", str(ctx.exception))
        self.mock_broker.place_order.assert_not_called()

    def test_4_duplicate_exit_request_rejected_via_lock(self):
        token = self.risk_engine.tracker.lock_order("RELIANCE", "SELL", 5, 0.0)
        try:
            with self.assertRaises(RuntimeError) as ctx:
                self.engine.execute_protective_exit("RELIANCE", 5, "MARKET")
            self.assertIn("RISK_LOCK_ERROR", str(ctx.exception))
            self.mock_broker.place_order.assert_not_called()
        finally:
            self.risk_engine.tracker.release_order_lock(token)

    def test_5_pending_sell_reservation_blocks_oversell(self):
        self.risk_engine.reserve_order_intent(
            "RELIANCE", "SELL", 7, 0.0, "MARKET", "I", account_id="PAYTM:TEST_CLIENT_01"
        )
        with self.assertRaises(ValueError) as ctx:
            self.engine.execute_protective_exit("RELIANCE", 4, "MARKET")
        self.assertIn("RISK_REJECTED", str(ctx.exception))
        self.mock_broker.place_order.assert_not_called()

    def test_6_missing_confirmed_position_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self.engine.execute_protective_exit("INFY", 5, "MARKET")
        self.assertIn("RISK_REJECTED", str(ctx.exception))
        self.mock_broker.place_order.assert_not_called()

    def test_7_invalid_reference_price_rejected(self):
        self.mock_broker.get_verified_quote.return_value = BrokerQuote(
            price=0.0,
            source="UNKNOWN",
            timestamp=None,
            is_stale=True,
            staleness_seconds=None,
            is_live_verified=False,
            reason="Invalid price",
        )
        with self.assertRaises(OrderPlacementError):
            self.engine.execute_protective_exit("RELIANCE", 4, "MARKET")
        self.mock_broker.place_order.assert_not_called()

    def test_8_9_10_11_broker_rejection_and_exception_release_lock_and_mark_intent(self):
        # Broker rejection marks intent REJECTED and releases dedup lock
        self.mock_broker.place_order.side_effect = OrderPlacementError("Exchange rejected")
        with self.assertRaises(OrderPlacementError):
            self.engine.execute_protective_exit("RELIANCE", 4, "MARKET")
        self.assertFalse(self.risk_engine.tracker.is_duplicate("RELIANCE", "SELL", 4, 0.0))
        intents = self.risk_engine.get_active_pending_orders("RELIANCE")
        self.assertEqual(len(intents), 0)

        # Ambiguous exception marks intent UNKNOWN for reconciliation and releases dedup lock
        self.mock_broker.place_order.side_effect = TimeoutError("socket read timeout")
        with self.assertRaises(TimeoutError):
            self.engine.execute_protective_exit("RELIANCE", 3, "MARKET")
        self.assertFalse(self.risk_engine.tracker.is_duplicate("RELIANCE", "SELL", 3, 0.0))
        active = self.risk_engine.get_active_pending_orders("RELIANCE")
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["status"], "UNKNOWN")
        self.assertEqual(active[0]["reconciliation_state"], "PENDING_RECONCILIATION")

    def test_12_13_14_kill_switch_active_permits_protective_exit_blocks_entries(self):
        self.risk_engine.activate_kill_switch()
        self.assertTrue(self.risk_engine.tracker.kill_switch)
        self.assertFalse(self.risk_engine.tracker.auto_trading)

        # Protective exit succeeds without resetting kill_switch or auto_trading
        res = self.engine.execute_protective_exit("RELIANCE", 5, "MARKET")
        self.assertTrue(res["success"])
        self.assertTrue(self.risk_engine.tracker.kill_switch)
        self.assertFalse(self.risk_engine.tracker.auto_trading)

        # New BUY entry remains blocked
        with self.assertRaises(ValueError) as ctx_buy:
            self.engine.execute_live_order("TCS", "BUY", 5, "MARKET", stop_loss=3400.0)
        self.assertIn("RISK_REJECTED", str(ctx_buy.exception))

        # Unheld SELL remains blocked
        with self.assertRaises(ValueError) as ctx_sell:
            self.engine.execute_protective_exit("TCS", 5, "MARKET")
        self.assertIn("RISK_REJECTED", str(ctx_sell.exception))

    def test_15_concurrent_exit_requests_cannot_oversell_same_quantity(self):
        results = []
        errors = []
        barrier = threading.Barrier(2)

        def _worker():
            barrier.wait(timeout=2.0)
            try:
                results.append(self.engine.execute_protective_exit("RELIANCE", 6, "MARKET"))
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=_worker)
        t2 = threading.Thread(target=_worker)
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.mock_broker.place_order.call_count, 1)

    def test_16_concurrent_kill_switch_activation_serialized(self):
        entered = threading.Event()
        release = threading.Event()
        ks_done = threading.Event()

        def _slow_place_order(*args, **kwargs):
            entered.set()
            release.wait(timeout=2.0)
            return "ORD-CONC-1"

        self.mock_broker.place_order.side_effect = _slow_place_order

        exit_res = []
        t_exit = threading.Thread(target=lambda: exit_res.append(self.engine.execute_protective_exit("RELIANCE", 4, "MARKET")))
        t_exit.start()
        self.assertTrue(entered.wait(timeout=2.0))

        t_ks = threading.Thread(target=lambda: (self.risk_engine.activate_kill_switch(), ks_done.set()))
        t_ks.start()
        self.assertFalse(ks_done.wait(timeout=0.1))

        release.set()
        t_exit.join(timeout=3.0)
        t_ks.join(timeout=3.0)
        self.assertTrue(ks_done.is_set())
        self.assertTrue(exit_res[0]["success"])
        self.assertTrue(self.risk_engine.tracker.kill_switch)

    def test_17_existing_entry_execution_behavior_unchanged(self):
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=self.mock_broker):
            self.mock_broker.get_verified_quote.return_value = BrokerQuote(
                price=3500.0,
                source="LIVE",
                timestamp="2026-11-27T11:00:00+05:30",
                is_stale=False,
                staleness_seconds=1.0,
                is_live_verified=True,
                reason="Fresh live quote",
            )
            self.mock_broker.place_order.return_value = "ORD-BUY-2001"
            res = self.engine.execute_live_order("TCS", "BUY", 2, "MARKET", stop_loss=3450.0)
        self.assertTrue(res["success"])
        self.assertEqual(res["order_id"], "ORD-BUY-2001")
        self.assertEqual(res["action"], "BUY")

    def test_18_legacy_call_omitting_exchange_defaults_to_nse(self):
        res = self.engine.execute_protective_exit("RELIANCE", 4, "MARKET", product="I")
        self.assertTrue(res["success"])
        self.assertEqual(res["exchange"], "NSE")
        self.mock_broker.place_order.assert_called_once_with(
            symbol="RELIANCE",
            qty=4,
            order_type=OrderType.MARKET,
            price=0.0,
            trigger_price=0.0,
            action="SELL",
            product="I",
            exchange="NSE",
        )
        intent = self.risk_engine.get_pending_order(res["order_intent_id"])
        self.assertEqual(intent["exchange"], "NSE")

    def test_19_invalid_exchange_rejected_before_broker_dispatch(self):
        for bad_exch in ("MCX", "NFO", "NASDAQ"):
            with self.subTest(exchange=bad_exch):
                with self.assertRaises(OrderPlacementError):
                    self.engine.execute_protective_exit(
                        "RELIANCE", 4, "MARKET", product="I", exchange=bad_exch
                    )
        self.mock_broker.place_order.assert_not_called()

    def test_20_live_order_exchange_and_symbol_routing_matrix(self):
        cases = [
            ("WIPRO.NS", None, "WIPRO", "NSE"),
            ("TECHM.BO", None, "TECHM", "BSE"),
            ("TCS.NS", "NSE", "TCS", "NSE"),
            ("MARUTI.BO", "BSE", "MARUTI", "BSE"),
            ("INFY", None, "INFY", "NSE"),
        ]
        with patch("broker.paytm.paytm_broker.PaytmBroker", return_value=self.mock_broker):
            for idx, (sym, explicit_exch, exp_sym, exp_exch) in enumerate(cases, start=1):
                with self.subTest(symbol=sym, exchange=explicit_exch):
                    self.mock_broker.place_order.reset_mock()
                    self.mock_broker.place_order.return_value = f"ORD-ROUTE-{idx}"
                    res = self.engine.execute_live_order(
                        sym,
                        "BUY",
                        1,
                        "LIMIT",
                        price=100.0 + idx,
                        stop_loss=90.0 + idx,
                        exchange=explicit_exch,
                    )
                    self.assertTrue(res["success"])
                    self.assertEqual(res["symbol"], exp_sym)
                    self.assertEqual(res["exchange"], exp_exch)
                    self.assertEqual(self.mock_broker.place_order.call_args.kwargs["symbol"], exp_sym)
                    self.assertEqual(self.mock_broker.place_order.call_args.kwargs["exchange"], exp_exch)
                    intent = self.risk_engine.get_pending_order(res["order_intent_id"])
                    self.assertEqual(intent["exchange"], exp_exch)
                    audits = self.engine.get_audit_logs(limit=1)
                    self.assertEqual(audits[0]["request"]["exchange"], exp_exch)

    def test_21_live_order_conflicting_symbol_suffix_and_exchange_rejected(self):
        for sym, exch in (("RELIANCE.NS", "BSE"), ("RELIANCE.BO", "NSE")):
            with self.subTest(symbol=sym, exchange=exch):
                with self.assertRaises(OrderPlacementError):
                    self.engine.execute_live_order(
                        sym, "BUY", 1, "LIMIT", price=100.0, stop_loss=90.0, exchange=exch
                    )
        self.mock_broker.place_order.assert_not_called()

    def test_22_live_order_ambiguous_db_confirm_false_returns_unknown_and_blocks_dup(self):
        self.mock_broker.place_order.return_value = "ORD-CONF-FALSE-1"
        with (
            patch("broker.paytm.paytm_broker.PaytmBroker", return_value=self.mock_broker),
            patch.object(self.risk_engine.tracker, "confirm_order_submitted", return_value=False),
        ):
            res = self.engine.execute_live_order(
                "SBIN.NS", "BUY", 2, "LIMIT", price=500.0, stop_loss=480.0
            )
        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "UNKNOWN")
        self.assertEqual(res["reconciliation_state"], "PENDING_RECONCILIATION")
        self.assertEqual(res["order_id"], "ORD-CONF-FALSE-1")
        intent = self.risk_engine.get_pending_order(res["order_intent_id"])
        self.assertEqual(intent["status"], "UNKNOWN")
        self.assertEqual(intent["reconciliation_state"], "PENDING_RECONCILIATION")

        # Repeated identical call must be blocked and must not place a duplicate broker order
        self.mock_broker.place_order.reset_mock()
        with (
            patch("broker.paytm.paytm_broker.PaytmBroker", return_value=self.mock_broker),
            self.assertRaises(ValueError),
        ):
            self.engine.execute_live_order(
                "SBIN.NS", "BUY", 2, "LIMIT", price=500.0, stop_loss=480.0
            )
        self.mock_broker.place_order.assert_not_called()

    def test_23_live_order_ambiguous_db_confirm_exception_returns_unknown(self):
        self.mock_broker.place_order.return_value = "ORD-CONF-EXC-1"
        with (
            patch("broker.paytm.paytm_broker.PaytmBroker", return_value=self.mock_broker),
            patch.object(
                self.risk_engine.tracker, "confirm_order_submitted", side_effect=RuntimeError("db write failed")
            ),
        ):
            res = self.engine.execute_live_order(
                "HDFCBANK.BO", "BUY", 1, "LIMIT", price=1500.0, stop_loss=1450.0
            )
        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "UNKNOWN")
        self.assertEqual(res["reconciliation_state"], "PENDING_RECONCILIATION")
        self.assertEqual(res["order_id"], "ORD-CONF-EXC-1")
        self.assertEqual(res["exchange"], "BSE")


if __name__ == "__main__":
    unittest.main()
