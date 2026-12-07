"""
RAHUUL_RADAR — STEP 232-C: Paytm WebSocket NSE Index & Equity Segment Subscription Regression Tests
===================================================================================================
Automated regression test suite verifying the STEP 232-B NSE Index-aware subscription formatting
and Ordinary NSE Cash Equity compatibility in `market/paytm_websocket.py`:

1. Known NSE Index formatting (13, 25, 27, 442 produce INDEX preference dict).
2. Ordinary NSE Equity compatibility (2885, 11536, 1333, and other valid numeric IDs produce EQUITY preference dict).
3. Input validation & legacy fallback documentation (None, empty, whitespace, internal whitespace, unmapped symbol fallback).
4. Mixed subscription batches (mixed index/equity preferences, deterministic order preservation, deduplication).
5. Subscribe and unsubscribe consistency (both actions use identical formatters; bare IDs stored in subscribed_instruments;
   no formatted strings stored internally).
6. Reconnect / on-open replay (replayed subscriptions use the identical formatter, restoring Index as INDEX and Equity as EQUITY).
7. Backward compatibility & concurrency (signature compatibility, STEP 230-A callback snapshot thread safety preserved).

Strictly mocked and isolated in-process. Zero external network calls. Zero real broker connections.
"""

import os
import sys
import json
import logging
import threading
import unittest
from typing import List, Dict, Any, Optional
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from market.paytm_websocket import PaytmLiveBroadcast


class BasePaytmSegmentTestCase(unittest.TestCase):
    """Hermetic test fixture isolating PaytmLiveBroadcast without real network or broker sockets."""

    def setUp(self):
        self._orig_instance = getattr(PaytmLiveBroadcast, "_instance", None)
        PaytmLiveBroadcast._instance = None
        self.pb = PaytmLiveBroadcast(stale_timeout=5.0)

        self.sent_payloads: List[List[Dict[str, Any]]] = []
        self.fake_ws = MagicMock()
        self.fake_ws.send = lambda text: self.sent_payloads.append(json.loads(text))

        self.pb.ws = self.fake_ws
        self.pb._connected = True

    def tearDown(self):
        self.pb.disconnect()
        PaytmLiveBroadcast._instance = self._orig_instance


# -----------------------------------------------------------------------------
# 1. Known NSE Index Formatting
# -----------------------------------------------------------------------------
class TestNSEIndexFormatting(BasePaytmSegmentTestCase):
    """Verifies that all verified NSE Index security IDs format to official INDEX preference dict."""

    def test_01_nifty_index_id_13_formats_as_index(self):
        """1.1 NIFTY 50 security ID '13' formats to INDEX preference dict."""
        expected = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "INDEX",
            "exchangeType": "NSE",
            "scripId": "13",
        }
        self.assertEqual(self.pb._format_preference("13"), expected)

    def test_02_banknifty_index_id_25_formats_as_index(self):
        """1.2 BANKNIFTY security ID '25' formats to INDEX preference dict."""
        expected = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "INDEX",
            "exchangeType": "NSE",
            "scripId": "25",
        }
        self.assertEqual(self.pb._format_preference("25"), expected)

    def test_03_finnifty_index_id_27_formats_as_index(self):
        """1.3 FINNIFTY security ID '27' formats to INDEX preference dict."""
        expected = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "INDEX",
            "exchangeType": "NSE",
            "scripId": "27",
        }
        self.assertEqual(self.pb._format_preference("27"), expected)

    def test_04_midcpnifty_index_id_442_formats_as_index(self):
        """1.4 MIDCPNIFTY security ID '442' formats to INDEX preference dict."""
        expected = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "INDEX",
            "exchangeType": "NSE",
            "scripId": "442",
        }
        self.assertEqual(self.pb._format_preference("442"), expected)

    def test_05_integer_index_ids_format_as_index(self):
        """1.5 Integer inputs for index security IDs (13, 25, 27, 442) format to INDEX."""
        self.assertEqual(
            self.pb._format_preference(13),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
        )
        self.assertEqual(
            self.pb._format_preference(25),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "25"},
        )
        self.assertEqual(
            self.pb._format_preference(27),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "27"},
        )
        self.assertEqual(
            self.pb._format_preference(442),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "442"},
        )

    def test_06_padded_whitespace_index_ids_format_as_index(self):
        """1.6 Index security IDs with leading/trailing whitespace are trimmed and format to INDEX."""
        self.assertEqual(
            self.pb._format_preference("  13  "),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
        )
        self.assertEqual(
            self.pb._format_preference("\t25\n"),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "25"},
        )
        self.assertEqual(
            self.pb._format_preference(" 27 "),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "27"},
        )
        self.assertEqual(
            self.pb._format_preference(" 442 "),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "442"},
        )


