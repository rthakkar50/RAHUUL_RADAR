"""
Permanent regression tests for Phase 3 PaytmBroker.square_off() routing through
PaytmOrderEngine.execute_protective_exit().
"""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from broker.models.order import Position
from broker.paytm.paytm_broker import BrokerAuthError, BrokerQuote, OrderPlacementError, PaytmBroker
from core.live_risk_engine import DailyRiskTracker, LiveRiskEngine


def _make_position(symbol: str, qty: int, product=None, exchange=None) -> Position:
    pos = Position(symbol=symbol, qty=qty, avg_price=2500.0, ltp=2480.0, realized_pnl=0.0, unrealized_pnl=-200.0)
    if product is not None:
        setattr(pos, "product", product)
    if exchange is not None:
        setattr(pos, "exchange", exchange)
    return pos


class TestPaytmBrokerProtectiveSquareOff(unittest.TestCase):
    """Validates PaytmBroker.square_off() protective routing, metadata preservation, and fail-closed checks."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="rahuul_sqoff_")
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
        self.broker = PaytmBroker()
        self.broker.is_connected = True
        self.broker.expected_client_id = "TEST_CLIENT_001"
        self.broker.client_id = "TEST_CLIENT_001"
        BrokerManager().active_broker = self.broker
        self.broker.get_verified_quote = MagicMock(
            return_value=BrokerQuote(
                price=2480.0,
                source="LIVE",
                timestamp="2026-11-27T11:00:00+05:30",
                is_stale=False,
                staleness_seconds=1.0,
                is_live_verified=True,
                reason="Fresh live quote",
            )
        )
        self.broker.place_order = MagicMock(return_value="ORD-SQ-1")

    def tearDown(self):
        from broker.broker_manager import BrokerManager
        BrokerManager().active_broker = self._orig_active_broker
        LiveRiskEngine._instance = self._orig_re
        DailyRiskTracker._instance = self._orig_tr
        self.tmp_dir.cleanup()

    def _seed_long(self, symbol: str, qty: int, product: str = "I"):
        self.risk_engine.tracker._account_open_positions.setdefault("PAYTM:TEST_CLIENT_001", {})[symbol] = {
            "qty": qty,
            "entry_price": 2500.0,
            "stop_loss": 2450.0,
            "sector": "ENERGY",
            "product": product,
        }

    def test_1_4_valid_nse_intraday_long_square_off_with_ns_normalization(self):
        self._seed_long("RELIANCE", 10, "I")
        self.broker.get_positions = MagicMock(return_value=[_make_position("RELIANCE", 10, product="I", exchange="NSE")])
        with patch("core.paytm_order_engine.PaytmOrderEngine.execute_protective_exit", return_value={"success": True, "status": "SUBMITTED", "order_id": "ORD-1"}) as mock_exit:
            ok = self.broker.square_off("RELIANCE.NS")
        self.assertTrue(ok)
        mock_exit.assert_called_once_with(
            symbol="RELIANCE",
            quantity=10,
            order_type_str="MARKET",
            price=0.0,
            product="I",
            exchange="NSE",
        )
        self.broker.place_order.assert_not_called()

    def test_2_nse_delivery_preserves_product_c(self):
        self._seed_long("TCS", 5, "C")
        self.broker.get_positions = MagicMock(return_value=[_make_position("TCS", 5, product="C", exchange="NSE")])
        with patch("core.paytm_order_engine.PaytmOrderEngine.execute_protective_exit", return_value={"success": True, "status": "SUBMITTED"}) as mock_exit:
            ok = self.broker.square_off("TCS")
        self.assertTrue(ok)
        self.assertEqual(mock_exit.call_args.kwargs["product"], "C")
        self.assertEqual(mock_exit.call_args.kwargs["exchange"], "NSE")

    def test_3_5_bse_position_preserves_exchange_and_bo_normalization(self):
        self._seed_long("INFY", 8, "I")
        self.broker.get_positions = MagicMock(return_value=[_make_position("INFY", 8, product="I", exchange="BSE")])
        with patch("core.paytm_order_engine.PaytmOrderEngine.execute_protective_exit", return_value={"success": True, "status": "SUBMITTED"}) as mock_exit:
            ok = self.broker.square_off("INFY.BO")
        self.assertTrue(ok)
        mock_exit.assert_called_once_with(
            symbol="INFY",
            quantity=8,
            order_type_str="MARKET",
            price=0.0,
            product="I",
            exchange="BSE",
        )

    def test_6_7_missing_and_zero_quantity_return_false(self):
        self.broker.get_positions = MagicMock(return_value=[])
        self.assertFalse(self.broker.square_off("RELIANCE"))

        self.broker.get_positions = MagicMock(return_value=[_make_position("RELIANCE", 0, product="I", exchange="NSE")])
        self.assertFalse(self.broker.square_off("RELIANCE"))
        self.broker.place_order.assert_not_called()

    def test_8_9_unknown_product_or_exchange_fails_closed(self):
        self.broker.get_positions = MagicMock(return_value=[_make_position("RELIANCE", 10, product=None, exchange="NSE")])
        self.assertFalse(self.broker.square_off("RELIANCE"))

        self.broker.get_positions = MagicMock(return_value=[_make_position("RELIANCE", 10, product="I", exchange=None)])
        self.assertFalse(self.broker.square_off("RELIANCE"))

        # Exchange mismatch between RELIANCE.BO and NSE position
        self.broker.get_positions = MagicMock(return_value=[_make_position("RELIANCE", 10, product="I", exchange="NSE")])
        self.assertFalse(self.broker.square_off("RELIANCE.BO"))
        self.broker.place_order.assert_not_called()

    def test_10_short_position_is_not_bought_and_returns_false(self):
        self.broker.get_positions = MagicMock(return_value=[_make_position("RELIANCE", -5, product="I", exchange="NSE")])
        self.assertFalse(self.broker.square_off("RELIANCE"))
        self.broker.place_order.assert_not_called()

    def test_11_12_13_14_15_kill_switch_duplicate_and_rejection_e2e(self):
        self._seed_long("RELIANCE", 10, "I")
        self.risk_engine.activate_kill_switch()
        self.broker.get_positions = MagicMock(return_value=[_make_position("RELIANCE", 10, product="I", exchange="NSE")])

        # 12. Kill Switch active still allows authorized protective exit
        with patch("core.paytm_order_engine.PaytmOrderEngine.__init__", lambda eng, broker=None, db_path=None: setattr(eng, "broker", broker) or setattr(eng, "db_path", os.path.join(self.tmp_dir.name, "audit.db")) or setattr(eng, "logger", MagicMock()) or eng._init_audit_db()):
            ok = self.broker.square_off("RELIANCE.NS")
        self.assertTrue(ok)
        self.assertEqual(self.broker.place_order.call_count, 1)

        # 11. Duplicate square-off blocked by pending SELL reservation
        with patch("core.paytm_order_engine.PaytmOrderEngine.__init__", lambda eng, broker=None, db_path=None: setattr(eng, "broker", broker) or setattr(eng, "db_path", os.path.join(self.tmp_dir.name, "audit.db")) or setattr(eng, "logger", MagicMock()) or eng._init_audit_db()):
            ok_dup = self.broker.square_off("RELIANCE.NS")
        self.assertFalse(ok_dup)
        self.assertEqual(self.broker.place_order.call_count, 1)

        # 13. Broker rejection returns False
        self._seed_long("TCS", 5, "I")
        self.broker.get_positions = MagicMock(return_value=[_make_position("TCS", 5, product="I", exchange="NSE")])
        self.broker.place_order.side_effect = OrderPlacementError("Rejected")
        with patch("core.paytm_order_engine.PaytmOrderEngine.__init__", lambda eng, broker=None, db_path=None: setattr(eng, "broker", broker) or setattr(eng, "db_path", os.path.join(self.tmp_dir.name, "audit.db")) or setattr(eng, "logger", MagicMock()) or eng._init_audit_db()):
            ok_rej = self.broker.square_off("TCS")
        self.assertFalse(ok_rej)

    def test_disconnected_broker_raises_broker_auth_error(self):
        self.broker.is_connected = False
        with self.assertRaises(BrokerAuthError):
            self.broker.square_off("RELIANCE")

    def test_ambiguous_nse_and_bse_positions_rejected_without_exchange_filter(self):
        self.broker.get_positions = MagicMock(return_value=[
            _make_position("RELIANCE", 5, product="I", exchange="NSE"),
            _make_position("RELIANCE", 3, product="I", exchange="BSE"),
        ])
        with patch("core.paytm_order_engine.PaytmOrderEngine.execute_protective_exit") as mock_exit:
            ok = self.broker.square_off("RELIANCE")
        self.assertFalse(ok)
        mock_exit.assert_not_called()

    def test_explicit_exchange_disambiguates_nse_and_bse_positions(self):
        self.broker.get_positions = MagicMock(return_value=[
            _make_position("RELIANCE", 5, product="I", exchange="NSE"),
            _make_position("RELIANCE", 3, product="I", exchange="BSE"),
        ])
        with patch(
            "core.paytm_order_engine.PaytmOrderEngine.execute_protective_exit",
            return_value={"success": True, "status": "SUBMITTED"},
        ) as mock_exit:
            ok = self.broker.square_off("RELIANCE", exchange="BSE")
        self.assertTrue(ok)
        mock_exit.assert_called_once_with(
            symbol="RELIANCE",
            quantity=3,
            order_type_str="MARKET",
            price=0.0,
            product="I",
            exchange="BSE",
        )

    def test_ambiguous_product_types_rejected_without_product_filter(self):
        self.broker.get_positions = MagicMock(return_value=[
            _make_position("RELIANCE", 5, product="I", exchange="NSE"),
            _make_position("RELIANCE", 4, product="C", exchange="NSE"),
        ])
        with patch("core.paytm_order_engine.PaytmOrderEngine.execute_protective_exit") as mock_exit:
            ok = self.broker.square_off("RELIANCE", exchange="NSE")
        self.assertFalse(ok)
        mock_exit.assert_not_called()

    def test_explicit_product_disambiguates_multiple_product_positions(self):
        self.broker.get_positions = MagicMock(return_value=[
            _make_position("RELIANCE", 5, product="I", exchange="NSE"),
            _make_position("RELIANCE", 4, product="C", exchange="NSE"),
        ])
        with patch(
            "core.paytm_order_engine.PaytmOrderEngine.execute_protective_exit",
            return_value={"success": True, "status": "SUBMITTED"},
        ) as mock_exit:
            ok = self.broker.square_off("RELIANCE", exchange="NSE", product="C")
        self.assertTrue(ok)
        mock_exit.assert_called_once_with(
            symbol="RELIANCE",
            quantity=4,
            order_type_str="MARKET",
            price=0.0,
            product="C",
            exchange="NSE",
        )

    def test_duplicate_identical_positions_rejected_fail_closed(self):
        self.broker.get_positions = MagicMock(return_value=[
            _make_position("RELIANCE", 5, product="I", exchange="NSE"),
            _make_position("RELIANCE", 2, product="I", exchange="NSE"),
        ])
        with patch("core.paytm_order_engine.PaytmOrderEngine.execute_protective_exit") as mock_exit:
            ok = self.broker.square_off("RELIANCE", exchange="NSE", product="I")
        self.assertFalse(ok)
        mock_exit.assert_not_called()

    def test_broker_construction_uses_synthetic_env_not_dotenv(self):
        self.assertEqual(os.environ.get("PAYTM_API_KEY"), "synthetic_test_paytm_key")
        self.assertEqual(os.environ.get("PAYTM_API_SECRET"), "synthetic_test_paytm_secret")


if __name__ == "__main__":
    unittest.main()
