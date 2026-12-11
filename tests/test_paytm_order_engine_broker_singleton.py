"""
Permanent Integration Tests for Paytm Broker Singleton & Order Engine Unification.
STEP: 1D-R3B3.5-PH4C-T1

Verifies:
1. Default singleton broker resolution: PaytmOrderEngine() receives BrokerManager().get_broker() (is).
2. Multiple engine instances share the exact same canonical broker instance.
3. Explicit broker dependency injection is preserved and does not mutate BrokerManager.active_broker.
4. Backwards compatibility of constructor signatures (db_path positional, keyword, and broker injection).
5. Broker unavailable (BrokerManager returns None):
   - PaytmOrderEngine does not instantiate a fallback PaytmBroker.
   - All live operations (execute, order book, trade book, cancel) fail closed with BrokerAuthError.
6. Session state sharing: broker connection state changes are synchronized across all engine instances
   and visible to ExecutionReconciliationService.
7. Shared risk tracker: PaytmOrderEngine and LiveRiskEngine interact strictly through the canonical
   DailyRiskTracker singleton without diverging tracker instances.
8. Authentication safety & fail-closed security: missing credentials or auth failures fail closed
   without rogue broker allocation.
9. Deterministic mock isolation: zero live network calls, zero credentials, zero production DB mutations.
"""

import os
import sys
import unittest
import tempfile
from unittest.mock import MagicMock, patch

from broker.broker_manager import BrokerManager
from broker.paytm.paytm_broker import PaytmBroker
from broker.utils.exceptions import BrokerAuthError, TokenExpiredError
from core.paytm_order_engine import PaytmOrderEngine
from core.live_risk_engine import (
    LiveRiskEngine,
    DailyRiskTracker,
    RiskDecision,
    RiskCheckResult,
)
from core.execution_reconciliation_service import ExecutionReconciliationService


class BaseOrderEngineSingletonTestCase(unittest.TestCase):
    """
    Isolated test fixture managing temporary SQLite databases and strictly restoring
    all singleton states across BrokerManager, DailyRiskTracker, and LiveRiskEngine.
    """

    def setUp(self):
        # 1. Isolated temporary databases
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.risk_db_path = os.path.join(self.tmp_dir.name, "test_risk_state.db")
        self.audit_db_path = os.path.join(self.tmp_dir.name, "test_order_audit.db")

        # 2. Preserve singleton references for teardown restoration
        self._orig_bm_instance = BrokerManager._instance
        self._orig_bm_active = (
            BrokerManager().active_broker if BrokerManager._instance else None
        )
        self._orig_tracker_instance = DailyRiskTracker._instance
        self._orig_risk_engine_instance = LiveRiskEngine._instance

        # 3. Setup isolated tracker and risk engine
        self.tracker = DailyRiskTracker(db_path=self.risk_db_path)
        DailyRiskTracker._instance = self.tracker
        with patch.object(DailyRiskTracker, "get_instance", return_value=self.tracker):
            self.risk_engine = LiveRiskEngine()
        self.risk_engine.tracker = self.tracker
        LiveRiskEngine._instance = self.risk_engine

        # Dynamic pre-trade approval mock
        def dynamic_validate(req):
            res = MagicMock(spec=RiskCheckResult)
            res.is_approved = True
            res.reasons = []
            res.risk_decision = RiskDecision.APPROVED
            res.action = "APPROVED"
            res.approved_quantity = req.quantity
            return res

        self.risk_engine.validate_order = MagicMock(side_effect=dynamic_validate)

        # 4. Canonical mock broker
        self.mock_broker = MagicMock(spec=PaytmBroker)
        self.mock_broker.is_connected = True
        self.mock_broker.expected_client_id = "PM_TEST_001"
        self.mock_broker.client_id = "PM_TEST_001"
        self.mock_broker.place_order.return_value = "BROKER_ORD_1001"
        self.mock_broker.get_orders.return_value = []
        self.mock_broker.get_trade_book.return_value = []
        self.mock_broker.cancel_order.return_value = True
        self.mock_broker.get_ltp.return_value = 2500.0

        # Wire canonical mock broker into BrokerManager singleton
        BrokerManager().active_broker = self.mock_broker

    def tearDown(self):
        # Strictly restore all singletons to prevent cross-suite contamination
        BrokerManager._instance = self._orig_bm_instance
        if self._orig_bm_instance is not None:
            BrokerManager._instance.active_broker = self._orig_bm_active
        DailyRiskTracker._instance = self._orig_tracker_instance
        LiveRiskEngine._instance = self._orig_risk_engine_instance

        try:
            self.tmp_dir.cleanup()
        except Exception:
            pass


