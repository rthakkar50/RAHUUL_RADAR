"""
Regression test suite for Paytm exchange timestamp normalization, staleness
precedence, future timestamp detection, timezone ambiguity, reason priority,
and fail-closed order engine execution safety.

Step: PH4C-T2B2E4-P1-T1-R2
"""

import math
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import datetime as std_datetime
from datetime import timezone, timedelta
from unittest.mock import MagicMock, patch

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from broker.paytm.paytm_broker import PaytmBroker, BrokerQuote
from broker.utils.exceptions import BrokerException, OrderPlacementError
from core.live_risk_engine import LiveRiskEngine
from core.paytm_order_engine import PaytmOrderEngine


# =============================================================================
# DETERMINISTIC FROZEN CLOCK INFRASTRUCTURE
# =============================================================================
class MetaDateTime(type):
    """Metaclass ensuring isinstance(obj, FrozenDateTime) matches std_datetime.datetime."""
    def __instancecheck__(cls, instance):
        return isinstance(instance, std_datetime.datetime)

    def __getattr__(cls, name):
        return getattr(std_datetime.datetime, name)


class FrozenDateTime(metaclass=MetaDateTime):
    """
    Deterministic frozen datetime replacement for broker.paytm.paytm_broker.datetime.
    Freezes now() to a deterministic UTC anchor point (2026-11-23 12:00:00 UTC)
    to completely eliminate clock race conditions and jitter under extreme system load.
    """
    _frozen_utc = std_datetime.datetime(2026, 11, 23, 12, 0, 0, tzinfo=timezone.utc)

    def __new__(cls, *args, **kwargs):
        return std_datetime.datetime(*args, **kwargs)

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return cls._frozen_utc.replace(tzinfo=None)
        return cls._frozen_utc.astimezone(tz)

    @classmethod
    def fromtimestamp(cls, ts, tz=None):
        return std_datetime.datetime.fromtimestamp(ts, tz=tz)

    @classmethod
    def fromisoformat(cls, s):
        return std_datetime.datetime.fromisoformat(s)


# Module-level alias for test datetime creation pegged to the exact same frozen reference
datetime = FrozenDateTime