# -----------------------------------------------------------------------------
# 2. Ordinary NSE Equity Compatibility
# -----------------------------------------------------------------------------
class TestNSEEquityFormatting(BasePaytmSegmentTestCase):
    """Verifies that ordinary NSE Cash Equity IDs continue formatting to official EQUITY preference dict."""

    def test_07_reliance_equity_id_2885_formats_as_equity(self):
        """2.1 Reliance Cash Equity ID '2885' formats to EQUITY preference dict."""
        expected = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "EQUITY",
            "exchangeType": "NSE",
            "scripId": "2885",
        }
        self.assertEqual(self.pb._format_preference("2885"), expected)

    def test_08_tcs_equity_id_11536_formats_as_equity(self):
        """2.2 TCS Cash Equity ID '11536' formats to EQUITY preference dict."""
        expected = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "EQUITY",
            "exchangeType": "NSE",
            "scripId": "11536",
        }
        self.assertEqual(self.pb._format_preference("11536"), expected)

    def test_09_hdfcbank_equity_id_1333_formats_as_equity(self):
        """2.3 HDFC Bank Cash Equity ID '1333' formats to EQUITY preference dict."""
        expected = {
            "actionType": "ADD",
            "modeType": "LTP",
            "scripType": "EQUITY",
            "exchangeType": "NSE",
            "scripId": "1333",
        }
        self.assertEqual(self.pb._format_preference("1333"), expected)

    def test_10_arbitrary_numeric_equity_ids_format_as_equity(self):
        """2.4 Non-index numeric security IDs format to EQUITY."""
        self.assertEqual(
            self.pb._format_preference(2885),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"},
        )
        self.assertEqual(
            self.pb._format_preference("1594"),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "1594"},
        )
        self.assertEqual(
            self.pb._format_preference("3045"),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "3045"},
        )
        self.assertEqual(
            self.pb._format_preference("999999"),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "999999"},
        )

    def test_11_legacy_unmapped_alphanumeric_symbol_passes_through_as_equity_fallback(self):
        """2.5 Documented legacy behavior: unmapped symbol string falls back to EQUITY format."""
        # When an unmapped symbol is not yet resolved to a numeric ID, it falls back to EQUITY
        self.assertEqual(
            self.pb._format_preference("RELIANCE"),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "RELIANCE"},
        )
        self.assertEqual(
            self.pb._format_preference("TCS"),
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "TCS"},
        )


# -----------------------------------------------------------------------------
# 3. Input Validation & Edge Cases
# -----------------------------------------------------------------------------
class TestInputValidation(BasePaytmSegmentTestCase):
    """Verifies that invalid, empty, or malformed subscription identifiers are rejected safely."""

    def test_12_none_identifier_returns_none(self):
        """3.1 None input returns None."""
        self.assertIsNone(self.pb._format_preference(None))

    def test_13_empty_string_returns_none(self):
        """3.2 Empty string returns None."""
        self.assertIsNone(self.pb._format_preference(""))

    def test_14_whitespace_only_string_returns_none(self):
        """3.3 Whitespace-only string returns None."""
        self.assertIsNone(self.pb._format_preference("   "))
        self.assertIsNone(self.pb._format_preference("\t\n\r"))

    def test_15_string_with_internal_whitespace_returns_none(self):
        """3.4 Identifiers with internal whitespace are rejected as invalid."""
        self.assertIsNone(self.pb._format_preference("13 25"))
        self.assertIsNone(self.pb._format_preference("NIFTY 50"))
        self.assertIsNone(self.pb._format_preference("RELIANCE EQ"))

    def test_16_invalid_identifiers_skipped_in_outbound_payload(self):
        """3.5 Invalid identifiers are omitted from the outbound preferences list."""
        self.pb._send_subscription(["", None, "   ", "2885", "13 25", "13"], "SUBSCRIBE")

        self.assertEqual(len(self.sent_payloads), 1)
        prefs = self.sent_payloads[0]
        expected = [
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
        ]
        self.assertEqual(prefs, expected)

    def test_17_all_invalid_batch_sends_no_outbound_frame(self):
        """3.6 If all security IDs in a batch are invalid, no WebSocket frame is sent."""
        self.pb._send_subscription([None, "", "   ", "bad id with space"], "SUBSCRIBE")
        self.assertEqual(len(self.sent_payloads), 0, "No payload should be sent for all-invalid batch")


