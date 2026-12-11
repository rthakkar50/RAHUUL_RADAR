"""
Permanent Live Price & Synthetic Fallback Safety Tests for PaytmOrderEngine.
Phase: STEP 1D-R3B3.5-PH4C-T2B2D

Validates:
1. Fail-closed verified market quote validation in _get_verified_market_price().
2. Pre-trade risk validation using verified quote price for live MARKET and SL-M orders.
3. Retention of price=0.0 and correct OrderType for broker MARKET/SL-M dispatch.
4. Fail-closed rejection of unverified, unknown, stale, Yahoo, and invalid quotes before
   intent reservation, risk mutation, or broker submission.
5. LIMIT and SL order compatibility with explicit prices without synthetic fallbacks.
6. Safe preview behavior without ₹100.0 fabrication.
7. Static audit confirming zero fallback 100.0 expressions remain in pricing paths.
"""

import os
import sys
import math
import uuid
import inspect
import tempfile
import sqlite3
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# Dummy credentials to prevent init errors on BaseBroker
os.environ["PAYTM_API_KEY"] = "mock_api_key_test_safety"
os.environ["PAYTM_API_SECRET"] = "mock_api_secret_test_safety"

from core.paytm_order_engine import PaytmOrderEngine
from broker.paytm.paytm_broker import PaytmBroker, BrokerQuote
from broker.broker_manager import BrokerManager
from broker.models.order import OrderType
from broker.utils.exceptions import (
    BrokerException,
    BrokerAuthError,
    TokenExpiredError,
    OrderPlacementError,
    NetworkTimeoutError,
    InvalidSymbolError,
)
from core.live_risk_engine import (
    LiveRiskEngine,
    DailyRiskTracker,
    RiskDecision,
    RiskCheckResult,
    OrderRiskRequest,
)


class BaseLivePriceSafetyTestCase(unittest.TestCase):
    """
    Isolated test fixture managing temporary SQLite databases and strictly restoring
    all singleton states across BrokerManager, DailyRiskTracker, and LiveRiskEngine.
    """

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.risk_db_path = os.path.join(self.tmp_dir.name, "test_risk_state.db")
        self.audit_db_path = os.path.join(self.tmp_dir.name, "test_order_audit.db")

        # Preserve singletons
        self._orig_bm_instance = BrokerManager._instance
        self._orig_bm_active = (
            BrokerManager().active_broker if BrokerManager._instance else None
        )
        self._orig_tracker_instance = DailyRiskTracker._instance
        self._orig_risk_engine_instance = LiveRiskEngine._instance

        # Setup isolated tracker and risk engine
        self.tracker = DailyRiskTracker(db_path=self.risk_db_path)
        DailyRiskTracker._instance = self.tracker
        with patch.object(DailyRiskTracker, "get_instance", return_value=self.tracker):
            self.risk_engine = LiveRiskEngine()
        self.risk_engine.tracker = self.tracker
        LiveRiskEngine._instance = self.risk_engine

        # Dynamic approval interceptor capturing validated requests
        self.validated_risk_requests = []

        def dynamic_validate(req):
            self.validated_risk_requests.append(req)
            res = MagicMock(spec=RiskCheckResult)
            res.is_approved = True
            res.reasons = []
            res.risk_decision = RiskDecision.APPROVED
            res.action = "APPROVED"
            res.approved_quantity = req.quantity
            return res

        self.risk_engine.validate_order = MagicMock(side_effect=dynamic_validate)

        # Canonical mock broker
        self.mock_broker = MagicMock(spec=PaytmBroker)
        self.mock_broker.is_connected = True
        self.mock_broker.expected_client_id = "PM_TEST_001"
        self.mock_broker.client_id = "PM_TEST_001"
        self.mock_broker.place_order.side_effect = (
            lambda *args, **kwargs: f"BROKER_ORD_{uuid.uuid4().hex[:8]}"
        )
        self.mock_broker.get_orders.return_value = []
        self.mock_broker.get_trade_book.return_value = []
        self.mock_broker.cancel_order.return_value = True

        BrokerManager().active_broker = self.mock_broker
        self.engine = PaytmOrderEngine(
            db_path=self.audit_db_path, broker=self.mock_broker
        )

    def tearDown(self):
        BrokerManager._instance = self._orig_bm_instance
        if self._orig_bm_instance is not None:
            BrokerManager._instance.active_broker = self._orig_bm_active
        DailyRiskTracker._instance = self._orig_tracker_instance
        LiveRiskEngine._instance = self._orig_risk_engine_instance

        try:
            self.tmp_dir.cleanup()
        except Exception:
            pass

    def make_quote(
        self,
        price=1500.0,
        source="PAYTM_REST",
        is_stale=False,
        has_timestamp=True,
        is_live_verified=True,
        reason=None,
    ) -> BrokerQuote:
        ts = (
            datetime.now(timezone.utc) - timedelta(seconds=2)
            if has_timestamp
            else None
        )
        return BrokerQuote(
            price=price,
            source=source,
            timestamp=ts,
            is_stale=is_stale,
            staleness_seconds=2.0 if has_timestamp else None,
            is_live_verified=is_live_verified,
            reason=reason,
        )


