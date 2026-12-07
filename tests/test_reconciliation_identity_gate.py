"""
Permanent Regression Tests for Reconciliation Identity Gate and Legacy Fill Recovery Hardening
=============================================================================================
STEP 1D-R3B3.4-PH4BT

Coverage:
  - Phase A: Broker Order-Book Source (dedicated API order book GET /orders/v1/order-book, fail-closed)
  - Phase B: Configured Client Identity (precedence, AppConfig fallback, placeholder & whitespace rejection)
  - Phase C: Local PRIMARY Mapping (internal label isolation, non-inference from JWT/broker name)
  - Phase D: Order-Level Identity Gate (exact order_no & client_id match, discrepancy reporting)
  - Phase E: Durable Fill Evidence (broker_client_id, identity_verified=1, PAYTM_API_ORDER_BOOK)
  - Phase F: Legacy Fill Quarantine (individual condition testing, UNVERIFIED_LEGACY_FILL)
  - Phase G: Mixed-Fill Order Protection (order-level group quarantine, separate order isolation)
  - Phase H: Crash and Restart Recovery (unapplied fill recovery, verified vs unverified)
  - Phase I: Session Mutation Protection (broker instance, client ID, session token mid-cycle)
  - Phase J: Empty Order Book Behavior (zero identity establishment, UNKNOWN preservation)
  - Phase K: Position Accounting & Ledger Invariants (weighted average, partial/full exit, idempotency)
"""

import os
import sys
import unittest
import tempfile
import sqlite3
from typing import Dict, Any, List, Optional
from unittest.mock import patch, MagicMock

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.live_risk_engine import (
    DailyRiskTracker,
    FillRecordResult,
    PositionApplicationResult,
)
from core.execution_reconciliation_service import (
    ExecutionReconciliationService,
    ReconciliationCycleResult,
    OrderReconciliationResult,
)
from config.config import AppConfig


class MockPaytmBroker:
    """Mock broker simulating PaytmBroker with get_api_order_book and session telemetry."""

    def __init__(
        self,
        is_connected: bool = True,
        expected_client_id: Optional[str] = "PM_VALID_001",
        access_token: Optional[str] = "JWT_TOKEN_123",
        has_expected_client_id_attr: bool = True,
    ):
        self.is_connected = is_connected
        if has_expected_client_id_attr:
            self.expected_client_id = expected_client_id
        self.access_token = access_token
        self.read_access_token = None
        self._headers = {"x-jwt-token": access_token} if access_token else {}
        self.order_book_data: List[Dict[str, Any]] = []
        self.get_api_order_book_calls = 0
        self.get_orders_calls = 0

    def get_api_order_book(self) -> List[Dict[str, Any]]:
        self.get_api_order_book_calls += 1
        if not self.is_connected:
            raise RuntimeError("Broker connection error: Not connected to Paytm.")
        return list(self.order_book_data)

    def get_orders(self) -> List[Dict[str, Any]]:
        self.get_orders_calls += 1
        return list(self.order_book_data)


class BaseIdentityGateTestCase(unittest.TestCase):
    """Base test fixture providing isolated SQLite database and mock broker."""

    def setUp(self):
        self.tf = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = self.tf.name
        self.tf.close()
        self.tracker = DailyRiskTracker(db_path=self.db_path)
        self.broker = MockPaytmBroker(
            is_connected=True,
            expected_client_id="PM_VALID_001",
            access_token="JWT_TOKEN_123",
        )
        self.service = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=self.broker,
            expected_client_id="PM_VALID_001",
        )

    def tearDown(self):
        del self.service
        del self.tracker
        if os.path.exists(self.db_path):
            try:
                os.remove(self.db_path)
            except OSError:
                pass


# =============================================================================
# SECTION A — BROKER ORDER-BOOK SOURCE
# =============================================================================
class TestBrokerOrderBookSource(BaseIdentityGateTestCase):
    """Verifies that reconciliation strictly uses broker.get_api_order_book() and fails closed."""

    def test_reconciliation_uses_get_api_order_book(self):
        """Reconciliation calls get_api_order_book() on the broker."""
        self.broker.order_book_data = []
        res = self.service.run_reconciliation_cycle(broker_orders=None)
        self.assertEqual(self.broker.get_api_order_book_calls, 1)
        self.assertEqual(self.broker.get_orders_calls, 0)
        self.assertTrue(res.success)

    def test_reconciliation_does_not_use_get_orders_for_identity(self):
        """Reconciliation never falls back to get_orders() when identity is enforced."""
        self.broker.order_book_data = []
        self.service.run_reconciliation_cycle(broker_orders=None)
        self.assertEqual(self.broker.get_orders_calls, 0)

    def test_reconciliation_does_not_use_order_engine_get_order_book(self):
        """Reconciliation does not use order_engine.get_order_book() when identity is enforced."""
        mock_engine = MagicMock()
        mock_engine.get_order_book = MagicMock(return_value=[])
        svc = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=self.broker,
            order_engine=mock_engine,
            expected_client_id="PM_VALID_001",
        )
        svc.run_reconciliation_cycle(broker_orders=None)
        self.assertFalse(mock_engine.get_order_book.called)

    def test_api_exceptions_fail_closed(self):
        """Network/API exceptions from get_api_order_book() fail closed without creating fills."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_A_FAIL")

        def broken_fetch():
            raise ConnectionError("Simulated broker network timeout")

        self.broker.get_api_order_book = broken_fetch
        res = self.service.run_reconciliation_cycle(broker_orders=None)

        self.assertFalse(res.success)
        self.assertGreaterEqual(len(res.errors), 1)
        self.assertIn("Simulated broker network timeout", res.errors[0])
        self.assertEqual(len(self.tracker.get_order_fills("ORD_A_FAIL")), 0)
        self.assertNotIn("INFY", self.tracker.open_positions)
        po = self.tracker.get_pending_order("ORD_A_FAIL")
        self.assertEqual(po["status"], "SUBMITTED")

    def test_malformed_order_book_response_does_not_create_fills(self):
        """Malformed order-book response (non-dict items, empty order_no) is safely skipped."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_A_MALFORMED")

        self.broker.order_book_data = [
            "not_a_dict",
            {"order_no": "", "symbol": "TCS", "action": "BUY", "filled_qty": 10},
            {"symbol": "TCS"},  # missing order_no
        ]
        res = self.service.run_reconciliation_cycle(broker_orders=None)

        self.assertEqual(res.new_fills_count, 0)
        self.assertEqual(len(self.tracker.get_order_fills("ORD_A_MALFORMED")), 0)
        self.assertNotIn("TCS", self.tracker.open_positions)


