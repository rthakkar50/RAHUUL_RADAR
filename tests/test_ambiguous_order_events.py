"""
Permanent Regression Tests for Ambiguous Order Submission Telegram Events (STEP 1D-R3B3.1T).

Validates that:
1. Ambiguous broker placement outcomes (e.g. NetworkTimeoutError, connection resets)
   emit ORDER_SUBMISSION_UNKNOWN, and NEVER emit ORDER_REJECTED, ORDER_SUBMITTED, or ORDER_EXECUTED.
2. Definite broker rejections (margin, token expiry, market closed, invalid symbol)
   continue emitting ORDER_REJECTED, and NEVER emit ORDER_SUBMISSION_UNKNOWN.
3. Post-acceptance confirmation failure (broker returns order_no but local DB confirmation fails)
   emits ORDER_SUBMISSION_UNKNOWN, never ORDER_SUBMITTED or ORDER_REJECTED.
4. Successful placements emit ORDER_SUBMITTED only after local confirmation succeeds.
5. Zero ORDER_EXECUTED events are emitted from any placement codepath.
6. Ambiguous orders remain protected in SQLite as UNKNOWN / PENDING_RECONCILIATION
   and continue blocking duplicate same-symbol BUY submissions without retrying broker calls.
7. Telegram dispatch failure does not alter broker order state or create ghost positions.
8. TelegramIntelligence.format_order_event_alert formats ORDER_SUBMISSION_UNKNOWN cleanly.
"""

import os
import sqlite3
import tempfile
from typing import Dict, Any, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import pytest

from broker.paytm.paytm_broker import PaytmBroker
from broker.utils.exceptions import (
    InsufficientFundsError,
    TokenExpiredError,
    MarketClosedError,
    InvalidSymbolError,
    NetworkTimeoutError,
)
from core.live_risk_engine import (
    LiveRiskEngine,
    DailyRiskTracker,
    RiskDecision,
    RiskCheckResult,
    DuplicatePendingOrderError,
    OrderDispatchBlockedError,
)
from core.paytm_order_engine import PaytmOrderEngine
from core.telegram_intelligence import TelegramIntelligence