# =============================================================================
# 1. VERIFIED MARKET PRICE HELPER TESTS
# =============================================================================
class TestVerifiedMarketPriceHelper(BaseLivePriceSafetyTestCase):
    """
    Tests for PaytmOrderEngine._get_verified_market_price().
    """

    def test_valid_positive_finite_verified_quote_succeeds(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=2450.50, source="PAYTM_REST", is_live_verified=True
        )
        price = self.engine._get_verified_market_price("RELIANCE")
        self.assertEqual(price, 2450.50)
        self.assertIsInstance(price, float)

    def test_is_live_verified_false_fails_closed(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=2450.50,
            is_live_verified=False,
            reason="FRESHNESS_POLICY_UNCONFIGURED",
        )
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("failed live verification", str(ctx.exception))
        self.assertIn("FRESHNESS_POLICY_UNCONFIGURED", str(ctx.exception))

    def test_is_live_verified_integer_one_is_rejected(self):
        # In Python, 1 is not True by identity. Implementation checks `is not True`.
        fake_quote = MagicMock()
        fake_quote.price = 2450.50
        fake_quote.source = "PAYTM_REST"
        fake_quote.timestamp = datetime.now(timezone.utc)
        fake_quote.is_stale = False
        fake_quote.is_live_verified = 1  # integer 1 instead of boolean True
        fake_quote.reason = "INTEGER_ONE"
        self.mock_broker.get_verified_quote.return_value = fake_quote

        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("failed live verification", str(ctx.exception))

    def test_unknown_source_is_rejected(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            source="UNKNOWN", is_live_verified=False, reason="UNVERIFIED_SOURCE_UNKNOWN"
        )
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("UNKNOWN", str(ctx.exception))

    def test_paytm_source_unknown_is_rejected(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            source="PAYTM_SOURCE_UNKNOWN",
            is_live_verified=False,
            reason="UNVERIFIED_SOURCE_PAYTM_SOURCE_UNKNOWN",
        )
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("PAYTM_SOURCE_UNKNOWN", str(ctx.exception))

    def test_yahoo_secondary_is_rejected(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            source="YAHOO_SECONDARY",
            is_live_verified=False,
            reason="UNVERIFIED_SOURCE_YAHOO",
        )
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("YAHOO", str(ctx.exception))

    def test_unavailable_source_is_rejected(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            source="UNAVAILABLE",
            is_live_verified=False,
            reason="UNVERIFIED_SOURCE_UNAVAILABLE",
        )
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("UNAVAILABLE", str(ctx.exception))

    def test_missing_timestamp_is_rejected(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            has_timestamp=False,
            is_live_verified=False,
            reason="MISSING_TIMESTAMP",
        )
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("failed live verification", str(ctx.exception))

    def test_malformed_timestamp_is_rejected(self):
        fake_quote = MagicMock()
        fake_quote.price = 2450.50
        fake_quote.source = "PAYTM_REST"
        fake_quote.timestamp = None
        fake_quote.is_stale = False
        fake_quote.is_live_verified = True  # Inconsistent flag with None timestamp
        self.mock_broker.get_verified_quote.return_value = fake_quote

        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("missing timestamp", str(ctx.exception))

    def test_stale_quote_is_rejected(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            is_stale=True, is_live_verified=False, reason="STALE_QUOTE"
        )
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("failed live verification", str(ctx.exception))

    def test_missing_quote_none_is_rejected(self):
        self.mock_broker.get_verified_quote.return_value = None
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("returned None", str(ctx.exception))

    def test_missing_broker_method_is_rejected(self):
        raw_broker = MagicMock()
        del raw_broker.get_verified_quote
        engine_no_method = PaytmOrderEngine(
            db_path=self.audit_db_path, broker=raw_broker
        )
        with self.assertRaises(BrokerException) as ctx:
            engine_no_method._get_verified_market_price("RELIANCE")
        self.assertIn("does not implement get_verified_quote", str(ctx.exception))

    def test_zero_price_is_rejected(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=0.0, is_live_verified=False, reason="INVALID_PRICE"
        )
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("non-positive", str(ctx.exception))

    def test_negative_price_is_rejected(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=-100.0, is_live_verified=False, reason="INVALID_PRICE"
        )
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("RELIANCE")
        self.assertIn("non-positive", str(ctx.exception))

    def test_nan_and_infinity_prices_are_rejected(self):
        for bad_p in [float("nan"), float("inf"), float("-inf")]:
            self.mock_broker.get_verified_quote.return_value = self.make_quote(
                price=bad_p, is_live_verified=False, reason="INVALID_PRICE"
            )
            with self.assertRaises(BrokerException) as ctx:
                self.engine._get_verified_market_price("RELIANCE")
            self.assertIn("non-positive or non-finite", str(ctx.exception))

    def test_nonnumeric_and_none_prices_are_rejected(self):
        for bad_p in ["invalid", None, [], {}]:
            fake_quote = MagicMock()
            fake_quote.price = bad_p
            fake_quote.source = "PAYTM_REST"
            fake_quote.timestamp = datetime.now(timezone.utc)
            fake_quote.is_stale = False
            fake_quote.is_live_verified = True
            self.mock_broker.get_verified_quote.return_value = fake_quote

            with self.assertRaises(BrokerException) as ctx:
                self.engine._get_verified_market_price("RELIANCE")
            self.assertIn("non-numeric", str(ctx.exception))

    def test_missing_freshness_policy_fails_closed(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=1500.0,
            source="PAYTM_REST",
            is_live_verified=False,
            reason="FRESHNESS_POLICY_UNCONFIGURED",
        )
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("INFY")
        self.assertIn("FRESHNESS_POLICY_UNCONFIGURED", str(ctx.exception))


