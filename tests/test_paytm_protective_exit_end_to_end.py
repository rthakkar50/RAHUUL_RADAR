"""
Phase 4 End-to-End Paytm Protective Exit Validation.

Exercises the REAL integrated stack:
  PaytmBroker.square_off()
    -> PaytmBroker.get_positions()
    -> PaytmOrderEngine.execute_protective_exit()
    -> LiveRiskEngine.authorize_protective_exit()
    -> DailyRiskTracker.reserve_order_intent()
    -> LiveRiskEngine.protective_exit_dispatch_guard()
    -> PaytmBroker.place_order()
    -> DailyRiskTracker.confirm_order_submitted() / reconciliation

Only lowest-level external HTTP boundaries (requests.get / requests.post) and
market-data provider security_id/quote lookups are mocked.
"""

import json
import os
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from broker.paytm.paytm_broker import BrokerQuote, PaytmBroker
from core.live_risk_engine import DailyRiskTracker, LiveRiskEngine, OrderRiskRequest
from core.paytm_order_engine import PaytmOrderEngine


def _http_resp(status_code: int, body: dict):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = {"content-type": "application/json"}
    resp.content = json.dumps(body).encode("utf-8")
    resp.text = json.dumps(body)
    resp.json.return_value = body
    return resp


class TestPaytmProtectiveExitEndToEnd(unittest.TestCase):
    """End-to-end verification of real PaytmBroker -> PaytmOrderEngine -> LiveRiskEngine."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="rahuul_p4_e2e_")
        self._orig_re = LiveRiskEngine._instance
        self._orig_tr = DailyRiskTracker._instance
        self._orig_cache_env = os.environ.get("RAHUUL_YAHOO_CACHE_DIR")
        os.environ["RAHUUL_YAHOO_CACHE_DIR"] = self.tmp_dir.name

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
        LiveRiskEngine._instance = self.risk_engine
        DailyRiskTracker._instance = self.risk_engine.tracker

        env_patch = patch.dict(os.environ, {
            "PAYTM_API_KEY": "synthetic_test_paytm_key",
            "PAYTM_API_SECRET": "synthetic_test_paytm_secret",
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)

        from broker.broker_manager import BrokerManager
        self._orig_active_broker = BrokerManager().active_broker
        # Real PaytmBroker with mocked lowest-level _data_provider lookup/quote
        self.broker = PaytmBroker()
        self.broker.is_connected = True
        self.broker.expected_client_id = "TEST_CLIENT_001"
        self.broker.client_id = "TEST_CLIENT_001"
        BrokerManager().active_broker = self.broker
        self.broker._headers = {"x-jwt-token": "test-only-token", "Content-Type": "application/json"}
        from datetime import datetime, timezone, timedelta
        ist_now = datetime.now(timezone(timedelta(hours=5, minutes=30))).isoformat()
        mock_dp = MagicMock()
        mock_dp._get_security_id.return_value = "2885"
        self.broker._data_provider = mock_dp
        self.broker.get_verified_quote = MagicMock(
            return_value=BrokerQuote(
                price=2480.0,
                source="PAYTM_REST",
                timestamp=ist_now,
                is_stale=False,
                staleness_seconds=1.0,
                is_live_verified=True,
                reason="Fresh live quote",
            )
        )

        # Redirect PaytmOrderEngine default audit DB to tmp_dir without mocking the engine
        orig_poe_init = PaytmOrderEngine.__init__
        audit_db = os.path.join(self.tmp_dir.name, "audit.db")

        def _isolated_poe_init(eng, broker=None, db_path="data/order_audit.db"):
            return orig_poe_init(eng, broker=broker, db_path=audit_db)

        self._poe_init_patch = patch.object(PaytmOrderEngine, "__init__", _isolated_poe_init)
        self._poe_init_patch.start()

    def tearDown(self):
        from broker.broker_manager import BrokerManager
        BrokerManager().active_broker = self._orig_active_broker
        self._poe_init_patch.stop()
        LiveRiskEngine._instance = self._orig_re
        DailyRiskTracker._instance = self._orig_tr
        if self._orig_cache_env is None:
            os.environ.pop("RAHUUL_YAHOO_CACHE_DIR", None)
        else:
            os.environ["RAHUUL_YAHOO_CACHE_DIR"] = self._orig_cache_env
        self.tmp_dir.cleanup()

    def _seed_tracker_long(self, symbol: str, qty: int, product: str = "I"):
        self.risk_engine.tracker._account_open_positions.setdefault("PAYTM:TEST_CLIENT_001", {})[symbol] = {
            "qty": qty,
            "entry_price": 2500.0,
            "stop_loss": 2450.0,
            "sector": "ENERGY",
            "product": product,
        }

    def test_step3_valid_nse_intraday_delivery_and_bse_long_positions(self):
        cases = [
            ("RELIANCE.NS", "RELIANCE", 10, "I", "NSE", "ORD-E2E-1"),
            ("TCS", "TCS", 5, "C", "NSE", "ORD-E2E-2"),
            ("INFY.BO", "INFY", 8, "I", "BSE", "ORD-E2E-3"),
        ]
        for req_sym, clean_sym, qty, prod, exch, ord_no in cases:
            self._seed_tracker_long(clean_sym, qty, prod)
            pos_payload = {
                "data": [
                    {
                        "symbol": clean_sym,
                        "net_qty": qty,
                        "buy_price": 2500.0,
                        "ltp": 2480.0,
                        "product": prod,
                        "exchange": exch,
                    }
                ]
            }
            guard_entered = []
            orig_guard = self.risk_engine.protective_exit_dispatch_guard

            def _spy_guard(*args, **kwargs):
                guard_entered.append(args)
                return orig_guard(*args, **kwargs)

            with (
                patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, pos_payload)) as mock_get,
                patch("broker.paytm.paytm_broker.requests.post", return_value=_http_resp(200, {"status": "success", "data": {"order_no": ord_no}})) as mock_post,
                patch.object(self.risk_engine, "protective_exit_dispatch_guard", side_effect=_spy_guard),
            ):
                ok = self.broker.square_off(req_sym)

            self.assertTrue(ok)
            mock_get.assert_called_once()
            mock_post.assert_called_once()
            self.assertEqual(len(guard_entered), 1)

            sent_payload = mock_post.call_args.kwargs["json"]
            self.assertEqual(sent_payload["txn_type"], "SELL")
            self.assertEqual(sent_payload["quantity"], qty)
            self.assertEqual(sent_payload["product"], prod)
            self.assertEqual(sent_payload["order_type"], "MARKET")
            self.assertEqual(sent_payload["exchange"], exch)

            intents = self.risk_engine.get_active_pending_orders(clean_sym)
            self.assertEqual(len(intents), 1)
            self.assertEqual(intents[0]["status"], "SUBMITTED")
            self.assertEqual(intents[0]["order_no"], ord_no)
            self.assertEqual(intents[0]["exchange"], exch)

    def test_step4_tracker_and_broker_position_consistency(self):
        # B. Broker position exists, tracker position missing -> fail closed, 0 orders
        pos_only_broker = {"data": [{"symbol": "SBIN", "net_qty": 10, "buy_price": 800.0, "ltp": 790.0, "product": "I", "exchange": "NSE"}]}
        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, pos_only_broker)),
            patch("broker.paytm.paytm_broker.requests.post") as mock_post,
        ):
            self.assertFalse(self.broker.square_off("SBIN"))
            mock_post.assert_not_called()

        # C. Tracker position exists, broker position missing -> 0 orders
        self._seed_tracker_long("HDFCBANK", 10, "I")
        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, {"data": []})),
            patch("broker.paytm.paytm_broker.requests.post") as mock_post,
        ):
            self.assertFalse(self.broker.square_off("HDFCBANK"))
            mock_post.assert_not_called()

        # D. Broker qty (15) > tracker qty (10) -> overselling rejected, 0 orders
        self._seed_tracker_long("WIPRO", 10, "I")
        pos_mismatch = {"data": [{"symbol": "WIPRO", "net_qty": 15, "buy_price": 500.0, "ltp": 495.0, "product": "I", "exchange": "NSE"}]}
        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, pos_mismatch)),
            patch("broker.paytm.paytm_broker.requests.post") as mock_post,
        ):
            self.assertFalse(self.broker.square_off("WIPRO"))
            mock_post.assert_not_called()

        # E. Exchange mismatch (RELIANCE.BO requested, NSE position returned) -> fail closed
        self._seed_tracker_long("RELIANCE", 10, "I")
        pos_nse = {"data": [{"symbol": "RELIANCE", "net_qty": 10, "buy_price": 2500.0, "ltp": 2480.0, "product": "I", "exchange": "NSE"}]}
        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, pos_nse)),
            patch("broker.paytm.paytm_broker.requests.post") as mock_post,
        ):
            self.assertFalse(self.broker.square_off("RELIANCE.BO"))
            mock_post.assert_not_called()

    def test_step5_duplicate_and_concurrent_square_off_prevented(self):
        self._seed_tracker_long("RELIANCE", 10, "I")
        pos_payload = {"data": [{"symbol": "RELIANCE", "net_qty": 10, "buy_price": 2500.0, "ltp": 2480.0, "product": "I", "exchange": "NSE"}]}

        # Sequential duplicate while broker still reports 10 before fill
        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, pos_payload)),
            patch("broker.paytm.paytm_broker.requests.post", return_value=_http_resp(200, {"status": "success", "data": {"order_no": "ORD-DUP-1"}})) as mock_post,
        ):
            self.assertTrue(self.broker.square_off("RELIANCE.NS"))
            self.assertFalse(self.broker.square_off("RELIANCE.NS"))
            self.assertEqual(mock_post.call_count, 1)

        # Concurrent race on a fresh symbol
        self._seed_tracker_long("TCS", 8, "I")
        pos_tcs = {"data": [{"symbol": "TCS", "net_qty": 8, "buy_price": 3500.0, "ltp": 3480.0, "product": "I", "exchange": "NSE"}]}
        barrier = threading.Barrier(2)
        outcomes = []

        def _worker():
            barrier.wait(timeout=2.0)
            outcomes.append(self.broker.square_off("TCS"))

        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, pos_tcs)),
            patch("broker.paytm.paytm_broker.requests.post", return_value=_http_resp(200, {"status": "success", "data": {"order_no": "ORD-CONC-1"}})) as mock_post,
        ):
            t1 = threading.Thread(target=_worker)
            t2 = threading.Thread(target=_worker)
            t1.start()
            t2.start()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)
            self.assertEqual(mock_post.call_count, 1)
        self.assertEqual(sorted(outcomes), [False, True])

    def test_step6_kill_switch_allows_protective_exit_blocks_entries_and_serializes(self):
        self._seed_tracker_long("RELIANCE", 10, "I")
        self.risk_engine.activate_kill_switch()
        pos_payload = {"data": [{"symbol": "RELIANCE", "net_qty": 10, "buy_price": 2500.0, "ltp": 2480.0, "product": "I", "exchange": "NSE"}]}

        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, pos_payload)),
            patch("broker.paytm.paytm_broker.requests.post", return_value=_http_resp(200, {"status": "success", "data": {"order_no": "ORD-KS-1"}})) as mock_post,
        ):
            self.assertTrue(self.broker.square_off("RELIANCE.NS"))
            mock_post.assert_called_once()

        self.assertTrue(self.risk_engine.tracker.kill_switch)
        self.assertFalse(self.risk_engine.tracker.auto_trading)

        # New BUY and unheld SELL remain blocked
        res_buy = self.risk_engine.validate_order(OrderRiskRequest(symbol="INFY", action="BUY", quantity=5, price=1500.0, stop_loss=1450.0))
        self.assertFalse(res_buy.is_approved)
        res_unheld = self.risk_engine.authorize_protective_exit(OrderRiskRequest(symbol="INFY", action="SELL", quantity=5, price=1500.0))
        self.assertFalse(res_unheld.is_approved)

    def test_step7_failure_and_reconciliation_scenarios(self):
        self._seed_tracker_long("RELIANCE", 10, "I")
        pos_ok = {"data": [{"symbol": "RELIANCE", "net_qty": 10, "buy_price": 2500.0, "ltp": 2480.0, "product": "I", "exchange": "NSE"}]}

        # 1. Broker HTTP 400 rejection -> False, intent REJECTED, no retry
        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, pos_ok)),
            patch("broker.paytm.paytm_broker.requests.post", return_value=_http_resp(400, {"status": "error", "message": "Rejected by RMS"})) as mock_post,
        ):
            self.assertFalse(self.broker.square_off("RELIANCE"))
            self.assertEqual(mock_post.call_count, 1)
        self.assertEqual(len(self.risk_engine.get_active_pending_orders("RELIANCE")), 0)

        # 3. Ambiguous timeout -> False, intent UNKNOWN/PENDING_RECONCILIATION, no retry
        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, pos_ok)),
            patch("broker.paytm.paytm_broker.requests.post", side_effect=requests.exceptions.Timeout("read timeout")) as mock_post,
        ):
            self.assertFalse(self.broker.square_off("RELIANCE"))
            self.assertEqual(mock_post.call_count, 1)
        active = self.risk_engine.get_active_pending_orders("RELIANCE")
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["status"], "UNKNOWN")
        self.assertEqual(active[0]["reconciliation_state"], "PENDING_RECONCILIATION")

        # 4. Missing order_no in HTTP 200 -> False, intent REJECTED
        self._seed_tracker_long("TCS", 5, "I")
        pos_tcs = {"data": [{"symbol": "TCS", "net_qty": 5, "buy_price": 3500.0, "ltp": 3480.0, "product": "I", "exchange": "NSE"}]}
        with (
            patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, pos_tcs)),
            patch("broker.paytm.paytm_broker.requests.post", return_value=_http_resp(200, {"status": "success", "data": {}})) as mock_post,
        ):
            self.assertFalse(self.broker.square_off("TCS"))
            self.assertEqual(mock_post.call_count, 1)
        self.assertEqual(len(self.risk_engine.get_active_pending_orders("TCS")), 0)

        # 5-9. Zero qty, short qty, unknown product, unknown exchange -> False, 0 broker POST calls
        bad_positions = [
            {"data": [{"symbol": "INFY", "net_qty": 0, "product": "I", "exchange": "NSE"}]},
            {"data": [{"symbol": "INFY", "net_qty": -5, "product": "I", "exchange": "NSE"}]},
            {"data": [{"symbol": "INFY", "net_qty": 5, "exchange": "NSE"}]},
            {"data": [{"symbol": "INFY", "net_qty": 5, "product": "I"}]},
        ]
        for bad_pos in bad_positions:
            with (
                patch("broker.paytm.paytm_broker.requests.get", return_value=_http_resp(200, bad_pos)),
                patch("broker.paytm.paytm_broker.requests.post") as mock_post,
            ):
                self.assertFalse(self.broker.square_off("INFY"))
                mock_post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