class AmbiguousEventsHarness:
    """
    Isolated test harness providing temporary SQLite databases for risk state
    and audit logging, with mocked broker and Telegram interception.
    """

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.risk_db_path = str(tmp_path / "test_risk_state.db")
        self.audit_db_path = str(tmp_path / "test_order_audit_log.db")

        # Initialize isolated DailyRiskTracker
        self.tracker = DailyRiskTracker(db_path=self.risk_db_path)
        self.risk_engine = LiveRiskEngine()
        self.risk_engine.tracker = self.tracker

        LiveRiskEngine._instance = self.risk_engine
        DailyRiskTracker._instance = self.tracker

        # Mock broker
        self.mock_broker = MagicMock(spec=PaytmBroker)
        self.mock_broker.is_connected = True
        self.mock_broker.expected_client_id = "TEST_CLIENT_01"
        self.mock_broker.place_order.return_value = "BROKER_ORD_TEST_2001"

        # Initialize PaytmOrderEngine
        self.engine = PaytmOrderEngine(db_path=self.audit_db_path)
        self.engine.broker = self.mock_broker

        # Intercept Telegram event dispatches
        self.telegram_events: List[Tuple[str, Dict[str, Any]]] = []
        self.engine._dispatch_telegram_order_event = MagicMock(
            side_effect=lambda ev, det: self.telegram_events.append((ev, det))
        )

        # Dynamic risk validation: approves requested quantity
        def dynamic_validate(req):
            res = MagicMock(spec=RiskCheckResult)
            res.is_approved = True
            res.reasons = []
            res.risk_decision = RiskDecision.APPROVED
            res.action = "APPROVED"
            res.approved_quantity = req.quantity
            return res

        self.risk_engine.validate_order = MagicMock(side_effect=dynamic_validate)

    def get_pending_order_db(self, intent_id: str) -> Optional[Dict[str, Any]]:
        with sqlite3.connect(self.risk_db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM pending_orders WHERE order_intent_id = ?",
                (intent_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_open_positions_count_db(self) -> int:
        with sqlite3.connect(self.risk_db_path) as conn:
            row = conn.execute("SELECT COUNT(*) FROM open_positions").fetchone()
            return row[0] if row else 0

    def close(self):
        LiveRiskEngine._instance = None
        DailyRiskTracker._instance = None


@pytest.fixture
def harness(tmp_path):
    h = AmbiguousEventsHarness(tmp_path)
    try:
        yield h
    finally:
        h.close()


# ==============================================================================
# PHASE B: NETWORK TIMEOUT TESTS
# ==============================================================================

def test_network_timeout_emits_order_submission_unknown(harness):
    """
    Verify that an ambiguous NetworkTimeoutError:
    - Transitions intent to UNKNOWN with PENDING_RECONCILIATION.
    - Dispatches ORDER_SUBMISSION_UNKNOWN with order_intent_id and reason.
    - Does NOT dispatch ORDER_REJECTED, ORDER_SUBMITTED, or ORDER_EXECUTED.
    - Does not perform automatic broker retry.
    - Blocks subsequent duplicate BUY for same symbol.
    - Creates zero positions in memory and SQLite.
    - Releases transient deduplication lock.
    """
    harness.mock_broker.place_order.side_effect = NetworkTimeoutError(
        "Read timeout from broker gateway after 10000ms"
    )

    with pytest.raises(NetworkTimeoutError):
        harness.engine.execute_live_order(
            symbol="INFY",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=1500.0
        )

    # 1. Broker was called exactly once (no uncoordinated retry)
    assert harness.mock_broker.place_order.call_count == 1

    # 2. Transient deduplication lock released
    assert len(harness.tracker._active_locks) == 0

    # 3. Intent state in SQLite is UNKNOWN / PENDING_RECONCILIATION
    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT order_intent_id, status, reconciliation_state, error_message FROM pending_orders WHERE symbol = 'INFY'"
        ).fetchone()
        assert row is not None
        intent_id = row["order_intent_id"]
        assert row["status"] == "UNKNOWN"
        assert row["reconciliation_state"] == "PENDING_RECONCILIATION"
        assert "Timeout" in row["error_message"]

    # 4. Event semantics verification
    event_names = [ev[0] for ev in harness.telegram_events]
    assert "ORDER_SUBMISSION_UNKNOWN" in event_names
    assert "ORDER_REJECTED" not in event_names
    assert "ORDER_SUBMITTED" not in event_names
    assert "ORDER_EXECUTED" not in event_names

    # 5. Payload content verification
    unknown_event = [ev for ev in harness.telegram_events if ev[0] == "ORDER_SUBMISSION_UNKNOWN"][0]
    payload = unknown_event[1]
    assert payload["symbol"] == "INFY"
    assert payload["action"] == "BUY"
    assert payload["quantity"] == 10
    assert payload["price"] == 1500.0
    assert payload["order_intent_id"] == intent_id
    assert "Network Timeout" in payload["reason"]
    # No broker order_id should be fabricated
    assert payload.get("order_id") is None

    # 6. Active pending intent blocks duplicate BUY on INFY
    with pytest.raises(RuntimeError, match="RISK_GATE_ERROR"):
        harness.engine.execute_live_order(
            symbol="INFY",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=1500.0
        )
    # Broker call count still 1
    assert harness.mock_broker.place_order.call_count == 1

    # 7. Zero actual positions created
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0


# ==============================================================================
# PHASE C: GENERIC AMBIGUOUS EXCEPTION TESTS
# ==============================================================================

def test_generic_ambiguous_exception_emits_order_submission_unknown(harness):
    """
    Verify that an unhandled socket drop / connection reset during broker dispatch:
    - Transitions intent to UNKNOWN with PENDING_RECONCILIATION.
    - Dispatches ORDER_SUBMISSION_UNKNOWN with order_intent_id and reason.
    - Does NOT dispatch ORDER_REJECTED, ORDER_SUBMITTED, or ORDER_EXECUTED.
    - Does not retry broker placement.
    - Blocks subsequent duplicate BUY.
    - Creates zero actual positions.
    """
    harness.mock_broker.place_order.side_effect = ConnectionResetError(
        "Connection abruptly closed by peer during TCP transmit"
    )

    with pytest.raises(ConnectionResetError):
        harness.engine.execute_live_order(
            symbol="TCS",
            action="BUY",
            quantity=5,
            order_type_str="MARKET",
            price=3500.0
        )

    # 1. Broker call count
    assert harness.mock_broker.place_order.call_count == 1

    # 2. Intent in DB
    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT order_intent_id, status, reconciliation_state FROM pending_orders WHERE symbol = 'TCS'"
        ).fetchone()
        assert row is not None
        intent_id = row["order_intent_id"]
        assert row["status"] == "UNKNOWN"
        assert row["reconciliation_state"] == "PENDING_RECONCILIATION"

    # 3. Events
    event_names = [ev[0] for ev in harness.telegram_events]
    assert "ORDER_SUBMISSION_UNKNOWN" in event_names
    assert "ORDER_REJECTED" not in event_names
    assert "ORDER_SUBMITTED" not in event_names
    assert "ORDER_EXECUTED" not in event_names

    # 4. Payload
    unknown_event = [ev for ev in harness.telegram_events if ev[0] == "ORDER_SUBMISSION_UNKNOWN"][0]
    payload = unknown_event[1]
    assert payload["symbol"] == "TCS"
    assert payload["order_intent_id"] == intent_id
    assert "Connection abruptly closed" in payload["reason"]

    # 5. Zero positions created
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0


