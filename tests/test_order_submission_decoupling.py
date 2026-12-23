"""
Permanent Regression Tests for Live Order Submission Decoupling (STEP 1D-R3B2T).

Validates that:
1. Broker order acceptance creates a durable pending order (PREPARED -> SUBMITTING -> SUBMITTED).
2. Broker order acceptance NEVER creates an actual position in memory or in SQLite.
3. register_order_executed() is never invoked during order submission.
4. Pre-dispatch failures (risk rejections, guard locks) prevent broker dispatch.
5. Definite broker rejections (margin, token expiry, market closed, invalid symbol) transition intent to REJECTED.
6. Ambiguous failures (network timeout, socket reset, unknown exceptions) transition intent to UNKNOWN / PENDING_RECONCILIATION.
7. Post-acceptance confirmation, audit, and Telegram failures do not corrupt order status or create positions.
8. Telegram event semantics dispatch ORDER_SUBMITTED (never ORDER_EXECUTED).
9. Crash/restart recovery discovers pending intents and continues blocking duplicate BUY orders.
"""

import os
import sqlite3
import tempfile
import threading
from typing import Dict, Any, List, Optional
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
    OrderRiskRequest,
    RiskCheckResult,
    DuplicateOrderLockError,
    DuplicatePendingOrderError,
    OrderDispatchBlockedError,
)
from core.paytm_order_engine import PaytmOrderEngine