# =============================================================================
# 2. MARKET ORDER EXECUTION SAFETY
# =============================================================================
class TestMarketOrderExecutionSafety(BaseLivePriceSafetyTestCase):
    """
    Tests for PaytmOrderEngine.execute_live_order() with MARKET order type.
    """

    def test_verified_quote_price_passed_to_risk_request_not_100(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=3200.50
        )
        res = self.engine.execute_live_order(
            symbol="TCS",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=0.0,
        )
        self.assertTrue(res["success"])
        self.assertEqual(len(self.validated_risk_requests), 1)
        req = self.validated_risk_requests[0]
        self.assertEqual(req.price, 3200.50)
        self.assertNotEqual(req.price, 100.0)

    def test_broker_dispatch_receives_price_zero_for_market_order(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=1500.0
        )
        self.mock_broker.place_order.reset_mock()

        self.engine.execute_live_order(
            symbol="INFY",
            action="BUY",
            quantity=5,
            order_type_str="MARKET",
            price=0.0,
        )

        self.mock_broker.place_order.assert_called_once()
        call_kwargs = self.mock_broker.place_order.call_args.kwargs
        call_args = self.mock_broker.place_order.call_args.args
        dispatched_price = (
            call_kwargs.get("price")
            if "price" in call_kwargs
            else (call_args[3] if len(call_args) > 3 else None)
        )
        self.assertEqual(dispatched_price, 0.0)

    def test_broker_dispatch_preserves_market_order_type(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=600.0
        )
        self.mock_broker.place_order.reset_mock()

        self.engine.execute_live_order(
            symbol="SBIN",
            action="BUY",
            quantity=20,
            order_type_str="MARKET",
            price=0.0,
        )

        self.mock_broker.place_order.assert_called_once()
        call_kwargs = self.mock_broker.place_order.call_args.kwargs
        call_args = self.mock_broker.place_order.call_args.args
        dispatched_ot = (
            call_kwargs.get("order_type")
            if "order_type" in call_kwargs
            else (call_args[2] if len(call_args) > 2 else None)
        )
        self.assertEqual(dispatched_ot, OrderType.MARKET)

    def test_unverified_source_unknown_rejected_before_risk_mutation(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            source="UNKNOWN", is_live_verified=False, reason="UNVERIFIED_SOURCE_UNKNOWN"
        )
        with self.assertRaises(OrderPlacementError):
            self.engine.execute_live_order(
                symbol="ITC",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=0.0,
            )

        self.assertEqual(len(self.validated_risk_requests), 0)
        self.mock_broker.place_order.assert_not_called()

    def test_unverified_yahoo_source_rejected_before_risk_mutation(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            source="YAHOO_SECONDARY",
            is_live_verified=False,
            reason="UNVERIFIED_SOURCE_YAHOO",
        )
        with self.assertRaises(OrderPlacementError):
            self.engine.execute_live_order(
                symbol="ITC",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=0.0,
            )

        self.assertEqual(len(self.validated_risk_requests), 0)
        self.mock_broker.place_order.assert_not_called()

    def test_stale_quote_rejected_before_risk_mutation(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            is_stale=True, is_live_verified=False, reason="STALE_QUOTE"
        )
        with self.assertRaises(OrderPlacementError):
            self.engine.execute_live_order(
                symbol="ITC",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=0.0,
            )

        self.assertEqual(len(self.validated_risk_requests), 0)
        self.mock_broker.place_order.assert_not_called()

    def test_missing_timestamp_rejected_before_risk_mutation(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            has_timestamp=False,
            is_live_verified=False,
            reason="MISSING_TIMESTAMP",
        )
        with self.assertRaises(OrderPlacementError):
            self.engine.execute_live_order(
                symbol="ITC",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=0.0,
            )

        self.assertEqual(len(self.validated_risk_requests), 0)
        self.mock_broker.place_order.assert_not_called()

    def test_missing_freshness_policy_rejected_before_risk_mutation(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            is_live_verified=False, reason="FRESHNESS_POLICY_UNCONFIGURED"
        )
        with self.assertRaises(OrderPlacementError):
            self.engine.execute_live_order(
                symbol="ITC",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=0.0,
            )

        self.assertEqual(len(self.validated_risk_requests), 0)
        self.mock_broker.place_order.assert_not_called()

    def test_rejected_market_order_creates_no_pending_intent_or_position(self):
        conn = sqlite3.connect(self.risk_db_path)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM pending_orders")
        p_count_before = cur.fetchone()[0]

        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            is_live_verified=False, reason="UNVERIFIED_SOURCE_PAYTM_SOURCE_UNKNOWN"
        )
        with self.assertRaises(OrderPlacementError):
            self.engine.execute_live_order(
                symbol="WIPRO",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=0.0,
            )

        cur.execute("SELECT COUNT(*) FROM pending_orders")
        p_count_after = cur.fetchone()[0]
        conn.close()

        self.assertEqual(p_count_before, p_count_after)
        self.assertEqual(len(self.tracker.open_positions), 0)
        self.assertEqual(self.tracker.daily_realized_pnl, 0.0)
        self.mock_broker.place_order.assert_not_called()

    def test_valid_verified_quote_allows_execution_pipeline_to_proceed(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=750.0, source="PAYTM_REST", is_live_verified=True
        )
        res = self.engine.execute_live_order(
            symbol="SBIN",
            action="BUY",
            quantity=15,
            order_type_str="MARKET",
            price=0.0,
        )
        self.assertTrue(res["success"])
        self.mock_broker.place_order.assert_called_once()
        self.assertIn("order_intent_id", res)