class BaseTimestampSafetyTestCase(unittest.TestCase):
    """Base setup for Paytm timestamp and staleness safety tests."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.audit_db_path = os.path.join(self.tmp_dir.name, "order_audit_test.db")

        # 1. Patch datetime in broker.paytm.paytm_broker with deterministic FrozenDateTime
        self.time_patcher = patch("broker.paytm.paytm_broker.datetime", FrozenDateTime)
        self.time_patcher.start()

        # 2. Patch LiveRiskEngine to verify zero side-effects on pre-trade risk
        self.mock_risk_engine = MagicMock()
        self.mock_risk_engine.validate_order = MagicMock()
        self.risk_get_instance_patcher = patch(
            "core.live_risk_engine.LiveRiskEngine.get_instance",
            return_value=self.mock_risk_engine,
        )
        self.risk_get_instance_patcher.start()
        self.risk_validate_patcher = patch(
            "core.live_risk_engine.LiveRiskEngine.validate_order",
            self.mock_risk_engine.validate_order,
        )
        self.risk_validate_patcher.start()

        # Mock PaytmBroker instance without real network or credential requirements
        self.broker = object.__new__(PaytmBroker)
        self.broker.logger = MagicMock()
        self.broker._data_provider = MagicMock()
        self.broker._freshness_policy = None
        self.broker.place_order = MagicMock(return_value="ORD_MOCK_12345")
        self.broker.client_id = "PM_TEST_SAFE"
        self.broker.is_connected = True

        # Initialize test order engine with isolated mock broker and test DB
        self.engine = PaytmOrderEngine(db_path=self.audit_db_path, broker=self.broker)
        self.engine.risk_tracker = MagicMock()
        self.engine._reserve_order_intent = MagicMock()

    def tearDown(self):
        try:
            self.risk_validate_patcher.stop()
        except Exception:
            pass
        try:
            self.risk_get_instance_patcher.stop()
        except Exception:
            pass
        try:
            self.time_patcher.stop()
        except Exception:
            pass
        try:
            self.tmp_dir.cleanup()
        except Exception:
            pass


# =============================================================================
# 1. STALENESS PRECEDENCE TESTS
# =============================================================================
class TestStalenessPrecedenceSafety(BaseTimestampSafetyTestCase):
    """
    Verifies that raw_is_stale=False can NEVER override computed staleness,
    and that missing, malformed, or aged quotes are strictly forced stale.
    """

    def test_missing_timestamp_with_raw_stale_false_forces_is_stale_true(self):
        """Missing timestamp + raw_is_stale=False must force is_stale=True."""
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": None,
            "is_stale": False,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertTrue(quote.is_stale)
        self.assertIsNone(quote.staleness_seconds)
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "MISSING_TIMESTAMP")

    def test_malformed_timestamp_with_raw_stale_false_forces_is_stale_true(self):
        """Malformed timestamp + raw_is_stale=False must force is_stale=True."""
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": "INVALID_TIMESTAMP_STRING",
            "is_stale": False,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertTrue(quote.is_stale)
        self.assertIsNone(quote.staleness_seconds)
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "MISSING_TIMESTAMP")

    def test_timestamp_older_than_900s_with_raw_stale_false_remains_stale(self):
        """Timestamp older than 900s + raw_is_stale=False must remain is_stale=True."""
        old_dt = datetime.now(timezone.utc) - timedelta(seconds=1200)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": old_dt,
            "is_stale": False,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertTrue(quote.is_stale)
        self.assertIsNotNone(quote.staleness_seconds)
        self.assertGreater(quote.staleness_seconds, 900.0)
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "STALE_QUOTE")

    def test_recent_timestamp_with_raw_stale_true_conservatively_stale(self):
        """Recent past timestamp + raw_is_stale=True must conservatively force is_stale=True."""
        recent_dt = datetime.now(timezone.utc) - timedelta(seconds=2)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": recent_dt,
            "is_stale": True,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertTrue(quote.is_stale)
        self.assertIsNotNone(quote.staleness_seconds)
        self.assertLess(quote.staleness_seconds, 10.0)
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "STALE_QUOTE")

    def test_raw_is_stale_false_cannot_override_computed_staleness(self):
        """Explicit confirmation that raw_is_stale=False never overrides computed staleness."""
        aged_dt = datetime.now(timezone.utc) - timedelta(seconds=901)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "TCS",
            "last_price": 3500.0,
            "source": "PAYTM_WEBSOCKET",
            "timestamp": aged_dt,
            "is_stale": False,
        }
        quote = self.broker.get_verified_quote("TCS")
        self.assertTrue(quote.is_stale)
        self.assertEqual(quote.reason, "STALE_QUOTE")


# =============================================================================
# 2. FUTURE TIMESTAMP SAFETY TESTS
# =============================================================================
class TestFutureTimestampSafety(BaseTimestampSafetyTestCase):
    """
    Verifies that future timestamps are strictly rejected, never clamped to 0.0s,
    and have staleness_seconds=None.
    Deterministic clock guarantees sub-second future timestamps (+100ms) remain strictly
    future under any scheduling delay or execution load.
    """

    def test_future_timestamp_with_raw_stale_false_forces_is_stale_true(self):
        """Future timestamp + raw_is_stale=False must force is_stale=True."""
        future_dt = datetime.now(timezone.utc) + timedelta(seconds=10)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "RELIANCE",
            "last_price": 2500.0,
            "source": "PAYTM_REST",
            "timestamp": future_dt,
            "is_stale": False,
        }
        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertTrue(quote.is_stale)
        self.assertIsNone(quote.staleness_seconds)
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "FUTURE_TIMESTAMP")

    def test_small_positive_future_delta_rejected(self):
        """Sub-second positive future delta (+100ms) must be rejected deterministically."""
        future_dt = datetime.now(timezone.utc) + timedelta(milliseconds=100)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "RELIANCE",
            "last_price": 2500.0,
            "source": "PAYTM_WEBSOCKET",
            "timestamp": future_dt,
        }
        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertTrue(quote.is_stale)
        self.assertIsNone(quote.staleness_seconds)
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "FUTURE_TIMESTAMP")

    def test_large_positive_future_delta_rejected(self):
        """Large positive future delta (+3600s) must be rejected."""
        future_dt = datetime.now(timezone.utc) + timedelta(hours=1)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "RELIANCE",
            "last_price": 2500.0,
            "source": "PAYTM_WEBSOCKET",
            "timestamp": future_dt,
        }
        quote = self.broker.get_verified_quote("RELIANCE")
        self.assertTrue(quote.is_stale)
        self.assertIsNone(quote.staleness_seconds)
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "FUTURE_TIMESTAMP")

    def test_future_timestamp_invariant_fields(self):
        """Ensures exact BrokerQuote fields for a future timestamp."""
        future_dt = datetime.now(timezone.utc) + timedelta(seconds=30)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "SBIN",
            "last_price": 600.0,
            "source": "PAYTM_REST",
            "timestamp": future_dt,
        }
        quote = self.broker.get_verified_quote("SBIN")
        self.assertEqual(quote.price, 600.0)
        self.assertEqual(quote.source, "PAYTM_REST")
        self.assertEqual(quote.timestamp, future_dt)
        self.assertIs(quote.is_stale, True)
        self.assertIsNone(quote.staleness_seconds)
        self.assertIs(quote.is_live_verified, False)
        self.assertEqual(quote.reason, "FUTURE_TIMESTAMP")

    def test_future_timestamp_never_clamped_to_zero_age(self):
        """Regression test ensuring staleness_seconds is None and NOT 0.0s."""
        future_dt = datetime.now(timezone.utc) + timedelta(seconds=1)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "SBIN",
            "last_price": 600.0,
            "source": "PAYTM_WEBSOCKET",
            "timestamp": future_dt,
        }
        quote = self.broker.get_verified_quote("SBIN")
        self.assertNotEqual(quote.staleness_seconds, 0.0)
        self.assertIsNone(quote.staleness_seconds)


# =============================================================================
# 3. TIMEZONE SAFETY TESTS
# =============================================================================
class TestTimezoneSafety(BaseTimestampSafetyTestCase):
    """
    Verifies that naive timestamps without timezone information fail closed,
    while valid timezone-aware formats and epoch counts normalize reliably.
    """

    def test_naive_iso_timestamp_fails_closed(self):
        """Naive ISO string without timezone info must be rejected as TIMEZONE_AMBIGUOUS_TIMESTAMP."""
        naive_str = "2026-11-23T14:10:00"
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "HDFCBANK",
            "last_price": 1600.0,
            "source": "PAYTM_REST",
            "timestamp": naive_str,
        }
        quote = self.broker.get_verified_quote("HDFCBANK")
        self.assertTrue(quote.is_stale)
        self.assertIsNone(quote.staleness_seconds)
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "TIMEZONE_AMBIGUOUS_TIMESTAMP")

    def test_naive_datetime_object_fails_closed(self):
        """Naive datetime object without tzinfo must be rejected as TIMEZONE_AMBIGUOUS_TIMESTAMP."""
        naive_dt = std_datetime.datetime(2026, 11, 23, 14, 10, 0)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "HDFCBANK",
            "last_price": 1600.0,
            "source": "PAYTM_REST",
            "timestamp": naive_dt,
        }
        quote = self.broker.get_verified_quote("HDFCBANK")
        self.assertTrue(quote.is_stale)
        self.assertIsNone(quote.staleness_seconds)
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "TIMEZONE_AMBIGUOUS_TIMESTAMP")

    def test_utc_iso_timestamp_with_z_preserves_valid_normalization(self):
        """UTC ISO string with 'Z' is correctly recognized as aware UTC."""
        utc_iso = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat().replace("+00:00", "Z")
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "HDFCBANK",
            "last_price": 1600.0,
            "source": "PAYTM_REST",
            "timestamp": utc_iso,
        }
        quote = self.broker.get_verified_quote("HDFCBANK")
        self.assertFalse(quote.is_stale)
        self.assertIsNotNone(quote.staleness_seconds)
        self.assertLess(quote.staleness_seconds, 10.0)
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "FRESHNESS_POLICY_UNCONFIGURED")

    def test_iso_timestamp_with_explicit_ist_offset(self):
        """ISO string with explicit +05:30 offset is correctly parsed across timezones."""
        ist_tz = timezone(timedelta(hours=5, minutes=30))
        ist_iso = (datetime.now(ist_tz) - timedelta(seconds=2)).isoformat()
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "HDFCBANK",
            "last_price": 1600.0,
            "source": "PAYTM_REST",
            "timestamp": ist_iso,
        }
        quote = self.broker.get_verified_quote("HDFCBANK")
        self.assertFalse(quote.is_stale)
        self.assertIsNotNone(quote.staleness_seconds)
        self.assertLess(quote.staleness_seconds, 10.0)
        self.assertEqual(quote.reason, "FRESHNESS_POLICY_UNCONFIGURED")

    def test_equivalent_utc_and_ist_representations(self):
        """Equivalent UTC and IST representations of the exact same instant yield identical staleness."""
        target_utc = datetime.now(timezone.utc) - timedelta(seconds=3)
        ist_tz = timezone(timedelta(hours=5, minutes=30))
        target_ist = target_utc.astimezone(ist_tz)

        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": target_utc.isoformat(),
        }
        q_utc = self.broker.get_verified_quote("INFY")

        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": target_ist.isoformat(),
        }
        q_ist = self.broker.get_verified_quote("INFY")

        self.assertIsNotNone(q_utc.staleness_seconds)
        self.assertIsNotNone(q_ist.staleness_seconds)
        self.assertAlmostEqual(q_utc.staleness_seconds, q_ist.staleness_seconds, delta=0.001)

    def test_epoch_seconds_normalization(self):
        """Epoch seconds are converted to timezone-aware UTC datetime."""
        sec = datetime.now(timezone.utc).timestamp() - 2.0
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_WEBSOCKET",
            "timestamp": sec,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_stale)
        self.assertIsNotNone(quote.staleness_seconds)
        self.assertEqual(quote.timestamp.tzinfo, timezone.utc)

    def test_epoch_milliseconds_normalization(self):
        """Epoch milliseconds are scaled by 1000 and converted to timezone-aware UTC datetime."""
        ms = (datetime.now(timezone.utc).timestamp() - 2.0) * 1000.0
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_WEBSOCKET",
            "timestamp": ms,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_stale)
        self.assertIsNotNone(quote.staleness_seconds)
        self.assertEqual(quote.timestamp.tzinfo, timezone.utc)

    def test_boolean_timestamp_not_interpreted_as_epoch(self):
        """Boolean True or False must not be converted to epoch second 1 or 0."""
        for bool_val in (True, False):
            self.broker._data_provider.get_quote.return_value = {
                "symbol": "INFY",
                "last_price": 1500.0,
                "source": "PAYTM_REST",
                "timestamp": bool_val,
            }
            quote = self.broker.get_verified_quote("INFY")
            self.assertTrue(quote.is_stale)
            self.assertIsNone(quote.staleness_seconds)
            self.assertFalse(quote.is_live_verified)
            self.assertEqual(quote.reason, "MISSING_TIMESTAMP")


# =============================================================================
# 4. VERIFICATION REASON PRIORITY TESTS
# =============================================================================
class TestVerificationReasonPriority(BaseTimestampSafetyTestCase):
    """
    Verifies that reason evaluation strictly respects priority:
    INVALID_PRICE > FUTURE_TIMESTAMP > UNVERIFIED_SOURCE > MISSING_TIMESTAMP >
    TIMEZONE_AMBIGUOUS_TIMESTAMP > STALE_QUOTE > FRESHNESS_POLICY_UNCONFIGURED.
    """

    def test_invalid_price_takes_priority_over_future_timestamp(self):
        """Non-positive price with future timestamp must yield INVALID_PRICE."""
        future_dt = datetime.now(timezone.utc) + timedelta(seconds=10)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": -50.0,
            "source": "PAYTM_REST",
            "timestamp": future_dt,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "INVALID_PRICE")

    def test_invalid_price_takes_priority_over_timezone_ambiguity(self):
        """Non-positive price with naive timestamp must yield INVALID_PRICE."""
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 0.0,
            "source": "PAYTM_REST",
            "timestamp": "2026-11-23T14:10:00",
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "INVALID_PRICE")

    def test_future_timestamp_takes_priority_over_unverified_source(self):
        """Future timestamp with secondary or unknown source yields FUTURE_TIMESTAMP."""
        future_dt = datetime.now(timezone.utc) + timedelta(seconds=10)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "YAHOO_SECONDARY",
            "timestamp": future_dt,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "FUTURE_TIMESTAMP")

    def test_missing_timestamp_takes_priority_over_stale_flag(self):
        """Missing timestamp yields MISSING_TIMESTAMP even if marked stale."""
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": None,
            "is_stale": True,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertEqual(quote.reason, "MISSING_TIMESTAMP")

    def test_timezone_ambiguity_takes_priority_over_stale_flag(self):
        """Naive timestamp yields TIMEZONE_AMBIGUOUS_TIMESTAMP."""
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": "2026-11-23T14:10:00",
            "is_stale": True,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertEqual(quote.reason, "TIMEZONE_AMBIGUOUS_TIMESTAMP")

    def test_stale_quote_reason_is_stale_quote(self):
        """Aged aware timestamp yields STALE_QUOTE."""
        old_dt = datetime.now(timezone.utc) - timedelta(seconds=1000)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": old_dt,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertEqual(quote.reason, "STALE_QUOTE")

    def test_unconfigured_policy_reason_is_freshness_policy_unconfigured(self):
        """Valid, fresh, aware quote yields FRESHNESS_POLICY_UNCONFIGURED when policy is None."""
        fresh_dt = datetime.now(timezone.utc) - timedelta(seconds=2)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": fresh_dt,
        }
        quote = self.broker.get_verified_quote("INFY")
        self.assertFalse(quote.is_live_verified)
        self.assertEqual(quote.reason, "FRESHNESS_POLICY_UNCONFIGURED")


# =============================================================================
# 5. ORDER EXECUTION SAFETY TESTS (HARDENED PRE-TRADE RISK GATES)
# =============================================================================
class TestOrderExecutionSafetyFailClosed(BaseTimestampSafetyTestCase):
    """
    Verifies that unverified quotes (future, naive, stale, missing) fail closed in
    PaytmOrderEngine before any risk tracker mutation, pending intent reservation,
    pre-trade risk engine validation, or broker dispatch.
    """

    def _setup_quote(self, payload: dict):
        base = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
        }
        base.update(payload)
        self.broker._data_provider.get_quote.return_value = base

    def test_future_timestamp_fails_closed_in_get_verified_market_price(self):
        """_get_verified_market_price rejects future timestamp with BrokerException."""
        future_dt = datetime.now(timezone.utc) + timedelta(seconds=10)
        self._setup_quote({"timestamp": future_dt})
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("INFY")
        self.assertIn("FUTURE_TIMESTAMP", str(ctx.exception))

        # Explicitly verify all 4 execution stages were not called
        self.engine._reserve_order_intent.assert_not_called()
        self.mock_risk_engine.validate_order.assert_not_called()
        self.engine.risk_tracker.record_fill.assert_not_called()
        self.broker.place_order.assert_not_called()

    def test_naive_timestamp_fails_closed_in_get_verified_market_price(self):
        """_get_verified_market_price rejects naive timestamp with BrokerException."""
        self._setup_quote({"timestamp": "2026-11-23T14:10:00"})
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("INFY")
        self.assertIn("TIMEZONE_AMBIGUOUS_TIMESTAMP", str(ctx.exception))

        # Explicitly verify all 4 execution stages were not called
        self.engine._reserve_order_intent.assert_not_called()
        self.mock_risk_engine.validate_order.assert_not_called()
        self.engine.risk_tracker.record_fill.assert_not_called()
        self.broker.place_order.assert_not_called()

    def test_stale_timestamp_fails_closed_in_get_verified_market_price(self):
        """_get_verified_market_price rejects stale timestamp with BrokerException."""
        stale_dt = datetime.now(timezone.utc) - timedelta(seconds=1200)
        self._setup_quote({"timestamp": stale_dt})
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("INFY")
        self.assertIn("STALE_QUOTE", str(ctx.exception))

        # Explicitly verify all 4 execution stages were not called
        self.engine._reserve_order_intent.assert_not_called()
        self.mock_risk_engine.validate_order.assert_not_called()
        self.engine.risk_tracker.record_fill.assert_not_called()
        self.broker.place_order.assert_not_called()

    def test_missing_timestamp_fails_closed_in_get_verified_market_price(self):
        """_get_verified_market_price rejects missing timestamp with BrokerException."""
        self._setup_quote({"timestamp": None})
        with self.assertRaises(BrokerException) as ctx:
            self.engine._get_verified_market_price("INFY")
        self.assertIn("MISSING_TIMESTAMP", str(ctx.exception))

        # Explicitly verify all 4 execution stages were not called
        self.engine._reserve_order_intent.assert_not_called()
        self.mock_risk_engine.validate_order.assert_not_called()
        self.engine.risk_tracker.record_fill.assert_not_called()
        self.broker.place_order.assert_not_called()

    def test_market_execution_blocks_before_intent_risk_or_dispatch(self):
        """MARKET execution rejects unverified quotes before intent, risk validation, fill, or dispatch."""
        test_payloads = [
            ({"timestamp": datetime.now(timezone.utc) + timedelta(seconds=10)}, "FUTURE_TIMESTAMP"),
            ({"timestamp": "2026-11-23T14:10:00"}, "TIMEZONE_AMBIGUOUS_TIMESTAMP"),
            ({"timestamp": datetime.now(timezone.utc) - timedelta(seconds=1200)}, "STALE_QUOTE"),
            ({"timestamp": None}, "MISSING_TIMESTAMP"),
        ]

        for payload, expected_reason in test_payloads:
            self.engine._reserve_order_intent.reset_mock()
            self.mock_risk_engine.validate_order.reset_mock()
            self.engine.risk_tracker.record_fill.reset_mock()
            self.broker.place_order.reset_mock()

            self._setup_quote(payload)
            with self.assertRaises(OrderPlacementError) as ctx:
                self.engine.execute_live_order("INFY", "BUY", 10, "MARKET")
            self.assertIn(expected_reason, str(ctx.exception))

            # Invariant checks: zero intent, zero risk validate, zero fill, zero broker dispatch
            self.engine._reserve_order_intent.assert_not_called()
            self.mock_risk_engine.validate_order.assert_not_called()
            self.engine.risk_tracker.record_fill.assert_not_called()
            self.broker.place_order.assert_not_called()

    def test_slm_execution_blocks_before_intent_risk_or_dispatch(self):
        """SL-M execution rejects unverified quotes before intent, risk validation, fill, or dispatch."""
        test_payloads = [
            ({"timestamp": datetime.now(timezone.utc) + timedelta(seconds=10)}, "FUTURE_TIMESTAMP"),
            ({"timestamp": "2026-11-23T14:10:00"}, "TIMEZONE_AMBIGUOUS_TIMESTAMP"),
            ({"timestamp": datetime.now(timezone.utc) - timedelta(seconds=1200)}, "STALE_QUOTE"),
            ({"timestamp": None}, "MISSING_TIMESTAMP"),
        ]

        for payload, expected_reason in test_payloads:
            self.engine._reserve_order_intent.reset_mock()
            self.mock_risk_engine.validate_order.reset_mock()
            self.engine.risk_tracker.record_fill.reset_mock()
            self.broker.place_order.reset_mock()

            self._setup_quote(payload)
            with self.assertRaises(OrderPlacementError) as ctx:
                self.engine.execute_live_order("INFY", "BUY", 10, "SL-M", trigger_price=1490.0)
            self.assertIn(expected_reason, str(ctx.exception))

            # Invariant checks: zero intent, zero risk validate, zero fill, zero broker dispatch
            self.engine._reserve_order_intent.assert_not_called()
            self.mock_risk_engine.validate_order.assert_not_called()
            self.engine.risk_tracker.record_fill.assert_not_called()
            self.broker.place_order.assert_not_called()

    def test_order_preview_blocks_without_mutation(self):
        """generate_order_preview rejects unverified quotes without mutating positions, risk, intent, or pnl."""
        self._setup_quote({"timestamp": datetime.now(timezone.utc) + timedelta(seconds=10)})
        with self.assertRaises((ValueError, BrokerException)) as ctx:
            self.engine.generate_order_preview("INFY", "BUY", 10, "MARKET")
        self.assertIn("FUTURE_TIMESTAMP", str(ctx.exception))

        self.engine._reserve_order_intent.assert_not_called()
        self.mock_risk_engine.validate_order.assert_not_called()
        self.engine.risk_tracker.record_fill.assert_not_called()
        self.broker.place_order.assert_not_called()


# =============================================================================
# 6. POLICY STATE AND ISOLATION TESTS
# =============================================================================
class TestPolicyStateAndIsolation(BaseTimestampSafetyTestCase):
    """
    Verifies that _freshness_policy remains strictly None, no test enables
    live verification, and no live API calls occur.
    """

    def test_freshness_policy_remains_none(self):
        """Confirms default _freshness_policy is None."""
        self.assertIsNone(self.broker._freshness_policy)

    def test_no_quote_can_become_live_verified_while_policy_is_none(self):
        """Even a pristine, fresh live quote cannot achieve is_live_verified=True while policy is None."""
        fresh_dt = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "TCS",
            "last_price": 3500.0,
            "source": "PAYTM_WEBSOCKET",
            "timestamp": fresh_dt,
            "is_stale": False,
        }
        quote = self.broker.get_verified_quote("TCS")
        self.assertIs(quote.is_live_verified, False)
        self.assertEqual(quote.reason, "FRESHNESS_POLICY_UNCONFIGURED")

    def test_zero_network_calls_during_all_evaluations(self):
        """Verifies that place_order, risk validation, intent, and fill are never invoked when verification fails."""
        self.broker._data_provider.get_quote.return_value = {
            "symbol": "INFY",
            "last_price": 1500.0,
            "source": "PAYTM_REST",
            "timestamp": None,
        }
        try:
            self.engine.execute_live_order("INFY", "BUY", 10, "MARKET")
        except Exception:
            pass
        self.engine._reserve_order_intent.assert_not_called()
        self.mock_risk_engine.validate_order.assert_not_called()
        self.engine.risk_tracker.record_fill.assert_not_called()
        self.broker.place_order.assert_not_called()


if __name__ == "__main__":
    unittest.main()