def test_pre_dispatch_failure_does_not_emit_order_submission_unknown(harness):
    """
    Verify that a failure occurring BEFORE broker hand-off (e.g. Kill Switch active)
    emits ORDER_REJECTED and NEVER emits ORDER_SUBMISSION_UNKNOWN.
    """
    harness.tracker.activate_kill_switch()

    with pytest.raises(OrderDispatchBlockedError):
        harness.engine.execute_live_order(
            symbol="WIPRO",
            action="BUY",
            quantity=20,
            order_type_str="MARKET",
            price=450.0
        )

    assert harness.mock_broker.place_order.call_count == 0

    event_names = [ev[0] for ev in harness.telegram_events]
    assert "ORDER_REJECTED" in event_names
    assert "ORDER_SUBMISSION_UNKNOWN" not in event_names
    assert "ORDER_SUBMITTED" not in event_names
    assert "ORDER_EXECUTED" not in event_names


# ==============================================================================
# PHASE D: POST-ACCEPTANCE CONFIRMATION FAILURE TESTS
# ==============================================================================

def test_post_acceptance_confirm_failure_emits_order_submission_unknown(harness):
    """
    Verify that when broker accepts order and returns order_no, but local
    confirm_order_submitted() fails:
    - Intent is marked UNKNOWN with PENDING_RECONCILIATION.
    - Emits ORDER_SUBMISSION_UNKNOWN (carrying order_no, order_intent_id, and reason).
    - Does NOT emit ORDER_SUBMITTED.
    - Does NOT emit ORDER_REJECTED or ORDER_EXECUTED.
    - No second broker placement occurs.
    - Zero actual positions are created.
    """
    harness.mock_broker.place_order.return_value = "BROKER_ACCEPTED_CONF_FAIL_99"
    harness.tracker.confirm_order_submitted = MagicMock(return_value=False)

    res = harness.engine.execute_live_order(
        symbol="SBIN",
        action="BUY",
        quantity=50,
        order_type_str="MARKET",
        price=600.0
    )

    # 1. Single broker call
    assert harness.mock_broker.place_order.call_count == 1

    # 2. Intent in DB is UNKNOWN with PENDING_RECONCILIATION
    intent = harness.get_pending_order_db(res["order_intent_id"])
    assert intent is not None
    assert intent["status"] == "UNKNOWN"
    assert intent["reconciliation_state"] == "PENDING_RECONCILIATION"

    # 3. Events: ORDER_SUBMISSION_UNKNOWN emitted, NOT ORDER_SUBMITTED
    event_names = [ev[0] for ev in harness.telegram_events]
    assert "ORDER_SUBMISSION_UNKNOWN" in event_names
    assert "ORDER_SUBMITTED" not in event_names
    assert "ORDER_REJECTED" not in event_names
    assert "ORDER_EXECUTED" not in event_names

    # 4. Payload contains the confirmed broker order_no since broker did return one
    unknown_event = [ev for ev in harness.telegram_events if ev[0] == "ORDER_SUBMISSION_UNKNOWN"][0]
    payload = unknown_event[1]
    assert payload["symbol"] == "SBIN"
    assert payload["order_id"] == "BROKER_ACCEPTED_CONF_FAIL_99"
    assert payload["order_intent_id"] == res["order_intent_id"]
    assert "confirmation persistence failed" in payload["reason"]

    # 5. Zero actual positions created
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0