# =============================================================================
# 3. SL-M EXECUTION SAFETY
# =============================================================================
class TestSLMExecutionSafety(BaseLivePriceSafetyTestCase):
    """
    Tests for PaytmOrderEngine.execute_live_order() with SL-M order type.
    """

    def test_slm_requires_positive_trigger_price(self):
        for bad_trig in [0.0, -10.0, float("nan")]:
            with self.assertRaises(OrderPlacementError) as ctx:
                self.engine.execute_live_order(
                    symbol="INFY",
                    action="BUY",
                    quantity=10,
                    order_type_str="SL-M",
                    price=0.0,
                    trigger_price=bad_trig,
                )
            self.assertIn("positive trigger price", str(ctx.exception))

    def test_slm_uses_verified_quote_for_risk_valuation_not_trigger_price(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=1520.0
        )
        res = self.engine.execute_live_order(
            symbol="INFY",
            action="BUY",
            quantity=10,
            order_type_str="SL-M",
            price=0.0,
            trigger_price=1500.0,
        )
        self.assertTrue(res["success"])
        self.assertEqual(len(self.validated_risk_requests), 1)
        req = self.validated_risk_requests[0]
        self.assertEqual(req.price, 1520.0)
        self.assertNotEqual(req.price, 1500.0)

    def test_slm_dispatch_preserves_stop_loss_market_and_zero_price(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=1520.0
        )
        self.mock_broker.place_order.reset_mock()

        self.engine.execute_live_order(
            symbol="INFY",
            action="BUY",
            quantity=10,
            order_type_str="SL-M",
            price=0.0,
            trigger_price=1500.0,
        )

        self.mock_broker.place_order.assert_called_once()
        call_kwargs = self.mock_broker.place_order.call_args.kwargs
        call_args = self.mock_broker.place_order.call_args.args
        ot = (
            call_kwargs.get("order_type")
            if "order_type" in call_kwargs
            else call_args[2]
        )
        price = (
            call_kwargs.get("price")
            if "price" in call_kwargs
            else call_args[3]
        )
        trig = (
            call_kwargs.get("trigger_price")
            if "trigger_price" in call_kwargs
            else call_args[4]
        )

        self.assertEqual(ot, OrderType.STOP_LOSS_MARKET)
        self.assertEqual(price, 0.0)
        self.assertEqual(trig, 1500.0)

    def test_slm_unverified_quote_fails_closed_without_order_placement(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            is_live_verified=False, reason="FRESHNESS_POLICY_UNCONFIGURED"
        )
        with self.assertRaises(OrderPlacementError):
            self.engine.execute_live_order(
                symbol="INFY",
                action="BUY",
                quantity=10,
                order_type_str="SL-M",
                price=0.0,
                trigger_price=1500.0,
            )

        self.mock_broker.place_order.assert_not_called()
        self.assertEqual(len(self.validated_risk_requests), 0)