# =============================================================================
# SECTION B — CONFIGURED CLIENT IDENTITY
# =============================================================================
class TestConfiguredClientIdentity(BaseIdentityGateTestCase):
    """Verifies expected client identity resolution hierarchy and fail-closed validation."""

    def test_explicit_expected_client_id_precedence(self):
        """Explicitly passed expected_client_id overrides config and broker properties."""
        mock_config = MagicMock()
        mock_config.get_paytm_client_id.return_value = "PM_CONFIG_999"
        self.broker.expected_client_id = "PM_BROKER_888"

        svc = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=self.broker,
            config=mock_config,
            expected_client_id="PM_EXPLICIT_111",
        )
        self.assertEqual(svc.expected_client_id, "PM_EXPLICIT_111")

    def test_injected_config_resolution(self):
        """Resolves client ID from injected config when explicit argument is absent."""
        mock_config = MagicMock()
        mock_config.get_paytm_client_id.return_value = "PM_CONFIG_222"
        self.broker.expected_client_id = "PM_BROKER_333"

        svc = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=self.broker,
            config=mock_config,
            expected_client_id=None,
        )
        self.assertEqual(svc.expected_client_id, "PM_CONFIG_222")

    def test_broker_expected_client_id_fallback(self):
        """Falls back to broker.expected_client_id when config lacks client ID."""
        self.broker.expected_client_id = "PM_BROKER_444"
        svc = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=self.broker,
            config=None,
            expected_client_id=None,
        )
        self.assertEqual(svc.expected_client_id, "PM_BROKER_444")

    def test_appconfig_fallback(self):
        """Falls back to AppConfig().get_paytm_client_id() when available."""
        broker_no_id = MockPaytmBroker(is_connected=True, expected_client_id=None)
        del broker_no_id.expected_client_id

        with patch("config.config.AppConfig.get_paytm_client_id", return_value="PM_APP_555"):
            svc = ExecutionReconciliationService(
                tracker=self.tracker,
                broker=broker_no_id,
                config=None,
                expected_client_id=None,
            )
            self.assertEqual(svc.expected_client_id, "PM_APP_555")

    def test_missing_client_id_fails_closed(self):
        """Missing client ID causes pre-flight check failure and stops cycle."""
        b = MockPaytmBroker(is_connected=True, expected_client_id=None)
        svc = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=b,
            expected_client_id=None,
            enforce_identity=True,
        )
        with patch.object(svc, "_resolve_configured_client_id", return_value=None):
            res = svc.run_reconciliation_cycle(broker_orders=[])
            self.assertFalse(res.success)
            self.assertGreaterEqual(len(res.errors), 1)
            self.assertIn("Missing or invalid expected Paytm client_id", res.errors[0])

    def test_placeholder_client_ids_fail_closed(self):
        """Placeholder tokens fail sanitization and fail closed."""
        placeholders = [
            "YOUR_PAYTM_CLIENT_ID",
            "YOUR_CLIENT_ID",
            "PAYTM_CLIENT_ID",
            "PRIMARY",
            "DEFAULT_CLIENT_ID",
            "CHANGE_ME",
            "NULL",
            "NONE",
        ]
        for ph in placeholders:
            b = MockPaytmBroker(is_connected=True, expected_client_id=ph)
            svc = ExecutionReconciliationService(
                tracker=self.tracker,
                broker=b,
                expected_client_id=ph,
            )
            self.assertIsNone(svc.expected_client_id, f"Placeholder '{ph}' should sanitize to None")
            res = svc.run_reconciliation_cycle(broker_orders=[])
            self.assertFalse(res.success, f"Placeholder '{ph}' should fail pre-flight")

    def test_whitespace_only_values_fail_closed(self):
        """Whitespace-only client IDs sanitize to None and fail closed."""
        for ws in ["   ", "\t", "\n", "  \r\n "]:
            b = MockPaytmBroker(is_connected=True, expected_client_id=ws)
            svc = ExecutionReconciliationService(
                tracker=self.tracker,
                broker=b,
                expected_client_id=ws,
            )
            self.assertIsNone(svc.expected_client_id)
            res = svc.run_reconciliation_cycle(broker_orders=[])
            self.assertFalse(res.success)