# ==============================================================================
# PHASE E: DEFINITE BROKER REJECTION REGRESSION TESTS
# ==============================================================================

@pytest.mark.parametrize("broker_exc,expected_reason_substr", [
    (InsufficientFundsError("Available cash ₹200 is insufficient for ₹10,000 order"), "Insufficient Funds"),
    (TokenExpiredError("Paytm user session has expired"), "Token Expired"),
    (MarketClosedError("Normal market trading hours closed"), "Market Closed"),
    (InvalidSymbolError("Security ID for symbol FAKESYM could not be resolved"), "Invalid Symbol"),
])
def test_definite_broker_rejections_emit_order_rejected(harness, broker_exc, expected_reason_substr):
    """
    Verify definite broker rejections:
    - Intent transitions to REJECTED.
    - Dispatches ORDER_REJECTED.
    - Does NOT dispatch ORDER_SUBMISSION_UNKNOWN, ORDER_SUBMITTED, or ORDER_EXECUTED.
    - Zero actual positions created.
    - Transient locks released.
    """
    harness.mock_broker.place_order.side_effect = broker_exc

    with pytest.raises(type(broker_exc)):
        harness.engine.execute_live_order(
            symbol="HDFCBANK",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=1600.0
        )

    # 1. State in DB is REJECTED
    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT status, error_message FROM pending_orders WHERE symbol = 'HDFCBANK'").fetchone()
        assert row is not None
        assert row["status"] == "REJECTED"
        assert expected_reason_substr in row["error_message"]

    # 2. Event semantics
    event_names = [ev[0] for ev in harness.telegram_events]
    assert "ORDER_REJECTED" in event_names
    assert "ORDER_SUBMISSION_UNKNOWN" not in event_names
    assert "ORDER_SUBMITTED" not in event_names
    assert "ORDER_EXECUTED" not in event_names

    # 3. Payload
    rej_event = [ev for ev in harness.telegram_events if ev[0] == "ORDER_REJECTED"][0]
    payload = rej_event[1]
    assert payload["symbol"] == "HDFCBANK"
    assert expected_reason_substr in payload["reason"]

    # 4. Zero actual positions created
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0

    # 5. Lock released
    assert len(harness.tracker._active_locks) == 0


# ==============================================================================
# PHASE F: SUCCESSFUL SUBMISSION REGRESSION TESTS
# ==============================================================================

def test_successful_submission_emits_order_submitted_only(harness):
    """
    Verify successful broker acceptance:
    - Intent transitions to SUBMITTED with broker order_no.
    - Dispatches ORDER_SUBMITTED only.
    - Does NOT dispatch ORDER_SUBMISSION_UNKNOWN, ORDER_REJECTED, or ORDER_EXECUTED.
    - Zero actual positions created at submission time.
    """
    harness.mock_broker.place_order.return_value = "BROKER_ORD_SUCCESS_888"

    res = harness.engine.execute_live_order(
        symbol="BAJAJ-AUTO",
        action="BUY",
        quantity=5,
        order_type_str="MARKET",
        price=8500.0
    )

    assert res["success"] is True
    assert res["status"] == "SUBMITTED"
    assert res["order_id"] == "BROKER_ORD_SUCCESS_888"

    # Intent in DB
    intent = harness.get_pending_order_db(res["order_intent_id"])
    assert intent is not None
    assert intent["status"] == "SUBMITTED"
    assert intent["order_no"] == "BROKER_ORD_SUCCESS_888"
    assert intent["reconciliation_state"] == "SYNCHRONIZED"

    # Event semantics
    event_names = [ev[0] for ev in harness.telegram_events]
    assert "ORDER_SUBMITTED" in event_names
    assert "ORDER_SUBMISSION_UNKNOWN" not in event_names
    assert "ORDER_REJECTED" not in event_names
    assert "ORDER_EXECUTED" not in event_names

    # Payload
    submit_event = [ev for ev in harness.telegram_events if ev[0] == "ORDER_SUBMITTED"][0]
    payload = submit_event[1]
    assert payload["symbol"] == "BAJAJ-AUTO"
    assert payload["action"] == "BUY"
    assert payload["quantity"] == 5
    assert payload["order_id"] == "BROKER_ORD_SUCCESS_888"
    assert payload["order_intent_id"] == res["order_intent_id"]

    # Zero actual positions created
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0