# =============================================================================
# 4. LIMIT AND SL COMPATIBILITY
# =============================================================================
class TestLimitAndSLCompatibility(BaseLivePriceSafetyTestCase):
    """
    Tests for PaytmOrderEngine.execute_live_order() with LIMIT and SL order types.
    """

    def test_limit_order_accepts_explicit_positive_price_without_market_quote(self):
        self.mock_broker.get_verified_quote.side_effect = AssertionError(
            "get_verified_quote should not be called for LIMIT"
        )
        res = self.engine.execute_live_order(
            symbol="TCS",
            action="BUY",
            quantity=5,
            order_type_str="LIMIT",
            price=3500.0,
        )
        self.assertTrue(res["success"])
        self.assertEqual(len(self.validated_risk_requests), 1)
        self.assertEqual(self.validated_risk_requests[0].price, 3500.0)

        call_kwargs = self.mock_broker.place_order.call_args.kwargs
        call_args = self.mock_broker.place_order.call_args.args
        price = (
            call_kwargs.get("price")
            if "price" in call_kwargs
            else call_args[3]
        )
        self.assertEqual(price, 3500.0)

    def test_limit_order_invalid_or_missing_price_fails_safely(self):
        for bad_p in [0.0, -100.0, float("nan"), float("inf")]:
            with self.assertRaises(OrderPlacementError) as ctx:
                self.engine.execute_live_order(
                    symbol="TCS",
                    action="BUY",
                    quantity=5,
                    order_type_str="LIMIT",
                    price=bad_p,
                )
            self.assertIn("positive price", str(ctx.exception))

    def test_sl_order_preserves_explicit_limit_and_trigger_prices(self):
        self.mock_broker.get_verified_quote.side_effect = AssertionError(
            "get_verified_quote should not be called for SL limit"
        )
        res = self.engine.execute_live_order(
            symbol="HDFCBANK",
            action="BUY",
            quantity=10,
            order_type_str="SL",
            price=1650.0,
            trigger_price=1640.0,
        )
        self.assertTrue(res["success"])
        self.assertEqual(len(self.validated_risk_requests), 1)
        self.assertEqual(self.validated_risk_requests[0].price, 1650.0)

        call_kwargs = self.mock_broker.place_order.call_args.kwargs
        call_args = self.mock_broker.place_order.call_args.args
        ot = (
            call_kwargs.get("order_type")
            if "order_type" in call_kwargs
            else call_args[2]
        )
        price = (
            call_kwargs.get("price")
            if "price" in call_kwargs
            else call_args[3]
        )
        trig = (
            call_kwargs.get("trigger_price")
            if "trigger_price" in call_kwargs
            else call_args[4]
        )
        self.assertEqual(ot, OrderType.STOP_LOSS)
        self.assertEqual(price, 1650.0)
        self.assertEqual(trig, 1640.0)

    def test_sl_order_invalid_limit_or_trigger_fails_safely(self):
        with self.assertRaises(OrderPlacementError) as ctx:
            self.engine.execute_live_order(
                symbol="HDFCBANK",
                action="BUY",
                quantity=10,
                order_type_str="SL",
                price=0.0,
                trigger_price=1640.0,
            )
        self.assertIn("positive limit price", str(ctx.exception))

        with self.assertRaises(OrderPlacementError) as ctx:
            self.engine.execute_live_order(
                symbol="HDFCBANK",
                action="BUY",
                quantity=10,
                order_type_str="SL",
                price=1650.0,
                trigger_price=0.0,
            )
        self.assertIn("positive trigger price", str(ctx.exception))