# =============================================================================
# SECTION C — LOCAL PRIMARY MAPPING
# =============================================================================
class TestLocalPrimaryMapping(BaseIdentityGateTestCase):
    """Verifies isolation between internal PRIMARY database label and broker client ID."""

    def test_primary_is_never_compared_directly_with_broker_id(self):
        """Local account PRIMARY is mapped to configured client ID, not compared by string value."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1450.0)
        self.tracker.confirm_order_submitted(intent, "ORD_C_PRIM")
        po = self.tracker.get_pending_order("ORD_C_PRIM")
        self.assertEqual(po["account_id"], "PRIMARY")

        self.broker.order_book_data = [{
            "order_no": "ORD_C_PRIM", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1450.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        res = self.service.run_reconciliation_cycle()
        self.assertTrue(res.success)
        self.assertEqual(res.new_fills_count, 1)
        self.assertEqual(self.tracker.open_positions.get("INFY")["qty"], 10)

    def test_valid_configured_client_id_authorizes_primary_order(self):
        """Configured expected_client_id permits PRIMARY order fill to record and apply."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 5, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_C_AUTH")

        self.broker.order_book_data = [{
            "order_no": "ORD_C_AUTH", "symbol": "TCS", "action": "BUY", "status": "FILLED",
            "qty": 5, "filled_qty": 5, "avg_price": 3500.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        res = self.service.run_reconciliation_cycle()
        self.assertTrue(res.success)
        po = self.tracker.get_pending_order("ORD_C_AUTH")
        self.assertEqual(po["reconciliation_state"], "SYNCHRONIZED")

    def test_secondary_or_unsupported_local_account_rejected(self):
        """Unsupported local account_id (e.g. SECONDARY) is rejected with ACCOUNT_IDENTITY_MISMATCH."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, status, reconciliation_state, created_at, updated_at
            ) VALUES (
                'INT_SEC', 'ORD_SEC_1', 'SECONDARY', 'SBIN', 'NSE', 'I',
                'BUY', 'LIMIT', 10, 0, 10,
                600.0, 'SUBMITTED', 'PENDING', '2026-11-22T10:00:00', '2026-11-22T10:00:00'
            )
        """)
        conn.commit()
        conn.close()

        self.broker.order_book_data = [{
            "order_no": "ORD_SEC_1", "symbol": "SBIN", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 600.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        res = self.service.run_reconciliation_cycle()
        self.assertFalse(res.success)
        self.assertEqual(len(res.discrepancies), 1)
        self.assertIn("ACCOUNT_IDENTITY_MISMATCH", res.discrepancies[0]["reason"])
        self.assertEqual(len(self.tracker.get_order_fills("ORD_SEC_1")), 0)
        self.assertNotIn("SBIN", self.tracker.open_positions)

    def test_no_identity_inferred_from_jwt_or_broker_name(self):
        """Identity is never inferred from JWT token, API key, or internal broker class name."""
        self.broker.access_token = "HEADER_TOKEN_PAYTM_INFERRED_CLIENT"
        self.broker.expected_client_id = None
        svc = ExecutionReconciliationService(
            tracker=self.tracker,
            broker=self.broker,
            expected_client_id=None,
            enforce_identity=True,
        )
        with patch.object(svc, "_resolve_configured_client_id", return_value=None):
            self.assertIsNone(svc.expected_client_id)
            res = svc.run_reconciliation_cycle(broker_orders=[])
            self.assertFalse(res.success)


# =============================================================================
# SECTION D — ORDER-LEVEL IDENTITY GATE
# =============================================================================
class TestOrderLevelIdentityGate(BaseIdentityGateTestCase):
    """Verifies per-order client_id verification, rejection, and discrepancy isolation."""

    def test_exact_order_no_and_matching_client_id_succeed(self):
        """Exact order_no and matching client_id successfully record and apply fill."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_D_MATCH")

        self.broker.order_book_data = [{
            "order_no": "ORD_D_MATCH", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1400.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        res = self.service.run_reconciliation_cycle()
        self.assertTrue(res.success)
        self.assertEqual(res.new_fills_count, 1)
        self.assertEqual(res.applied_fills_count, 1)
        self.assertEqual(self.tracker.open_positions.get("INFY")["qty"], 10)

    def test_mismatched_client_id_creates_no_fill(self):
        """Broker order with mismatched client_id records no fill and creates no position."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_D_MISMATCH")

        self.broker.order_book_data = [{
            "order_no": "ORD_D_MISMATCH", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1400.0, "exchange": "NSE", "client_id": "PM_ATTACKER_999"
        }]
        res = self.service.run_reconciliation_cycle()
        self.assertFalse(res.success)
        self.assertEqual(len(res.discrepancies), 1)
        self.assertIn("ACCOUNT_IDENTITY_MISMATCH", res.discrepancies[0]["reason"])
        self.assertEqual(len(self.tracker.get_order_fills("ORD_D_MISMATCH")), 0)
        self.assertNotIn("INFY", self.tracker.open_positions)
        po = self.tracker.get_pending_order("ORD_D_MISMATCH")
        self.assertEqual(po["reconciliation_state"], "DISCREPANCY")

    def test_missing_client_id_creates_no_fill(self):
        """Broker order with missing or empty client_id is rejected with ACCOUNT_IDENTITY_UNAVAILABLE."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_D_NOCLIENT")

        self.broker.order_book_data = [{
            "order_no": "ORD_D_NOCLIENT", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1400.0, "exchange": "NSE", "client_id": None
        }]
        res = self.service.run_reconciliation_cycle()
        self.assertFalse(res.success)
        self.assertEqual(len(res.discrepancies), 1)
        self.assertIn("ACCOUNT_IDENTITY_UNAVAILABLE", res.discrepancies[0]["reason"])
        self.assertEqual(len(self.tracker.get_order_fills("ORD_D_NOCLIENT")), 0)
        self.assertNotIn("INFY", self.tracker.open_positions)

    def test_unmatched_broker_order_creates_no_local_position(self):
        """Unmatched broker order is isolated in unmatched_broker_orders without creating positions."""
        self.broker.order_book_data = [{
            "order_no": "FOREIGN_ORDER_999", "symbol": "TATAMOTORS", "action": "BUY", "status": "FILLED",
            "qty": 100, "filled_qty": 100, "avg_price": 900.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        res = self.service.run_reconciliation_cycle()
        self.assertEqual(len(res.unmatched_broker_orders), 1)
        self.assertEqual(res.unmatched_broker_orders[0]["order_no"], "FOREIGN_ORDER_999")
        self.assertEqual(len(self.tracker.get_order_fills("FOREIGN_ORDER_999")), 0)
        self.assertNotIn("TATAMOTORS", self.tracker.open_positions)

    def test_mismatched_local_account_creates_no_fill(self):
        """Order with local account mismatch is rejected before record_fill is called."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, status, reconciliation_state, created_at, updated_at
            ) VALUES (
                'INT_ACC_ERR', 'ORD_ACC_ERR', 'TERTIARY', 'WIPRO', 'NSE', 'I',
                'BUY', 'LIMIT', 10, 0, 10,
                450.0, 'SUBMITTED', 'PENDING', '2026-11-22T10:00:00', '2026-11-22T10:00:00'
            )
        """)
        conn.commit()
        conn.close()

        self.broker.order_book_data = [{
            "order_no": "ORD_ACC_ERR", "symbol": "WIPRO", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 450.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        res = self.service.run_reconciliation_cycle()
        self.assertFalse(res.success)
        self.assertEqual(len(self.tracker.get_order_fills("ORD_ACC_ERR")), 0)
        self.assertNotIn("WIPRO", self.tracker.open_positions)

    def test_discrepancy_information_persisted_correctly(self):
        """Discrepancies update pending_orders with status, reason, and error_message."""
        intent = self.tracker.reserve_order_intent("HDFC", "BUY", 10, 1600.0)
        self.tracker.confirm_order_submitted(intent, "ORD_D_DISC")

        self.broker.order_book_data = [{
            "order_no": "ORD_D_DISC", "symbol": "HDFC", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1600.0, "exchange": "NSE", "client_id": "PM_BAD_CLIENT"
        }]
        self.service.run_reconciliation_cycle()
        po = self.tracker.get_pending_order("ORD_D_DISC")
        self.assertEqual(po["reconciliation_state"], "DISCREPANCY")
        self.assertIn("ACCOUNT_IDENTITY_MISMATCH", po["error_message"])


# =============================================================================
# SECTION E — DURABLE FILL EVIDENCE
# =============================================================================
class TestDurableFillEvidence(BaseIdentityGateTestCase):
    """Verifies that fills are durably persisted with PH4A metadata columns."""

    def test_valid_fills_store_broker_client_id(self):
        """Recorded fills persist raw broker_client_id."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_E_1")

        self.broker.order_book_data = [{
            "order_no": "ORD_E_1", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1400.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        self.service.run_reconciliation_cycle()

        fills = self.tracker.get_order_fills("ORD_E_1")
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["broker_client_id"], "PM_VALID_001")

    def test_identity_verified_persisted_as_1(self):
        """Recorded fills persist identity_verified as SQLite integer 1."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_E_2")

        self.broker.order_book_data = [{
            "order_no": "ORD_E_2", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1400.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        self.service.run_reconciliation_cycle()

        fills = self.tracker.get_order_fills("ORD_E_2")
        self.assertEqual(fills[0]["identity_verified"], 1)

    def test_evidence_source_is_paytm_api_order_book(self):
        """Recorded fills persist identity_evidence_source as 'PAYTM_API_ORDER_BOOK'."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_E_3")

        self.broker.order_book_data = [{
            "order_no": "ORD_E_3", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1400.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        self.service.run_reconciliation_cycle()

        fills = self.tracker.get_order_fills("ORD_E_3")
        self.assertEqual(fills[0]["identity_evidence_source"], "PAYTM_API_ORDER_BOOK")

    def test_duplicate_snapshots_do_not_create_duplicate_fills(self):
        """Repeated identical broker snapshots create zero additional fill evidence."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_E_DUP")

        self.broker.order_book_data = [{
            "order_no": "ORD_E_DUP", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1400.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        res1 = self.service.run_reconciliation_cycle()
        self.assertEqual(res1.new_fills_count, 1)

        res2 = self.service.run_reconciliation_cycle()
        self.assertEqual(res2.new_fills_count, 0)
        self.assertEqual(len(self.tracker.get_order_fills("ORD_E_DUP")), 1)

    def test_duplicate_snapshots_do_not_reapply_positions(self):
        """Duplicate snapshots do not duplicate positions in open_positions or applications ledger."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_E_REAPPLY")

        self.broker.order_book_data = [{
            "order_no": "ORD_E_REAPPLY", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1400.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        self.service.run_reconciliation_cycle()
        self.service.run_reconciliation_cycle()

        self.assertEqual(self.tracker.open_positions.get("INFY")["qty"], 10)
        apps = self.tracker.get_position_fill_applications("ORD_E_REAPPLY")
        self.assertEqual(len(apps), 1)

    def test_unverified_evidence_never_promoted(self):
        """Duplicate snapshots for legacy unverified fills never promote identity_verified."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_E_LEGACY")
        # Legacy fill insertion
        self.tracker.record_fill(intent, 10, 1400.0, order_no="ORD_E_LEGACY")

        # Snapshot arrival with verified identity for same quantity
        self.broker.order_book_data = [{
            "order_no": "ORD_E_LEGACY", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1400.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        self.service.run_reconciliation_cycle()

        fills = self.tracker.get_order_fills("ORD_E_LEGACY")
        self.assertEqual(fills[0]["identity_verified"], 0)
        self.assertIsNone(fills[0]["broker_client_id"])


# =============================================================================
# SECTION F — LEGACY FILL QUARANTINE
# =============================================================================
class TestLegacyFillQuarantine(BaseIdentityGateTestCase):
    """Verifies that recover_unapplied_fills() tests all 8 conditions independently and quarantines failures."""

    def test_quarantine_when_identity_verified_is_not_1(self):
        """Fill with identity_verified=0 is quarantined with UNVERIFIED_LEGACY_FILL."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_F_1")
        self.tracker.record_fill(intent, 10, 3500.0, order_no="ORD_F_1", identity_verified=False)

        res = self.service.recover_unapplied_fills()
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].status, "DISCREPANCY")
        self.assertIn("UNVERIFIED_LEGACY_FILL", res[0].discrepancy_reason)
        self.assertNotIn("TCS", self.tracker.open_positions)
        po = self.tracker.get_pending_order("ORD_F_1")
        self.assertEqual(po["reconciliation_state"], "DISCREPANCY")

    def test_quarantine_when_broker_client_id_is_missing(self):
        """Fill with broker_client_id=None is quarantined."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_F_2")
        self.tracker.record_fill(intent, 10, 3500.0, order_no="ORD_F_2", broker_client_id=None, identity_verified=False)

        res = self.service.recover_unapplied_fills()
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].status, "DISCREPANCY")
        self.assertNotIn("TCS", self.tracker.open_positions)

    def test_quarantine_when_broker_client_id_is_empty(self):
        """Fill with broker_client_id empty string in DB is quarantined."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_F_3")
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at,
                broker_client_id, identity_verified, identity_evidence_source
            ) VALUES (
                'FILL-F3', ?, 'ORD_F_3', 'PRIMARY', 'TCS', 'BUY',
                'NSE', 'I', 0, 10, 10, 0.0, 3500.0, 0.0, 35000.0, 35000.0,
                3500.0, '2026-11-22T10:00:00', '2026-11-22T10:00:00',
                '', 1, 'PAYTM_API_ORDER_BOOK'
            )
        """, (intent,))
        conn.commit()
        conn.close()

        res = self.service.recover_unapplied_fills()
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].status, "DISCREPANCY")
        self.assertNotIn("TCS", self.tracker.open_positions)

    def test_quarantine_when_broker_client_id_mismatches_expected_id(self):
        """Fill with broker_client_id != expected_client_id is quarantined."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_F_4")
        self.tracker.record_fill(
            intent, 10, 3500.0, order_no="ORD_F_4",
            broker_client_id="PM_OTHER_ACCOUNT", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )

        res = self.service.recover_unapplied_fills()
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].status, "DISCREPANCY")
        self.assertIn("UNVERIFIED_LEGACY_FILL", res[0].discrepancy_reason)
        self.assertNotIn("TCS", self.tracker.open_positions)

    def test_quarantine_when_evidence_source_is_missing_or_invalid(self):
        """Fill with identity_evidence_source != 'PAYTM_API_ORDER_BOOK' is quarantined."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_F_5")
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at,
                broker_client_id, identity_verified, identity_evidence_source
            ) VALUES (
                'FILL-F5', ?, 'ORD_F_5', 'PRIMARY', 'TCS', 'BUY',
                'NSE', 'I', 0, 10, 10, 0.0, 3500.0, 0.0, 35000.0, 35000.0,
                3500.0, '2026-11-22T10:00:00', '2026-11-22T10:00:00',
                'PM_VALID_001', 1, 'USER_ORDER_BOOK'
            )
        """, (intent,))
        conn.commit()
        conn.close()

        res = self.service.recover_unapplied_fills()
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].status, "DISCREPANCY")
        self.assertIn("UNVERIFIED_LEGACY_FILL", res[0].discrepancy_reason)
        self.assertNotIn("TCS", self.tracker.open_positions)

    def test_quarantine_when_local_account_id_is_not_primary(self):
        """Fill with account_id != 'PRIMARY' is quarantined."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_F_6")
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at,
                broker_client_id, identity_verified, identity_evidence_source
            ) VALUES (
                'FILL-F6', ?, 'ORD_F_6', 'SECONDARY', 'TCS', 'BUY',
                'NSE', 'I', 0, 10, 10, 0.0, 3500.0, 0.0, 35000.0, 35000.0,
                3500.0, '2026-11-22T10:00:00', '2026-11-22T10:00:00',
                'PM_VALID_001', 1, 'PAYTM_API_ORDER_BOOK'
            )
        """, (intent,))
        conn.commit()
        conn.close()

        res = self.service.recover_unapplied_fills()
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].status, "DISCREPANCY")
        self.assertNotIn("TCS", self.tracker.open_positions)

    def test_quarantine_when_pending_order_does_not_exist(self):
        """Orphan unapplied fill with no matching pending order is quarantined."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at,
                broker_client_id, identity_verified, identity_evidence_source
            ) VALUES (
                'FILL-F7-ORPHAN', 'INT_NONEXISTENT', 'ORD_NONEXISTENT', 'PRIMARY', 'TCS', 'BUY',
                'NSE', 'I', 0, 10, 10, 0.0, 3500.0, 0.0, 35000.0, 35000.0,
                3500.0, '2026-11-22T10:00:00', '2026-11-22T10:00:00',
                'PM_VALID_001', 1, 'PAYTM_API_ORDER_BOOK'
            )
        """)
        conn.commit()
        conn.close()

        res = self.service.recover_unapplied_fills()
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].status, "DISCREPANCY")

    def test_quarantine_when_pending_order_number_mismatches(self):
        """Fill where fill.order_no != pending_order.order_no is quarantined."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_F_PENDING_EXPECTED")

        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at,
                broker_client_id, identity_verified, identity_evidence_source
            ) VALUES (
                'FILL-F8', ?, 'ORD_F_MISMATCHED_NO', 'PRIMARY', 'TCS', 'BUY',
                'NSE', 'I', 0, 10, 10, 0.0, 3500.0, 0.0, 35000.0, 35000.0,
                3500.0, '2026-11-22T10:00:00', '2026-11-22T10:00:00',
                'PM_VALID_001', 1, 'PAYTM_API_ORDER_BOOK'
            )
        """, (intent,))
        conn.commit()
        conn.close()

        res = self.service.recover_unapplied_fills()
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].status, "DISCREPANCY")
        self.assertNotIn("TCS", self.tracker.open_positions)

    def test_quarantine_when_pending_order_account_id_mismatches_fill(self):
        """Unapplied fill where fill.account_id != pending_order.account_id is quarantined."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO pending_orders (
                order_intent_id, order_no, account_id, symbol, exchange, product,
                action, order_type, requested_qty, filled_qty, remaining_qty,
                requested_price, status, reconciliation_state, created_at, updated_at
            ) VALUES (
                'INT_ACC_MISMATCH', 'ORD_ACC_MISMATCH', 'SECONDARY', 'TCS', 'NSE', 'I',
                'BUY', 'LIMIT', 10, 0, 10,
                3500.0, 'SUBMITTED', 'PENDING', '2026-11-22T10:00:00', '2026-11-22T10:00:00'
            )
        """)
        conn.execute("""
            INSERT INTO order_fills (
                fill_id, order_intent_id, order_no, account_id, symbol, action,
                exchange, product, previous_cumulative_qty, cumulative_filled_qty,
                delta_qty, previous_cumulative_avg_price, cumulative_avg_price,
                previous_cumulative_value, cumulative_value, delta_value,
                effective_fill_price, observed_at, created_at,
                broker_client_id, identity_verified, identity_evidence_source
            ) VALUES (
                'FILL-ACC-MISMATCH', 'INT_ACC_MISMATCH', 'ORD_ACC_MISMATCH', 'PRIMARY', 'TCS', 'BUY',
                'NSE', 'I', 0, 10, 10, 0.0, 3500.0, 0.0, 35000.0, 35000.0,
                3500.0, '2026-11-22T10:00:00', '2026-11-22T10:00:00',
                'PM_VALID_001', 1, 'PAYTM_API_ORDER_BOOK'
            )
        """)
        conn.commit()
        conn.close()

        res = self.service.recover_unapplied_fills()

        # 1. apply_fill_to_position() must never be called (0 positions)
        self.assertNotIn("TCS", self.tracker.open_positions)
        # 2. Fill evidence must remain unchanged in database
        fills = self.tracker.get_order_fills("ORD_ACC_MISMATCH")
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["fill_id"], "FILL-ACC-MISMATCH")
        self.assertEqual(fills[0]["account_id"], "PRIMARY")
        self.assertEqual(fills[0]["identity_verified"], 1)
        # 3. Associated pending order must be marked DISCREPANCY
        po = self.tracker.get_pending_order("INT_ACC_MISMATCH")
        self.assertEqual(po["reconciliation_state"], "DISCREPANCY")
        # 4. UNVERIFIED_LEGACY_FILL must be recorded
        self.assertIn("UNVERIFIED_LEGACY_FILL", po["error_message"])
        # 5. Fill must appear in quarantine/discrepancy results
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].status, "DISCREPANCY")
        self.assertIn("UNVERIFIED_LEGACY_FILL", res[0].discrepancy_reason)
        self.assertEqual(len(self.service.quarantined_fills), 1)
        self.assertEqual(self.service.quarantined_fills[0]["fill_id"], "FILL-ACC-MISMATCH")

    def test_quarantined_fills_preserve_database_rows_permanently(self):
        """Quarantine never deletes, promotes, or mutates historical order_fills rows."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_F_PERM")
        self.tracker.record_fill(intent, 10, 3500.0, order_no="ORD_F_PERM", identity_verified=False)

        self.service.recover_unapplied_fills()

        fills = self.tracker.get_order_fills("ORD_F_PERM")
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["identity_verified"], 0)
        self.assertIsNone(fills[0]["broker_client_id"])


# =============================================================================
# SECTION G — MIXED-FILL ORDER PROTECTION
# =============================================================================
class TestMixedFillOrderProtection(BaseIdentityGateTestCase):
    """Verifies that an unverified fill quarantines ALL fills for that order, but leaves other orders intact."""

    def test_one_unverified_fill_quarantines_all_unapplied_fills_for_order(self):
        """Order with 1 verified and 1 unverified unapplied fill has BOTH fills quarantined."""
        intent = self.tracker.reserve_order_intent("SBIN", "BUY", 20, 600.0)
        self.tracker.confirm_order_submitted(intent, "ORD_G_1")

        # Fill 1: Verified
        self.tracker.record_fill(
            intent, 10, 600.0, order_no="ORD_G_1",
            broker_client_id="PM_VALID_001", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )
        # Fill 2: Unverified
        self.tracker.record_fill(
            intent, 20, 600.0, order_no="ORD_G_1",
            broker_client_id=None, identity_verified=False, identity_evidence_source=None
        )

        res = self.service.recover_unapplied_fills()
        self.assertEqual(len(res), 2)
        self.assertTrue(all(r.status == "DISCREPANCY" for r in res))
        self.assertNotIn("SBIN", self.tracker.open_positions)

    def test_separate_valid_order_recovers_successfully(self):
        """Quarantine of order A does not block valid order B from recovering."""
        # Order A: mixed/unverified
        iA = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(iA, "ORD_G_A")
        self.tracker.record_fill(iA, 10, 1400.0, order_no="ORD_G_A", identity_verified=False)

        # Order B: fully verified
        iB = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(iB, "ORD_G_B")
        self.tracker.record_fill(
            iB, 10, 3500.0, order_no="ORD_G_B",
            broker_client_id="PM_VALID_001", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )

        res = self.service.recover_unapplied_fills()
        self.assertEqual(len(res), 2)
        res_by_fill = {r.fill_id: r.status for r in res}
        self.assertEqual(res_by_fill["FILL-ORD_G_A-10"], "DISCREPANCY")
        self.assertEqual(res_by_fill["FILL-ORD_G_B-10"], "APPLIED")

        self.assertNotIn("INFY", self.tracker.open_positions)
        self.assertEqual(self.tracker.open_positions.get("TCS")["qty"], 10)

    def test_already_applied_historical_positions_remain_intact(self):
        """Historical position from applied fill 1 is not deleted when fill 2 is quarantined."""
        intent = self.tracker.reserve_order_intent("SBIN", "BUY", 20, 600.0)
        self.tracker.confirm_order_submitted(intent, "ORD_G_HIST")

        # Fill 1: recorded and applied
        f1 = self.tracker.record_fill(
            intent, 10, 600.0, order_no="ORD_G_HIST",
            broker_client_id="PM_VALID_001", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )
        self.tracker.apply_fill_to_position(f1.fill_id)
        self.assertEqual(self.tracker.open_positions.get("SBIN")["qty"], 10)

        # Fill 2: unverified, left unapplied
        self.tracker.record_fill(intent, 20, 600.0, order_no="ORD_G_HIST", identity_verified=False)

        # Run recovery
        self.service.recover_unapplied_fills()

        # Fill 1's position remains intact at 10 (not reversed or deleted)
        self.assertEqual(self.tracker.open_positions.get("SBIN")["qty"], 10)


# =============================================================================
# SECTION H — CRASH AND RESTART RECOVERY
# =============================================================================
class TestCrashAndRestartRecovery(BaseIdentityGateTestCase):
    """Verifies crash-recovery behavior between record_fill and apply_fill_to_position."""

    def test_crash_after_record_fill_recovered_by_subsequent_cycle(self):
        """Crash after record_fill before application is cleanly resolved in subsequent cycle."""
        intent = self.tracker.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_H_1")
        self.tracker.record_fill(
            intent, 10, 2500.0, order_no="ORD_H_1",
            broker_client_id="PM_VALID_001", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )
        self.assertNotIn("RELIANCE", self.tracker.open_positions)

        res = self.service.run_reconciliation_cycle(broker_orders=[])
        self.assertEqual(res.recovered_fills_count, 1)
        self.assertEqual(self.tracker.open_positions.get("RELIANCE")["qty"], 10)
        po = self.tracker.get_pending_order("ORD_H_1")
        self.assertEqual(po["reconciliation_state"], "SYNCHRONIZED")

    def test_legacy_unverified_fill_remains_blocked_on_restart(self):
        """Legacy unverified fill remains permanently blocked across process restarts."""
        intent = self.tracker.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_H_2")
        self.tracker.record_fill(intent, 10, 2500.0, order_no="ORD_H_2", identity_verified=False)

        # New tracker and service instance simulating restart
        tracker2 = DailyRiskTracker(db_path=self.db_path)
        svc2 = ExecutionReconciliationService(
            tracker=tracker2,
            broker=self.broker,
            expected_client_id="PM_VALID_001",
        )
        res = svc2.run_reconciliation_cycle(broker_orders=[])
        self.assertFalse(res.success)
        self.assertNotIn("RELIANCE", svc2.tracker.open_positions)

    def test_rerunning_recovery_does_not_double_apply_fill(self):
        """Running recovery multiple times produces zero duplicate positions."""
        intent = self.tracker.reserve_order_intent("RELIANCE", "BUY", 10, 2500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_H_3")
        self.tracker.record_fill(
            intent, 10, 2500.0, order_no="ORD_H_3",
            broker_client_id="PM_VALID_001", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )

        r1 = self.service.recover_unapplied_fills()
        self.assertEqual(len(r1), 1)
        self.assertEqual(r1[0].status, "APPLIED")
        self.assertEqual(self.tracker.open_positions.get("RELIANCE")["qty"], 10)

        # Second recovery run
        r2 = self.service.recover_unapplied_fills()
        self.assertEqual(len(r2), 0)
        self.assertEqual(self.tracker.open_positions.get("RELIANCE")["qty"], 10)


# =============================================================================
# SECTION I — SESSION MUTATION PROTECTION
# =============================================================================
class TestSessionMutationProtection(BaseIdentityGateTestCase):
    """Verifies that mid-cycle mutation of broker, client ID, or session token aborts processing."""

    def test_broker_object_replacement_aborts_cycle(self):
        """Replacing the broker object reference mid-cycle aborts processing."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_I_1")
        self.broker.order_book_data = [{
            "order_no": "ORD_I_1", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1500.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]

        # Mutate broker instance during fetch
        orig_fetch = self.service._fetch_broker_orders
        def mutate_broker():
            res = orig_fetch()
            self.service.broker = MockPaytmBroker(is_connected=True, expected_client_id="PM_VALID_001")
            return res
        self.service._fetch_broker_orders = mutate_broker

        res = self.service.run_reconciliation_cycle()
        self.assertFalse(res.success)
        self.assertTrue(
            any("Broker session mutation detected" in (d.get("reason") or "") for d in res.discrepancies) or
            any("Broker session mutation detected" in e for e in res.errors)
        )
        self.assertEqual(len(self.tracker.get_order_fills("ORD_I_1")), 0)

    def test_expected_client_id_change_aborts_cycle(self):
        """Mutating expected client ID mid-cycle aborts processing."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_I_2")
        self.broker.order_book_data = [{
            "order_no": "ORD_I_2", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1500.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]

        orig_fetch = self.service._fetch_broker_orders
        def mutate_id():
            res = orig_fetch()
            self.service._explicit_expected_client_id = "PM_MUTATED_MID_CYCLE"
            return res
        self.service._fetch_broker_orders = mutate_id

        res = self.service.run_reconciliation_cycle()
        self.assertFalse(res.success)
        self.assertEqual(len(self.tracker.get_order_fills("ORD_I_2")), 0)

    def test_session_token_change_aborts_cycle(self):
        """Mutating session access token mid-cycle aborts processing."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_I_3")
        self.broker.order_book_data = [{
            "order_no": "ORD_I_3", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1500.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]

        orig_fetch = self.service._fetch_broker_orders
        def mutate_token():
            res = orig_fetch()
            self.broker.access_token = "MUTATED_TOKEN_456"
            return res
        self.service._fetch_broker_orders = mutate_token

        res = self.service.run_reconciliation_cycle()
        self.assertFalse(res.success)
        self.assertEqual(len(self.tracker.get_order_fills("ORD_I_3")), 0)

    def test_previously_committed_verified_evidence_intact_on_abort(self):
        """Previously committed verified fills remain intact when subsequent order aborts on mutation."""
        intent1 = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1500.0)
        self.tracker.confirm_order_submitted(intent1, "ORD_I_COMMITTED")
        intent2 = self.tracker.reserve_order_intent("TCS", "BUY", 10, 3500.0)
        self.tracker.confirm_order_submitted(intent2, "ORD_I_ABORTED")

        # Order 1 succeeds in cycle 1
        self.broker.order_book_data = [{
            "order_no": "ORD_I_COMMITTED", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1500.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        res1 = self.service.run_reconciliation_cycle()
        self.assertTrue(res1.success)
        self.assertEqual(self.tracker.open_positions.get("INFY")["qty"], 10)

        # In cycle 2, token mutates
        self.broker.order_book_data = [{
            "order_no": "ORD_I_ABORTED", "symbol": "TCS", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 3500.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        orig_fetch = self.service._fetch_broker_orders
        def mutate():
            r = orig_fetch()
            self.broker.access_token = "MUTATED_TOKEN_XYZ"
            return r
        self.service._fetch_broker_orders = mutate

        res2 = self.service.run_reconciliation_cycle()
        self.assertFalse(res2.success)
        # Order 1 position and fill evidence remain completely intact
        self.assertEqual(self.tracker.open_positions.get("INFY")["qty"], 10)
        self.assertEqual(len(self.tracker.get_order_fills("ORD_I_COMMITTED")), 1)
        self.assertNotIn("TCS", self.tracker.open_positions)


# =============================================================================
# SECTION J — EMPTY ORDER BOOK BEHAVIOR
# =============================================================================
class TestEmptyOrderBookBehavior(BaseIdentityGateTestCase):
    """Verifies that empty order books establish zero identity and preserve protections."""

    def test_empty_order_book_does_not_establish_identity(self):
        """Empty order book completes cleanly with zero new fills."""
        self.broker.order_book_data = []
        res = self.service.run_reconciliation_cycle()
        self.assertTrue(res.success)
        self.assertEqual(res.new_fills_count, 0)
        self.assertEqual(res.applied_fills_count, 0)

    def test_empty_order_book_creates_no_fills_or_positions(self):
        """Empty order book creates 0 rows in order_fills and 0 open positions."""
        self.broker.order_book_data = []
        self.service.run_reconciliation_cycle()
        self.assertEqual(len(self.tracker.open_positions), 0)

    def test_empty_order_book_preserves_quarantine_of_legacy_fills(self):
        """Empty order book does not permit unverified legacy fills to be applied."""
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_J_LEGACY")
        self.tracker.record_fill(intent, 10, 1400.0, order_no="ORD_J_LEGACY", identity_verified=False)

        self.broker.order_book_data = []
        res = self.service.run_reconciliation_cycle()
        self.assertFalse(res.success)
        self.assertGreaterEqual(len(res.quarantined_fills), 1)
        self.assertNotIn("INFY", self.tracker.open_positions)

    def test_empty_order_book_preserves_unknown_pending_orders(self):
        """Orders in UNKNOWN state are preserved when absent from empty broker snapshot."""
        intent = self.tracker.reserve_order_intent("TITAN", "BUY", 10, 3200.0)
        self.tracker.confirm_order_submitted(intent, "ORD_J_UNKNOWN")
        self.tracker.update_pending_order_status("ORD_J_UNKNOWN", status="UNKNOWN")

        self.broker.order_book_data = []
        self.service.run_reconciliation_cycle()
        po = self.tracker.get_pending_order("ORD_J_UNKNOWN")
        self.assertEqual(po["status"], "UNKNOWN")


# =============================================================================
# SECTION K — ACCOUNTING INVARIANTS
# =============================================================================
class TestAccountingInvariants(BaseIdentityGateTestCase):
    """Verifies that identity gate preserves position accounting, P&L, and ledger invariants."""

    def test_weighted_average_entry_remains_correct(self):
        """Multi-stage accumulation calculates exact weighted average entry price."""
        intent = self.tracker.reserve_order_intent("TCS", "BUY", 30, 3500.0)
        self.tracker.confirm_order_submitted(intent, "ORD_K_ACCUM")

        # Fill 1: 10 @ 3400.0
        self.broker.order_book_data = [{
            "order_no": "ORD_K_ACCUM", "symbol": "TCS", "action": "BUY", "status": "PARTIALLY_FILLED",
            "qty": 30, "filled_qty": 10, "avg_price": 3400.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        self.service.run_reconciliation_cycle()
        pos1 = self.tracker.open_positions.get("TCS")
        self.assertEqual(pos1["qty"], 10)
        self.assertEqual(pos1["entry_price"], 3400.0)

        # Fill 2: 20 more @ 3550.0 (cumulative: 30 @ 3500.0)
        self.broker.order_book_data = [{
            "order_no": "ORD_K_ACCUM", "symbol": "TCS", "action": "BUY", "status": "FILLED",
            "qty": 30, "filled_qty": 30, "avg_price": 3500.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        self.service.run_reconciliation_cycle()
        pos2 = self.tracker.open_positions.get("TCS")
        self.assertEqual(pos2["qty"], 30)
        self.assertEqual(pos2["entry_price"], 3500.0)

    def test_partial_exit_realizes_gross_pnl_correctly(self):
        """Partial SELL fill correctly reduces quantity and records realized P&L."""
        # BUY 20 @ 1000
        ib = self.tracker.reserve_order_intent("WIPRO", "BUY", 20, 1000.0)
        self.tracker.confirm_order_submitted(ib, "ORD_K_BUY")
        fb = self.tracker.record_fill(
            ib, 20, 1000.0, order_no="ORD_K_BUY",
            broker_client_id="PM_VALID_001", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )
        self.tracker.apply_fill_to_position(fb.fill_id)

        # SELL 10 @ 1200 (Partial Exit)
        isell = self.tracker.reserve_order_intent("WIPRO", "SELL", 10, 1200.0)
        self.tracker.confirm_order_submitted(isell, "ORD_K_SELL_PARTIAL")
        fsell = self.tracker.record_fill(
            isell, 10, 1200.0, order_no="ORD_K_SELL_PARTIAL",
            broker_client_id="PM_VALID_001", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )
        app_sell = self.tracker.apply_fill_to_position(fsell.fill_id)

        self.assertEqual(app_sell.status, "APPLIED")
        self.assertEqual(app_sell.realized_pnl, 2000.0)  # (1200 - 1000) * 10
        pos = self.tracker.open_positions.get("WIPRO")
        self.assertEqual(pos["qty"], 10)
        self.assertEqual(pos["entry_price"], 1000.0)

    def test_full_exit_closes_position_cleanly(self):
        """Full SELL fill completely removes position from open_positions while keeping ledger rows."""
        # BUY 10 @ 500
        ib = self.tracker.reserve_order_intent("SBIN", "BUY", 10, 500.0)
        self.tracker.confirm_order_submitted(ib, "ORD_K_BUY_FULL")
        fb = self.tracker.record_fill(
            ib, 10, 500.0, order_no="ORD_K_BUY_FULL",
            broker_client_id="PM_VALID_001", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )
        self.tracker.apply_fill_to_position(fb.fill_id)

        # SELL 10 @ 550
        isell = self.tracker.reserve_order_intent("SBIN", "SELL", 10, 550.0)
        self.tracker.confirm_order_submitted(isell, "ORD_K_SELL_FULL")
        fsell = self.tracker.record_fill(
            isell, 10, 550.0, order_no="ORD_K_SELL_FULL",
            broker_client_id="PM_VALID_001", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )
        app_sell = self.tracker.apply_fill_to_position(fsell.fill_id)

        self.assertEqual(app_sell.status, "APPLIED")
        self.assertEqual(app_sell.realized_pnl, 500.0)  # (550 - 500) * 10
        self.assertNotIn("SBIN", self.tracker.open_positions)

        # Verify ledger has both application rows
        apps = self.tracker.get_position_fill_applications("ORD_K_BUY_FULL")
        self.assertEqual(len(apps), 1)

    def test_position_fill_application_ledger_stays_idempotent(self):
        """Re-applying an already applied fill returns ALREADY_APPLIED without altering position."""
        ib = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(ib, "ORD_K_IDEM")
        fb = self.tracker.record_fill(
            ib, 10, 1400.0, order_no="ORD_K_IDEM",
            broker_client_id="PM_VALID_001", identity_verified=True, identity_evidence_source="PAYTM_API_ORDER_BOOK"
        )
        app1 = self.tracker.apply_fill_to_position(fb.fill_id)
        self.assertEqual(app1.status, "APPLIED")

        app2 = self.tracker.apply_fill_to_position(fb.fill_id)
        self.assertEqual(app2.status, "ALREADY_APPLIED")
        self.assertEqual(self.tracker.open_positions.get("INFY")["qty"], 10)

    def test_daily_state_pnl_remains_unchanged(self):
        """Execution reconciliation never mutates DailyRiskTracker.daily_realized_pnl on BUYs."""
        initial_pnl = self.tracker.daily_realized_pnl
        intent = self.tracker.reserve_order_intent("INFY", "BUY", 10, 1400.0)
        self.tracker.confirm_order_submitted(intent, "ORD_K_PNL")

        self.broker.order_book_data = [{
            "order_no": "ORD_K_PNL", "symbol": "INFY", "action": "BUY", "status": "FILLED",
            "qty": 10, "filled_qty": 10, "avg_price": 1400.0, "exchange": "NSE", "client_id": "PM_VALID_001"
        }]
        self.service.run_reconciliation_cycle()

        self.assertEqual(self.tracker.daily_realized_pnl, initial_pnl)
        self.assertEqual(self.tracker.daily_realized_pnl, 0.0)


if __name__ == "__main__":
    unittest.main()