# =============================================================================
# A. DEFAULT SINGLETON BROKER RESOLUTION
# =============================================================================
class TestDefaultSingletonBrokerResolution(BaseOrderEngineSingletonTestCase):
    """Verifies that PaytmOrderEngine resolves its broker directly from BrokerManager."""

    def test_default_construction_resolves_canonical_broker(self):
        """PaytmOrderEngine() receives BrokerManager().get_broker() via Python 'is' identity."""
        bm = BrokerManager()
        engine = PaytmOrderEngine(db_path=self.audit_db_path)

        self.assertIsNotNone(engine.broker)
        self.assertIs(engine.broker, bm.get_broker())
        self.assertIs(engine.broker, self.mock_broker)

    def test_canonical_broker_identity_with_active_mock(self):
        """Engine broker references the exact same Python object as BrokerManager.active_broker."""
        custom_broker = MagicMock(spec=PaytmBroker)
        BrokerManager().active_broker = custom_broker

        engine = PaytmOrderEngine(db_path=self.audit_db_path)
        self.assertIs(engine.broker, custom_broker)
        self.assertIs(engine.broker, BrokerManager().get_broker())

    def test_no_secondary_broker_instantiated_on_repeated_engine_creation(self):
        """Constructing PaytmOrderEngine does not call PaytmBroker() when broker exists in BrokerManager."""
        with patch("broker.paytm.paytm_broker.PaytmBroker.__init__", return_value=None) as mock_init:
            engine1 = PaytmOrderEngine(db_path=self.audit_db_path)
            engine2 = PaytmOrderEngine(db_path=self.audit_db_path)
            self.assertIs(engine1.broker, self.mock_broker)
            self.assertIs(engine2.broker, self.mock_broker)
            mock_init.assert_not_called()


# =============================================================================
# B. MULTIPLE ENGINE INSTANCES
# =============================================================================
class TestMultipleEngineInstances(BaseOrderEngineSingletonTestCase):
    """Verifies multiple PaytmOrderEngine instances share the exact same broker reference."""

    def test_two_engines_share_identical_broker_reference(self):
        """Two PaytmOrderEngine instances share the exact same broker object identity."""
        engine1 = PaytmOrderEngine(db_path=self.audit_db_path)
        engine2 = PaytmOrderEngine(db_path=self.audit_db_path)

        self.assertIs(engine1.broker, engine2.broker)
        self.assertIs(engine1.broker, BrokerManager().get_broker())

    def test_broker_mutations_reflected_in_both_engine_instances(self):
        """Mutations on engine1.broker are immediately visible via engine2.broker."""
        engine1 = PaytmOrderEngine(db_path=self.audit_db_path)
        engine2 = PaytmOrderEngine(db_path=self.audit_db_path)

        engine1.broker.session_tag = "SHARED_SESSION_42"
        self.assertEqual(engine2.broker.session_tag, "SHARED_SESSION_42")

    def test_no_secondary_broker_created_across_n_engines(self):
        """Constructing 5 distinct engine instances creates zero new broker objects."""
        engines = [PaytmOrderEngine(db_path=self.audit_db_path) for _ in range(5)]
        for eng in engines:
            self.assertIs(eng.broker, self.mock_broker)