# =============================================================================
# 5. PREVIEW SAFETY
# =============================================================================
class TestOrderPreviewSafety(BaseLivePriceSafetyTestCase):
    """
    Tests for PaytmOrderEngine.generate_order_preview().
    """

    def test_market_preview_with_verified_quote_uses_quote_price(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=1525.0
        )
        prev = self.engine.generate_order_preview(
            symbol="INFY",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=0.0,
        )
        self.assertEqual(prev["price"], 1525.0)
        self.assertEqual(prev["trade_value"], 15250.0)
        self.assertNotEqual(prev["price"], 100.0)

    def test_market_preview_with_unverified_quote_fails_closed(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=1525.0,
            is_live_verified=False,
            reason="UNVERIFIED_SOURCE_YAHOO",
        )
        with self.assertRaises(ValueError) as ctx:
            self.engine.generate_order_preview(
                symbol="INFY",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=0.0,
            )
        self.assertIn("verified market price unavailable", str(ctx.exception))

    def test_market_preview_with_missing_quote_fails_safely(self):
        self.mock_broker.get_verified_quote.return_value = None
        with self.assertRaises(ValueError) as ctx:
            self.engine.generate_order_preview(
                symbol="INFY",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=0.0,
            )
        self.assertIn("verified market price unavailable", str(ctx.exception))

    def test_limit_preview_preserves_explicit_user_price(self):
        prev = self.engine.generate_order_preview(
            symbol="TCS",
            action="BUY",
            quantity=5,
            order_type_str="LIMIT",
            price=3400.0,
        )
        self.assertEqual(prev["price"], 3400.0)
        self.assertEqual(prev["trade_value"], 17000.0)

    def test_sl_preview_preserves_explicit_limit_and_trigger(self):
        prev = self.engine.generate_order_preview(
            symbol="SBIN",
            action="BUY",
            quantity=20,
            order_type_str="SL",
            price=750.0,
            trigger_price=745.0,
        )
        self.assertEqual(prev["price"], 750.0)
        self.assertEqual(prev["trigger_price"], 745.0)

    def test_slm_preview_requires_verified_quote(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=760.0
        )
        prev = self.engine.generate_order_preview(
            symbol="SBIN",
            action="BUY",
            quantity=20,
            order_type_str="SL-M",
            price=0.0,
            trigger_price=755.0,
        )
        self.assertEqual(prev["price"], 760.0)
        self.assertEqual(prev["trigger_price"], 755.0)

    def test_slm_preview_unverified_quote_fails_closed(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=760.0,
            is_live_verified=False,
            reason="FRESHNESS_POLICY_UNCONFIGURED",
        )
        with self.assertRaises(ValueError) as ctx:
            self.engine.generate_order_preview(
                symbol="SBIN",
                action="BUY",
                quantity=20,
                order_type_str="SL-M",
                price=0.0,
                trigger_price=755.0,
            )
        self.assertIn("verified market price unavailable", str(ctx.exception))

    def test_preview_does_not_mutate_order_fill_position_or_pnl_state(self):
        self.mock_broker.get_verified_quote.return_value = self.make_quote(
            price=2500.0
        )
        conn = sqlite3.connect(self.risk_db_path)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM pending_orders")
        p_count_before = cur.fetchone()[0]
        conn.close()

        prev = self.engine.generate_order_preview(
            symbol="RELIANCE",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=0.0,
        )
        self.assertEqual(prev["price"], 2500.0)

        conn = sqlite3.connect(self.risk_db_path)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM pending_orders")
        p_count_after = cur.fetchone()[0]
        conn.close()

        self.assertEqual(p_count_before, p_count_after)
        self.assertEqual(len(self.tracker.open_positions), 0)
        self.assertEqual(self.tracker.daily_realized_pnl, 0.0)
        self.mock_broker.place_order.assert_not_called()