# -----------------------------------------------------------------------------
# 4. Mixed Subscription Batches
# -----------------------------------------------------------------------------
class TestMixedSubscriptionBatches(BasePaytmSegmentTestCase):
    """Verifies mixed index/equity batches, order preservation, and deduplication."""

    def test_18_mixed_index_and_equity_batch_formats_respective_preferences(self):
        """4.1 Mixed batch correctly applies INDEX to index IDs and EQUITY to equity IDs."""
        self.pb._send_subscription(["13", "2885", "25", "11536", "442", "1333"], "SUBSCRIBE")

        self.assertEqual(len(self.sent_payloads), 1)
        prefs = self.sent_payloads[0]
        expected = [
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "25"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "11536"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "442"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "1333"},
        ]
        self.assertEqual(prefs, expected)

    def test_19_batch_order_is_strictly_preserved(self):
        """4.2 Outbound preferences list strictly preserves input order."""
        batch_1 = ["2885", "13", "11536", "25"]
        self.pb._send_subscription(batch_1, "SUBSCRIBE")
        self.assertEqual(
            self.sent_payloads[0],
            [
                {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"},
                {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
                {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "11536"},
                {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "25"},
            ],
        )

        self.sent_payloads.clear()
        batch_2 = ["25", "11536", "13", "2885"]
        self.pb._send_subscription(batch_2, "SUBSCRIBE")
        self.assertEqual(
            self.sent_payloads[0],
            [
                {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "25"},
                {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "11536"},
                {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
                {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"},
            ],
        )

    def test_20_duplicate_ids_in_same_batch_deduplicated(self):
        """4.3 Duplicate IDs in a single batch produce exactly one preference string."""
        self.pb._send_subscription(["13", "13", "2885", "2885", "13"], "SUBSCRIBE")

        self.assertEqual(len(self.sent_payloads), 1)
        prefs = self.sent_payloads[0]
        expected = [
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"},
        ]
        self.assertEqual(prefs, expected)

    def test_21_whitespace_padded_duplicates_deduplicated(self):
        """4.4 Trimmed duplicates (e.g. '13' and ' 13 ') produce exactly one preference string."""
        self.pb._send_subscription(["13", " 13 ", "\t13\n", "2885", " 2885 "], "SUBSCRIBE")

        self.assertEqual(len(self.sent_payloads), 1)
        prefs = self.sent_payloads[0]
        expected = [
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"},
        ]
        self.assertEqual(prefs, expected)

    def test_22_mixed_valid_and_invalid_batch_filters_invalid_silently(self):
        """4.5 Mixed batch with empty strings and invalid tokens filters them without raising."""
        self.pb._send_subscription(["13", "", "2885", None, "   ", "27"], "SUBSCRIBE")

        self.assertEqual(len(self.sent_payloads), 1)
        prefs = self.sent_payloads[0]
        expected = [
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "27"},
        ]
        self.assertEqual(prefs, expected)


# -----------------------------------------------------------------------------
# 5. Subscribe and Unsubscribe Consistency
# -----------------------------------------------------------------------------
class TestSubscribeUnsubscribeConsistency(BasePaytmSegmentTestCase):
    """Verifies subscribe() and unsubscribe() behaviors and bare-ID storage."""

    def test_23_subscribe_sends_index_preference_for_index_ids(self):
        """5.1 subscribe() sends INDEX preferences for known index IDs."""
        self.pb.subscribe(["13", "25"])

        self.assertEqual(len(self.sent_payloads), 1)
        payload = self.sent_payloads[0]
        expected = [
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "25"},
        ]
        self.assertEqual(payload, expected)

    def test_24_subscribe_sends_equity_preference_for_equity_ids(self):
        """5.2 subscribe() sends EQUITY preferences for ordinary equity IDs."""
        self.pb.subscribe(["2885", "11536"])

        self.assertEqual(len(self.sent_payloads), 1)
        payload = self.sent_payloads[0]
        expected = [
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"},
            {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "11536"},
        ]
        self.assertEqual(payload, expected)

    def test_25_unsubscribe_sends_index_preference_for_index_ids(self):
        """5.3 unsubscribe() sends INDEX preferences when removing an active index subscription."""
        self.pb.subscribe(["13"])
        self.sent_payloads.clear()

        self.pb.unsubscribe(["13"])
        self.assertEqual(len(self.sent_payloads), 1)
        payload = self.sent_payloads[0]
        expected = [
            {"actionType": "REMOVE", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"},
        ]
        self.assertEqual(payload, expected)

    def test_26_unsubscribe_sends_equity_preference_for_equity_ids(self):
        """5.4 unsubscribe() sends EQUITY preferences when removing an active equity subscription."""
        self.pb.subscribe(["2885"])
        self.sent_payloads.clear()

        self.pb.unsubscribe(["2885"])
        self.assertEqual(len(self.sent_payloads), 1)
        payload = self.sent_payloads[0]
        expected = [
            {"actionType": "REMOVE", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"},
        ]
        self.assertEqual(payload, expected)

    def test_27_subscribed_instruments_stores_bare_ids_only(self):
        """5.5 subscribed_instruments strictly stores bare security IDs (strings)."""
        self.pb.subscribe(["13", "2885", "25", "11536"])

        self.assertIn("13", self.pb.subscribed_instruments)
        self.assertIn("2885", self.pb.subscribed_instruments)
        self.assertIn("25", self.pb.subscribed_instruments)
        self.assertIn("11536", self.pb.subscribed_instruments)

    def test_28_subscribed_instruments_never_contains_formatted_preference_strings(self):
        """5.6 subscribed_instruments NEVER contains colon-delimited formatted preferences."""
        self.pb.subscribe(["13", "2885"])

        for item in self.pb.subscribed_instruments:
            self.assertNotIn(":", item, f"Internal subscription ID must not contain colon: {item}")
            self.assertNotIn("NSE", item, f"Internal subscription ID must not contain exchange prefix: {item}")
            self.assertNotIn("INDEX", item, f"Internal subscription ID must not contain segment: {item}")
            self.assertNotIn("EQUITY", item, f"Internal subscription ID must not contain segment: {item}")

    def test_29_repeated_subscribe_is_suppressed_and_sends_zero_frames(self):
        """5.7 Repeated subscribe() for already subscribed IDs sends zero duplicate WebSocket frames."""
        self.pb.subscribe(["13", "2885"])
        self.assertEqual(len(self.sent_payloads), 1)

        self.sent_payloads.clear()
        # Repeated call with same IDs
        self.pb.subscribe(["13", "2885"])
        self.assertEqual(len(self.sent_payloads), 0, "No duplicate frames should be sent")

    def test_30_unsubscribe_unsubscribed_id_sends_zero_frames(self):
        """5.8 Unsubscribing an ID that is not currently subscribed sends zero WebSocket frames."""
        self.pb.unsubscribe(["999999"])
        self.assertEqual(len(self.sent_payloads), 0)


# -----------------------------------------------------------------------------
# 6. Reconnect / On-Open Replay
# -----------------------------------------------------------------------------
class TestReconnectReplay(BasePaytmSegmentTestCase):
    """Verifies that automatic subscription restoration preserves segment-aware formatting."""

    def test_31_on_open_replays_index_subscriptions_as_index(self):
        """6.1 Replay of stored index IDs formats to INDEX preference dict."""
        self.pb.subscribed_instruments.add("13")
        self.pb.subscribed_instruments.add("25")

        self.pb._on_open(self.fake_ws)

        self.assertEqual(len(self.sent_payloads), 1)
        prefs = self.sent_payloads[0]
        self.assertEqual(len(prefs), 2)
        expected_13 = {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"}
        expected_25 = {"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "25"}
        self.assertIn(expected_13, prefs)
        self.assertIn(expected_25, prefs)

    def test_32_on_open_replays_equity_subscriptions_as_equity(self):
        """6.2 Replay of stored equity IDs formats to EQUITY preference dict."""
        self.pb.subscribed_instruments.add("2885")
        self.pb.subscribed_instruments.add("11536")

        self.pb._on_open(self.fake_ws)

        self.assertEqual(len(self.sent_payloads), 1)
        prefs = self.sent_payloads[0]
        self.assertEqual(len(prefs), 2)
        expected_2885 = {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"}
        expected_11536 = {"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "11536"}
        self.assertIn(expected_2885, prefs)
        self.assertIn(expected_11536, prefs)

    def test_33_on_open_replays_mixed_subscriptions_correctly(self):
        """6.3 Replay of mixed index and equity IDs formats each ID to its respective segment."""
        self.pb.subscribed_instruments.update(["13", "2885", "442", "1333"])

        self.pb._on_open(self.fake_ws)

        self.assertEqual(len(self.sent_payloads), 1)
        prefs = self.sent_payloads[0]
        self.assertEqual(len(prefs), 4)
        self.assertIn({"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "13"}, prefs)
        self.assertIn({"actionType": "ADD", "modeType": "LTP", "scripType": "INDEX", "exchangeType": "NSE", "scripId": "442"}, prefs)
        self.assertIn({"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "2885"}, prefs)
        self.assertIn({"actionType": "ADD", "modeType": "LTP", "scripType": "EQUITY", "exchangeType": "NSE", "scripId": "1333"}, prefs)

    def test_34_on_open_with_empty_subscriptions_sends_zero_frames(self):
        """6.4 Replay with no active subscriptions sends zero frames on connection open."""
        self.pb.subscribed_instruments.clear()
        self.pb._on_open(self.fake_ws)
        self.assertEqual(len(self.sent_payloads), 0)


# -----------------------------------------------------------------------------
# 7. Backward Compatibility & Concurrency
# -----------------------------------------------------------------------------
class TestBackwardCompatibilityAndConcurrency(BasePaytmSegmentTestCase):
    """Verifies that existing APIs, signatures, and concurrency guarantees remain untouched."""

    def test_35_subscribe_signature_and_return_type_compatible(self):
        """7.1 subscribe() accepts List[str] and returns None."""
        res = self.pb.subscribe(["2885"])
        self.assertIsNone(res)

    def test_36_unsubscribe_signature_and_return_type_compatible(self):
        """7.2 unsubscribe() accepts List[str] and returns None."""
        res = self.pb.unsubscribe(["2885"])
        self.assertIsNone(res)

    def test_37_step230_callback_snapshot_concurrency_preserved(self):
        """7.3 STEP 230-A callback snapshot iteration under _lock is intact."""
        execution_order = []

        def cb1(tick):
            execution_order.append("cb1")
            # Reentrancy: remove cb1 during its own invocation
            self.pb.remove_callback(cb1)

        def cb2(tick):
            execution_order.append("cb2")

        self.pb.add_callback(cb1)
        self.pb.add_callback(cb2)

        # Dispatch message
        tick_msg = json.dumps({"data": [{"security_id": "13", "last_price": 24200.0, "volume": 100}]})
        self.pb._on_message(self.fake_ws, tick_msg)

        self.assertEqual(execution_order, ["cb1", "cb2"])
        # Callback 1 removed itself cleanly without deadlock
        self.assertNotIn(cb1, self.pb.callbacks)
        self.assertIn(cb2, self.pb.callbacks)

    def test_38_thread_safe_tick_cache_and_vol_cache_hydration_preserved(self):
        """7.4 tick_cache and vol_cache are updated for index IDs prior to callback dispatch."""
        observed_ltp = None
        observed_vol = None

        def inspector_cb(tick):
            nonlocal observed_ltp, observed_vol
            observed_ltp = self.pb.get_cached_ltp("13")
            observed_vol = self.pb.get_cached_vol("13")

        self.pb.add_callback(inspector_cb)

        tick_msg = json.dumps({"data": [{"security_id": "13", "last_price": 24250.75, "volume": 50000}]})
        self.pb._on_message(self.fake_ws, tick_msg)

        self.assertEqual(observed_ltp, 24250.75)
        self.assertEqual(observed_vol, 50000)
        self.assertEqual(self.pb.get_cached_ltp("13"), 24250.75)
        self.assertEqual(self.pb.get_cached_vol("13"), 50000)


if __name__ == "__main__":
    unittest.main()
