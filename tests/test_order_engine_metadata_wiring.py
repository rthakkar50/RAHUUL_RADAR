"""
Permanent Regression Tests: PaytmOrderEngine Risk Metadata Caller Wiring
========================================================================
Step 1D-R3B3.3-P2T:
Permanently verifies that PaytmOrderEngine.execute_live_order() forwards
the exact validated order risk metadata (stop_loss and sector) into the
durable pending_orders reservation before broker dispatch.

Exercises the real execution flow against isolated temporary SQLite
databases using mocked broker and Telegram components.
Zero live broker calls. Zero real network calls.
"""

import os
import sys
import math
import sqlite3
from typing import Dict, Any, Optional, List
from unittest.mock import MagicMock

import pytest

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from broker.paytm.paytm_broker import PaytmBroker
from broker.models.order import OrderType
from broker.utils.exceptions import NetworkTimeoutError
from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    RiskCheckResult,
    RiskDecision,
    OrderRiskRequest,
)
from core.paytm_order_engine import PaytmOrderEngine


class OrderEngineWiringHarness:
    """
    Isolated test harness providing temporary SQLite databases for risk tracking
    and audit logging, with mocked broker and Telegram components.
    """

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.risk_db_path = str(tmp_path / "wiring_risk.db")
        self.audit_db_path = str(tmp_path / "wiring_audit.db")

        # Initialize isolated tracker and risk engine
        DailyRiskTracker._instance = None
        LiveRiskEngine._instance = None

        self.tracker = DailyRiskTracker(db_path=self.risk_db_path)
        self.tracker.configure_account_drawdown(
            "PAYTM:TEST_CLIENT_01", enabled=False, updated_by="TEST_FIXTURE", reason="Non-drawdown unit test fixture"
        )
        self.risk_engine = LiveRiskEngine()
        self.risk_engine.tracker = self.tracker

        LiveRiskEngine._instance = self.risk_engine
        DailyRiskTracker._instance = self.tracker

        # Mock broker
        self.mock_broker = MagicMock(spec=PaytmBroker)
        self.mock_broker.is_connected = True
        self.mock_broker.expected_client_id = "TEST_CLIENT_01"
        self.mock_broker.place_order.return_value = "BROKER_ORD_WIRE_101"

        # Initialize order engine
        from broker.broker_manager import BrokerManager
        self._orig_broker = BrokerManager().active_broker
        BrokerManager().active_broker = self.mock_broker
        self.engine = PaytmOrderEngine(db_path=self.audit_db_path)
        self.engine.broker = self.mock_broker

        # Intercept Telegram event notifications
        self.telegram_events: List[tuple] = []
        self.engine._dispatch_telegram_order_event = MagicMock(
            side_effect=lambda ev, det: self.telegram_events.append((ev, det))
        )

        # Dynamic approved risk validation
        def dynamic_validate(req):
            res = MagicMock(spec=RiskCheckResult)
            res.is_approved = True
            res.reasons = []
            res.risk_decision = RiskDecision.APPROVED
            res.action = "APPROVED"
            res.approved_quantity = req.quantity
            return res

        self.risk_engine.validate_order = MagicMock(side_effect=dynamic_validate)

    def close(self):
        DailyRiskTracker._instance = None
        LiveRiskEngine._instance = None

    def get_pending_order_db(self, intent_id: str) -> Optional[Dict[str, Any]]:
        with sqlite3.connect(self.risk_db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM pending_orders WHERE order_intent_id = ? OR order_no = ?",
                (intent_id, intent_id),
            ).fetchone()
            return dict(row) if row else None

    def get_open_positions_db(self) -> List[Dict[str, Any]]:
        with sqlite3.connect(self.risk_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM account_open_positions").fetchall()
            return [dict(r) for r in rows]

    def insert_confirmed_position(
        self,
        symbol: str,
        qty: int,
        entry_price: float,
        stop_loss: float = 0.0,
        sector: str = "GENERAL",
    ):
        acc_id = "PAYTM:TEST_CLIENT_01"
        with self.tracker._lock:
            self.tracker._account_open_positions.setdefault(acc_id, {})[symbol] = {
                "qty": qty,
                "entry": entry_price,
                "entry_price": entry_price,
                "sl": stop_loss,
                "stop_loss": stop_loss,
                "sector": sector,
                "product": "I",
            }
        with sqlite3.connect(self.risk_db_path) as conn:
            conn.execute(
                "INSERT INTO account_open_positions (account_id, symbol, trade_date, qty, entry_price, stop_loss, sector, product) "
                "VALUES (?, ?, '2026-11-21', ?, ?, ?, ?, 'I')",
                (acc_id, symbol, qty, entry_price, stop_loss, sector),
            )
            conn.commit()


@pytest.fixture
def harness(tmp_path):
    h = OrderEngineWiringHarness(tmp_path)
    yield h
    h.close()


# =============================================================================
# Phase B: Actual BUY Caller Wiring Tests
# =============================================================================

class TestBuyOrderMetadataWiring:
    """Verifies that BUY orders forward Stop Loss and Sector into pending_orders before broker dispatch."""

    def test_buy_order_forwards_stop_loss_and_sector(self, harness):
        """Verifies exact stop_loss and normalized sector are persisted in SUBMITTED state."""
        res = harness.engine.execute_live_order(
            symbol="INFY",
            action="BUY",
            quantity=10,
            order_type_str="LIMIT",
            price=1500.0,
            stop_loss=1470.50,
            sector="  banking services  ",
        )
        intent_id = res["order_intent_id"]
        assert intent_id.startswith("INT-")

        po = harness.get_pending_order_db(intent_id)
        assert po is not None
        assert po["symbol"] == "INFY"
        assert po["action"] == "BUY"
        assert po["requested_qty"] == 10
        assert po["requested_price"] == 1500.0
        assert po["stop_loss"] == 1470.50
        assert po["sector"] == "BANKING SERVICES"
        assert po["status"] == "SUBMITTED"
        assert po["order_no"] == "BROKER_ORD_WIRE_101"

    def test_buy_order_prepared_and_submitting_state_ordering(self, harness):
        """Verifies PREPARED reservation and SUBMITTING state exist prior to broker placement."""
        seen_state = {}

        def side_effect_place_order(**kwargs):
            # Inspect pending_orders during broker.place_order()
            pending = harness.tracker.get_active_pending_orders("INFY")
            if pending:
                seen_state["intent"] = pending[0]
            return "BROKER_ORD_WIRE_102"

        harness.mock_broker.place_order.side_effect = side_effect_place_order

        res = harness.engine.execute_live_order(
            symbol="INFY",
            action="BUY",
            quantity=10,
            order_type_str="LIMIT",
            price=1500.0,
            stop_loss=1470.50,
            sector="IT",
        )
        intent_id = res["order_intent_id"]

        # Broker saw intent in SUBMITTING state with metadata already persisted
        assert "intent" in seen_state
        assert seen_state["intent"]["order_intent_id"] == intent_id
        assert seen_state["intent"]["status"] == "SUBMITTING"
        assert seen_state["intent"]["stop_loss"] == 1470.50
        assert seen_state["intent"]["sector"] == "IT"

        # Post-placement confirmation transitions intent to SUBMITTED
        po = harness.get_pending_order_db(intent_id)
        assert po["status"] == "SUBMITTED"
        assert po["stop_loss"] == 1470.50
        assert po["sector"] == "IT"

    def test_buy_order_creates_zero_open_positions(self, harness):
        """Verifies order submission never creates an actual position in open_positions table."""
        harness.engine.execute_live_order(
            symbol="INFY",
            action="BUY",
            quantity=10,
            order_type_str="LIMIT",
            price=1500.0,
            stop_loss=1470.50,
            sector="IT",
        )
        positions = harness.get_open_positions_db()
        assert len(positions) == 0
        assert "INFY" not in harness.tracker.open_positions


# =============================================================================
# Phase C: SELL Caller Wiring Tests
# =============================================================================

class TestSellOrderMetadataWiring:
    """Verifies that SELL orders forward Stop Loss and Sector metadata correctly."""

    def test_sell_order_forwards_stop_loss_and_sector(self, harness):
        """Verifies SELL intent contains supplied stop_loss and sector."""
        harness.insert_confirmed_position("TCS", qty=20, entry_price=3500.0, stop_loss=3400.0, sector="IT")

        res = harness.engine.execute_live_order(
            symbol="TCS",
            action="SELL",
            quantity=10,
            order_type_str="LIMIT",
            price=3600.0,
            stop_loss=3400.0,
            sector="IT",
        )
        intent_id = res["order_intent_id"]
        po = harness.get_pending_order_db(intent_id)

        assert po is not None
        assert po["symbol"] == "TCS"
        assert po["action"] == "SELL"
        assert po["requested_qty"] == 10
        assert po["requested_price"] == 3600.0
        assert po["stop_loss"] == 3400.0
        assert po["sector"] == "IT"
        assert po["status"] == "SUBMITTED"

    def test_sell_order_preserves_confirmed_position_unmutated(self, harness):
        """Verifies SELL order submission does not reduce or mutate existing open position."""
        harness.insert_confirmed_position("TCS", qty=20, entry_price=3500.0, stop_loss=3400.0, sector="IT")

        harness.engine.execute_live_order(
            symbol="TCS",
            action="SELL",
            quantity=10,
            order_type_str="LIMIT",
            price=3600.0,
            stop_loss=3400.0,
            sector="IT",
        )

        positions = harness.get_open_positions_db()
        assert len(positions) == 1
        assert positions[0]["symbol"] == "TCS"
        assert positions[0]["qty"] == 20
        assert positions[0]["entry_price"] == 3500.0

    def test_sell_order_visibility_at_broker_boundary(self, harness):
        """Verifies broker sees active SELL intent in SUBMITTING state with correct metadata."""
        harness.insert_confirmed_position("TCS", qty=20, entry_price=3500.0, stop_loss=3400.0, sector="IT")
        seen_state = {}

        def side_effect_place_order(**kwargs):
            pending = harness.tracker.get_active_pending_orders("TCS")
            if pending:
                seen_state["intent"] = pending[0]
            return "BROKER_ORD_WIRE_SELL_101"

        harness.mock_broker.place_order.side_effect = side_effect_place_order

        res = harness.engine.execute_live_order(
            symbol="TCS",
            action="SELL",
            quantity=10,
            order_type_str="LIMIT",
            price=3600.0,
            stop_loss=3400.0,
            sector="IT",
        )

        assert "intent" in seen_state
        assert seen_state["intent"]["action"] == "SELL"
        assert seen_state["intent"]["status"] == "SUBMITTING"
        assert seen_state["intent"]["stop_loss"] == 3400.0
        assert seen_state["intent"]["sector"] == "IT"


# =============================================================================
# Phase D: NULL and Default Semantics Tests
# =============================================================================

class TestNullAndDefaultMetadataSemantics:
    """Verifies behavior for explicit None, omitted arguments, and engine defaults."""

    def test_explicit_stop_loss_none_persists_sql_null(self, harness):
        """Verifies caller-supplied stop_loss=None stores SQL NULL in pending_orders."""
        res = harness.engine.execute_live_order(
            symbol="WIPRO",
            action="BUY",
            quantity=10,
            order_type_str="LIMIT",
            price=500.0,
            stop_loss=None,
        )
        po = harness.get_pending_order_db(res["order_intent_id"])
        assert po["stop_loss"] is None
        assert po["sector"] == "GENERAL"  # Default sector is preserved

    def test_omitted_stop_loss_uses_engine_default_zero(self, harness):
        """Verifies omitting stop_loss uses engine method default 0.0, persisted as 0.0."""
        res = harness.engine.execute_live_order(
            symbol="WIPRO",
            action="BUY",
            quantity=10,
            order_type_str="LIMIT",
            price=500.0,
        )
        po = harness.get_pending_order_db(res["order_intent_id"])
        assert po["stop_loss"] == 0.0
        assert po["sector"] == "GENERAL"

    def test_omitted_sector_uses_engine_default_general(self, harness):
        """Verifies omitting sector uses engine default 'GENERAL', persisted as 'GENERAL'."""
        res = harness.engine.execute_live_order(
            symbol="ITC",
            action="BUY",
            quantity=10,
            order_type_str="LIMIT",
            price=400.0,
            stop_loss=390.0,
        )
        po = harness.get_pending_order_db(res["order_intent_id"])
        assert po["sector"] == "GENERAL"
        assert po["stop_loss"] == 390.0

    def test_tracker_level_sector_none_persists_sql_null(self, harness):
        """Verifies that at the tracker level, sector=None stores SQL NULL."""
        intent_id = harness.tracker.reserve_order_intent(
            symbol="BAJAJ",
            action="BUY",
            quantity=10,
            price=2000.0,
            stop_loss=1950.0,
            sector=None,
        )
        po = harness.get_pending_order_db(intent_id)
        assert po["sector"] is None
        assert po["stop_loss"] == 1950.0


# =============================================================================
# Phase E: Invalid Metadata Pre-Dispatch Safety Tests
# =============================================================================

class TestInvalidMetadataPreDispatchSafety:
    """Verifies that invalid metadata is rejected before broker dispatch and leaves no side-effects."""

    @pytest.mark.parametrize("bad_sl,expected_err", [
        (True, "boolean values are not permitted"),
        (False, "boolean values are not permitted"),
        (-10.0, "must be finite and non-negative"),
        (-0.001, "must be finite and non-negative"),
        (float("nan"), "must be finite and non-negative"),
        (float("inf"), "must be finite and non-negative"),
        (float("-inf"), "must be finite and non-negative"),
        ("invalid_str", "must be a numeric value"),
    ])
    def test_invalid_stop_loss_rejected_before_broker_dispatch(self, harness, bad_sl, expected_err):
        """Verifies boolean, negative, NaN, Inf, and non-numeric Stop Loss reject before broker dispatch."""
        with pytest.raises(RuntimeError, match="RISK_GATE_ERROR") as exc_info:
            harness.engine.execute_live_order(
                symbol="CIPLA",
                action="BUY",
                quantity=10,
                order_type_str="LIMIT",
                price=1200.0,
                stop_loss=bad_sl,
                sector="PHARMA",
            )
        assert expected_err in str(exc_info.value)

        # Broker must NEVER be called
        assert harness.mock_broker.place_order.call_count == 0

        # No pending order row or active reservation must remain
        assert len(harness.tracker.get_active_pending_orders("CIPLA")) == 0
        with sqlite3.connect(harness.risk_db_path) as conn:
            rows = conn.execute("SELECT * FROM pending_orders WHERE symbol = 'CIPLA'").fetchall()
            assert len(rows) == 0

        # Zero actual positions created
        assert len(harness.get_open_positions_db()) == 0

    @pytest.mark.parametrize("bad_sector,expected_err", [
        ("", "must be a non-empty string"),
        ("   ", "must be a non-empty string"),
        ("\t\n", "must be a non-empty string"),
        (123, "must be a non-empty string"),
    ])
    def test_invalid_sector_rejected_before_broker_dispatch(self, harness, bad_sector, expected_err):
        """Verifies empty, whitespace-only, and non-string sectors reject before broker dispatch."""
        with pytest.raises(RuntimeError, match="RISK_GATE_ERROR") as exc_info:
            harness.engine.execute_live_order(
                symbol="CIPLA",
                action="BUY",
                quantity=10,
                order_type_str="LIMIT",
                price=1200.0,
                stop_loss=1150.0,
                sector=bad_sector,
            )
        assert expected_err in str(exc_info.value)
        assert harness.mock_broker.place_order.call_count == 0
        assert len(harness.tracker.get_active_pending_orders("CIPLA")) == 0


# =============================================================================
# Phase F: Lifecycle Metadata Retention Tests
# =============================================================================

class TestLifecycleMetadataRetention:
    """Verifies metadata is preserved across all order submission lifecycle outcomes."""

    def test_successful_broker_acceptance_retains_metadata(self, harness):
        """Verifies SUBMITTED state retains stop_loss and sector."""
        res = harness.engine.execute_live_order(
            symbol="MARUTI",
            action="BUY",
            quantity=5,
            order_type_str="LIMIT",
            price=10000.0,
            stop_loss=9800.0,
            sector="AUTO",
        )
        po = harness.get_pending_order_db(res["order_intent_id"])
        assert po["status"] == "SUBMITTED"
        assert po["stop_loss"] == 9800.0
        assert po["sector"] == "AUTO"

    def test_network_timeout_retains_metadata_in_unknown_state(self, harness):
        """Verifies broker network timeout retains metadata and transitions to UNKNOWN."""
        harness.mock_broker.place_order.side_effect = NetworkTimeoutError("Broker gateway timeout")

        with pytest.raises(NetworkTimeoutError):
            harness.engine.execute_live_order(
                symbol="TATAMOTORS",
                action="BUY",
                quantity=10,
                order_type_str="LIMIT",
                price=900.0,
                stop_loss=870.0,
                sector="AUTO",
            )

        active = harness.tracker.get_active_pending_orders("TATAMOTORS")
        assert len(active) == 1
        po = active[0]
        assert po["status"] == "UNKNOWN"
        assert po["reconciliation_state"] == "PENDING_RECONCILIATION"
        assert po["stop_loss"] == 870.0
        assert po["sector"] == "AUTO"

        # Verify ORDER_SUBMISSION_UNKNOWN Telegram event emitted
        tg_events = [ev for ev in harness.telegram_events if ev[0] == "ORDER_SUBMISSION_UNKNOWN"]
        assert len(tg_events) == 1
        assert tg_events[0][1]["symbol"] == "TATAMOTORS"

        # Zero actual positions created
        assert len(harness.get_open_positions_db()) == 0

    def test_post_acceptance_confirm_failure_retains_metadata_in_unknown_state(self, harness):
        """Verifies confirm_order_submitted failure marks intent UNKNOWN while preserving metadata."""
        harness.tracker.confirm_order_submitted = MagicMock(return_value=False)

        res = harness.engine.execute_live_order(
            symbol="HCLTECH",
            action="BUY",
            quantity=10,
            order_type_str="LIMIT",
            price=1400.0,
            stop_loss=1350.0,
            sector="IT",
        )

        po = harness.get_pending_order_db(res["order_intent_id"])
        assert po["status"] == "UNKNOWN"
        assert po["reconciliation_state"] == "PENDING_RECONCILIATION"
        assert po["stop_loss"] == 1350.0
        assert po["sector"] == "IT"


# =============================================================================
# Phase G: Exact Value Provenance Tests
# =============================================================================

class TestExactValueProvenance:
    """Verifies that OrderRiskRequest values exactly match the persisted pending order values."""

    def test_order_risk_request_and_reservation_exact_provenance(self, harness):
        """Proves no recalculation, silent substitution, or metadata mismatch exists."""
        captured_requests = []

        def capture_and_validate(req):
            captured_requests.append(req)
            res = MagicMock(spec=RiskCheckResult)
            res.is_approved = True
            res.reasons = []
            res.risk_decision = RiskDecision.APPROVED
            res.approved_quantity = req.quantity
            return res

        harness.risk_engine.validate_order = MagicMock(side_effect=capture_and_validate)

        input_sl = 1825.75
        input_sector = "  technology services  "
        res = harness.engine.execute_live_order(
            symbol="LTTS",
            action="BUY",
            quantity=5,
            order_type_str="LIMIT",
            price=1900.0,
            stop_loss=input_sl,
            sector=input_sector,
        )

        # 1. Inspect captured OrderRiskRequest
        assert len(captured_requests) == 1
        risk_req = captured_requests[0]
        assert risk_req.stop_loss == input_sl
        assert risk_req.sector == input_sector

        # 2. Inspect persisted pending order
        po = harness.get_pending_order_db(res["order_intent_id"])
        assert po["stop_loss"] == risk_req.stop_loss
        assert po["sector"] == risk_req.sector.strip().upper()
        assert po["requested_qty"] == risk_req.quantity
        assert po["requested_price"] == 1900.0
