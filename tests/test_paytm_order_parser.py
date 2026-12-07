"""
Permanent Automated Regression Tests for Paytm Order Parser
Validates:
- Order type normalization (LMT, SLM, SL, LIMIT, STOP_LOSS, unmapped MKT)
- Lifecycle status extraction (display_status primary, order_status fallback, raw status preservation)
- Status allowlist safety (FAILURE -> UNKNOWN, no false terminal state transitions)
- Strict field ownership (quantity, traded_qty, remaining_quantity, avg_traded_price)
- Order preservation vs malformed dropping semantics
- Strictly mocked HTTP boundaries with zero network / broker access
"""

import unittest
from unittest.mock import patch, MagicMock
import os
import sys

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from broker.paytm.paytm_broker import PaytmBroker
from broker.models.order import OrderType, OrderStatus


class TestPaytmOrderParser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Set dummy credentials to satisfy PaytmBroker init validation
        os.environ["PAYTM_API_KEY"] = "MOCK_KEY"
        os.environ["PAYTM_API_SECRET"] = "MOCK_SECRET"

    def setUp(self):
        # Never connect to real broker or provider
        with patch("broker.paytm.paytm_broker.PaytmMoneyProvider"):
            self.broker = PaytmBroker()
        self.broker.is_connected = True
        self.broker._headers = {"x-jwt-token": "MOCK_TOKEN", "Content-Type": "application/json"}

    # =========================================================================
    # A. ORDER TYPE PARSING
    # =========================================================================
    def test_order_type_lmt_maps_to_limit(self):
        """Documented response abbreviation LMT maps to OrderType.LIMIT."""
        self.assertEqual(self.broker._parse_order_type("LMT"), OrderType.LIMIT)
        self.assertEqual(self.broker._parse_order_type("lmt"), OrderType.LIMIT)

    def test_order_type_slm_maps_to_stop_loss_market(self):
        """Documented response abbreviation SLM maps to OrderType.STOP_LOSS_MARKET."""
        self.assertEqual(self.broker._parse_order_type("SLM"), OrderType.STOP_LOSS_MARKET)
        self.assertEqual(self.broker._parse_order_type("slm"), OrderType.STOP_LOSS_MARKET)

    def test_order_type_sl_maps_to_stop_loss(self):
        """Documented response abbreviation SL maps to OrderType.STOP_LOSS."""
        self.assertEqual(self.broker._parse_order_type("SL"), OrderType.STOP_LOSS)
        self.assertEqual(self.broker._parse_order_type("sl"), OrderType.STOP_LOSS)

    def test_existing_supported_textual_order_types(self):
        """Existing textual order types remain supported."""
        self.assertEqual(self.broker._parse_order_type("LIMIT"), OrderType.LIMIT)
        self.assertEqual(self.broker._parse_order_type("MARKET"), OrderType.MARKET)
        self.assertEqual(self.broker._parse_order_type("STOP_LOSS"), OrderType.STOP_LOSS)
        self.assertEqual(self.broker._parse_order_type("SL_M"), OrderType.STOP_LOSS_MARKET)
        self.assertEqual(self.broker._parse_order_type("STOP_LOSS_MARKET"), OrderType.STOP_LOSS_MARKET)

    def test_order_type_mkt_remains_unmapped(self):
        """
        MKT is unmapped as intended because official documentation specifies that
        market orders are unsupported as an explicit order placement type, and no
        authentic response fixture exists in the repository proving MKT returns.
        """
        self.assertIsNone(self.broker._parse_order_type("MKT"))
        self.assertIsNone(self.broker._parse_order_type("mkt"))

    def test_order_type_invalid_and_ambiguous_values(self):
        """Unrecognized, empty, boolean, or None order types return None."""
        self.assertIsNone(self.broker._parse_order_type(None))
        self.assertIsNone(self.broker._parse_order_type(""))
        self.assertIsNone(self.broker._parse_order_type(True))
        self.assertIsNone(self.broker._parse_order_type(False))
        self.assertIsNone(self.broker._parse_order_type("UNRECOGNIZED_TYPE"))

    # =========================================================================
    # B. STATUS EXTRACTION
    # =========================================================================
    def test_display_status_executed_maps_to_complete(self):
        self.assertEqual(self.broker._parse_order_status("Executed"), OrderStatus.COMPLETE)
        self.assertEqual(self.broker._parse_order_status("EXECUTED"), OrderStatus.COMPLETE)

    def test_display_status_trigger_pending_maps_to_trigger_pending(self):
        self.assertEqual(self.broker._parse_order_status("Trigger Pending"), OrderStatus.TRIGGER_PENDING)
        self.assertEqual(self.broker._parse_order_status("TRIGGER_PENDING"), OrderStatus.TRIGGER_PENDING)

    def test_display_status_partially_filled_maps_to_partially_filled(self):
        self.assertEqual(self.broker._parse_order_status("Partially Filled"), OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(self.broker._parse_order_status("PARTIALLY_FILLED"), OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(self.broker._parse_order_status("Partially Executed"), OrderStatus.PARTIALLY_FILLED)

    def test_display_status_cancelled_maps_to_cancelled(self):
        self.assertEqual(self.broker._parse_order_status("Cancelled"), OrderStatus.CANCELLED)
        self.assertEqual(self.broker._parse_order_status("Canceled"), OrderStatus.CANCELLED)

    def test_display_status_rejected_maps_to_rejected(self):
        self.assertEqual(self.broker._parse_order_status("Rejected"), OrderStatus.REJECTED)
        self.assertEqual(self.broker._parse_order_status("FAILED"), OrderStatus.REJECTED)

    def test_order_status_fallback_when_display_status_missing(self):
        """Recognized order_status is used as fallback when display_status is missing."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {
                    "order_no": "ORD_OS_1",
                    "symbol": "TCS",
                    "quantity": 10,
                    "order_type": "LIMIT",
                    "order_status": "open"
                }
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].status, OrderStatus.OPEN)
        self.assertEqual(orders[0].raw_status, "open")

    def test_order_status_fallback_when_display_status_unrecognized(self):
        """Recognized order_status is used as fallback when display_status is unrecognized."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {
                    "order_no": "ORD_OS_2",
                    "symbol": "INFY",
                    "quantity": 20,
                    "order_type": "LMT",
                    "display_status": "CUSTOM_GATEWAY_TOKEN",
                    "order_status": "cancelled"
                }
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].status, OrderStatus.CANCELLED)
        self.assertEqual(orders[0].raw_status, "cancelled")

    def test_item_status_alone_not_trusted_as_lifecycle_status(self):
        """item.status alone must never be trusted as a lifecycle status."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {
                    "order_no": "ORD_STAT_1",
                    "symbol": "RELIANCE",
                    "quantity": 5,
                    "order_type": "LIMIT",
                    "status": "Complete"
                }
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].status, OrderStatus.UNKNOWN)
        self.assertEqual(orders[0].raw_status, "Complete")

    def test_item_status_failure_must_not_create_rejected(self):
        """item.status='failure' must not create OrderStatus.REJECTED."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {
                    "order_no": "ORD_STAT_2",
                    "symbol": "SBIN",
                    "quantity": 100,
                    "order_type": "LIMIT",
                    "status": "failure"
                }
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].status, OrderStatus.UNKNOWN)
        self.assertEqual(orders[0].raw_status, "failure")

    def test_unknown_status_remains_unknown_and_preserves_raw_status(self):
        """Unrecognized status remains UNKNOWN and preserves original raw value."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {
                    "order_no": "ORD_UNK_1",
                    "symbol": "HDFCBANK",
                    "quantity": 15,
                    "order_type": "LMT",
                    "display_status": "EXCHANGE_QUEUED"
                }
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].status, OrderStatus.UNKNOWN)
        self.assertEqual(orders[0].raw_status, "EXCHANGE_QUEUED")

    # =========================================================================
    # C. QUANTITY AND PRICE EXTRACTION
    # =========================================================================
    def test_fully_filled_order_quantities_and_price(self):
        """Fully filled order extracts total quantity, traded_qty, remaining_quantity, and avg_traded_price."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {
                    "order_no": "ORD_FILL_1",
                    "symbol": "TCS",
                    "quantity": "100",
                    "traded_qty": "100",
                    "remaining_quantity": "0",
                    "avg_traded_price": "3500.50",
                    "order_type": "LMT",
                    "display_status": "Executed"
                }
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        o = orders[0]
        self.assertEqual(o.qty, 100)
        self.assertEqual(o.filled_qty, 100)
        self.assertEqual(o.pending_qty, 0)
        self.assertEqual(o.average_price, 3500.50)

    def test_partially_filled_order_quantities_and_price(self):
        """Partially filled order extracts total quantity, partial traded_qty, remaining_quantity, and avg_traded_price."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {
                    "order_no": "ORD_PART_1",
                    "symbol": "INFY",
                    "quantity": "100",
                    "traded_qty": "40",
                    "remaining_quantity": "60",
                    "avg_traded_price": "1450.25",
                    "order_type": "LMT",
                    "display_status": "Partially Filled"
                }
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        o = orders[0]
        self.assertEqual(o.qty, 100)
        self.assertEqual(o.filled_qty, 40)
        self.assertEqual(o.pending_qty, 60)
        self.assertEqual(o.average_price, 1450.25)
        self.assertEqual(o.status, OrderStatus.PARTIALLY_FILLED)

    def test_field_constants_ownership(self):
        """Verify exact field constants ownership; do not use unverified fallbacks."""
        self.assertEqual(self.broker._FIELD_FILLED_QTY, ("traded_qty",))
        self.assertEqual(self.broker._FIELD_PENDING_QTY, ("remaining_quantity",))
        self.assertEqual(self.broker._FIELD_AVG_PRICE, ("avg_traded_price",))

    def test_non_order_book_fields_ignored_in_extraction(self):
        """
        Verify that Trade Book fields (traded_quantity) and market fields (average_traded_price, average_price)
        are NOT extracted as Order Book fields.
        """
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {
                    "order_no": "ORD_NON_OB_1",
                    "symbol": "WIPRO",
                    "quantity": 50,
                    "traded_quantity": 50,  # Trade Book field, must NOT be extracted
                    "average_traded_price": 450.0,  # Market VWAP field, must NOT be extracted
                    "average_price": 450.0,  # Postback field, must NOT be extracted
                    "order_type": "LMT",
                    "display_status": "Executed"
                }
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        o = orders[0]
        self.assertIsNone(o.filled_qty)
        self.assertIsNone(o.average_price)

    # =========================================================================
    # D. ORDER PRESERVATION
    # =========================================================================
    def test_valid_lmt_order_is_retained(self):
        """Valid LMT order is retained in returned orders."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [{"order_no": "ORD_LMT", "symbol": "TCS", "quantity": 10, "order_type": "LMT"}]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].order_type, OrderType.LIMIT)

    def test_valid_slm_order_is_retained(self):
        """Valid SLM order is retained in returned orders."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [{"order_no": "ORD_SLM", "symbol": "INFY", "quantity": 10, "order_type": "SLM"}]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].order_type, OrderType.STOP_LOSS_MARKET)

    def test_unknown_lifecycle_status_order_is_retained(self):
        """An order with UNKNOWN status is NOT dropped; it is preserved."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [{"order_no": "ORD_UNK", "symbol": "SBIN", "quantity": 10, "order_type": "LMT", "display_status": "CUSTOM_FLOW"}]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].status, OrderStatus.UNKNOWN)

    def test_missing_status_fields_order_is_retained_as_unknown(self):
        """An order missing all status fields is retained as UNKNOWN."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [{"order_no": "ORD_NO_STAT", "symbol": "HDFC", "quantity": 10, "order_type": "LMT"}]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].status, OrderStatus.UNKNOWN)
        self.assertIsNone(orders[0].raw_status)

    def test_unrecognized_order_type_is_skipped(self):
        """An order with unrecognized order type is skipped (logged and dropped)."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [{"order_no": "ORD_INVALID_OT", "symbol": "TITAN", "quantity": 10, "order_type": "UNSUPPORTED_TYPE"}]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 0)

    def test_unmapped_mkt_order_type_is_skipped(self):
        """An order with MKT order type is skipped as unmapped."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [{"order_no": "ORD_MKT", "symbol": "TITAN", "quantity": 10, "order_type": "MKT"}]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 0)

    def test_missing_or_invalid_quantity_is_skipped(self):
        """An order with missing or non-integer quantity is skipped."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {"order_no": "ORD_NO_QTY", "symbol": "TITAN", "order_type": "LMT"},
                {"order_no": "ORD_FLOAT_QTY", "symbol": "TITAN", "quantity": 10.5, "order_type": "LMT"},
                {"order_no": "ORD_NEG_QTY", "symbol": "TITAN", "quantity": -5, "order_type": "LMT"}
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 0)

    # =========================================================================
    # E. TRANSACTION SIDE (TXN_TYPE) EXTRACTION
    # =========================================================================
    def test_parse_txn_type_valid_values(self):
        """Strict normalization accepts BUY, SELL, Buy, Sell, and trimmed variants."""
        self.assertEqual(self.broker._parse_txn_type("Buy"), "BUY")
        self.assertEqual(self.broker._parse_txn_type("Sell"), "SELL")
        self.assertEqual(self.broker._parse_txn_type("BUY"), "BUY")
        self.assertEqual(self.broker._parse_txn_type("SELL"), "SELL")
        self.assertEqual(self.broker._parse_txn_type("  buy  "), "BUY")
        self.assertEqual(self.broker._parse_txn_type("  sell  "), "SELL")

    def test_parse_txn_type_invalid_and_absent_values(self):
        """Rejects None, empty, whitespace, shorthand, invalid, booleans, and numerics."""
        self.assertIsNone(self.broker._parse_txn_type(None))
        self.assertIsNone(self.broker._parse_txn_type(""))
        self.assertIsNone(self.broker._parse_txn_type("   "))
        self.assertIsNone(self.broker._parse_txn_type("B"))
        self.assertIsNone(self.broker._parse_txn_type("S"))
        self.assertIsNone(self.broker._parse_txn_type("b"))
        self.assertIsNone(self.broker._parse_txn_type("s"))
        self.assertIsNone(self.broker._parse_txn_type("INVALID"))
        self.assertIsNone(self.broker._parse_txn_type(True))
        self.assertIsNone(self.broker._parse_txn_type(False))
        self.assertIsNone(self.broker._parse_txn_type(123))
        self.assertIsNone(self.broker._parse_txn_type(10.5))

    def test_get_orders_extracts_valid_transaction_types(self):
        """get_orders() populates action='BUY' and action='SELL' correctly from txn_type."""
        cases = [
            ("Buy", "BUY"),
            ("Sell", "SELL"),
            ("BUY", "BUY"),
            ("SELL", "SELL"),
            ("  buy  ", "BUY"),
            ("  sell  ", "SELL"),
        ]
        for raw_val, expected in cases:
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.content = b"true"
            mock_resp.json.return_value = {
                "status": "success",
                "data": [
                    {
                        "order_no": f"ORD_TXN_{expected}",
                        "symbol": "TCS",
                        "quantity": 10,
                        "order_type": "LMT",
                        "txn_type": raw_val,
                    }
                ]
            }
            with patch("requests.get", return_value=mock_resp):
                orders = self.broker.get_orders()
            self.assertEqual(len(orders), 1)
            self.assertEqual(orders[0].action, expected, f"Failed for txn_type={raw_val!r}")

    def test_get_orders_invalid_or_absent_txn_type_leaves_action_none(self):
        """get_orders() leaves action=None for missing, null, empty, shorthand, or unrecognized txn_type."""
        cases = [
            ({}, "missing"),
            ({"txn_type": None}, "null"),
            ({"txn_type": ""}, "empty"),
            ({"txn_type": "   "}, "whitespace"),
            ({"txn_type": "B"}, "shorthand B"),
            ({"txn_type": "S"}, "shorthand S"),
            ({"txn_type": "INVALID"}, "invalid string"),
            ({"txn_type": True}, "boolean"),
            ({"txn_type": 1}, "numeric int"),
        ]
        for extra_fields, label in cases:
            item = {
                "order_no": "ORD_NO_SIDE",
                "symbol": "INFY",
                "quantity": 10,
                "order_type": "LMT",
            }
            item.update(extra_fields)
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.content = b"true"
            mock_resp.json.return_value = {"status": "success", "data": [item]}
            with patch("requests.get", return_value=mock_resp):
                orders = self.broker.get_orders()
            self.assertEqual(len(orders), 1)
            self.assertIsNone(orders[0].action, f"Expected action=None for case {label}")

    def test_get_orders_no_inference_when_txn_type_absent(self):
        """Action remains None even when quantity, price, order_type, and status are provided."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {
                    "order_no": "ORD_NO_INFER",
                    "symbol": "RELIANCE",
                    "quantity": 50,
                    "price": 2500.0,
                    "trigger_price": 2490.0,
                    "order_type": "LMT",
                    "display_status": "Executed",
                    "status": "COMPLETE",
                    "traded_qty": 50,
                    "avg_traded_price": 2500.0,
                }
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 1)
        o = orders[0]
        self.assertIsNone(o.action)
        self.assertEqual(o.qty, 50)
        self.assertEqual(o.price, 2500.0)
        self.assertEqual(o.trigger_price, 2490.0)
        self.assertEqual(o.order_type, OrderType.LIMIT)
        self.assertEqual(o.status, OrderStatus.COMPLETE)

    def test_get_orders_regression_preserves_all_order_fields_with_action(self):
        """Verify side extraction does not mutate or displace other extracted order fields."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"true"
        mock_resp.json.return_value = {
            "status": "success",
            "data": [
                {
                    "order_no": "ORD_FULL_BUY",
                    "symbol": "HDFCBANK",
                    "quantity": 100,
                    "traded_qty": 40,
                    "remaining_quantity": 60,
                    "avg_traded_price": 1600.50,
                    "price": 1600.0,
                    "trigger_price": 1590.0,
                    "order_type": "LMT",
                    "display_status": "Partially Filled",
                    "txn_type": "BUY",
                },
                {
                    "order_no": "ORD_FULL_SELL",
                    "symbol": "SBIN",
                    "quantity": 200,
                    "traded_qty": 0,
                    "remaining_quantity": 200,
                    "avg_traded_price": None,
                    "price": 600.0,
                    "trigger_price": 595.0,
                    "order_type": "SLM",
                    "display_status": "Trigger Pending",
                    "txn_type": "Sell",
                },
                {
                    "order_no": "ORD_FULL_UNK",
                    "symbol": "ITC",
                    "quantity": 500,
                    "order_type": "LMT",
                    "display_status": "CUSTOM_FLOW",
                    "txn_type": "Buy",
                }
            ]
        }
        with patch("requests.get", return_value=mock_resp):
            orders = self.broker.get_orders()
        self.assertEqual(len(orders), 3)

        # Order 1: BUY partially filled limit
        o1 = orders[0]
        self.assertEqual(o1.order_id, "ORD_FULL_BUY")
        self.assertEqual(o1.symbol, "HDFCBANK")
        self.assertEqual(o1.action, "BUY")
        self.assertEqual(o1.order_type, OrderType.LIMIT)
        self.assertEqual(o1.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(o1.qty, 100)
        self.assertEqual(o1.filled_qty, 40)
        self.assertEqual(o1.pending_qty, 60)
        self.assertEqual(o1.average_price, 1600.50)
        self.assertEqual(o1.price, 1600.0)
        self.assertEqual(o1.trigger_price, 1590.0)
        self.assertEqual(o1.raw_status, "Partially Filled")

        # Order 2: SELL stop-loss market
        o2 = orders[1]
        self.assertEqual(o2.order_id, "ORD_FULL_SELL")
        self.assertEqual(o2.symbol, "SBIN")
        self.assertEqual(o2.action, "SELL")
        self.assertEqual(o2.order_type, OrderType.STOP_LOSS_MARKET)
        self.assertEqual(o2.status, OrderStatus.TRIGGER_PENDING)
        self.assertEqual(o2.qty, 200)
        self.assertEqual(o2.filled_qty, 0)
        self.assertEqual(o2.pending_qty, 200)
        self.assertIsNone(o2.average_price)
        self.assertEqual(o2.price, 600.0)
        self.assertEqual(o2.trigger_price, 595.0)
        self.assertEqual(o2.raw_status, "Trigger Pending")

        # Order 3: BUY with UNKNOWN status retained
        o3 = orders[2]
        self.assertEqual(o3.order_id, "ORD_FULL_UNK")
        self.assertEqual(o3.symbol, "ITC")
        self.assertEqual(o3.action, "BUY")
        self.assertEqual(o3.order_type, OrderType.LIMIT)
        self.assertEqual(o3.status, OrderStatus.UNKNOWN)
        self.assertEqual(o3.raw_status, "CUSTOM_FLOW")


if __name__ == "__main__":
    unittest.main()
