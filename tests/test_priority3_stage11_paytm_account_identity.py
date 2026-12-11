"""
Priority 3 Stage 11: Isolated tests for PaytmOrderEngine account identity
resolution (PAYTM:<expected_client_id>), propagation, and fail-closed rejection.
"""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from broker.paytm.paytm_broker import PaytmBroker
from broker.utils.exceptions import BrokerAuthError
from core.live_risk_engine import DailyRiskTracker, LiveRiskEngine, RiskCheckResult, RiskDecision
from core.paytm_order_engine import PaytmOrderEngine


def _make_approved_risk_engine(tracker):
    risk_engine = LiveRiskEngine.__new__(LiveRiskEngine)
    risk_engine.tracker = tracker
    risk_engine.validate_order = MagicMock(
        return_value=RiskCheckResult(decision=RiskDecision.APPROVED, approved_quantity=10, reasons=[])
    )
    risk_engine.authorize_protective_exit = MagicMock(
        return_value=RiskCheckResult(decision=RiskDecision.APPROVED, approved_quantity=10, reasons=[])
    )
    risk_engine.order_dispatch_guard = tracker.order_dispatch_guard
    risk_engine.protective_exit_dispatch_guard = tracker.protective_exit_dispatch_guard
    return risk_engine


class TestPaytmOrderEngineAccountIdentityStage11(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.audit_db = os.path.join(self._tmpdir.name, "audit.db")
        self.risk_db = os.path.join(self._tmpdir.name, "risk.db")
        self._orig_live_inst = LiveRiskEngine._instance
        self._orig_tracker_inst = DailyRiskTracker._instance

        self.tracker = DailyRiskTracker(db_path=self.risk_db)
        DailyRiskTracker._instance = self.tracker
        self.risk_engine = _make_approved_risk_engine(self.tracker)
        LiveRiskEngine._instance = self.risk_engine

    def tearDown(self):
        LiveRiskEngine._instance = self._orig_live_inst
        DailyRiskTracker._instance = self._orig_tracker_inst
        self._tmpdir.cleanup()

    def _make_broker(self, client_id="PML_A1", connected=True, live_client_id=None):
        broker = MagicMock(spec=PaytmBroker)
        broker.is_connected = connected
        broker.expected_client_id = client_id
        if live_client_id is not None:
            broker.client_id = live_client_id
        broker.place_order.return_value = "BRK_ORD_1101"
        return broker

    def test_01_02_resolves_canonical_identity_and_differentiates_accounts(self):
        b1 = self._make_broker("CLIENT_ALPHA")
        b2 = self._make_broker("CLIENT_BETA")

        e1 = PaytmOrderEngine(db_path=self.audit_db, broker=b1)
        e2 = PaytmOrderEngine(db_path=self.audit_db, broker=b2)

        self.assertEqual(e1._resolve_authenticated_account_id(), "PAYTM:CLIENT_ALPHA")
        self.assertEqual(e2._resolve_authenticated_account_id(), "PAYTM:CLIENT_BETA")
        self.assertNotEqual(
            e1._resolve_authenticated_account_id(),
            e2._resolve_authenticated_account_id(),
        )

    def test_03_04_05_rejects_unauthenticated_missing_and_invalid_identities(self):
        invalid_brokers = [
            ("unauthenticated", self._make_broker("CLIENT_A", connected=False)),
            ("missing_none", self._make_broker(None, connected=True)),
            ("empty_str", self._make_broker("   ", connected=True)),
            ("primary_literal", self._make_broker("PRIMARY", connected=True)),
            ("invalid_chars", self._make_broker("BAD:CLIENT ID", connected=True)),
            ("mismatched_live_id", self._make_broker("CLIENT_A", connected=True, live_client_id="CLIENT_B")),
        ]

        for label, bad_broker in invalid_brokers:
            with self.subTest(case=label):
                engine = PaytmOrderEngine(db_path=self.audit_db, broker=bad_broker)
                with self.assertRaises(BrokerAuthError):
                    engine.execute_live_order(
                        symbol="RELIANCE",
                        action="BUY",
                        quantity=10,
                        order_type_str="LIMIT",
                        price=2500.0,
                        stop_loss=2450.0,
                    )
                bad_broker.place_order.assert_not_called()

    def test_06_07_08_propagates_account_id_to_reserve_order_intent_and_audit(self):
        broker = self._make_broker("PML_7788")
        engine = PaytmOrderEngine(db_path=self.audit_db, broker=broker)

        with patch.object(self.tracker, "reserve_order_intent", wraps=self.tracker.reserve_order_intent) as spy_reserve, \
             patch.object(self.tracker, "lock_order", wraps=self.tracker.lock_order) as spy_lock:
            res = engine.execute_live_order(
                symbol="RELIANCE",
                action="BUY",
                quantity=10,
                order_type_str="LIMIT",
                price=2500.0,
                stop_loss=2450.0,
            )

        self.assertEqual(res["order_id"], "BRK_ORD_1101")
        spy_lock.assert_called_once_with("RELIANCE", "BUY", 10, 2500.0)
        spy_reserve.assert_called_once()
        self.assertEqual(spy_reserve.call_args.kwargs["account_id"], "PAYTM:PML_7788")
        self.assertNotEqual(spy_reserve.call_args.kwargs["account_id"], "PRIMARY")
        self.risk_engine.validate_order.assert_called_once()

    def test_10_protective_exit_propagates_account_id_without_primary(self):
        self.tracker._account_open_positions["PAYTM:PML_EXIT_99"] = {
            "RELIANCE": {
                "qty": 10,
                "entry_price": 2400.0,
                "stop_loss": 2350.0,
                "sector": "GENERAL",
                "product": "I",
            }
        }
        broker = self._make_broker("PML_EXIT_99")
        from broker.broker_manager import BrokerManager
        orig_broker = BrokerManager().active_broker
        BrokerManager().active_broker = broker
        try:
            engine = PaytmOrderEngine(db_path=self.audit_db, broker=broker)

            with patch.object(self.tracker, "reserve_order_intent", wraps=self.tracker.reserve_order_intent) as spy_reserve:
                res = engine.execute_protective_exit(
                    symbol="RELIANCE",
                    quantity=10,
                    order_type_str="MARKET",
                    price=2500.0,
                    exchange="NSE",
                    product="I",
                )

            self.assertEqual(res["order_id"], "BRK_ORD_1101")
            spy_reserve.assert_called_once()
            self.assertEqual(spy_reserve.call_args.kwargs["account_id"], "PAYTM:PML_EXIT_99")
            self.risk_engine.authorize_protective_exit.assert_called_once()
        finally:
            BrokerManager().active_broker = orig_broker


if __name__ == "__main__":
    unittest.main()