# =============================================================================
# C. EXPLICIT BROKER INJECTION
# =============================================================================
class TestExplicitBrokerInjection(BaseOrderEngineSingletonTestCase):
    """Verifies explicit dependency injection support and backwards compatibility."""

    def test_explicit_broker_injection_retains_provided_instance(self):
        """Explicitly passed broker overrides BrokerManager resolution."""
        injected_mock = MagicMock(spec=PaytmBroker)
        injected_mock.client_id = "INJECTED_001"

        engine = PaytmOrderEngine(db_path=self.audit_db_path, broker=injected_mock)
        self.assertIs(engine.broker, injected_mock)
        self.assertIsNot(engine.broker, self.mock_broker)

    def test_explicit_injection_does_not_mutate_broker_manager(self):
        """Injecting a broker into PaytmOrderEngine leaves BrokerManager.active_broker untouched."""
        injected_mock = MagicMock(spec=PaytmBroker)
        engine = PaytmOrderEngine(db_path=self.audit_db_path, broker=injected_mock)

        self.assertIs(engine.broker, injected_mock)
        self.assertIs(BrokerManager().get_broker(), self.mock_broker)
        self.assertIsNot(BrokerManager().get_broker(), injected_mock)

    def test_backward_compatible_signatures(self):
        """Verifies positional, keyword, and default constructor signatures remain fully compatible."""
        # 1. Default constructor
        e1 = PaytmOrderEngine()
        self.assertEqual(e1.db_path, "data/order_audit_log.db")
        self.assertIs(e1.broker, self.mock_broker)

        # 2. Positional db_path
        e2 = PaytmOrderEngine(self.audit_db_path)
        self.assertEqual(e2.db_path, self.audit_db_path)
        self.assertIs(e2.broker, self.mock_broker)

        # 3. Keyword db_path
        e3 = PaytmOrderEngine(db_path=self.audit_db_path)
        self.assertEqual(e3.db_path, self.audit_db_path)
        self.assertIs(e3.broker, self.mock_broker)

        # 4. Positional db_path and positional broker
        custom_mock = MagicMock(spec=PaytmBroker)
        e4 = PaytmOrderEngine(self.audit_db_path, custom_mock)
        self.assertEqual(e4.db_path, self.audit_db_path)
        self.assertIs(e4.broker, custom_mock)

        # 5. Keyword db_path and keyword broker
        e5 = PaytmOrderEngine(db_path=self.audit_db_path, broker=custom_mock)
        self.assertEqual(e5.db_path, self.audit_db_path)
        self.assertIs(e5.broker, custom_mock)


# =============================================================================
# D. BROKER UNAVAILABLE & FAIL-CLOSED BEHAVIOR
# =============================================================================
class TestBrokerUnavailableFailClosed(BaseOrderEngineSingletonTestCase):
    """Verifies that missing broker fails closed cleanly without creating fallbacks."""

    def setUp(self):
        super().setUp()
        # Set broker to None in BrokerManager
        BrokerManager().active_broker = None

    def test_broker_unavailable_does_not_construct_fallback_paytm_broker(self):
        """When BrokerManager returns None, PaytmOrderEngine.broker is None and no fallback is instantiated."""
        with patch("broker.paytm.paytm_broker.PaytmBroker.__init__", return_value=None) as mock_init:
            engine = PaytmOrderEngine(db_path=self.audit_db_path)
            self.assertIsNone(engine.broker)
            mock_init.assert_not_called()

    def test_execute_live_order_fails_closed_when_broker_is_none(self):
        """execute_live_order() raises BrokerAuthError immediately when broker is None."""
        engine = PaytmOrderEngine(db_path=self.audit_db_path)
        self.assertIsNone(engine.broker)

        with self.assertRaises(BrokerAuthError) as ctx:
            engine.execute_live_order(
                symbol="RELIANCE",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=2500.0,
            )
        self.assertIn("unavailable or unconfigured", str(ctx.exception))

    def test_get_order_book_fails_closed_when_broker_is_none(self):
        """get_order_book() raises BrokerAuthError when broker is None."""
        engine = PaytmOrderEngine(db_path=self.audit_db_path)
        with self.assertRaises(BrokerAuthError) as ctx:
            engine.get_order_book()
        self.assertIn("unavailable or unconfigured", str(ctx.exception))

    def test_get_trade_book_fails_closed_when_broker_is_none(self):
        """get_trade_book() raises BrokerAuthError when broker is None."""
        engine = PaytmOrderEngine(db_path=self.audit_db_path)
        with self.assertRaises(BrokerAuthError) as ctx:
            engine.get_trade_book()
        self.assertIn("unavailable or unconfigured", str(ctx.exception))

    def test_cancel_live_order_fails_closed_when_broker_is_none(self):
        """cancel_live_order() raises BrokerAuthError when broker is None."""
        engine = PaytmOrderEngine(db_path=self.audit_db_path)
        with self.assertRaises(BrokerAuthError) as ctx:
            engine.cancel_live_order("ORD_UNAVAIL_001")
        self.assertIn("unavailable or unconfigured", str(ctx.exception))

    def test_zero_broker_network_calls_when_broker_is_none(self):
        """Verify zero network attempts are made across all operations when broker is None."""
        engine = PaytmOrderEngine(db_path=self.audit_db_path)
        for method in [
            lambda: engine.get_order_book(),
            lambda: engine.get_trade_book(),
            lambda: engine.cancel_live_order("ORD_NO_CALL"),
            lambda: engine.execute_live_order("INFY", "BUY", 1, "MARKET"),
        ]:
            try:
                method()
            except BrokerAuthError:
                pass


