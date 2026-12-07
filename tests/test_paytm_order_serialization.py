"""
Permanent Automated Regression Tests for Paytm Order Book Serialization
Validates:
- Telemetry serialization in PaytmOrderEngine.get_order_book()
- Exposure of action, filled_qty, pending_qty, average_price, raw_status
- Complete BUY order, Partial SELL order, Missing telemetry, and UNKNOWN status
- Backward compatibility with legacy Order-like objects
- Strict JSON wire contract compliance (Python None -> JSON null)
- Zero live network, socket, or broker access
- Phase A: Constructor Compatibility with optional client_id
- Phase B: Serialization & Deserialization round-tripping
- Phase C: Legacy Field Aliases
- Phase D: Identity Safety and Non-Defaulting
"""

import unittest
from unittest.mock import MagicMock, patch
from dataclasses import asdict
import json
import os
import sys
from datetime import datetime

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.paytm_order_engine import PaytmOrderEngine
from broker.models.order import Order, OrderType, OrderStatus


class TestPaytmOrderSerialization(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Set dummy credentials to satisfy any sub-module init validation
        os.environ["PAYTM_API_KEY"] = "MOCK_KEY"
        os.environ["PAYTM_API_SECRET"] = "MOCK_SECRET"

    def setUp(self):
        # Instantiate engine with in-memory SQLite DB and mock broker to guarantee zero network/disk mutations
        with patch("core.paytm_order_engine.PaytmBroker"):
            self.engine = PaytmOrderEngine(db_path=":memory:")
        
        self.mock_broker = MagicMock()
        self.mock_broker.is_connected = True
        # Immediate failure guard if any live connection or real network method is called
        self.mock_broker.connect.side_effect = AssertionError("connect() must not be called when is_connected=True")
        self.engine.broker = self.mock_broker
        self.now = datetime(2026, 11, 20, 21, 0, 0)

    # =========================================================================
    # A. COMPLETE BUY ORDER
    # =========================================================================
    def test_complete_buy_order_serialization(self):
        """Verify complete BUY order serializes all execution telemetry fields accurately."""
        o = Order(
            order_id="ORD_BUY_101",
            symbol="TCS",
            qty=100,
            order_type=OrderType.LIMIT,
            price=3500.0,
            trigger_price=0.0,
            status=OrderStatus.COMPLETE,
            timestamp=self.now,
            filled_qty=100,
            pending_qty=0,
            average_price=3500.50,
            raw_status="Executed",
            action="BUY",
        )
        self.mock_broker.get_orders.return_value = [o]

        results = self.engine.get_order_book()
        self.assertEqual(len(results), 1)
        r = results[0]

        # Telemetry fields
        self.assertEqual(r["action"], "BUY")
        self.assertEqual(r["filled_qty"], 100)
        self.assertEqual(r["pending_qty"], 0)
        self.assertEqual(r["average_price"], 3500.50)
        self.assertEqual(r["raw_status"], "Executed")

        # Baseline fields
        self.assertEqual(r["order_id"], "ORD_BUY_101")
        self.assertEqual(r["symbol"], "TCS")
        self.assertEqual(r["quantity"], 100)
        self.assertEqual(r["order_type"], "LIMIT")
        self.assertEqual(r["price"], 3500.0)
        self.assertEqual(r["trigger_price"], 0.0)
        self.assertEqual(r["status"], "COMPLETE")
        self.assertEqual(r["timestamp"], self.now.isoformat())

    # =========================================================================
    # B. PARTIAL SELL ORDER
    # =========================================================================
    def test_partial_sell_order_serialization(self):
        """Verify partial SELL order serializes partial fills and distinct limit vs execution prices."""
        o = Order(
            order_id="ORD_SELL_202",
            symbol="INFY",
            qty=100,
            order_type=OrderType.LIMIT,
            price=1450.0,
            trigger_price=0.0,
            status=OrderStatus.PARTIALLY_FILLED,
            timestamp=self.now,
            filled_qty=40,
            pending_qty=60,
            average_price=1450.25,
            raw_status="Partially Filled",
            action="SELL",
        )
        self.mock_broker.get_orders.return_value = [o]

        results = self.engine.get_order_book()
        self.assertEqual(len(results), 1)
        r = results[0]

        # Telemetry fields
        self.assertEqual(r["action"], "SELL")
        self.assertEqual(r["filled_qty"], 40)
        self.assertEqual(r["pending_qty"], 60)
        self.assertEqual(r["average_price"], 1450.25)
        self.assertEqual(r["raw_status"], "Partially Filled")

        # Baseline fields
        self.assertEqual(r["order_id"], "ORD_SELL_202")
        self.assertEqual(r["symbol"], "INFY")
        self.assertEqual(r["quantity"], 100)
        self.assertEqual(r["price"], 1450.0)
        self.assertEqual(r["status"], "PARTIALLY_FILLED")

    # =========================================================================
    # C. MISSING SIDE AND TELEMETRY
    # =========================================================================
    def test_missing_side_and_telemetry_serializes_as_none(self):
        """Verify missing optional attributes serialize as None without defaulting to BUY or SELL."""
        o = Order(
            order_id="ORD_NONE_303",
            symbol="RELIANCE",
            qty=25,
            order_type=OrderType.MARKET,
            price=0.0,
            trigger_price=0.0,
            status=OrderStatus.OPEN,
            timestamp=self.now,
            filled_qty=None,
            pending_qty=None,
            average_price=None,
            raw_status=None,
            action=None,
        )
        self.mock_broker.get_orders.return_value = [o]

        results = self.engine.get_order_book()
        self.assertEqual(len(results), 1)
        r = results[0]

        # Verify all 5 telemetry keys are present and evaluate to None
        self.assertIn("action", r)
        self.assertIsNone(r["action"])
        self.assertIn("filled_qty", r)
        self.assertIsNone(r["filled_qty"])
        self.assertIn("pending_qty", r)
        self.assertIsNone(r["pending_qty"])
        self.assertIn("average_price", r)
        self.assertIsNone(r["average_price"])
        self.assertIn("raw_status", r)
        self.assertIsNone(r["raw_status"])

        # Baseline values preserved
        self.assertEqual(r["quantity"], 25)
        self.assertEqual(r["status"], "OPEN")

    # =========================================================================
    # D. UNKNOWN STATUS
    # =========================================================================
    def test_unknown_status_preservation(self):
        """Verify UNKNOWN status and unmapped raw status are preserved without coercion."""
        o = Order(
            order_id="ORD_UNK_404",
            symbol="SBIN",
            qty=50,
            order_type=OrderType.STOP_LOSS,
            price=550.0,
            trigger_price=545.0,
            status=OrderStatus.UNKNOWN,
            timestamp=self.now,
            filled_qty=0,
            pending_qty=50,
            average_price=None,
            raw_status="GATEWAY_CUSTOM_FLOW",
            action="BUY",
        )
        self.mock_broker.get_orders.return_value = [o]

        results = self.engine.get_order_book()
        self.assertEqual(len(results), 1)
        r = results[0]

        self.assertEqual(r["status"], "UNKNOWN")
        self.assertEqual(r["raw_status"], "GATEWAY_CUSTOM_FLOW")
        self.assertEqual(r["action"], "BUY")
        self.assertEqual(r["filled_qty"], 0)
        self.assertEqual(r["pending_qty"], 50)
        self.assertIsNone(r["average_price"])

    # =========================================================================
    # E. LEGACY ORDER-LIKE OBJECT
    # =========================================================================
    def test_legacy_order_like_object_compatibility(self):
        """Verify legacy object lacking optional attributes still produces all 5 keys as None."""
        class LegacyOrder:
            def __init__(self, ts):
                self.order_id = "ORD_LEGACY_505"
                self.symbol = "HDFCBANK"
                self.qty = 30
                self.order_type = OrderType.LIMIT
                self.price = 1600.0
                self.trigger_price = 0.0
                self.status = OrderStatus.OPEN
                self.timestamp = ts

        legacy_order = LegacyOrder(self.now)
        self.mock_broker.get_orders.return_value = [legacy_order]

        results = self.engine.get_order_book()
        self.assertEqual(len(results), 1)
        r = results[0]

        # Mandatory keys present and None
        self.assertIn("action", r)
        self.assertIsNone(r["action"])
        self.assertIn("filled_qty", r)
        self.assertIsNone(r["filled_qty"])
        self.assertIn("pending_qty", r)
        self.assertIsNone(r["pending_qty"])
        self.assertIn("average_price", r)
        self.assertIsNone(r["average_price"])
        self.assertIn("raw_status", r)
        self.assertIsNone(r["raw_status"])

        # Base fields intact
        self.assertEqual(r["order_id"], "ORD_LEGACY_505")
        self.assertEqual(r["symbol"], "HDFCBANK")
        self.assertEqual(r["quantity"], 30)

    # =========================================================================
    # F. JSON CONTRACT
    # =========================================================================
    def test_json_contract_wire_encoding(self):
        """Verify json.dumps/json.loads converts None to JSON null and maintains exact wire types."""
        o_complete = Order(
            order_id="ORD_JSON_1",
            symbol="TCS",
            qty=100,
            order_type=OrderType.LIMIT,
            price=3500.0,
            trigger_price=0.0,
            status=OrderStatus.COMPLETE,
            timestamp=self.now,
            filled_qty=100,
            pending_qty=0,
            average_price=3500.50,
            raw_status="Executed",
            action="BUY",
        )
        o_partial_sell = Order(
            order_id="ORD_JSON_2",
            symbol="INFY",
            qty=50,
            order_type=OrderType.LIMIT,
            price=1450.0,
            trigger_price=0.0,
            status=OrderStatus.PARTIALLY_FILLED,
            timestamp=self.now,
            filled_qty=20,
            pending_qty=30,
            average_price=1450.25,
            raw_status="Partially Filled",
            action="SELL",
        )
        o_missing_side = Order(
            order_id="ORD_JSON_3",
            symbol="RELIANCE",
            qty=10,
            order_type=OrderType.MARKET,
            price=0.0,
            trigger_price=0.0,
            status=OrderStatus.OPEN,
            timestamp=self.now,
            filled_qty=None,
            pending_qty=None,
            average_price=None,
            raw_status=None,
            action=None,
        )

        self.mock_broker.get_orders.return_value = [o_complete, o_partial_sell, o_missing_side]
        results = self.engine.get_order_book()

        # Perform JSON wire serialization roundtrip
        wire_payload = json.dumps(results)
        decoded = json.loads(wire_payload)

        self.assertEqual(len(decoded), 3)

        # 1. Complete BUY order
        d1 = decoded[0]
        self.assertEqual(d1["action"], "BUY")
        self.assertEqual(d1["filled_qty"], 100)
        self.assertEqual(d1["pending_qty"], 0)
        self.assertEqual(d1["average_price"], 3500.50)
        self.assertEqual(d1["raw_status"], "Executed")
        self.assertIsInstance(d1["filled_qty"], int)
        self.assertIsInstance(d1["average_price"], float)

        # 2. Partial SELL order
        d2 = decoded[1]
        self.assertEqual(d2["action"], "SELL")
        self.assertEqual(d2["filled_qty"], 20)
        self.assertEqual(d2["pending_qty"], 30)
        self.assertEqual(d2["average_price"], 1450.25)
        self.assertEqual(d2["raw_status"], "Partially Filled")

        # 3. Missing side and telemetry becomes JSON null
        d3 = decoded[2]
        self.assertIsNone(d3["action"])
        self.assertIsNone(d3["filled_qty"])
        self.assertIsNone(d3["pending_qty"])
        self.assertIsNone(d3["average_price"])
        self.assertIsNone(d3["raw_status"])

        # Check raw JSON string representation to verify literal null tokens
        self.assertIn('"action": null', wire_payload)
        self.assertIn('"filled_qty": null', wire_payload)
        self.assertIn('"average_price": null', wire_payload)

    # =========================================================================
    # G. CONNECTION SAFETY
    # =========================================================================
    def test_connection_safety_zero_live_calls(self):
        """Verify get_order_book() never invokes connect() when is_connected=True."""
        self.mock_broker.get_orders.return_value = []
        self.engine.get_order_book()
        self.mock_broker.connect.assert_not_called()


class TestOrderModelConstructorCompatibility(unittest.TestCase):
    """
    Phase A: Constructor Compatibility with optional client_id field.
    """

    def setUp(self):
        self.now = datetime(2026, 11, 22, 12, 0, 0)

    def test_original_8_positional_arguments(self):
        """Original 8 positional arguments initialize Order with client_id and telemetry as None."""
        o = Order("ORD_P8", "SBIN", 100, OrderType.LIMIT, 600.0, 0.0, OrderStatus.OPEN, self.now)
        self.assertEqual(o.order_id, "ORD_P8")
        self.assertEqual(o.symbol, "SBIN")
        self.assertEqual(o.qty, 100)
        self.assertEqual(o.order_type, OrderType.LIMIT)
        self.assertEqual(o.price, 600.0)
        self.assertEqual(o.trigger_price, 0.0)
        self.assertEqual(o.status, OrderStatus.OPEN)
        self.assertEqual(o.timestamp, self.now)
        self.assertIsNone(o.filled_qty)
        self.assertIsNone(o.pending_qty)
        self.assertIsNone(o.average_price)
        self.assertIsNone(o.raw_status)
        self.assertIsNone(o.action)
        self.assertIsNone(o.client_id)

    def test_original_13_positional_arguments(self):
        """Original 13 positional arguments initialize Order with client_id defaulting to None."""
        o = Order(
            "ORD_P13", "INFY", 50, OrderType.MARKET, 0.0, 0.0,
            OrderStatus.COMPLETE, self.now, 50, 0, 1450.5, "Executed", "BUY"
        )
        self.assertEqual(o.action, "BUY")
        self.assertEqual(o.raw_status, "Executed")
        self.assertEqual(o.average_price, 1450.5)
        self.assertEqual(o.filled_qty, 50)
        self.assertEqual(o.pending_qty, 0)
        self.assertIsNone(o.client_id)

    def test_14th_positional_client_id(self):
        """Supplying 14 positional arguments assigns client_id accurately."""
        o = Order(
            "ORD_P14", "INFY", 50, OrderType.MARKET, 0.0, 0.0,
            OrderStatus.COMPLETE, self.now, 50, 0, 1450.5, "Executed", "BUY", "PM_CLIENT_14"
        )
        self.assertEqual(o.client_id, "PM_CLIENT_14")
        self.assertEqual(o.action, "BUY")

    def test_keyword_construction_with_client_id(self):
        """Constructing Order with explicit client_id keyword argument sets the attribute."""
        o = Order(
            order_id="ORD_KW_CID", symbol="TCS", qty=25, order_type=OrderType.LIMIT,
            price=3500.0, trigger_price=0.0, status=OrderStatus.PENDING,
            timestamp=self.now, client_id="PM_KEYWORD_99"
        )
        self.assertEqual(o.client_id, "PM_KEYWORD_99")

    def test_keyword_construction_without_client_id(self):
        """Constructing Order without client_id keyword argument leaves client_id as None."""
        o = Order(
            order_id="ORD_KW_NOCID", symbol="TCS", qty=25, order_type=OrderType.LIMIT,
            price=3500.0, trigger_price=0.0, status=OrderStatus.PENDING,
            timestamp=self.now
        )
        self.assertIsNone(o.client_id)

    def test_default_client_id_is_none(self):
        """Default value of client_id on any Order instance is strictly None."""
        o = Order("ORD_DEF", "RELIANCE", 10, OrderType.LIMIT, 2500.0, 0.0, OrderStatus.OPEN, self.now)
        self.assertIsNone(o.client_id)

    def test_existing_fields_remain_unchanged(self):
        """Existing action, raw_status, price, quantity, and telemetry fields remain unaffected."""
        o = Order(
            order_id="ORD_UNCHANGED", symbol="TATASTEEL", qty=200,
            order_type=OrderType.LIMIT, price=150.0, trigger_price=0.0,
            status=OrderStatus.PARTIALLY_FILLED, timestamp=self.now,
            filled_qty=100, pending_qty=100, average_price=149.75,
            raw_status="Partially Filled", action="SELL", client_id="PM_CLIENT_UNCHANGED"
        )
        self.assertEqual(o.order_id, "ORD_UNCHANGED")
        self.assertEqual(o.symbol, "TATASTEEL")
        self.assertEqual(o.qty, 200)
        self.assertEqual(o.price, 150.0)
        self.assertEqual(o.filled_qty, 100)
        self.assertEqual(o.pending_qty, 100)
        self.assertEqual(o.average_price, 149.75)
        self.assertEqual(o.raw_status, "Partially Filled")
        self.assertEqual(o.action, "SELL")
        self.assertEqual(o.client_id, "PM_CLIENT_UNCHANGED")


class TestOrderModelSerializationAndRoundtrip(unittest.TestCase):
    """
    Phase B: Serialization & Deserialization round-tripping.
    """

    def setUp(self):
        self.now = datetime(2026, 11, 22, 12, 0, 0)

    def test_to_dict_includes_client_id_when_present(self):
        """to_dict() includes 'client_id' key with value when present."""
        o = Order("ORD_TD1", "SBIN", 10, OrderType.LIMIT, 600.0, 0.0, OrderStatus.OPEN, self.now, client_id="PM_TD_101")
        d = o.to_dict()
        self.assertIn("client_id", d)
        self.assertEqual(d["client_id"], "PM_TD_101")

    def test_to_dict_preserves_none_when_client_id_absent(self):
        """to_dict() preserves 'client_id': None when client_id is absent."""
        o = Order("ORD_TD2", "SBIN", 10, OrderType.LIMIT, 600.0, 0.0, OrderStatus.OPEN, self.now)
        d = o.to_dict()
        self.assertIn("client_id", d)
        self.assertIsNone(d["client_id"])

    def test_from_dict_restores_client_id(self):
        """from_dict() accurately restores client_id from input dictionary."""
        d = {
            "order_id": "ORD_FD1", "symbol": "INFY", "qty": 30, "order_type": "LIMIT",
            "price": 1420.0, "trigger_price": 0.0, "status": "COMPLETE",
            "timestamp": self.now.isoformat(), "client_id": "PM_RESTORE_202"
        }
        o = Order.from_dict(d)
        self.assertEqual(o.client_id, "PM_RESTORE_202")
        self.assertEqual(o.order_id, "ORD_FD1")

    def test_round_trip_order_dict_order_preserves_all_fields(self):
        """Order -> to_dict() -> from_dict() round trip preserves all fields including telemetry and client_id."""
        o1 = Order(
            order_id="ORD_RT", symbol="TCS", qty=100, order_type=OrderType.LIMIT,
            price=3500.0, trigger_price=0.0, status=OrderStatus.PARTIALLY_FILLED,
            timestamp=self.now, filled_qty=40, pending_qty=60, average_price=3500.25,
            raw_status="Partially Filled", action="BUY", client_id="PM_RT_555"
        )
        d = o1.to_dict()
        o2 = Order.from_dict(d)
        self.assertEqual(o1, o2)
        self.assertEqual(o2.client_id, "PM_RT_555")
        self.assertEqual(o2.action, "BUY")
        self.assertEqual(o2.filled_qty, 40)
        self.assertEqual(o2.pending_qty, 60)
        self.assertEqual(o2.average_price, 3500.25)
        self.assertEqual(o2.raw_status, "Partially Filled")

    def test_legacy_dictionaries_without_client_id_remain_compatible(self):
        """from_dict() parses legacy dictionaries lacking client_id, setting client_id to None."""
        legacy_data = {
            "order_id": "ORD_LEG_DICT", "symbol": "HDFCBANK", "qty": 50,
            "order_type": "MARKET", "price": 0.0, "trigger_price": 0.0,
            "status": "OPEN", "timestamp": self.now.isoformat()
        }
        o = Order.from_dict(legacy_data)
        self.assertEqual(o.order_id, "ORD_LEG_DICT")
        self.assertIsNone(o.client_id)

    def test_dataclasses_asdict_includes_client_id(self):
        """dataclasses.asdict(order) includes client_id natively."""
        o = Order("ORD_ASD", "SBIN", 10, OrderType.LIMIT, 600.0, 0.0, OrderStatus.OPEN, self.now, client_id="PM_ASDICT_VAL")
        d = asdict(o)
        self.assertIn("client_id", d)
        self.assertEqual(d["client_id"], "PM_ASDICT_VAL")

    def test_enum_values_serialize_and_deserialize_correctly(self):
        """Enum values serialize to string values and deserialize back into enum members."""
        o = Order(
            "ORD_ENUM", "SBIN", 10, OrderType.STOP_LOSS_MARKET, 0.0, 590.0,
            OrderStatus.TRIGGER_PENDING, self.now, client_id="PM_ENUM_TEST"
        )
        d = o.to_dict()
        self.assertEqual(d["order_type"], "SL-M")
        self.assertEqual(d["status"], "TRIGGER_PENDING")

        o_restored = Order.from_dict(d)
        self.assertEqual(o_restored.order_type, OrderType.STOP_LOSS_MARKET)
        self.assertEqual(o_restored.status, OrderStatus.TRIGGER_PENDING)

    def test_iso_timestamp_conversion_remains_correct(self):
        """ISO timestamp serialization and deserialization preserves datetime identity."""
        o = Order("ORD_TS", "SBIN", 10, OrderType.LIMIT, 600.0, 0.0, OrderStatus.OPEN, self.now)
        d = o.to_dict()
        self.assertEqual(d["timestamp"], self.now.isoformat())
        o_restored = Order.from_dict(d)
        self.assertEqual(o_restored.timestamp, self.now)

    def test_existing_status_and_action_values_remain_unchanged(self):
        """Status and action fields maintain their exact values during serialization."""
        o = Order("ORD_ST_ACT", "INFY", 25, OrderType.LIMIT, 1450.0, 0.0, OrderStatus.CANCELLED, self.now, action="SELL")
        d = o.to_dict()
        self.assertEqual(d["status"], "CANCELLED")
        self.assertEqual(d["action"], "SELL")


class TestOrderModelLegacyFieldAliases(unittest.TestCase):
    """
    Phase C: Legacy Field Aliases and Fallback Parsing.
    """

    def setUp(self):
        self.now = datetime(2026, 11, 22, 12, 0, 0)

    def test_order_no_fallback_to_order_id(self):
        """from_dict() accepts 'order_no' when 'order_id' is absent."""
        d = {
            "order_no": "ORD_NO_ALIAS", "symbol": "SBIN", "qty": 10,
            "order_type": "LIMIT", "price": 100.0, "trigger_price": 0.0,
            "status": "OPEN", "timestamp": self.now.isoformat()
        }
        o = Order.from_dict(d)
        self.assertEqual(o.order_id, "ORD_NO_ALIAS")

    def test_quantity_fallback_to_qty(self):
        """from_dict() accepts 'quantity' when 'qty' is absent."""
        d = {
            "order_id": "ORD_QTY_ALIAS", "symbol": "SBIN", "quantity": 77,
            "order_type": "LIMIT", "price": 100.0, "trigger_price": 0.0,
            "status": "OPEN", "timestamp": self.now.isoformat()
        }
        o = Order.from_dict(d)
        self.assertEqual(o.qty, 77)

    def test_missing_client_id_remains_none(self):
        """from_dict() leaves client_id as None when neither client_id nor identity is supplied."""
        d = {
            "order_id": "ORD_NO_CID", "symbol": "SBIN", "qty": 10,
            "order_type": "LIMIT", "price": 100.0, "trigger_price": 0.0,
            "status": "OPEN", "timestamp": self.now.isoformat()
        }
        o = Order.from_dict(d)
        self.assertIsNone(o.client_id)

    def test_existing_legacy_dictionary_behavior_preserved(self):
        """from_dict() correctly deserializes complete legacy dictionary payload with fallbacks."""
        d = {
            "order_no": "ORD_PML_LEGACY", "symbol": "TCS", "quantity": 25,
            "order_type": "MARKET", "price": 0.0, "trigger_price": 0.0,
            "status": "COMPLETE", "timestamp": self.now.isoformat(),
            "filled_qty": 25, "pending_qty": 0
        }
        o = Order.from_dict(d)
        self.assertEqual(o.order_id, "ORD_PML_LEGACY")
        self.assertEqual(o.qty, 25)
        self.assertEqual(o.status, OrderStatus.COMPLETE)
        self.assertIsNone(o.client_id)


class TestOrderModelIdentitySafety(unittest.TestCase):
    """
    Phase D: Identity Safety and Non-Defaulting.
    """

    def setUp(self):
        self.now = datetime(2026, 11, 22, 12, 0, 0)

    def test_client_id_never_defaults_to_primary(self):
        """client_id must never default to 'PRIMARY'."""
        o = Order("ORD_ID1", "SBIN", 10, OrderType.LIMIT, 600.0, 0.0, OrderStatus.OPEN, self.now)
        self.assertNotEqual(o.client_id, "PRIMARY")
        self.assertIsNone(o.client_id)

    def test_client_id_never_defaults_to_default(self):
        """client_id must never default to 'DEFAULT'."""
        o = Order("ORD_ID2", "SBIN", 10, OrderType.LIMIT, 600.0, 0.0, OrderStatus.OPEN, self.now)
        self.assertNotEqual(o.client_id, "DEFAULT")
        self.assertIsNone(o.client_id)

    def test_missing_identity_remains_none(self):
        """client_id explicitly set to None remains None without substitution."""
        o = Order("ORD_ID3", "SBIN", 10, OrderType.LIMIT, 600.0, 0.0, OrderStatus.OPEN, self.now, client_id=None)
        self.assertIsNone(o.client_id)

    def test_no_inference_from_user_id_or_account_id(self):
        """from_dict() must never infer client_id from user_id, account_id, or jwt_token."""
        d = {
            "order_id": "ORD_ID4", "symbol": "SBIN", "qty": 10, "order_type": "LIMIT",
            "price": 600.0, "trigger_price": 0.0, "status": "OPEN", "timestamp": self.now.isoformat(),
            "user_id": "USER_999", "account_id": "ACC_888", "jwt_token": "JWT_777"
        }
        o = Order.from_dict(d)
        self.assertIsNone(o.client_id)
        self.assertNotEqual(o.client_id, "USER_999")
        self.assertNotEqual(o.client_id, "ACC_888")

    def test_explicit_broker_client_id_preserved_without_substitution(self):
        """Explicit broker-provided client_id string is preserved verbatim without substitution."""
        o = Order("ORD_ID5", "SBIN", 10, OrderType.LIMIT, 600.0, 0.0, OrderStatus.OPEN, self.now, client_id="PM_EXPLICIT_42")
        self.assertEqual(o.client_id, "PM_EXPLICIT_42")


if __name__ == "__main__":
    unittest.main()