# =============================================================================
# 6. SYNTHETIC PRICE STATIC AUDIT
# =============================================================================
class TestSyntheticPriceStaticAudit(unittest.TestCase):
    """
    Static code inspection verifying zero fallback 100.0 values exist in pricing paths.
    """

    def test_static_code_inspection_no_100_fallbacks_in_pricing_paths(self):
        engine_file = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__), "..", "core", "paytm_order_engine.py"
            )
        )
        with open(engine_file, "r") as f:
            lines = f.readlines()

        forbidden_patterns = [
            "ref_price = 100.0",
            "ref_price = 100",
            "price = 100.0",
            "price = 100",
            "price if price > 0 else 100",
            "price if price > 0 else 100.0",
            "ltp if ltp > 0 else 100",
            "ltp if ltp > 0 else 100.0",
        ]

        found_violations = []
        for line_num, line in enumerate(lines, start=1):
            stripped = line.strip()
            # Ignore comments
            if stripped.startswith("#"):
                continue
            for pat in forbidden_patterns:
                if pat in stripped:
                    found_violations.append((line_num, stripped, pat))

        self.assertEqual(
            len(found_violations),
            0,
            f"Forbidden synthetic 100.0 fallback found in core/paytm_order_engine.py: {found_violations}",
        )


if __name__ == "__main__":
    unittest.main()