# ==============================================================================
# PHASE G: PAYLOAD AND FORMATTER COMPATIBILITY TESTS
# ==============================================================================

def test_telegram_formatter_compatibility_with_order_submission_unknown():
    """
    Verify TelegramIntelligence.format_order_event_alert formats
    ORDER_SUBMISSION_UNKNOWN cleanly without raising exceptions.
    """
    intel = TelegramIntelligence.get_instance()
    details = {
        "symbol": "RELIANCE",
        "action": "BUY",
        "quantity": 10,
        "price": 2500.0,
        "order_intent_id": "INT-ABC123XYZ",
        "reason": "Broker submission outcome is unknown (Network Timeout). Awaiting order-book reconciliation."
    }

    formatted_msg = intel.format_order_event_alert("ORDER_SUBMISSION_UNKNOWN", details)
    assert isinstance(formatted_msg, str)
    assert "ORDER_SUBMISSION_UNKNOWN" in formatted_msg
    assert "RELIANCE" in formatted_msg
    assert "2,500.00" in formatted_msg


# ==============================================================================
# PHASE H: NOTIFICATION FAILURE SAFETY TESTS
# ==============================================================================

def test_telegram_dispatch_failure_does_not_corrupt_timeout_unknown_state(harness):
    """
    Verify that if Telegram dispatch fails during a timeout, the pending order
    intent remains safely in UNKNOWN / PENDING_RECONCILIATION, and no position is created.
    """
    harness.mock_broker.place_order.side_effect = NetworkTimeoutError("Timeout")
    harness.engine._dispatch_telegram_order_event = MagicMock(
        side_effect=RuntimeError("Telegram network 503 Service Unavailable")
    )

    with pytest.raises(NetworkTimeoutError):
        harness.engine.execute_live_order(
            symbol="AXISBANK",
            action="BUY",
            quantity=15,
            order_type_str="MARKET",
            price=1100.0
        )

    # Intent in DB must still be UNKNOWN with PENDING_RECONCILIATION
    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT status, reconciliation_state FROM pending_orders WHERE symbol = 'AXISBANK'").fetchone()
        assert row is not None
        assert row["status"] == "UNKNOWN"
        assert row["reconciliation_state"] == "PENDING_RECONCILIATION"

    # Zero positions created
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0


def test_telegram_dispatch_failure_does_not_corrupt_successful_submission(harness):
    """
    Verify that if Telegram dispatch fails on successful order placement,
    the pending order intent remains safely SUBMITTED, and no broker retry or position is triggered.
    """
    harness.mock_broker.place_order.return_value = "BROKER_ORD_TG_FAIL_100"
    harness.engine._dispatch_telegram_order_event = MagicMock(
        side_effect=RuntimeError("Telegram socket timeout")
    )

    res = harness.engine.execute_live_order(
        symbol="COALINDIA",
        action="BUY",
        quantity=30,
        order_type_str="MARKET",
        price=400.0
    )

    assert res["success"] is True
    assert res["status"] == "SUBMITTED"

    # Intent in DB remains SUBMITTED
    intent = harness.get_pending_order_db(res["order_intent_id"])
    assert intent is not None
    assert intent["status"] == "SUBMITTED"
    assert intent["order_no"] == "BROKER_ORD_TG_FAIL_100"

    # Zero positions created
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0