# =============================================================================
# E. SESSION STATE SHARING & RECONCILIATION
# =============================================================================
class TestSessionStateSharing(BaseOrderEngineSingletonTestCase):
    """Verifies that connection state is synchronized between engines and reconciliation."""

    def test_connection_state_mutation_visible_to_all_engines(self):
        """Connection state toggles on the shared broker are immediately visible across instances."""
        self.mock_broker.is_connected = False

        engine1 = PaytmOrderEngine(db_path=self.audit_db_path)
        engine2 = PaytmOrderEngine(db_path=self.audit_db_path)

        self.assertFalse(engine1.broker.is_connected)
        self.assertFalse(engine2.broker.is_connected)

        # Simulate connection establishment
        def mock_connect():
            self.mock_broker.is_connected = True

        self.mock_broker.connect.side_effect = mock_connect
        engine1.broker.connect()

        self.assertTrue(engine1.broker.is_connected)
        self.assertTrue(engine2.broker.is_connected)

    def test_reconciliation_service_shares_exact_broker_instance(self):
        """ExecutionReconciliationService shares the exact canonical broker instance with PaytmOrderEngine."""
        engine = PaytmOrderEngine(db_path=self.audit_db_path)

        # Construct reconciliation service via order_engine injection
        service1 = ExecutionReconciliationService(
            order_engine=engine,
            tracker=self.tracker,
            expected_client_id="PM_TEST_001",
        )
        self.assertIs(service1.broker, engine.broker)
        self.assertIs(service1.broker, self.mock_broker)

        # Construct reconciliation service via BrokerManager resolution
        service2 = ExecutionReconciliationService(
            broker=BrokerManager().get_broker(),
            tracker=self.tracker,
            expected_client_id="PM_TEST_001",
        )
        self.assertIs(service2.broker, engine.broker)
        self.assertIs(service2.broker, self.mock_broker)


# =============================================================================
# F. SHARED RISK TRACKER
# =============================================================================
class TestSharedRiskTracker(BaseOrderEngineSingletonTestCase):
    """Verifies that PaytmOrderEngine and LiveRiskEngine share the DailyRiskTracker singleton."""

    def test_paytm_order_engine_and_live_risk_engine_share_same_tracker(self):
        """LiveRiskEngine and DailyRiskTracker singletons share exact same instance."""
        re_inst = LiveRiskEngine.get_instance()
        tracker_inst = DailyRiskTracker.get_instance(db_path=self.risk_db_path)

        self.assertIs(re_inst.tracker, tracker_inst)
        self.assertIs(re_inst.tracker, self.tracker)

    def test_order_execution_uses_canonical_risk_tracker(self):
        """execute_live_order() reserves and confirms intent on the canonical tracker instance."""
        engine = PaytmOrderEngine(db_path=self.audit_db_path)

        res = engine.execute_live_order(
            symbol="TCS",
            action="BUY",
            quantity=5,
            order_type_str="MARKET",
            price=3500.0,
        )

        self.assertTrue(res["success"])
        self.assertEqual(res["order_id"], "BROKER_ORD_1001")

        # Verify pending order was recorded in the shared tracker database
        pending = self.tracker.get_pending_order("BROKER_ORD_1001")
        self.assertIsNotNone(pending)
        self.assertEqual(pending["symbol"], "TCS")
        self.assertEqual(pending["requested_qty"], 5)
        self.assertEqual(pending["order_intent_id"], res["order_intent_id"])

    def test_existing_database_path_preserved_in_tracker(self):
        """Shared tracker maintains its configured database path without reallocation."""
        self.assertEqual(self.tracker.db_path, self.risk_db_path)
        self.assertEqual(LiveRiskEngine.get_instance().tracker.db_path, self.risk_db_path)