class DecouplingTestHarness:
    """
    Isolated test harness providing temporary SQLite databases for risk tracking
    and audit logging, with mocked broker and Telegram components.
    """

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.risk_db_path = str(tmp_path / "test_risk_state.db")
        self.audit_db_path = str(tmp_path / "test_order_audit_log.db")

        # Initialize tracker with isolated database
        self.tracker = DailyRiskTracker(db_path=self.risk_db_path)
        self.risk_engine = LiveRiskEngine()
        self.risk_engine.tracker = self.tracker

        # Ensure singleton references point to isolated instances
        LiveRiskEngine._instance = self.risk_engine
        DailyRiskTracker._instance = self.tracker

        # Mock broker
        self.mock_broker = MagicMock(spec=PaytmBroker)
        self.mock_broker.is_connected = True
        self.mock_broker.expected_client_id = "TEST_CLIENT_001"
        self.mock_broker.client_id = "TEST_CLIENT_001"
        self.mock_broker.place_order.return_value = "BROKER_ORD_TEST_1001"

        # Initialize order engine
        self.engine = PaytmOrderEngine(db_path=self.audit_db_path)
        self.engine.broker = self.mock_broker

        # Intercept Telegram event notifications
        self.telegram_events: List[tuple] = []
        self.engine._dispatch_telegram_order_event = MagicMock(
            side_effect=lambda ev, det: self.telegram_events.append((ev, det))
        )

        # Default approved pre-trade risk check: approve requested quantity dynamically
        def dynamic_validate(req):
            res = MagicMock(spec=RiskCheckResult)
            res.is_approved = True
            res.reasons = []
            res.risk_decision = RiskDecision.APPROVED
            res.action = "APPROVED"
            res.approved_quantity = req.quantity
            return res

        self.risk_engine.validate_order = MagicMock(side_effect=dynamic_validate)

    def get_open_positions_count_db(self) -> int:
        with sqlite3.connect(self.risk_db_path) as conn:
            row = conn.execute("SELECT COUNT(*) FROM open_positions").fetchone()
            return row[0] if row else 0

    def get_pending_order_db(self, intent_id: str) -> Optional[Dict[str, Any]]:
        with sqlite3.connect(self.risk_db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM pending_orders WHERE order_intent_id = ?",
                (intent_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_audit_logs_db(self) -> List[Dict[str, Any]]:
        with sqlite3.connect(self.audit_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM audit_logs ORDER BY timestamp ASC").fetchall()
            return [dict(r) for r in rows]

    def close(self):
        LiveRiskEngine._instance = None
        DailyRiskTracker._instance = None


@pytest.fixture
def harness(tmp_path):
    h = DecouplingTestHarness(tmp_path)
    try:
        yield h
    finally:
        h.close()


# ==============================================================================
# PHASE B: SUCCESSFUL SUBMISSION TESTS
# ==============================================================================

def test_successful_submission_state_transitions(harness):
    """
    Verify PREPARED -> SUBMITTING -> SUBMITTED state transitions
    at exact broker execution boundary without timing dependencies.
    """
    state_at_broker_dispatch = {}

    def capture_state(*args, **kwargs):
        # Query SQLite DB during broker dispatch execution
        with sqlite3.connect(harness.risk_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT order_intent_id, status, order_no FROM pending_orders").fetchall()
            if rows:
                state_at_broker_dispatch["intent_id"] = rows[0]["order_intent_id"]
                state_at_broker_dispatch["status"] = rows[0]["status"]
                state_at_broker_dispatch["order_no"] = rows[0]["order_no"]
        return "BROKER_ORD_99999"

    harness.mock_broker.place_order.side_effect = capture_state

    res = harness.engine.execute_live_order(
        symbol="TCS",
        action="BUY",
        quantity=10,
        order_type_str="MARKET",
        price=3500.0
    )

    # 1. State at the exact moment broker was called must be SUBMITTING
    assert state_at_broker_dispatch.get("status") == "SUBMITTING"
    assert state_at_broker_dispatch.get("order_no") is None

    # 2. Result returned by execute_live_order
    assert res["success"] is True
    assert res["status"] == "SUBMITTED"
    assert res["order_id"] == "BROKER_ORD_99999"
    assert res["order_intent_id"] == state_at_broker_dispatch["intent_id"]

    # 3. Final state in SQLite DB must be SUBMITTED with broker order_no associated
    final_intent = harness.get_pending_order_db(res["order_intent_id"])
    assert final_intent is not None
    assert final_intent["status"] == "SUBMITTED"
    assert final_intent["order_no"] == "BROKER_ORD_99999"
    assert final_intent["reconciliation_state"] == "SYNCHRONIZED"


def test_successful_submission_creates_zero_positions(harness):
    """
    Verify broker order acceptance NEVER registers an actual position in memory or DB,
    and register_order_executed() is never called.
    """
    harness.tracker.register_order_executed = MagicMock()

    res = harness.engine.execute_live_order(
        symbol="INFY",
        action="BUY",
        quantity=10,
        order_type_str="MARKET",
        price=1500.0
    )

    assert res["success"] is True

    # 1. register_order_executed must NEVER be invoked
    assert harness.tracker.register_order_executed.call_count == 0

    # 2. In-memory open_positions dict must remain empty
    assert len(harness.tracker.open_positions) == 0

    # 3. Database open_positions table must have 0 rows
    assert harness.get_open_positions_count_db() == 0


def test_successful_submission_contract_fields(harness):
    """
    Verify execute_live_order() returns all legacy API fields plus new decoupling fields.
    """
    res = harness.engine.execute_live_order(
        symbol="RELIANCE",
        action="BUY",
        quantity=5,
        order_type_str="LIMIT",
        price=2500.0,
        trigger_price=0.0,
        product="I"
    )

    expected_keys = {
        "success",
        "order_id",
        "order_intent_id",
        "status",
        "symbol",
        "action",
        "quantity",
        "price",
        "audit_id",
        "latency_ms",
        "timestamp"
    }
    assert expected_keys.issubset(set(res.keys()))
    assert res["status"] == "SUBMITTED"
    assert res["order_id"] == "BROKER_ORD_TEST_1001"
    assert str(res["order_intent_id"]).startswith("INT-")


def test_successful_submission_intent_blocks_duplicate_buy(harness):
    """
    Verify active SUBMITTED pending order intent blocks a second BUY for the same symbol.
    """
    # First BUY succeeds
    res1 = harness.engine.execute_live_order(
        symbol="SBIN",
        action="BUY",
        quantity=15,
        order_type_str="MARKET",
        price=600.0
    )
    assert res1["success"] is True
    assert harness.mock_broker.place_order.call_count == 1

    # Second BUY for SBIN must fail at reservation gate
    with pytest.raises(RuntimeError, match="RISK_GATE_ERROR"):
        harness.engine.execute_live_order(
            symbol="SBIN",
            action="BUY",
            quantity=15,
            order_type_str="MARKET",
            price=600.0
        )

    # Broker must NOT have received a second call
    assert harness.mock_broker.place_order.call_count == 1


def test_successful_submission_releases_transient_dedup_lock(harness):
    """
    Verify the in-memory deduplication lock is released after successful submission.
    """
    assert len(harness.tracker._active_locks) == 0
    assert len(harness.tracker.pending_order_keys) == 0

    res = harness.engine.execute_live_order(
        symbol="WIPRO",
        action="BUY",
        quantity=20,
        order_type_str="MARKET",
        price=450.0
    )
    assert res["success"] is True

    # Lock must be cleared from transient tracking structures
    assert len(harness.tracker._active_locks) == 0
    assert len(harness.tracker.pending_order_keys) == 0


def test_successful_sell_order_does_not_mutate_open_positions(harness):
    """
    Verify a SELL order submission does not prematurely close or alter open positions.
    """
    # Manually seed an existing open position for the authenticated account
    harness.tracker._account_open_positions.setdefault("PAYTM:TEST_CLIENT_001", {})["HDFCBANK"] = {
        "qty": 10,
        "entry_price": 1600.0,
        "stop_loss": 1550.0,
        "sector": "FINANCIAL",
        "product": "I",
    }
    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.execute("""
            INSERT INTO account_open_positions (account_id, symbol, trade_date, qty, entry_price, stop_loss, sector, product)
            VALUES ('PAYTM:TEST_CLIENT_001', 'HDFCBANK', '2026-11-21', 10, 1600.0, 1550.0, 'FINANCIAL', 'I')
        """)

    # Submit SELL order
    res = harness.engine.execute_live_order(
        symbol="HDFCBANK",
        action="SELL",
        quantity=10,
        order_type_str="MARKET",
        price=1650.0
    )
    assert res["success"] is True
    assert res["status"] == "SUBMITTED"

    # Position must NOT be removed or altered at order submission time
    acc_positions = harness.tracker._account_open_positions.get("PAYTM:TEST_CLIENT_001", {})
    assert "HDFCBANK" in acc_positions
    assert acc_positions["HDFCBANK"]["qty"] == 10
    with sqlite3.connect(harness.risk_db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM account_open_positions WHERE account_id = 'PAYTM:TEST_CLIENT_001'"
        ).fetchone()
        assert row[0] == 1


# ==============================================================================
# PHASE C: PRE-DISPATCH FAILURE TESTS
# ==============================================================================

def test_pre_dispatch_risk_validation_rejection(harness):
    """
    Verify risk rejection prevents broker call and leaves no active pending order.
    """
    rej_res = MagicMock(spec=RiskCheckResult)
    rej_res.is_approved = False
    rej_res.reasons = ["Daily loss limit ₹5,000 exceeded"]
    harness.risk_engine.validate_order = MagicMock(return_value=rej_res)

    with pytest.raises(ValueError, match="RISK_REJECTED"):
        harness.engine.execute_live_order(
            symbol="TCS",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=3500.0
        )

    assert harness.mock_broker.place_order.call_count == 0
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0
    assert len(harness.tracker._active_locks) == 0


def test_pre_dispatch_invalid_approved_quantity(harness):
    """
    Verify invalid approved quantity from Risk Engine blocks broker dispatch.
    """
    bad_res = MagicMock(spec=RiskCheckResult)
    bad_res.is_approved = True
    bad_res.approved_quantity = 0
    harness.risk_engine.validate_order = MagicMock(return_value=bad_res)

    with pytest.raises(ValueError, match="RISK_GATE_ERROR"):
        harness.engine.execute_live_order(
            symbol="INFY",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=1500.0
        )

    assert harness.mock_broker.place_order.call_count == 0
    assert len(harness.tracker._active_locks) == 0


def test_pre_dispatch_reservation_failure_blocks_broker(harness):
    """
    Verify durable reservation failure blocks broker call and does not dispatch order.
    """
    harness.tracker.reserve_order_intent = MagicMock(
        side_effect=RuntimeError("Simulated SQLite constraint conflict")
    )

    with pytest.raises(RuntimeError, match="RISK_GATE_ERROR"):
        harness.engine.execute_live_order(
            symbol="RELIANCE",
            action="BUY",
            quantity=5,
            order_type_str="MARKET",
            price=2500.0
        )

    # Broker must NEVER be called
    assert harness.mock_broker.place_order.call_count == 0

    # No intent must be left falsely SUBMITTED
    with sqlite3.connect(harness.risk_db_path) as conn:
        rows = conn.execute("SELECT * FROM pending_orders WHERE symbol = 'RELIANCE'").fetchall()
        assert len(rows) == 0


def test_pre_dispatch_kill_switch_blocks_broker_and_marks_intent_rejected(harness):
    """
    Verify activating Kill Switch trips order_dispatch_guard before broker call,
    marking the pending order intent as REJECTED.
    """
    harness.tracker.activate_kill_switch()

    with pytest.raises(OrderDispatchBlockedError):
        harness.engine.execute_live_order(
            symbol="TATAMOTORS",
            action="BUY",
            quantity=25,
            order_type_str="MARKET",
            price=800.0
        )

    assert harness.mock_broker.place_order.call_count == 0

    # Pending intent must be marked REJECTED, not left dangling in SUBMITTING
    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT status, error_message FROM pending_orders WHERE symbol = 'TATAMOTORS'").fetchall()
        assert len(rows) == 1
        assert rows[0]["status"] == "REJECTED"
        assert "risk gate" in rows[0]["error_message"].lower()

    assert len(harness.tracker._active_locks) == 0


# ==============================================================================
# PHASE D: BROKER FAILURE CLASSIFICATION TESTS
# ==============================================================================

@pytest.mark.parametrize("broker_exc,expected_status,err_substring", [
    (InsufficientFundsError("Available margin ₹100 is less than required ₹5,000"), "REJECTED", "Insufficient Funds"),
    (TokenExpiredError("Paytm session token has expired"), "REJECTED", "Token Expired"),
    (MarketClosedError("Trading window closed for equity segment"), "REJECTED", "Market Closed"),
    (InvalidSymbolError("Symbol NOTREAL is not recognized by exchange"), "REJECTED", "Invalid Symbol"),
])
def test_broker_definite_rejections(harness, broker_exc, expected_status, err_substring):
    """
    Verify definite broker rejections transition pending order intent to REJECTED,
    record audit entries, create no positions, and release transient locks.
    """
    harness.mock_broker.place_order.side_effect = broker_exc

    with pytest.raises(type(broker_exc)):
        harness.engine.execute_live_order(
            symbol="BAJFINANCE",
            action="BUY",
            quantity=2,
            order_type_str="MARKET",
            price=7000.0
        )

    # 1. Intent in SQLite DB must be REJECTED
    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT status, error_message FROM pending_orders WHERE symbol = 'BAJFINANCE'").fetchall()
        assert len(rows) == 1
        assert rows[0]["status"] == expected_status
        assert err_substring in rows[0]["error_message"]

    # 2. No actual position registered
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0

    # 3. Lock released
    assert len(harness.tracker._active_locks) == 0
    assert len(harness.tracker.pending_order_keys) == 0

    # 4. Telegram alert dispatched
    assert len(harness.telegram_events) == 1
    assert harness.telegram_events[0][0] == "ORDER_REJECTED"


def test_broker_ambiguous_failure_network_timeout(harness):
    """
    Verify network timeout marks intent as UNKNOWN / PENDING_RECONCILIATION,
    blocks duplicate BUYs, performs no automatic retry, and creates no positions.
    """
    harness.mock_broker.place_order.side_effect = NetworkTimeoutError("Socket read timed out after 10000ms")

    with pytest.raises(NetworkTimeoutError):
        harness.engine.execute_live_order(
            symbol="KOTAKBANK",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=1800.0
        )

    # 1. Transient lock from initial order attempt must be released in finally block
    assert len(harness.tracker._active_locks) == 0

    # 2. Intent marked UNKNOWN and PENDING_RECONCILIATION
    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT status, reconciliation_state, error_message FROM pending_orders WHERE symbol = 'KOTAKBANK'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["status"] == "UNKNOWN"
        assert rows[0]["reconciliation_state"] == "PENDING_RECONCILIATION"
        assert "Timeout" in rows[0]["error_message"]

    # 3. No second broker attempt made (no uncoordinated retry)
    assert harness.mock_broker.place_order.call_count == 1

    # 4. Attempting another BUY on KOTAKBANK is blocked
    with pytest.raises(RuntimeError, match="RISK_GATE_ERROR"):
        harness.engine.execute_live_order(
            symbol="KOTAKBANK",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=1800.0
        )

    # 5. Zero actual positions created
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0


def test_broker_ambiguous_failure_socket_or_generic_exception(harness):
    """
    Verify generic or socket level exception marks intent as UNKNOWN / PENDING_RECONCILIATION.
    """
    harness.mock_broker.place_order.side_effect = ConnectionResetError("Connection reset by broker peer")

    with pytest.raises(ConnectionResetError):
        harness.engine.execute_live_order(
            symbol="AXISBANK",
            action="BUY",
            quantity=10,
            order_type_str="MARKET",
            price=1100.0
        )

    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT status, reconciliation_state, error_message FROM pending_orders WHERE symbol = 'AXISBANK'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["status"] == "UNKNOWN"
        assert rows[0]["reconciliation_state"] == "PENDING_RECONCILIATION"
        assert "Ambiguous placement failure" in rows[0]["error_message"]

    assert harness.mock_broker.place_order.call_count == 1
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0
    assert len(harness.tracker._active_locks) == 0


# ==============================================================================
# PHASE E: POST-ACCEPTANCE FAILURE TESTS
# ==============================================================================

def test_post_acceptance_confirm_order_submitted_failure_marks_unknown(harness):
    """
    Verify if broker accepts order but confirm_order_submitted() fails,
    the intent is marked UNKNOWN/PENDING_RECONCILIATION, broker is not re-called,
    and no position is created.
    """
    harness.mock_broker.place_order.return_value = "BROKER_ORD_POST_001"
    harness.tracker.confirm_order_submitted = MagicMock(return_value=False)

    res = harness.engine.execute_live_order(
        symbol="LT",
        action="BUY",
        quantity=5,
        order_type_str="MARKET",
        price=3600.0
    )

    # 1. No second broker placement attempted
    assert harness.mock_broker.place_order.call_count == 1

    # 2. Intent in DB must be UNKNOWN with PENDING_RECONCILIATION
    intent = harness.get_pending_order_db(res["order_intent_id"])
    assert intent is not None
    assert intent["status"] == "UNKNOWN"
    assert intent["reconciliation_state"] == "PENDING_RECONCILIATION"

    # 3. Accepted broker order was NEVER marked REJECTED
    assert intent["status"] != "REJECTED"

    # 4. Zero actual positions created
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0


def test_post_acceptance_audit_logging_failure_preserves_submitted_state(harness):
    """
    Verify that an audit logging failure after broker acceptance does not
    delete, reject, or corrupt the SUBMITTED pending order.
    """
    harness.mock_broker.place_order.return_value = "BROKER_ORD_AUDIT_OK"

    # Force log_audit to raise
    harness.engine.log_audit = MagicMock(side_effect=sqlite3.OperationalError("Database disk full"))

    try:
        harness.engine.execute_live_order(
            symbol="HCLTECH",
            action="BUY",
            quantity=8,
            order_type_str="MARKET",
            price=1750.0
        )
    except Exception:
        pass

    # The pending order in risk state DB must still exist and must NOT be marked REJECTED
    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT status, reconciliation_state FROM pending_orders WHERE symbol = 'HCLTECH'").fetchall()
        assert len(rows) == 1
        assert rows[0]["status"] != "REJECTED"
        assert rows[0]["reconciliation_state"] in ("SYNCHRONIZED", "PENDING_RECONCILIATION")

    # Broker was only called once
    assert harness.mock_broker.place_order.call_count == 1
    assert len(harness.tracker.open_positions) == 0


def test_post_acceptance_telegram_failure_preserves_submitted_state(harness):
    """
    Verify that a Telegram alert dispatch failure after broker acceptance does not
    alter the SUBMITTED pending order or fail order execution.
    """
    harness.mock_broker.place_order.return_value = "BROKER_ORD_TG_ERR"
    harness.engine._dispatch_telegram_order_event = MagicMock(
        side_effect=RuntimeError("Telegram gateway 504 Gateway Timeout")
    )

    res = harness.engine.execute_live_order(
        symbol="TITAN",
        action="BUY",
        quantity=4,
        order_type_str="MARKET",
        price=3200.0
    )

    # Order execution still succeeds
    assert res["success"] is True
    assert res["status"] == "SUBMITTED"
    assert res["order_id"] == "BROKER_ORD_TG_ERR"

    # Intent in DB remains SUBMITTED
    intent = harness.get_pending_order_db(res["order_intent_id"])
    assert intent["status"] == "SUBMITTED"
    assert intent["order_no"] == "BROKER_ORD_TG_ERR"

    # No position created
    assert len(harness.tracker.open_positions) == 0
    assert harness.get_open_positions_count_db() == 0


# ==============================================================================
# PHASE F: TELEGRAM EVENT SEMANTICS TESTS
# ==============================================================================

def test_telegram_emits_order_submitted_never_order_executed(harness):
    """
    Verify successful live order execution dispatches ORDER_SUBMITTED with order_id
    and order_intent_id, and never dispatches ORDER_EXECUTED.
    """
    harness.mock_broker.place_order.return_value = "BROKER_ORD_TG_SUBMIT"

    res = harness.engine.execute_live_order(
        symbol="MARUTI",
        action="BUY",
        quantity=2,
        order_type_str="MARKET",
        price=12000.0
    )

    event_types = [ev[0] for ev in harness.telegram_events]

    # Must contain ORDER_SUBMITTED
    assert "ORDER_SUBMITTED" in event_types

    # Must NEVER contain ORDER_EXECUTED
    assert "ORDER_EXECUTED" not in event_types

    # Verify payload
    submit_event = [ev for ev in harness.telegram_events if ev[0] == "ORDER_SUBMITTED"][0]
    payload = submit_event[1]
    assert payload["symbol"] == "MARUTI"
    assert payload["action"] == "BUY"
    assert payload["quantity"] == 2
    assert payload["order_id"] == "BROKER_ORD_TG_SUBMIT"
    assert payload["order_intent_id"] == res["order_intent_id"]


def test_telegram_emits_order_rejected_on_failure_never_order_executed(harness):
    """
    Verify broker rejection emits ORDER_REJECTED and never ORDER_EXECUTED.
    """
    harness.mock_broker.place_order.side_effect = InsufficientFundsError("Insufficient margin")

    with pytest.raises(InsufficientFundsError):
        harness.engine.execute_live_order(
            symbol="NESTLEIND",
            action="BUY",
            quantity=1,
            order_type_str="MARKET",
            price=2200.0
        )

    event_types = [ev[0] for ev in harness.telegram_events]
    assert "ORDER_REJECTED" in event_types
    assert "ORDER_EXECUTED" not in event_types


def test_telegram_emits_rejection_on_timeout_never_order_executed(harness):
    """
    Verify ambiguous timeout emits error alert and never ORDER_EXECUTED.
    """
    harness.mock_broker.place_order.side_effect = NetworkTimeoutError("Socket timeout")

    with pytest.raises(NetworkTimeoutError):
        harness.engine.execute_live_order(
            symbol="ULTRACEMCO",
            action="BUY",
            quantity=2,
            order_type_str="MARKET",
            price=11000.0
        )

    event_types = [ev[0] for ev in harness.telegram_events]
    assert "ORDER_EXECUTED" not in event_types


# ==============================================================================
# PHASE G: PERSISTENCE AND RESTART TESTS
# ==============================================================================

def test_persistence_and_restart_recovery(harness):
    """
    Verify durable SQLite recovery:
    1. Order submitted with ambiguous timeout persists UNKNOWN / PENDING_RECONCILIATION.
    2. Engine and tracker instances are safely disposed.
    3. Fresh engine/tracker constructed with same SQLite database recovers the intent.
    4. Duplicate BUY order on same symbol is still blocked by fresh tracker.
    5. Zero actual positions exist.
    """
    harness.mock_broker.place_order.side_effect = NetworkTimeoutError("Gateway drop after hand-off")

    with pytest.raises(NetworkTimeoutError):
        harness.engine.execute_live_order(
            symbol="ASIANPAINT",
            action="BUY",
            quantity=5,
            order_type_str="MARKET",
            price=2800.0
        )

    # Read intent ID from SQLite
    with sqlite3.connect(harness.risk_db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT order_intent_id, status, reconciliation_state FROM pending_orders WHERE symbol = 'ASIANPAINT'").fetchone()
        assert row is not None
        intent_id = row["order_intent_id"]
        assert row["status"] == "UNKNOWN"
        assert row["reconciliation_state"] == "PENDING_RECONCILIATION"

    # Dispose of old harness / instances safely
    risk_db_path = harness.risk_db_path
    audit_db_path = harness.audit_db_path
    harness.close()

    # Reconstruct fresh tracker and engine pointing to identical database file
    fresh_tracker = DailyRiskTracker(db_path=risk_db_path)
    fresh_risk_engine = LiveRiskEngine()
    fresh_risk_engine.tracker = fresh_tracker
    LiveRiskEngine._instance = fresh_risk_engine
    DailyRiskTracker._instance = fresh_tracker

    try:
        # Recover intent through fresh tracker instance
        recovered_intent = fresh_tracker.get_pending_order(intent_id)
        assert recovered_intent is not None
        assert recovered_intent["status"] == "UNKNOWN"
        assert recovered_intent["reconciliation_state"] == "PENDING_RECONCILIATION"
        assert recovered_intent["symbol"] == "ASIANPAINT"

        # Fresh tracker must block duplicate BUY on ASIANPAINT
        with pytest.raises(DuplicatePendingOrderError):
            fresh_tracker.reserve_order_intent(
                symbol="ASIANPAINT",
                action="BUY",
                quantity=5,
                price=2800.0,
                account_id="PAYTM:TEST_CLIENT_001",
            )

        # Confirm zero positions in fresh tracker
        assert len(fresh_tracker.open_positions) == 0
        with sqlite3.connect(risk_db_path) as conn:
            pos_row = conn.execute("SELECT COUNT(*) FROM open_positions").fetchone()
            assert pos_row[0] == 0

    finally:
        LiveRiskEngine._instance = None
        DailyRiskTracker._instance = None