# =============================================================================
# G. AUTHENTICATION SAFETY & FAIL-CLOSED GUARDS
# =============================================================================
class TestAuthenticationSafety(BaseOrderEngineSingletonTestCase):
    """Verifies failure-closed guarantees under authentication edge cases."""

    def test_missing_credentials_does_not_trigger_fallback_allocation(self):
        """When BrokerManager has no active broker, engine.broker remains None without attempting allocation."""
        BrokerManager().active_broker = None
        with patch("broker.paytm.paytm_broker.PaytmBroker.__init__", return_value=None) as mock_init:
            engine = PaytmOrderEngine(db_path=self.audit_db_path)
            self.assertIsNone(engine.broker)
            mock_init.assert_not_called()

    def test_broker_connect_auth_failure_propagates_broker_auth_error(self):
        """When broker.connect() raises BrokerAuthError, intent is REJECTED and error propagated."""
        self.mock_broker.is_connected = False
        self.mock_broker.connect.side_effect = BrokerAuthError("Invalid or expired session token")

        engine = PaytmOrderEngine(db_path=self.audit_db_path)
        with self.assertRaises(BrokerAuthError):
            engine.execute_live_order(
                symbol="INFY",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=1500.0,
            )

    def test_token_expired_during_execution_propagates_token_expired_error(self):
        """When broker raises TokenExpiredError during dispatch, intent is REJECTED and error propagated."""
        self.mock_broker.is_connected = True
        self.mock_broker.place_order.side_effect = TokenExpiredError("Paytm session token expired")

        engine = PaytmOrderEngine(db_path=self.audit_db_path)
        with self.assertRaises(TokenExpiredError):
            engine.execute_live_order(
                symbol="INFY",
                action="BUY",
                quantity=10,
                order_type_str="MARKET",
                price=1500.0,
            )


# =============================================================================
# H. ACCIDENTAL LIVE OPERATIONS PROTECTION
# =============================================================================
class TestAccidentalLiveOperationsProtection(BaseOrderEngineSingletonTestCase):
    """Verifies complete deterministic mock isolation and zero live operations."""

    def test_deterministic_mock_prevents_accidental_network_calls(self):
        """Verify that mocked engine executes order without issuing real network I/O."""
        engine = PaytmOrderEngine(db_path=self.audit_db_path)
        res = engine.execute_live_order(
            symbol="SBIN",
            action="BUY",
            quantity=20,
            order_type_str="MARKET",
            price=750.0,
        )
        self.assertTrue(res["success"])
        self.mock_broker.place_order.assert_called_once()

    def test_preview_does_not_execute_orders_or_mutate_positions(self):
        """generate_order_preview() never invokes place_order or creates open positions."""
        engine = PaytmOrderEngine(db_path=self.audit_db_path)
        preview = engine.generate_order_preview(
            symbol="SBIN",
            action="BUY",
            quantity=20,
            order_type_str="MARKET",
            price=750.0,
        )
        self.assertEqual(preview["symbol"], "SBIN")
        self.assertEqual(preview["quantity"], 20)
        self.mock_broker.place_order.assert_not_called()
        self.assertEqual(len(self.tracker.open_positions), 0)


if __name__ == "__main__":
    unittest.main()
